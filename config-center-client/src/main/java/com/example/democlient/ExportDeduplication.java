package com.example.democlient;

import com.fasterxml.jackson.annotation.JsonInclude;

import java.util.function.Function;

final class ExportDeduplication {
    private final String flag;
    private final HttpFetcher http;
    private final ConfigClient configClient;
    private final Function<String, String> evaluationUrl;

    ExportDeduplication(String flag, HttpFetcher http, ConfigClient configClient,
                        Function<String, String> evaluationUrl) {
        this.flag = flag;
        this.http = http;
        this.configClient = configClient;
        this.evaluationUrl = evaluationUrl;
    }

    Decision evaluate(String userId) throws InterruptedException {
        try {
            var response = http.getWithRetry(evaluationUrl.apply(userId), null);
            ReliableHttp.checkInterrupted();
            var data = configClient.requireFeatureEvaluation(response, flag, userId);
            return new Decision(data.get("enabled").booleanValue(),
                    data.get("bucket").intValue(), data.get("decision").textValue(), null);
        } catch (HttpRequestFailedException failure) {
            ReliableHttp.checkInterrupted();
            if (failure.traceId() != null) {
                System.err.println("WARN: export feature evaluation failed: " + failure.displayMessage());
            }
            return Decision.unavailable(failure.getMessage());
        }
    }

    @JsonInclude(JsonInclude.Include.NON_NULL)
    record Decision(boolean enabled, Integer bucket, String decision, String error) {
        static Decision unavailable(String reason) {
            return new Decision(false, null, null, reason);
        }
    }
}
