package com.example.configcenter.exception;

import com.example.configcenter.config.TraceIdFilter;
import com.example.configcenter.dto.ApiResponse;
import jakarta.servlet.DispatcherType;
import org.apache.catalina.connector.ClientAbortException;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.extension.ExtendWith;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.CsvSource;
import org.springframework.boot.test.system.CapturedOutput;
import org.springframework.boot.test.system.OutputCaptureExtension;
import org.springframework.http.HttpStatus;
import org.springframework.http.ResponseEntity;
import org.springframework.mock.web.MockHttpServletRequest;
import org.springframework.web.context.request.async.AsyncRequestNotUsableException;
import org.springframework.web.servlet.HandlerMapping;

import java.io.IOException;

import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertNull;
import static org.junit.jupiter.api.Assertions.assertTrue;

@ExtendWith(OutputCaptureExtension.class)
class GlobalExceptionHandlerTest {

    private final GlobalExceptionHandler handler = new GlobalExceptionHandler();

    @Test
    void abortedAsyncWatchReplyHasNoErrorBodyOrErrorStack(CapturedOutput output) {
        assertNull(handler.handleAsyncResponseUnavailable(abortedReply(), request(DispatcherType.ASYNC, "/api/configs/watch")));
        assertFalse(output.getAll().contains("Unhandled server exception"));
    }

    @Test
    void asyncWatchReplyWithoutAConfirmedAbortKeepsTheSystemError(CapturedOutput output) {
        var failure = new AsyncRequestNotUsableException("response write failed", new IOException("Connection reset by peer"));
        assertServerError(handler.handleAsyncResponseUnavailable(failure, request(DispatcherType.ASYNC, "/api/configs/watch")));
        assertTrue(output.getAll().contains("Unhandled server exception"));
        assertTrue(output.getAll().contains("AsyncRequestNotUsableException: response write failed"));
    }

    @ParameterizedTest
    @CsvSource({"REQUEST,/api/configs/watch", "ASYNC,/api/configs/history"})
    void otherDispatchesKeepTheSystemError(DispatcherType dispatcher, String path) {
        assertServerError(handler.handleAsyncResponseUnavailable(abortedReply(), request(dispatcher, path)));
    }

    private static AsyncRequestNotUsableException abortedReply() {
        var clientAbort = new ClientAbortException(new IOException("Connection reset by peer"));
        return new AsyncRequestNotUsableException("flush", new AsyncRequestNotUsableException("write", clientAbort));
    }

    private static MockHttpServletRequest request(DispatcherType dispatcher, String path) {
        var request = new MockHttpServletRequest("GET", path);
        request.setDispatcherType(dispatcher);
        request.setAttribute(HandlerMapping.BEST_MATCHING_PATTERN_ATTRIBUTE, path);
        request.setAttribute(TraceIdFilter.REQUEST_ATTRIBUTE, "watch-output-test");
        return request;
    }

    private static void assertServerError(ResponseEntity<ApiResponse<?>> response) {
        assertEquals(HttpStatus.INTERNAL_SERVER_ERROR, response.getStatusCode());
        assertEquals(5000, response.getBody().getCode());
        assertEquals("系统异常", response.getBody().getMessage());
        assertEquals("watch-output-test", response.getBody().getTraceId());
    }
}
