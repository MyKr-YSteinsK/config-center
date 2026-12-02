package com.example.democlient;

import com.fasterxml.jackson.databind.ObjectMapper;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.extension.ExtendWith;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.ValueSource;
import org.springframework.boot.test.system.CapturedOutput;
import org.springframework.boot.test.system.OutputCaptureExtension;
import org.springframework.http.ResponseEntity;

import static org.assertj.core.api.Assertions.assertThat;
import static org.mockito.Mockito.mock;

@ExtendWith(OutputCaptureExtension.class)
class ExportDeduplicationTest {
    private ExportDeduplication evaluationWith(ResponseEntity<String> response) {
        HttpFetcher http = (url, validator) -> response;
        var configClient = new ConfigClient(http, http, mock(ConfigCache.class), new ObjectMapper());
        return new ExportDeduplication("deduplicate", http, configClient, user -> "/evaluate");
    }

    @ParameterizedTest
    @ValueSource(strings = {
            """
            {"name":"deduplicate","userId":"a+b","enabled":"true","bucket":-1,"decision":"allowlist"}
            """,
            """
            {"name":"deduplicate","userId":"a b","enabled":true,"bucket":-1,"decision":"allowlist"}
            """,
            """
            {"name":"Deduplicate","userId":"a+b","enabled":true,"bucket":-1,"decision":"allowlist"}
            """
    })
    void unusableOrMismatchedEvaluationKeepsDeduplicationOff(String data) throws Exception {
        var feature = evaluationWith(ResponseEntity.ok("{\"code\":0,\"data\":" + data + "}"));
        assertThat(feature.evaluate("a+b")).isEqualTo(
                ExportDeduplication.Decision.unavailable("invalid feature evaluation"));
    }

    @Test
    void aConditionalResponseCannotSupplyAFeatureDecision(CapturedOutput output) throws Exception {
        var feature = evaluationWith(ResponseEntity.status(304).header("X-Trace-Id", "trace-export").build());
        assertThat(feature.evaluate("a+b")).isEqualTo(
                ExportDeduplication.Decision.unavailable("HTTP_304_UNEXPECTED_FEATURE_STATUS"));
        assertThat(output.getErr()).contains("HTTP_304_UNEXPECTED_FEATURE_STATUS, traceId=trace-export");
    }
}
