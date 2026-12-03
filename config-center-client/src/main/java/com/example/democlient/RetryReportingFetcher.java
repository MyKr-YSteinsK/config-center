package com.example.democlient;

import org.springframework.http.ResponseEntity;

@FunctionalInterface
interface RetryReportingFetcher extends HttpFetcher {
    Result getWithRetryResult(String url, String ifNoneMatch) throws InterruptedException;

    @Override
    default ResponseEntity<String> getWithRetry(String url, String ifNoneMatch) throws InterruptedException {
        return getWithRetryResult(url, ifNoneMatch).response();
    }

    record Result(ResponseEntity<String> response, boolean retried) {}
}
