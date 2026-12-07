package com.example.democlient;

import com.fasterxml.jackson.databind.ObjectMapper;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.extension.ExtendWith;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.CsvSource;
import org.junit.jupiter.params.provider.ValueSource;
import org.springframework.boot.test.system.CapturedOutput;
import org.springframework.boot.test.system.OutputCaptureExtension;
import org.springframework.http.ResponseEntity;
import org.springframework.test.util.ReflectionTestUtils;
import org.springframework.web.client.ResourceAccessException;

import java.net.SocketTimeoutException;
import java.util.ArrayDeque;
import java.util.ArrayList;
import java.util.List;
import java.util.Map;
import java.util.Queue;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicLong;
import java.util.function.Supplier;

import static org.assertj.core.api.Assertions.assertThat;
import static org.junit.jupiter.api.Assertions.assertThrows;

@ExtendWith(OutputCaptureExtension.class)
class WatchCliTest {
    private static final String BASE_URL = "http://127.0.0.1:8080";
    private static final String CONFIG_URL = BASE_URL + "/api/configs?app=app&env=dev";
    private static final String OLD = body("old");
    private static final String NEW = body("new");
    private static final String EMPTY = "{\"code\":0,\"data\":[]}";

    @Test
    void oneWriteIsAppliedAfterRefreshFailureBeforeNextWatch(CapturedOutput output) throws Exception {
        Fixture cli = new Fixture();
        cli.initiallyConfirmOldConfig(1);
        cli.watch(true, 2);
        cli.list(offline());
        cli.list(() -> { throw HttpRequestFailedException.circuitOpen("state=OPEN"); });
        cli.list(config("new", NEW));
        cli.watch(false, 2);

        cli.run(3);

        assertThat(cli.cursors).containsExactly(0L, 1L, 2L);
        assertThat(cli.configTimes).containsExactly(0L, 0L, 0L, 300L, 600L);
        assertThat(cli.cached().body).isEqualTo(NEW);
        assertThat(output).containsSubsequence(
                "Using stale configuration", "observedRevision=2, confirmedCursor=1, pendingSync=true",
                "WARN: Watch recovery pending (watch refresh):", "CIRCUIT_OPEN",
                "Watch round 2/3 complete: observedRevision=2, confirmedCursor=2, pendingSync=false",
                "Watch round 3/3 complete", "cacheHit=2, etag304=1");
    }

    @Test
    void persistentWatchFailureFailsTheCliInsteadOfContinuingToEvaluation(CapturedOutput output) {
        Fixture cli = new Fixture();
        cli.list(config("old", OLD));
        for (int attempt = 0; attempt < 4; attempt++) {
            cli.watches.add(offline());
        }

        assertThrows(RuntimeException.class, () -> cli.run(1));

        assertThat(cli.watchTimes).containsExactly(0L, 300L, 600L, 900L);
        assertThat(cli.sleeps).containsExactly(300L, 300L, 300L, 100L);
        assertThat(cli.cursors).containsExactly(0L, 0L, 0L, 0L);
        assertThat(output.getOut().lines().filter(line -> line.startsWith("WARN: Watch recovery pending")))
                .containsExactly("WARN: Watch recovery pending (watch poll): observedRevision=unknown, "
                        + "confirmedCursor=unconfirmed, pendingSync=true, source=http-200, "
                        + "recoveryElapsedMs=0, failure=HTTP_503");
        assertThat(output).contains("reason=recovery-budget-exhausted",
                        "recoveryElapsedMs=1000, suppressedRecoveryWarnings=3, failure=HTTP_503")
                .doesNotContain("Evaluating feature...", "failureStage=", "lastRequestFailure=");
    }

    @Test
    void aConfirmedRoundResetsTheWarningEvenWhenTheRevisionAndFailureAreTheSame(CapturedOutput output)
            throws Exception {
        Fixture cli = new Fixture();
        cli.initiallyConfirmOldConfig(1);
        for (int recovery = 0; recovery < 2; recovery++) {
            cli.watches.add(offline());
            cli.watches.add(offline());
            cli.watch(false, 1);
            cli.list(ResponseEntity.status(304).eTag("W/\"old\"").build());
        }

        cli.run(3);

        assertThat(cli.cursors).containsExactly(0L, 1L, 1L, 1L, 1L, 1L, 1L);
        assertThat(cli.watchTimes).containsExactly(0L, 0L, 300L, 600L, 600L, 900L, 1200L);
        assertThat(cli.configTimes).containsExactly(0L, 0L, 600L, 1200L);
        assertThat(cli.cached().body).isEqualTo(OLD);
        String progress = "observedRevision=1, confirmedCursor=1, pendingSync=false, source=etag-304";
        String warning = "WARN: Watch recovery pending (watch poll): " + progress + ", recoveryElapsedMs=0, failure=HTTP_503";
        String recovered = " complete: " + progress + ", recoveryElapsedMs=600, suppressedRecoveryWarnings=1";
        assertThat(output.getOut().lines().filter(line -> line.startsWith("WARN: Watch recovery pending")
                        || line.contains("suppressedRecoveryWarnings=")))
                .containsExactly(warning, "Watch round 2/3" + recovered, warning, "Watch round 3/3" + recovered);
    }

    @ParameterizedTest
    @ValueSource(booleans = {false, true})
    void persistentBreakerRejectionsKeepTheLatestRequestFailure(boolean traceAvailable, CapturedOutput output) {
        Fixture cli = new Fixture();
        cli.initiallyConfirmOldConfig(1);
        cli.watch(true, 2);
        cli.list(tracedFailure(503, "older-server-error"));
        cli.list(traceAvailable ? tracedFailure(503, "latest-server-error") : offline());
        for (int attempt = 0; attempt < 2; attempt++) {
            cli.list(() -> { throw HttpRequestFailedException.circuitOpen("state=OPEN"); });
        }

        assertThrows(RuntimeException.class, () -> cli.run(2));

        assertThat(cli.configTimes).containsExactly(0L, 0L, 0L, 300L, 600L, 900L);
        assertThat(output.getOut().lines().filter(line -> line.startsWith("WARN: Watch recovery pending"))
                .map(line -> line.substring(line.indexOf(", failure=") + ", failure=".length())))
                .containsExactly("HTTP_503, traceId=older-server-error",
                        traceAvailable ? "HTTP_503, traceId=latest-server-error" : "HTTP_503", "CIRCUIT_OPEN: state=OPEN");
        assertThat(output.getOut().lines().filter(line -> line.startsWith("Watch ended:"))).containsExactly(
                "Watch ended: reason=recovery-budget-exhausted, observedRevision=2, confirmedCursor=1, pendingSync=true"
                        + ", source=stale-cache, recoveryElapsedMs=1000, suppressedRecoveryWarnings=1"
                        + ", failure=CIRCUIT_OPEN: state=OPEN"
                        + ", lastRequestFailure=HTTP_503"
                        + (traceAvailable ? ", lastHttpTraceId=latest-server-error" : ""));
    }

    @ParameterizedTest
    @ValueSource(booleans = {false, true})
    void aCompletedRoundClearsThePreviousFailureBeforeAnotherRecovery(boolean timesOut, CapturedOutput output) {
        Fixture cli = new Fixture();
        cli.initiallyConfirmOldConfig(1);
        cli.watches.add(tracedFailure(503, "previous-round-error"));
        cli.watch(true, 2);
        cli.list(config("new", NEW));
        if (timesOut) {
            cli.watches.add(() -> {
                throw new HttpRequestFailedException("Network request failed after 3 attempts (SocketTimeoutException)",
                        true, new ResourceAccessException("request failed", new SocketTimeoutException()));
            });
        }
        for (int attempt = timesOut ? 1 : 0; attempt < 4; attempt++) {
            cli.watches.add(() -> { throw HttpRequestFailedException.circuitOpen("state=OPEN"); });
        }

        assertThrows(RuntimeException.class, () -> cli.run(3));

        assertThat(output).containsSubsequence("traceId=previous-round-error",
                "Watch round 2/3 complete: observedRevision=2, confirmedCursor=2, pendingSync=false");
        assertThat(output.getOut().lines().filter(line -> line.startsWith("Watch ended:"))).containsExactly(
                "Watch ended: reason=recovery-budget-exhausted, observedRevision=2, confirmedCursor=2, pendingSync=false"
                        + ", source=http-200, recoveryElapsedMs=1000, suppressedRecoveryWarnings=" + (timesOut ? 2 : 3)
                        + ", failure=CIRCUIT_OPEN: state=OPEN"
                        + (timesOut ? ", lastRequestFailure=Network request failed after 3 attempts (SocketTimeoutException)"
                            + ". The request timed out before the full response arrived." : ""));
    }

    @Test
    void watchRecoveryDoesNotRestartTheBudgetWhenConfigStillFails(CapturedOutput output) {
        Fixture cli = new Fixture();
        cli.initiallyConfirmOldConfig(1);
        cli.watches.add(offline());
        cli.watches.add(() -> {
            cli.advance(600);
            return observation(true, 2);
        });
        cli.list(offline());

        assertThrows(RuntimeException.class, () -> cli.run(2));

        assertThat(cli.cursors).containsExactly(0L, 1L, 1L);
        assertThat(cli.configTimes).containsExactly(0L, 0L, 900L);
        assertThat(cli.sleeps).containsExactly(300L, 100L);
        assertThat(output).containsSubsequence("WARN: Watch recovery pending (watch poll):", "failure=HTTP_503",
                "WARN: Watch recovery pending (watch refresh):", "failure=HTTP_503",
                "reason=recovery-budget-exhausted, observedRevision=2, confirmedCursor=1, pendingSync=true",
                "recoveryElapsedMs=1000").doesNotContain("suppressedRecoveryWarnings=");
    }

    @Test
    void watchReturningAfterDeadlineCannotStartAnotherRead(CapturedOutput output) {
        Fixture cli = new Fixture();
        cli.initiallyConfirmOldConfig(1);
        cli.watches.add(offline());
        cli.watches.add(() -> {
            cli.advance(800);
            return observation(true, 2);
        });

        assertThrows(RuntimeException.class, () -> cli.run(2));

        assertThat(cli.configTimes).hasSize(2);
        assertThat(output).contains("reason=recovery-budget-exhausted, observedRevision=2, confirmedCursor=1, pendingSync=true",
                "recoveryElapsedMs=1100");
    }

    @ParameterizedTest
    @ValueSource(booleans = {false, true})
    void lateReadConfirmsOnlyWhenTheThreadWasNotCancelled(boolean cancel, CapturedOutput output) throws Exception {
        Fixture cli = new Fixture();
        cli.initiallyConfirmOldConfig(1);
        cli.watch(true, 2);
        cli.list(offline());
        cli.list(() -> {
            cli.advance(900);
            if (cancel) {
                Thread.currentThread().interrupt();
            }
            return config("new", NEW);
        });

        if (cancel) {
            try {
                assertThrows(InterruptedException.class, () -> cli.run(2));
                assertThat(Thread.currentThread().isInterrupted()).isTrue();
            } finally {
                Thread.interrupted();
            }
            assertThat(cli.cached().body).isEqualTo(OLD);
            assertThat(output).contains("reason=cancelled, observedRevision=2, confirmedCursor=1, pendingSync=true")
                    .doesNotContain("Evaluating feature...", "failureStage=");
        } else {
            cli.run(2);
            assertThat(cli.cached().body).isEqualTo(NEW);
            assertThat(output).contains("confirmedCursor=2, pendingSync=false", "recoveryElapsedMs=1200",
                    "Watch ended: reason=completed").doesNotContain("failureStage=");
        }
        assertThat(cli.configTimes).containsExactly(0L, 0L, 0L, 300L);
    }

    @Test
    void cancellingAnOuterWaitPreservesSignalAndStartsNoMoreRequests(CapturedOutput output) {
        Fixture cli = new Fixture();
        cli.initiallyConfirmOldConfig(1);
        cli.watch(true, 2);
        cli.list(offline());
        cli.sleeper = nanos -> { throw new InterruptedException("cancelled wait"); };

        try {
            assertThrows(InterruptedException.class, () -> cli.run(2));
            assertThat(Thread.currentThread().isInterrupted()).isTrue();
        } finally {
            Thread.interrupted();
        }
        assertThat(cli.configTimes).hasSize(3);
        assertThat(cli.cursors).containsExactly(0L, 1L);
        assertThat(output).contains("reason=cancelled, observedRevision=2, confirmedCursor=1, pendingSync=true")
                .doesNotContain("Evaluating feature...", "failureStage=");
    }

    @ParameterizedTest
    @ValueSource(booleans = {false, true})
    void firstEmptyObservationRechecksEvenWhenInitialReadWasStaleOrBeforeAReset(
            boolean staleInitialRead, CapturedOutput output) throws Exception {
        Fixture cli = new Fixture();
        cli.cache.put(CONFIG_URL, "\"old\"", OLD);
        if (staleInitialRead) {
            cli.list(offline());
        } else {
            cli.list(config("old", OLD));
        }
        cli.watch(false, 0);
        cli.list(config("empty", EMPTY));
        cli.watch(false, 0);

        cli.run(2);

        assertThat(cli.cursors).containsExactly(0L, 0L);
        assertThat(cli.configTimes).hasSize(2);
        assertThat(cli.cached().body).isEqualTo(EMPTY);
        assertThat(output).contains("observedRevision=0, confirmedCursor=unconfirmed, pendingSync=true",
                "observedRevision=0, confirmedCursor=0, pendingSync=false", "Watch round 2/2 complete");
    }

    @Test
    void lowerRevisionNeedsAReadThenLaterWritesAreObserved(CapturedOutput output) throws Exception {
        Fixture cli = new Fixture();
        cli.initiallyConfirmOldConfig(7);
        cli.watch(false, 1);
        cli.list(offline());
        cli.list(config("reset", EMPTY));
        cli.watch(true, 2);
        cli.list(config("new", NEW));

        cli.run(3);

        assertThat(cli.cursors).containsExactly(0L, 7L, 1L);
        assertThat(cli.cached().body).isEqualTo(NEW);
        assertThat(output).containsSubsequence("observedRevision=1, confirmedCursor=7, pendingSync=true",
                "observedRevision=1, confirmedCursor=1, pendingSync=false",
                "observedRevision=2, confirmedCursor=2, pendingSync=false");
    }

    @ParameterizedTest
    @ValueSource(booleans = {false, true})
    void recoveredWatchRechecksTheSameRevisionAndThenReturnsToIdlePolling(
            boolean differentContents, CapturedOutput output) throws Exception {
        Fixture cli = new Fixture();
        cli.initiallyConfirmOldConfig(4);
        cli.watches.add(offline());
        cli.watch(false, 4);
        cli.list(offline());
        cli.list(differentContents ? config("new", NEW) : ResponseEntity.status(304).eTag("W/\"old\"").build());
        cli.watch(false, 4);

        cli.run(3);

        assertThat(cli.cursors).containsExactly(0L, 4L, 4L, 4L);
        assertThat(cli.configTimes).containsExactly(0L, 0L, 300L, 600L);
        assertThat(cli.validators).containsExactly(null, "\"old\"", "\"old\"", "\"old\"");
        assertThat(cli.cached().body).isEqualTo(differentContents ? NEW : OLD);
        String source = differentContents ? "http-200" : "etag-304";
        assertThat(output).containsSubsequence("WARN: Watch recovery pending (watch poll):",
                "changed=false, latestVersion=4, observedRevision=4, confirmedCursor=4, pendingSync=true",
                "WARN: Watch recovery pending (watch refresh):",
                "Watch round 2/3 complete: observedRevision=4, confirmedCursor=4, pendingSync=false, source=" + source,
                "Watch round 3/3 complete: observedRevision=4, confirmedCursor=4, pendingSync=false");
    }

    @ParameterizedTest
    @ValueSource(booleans = {false, true})
    void idleRechecksAreOptInAndUseTheExistingValidator(boolean enabled, CapturedOutput output) throws Exception {
        Fixture cli = new Fixture();
        cli.recheckOnIdle = enabled;
        cli.initiallyConfirmOldConfig(4);
        for (int poll = 0; poll < 4; poll++) {
            cli.watch(false, 4);
        }
        if (enabled) {
            cli.list(ResponseEntity.status(304).eTag("W/\"old\"").build());
            cli.list(config("new", NEW));
        }

        cli.run(5);

        assertThat(cli.cursors).containsExactly(0L, 4L, 4L, 4L, 4L);
        assertThat(cli.readAfterWatchAttempts).isEqualTo(enabled ? List.of(0, 1, 3, 5) : List.of(0, 1));
        if (enabled) {
            assertThat(cli.validators).containsExactly(null, "\"old\"", "\"old\"", "\"old\"");
        }
        assertThat(cli.cached().body).isEqualTo(enabled ? NEW : OLD);
        assertThat(output).contains("reason=completed, observedRevision=4, confirmedCursor=4, pendingSync=false");
    }

    @Test
    void changeAndWatchRecoveryEachResetTheIdleCount(CapturedOutput output) throws Exception {
        Fixture cli = new Fixture();
        cli.recheckOnIdle = true;
        cli.initiallyConfirmOldConfig(4);
        cli.watch(false, 4);
        cli.watch(true, 5);
        cli.list(config("new", NEW));
        cli.watch(false, 5);
        cli.watches.add(offline());
        cli.watch(false, 5);
        cli.list(ResponseEntity.status(304).eTag("\"new\"").build());
        cli.watch(false, 5);
        cli.watch(false, 5);
        cli.list(ResponseEntity.status(304).eTag("\"new\"").build());

        cli.run(7);

        assertThat(cli.cursors).containsExactly(0L, 4L, 4L, 5L, 5L, 5L, 5L, 5L);
        assertThat(cli.readAfterWatchAttempts).containsExactly(0, 1, 3, 6, 8);
        assertThat(cli.validators).containsExactly(null, "\"old\"", "\"old\"", "\"new\"", "\"new\"");
        assertThat(output).contains("WARN: Watch recovery pending (watch poll):");
    }

    @Test
    void failedIdleRecheckRetriesTheListAndKeepsTheLastConfirmedConfiguration(CapturedOutput output)
            throws Exception {
        Fixture cli = new Fixture();
        cli.recheckOnIdle = true;
        cli.initiallyConfirmOldConfig(4);
        cli.watch(false, 4);
        cli.watch(false, 4);
        cli.list(offline());
        cli.list(() -> {
            assertThat(cli.cached().body).isEqualTo(OLD);
            return config("new", NEW);
        });
        cli.watch(false, 4);

        cli.run(4);

        assertThat(cli.readAfterWatchAttempts).containsExactly(0, 1, 3, 3);
        assertThat(cli.validators).containsExactly(null, "\"old\"", "\"old\"", "\"old\"");
        assertThat(cli.cached().body).isEqualTo(NEW);
        assertThat(output).containsSubsequence("WARN: Watch recovery pending (watch refresh):",
                "observedRevision=4, confirmedCursor=4, pendingSync=true, source=stale-cache",
                "Watch round 3/4 complete: observedRevision=4, confirmedCursor=4, pendingSync=false, source=http-200");
    }

    @Test
    void concurrentWritesDoNotAdvanceTheCursorBeyondTheEvidence(CapturedOutput output) throws Exception {
        Fixture cli = new Fixture();
        cli.list(config("old", OLD));
        AtomicLong serverRevision = new AtomicLong(1);
        cli.watches.add(() -> {
            long observed = serverRevision.getAndIncrement(); // Write 2 after taking the Watch observation.
            return observation(true, observed);
        });
        cli.list(() -> {
            long readRevision = serverRevision.getAndIncrement(); // Write 3 after taking the list snapshot.
            return config("second", body("value-at-" + readRevision));
        });
        cli.watches.add(() -> observation(true, serverRevision.get()));
        cli.list(config("third", body("value-at-3")));
        cli.watch(false, 3);

        cli.run(3);

        assertThat(cli.cursors).containsExactly(0L, 1L, 3L);
        assertThat(output).containsSubsequence("value-at-2", "observedRevision=1, confirmedCursor=1",
                "value-at-3", "observedRevision=3, confirmedCursor=3");
        assertThat(cli.configTimes).hasSize(3);
    }

    @ParameterizedTest
    @CsvSource({"400,watch-poll", "403,watch-refresh", "404,watch-refresh",
            "429,initial-fetch", "429,watch-poll", "429,watch-refresh"})
    void terminalClientErrorsStopWithoutRecovery(int status, String stage, CapturedOutput output) {
        Fixture cli = new Fixture();
        String message = status == 429 ? "HTTP_429_TOO_MANY_REQUESTS" : "HTTP_" + status;
        String trace = "trace-" + stage;
        var failure = HttpRequestFailedException.forResponse(
                message, ResponseEntity.status(status).header("X-Trace-Id", trace).build(), false);
        Supplier<ResponseEntity<String>> fail = () -> { throw failure; };
        boolean initial = stage.equals("initial-fetch");
        boolean poll = stage.equals("watch-poll");
        if (initial) {
            cli.cache.put(CONFIG_URL, "\"old\"", OLD);
            cli.list(fail);
        } else {
            cli.initiallyConfirmOldConfig(1);
            if (poll) {
                cli.watches.add(fail);
            } else {
                cli.watch(true, 2);
                cli.list(fail);
            }
        }

        var error = assertThrows(HttpRequestFailedException.class, () -> cli.run(2));

        assertThat(error).isSameAs(failure).hasMessage(message);
        assertThat(error.getStatusCode()).isEqualTo(status);
        assertThat(cli.cursors).containsExactlyElementsOf(initial ? List.of() : List.of(0L, 1L));
        assertThat(cli.configTimes).hasSize(initial ? 1 : poll ? 2 : 3);
        assertThat(cli.sleeps).isEmpty();
        assertThat(cli.cached().body).isEqualTo(OLD);
        assertThat(cli.cached().etag).isEqualTo("\"old\"");
        String progress = switch (stage) {
            case "initial-fetch" -> "observedRevision=unknown, confirmedCursor=unconfirmed, pendingSync=true, source=none";
            case "watch-poll" -> "observedRevision=1, confirmedCursor=1, pendingSync=false, source=etag-304";
            case "watch-refresh" -> "observedRevision=2, confirmedCursor=1, pendingSync=true, source=etag-304";
            default -> throw new AssertionError(stage);
        };
        assertThat(output.getOut().lines().filter(line -> line.startsWith("Watch ended:")).toList())
                .containsExactly("Watch ended: reason=terminal-error, " + progress
                        + ", failure=" + message + ", traceId=" + trace + ", failureStage=" + stage);
        var hints = output.getOut().lines().filter(line -> line.startsWith("HTTP 429 while ")).toList();
        if (status == 429) {
            String detail = switch (stage) {
                case "initial-fetch" -> "reading the initial configuration";
                case "watch-poll" -> "waiting for configuration changes";
                case "watch-refresh" -> "reading configuration after a Watch response";
                default -> throw new AssertionError(stage);
            };
            assertThat(hints).hasSize(1);
            assertThat(hints.get(0))
                    .startsWith("HTTP 429 while " + detail + ".")
                    .contains("Use the trace ID above to check the server log.");
        } else {
            assertThat(hints).isEmpty();
        }
        assertThat(output).doesNotContain("Evaluating feature...", "Watch recovery pending", "Using stale configuration");
    }

    @Test
    void rateLimitWithoutATraceStillOffersStartupHelp(CapturedOutput output) {
        Fixture cli = new Fixture();
        var failure = new HttpRequestFailedException("HTTP_429_TOO_MANY_REQUESTS", 429, false);
        cli.list(() -> { throw failure; });

        assertThat(assertThrows(HttpRequestFailedException.class, () -> cli.run(1))).isSameAs(failure);

        assertThat(output).contains("HTTP 429 while reading the initial configuration.", "failureStage=initial-fetch")
                .doesNotContain("trace ID above", "traceId=");
        assertThat(cli.cursors).isEmpty();
        assertThat(cli.configTimes).hasSize(1);
    }

    @ParameterizedTest
    @CsvSource({"{}, CONFIG_DATA_TYPE", "[null], CONFIG_ROW_TYPE"})
    void malformedRefreshDoesNotConfirmTheObservation(String data, String detail, CapturedOutput output) {
        Fixture cli = new Fixture();
        cli.initiallyConfirmOldConfig(1);
        cli.watch(true, 2);
        cli.list(ResponseEntity.ok().header("X-Trace-Id", "trace-malformed-refresh")
                .body("{\"code\":0,\"data\":" + data + "}"));

        String message = "HTTP_200_PROTOCOL_ERROR: " + detail;
        var error = assertThrows(HttpRequestFailedException.class, () -> cli.run(2));
        assertThat(error).hasMessage(message);
        assertThat(cli.cursors).containsExactly(0L, 1L);
        assertThat(cli.configTimes).hasSize(3);
        assertThat(cli.sleeps).isEmpty();
        assertThat(cli.cached().body).isEqualTo(OLD);
        assertThat(cli.cached().etag).isEqualTo("\"old\"");
        assertThat(output).contains("Watch ended: reason=terminal-error, observedRevision=2, confirmedCursor=1,"
                        + " pendingSync=true, source=etag-304, failure=" + message
                        + ", traceId=trace-malformed-refresh, failureStage=watch-refresh")
                .doesNotContain("Using stale configuration", "Evaluating feature...");
    }

    @Test
    void unconditional304DoesNotConfirmTheObservation(CapturedOutput output) {
        Fixture cli = new Fixture();
        cli.list(ResponseEntity.ok(OLD));
        cli.watch(true, 1);
        cli.list(ResponseEntity.status(304).build());

        assertThrows(HttpRequestFailedException.class, () -> cli.run(1));

        assertThat(cli.validators).containsExactly(null, null);
        assertThat(cli.sleeps).isEmpty();
        assertThat(output).contains("reason=terminal-error, observedRevision=1, confirmedCursor=unconfirmed, pendingSync=true",
                "HTTP_304_WITHOUT_REQUEST_VALIDATOR");
    }

    @CsvSource({"true,0", "false,5"})
    @ParameterizedTest
    void disabledAndZeroRoundInvocationsKeepTheOneShotBehavior(boolean enabled, int rounds, CapturedOutput output)
            throws Exception {
        Fixture cli = new Fixture();
        cli.list(config("old", OLD));

        cli.run(enabled, rounds);

        assertThat(cli.cursors).isEmpty();
        assertThat(cli.configTimes).hasSize(1);
        assertThat(output).contains("Evaluating feature...", "\"enabled\" : false", "cacheHit=0, etag304=0")
                .doesNotContain("Watch ended", "ERROR: evaluate failed");
    }

    @Test
    void oneShotReportsMalformedFeatureDecision(CapturedOutput output) throws Exception {
        Fixture cli = new Fixture();
        cli.list(config("old", OLD));
        cli.featureResponse = ResponseEntity.ok().header("X-Trace-Id", "trace-malformed-feature").body("""
                {"code":0,"data":{"name":"demo","userId":"user","enabled":"true","bucket":-1,"decision":"allowlist"}}
                """);

        cli.run(false, 0);

        assertThat(output).contains("source=http-200", "ERROR: evaluate failed: invalid feature evaluation,"
                        + " traceId=trace-malformed-feature",
                        "cacheHit=0, etag304=0")
                .doesNotContain("\"enabled\" : \"true\"");
        assertThat(cli.cached().body).isEqualTo(OLD);
    }

    private static Supplier<ResponseEntity<String>> offline() {
        return () -> { throw new HttpRequestFailedException("HTTP_503", 503, true); };
    }

    private static Supplier<ResponseEntity<String>> tracedFailure(int status, String trace) {
        return () -> {
            throw HttpRequestFailedException.forResponse("HTTP_" + status,
                    ResponseEntity.status(status).header("X-Trace-Id", trace).build(), true);
        };
    }

    private static String body(String value) {
        return "{\"code\":0,\"data\":[{\"value\":\"" + value + "\"}]}";
    }

    private static ResponseEntity<String> config(String tag, String body) {
        return ResponseEntity.ok().eTag("\"" + tag + "\"").body(body);
    }

    private static ResponseEntity<String> observation(boolean changed, long revision) {
        return ResponseEntity.ok("{\"code\":0,\"data\":{\"changed\":" + changed
                + ",\"latestVersion\":" + revision + "}}");
    }

    private static final class Fixture {
        final ConfigCache cache = new HttpDiskCacheStub();
        final Queue<Supplier<ResponseEntity<String>>> configResponses = new ArrayDeque<>();
        final Queue<Supplier<ResponseEntity<String>>> watches = new ArrayDeque<>();
        final List<Long> cursors = new ArrayList<>();
        final List<Long> configTimes = new ArrayList<>();
        final List<Long> watchTimes = new ArrayList<>();
        final List<Long> sleeps = new ArrayList<>();
        final List<String> validators = new ArrayList<>();
        final List<Integer> readAfterWatchAttempts = new ArrayList<>();
        ResponseEntity<String> featureResponse = ResponseEntity.ok("""
                {"code":0,"data":{"name":"demo","userId":"user","enabled":false,"bucket":-1,"decision":"disabled"}}
                """);
        long elapsedNanos;
        boolean recheckOnIdle;
        WatchSession.Sleeper sleeper = nanos -> {
            sleeps.add(TimeUnit.NANOSECONDS.toMillis(nanos));
            elapsedNanos += nanos;
        };

        void advance(long millis) {
            elapsedNanos += TimeUnit.MILLISECONDS.toNanos(millis);
        }

        void list(ResponseEntity<String> response) {
            list(() -> response);
        }

        void list(Supplier<ResponseEntity<String>> response) {
            configResponses.add(response);
        }

        void watch(boolean changed, long revision) {
            watches.add(() -> observation(changed, revision));
        }

        void initiallyConfirmOldConfig(long revision) {
            list(config("old", OLD));
            watch(true, revision);
            list(ResponseEntity.status(304).eTag("W/\"old\"").build());
        }

        HttpDiskCache.Entry cached() {
            return cache.get(CONFIG_URL);
        }

        void run(int rounds) throws Exception {
            run(true, rounds);
        }

        void run(boolean watchEnabled, int rounds) throws Exception {
            HttpFetcher standard = (url, etag) -> {
                if (url.contains("/evaluate?")) {
                    return featureResponse;
                }
                assertThat(url).isEqualTo(CONFIG_URL);
                configTimes.add(TimeUnit.NANOSECONDS.toMillis(elapsedNanos));
                validators.add(etag);
                readAfterWatchAttempts.add(cursors.size());
                return configResponses.remove().get();
            };
            HttpFetcher watch = (url, etag) -> {
                cursors.add(Long.parseLong(url.split("sinceVersion=")[1].split("&")[0]));
                watchTimes.add(TimeUnit.NANOSECONDS.toMillis(elapsedNanos));
                return watches.remove().get();
            };
            ObjectMapper mapper = new ObjectMapper();
            var timing = new WatchSession.Timing(TimeUnit.SECONDS.toNanos(1), TimeUnit.MILLISECONDS.toNanos(300),
                    () -> elapsedNanos, sleeper);
            var runner = new DemoRunner(new ConfigClient(standard, watch, cache, mapper),
                    standard, standard, mapper, timing);
            Map.of(
                    "baseUrl", BASE_URL, "app", "app", "env", "dev", "featureName", "demo", "userId", "user",
                    "watchEnabled", watchEnabled, "timeoutSeconds", 1, "rounds", rounds,
                    "recheckOnIdle", recheckOnIdle
            ).forEach((field, value) -> ReflectionTestUtils.setField(runner, field, value));
            runner.run();
        }
    }

    private static final class HttpDiskCacheStub implements ConfigCache {
        private HttpDiskCache.Entry entry;

        @Override
        public HttpDiskCache.Entry get(String url) {
            assertThat(url).isEqualTo(CONFIG_URL);
            return entry;
        }

        @Override
        public void put(String url, String etag, String body) {
            assertThat(url).isEqualTo(CONFIG_URL);
            entry = new HttpDiskCache.Entry(etag, body);
        }
    }
}
