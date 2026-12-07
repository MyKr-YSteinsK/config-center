package com.example.configcenter;

import com.example.configcenter.dto.request.UpsertConfigRequest;
import com.example.configcenter.service.ConfigService;
import com.example.configcenter.service.ConfigWatchNotifier;
import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.extension.ExtendWith;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.boot.test.system.CapturedOutput;
import org.springframework.boot.test.system.OutputCaptureExtension;
import org.springframework.boot.test.web.client.TestRestTemplate;
import org.springframework.boot.test.web.server.LocalServerPort;
import org.springframework.context.annotation.Import;
import org.springframework.test.context.ActiveProfiles;

import java.io.BufferedWriter;
import java.io.IOException;
import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.time.Duration;
import java.util.ArrayList;
import java.util.List;
import java.util.Locale;
import java.util.Map;
import java.util.Objects;
import java.util.concurrent.TimeUnit;
import java.util.function.Predicate;
import java.util.regex.Pattern;

import static org.awaitility.Awaitility.await;
import static org.junit.jupiter.api.Assertions.assertArrayEquals;
import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertTrue;

// Surefire runs this scenario explicitly after the client JAR has been packaged.
@SpringBootTest(webEnvironment = SpringBootTest.WebEnvironment.RANDOM_PORT,
        properties = {"server.address=127.0.0.1", "rate-limit.enabled=false"})
@ActiveProfiles("test")
@Import(WatchReplyFault.class)
@ExtendWith(OutputCaptureExtension.class)
class ConfigWatchExport500Scenario {
    private static final String APP = "watch-export-500";
    private static final String ENV = "dev";
    private static final String KEY = "export.limit";
    private static final String EXPORT_RESULT = "Export result ";
    private static final Pattern FAILED_TRACE = Pattern.compile("HTTP_500 after 3 attempts, traceId=([0-9a-f]{32})$");
    private static final List<String> RECORDS = List.of("record-14", "record-03", "record-12", "record-07", "record-01",
            "record-15", "record-04", "record-09", "record-11", "record-02", "record-10", "record-13", "record-06",
            "record-08", "record-05");

    @LocalServerPort
    private int port;
    @Autowired
    private ConfigService configs;
    @Autowired
    private ConfigWatchNotifier notifier;
    @Autowired
    private WatchReplyFault fault;
    @Autowired
    private TestRestTemplate http;
    @Autowired
    private ObjectMapper json;

    @Test
    void sameExporterKeepsConfirmedLimitAndRecoversAfterRealWatch500s(CapturedOutput output) throws Exception {
        var run = Files.createTempDirectory(Files.createDirectories(Path.of("target")), "watch-export-500-").toAbsolutePath();
        var log = run.resolve("client.log");
        var cache = run.resolve(".config-center-client-cache-exact-v1.json");
        saveLimit(APP, 10, null, 1);
        Process client = startClient(APP, run, log);

        try {
            try (var batches = client.outputWriter(StandardCharsets.UTF_8)) {
                awaitRevision(log, 1);
                expectExport(batches, log, 1, 1, 10);
                byte[] v1Cache = Files.readAllBytes(cache);
                await().atMost(Duration.ofSeconds(7)).until(() -> notifier.pendingWaiterCount() == 1);

                fault.failChangedReplies(APP, ENV);
                saveLimit(APP, 20, 1L, 2);
                await500Trace(log, output);
                assertCurrent(APP, 2, "20");
                expectExport(batches, log, 2, 1, 10);
                assertArrayEquals(v1Cache, Files.readAllBytes(cache));

                fault.restoreReplies();
                String recovered = awaitRevision(log, 2);
                assertTrue(recovered.contains("source=http-200, recoveryElapsedMs="), recovered);
                expectExport(batches, log, 3, 2, 15);
                assertCurrent(APP, 2, "20");

                saveLimit(APP, 7, 2L, 3);
                awaitRevision(log, 3);
                expectExport(batches, log, 4, 3, 7);
                assertCurrent(APP, 3, "7");
            }
            assertTrue(client.waitFor(15, TimeUnit.SECONDS), "Exporter did not exit after EOF: " + log);
            assertEquals(0, client.exitValue(), log::toString);
            assertEquals(4, lines(log).filter(line -> line.startsWith(EXPORT_RESULT)).count());
            awaitNoWaiters();
        } finally {
            fault.restoreReplies();
            stopIfRunning(client);
        }
    }

    @Test
    void exporterExhaustsRecoveryAndRestartsWithLatestLimit(CapturedOutput output) throws Exception {
        String app = APP + "-persistent";
        var run = Files.createTempDirectory(Files.createDirectories(Path.of("target")), "watch-export-500-persistent-")
                .toAbsolutePath();
        var log = run.resolve("client.log");
        var restartLog = run.resolve("restart.log");
        var cache = run.resolve(".config-center-client-cache-exact-v1.json");
        // End the recovery window while the Watch circuit breaker is still open.
        String recoveryWindow = "--demo.watch.recoveryTimeoutSeconds=3";
        saveLimit(app, 10, null, 1);
        Process client = startClient(app, run, log, recoveryWindow);
        String lastResponseTrace;
        String ended;
        try (var batches = client.outputWriter(StandardCharsets.UTF_8)) {
            awaitRevision(log, 1);
            expectExport(batches, log, 1, 1, 10);
            byte[] v1Cache = Files.readAllBytes(cache);
            await().atMost(Duration.ofSeconds(7)).until(() -> notifier.pendingWaiterCount() == 1);

            fault.failChangedReplies(app, ENV);
            saveLimit(app, 20, 1L, 2);
            lastResponseTrace = await500Trace(log, output);
            expectExport(batches, log, 2, 1, 10);
            ended = awaitLine(log, line -> line.startsWith("Watch ended: reason=recovery-budget-exhausted"));
            assertTrue(ended.contains("observedRevision=1, confirmedCursor=1, pendingSync=false"), ended);
            assertTrue(ended.contains(", failure=CIRCUIT_OPEN: state=OPEN"), ended);
            assertTrue(ended.contains(", lastRequestFailure=HTTP_500 after 3 attempts"), ended);
            assertTrue(client.waitFor(15, TimeUnit.SECONDS), "Exporter did not stop with input open: " + log);
            assertEquals(1, client.exitValue(), log::toString);
            assertEquals(3, fault.failedReplies().size());
            assertArrayEquals(v1Cache, Files.readAllBytes(cache));
            assertCurrent(app, 2, "20");
            awaitNoWaiters();
            System.out.println("Exporter stopped with exit 1 and the original cache: " + ended);
        } finally {
            fault.restoreReplies();
            stopIfRunning(client);
        }

        Process restarted = startClient(app, run, restartLog, recoveryWindow);
        try {
            try (var batches = restarted.outputWriter(StandardCharsets.UTF_8)) {
                awaitRevision(restartLog, 2);
                expectExport(batches, restartLog, 1, 2, 15);
            }
            assertTrue(restarted.waitFor(15, TimeUnit.SECONDS), "Restarted exporter did not exit: " + restartLog);
            assertEquals(0, restarted.exitValue(), restartLog::toString);
            awaitNoWaiters();
            assertCurrent(app, 2, "20");
            var entry = json.readTree(cache.toFile()).path("http://127.0.0.1:" + port + "/api/configs?app=" + app + "&env=" + ENV);
            var saved = json.readTree(entry.path("body").asText()).path("data").path(0);
            assertEquals(2, saved.path("version").asInt());
            assertEquals("20", saved.path("value").asText());
            System.out.println("Restarted exporter refreshed the same cache to v2 and exited normally.");
        } finally {
            stopIfRunning(restarted);
        }

        assertTrue(ended.endsWith(", lastHttpTraceId=" + lastResponseTrace), ended);
    }

    private Process startClient(String app, Path run, Path log, String... overrides) throws IOException {
        var jar = Path.of("..", "config-center-client", "target", "config-center-client-1.0.0.jar").toAbsolutePath().normalize();
        assertTrue(Files.isRegularFile(jar), "Package the client JAR first: " + jar);
        String executable = System.getProperty("os.name").toLowerCase(Locale.ROOT).startsWith("windows") ? "java.exe" : "java";
        var java = Path.of(System.getProperty("java.home"), "bin", executable);
        var command = new ArrayList<>(List.of(java.toString(), "-Duser.home=" + run, "-Djava.io.tmpdir=" + run,
                "-Dfile.encoding=UTF-8", "-jar", jar.toString(), "--spring.config.location=classpath:/",
                "--demo.baseUrl=http://127.0.0.1:" + port, "--demo.app=" + app, "--demo.env=" + ENV,
                "--demo.export.key=" + KEY, "--demo.watch.timeoutSeconds=2"));
        command.addAll(List.of(overrides));
        var builder = new ProcessBuilder(command);
        builder.environment().keySet().removeIf(name -> {
            String key = name.toUpperCase(Locale.ROOT);
            return key.startsWith("SPRING_") || key.startsWith("DEMO_") || key.equals("JAVA_TOOL_OPTIONS")
                    || key.equals("JDK_JAVA_OPTIONS") || key.equals("_JAVA_OPTIONS");
        });
        Process client = builder.directory(run.toFile()).redirectErrorStream(true).redirectOutput(log.toFile()).start();
        System.out.println("Java exporter PID " + client.pid() + ", logs at " + log);
        return client;
    }

    private void saveLimit(String app, int value, Long expectedVersion, int version) {
        var intent = new UpsertConfigRequest();
        intent.setApp(app);
        intent.setEnv(ENV);
        intent.setKey(KEY);
        intent.setValue(Integer.toString(value));
        intent.setExpectedVersion(expectedVersion);
        assertEquals(version, configs.upsert(intent).getVersion());
    }

    private void assertCurrent(String app, int version, String value) {
        JsonNode current = http.getForObject("/api/configs/" + KEY + "?app=" + app + "&env=" + ENV, JsonNode.class).path("data");
        assertEquals(version, current.path("version").asInt());
        assertEquals(value, current.path("value").asText());
    }

    private String await500Trace(Path log, CapturedOutput output) {
        String warning = awaitLine(log, line -> line.startsWith("WARN: Watch recovery pending (watch poll):")
                && line.contains("HTTP_500 after 3 attempts"));
        assertTrue(warning.contains("observedRevision=1, confirmedCursor=1, pendingSync=false"), warning);
        var trace = FAILED_TRACE.matcher(warning);
        assertTrue(trace.find(), warning);
        var replies = fault.failedReplies();
        assertTrue(replies.size() >= 3, replies::toString);
        var firstAttempts = replies.subList(0, 3);
        assertEquals(3, firstAttempts.stream().map(WatchReplyFault.FailedReply::headerTrace).distinct().count());
        String serverLogs = output.getAll();
        for (var reply : firstAttempts) {
            assertEquals("1", reply.sinceVersion());
            assertEquals(500, reply.status());
            assertEquals(5000, reply.code());
            assertTrue(reply.headerTrace() != null && !reply.headerTrace().isBlank(), reply::toString);
            assertEquals(reply.headerTrace(), reply.bodyTrace());
            assertTrue(serverLogs.contains("Unhandled server exception, traceId=" + reply.headerTrace()), reply::toString);
        }
        assertEquals(firstAttempts.get(2).headerTrace(), trace.group(1));
        System.out.println("Exporter warning matched the third HTTP 500 and server log, traceId=" + trace.group(1));
        return trace.group(1);
    }

    private void awaitNoWaiters() {
        await().atMost(Duration.ofSeconds(8)).until(() -> notifier.pendingWaiterCount() == 0);
        assertEquals(0, notifier.pendingNamespaceCount());
    }

    private static void stopIfRunning(Process client) throws InterruptedException {
        if (client.isAlive()) {
            client.destroyForcibly();
            client.waitFor(10, TimeUnit.SECONDS);
        }
    }

    private void expectExport(BufferedWriter input, Path log, int batch, int version, int limit) throws Exception {
        input.write(json.writeValueAsString(RECORDS));
        input.newLine();
        input.flush();
        String line = await("export batch " + batch + " in " + log).atMost(Duration.ofSeconds(15)).until(
                () -> lines(log).filter(row -> row.startsWith(EXPORT_RESULT)).skip(batch - 1L).findFirst().orElse(null),
                Objects::nonNull);
        assertEquals(json.valueToTree(Map.of("version", version, "ids", RECORDS.subList(0, limit))),
                json.readTree(line.substring(EXPORT_RESULT.length())));
        System.out.println("Export batch " + batch + " used v" + version + " and returned " + limit + " records.");
    }

    private static String awaitRevision(Path log, int revision) {
        var progress = "observedRevision=" + revision + ", confirmedCursor=" + revision + ", pendingSync=false";
        return awaitLine(log, line -> line.startsWith("Watch round ") && line.contains(progress));
    }

    private static String awaitLine(Path log, Predicate<String> matches) {
        return await("matching Watch event in " + log).atMost(Duration.ofSeconds(25)).until(
                () -> lines(log).filter(matches).findFirst().orElse(null), Objects::nonNull);
    }

    private static java.util.stream.Stream<String> lines(Path log) throws IOException {
        String text = new String(Files.readAllBytes(log), StandardCharsets.UTF_8);
        return text.substring(0, text.lastIndexOf('\n') + 1).lines();
    }
}
