package com.example.democlient;

import org.springframework.web.client.ResourceAccessException;

import java.net.ConnectException;
import java.net.UnknownHostException;

public class HttpRequestFailedException extends RuntimeException {

    private final Integer statusCode;
    private final FailureKind kind;

    public HttpRequestFailedException(String message, Integer statusCode, boolean cacheFallbackAllowed) {
        this(message, statusCode, cacheFallbackAllowed, null);
    }

    public HttpRequestFailedException(String message, boolean cacheFallbackAllowed, Throwable cause) {
        this(message, null, cacheFallbackAllowed, cause);
    }

    public HttpRequestFailedException(
            String message, Integer statusCode, boolean cacheFallbackAllowed, Throwable cause) {
        this(message, statusCode, cacheFallbackAllowed ? FailureKind.TRANSIENT : FailureKind.TERMINAL, cause);
    }

    private HttpRequestFailedException(String message, Integer statusCode, FailureKind kind, Throwable cause) {
        super(message, cause);
        this.statusCode = statusCode;
        this.kind = kind;
    }

    static HttpRequestFailedException circuitOpen(String breakerSnapshot) {
        return new HttpRequestFailedException("CIRCUIT_OPEN: " + breakerSnapshot, null, FailureKind.CIRCUIT_OPEN, null);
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

    String displayMessage() {
        if (getCause() instanceof ResourceAccessException transport) {
            Throwable problem = transport.getMostSpecificCause();
            if (problem instanceof ConnectException) {
                return getMessage() + ". Check that Config Center is running and the port in --demo.baseUrl is correct.";
            }
            if (problem instanceof UnknownHostException) {
                return getMessage() + ". Check the host name in --demo.baseUrl.";
            }
        }
        return getMessage();
    }

    private enum FailureKind { TRANSIENT, CIRCUIT_OPEN, TERMINAL }
}
