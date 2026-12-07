package com.example.democlient;

import com.fasterxml.jackson.core.JsonProcessingException;

import java.util.concurrent.TimeUnit;
import java.util.function.LongFunction;
import java.util.function.LongSupplier;

final class WatchSession {

    private static final int IDLE_POLLS_PER_RECHECK = 2;

    private final ConfigClient client;
    private final String configUrl;
    private final LongFunction<String> watchUrl;
    private final Timing timing;
    private final boolean recheckOnIdle;
    private final ConfigOutput output;

    private Long observedRevision;
    private Long confirmedCursor;
    private boolean pendingSync = true;
    private int idlePollsSinceRead;
    private ConfigClient.FetchResult currentConfig;

    private Long recoveryStartedAt;
    private HttpRequestFailedException lastFailure;
    private HttpRequestFailedException lastRequestFailure;
    private String lastHttpTraceId;
    private RecoveryWarning lastRecoveryWarning;
    private long suppressedRecoveryWarnings;
    private String terminalFailureStage;

    WatchSession(ConfigClient client, String configUrl, LongFunction<String> watchUrl,
                 Timing timing, boolean recheckOnIdle, ConfigOutput output) {
        this.client = client;
        this.configUrl = configUrl;
        this.watchUrl = watchUrl;
        this.timing = timing;
        this.recheckOnIdle = recheckOnIdle;
        this.output = output;
    }

    void run(int rounds) throws InterruptedException, JsonProcessingException {
        runRounds(rounds);
    }

    void runUntilCancelled() throws InterruptedException, JsonProcessingException {
        runRounds(null);
    }

    private void runRounds(Integer rounds) throws InterruptedException, JsonProcessingException {
        terminalFailureStage = null;
        try {
            try {
                read("initial fetch");
            } catch (HttpRequestFailedException failure) {
                waitToRetry("initial-fetch", failure);
            }

            System.out.println("\nWatching config changes (long polling) ...");
            String count = rounds == null ? "" : "/" + rounds;
            for (long completed = 0; rounds == null || completed < rounds; completed++) {
                completeRound();
                System.out.println("Watch round " + (completed + 1) + count + " complete: "
                        + progress() + recoverySummary());
                recoveryStartedAt = null;
                lastFailure = null;
                lastRequestFailure = null;
                lastHttpTraceId = null;
                lastRecoveryWarning = null;
                suppressedRecoveryWarnings = 0;
            }
            reportEnd("completed", null);
        } catch (InterruptedException cancelled) {
            Thread.currentThread().interrupt();
            reportEnd("cancelled", cancelled);
            throw cancelled;
        } catch (RecoveryBudgetExhausted exhausted) {
            reportEnd("recovery-budget-exhausted", lastFailure);
            throw exhausted;
        } catch (RuntimeException failure) {
            reportEnd("terminal-error", failure);
            throw failure;
        }
    }

    private void completeRound() throws InterruptedException, JsonProcessingException {
        boolean observedThisRound = false;
        while (true) {
            try {
                if (!observedThisRound) {
                    beforeRequest();
                    long since = confirmedCursor == null ? 0 : confirmedCursor;
                    var observation = client.observeWatch(watchUrl.apply(since));
                    ReliableHttp.checkInterrupted();
                    observedRevision = observation.latestVersion();
                    observedThisRound = true;
                    // After an interruption, the same revision may refer to different configuration.
                    pendingSync = confirmedCursor == null || recoveryStartedAt != null
                            || observation.retried() || observation.changed() || observedRevision < confirmedCursor;
                    if (!pendingSync && recheckOnIdle) {
                        pendingSync = ++idlePollsSinceRead == IDLE_POLLS_PER_RECHECK;
                    }
                    System.out.println("watch result: changed=" + observation.changed()
                            + ", latestVersion=" + observedRevision + ", " + progress());
                    if (!pendingSync) {
                        return;
                    }
                }

                beforeRequest();
                read("watch refresh");
                ReliableHttp.checkInterrupted();
                // The list carries no revision. This read can only confirm the earlier observation.
                confirmedCursor = observedRevision;
                pendingSync = false;
                idlePollsSinceRead = 0;
                return;
            } catch (HttpRequestFailedException failure) {
                waitToRetry(observedThisRound ? "watch-refresh" : "watch-poll", failure);
            }
        }
    }

    private void read(String label) throws InterruptedException, JsonProcessingException {
        var read = client.readConfigs(configUrl);
        ReliableHttp.checkInterrupted();
        currentConfig = read.result();
        output.accept(label, currentConfig);
        if (read.fallbackFailure() != null) {
            System.out.println("Using stale configuration; waiting to sync.");
            throw read.fallbackFailure();
        }
    }

    private void beforeRequest() throws InterruptedException {
        ReliableHttp.checkInterrupted();
        if (recoveryStartedAt != null) {
            remainingNanos();
        }
    }

    private void waitToRetry(String stage, HttpRequestFailedException failure) throws InterruptedException {
        ReliableHttp.checkInterrupted();
        if (!failure.isRecoverable()) {
            terminalFailureStage = stage;
            throw failure;
        }

        if (recoveryStartedAt == null) {
            recoveryStartedAt = timing.nanoTime().getAsLong();
            output.recoveryPending();
        }
        lastFailure = failure;
        if (!failure.isCircuitOpen()) {
            lastRequestFailure = failure;
        }
        if (failure.getStatusCode() != null) {
            lastHttpTraceId = failure.traceId();
        }
        reportRecoveryWarning(stage, failure);
        timing.sleeper().sleepNanos(Math.min(timing.retryIntervalNanos(), remainingNanos()));
    }

    private void reportRecoveryWarning(String stage, HttpRequestFailedException failure) {
        var warning = new RecoveryWarning(stage, progress(), failure.displayMessage());
        if (warning.equals(lastRecoveryWarning)) {
            suppressedRecoveryWarnings++;
            return;
        }
        lastRecoveryWarning = warning;
        System.out.println("WARN: Watch recovery pending (" + warning.stage().replace('-', ' ') + "): " + warning.progress()
                + recoveryTime() + ", failure=" + warning.failure());
    }

    private long remainingNanos() {
        long remaining = timing.timeoutNanos() - elapsedNanos();
        if (remaining <= 0) {
            throw new RecoveryBudgetExhausted(lastFailure);
        }
        return remaining;
    }

    private long elapsedNanos() {
        return timing.nanoTime().getAsLong() - recoveryStartedAt;
    }

    private String recoveryTime() {
        return recoveryStartedAt == null ? "" : ", recoveryElapsedMs=" + TimeUnit.NANOSECONDS.toMillis(elapsedNanos());
    }

    private String recoverySummary() {
        return recoveryTime() + (suppressedRecoveryWarnings == 0 ? ""
                : ", suppressedRecoveryWarnings=" + suppressedRecoveryWarnings);
    }

    private String progress() {
        return "observedRevision=" + (observedRevision == null ? "unknown" : observedRevision)
                + ", confirmedCursor=" + (confirmedCursor == null ? "unconfirmed" : confirmedCursor)
                + ", pendingSync=" + pendingSync
                + ", source=" + (currentConfig == null ? "none" : currentConfig.source());
    }

    private void reportEnd(String reason, Throwable failure) {
        String recoveryDetails = "";
        if ("recovery-budget-exhausted".equals(reason) && failure instanceof HttpRequestFailedException http) {
            if (http.isCircuitOpen() && lastRequestFailure != null) {
                recoveryDetails = ", lastRequestFailure=" + lastRequestFailure.displayMessageWithoutTrace();
            }
            if (http.traceId() == null && lastHttpTraceId != null) {
                recoveryDetails += ", lastHttpTraceId=" + lastHttpTraceId;
            }
        }
        System.out.println("Watch ended: reason=" + reason + ", " + progress() + recoverySummary()
                + (failure == null ? "" : ", failure=" + HttpRequestFailedException.displayMessage(failure))
                + (terminalFailureStage == null ? "" : ", failureStage=" + terminalFailureStage)
                + recoveryDetails);
        if (terminalFailureStage != null && failure instanceof HttpRequestFailedException http
                && Integer.valueOf(429).equals(http.getStatusCode())) {
            String hint = switch (terminalFailureStage) {
                case "initial-fetch" -> "HTTP 429 while reading the initial configuration. Wait briefly before "
                        + "restarting. If several clients are starting together, start them one at a time.";
                case "watch-refresh" -> "HTTP 429 while reading configuration after a Watch response. "
                        + "Wait briefly, then restart the client to read the current configuration.";
                case "watch-poll" -> "HTTP 429 while waiting for configuration changes. Requests may be arriving "
                        + "too fast, or the server's Watch waiting slots may be full. Wait briefly before restarting.";
                default -> "HTTP 429 while watching configuration. Wait briefly before restarting.";
            };
            System.out.println(hint + (http.traceId() == null ? "" : " Use the trace ID above to check the server log."));
        }
    }

    private record RecoveryWarning(String stage, String progress, String failure) {}

    record Timing(long timeoutNanos, long retryIntervalNanos, LongSupplier nanoTime, Sleeper sleeper) {
        Timing {
            if (timeoutNanos <= 0 || retryIntervalNanos <= 0) {
                throw new IllegalArgumentException("Watch recovery timeout and retry interval must be positive");
            }
        }

        static Timing fromSettings(long timeoutSeconds, long intervalMs) {
            try {
                return new Timing(Math.multiplyExact(timeoutSeconds, 1_000_000_000L),
                        Math.multiplyExact(intervalMs, 1_000_000L), System::nanoTime, TimeUnit.NANOSECONDS::sleep);
            } catch (ArithmeticException cause) {
                throw new IllegalArgumentException("Watch recovery timeout or retry interval exceeds nanosecond range", cause);
            }
        }
    }

    @FunctionalInterface
    interface Sleeper {
        void sleepNanos(long nanos) throws InterruptedException;
    }

    @FunctionalInterface
    interface ConfigOutput {
        void accept(String label, ConfigClient.FetchResult result) throws JsonProcessingException;

        default void recoveryPending() {}
    }

    private static final class RecoveryBudgetExhausted extends RuntimeException {
        RecoveryBudgetExhausted(HttpRequestFailedException lastFailure) {
            super("Watch recovery budget exhausted", lastFailure);
        }
    }
}
