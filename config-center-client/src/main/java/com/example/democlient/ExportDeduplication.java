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
            if (response.getStatusCode().value() != 200) {
                return Decision.unavailable("HTTP_" + response.getStatusCode().value() + "_UNEXPECTED_FEATURE_STATUS");
            }
            var data = configClient.requireSuccessfulData(response.getBody(), "FEATURE_EVALUATION");
            var enabled = data.path("enabled");
            var bucket = data.path("bucket");
            var decision = data.path("decision");
            if (!flag.equals(data.path("name").textValue()) || !userId.equals(data.path("userId").textValue())
                    || !enabled.isBoolean() || !bucket.isIntegralNumber() || !bucket.canConvertToInt()
                    || bucket.intValue() < -1 || bucket.intValue() > 99
                    || !decision.isTextual() || decision.textValue().isBlank()) {
                return Decision.unavailable("invalid feature evaluation");
            }
            return new Decision(enabled.booleanValue(), bucket.intValue(), decision.textValue(), null);
        } catch (HttpRequestFailedException failure) {
            ReliableHttp.checkInterrupted();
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
