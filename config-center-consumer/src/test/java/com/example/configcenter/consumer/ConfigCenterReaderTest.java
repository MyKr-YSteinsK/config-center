package com.example.configcenter.consumer;

import com.sun.net.httpserver.HttpExchange;
import com.sun.net.httpserver.HttpServer;
import org.junit.jupiter.api.AfterEach;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;

import java.io.IOException;
import java.net.InetSocketAddress;
import java.net.URI;
import java.net.http.HttpTimeoutException;
import java.time.Duration;
import java.util.ArrayList;
import java.util.List;
import java.util.Queue;
import java.util.concurrent.ConcurrentLinkedQueue;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.TimeUnit;

import static java.nio.charset.StandardCharsets.UTF_8;
import static org.junit.jupiter.api.Assertions.*;

class ConfigCenterReaderTest {

    private static final String APP = "配置 +%";
    private static final String ENV = "test & blue ";
    private static final String ROW = """
            {"app":"配置 +%","env":"test & blue ","key":"batch.limit","value":"逐批","version":1}
            """;

    private final Queue<Reply> replies = new ConcurrentLinkedQueue<>();
    private final Queue<Request> requests = new ConcurrentLinkedQueue<>();
    private HttpServer server;
    private URI base;
    private ConfigCenterReader reader;

    @BeforeEach
    void startServer() throws IOException {
        server = HttpServer.create(new InetSocketAddress("127.0.0.1", 0), 0);
        server.createContext("/prefix/区/api/", this::respond);
        server.start();
        base = URI.create("http://127.0.0.1:" + server.getAddress().getPort() + "/prefix/%E5%8C%BA/");
        reader = new ConfigCenterReader(base, APP, ENV, Duration.ofSeconds(5));
    }

    @AfterEach
    void stopServer() {
        server.stop(0);
    }

    @Test
    void sendsOnlyTheValidatorFromTheSameConfigResourceAndReusesItsSnapshot() throws Exception {
        replies.add(new Reply(200, "W/\"v1\"", envelope("[" + ROW + "]")));
        replies.add(new Reply(304, "\"v1\"", ""));
        replies.add(new Reply(200, "\"v2\"", envelope("[" + ROW.replace("\"version\":1", "\"version\":2") + "]")));

        var old = reader.read();
        assertEquals(new ConfigCenterReader.Setting("逐批", 1), old.settings().get("batch.limit"));
        assertThrows(UnsupportedOperationException.class, () -> old.settings().clear());
        assertSame(old, reader.refresh(old));
        var newer = reader.refresh(old);
        assertEquals(2, newer.settings().get("batch.limit").version());
        assertEquals(1, old.settings().get("batch.limit").version());
        String path = "/prefix/%E5%8C%BA/api/configs?app=%E9%85%8D%E7%BD%AE+%2B%25&env=test+%26+blue+";
        assertEquals(List.of(new Request(path, null), new Request(path, "W/\"v1\""), new Request(path, "W/\"v1\"")),
                new ArrayList<>(requests));

        var anotherEnv = new ConfigCenterReader(base, APP, ENV.stripTrailing(), Duration.ofSeconds(5));
        assertThrows(IllegalArgumentException.class, () -> anotherEnv.refresh(old));
        assertEquals(3, requests.size());
    }

    @Test
    void missingOrUnusableTagsRequireAnUnconditionalRead() throws Exception {
        replies.add(new Reply(200, "*", envelope("[]")));
        replies.add(new Reply(304, null, ""));
        var empty = reader.read();
        assertTrue(empty.settings().isEmpty());
        assertResponse(304, () -> reader.refresh(empty));
        assertTrue(requests.stream().allMatch(request -> request.validator() == null));
    }

    @Test
    void failedRefreshKeepsOriginalSnapshotAndReturnsStatusAndTraceId() throws Exception {
        replies.add(new Reply(200, "\"v1\"", envelope("[" + ROW + "]")));
        replies.add(new Reply(304, "\"unexpected\"", ""));
        replies.add(new Reply(429, null, ""));
        replies.add(new Reply(503, null, ""));
        replies.add(new Reply(304, null, ""));
        var previous = reader.read();
        assertResponse(304, () -> reader.refresh(previous));
        assertResponse(429, () -> reader.refresh(previous));
        assertResponse(503, () -> reader.refresh(previous));
        assertSame(previous, reader.refresh(previous));
        assertEquals(5, requests.size());
    }

    @Test
    void rejectsForeignOrDuplicateRowsAndInvalidEnvelopes() {
        for (String body : List.of(envelope("[" + ROW.replace(ENV, ENV.stripTrailing()) + "]"),
                envelope("[" + ROW + "," + ROW + "]"), envelope("[]") + " {}",
                "{\"code\":1,\"data\":[]}", "", "{")) {
            replies.add(new Reply(200, "\"v1\"", body));
            assertResponse(200, reader::read);
        }
    }

    @Test
    void evaluatesTheExactFlagAndUserAndKeepsMissingFlagDistinctFromDisabled() throws Exception {
        String evaluation = """
                {"name":"开关 +%","userId":"一 & 二","enabled":false,"bucket":42,"decision":"not in rollout"}
                """;
        replies.add(new Reply(200, null, envelope(evaluation)));
        replies.add(new Reply(200, null, envelope(evaluation.replace("一 & 二", "different"))));
        replies.add(new Reply(404, null, ""));
        assertEquals(new ConfigCenterReader.Decision(false, 42, "not in rollout"), reader.evaluate("开关 +%", "一 & 二"));
        assertResponse(200, () -> reader.evaluate("开关 +%", "一 & 二"));
        assertResponse(404, () -> reader.evaluate("missing", "一 & 二"));
        Request request = requests.remove();
        assertTrue(request.uri().endsWith("&name=%E5%BC%80%E5%85%B3+%2B%25&userId=%E4%B8%80+%26+%E4%BA%8C"));
        assertNull(request.validator());
    }

    @Test
    void waitsOnlyForTheConfiguredTimeEvenIfTheServerStallsAfterHeaders() {
        var sentHeaders = new CountDownLatch(1);
        var release = new CountDownLatch(1);
        server.createContext("/prefix/区/api/configs", exchange -> {
            try (exchange) {
                exchange.sendResponseHeaders(200, 1);
                sentHeaders.countDown();
                try {
                    release.await(8, TimeUnit.SECONDS);
                } catch (InterruptedException interrupted) {
                    Thread.currentThread().interrupt();
                }
            }
        });
        var bounded = new ConfigCenterReader(base, APP, ENV, Duration.ofSeconds(2));
        try {
            assertThrows(HttpTimeoutException.class, bounded::read);
            assertEquals(0, sentHeaders.getCount(), "the server sent headers and then stalled");
        } finally {
            release.countDown();
        }
    }

    @Test
    void rejectsInvalidInputsWithoutRequestingAndKeepsRedirectsVisible() {
        assertThrows(IllegalArgumentException.class, () -> new ConfigCenterReader(
                URI.create("http://localhost?env=dev"), APP, ENV, Duration.ofSeconds(5)));
        assertThrows(IllegalArgumentException.class, () -> reader.evaluate("flag", "\uD800"));
        assertTrue(requests.isEmpty());
        replies.add(new Reply(302, null, ""));
        assertResponse(302, reader::read);
        assertEquals(1, requests.size());
    }

    private void respond(HttpExchange exchange) throws IOException {
        try (exchange) {
            requests.add(new Request(exchange.getRequestURI().toASCIIString(), exchange.getRequestHeaders().getFirst("If-None-Match")));
            Reply reply = replies.remove();
            var headers = exchange.getResponseHeaders();
            headers.set("X-Trace-Id", "trace-fixture");
            if (reply.etag() != null) {
                headers.set("ETag", reply.etag());
            }
            if (reply.status() == 302) {
                headers.set("Location", base + "elsewhere");
            }
            byte[] body = reply.body().getBytes(UTF_8);
            exchange.sendResponseHeaders(reply.status(), body.length == 0 ? -1 : body.length);
            if (body.length > 0) {
                exchange.getResponseBody().write(body);
            }
        }
    }

    private static void assertResponse(int status, org.junit.jupiter.api.function.Executable action) {
        var failure = assertThrows(ConfigCenterReader.ResponseException.class, action);
        assertEquals(status, failure.status());
        assertEquals("trace-fixture", failure.traceId());
    }

    private static String envelope(String data) {
        return "{\"code\":0,\"data\":" + data + "}";
    }

    private record Request(String uri, String validator) {}

    private record Reply(int status, String etag, String body) {}
}
