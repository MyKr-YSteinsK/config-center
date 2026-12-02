package com.example.democlient;

import com.fasterxml.jackson.core.JsonProcessingException;
import com.fasterxml.jackson.databind.DeserializationFeature;
import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import com.fasterxml.jackson.databind.ObjectReader;
import com.fasterxml.jackson.databind.ObjectWriter;
import com.fasterxml.jackson.databind.SerializationFeature;

import java.io.BufferedReader;
import java.io.IOException;
import java.io.InputStream;
import java.io.InputStreamReader;
import java.io.PrintStream;
import java.io.UncheckedIOException;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.Map;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.ExecutionException;
import java.util.concurrent.ExecutorCompletionService;
import java.util.concurrent.Executors;

final class RecordExporter {
    private final String key;
    private final ObjectReader json;
    private final ObjectWriter writer;
    private final PrintStream output;
    private final CountDownLatch firstRead = new CountDownLatch(1);
    private volatile Policy policy;

    RecordExporter(String key, ObjectMapper mapper, PrintStream output) {
        this.key = key;
        this.json = mapper.reader().with(DeserializationFeature.FAIL_ON_TRAILING_TOKENS);
        this.writer = mapper.writer().without(SerializationFeature.INDENT_OUTPUT);
        this.output = output;
    }

    void run(WatchSession watch, InputStream input) throws Exception {
        // The console and an in-flight HTTP read may block in native I/O until the CLI exits.
        var workers = Executors.newFixedThreadPool(2, task -> {
            Thread worker = new Thread(task, "export-worker");
            worker.setDaemon(true);
            return worker;
        });
        var completed = new ExecutorCompletionService<Void>(workers);
        try {
            completed.submit(() -> {
                watch.runUntilCancelled();
                return null;
            });
            completed.submit(() -> {
                exportLines(input);
                return null;
            });
            completed.take().get();
        } catch (ExecutionException failure) {
            if (failure.getCause() instanceof Exception cause) throw cause;
            throw failure;
        } finally {
            workers.shutdownNow();
        }
    }

    void accept(String label, ConfigClient.FetchResult result) throws JsonProcessingException {
        if (result.fromCache() && !result.notModified()) return;
        Policy candidate = selectPolicy(json.readTree(result.body()).get("data"));
        if (candidate.error() == null || policy == null || policy.error() != null) {
            policy = candidate;
        }
        print("Export policy ", candidate.error() == null
                ? Map.of("version", candidate.version(), "limit", candidate.limit())
                : Map.of("error", candidate.error()));
        firstRead.countDown();
    }

    private Policy selectPolicy(JsonNode rows) {
        for (JsonNode row : rows) {
            if (!key.equals(row.path("key").textValue())) continue;
            JsonNode version = row.path("version");
            if (!version.isIntegralNumber() || !version.canConvertToLong() || version.longValue() <= 0) {
                return Policy.rejected("invalid export key version");
            }
            String value = row.path("value").textValue();
            if (value != null && value.matches("[0-9]+")) {
                try {
                    int limit = Integer.parseInt(value);
                    if (limit > 0) return new Policy(version.longValue(), limit, null);
                } catch (NumberFormatException tooLarge) {
                    // A decimal limit must fit in a Java int.
                }
            }
            return Policy.rejected("export limit must be a positive integer");
        }
        return Policy.rejected("export key missing");
    }

    void exportLines(InputStream input) throws IOException, InterruptedException {
        var reader = new BufferedReader(new InputStreamReader(input, StandardCharsets.UTF_8));
        String line;
        while ((line = reader.readLine()) != null) {
            firstRead.await();
            print("Export result ", export(line, policy));
        }
    }

    private Map<String, ?> export(String line, Policy snapshot) {
        if (snapshot.error() != null) return Map.of("error", snapshot.error());
        JsonNode input;
        try {
            input = json.readTree(line);
        } catch (JsonProcessingException malformed) {
            return Map.of("error", "expected a JSON array of string IDs");
        }
        if (input == null || !input.isArray()) return Map.of("error", "expected a JSON array of string IDs");
        var ids = new ArrayList<String>();
        for (JsonNode id : input) {
            if (!id.isTextual()) return Map.of("error", "expected a JSON array of string IDs");
            if (ids.size() < snapshot.limit()) ids.add(id.textValue());
        }
        return Map.of("version", snapshot.version(), "ids", ids);
    }

    private void print(String prefix, Map<String, ?> fields) throws JsonProcessingException {
        String line = prefix + writer.writeValueAsString(fields) + System.lineSeparator();
        output.writeBytes(line.getBytes(StandardCharsets.UTF_8));
        if (output.checkError()) throw new UncheckedIOException(new IOException("could not write export output"));
    }

    private record Policy(long version, int limit, String error) {
        static Policy rejected(String reason) { return new Policy(0, 0, reason); }
    }
}
