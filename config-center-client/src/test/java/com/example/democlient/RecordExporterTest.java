package com.example.democlient;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.Timeout;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.ValueSource;

import java.io.ByteArrayInputStream;
import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.OutputStream;
import java.io.PipedInputStream;
import java.io.PipedOutputStream;
import java.io.PrintStream;
import java.io.UncheckedIOException;
import java.nio.charset.StandardCharsets;
import java.util.List;
import java.util.Map;
import java.util.concurrent.CountDownLatch;

import static org.assertj.core.api.Assertions.assertThat;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.mockito.Mockito.doAnswer;
import static org.mockito.Mockito.doThrow;
import static org.mockito.Mockito.mock;
import static org.mockito.Mockito.verifyNoInteractions;

@Timeout(8)
class RecordExporterTest {
    private final ObjectMapper mapper = new ObjectMapper();
    private final ByteArrayOutputStream buffer = new ByteArrayOutputStream();
    private final RecordExporter exporter = new RecordExporter("limit", mapper, new PrintStream(buffer), null);

    private ConfigClient.FetchResult read(List<?> rows, boolean cached, boolean notModified) throws Exception {
        String body = mapper.writeValueAsString(Map.of("code", 0, "data", rows));
        return new ConfigClient.FetchResult(body, cached, notModified);
    }

    private Map<String, ?> row(String key, long version, String value) {
        return Map.of("key", key, "version", version, "value", value);
    }

    private JsonNode lastResult(String lines) throws Exception {
        exporter.exportLines(new ByteArrayInputStream(lines.getBytes(StandardCharsets.UTF_8)));
        return lastResult();
    }

    private JsonNode lastResult() throws Exception {
        String last = buffer.toString(StandardCharsets.UTF_8).lines().reduce((a, b) -> b).orElseThrow();
        assertThat(last).startsWith("Export result ");
        return mapper.readTree(last.substring("Export result ".length()));
    }

    @Test
    void exportModeIsOptInAndPreservesLiteralKeyNames() {
        var defaults = DemoRunner.exportOptions("--demo.watch.enabled=false");
        assertThat(defaults.key()).isNull();
        assertThat(defaults.deduplicateFlag()).isNull();
        String literal = " ${demo.app}/#{1+1}=Å ";
        var options = DemoRunner.exportOptions("--demo.export.key=" + literal, "--demo.export.deduplicateFlag=" + literal);
        assertThat(options.key()).isEqualTo(literal);
        assertThat(options.deduplicateFlag()).isEqualTo(literal);
        assertThrows(IllegalArgumentException.class, () -> DemoRunner.exportOptions("--demo.export.key"));
        assertThrows(IllegalArgumentException.class, () -> DemoRunner.exportOptions("--demo.export.key= "));
        assertThrows(IllegalArgumentException.class, () -> DemoRunner.exportOptions("--demo.export.deduplicateFlag=flag"));
    }

    @ParameterizedTest
    @ValueSource(strings = {"[\"a\"]", "{\"userId\":\" \",\"ids\":[\"a\"]}", "{\"userId\":\"u\",\"ids\":[\"a\",1]}"})
    void invalidFlaggedBatchDoesNotEvaluateTheFlag(String line) throws Exception {
        var deduplication = mock(ExportDeduplication.class);
        var flagged = new RecordExporter("limit", mapper, new PrintStream(buffer), deduplication);
        flagged.accept("initial", read(List.of(row("limit", 1, "1")), false, false));
        flagged.exportLines(new ByteArrayInputStream(line.getBytes(StandardCharsets.UTF_8)));

        assertThat(lastResult().path("error").isTextual()).isTrue();
        verifyNoInteractions(deduplication);
    }

    @Test
    void usesExactKeyAndConcreteValidated304ButIgnoresStaleCache() throws Exception {
        var stale = read(List.of(row("limit", 15, "1")), true, false);
        exporter.accept("initial", stale);
        assertThat(buffer.toString(StandardCharsets.UTF_8))
                .contains("Export status: waiting for a confirmed configuration from the server.")
                .doesNotContain("Export policy ");
        exporter.accept("refresh", read(List.of(row("Limit", 51, "1"), row("limit", 7, "3")), true, true));
        exporter.accept("refresh", stale);

        assertThat(buffer.toString(StandardCharsets.UTF_8))
                .contains("Export status: configuration temporarily unavailable. Using last usable version 7 (limit 3).");
        assertThat(lastResult("[\"扣\",\"b\",\"扣\",\"a\"]")).isEqualTo(
                mapper.readTree("{\"version\":7,\"ids\":[\"扣\",\"b\",\"扣\"]}"));
    }

    @ParameterizedTest
    @ValueSource(strings = {"0", "-1", "+2", " 2", "1.2", "2147483648"})
    void explainsUnusableInitialLimit(String value) throws Exception {
        exporter.accept("initial", read(List.of(row("limit", 1, value)), false, false));
        assertThat(lastResult("[]").path("error").textValue()).isEqualTo("export limit must be a positive integer");
    }

    @Test
    void reportsMissingKeyAndRecoversAfterAValidRead() throws Exception {
        exporter.accept("initial", read(List.of(row("limit ", 1, "5")), false, false));
        assertThat(buffer.toString(StandardCharsets.UTF_8)).contains("No usable limit. Batches return an error.");
        assertThat(lastResult("[\"a\"]").path("error").textValue()).isEqualTo("export key missing");
        exporter.accept("refresh", read(List.of(row("limit", 1, "1")), false, false));
        assertThat(lastResult("[\"a\",\"b\"]")).isEqualTo(mapper.readTree("{\"version\":1,\"ids\":[\"a\"]}"));
    }

    @Test
    void distinguishesAnOutageFromAnUnusableLimitAndReportsTheActiveLimit() throws Exception {
        exporter.accept("initial", read(List.of(row("limit", 7, "3")), false, false));
        exporter.recoveryPending();
        exporter.recoveryPending();
        exporter.accept("refresh", read(List.of(row("limit", 7, "3")), true, false));
        exporter.accept("refresh", read(List.of(), false, false));
        assertThat(lastResult("[\"a\",\"b\",\"c\",\"d\"]"))
                .isEqualTo(mapper.readTree("{\"version\":7,\"ids\":[\"a\",\"b\",\"c\"]}"));

        var invalid = List.of(row("limit", 8, "0"));
        exporter.accept("refresh", read(invalid, false, false));
        exporter.accept("refresh", read(invalid, true, true));
        assertThat(lastResult("[\"a\",\"b\",\"c\",\"d\"]"))
                .isEqualTo(mapper.readTree("{\"version\":7,\"ids\":[\"a\",\"b\",\"c\"]}"));

        exporter.accept("refresh", read(List.of(row("limit", 9, "1")), false, false));
        assertThat(lastResult("[\"a\",\"b\"]")).isEqualTo(mapper.readTree("{\"version\":9,\"ids\":[\"a\"]}"));
        assertThat(buffer.toString(StandardCharsets.UTF_8).lines()
                .filter(line -> line.startsWith("Export status: ")).toList()).containsExactly(
                "Export status: configuration temporarily unavailable. Using last usable version 7 (limit 3).",
                "Export status: the returned configuration is unusable (export key missing). "
                        + "Using last usable version 7 (limit 3).",
                "Export status: configuration version 8 has an invalid export limit. "
                        + "Enter digits for a value from 1 to 2147483647. "
                        + "Using last usable version 7 (limit 3).",
                "Export status: configuration confirmed. Using version 9 (limit 1).");
    }

    @ParameterizedTest
    @ValueSource(strings = {"[\"a\", null]", "[\"a\"] {}", "null", "{}"})
    void rejectsMalformedBatchesIncludingIdsBeyondTheLimit(String line) throws Exception {
        exporter.accept("initial", read(List.of(row("limit", 1, "1")), false, false));
        assertThat(lastResult(line).path("error").textValue()).isEqualTo("expected a JSON array of string IDs");
    }

    @Test
    void acceptsOnlyTheLeadingUtf8Bom() throws Exception {
        exporter.accept("initial", read(List.of(row("limit", 1, "2")), false, false));
        String lines = "\uFEFF[\"记录\",\"\uFEFFvalue\"]\r\n"
                + "\uFEFF[\"invalid-later-line\"]\r\n"
                + "[\"last\"]";
        exporter.exportLines(new ByteArrayInputStream(lines.getBytes(StandardCharsets.UTF_8)));

        String prefix = "Export result ";
        var results = buffer.toString(StandardCharsets.UTF_8).lines()
                .filter(line -> line.startsWith(prefix))
                .map(line -> line.substring(prefix.length()))
                .toList();
        assertThat(results).hasSize(3);
        assertThat(mapper.readTree(results.get(0))).isEqualTo(
                mapper.readTree("{\"version\":1,\"ids\":[\"记录\",\"\uFEFFvalue\"]}"));
        assertThat(mapper.readTree(results.get(1)).path("error").textValue())
                .isEqualTo("expected a JSON array of string IDs");
        assertThat(mapper.readTree(results.get(2))).isEqualTo(mapper.readTree("{\"version\":1,\"ids\":[\"last\"]}"));
    }

    @Test
    void aPipedBatchBeforeTheFirstReadUsesTheInitialPolicyAndExitsOnEof() throws Exception {
        var received = new CountDownLatch(1);
        var input = new ByteArrayInputStream("[\"a\",\"b\"]\n".getBytes(StandardCharsets.UTF_8)) {
            @Override public synchronized int read(byte[] bytes, int offset, int length) {
                int count = super.read(bytes, offset, length);
                if (count > 0) received.countDown();
                return count;
            }
        };
        var watch = mock(WatchSession.class);
        doAnswer(call -> {
            received.await();
            exporter.accept("initial", read(List.of(row("limit", 4, "1")), false, false));
            new CountDownLatch(1).await();
            return null;
        }).when(watch).runUntilCancelled();

        exporter.run(watch, input);

        assertThat(lastResult()).isEqualTo(mapper.readTree("{\"version\":4,\"ids\":[\"a\"]}"));
    }

    @ParameterizedTest
    @ValueSource(strings = {"", "\uFEFF"})
    void emptyInputCanExitBeforeFirstPolicy(String input) throws Exception {
        var watch = mock(WatchSession.class);
        doAnswer(call -> {
            new CountDownLatch(1).await();
            return null;
        }).when(watch).runUntilCancelled();
        exporter.run(watch, new ByteArrayInputStream(input.getBytes(StandardCharsets.UTF_8)));
        assertThat(buffer.size()).isZero();
    }

    @Test
    void watchFailureEndsTheSessionWithStdinStillOpen() throws Exception {
        var watch = mock(WatchSession.class);
        var failure = new IllegalStateException("watch unavailable");
        doThrow(failure).when(watch).runUntilCancelled();
        try (var pipe = new PipedInputStream(); var sender = new PipedOutputStream(pipe)) {
            assertThat(assertThrows(IllegalStateException.class, () -> exporter.run(watch, pipe))).isSameAs(failure);
        }
    }

    @Test
    void aBrokenOutputStreamFailsDelivery() throws Exception {
        try (var output = new PrintStream(new OutputStream() {
            @Override public void write(int value) throws IOException {
                throw new IOException("broken pipe");
            }
        })) {
            var broken = new RecordExporter("limit", mapper, output, null);
            var valid = read(List.of(row("limit", 1, "1")), false, false);
            assertThrows(UncheckedIOException.class, () -> broken.accept("initial", valid));
        }
    }
}
