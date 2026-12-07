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
import java.util.HashSet;
import java.util.List;
import java.util.Map;
import java.util.Set;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.ExecutionException;
import java.util.concurrent.ExecutorCompletionService;
import java.util.concurrent.Executors;

final class RecordExporter implements WatchSession.ConfigOutput {
    private final String key;
    private final ExportDeduplication deduplication;
    private final ObjectReader json;
    private final ObjectWriter writer;
    private final PrintStream output;
    private final CountDownLatch firstRead = new CountDownLatch(1);
    private volatile Policy policy;
    private ReadState readState = ReadState.INITIAL;

    RecordExporter(String key, ObjectMapper mapper, PrintStream output, ExportDeduplication deduplication) {
        this.key = key;
        this.deduplication = deduplication;
        this.json = mapper.reader().with(DeserializationFeature.FAIL_ON_TRAILING_TOKENS);
        this.writer = mapper.writer().without(SerializationFeature.INDENT_OUTPUT);
        this.output = output;
    }

    void printScope(String app, String env) throws JsonProcessingException {
        print("Export scope ", Map.of("app", app, "env", env, "key", key));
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

    @Override
    public void recoveryPending() {
        if (readState == ReadState.UNAVAILABLE) return;
        readState = ReadState.UNAVAILABLE;
        if (policy == null) {
            status("waiting for a confirmed configuration from the server.");
        } else {
            status("configuration temporarily unavailable. " + lastUsableLimit(policy));
        }
    }

    @Override
    public void accept(String label, ConfigClient.FetchResult result) throws JsonProcessingException {
        if (result.fromCache() && !result.notModified()) {
            recoveryPending();
            return;
        }
        Policy retained = policy;
        Policy candidate = selectPolicy(json.readTree(result.body()).get("data"));
        boolean keepCurrent = candidate.error() != null && retained != null && retained.error() == null;
        if (!keepCurrent) {
            policy = candidate;
        }
        print("Export policy ", candidate.error() == null
                ? Map.of("version", candidate.version(), "limit", candidate.limit())
                : Map.of("error", candidate.error()));
        if (candidate.error() != null) {
            if (readState != ReadState.REJECTED || !result.notModified()) {
                String problem = candidate.version() > 0
                        ? "configuration version " + candidate.version() + " has an invalid export limit. "
                          + "Enter digits for a value from 1 to " + Integer.MAX_VALUE + ". "
                        : "the returned configuration is unusable (" + candidate.error() + "). ";
                status(problem + lastUsableLimit(policy));
            }
            readState = ReadState.REJECTED;
        } else {
            if (readState == ReadState.UNAVAILABLE || readState == ReadState.REJECTED) {
                status("configuration confirmed. Using " + describe(candidate) + ".");
            }
            readState = ReadState.CONFIRMED;
        }
        firstRead.countDown();
    }

    private void status(String message) {
        output.println("Export status: " + message);
    }

    private static String lastUsableLimit(Policy current) {
        if (current.error() != null) return "No usable limit. Batches return an error.";
        return "Using last usable " + describe(current) + ".";
    }

    private static String describe(Policy current) {
        return "version " + current.version() + " (limit " + current.limit() + ")";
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
            return new Policy(version.longValue(), 0, "export limit must be a positive integer");
        }
        return Policy.rejected("export key missing");
    }

    void exportLines(InputStream input) throws IOException, InterruptedException {
        var reader = new BufferedReader(new InputStreamReader(input, StandardCharsets.UTF_8));
        // A UTF-8 file may start with a BOM before any JSON content.
        reader.mark(1);
        if (reader.read() != '\uFEFF') {
            reader.reset();
        }

        String line;
        while ((line = reader.readLine()) != null) {
            firstRead.await();
            print("Export result ", export(line, policy));
        }
    }

    private Map<String, ?> export(String line, Policy snapshot) throws InterruptedException {
        if (snapshot.error() != null) return Map.of("error", snapshot.error());
        JsonNode input;
        try {
            input = json.readTree(line);
        } catch (JsonProcessingException malformed) {
            return invalidBatch();
        }
        if (input == null) return invalidBatch();
        JsonNode ids = deduplication == null ? input : input.path("ids");
        if (!ids.isArray()) return invalidBatch();
        for (JsonNode id : ids) {
            if (!id.isTextual()) return invalidBatch();
        }
        if (deduplication == null) {
            return Map.of("version", snapshot.version(), "ids", selectIds(ids, snapshot.limit(), false));
        }

        String userId = input.path("userId").textValue();
        if (userId == null || userId.isBlank() || userId.length() > 200) {
            return Map.of("error", "expected a nonblank userId of at most 200 characters");
        }
        var decision = deduplication.evaluate(userId);
        return Map.of("version", snapshot.version(), "ids", selectIds(ids, snapshot.limit(), decision.enabled()),
                "deduplication", decision);
    }

    private Map<String, String> invalidBatch() {
        return Map.of("error", deduplication == null ? "expected a JSON array of string IDs"
                : "expected a JSON object with userId and an ids array of strings");
    }

    private static List<String> selectIds(JsonNode ids, int limit, boolean deduplicate) {
        var selected = new ArrayList<String>();
        Set<String> seen = deduplicate ? new HashSet<>() : null;
        for (var id : ids) {
            String value = id.textValue();
            if (seen == null || seen.add(value)) {
                selected.add(value);
                if (selected.size() == limit) break;
            }
        }
        return selected;
    }

    private void print(String prefix, Map<String, ?> fields) throws JsonProcessingException {
        String line = prefix + writer.writeValueAsString(fields) + System.lineSeparator();
        output.writeBytes(line.getBytes(StandardCharsets.UTF_8));
        if (output.checkError()) throw new OutputFailure();
    }

    static final class OutputFailure extends UncheckedIOException {
        private OutputFailure() {
            super(new IOException("could not write export output"));
        }
    }

    private enum ReadState { INITIAL, CONFIRMED, UNAVAILABLE, REJECTED }

    private record Policy(long version, int limit, String error) {
        static Policy rejected(String reason) { return new Policy(0, 0, reason); }
    }
}
