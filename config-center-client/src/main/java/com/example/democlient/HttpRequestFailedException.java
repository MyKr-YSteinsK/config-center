package com.example.democlient;

import org.springframework.http.HttpHeaders;
import org.springframework.http.ResponseEntity;
import org.springframework.web.client.ResourceAccessException;

import java.net.ConnectException;
import java.net.SocketTimeoutException;
import java.net.UnknownHostException;
import java.util.regex.Pattern;

public class HttpRequestFailedException extends RuntimeException {

    private static final Pattern DISPLAYABLE_TRACE = Pattern.compile("[A-Za-z0-9._-]{1,128}");

    private final Integer statusCode;
    private final FailureKind kind;
    private final String traceId;

    public HttpRequestFailedException(String message, Integer statusCode, boolean cacheFallbackAllowed) {
        this(message, statusCode, cacheFallbackAllowed, null);
    }

    public HttpRequestFailedException(String message, boolean cacheFallbackAllowed, Throwable cause) {
        this(message, null, cacheFallbackAllowed, cause);
    }

    public HttpRequestFailedException(
            String message, Integer statusCode, boolean cacheFallbackAllowed, Throwable cause) {
        this(message, statusCode, cacheFallbackAllowed, cause, HttpHeaders.EMPTY);
    }

    HttpRequestFailedException(String message, Integer statusCode, boolean cacheFallbackAllowed,
                               Throwable cause, HttpHeaders headers) {
        this(message, statusCode, cacheFallbackAllowed ? FailureKind.TRANSIENT : FailureKind.TERMINAL,
                cause, traceFrom(headers));
    }

    private HttpRequestFailedException(String message, Integer statusCode, FailureKind kind,
                                       Throwable cause, String traceId) {
        super(message, cause);
        this.statusCode = statusCode;
        this.kind = kind;
        this.traceId = traceId;
    }

    static HttpRequestFailedException forResponse(String message, ResponseEntity<?> response, boolean cacheFallbackAllowed) {
        return new HttpRequestFailedException(message, response.getStatusCode().value(),
                cacheFallbackAllowed, null, response.getHeaders());
    }

    private static String traceFrom(HttpHeaders headers) {
        var values = headers.get("X-Trace-Id");
        if (values == null || values.size() != 1) {
            return null;
        }
        String value = values.get(0);
        return value != null && DISPLAYABLE_TRACE.matcher(value).matches() ? value : null;
    }

    static HttpRequestFailedException circuitOpen(String breakerSnapshot) {
        return new HttpRequestFailedException("CIRCUIT_OPEN: " + breakerSnapshot,
                null, FailureKind.CIRCUIT_OPEN, null, null);
    }

    public Integer getStatusCode() {
        return statusCode;
    }

    public boolean isCacheFallbackAllowed() {
        return kind == FailureKind.TRANSIENT;
    }

    boolean isRecoverable() {
        return kind != FailureKind.TERMINAL;
    }

    boolean isCircuitOpen() {
        return kind == FailureKind.CIRCUIT_OPEN;
    }

    String traceId() {
        return traceId;
    }

    static String displayMessage(Throwable failure) {
        return failure instanceof HttpRequestFailedException http ? http.displayMessage() : failure.getMessage();
    }

    String displayMessage() {
        return withTransportHint(traceId == null ? getMessage() : getMessage() + ", traceId=" + traceId);
    }

    String displayMessageWithoutTrace() {
        return withTransportHint(getMessage());
    }

    private String withTransportHint(String message) {
        if (getCause() instanceof ResourceAccessException transport) {
            Throwable problem = transport.getMostSpecificCause();
            if (problem instanceof ConnectException) {
                return message + ". Check that Config Center is running and the port in --demo.baseUrl is correct.";
            }
            if (problem instanceof UnknownHostException) {
                return message + ". Check the host name in --demo.baseUrl.";
            }
            if (problem instanceof SocketTimeoutException) {
                return message + ". The request timed out before the full response arrived.";
            }
        }
        return message;
    }

    private enum FailureKind { TRANSIENT, CIRCUIT_OPEN, TERMINAL }
}
