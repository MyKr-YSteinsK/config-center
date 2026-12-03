package com.example.configcenter;

import com.example.configcenter.config.TraceIdFilter;
import com.example.configcenter.controller.ConfigController;
import com.example.configcenter.dto.ApiResponse;
import com.example.configcenter.dto.request.UpsertConfigRequest;
import com.example.configcenter.dto.response.ConfigWatchDto;
import com.example.configcenter.service.ConfigService;
import com.example.configcenter.service.ConfigWatchNotifier;
import com.fasterxml.jackson.databind.JsonNode;
import jakarta.servlet.DispatcherType;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.extension.ExtendWith;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.boot.test.context.TestComponent;
import org.springframework.boot.test.system.CapturedOutput;
import org.springframework.boot.test.system.OutputCaptureExtension;
import org.springframework.boot.test.web.client.TestRestTemplate;
import org.springframework.context.annotation.Import;
import org.springframework.core.MethodParameter;
import org.springframework.http.HttpEntity;
import org.springframework.http.HttpHeaders;
import org.springframework.http.HttpMethod;
import org.springframework.http.MediaType;
import org.springframework.http.ResponseEntity;
import org.springframework.http.converter.HttpMessageConverter;
import org.springframework.http.server.ServerHttpRequest;
import org.springframework.http.server.ServerHttpResponse;
import org.springframework.http.server.ServletServerHttpRequest;
import org.springframework.test.context.ActiveProfiles;
import org.springframework.web.bind.annotation.RestControllerAdvice;
import org.springframework.web.servlet.mvc.method.annotation.ResponseBodyAdvice;

import java.time.Duration;
import java.util.concurrent.Executors;
import java.util.concurrent.TimeUnit;

import static org.awaitility.Awaitility.await;
import static org.junit.jupiter.api.Assertions.assertAll;
import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertNotNull;
import static org.junit.jupiter.api.Assertions.assertTrue;

@SpringBootTest(webEnvironment = SpringBootTest.WebEnvironment.RANDOM_PORT,
        properties = {"server.address=127.0.0.1", "rate-limit.enabled=false"})
@ActiveProfiles("test")
@Import(ConfigWatchAsyncFailureIntegrationTest.WatchReplyFault.class)
@ExtendWith(OutputCaptureExtension.class)
class ConfigWatchAsyncFailureIntegrationTest {
    private static final String FAULT_HEADER = "X-Test-Watch-Reply-Failure";
    private static final String INTERNAL_FAILURE = "synthetic Watch reply failure for original trace ";
    private static final String CALLER_TRACE = "watch-async-failure-supplied";
    private static final String HEALTHY_TRACE = "watch-async-neighbor";

    @Autowired
    private TestRestTemplate http;
    @Autowired
    private ConfigService configService;
    @Autowired
    private ConfigWatchNotifier notifier;

    @Test
    void failingAsyncRepliesKeepTheirOriginalTraceWhileANeighborSucceeds(CapturedOutput output) throws Exception {
        var executor = Executors.newFixedThreadPool(3);
        try {
            var withTrace = executor.submit(() -> watch(CALLER_TRACE, true));
            var withoutTrace = executor.submit(() -> watch(null, true));
            var healthyWatch = executor.submit(() -> watch(HEALTHY_TRACE, false));
            await().atMost(Duration.ofSeconds(7)).until(() -> notifier.pendingWaiterCount() == 3);

            var change = new UpsertConfigRequest();
            change.setApp("watch-reply-trace");
            change.setEnv("dev");
            change.setKey("sample");
            change.setValue("v1");
            configService.upsert(change);

            var supplied = withTrace.get(10, TimeUnit.SECONDS);
            var generated = withoutTrace.get(10, TimeUnit.SECONDS);
            var healthy = healthyWatch.get(10, TimeUnit.SECONDS);
            assertEquals(200, healthy.getStatusCode().value());
            assertEquals(HEALTHY_TRACE, healthy.getHeaders().getFirst(TraceIdFilter.HEADER));
            assertEquals(HEALTHY_TRACE, healthy.getBody().path("traceId").asText());
            assertTrue(healthy.getBody().path("data").path("changed").asBoolean());
            assertEquals(1, healthy.getBody().path("data").path("latestVersion").asLong());
            assertEquals(0, notifier.pendingWaiterCount());
            assertEquals(0, notifier.pendingNamespaceCount());

            String generatedTrace = generated.getHeaders().getFirst(TraceIdFilter.HEADER);
            assertNotNull(generatedTrace);
            assertTrue(generatedTrace.matches("[0-9a-f]{32}"), generatedTrace);
            assertAll(
                    () -> assertFailure(supplied, CALLER_TRACE, output),
                    () -> assertFailure(generated, generatedTrace, output));
        } finally {
            executor.shutdownNow();
        }
    }

    private ResponseEntity<JsonNode> watch(String trace, boolean fail) {
        var headers = new HttpHeaders();
        if (trace != null) {
            headers.set(TraceIdFilter.HEADER, trace);
        }
        if (fail) {
            headers.set(FAULT_HEADER, "true");
        }
        return http.exchange("/api/configs/watch?app=watch-reply-trace&env=dev&sinceVersion=0&timeoutSeconds=20",
                HttpMethod.GET, new HttpEntity<>(headers), JsonNode.class);
    }

    private static void assertFailure(ResponseEntity<JsonNode> response, String trace, CapturedOutput output) {
        assertEquals(500, response.getStatusCode().value());
        assertEquals(trace, response.getHeaders().getFirst(TraceIdFilter.HEADER));
        JsonNode body = response.getBody();
        assertNotNull(body);
        assertEquals(5000, body.path("code").asInt());
        assertEquals("系统异常", body.path("message").asText());
        assertFalse(body.toString().contains(INTERNAL_FAILURE));
        var errors = output.getAll().lines().filter(line -> line.contains("Unhandled server exception, traceId=")).toList();
        assertAll(
                () -> assertEquals(trace, body.path("traceId").asText(null), "HTTP body: " + body),
                () -> assertTrue(errors.stream().anyMatch(line -> line.endsWith("traceId=" + trace)), errors::toString),
                () -> assertTrue(output.getAll().contains("IllegalStateException: " + INTERNAL_FAILURE + trace)));
    }

    @TestComponent
    @RestControllerAdvice(assignableTypes = ConfigController.class)
    static class WatchReplyFault implements ResponseBodyAdvice<Object> {
        @Override
        public boolean supports(MethodParameter returnType, Class<? extends HttpMessageConverter<?>> converterType) {
            return true;
        }

        @Override
        public Object beforeBodyWrite(Object body, MethodParameter returnType, MediaType contentType,
                Class<? extends HttpMessageConverter<?>> converterType, ServerHttpRequest request,
                ServerHttpResponse response) {
            if (request instanceof ServletServerHttpRequest servlet
                    && servlet.getServletRequest().getDispatcherType() == DispatcherType.ASYNC
                    && "true".equals(request.getHeaders().getFirst(FAULT_HEADER))
                    && body instanceof ApiResponse<?> watch && watch.getData() instanceof ConfigWatchDto) {
                throw new IllegalStateException(INTERNAL_FAILURE + watch.getTraceId());
            }
            return body;
        }
    }
}
