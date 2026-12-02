package com.example.democlient;

import com.fasterxml.jackson.databind.JsonNode;
import com.fasterxml.jackson.databind.ObjectMapper;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.api.io.TempDir;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.ValueSource;
import org.springframework.boot.test.context.runner.ApplicationContextRunner;
import org.springframework.http.ResponseEntity;
import org.junit.jupiter.api.parallel.ResourceLock;
import org.junit.jupiter.api.parallel.Resources;

import java.io.IOException;
import java.nio.file.AtomicMoveNotSupportedException;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.StandardCopyOption;
import java.util.List;
import java.util.Map;
import java.util.concurrent.Callable;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.Future;
import java.util.concurrent.atomic.AtomicInteger;
import java.util.concurrent.atomic.AtomicReference;
import java.util.stream.IntStream;

import static org.junit.jupiter.api.Assertions.assertAll;
import static org.junit.jupiter.api.Assertions.assertArrayEquals;
import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.junit.jupiter.api.Assertions.assertFalse;
import static org.junit.jupiter.api.Assertions.assertNull;
import static org.junit.jupiter.api.Assertions.assertThrows;
import static org.junit.jupiter.api.Assertions.assertTrue;
import static org.assertj.core.api.Assertions.assertThat;

class ClientConfigurationTest {

    @TempDir
    Path tempDir;

    @Test
    void clientBeansAreWiredWithSeparateHttpFetchers() {
        clientContext().run(context -> {
            assertThat(context).hasSingleBean(ConfigClient.class);
            assertThat(context).hasBean("standardHttp");
            assertThat(context).hasBean("watchHttp");
            var timing = context.getBean(WatchSession.Timing.class);
            assertEquals(30_000_000_000L, timing.timeoutNanos());
            assertEquals(1_000_000_000L, timing.retryIntervalNanos());
        });
    }

    @ParameterizedTest
    @ValueSource(strings = {"recoveryTimeoutSeconds=0", "recoveryTimeoutSeconds=-1",
            "recoveryTimeoutSeconds=9223372037", "recoveryRetryIntervalMs=0", "recoveryRetryIntervalMs=-1",
            "recoveryRetryIntervalMs=9223372036855"})
    void watchRecoverySettingsFailAtStartupWhenInvalid(String setting) {
        clientContext().withPropertyValues("demo.watch." + setting)
                .run(context -> {
                    assertThat(context).hasFailed();
                    assertThat(context.getStartupFailure()).hasRootCauseInstanceOf(
                            setting.endsWith("9223372037") || setting.endsWith("9223372036855")
                                    ? ArithmeticException.class : IllegalArgumentException.class);
                });
    }

    @Test
    void maximumConvertibleRecoverySettingsAreAccepted() {
        var timing = WatchSession.Timing.fromSettings(9_223_372_036L, 9_223_372_036_854L);

        assertEquals(9_223_372_036_000_000_000L, timing.timeoutNanos());
        assertEquals(9_223_372_036_854_000_000L, timing.retryIntervalNanos());
    }

    private ApplicationContextRunner clientContext() {
        return new ApplicationContextRunner()
                .withUserConfiguration(DemoClientApplication.class)
                .withPropertyValues(
                        "demo.baseUrl=http://localhost:8080",
                        "demo.app=app",
                        "demo.env=dev",
                        "demo.featureName=feature",
                        "demo.userId=user"
                );
    }

    @Test
    void watchReadTimeoutIncludesExplicitServerMargin() {
        int readTimeoutMs = ClientHttpConfiguration.watchReadTimeoutMs(10, 2000);

        assertEquals(12_000, readTimeoutMs);
        assertTrue(readTimeoutMs > 10_000);
    }

    @ParameterizedTest
    @ValueSource(strings = {"missing", "empty", "malformed"})
    @ResourceLock(Resources.SYSTEM_PROPERTIES)
    void previousGenerationIsIsolatedUntilAnOnlineRead(String state) throws Exception {
        Path previous = tempDir.resolve(".config-center-client-cache.json");
        Path legacy = tempDir.resolve(".config-center-demo-client-cache.json");
        Path exact = tempDir.resolve(".config-center-client-cache-exact-v1.json");
        String aliasUrl = "http://127.0.0.1/api/configs?app=Demo&env=dev";
        String previousBody = "{\"code\":0,\"data\":[{\"app\":\"demo\",\"value\":\"old alias\"}]}";
        String exactBody = "{\"code\":0,\"data\":[]}";
        var mapper = new ObjectMapper();
        byte[] oldBytes = mapper.writeValueAsBytes(Map.of(aliasUrl,
                new HttpDiskCache.Entry("W/\"old\"", previousBody)));
        Files.write(previous, oldBytes);
        Files.write(legacy, oldBytes);
        if (!state.equals("missing")) {
            Files.writeString(exact, state.equals("empty") ? "" : "not-json");
        }

        String originalHome = System.getProperty("user.home");
        try {
            System.setProperty("user.home", tempDir.toString());
            var calls = new AtomicInteger();
            HttpFetcher normal = (url, etag) -> {
                assertEquals(aliasUrl, url);
                return switch (calls.incrementAndGet()) {
                    case 1 -> {
                        assertNull(etag);
                        throw new HttpRequestFailedException("offline", 503, true);
                    }
                    case 2 -> {
                        assertNull(etag);
                        yield ResponseEntity.ok().eTag("W/\"exact\"").body(exactBody);
                    }
                    case 3 -> {
                        assertEquals("W/\"exact\"", etag);
                        yield ResponseEntity.status(304).build();
                    }
                    case 4 -> {
                        assertEquals("W/\"exact\"", etag);
                        throw new HttpRequestFailedException("offline", 503, true);
                    }
                    default -> throw new AssertionError("unexpected request");
                };
            };
            var cache = new HttpDiskCache();
            assertNull(cache.get(aliasUrl));
            var client = new ConfigClient(normal, normal, cache, mapper);
            assertThrows(HttpRequestFailedException.class, () -> client.fetchConfigs(aliasUrl));
            assertEquals(exactBody, client.fetchConfigs(aliasUrl).body());
            // Relaunch against the new generation on disk.
            var reloaded = new ConfigClient(normal, normal, new HttpDiskCache(), mapper);
            var notModified = reloaded.fetchConfigs(aliasUrl);
            assertTrue(notModified.notModified());
            assertEquals(exactBody, notModified.body());
            var fallback = reloaded.fetchConfigs(aliasUrl);
            assertTrue(fallback.fromCache());
            assertFalse(fallback.notModified());
            assertEquals(exactBody, fallback.body());
            assertArrayEquals(oldBytes, Files.readAllBytes(previous));
            assertArrayEquals(oldBytes, Files.readAllBytes(legacy));
        } finally {
            System.setProperty("user.home", originalHome);
        }
    }

    @Test
    void loadsValidCacheEntriesAroundMalformedOnes() throws IOException {
        Path canonical = tempDir.resolve("mixed-cache.json");
        var mapper = new ObjectMapper();
        var stored = mapper.createObjectNode();
        stored.putObject("first").put("etag", "W/\"first\"").put("body", "first body");
        stored.putObject("malformed").putObject("etag").put("invalid", true);
        stored.putNull("null-entry");
        stored.putObject("last").put("body", "last body");
        byte[] original = mapper.writeValueAsBytes(stored);
        Files.write(canonical, original);

        var cache = new HttpDiskCache(canonical);

        assertEquals("W/\"first\"", cache.get("first").etag);
        assertEquals("first body", cache.get("first").body);
        assertNull(cache.get("malformed"));
        assertNull(cache.get("null-entry"));
        assertNull(cache.get("last").etag);
        assertEquals("last body", cache.get("last").body);
        assertArrayEquals(original, Files.readAllBytes(canonical));
    }

    @Test
    void atomicMoveUnsupported_fallsBackToSafeReplacement() throws IOException {
        Path canonical = tempDir.resolve("fallback-cache.json");
        AtomicInteger moveAttempts = new AtomicInteger();
        HttpDiskCache.CacheFileMover mover = (source, target, options) -> {
            if (moveAttempts.incrementAndGet() == 1) {
                assertEquals(List.of(StandardCopyOption.ATOMIC_MOVE, StandardCopyOption.REPLACE_EXISTING),
                        List.of(options));
                throw new AtomicMoveNotSupportedException(
                        source.toString(), target.toString(), "injected");
            }
            assertEquals(List.of(StandardCopyOption.REPLACE_EXISTING), List.of(options));
            return Files.move(source, target, options);
        };

        HttpDiskCache cache = new HttpDiskCache(canonical, mover);
        cache.put("configs", "etag", "body");

        assertEquals(2, moveAttempts.get());
        HttpDiskCache.Entry reloaded = new HttpDiskCache(canonical).get("configs");
        assertEquals("etag", reloaded.etag);
        assertEquals("body", reloaded.body);
        try (var remaining = Files.list(tempDir)) {
            assertEquals(List.of(canonical), remaining.toList());
        }
    }

    @Test
    void failedReplacement_preservesExistingCanonicalCache() throws Exception {
        Path canonical = tempDir.resolve("preserved-cache.json");
        HttpDiskCache initial = new HttpDiskCache(canonical);
        initial.put("configs", "old-etag", "old-body");
        byte[] originalBytes = Files.readAllBytes(canonical);
        Path unrelatedTemp = tempDir.resolve("preserved-cache.json.tmp");
        Files.writeString(unrelatedTemp, "another writer's staging file");

        HttpDiskCache failing = new HttpDiskCache(canonical,
                (source, target, options) -> {
                    assertEquals(tempDir, source.getParent());
                    assertTrue(Files.isRegularFile(source));
                    throw new IOException("injected replacement failure");
                });
        failing.put("configs", "new-etag", "new-body");

        assertArrayEquals(originalBytes, Files.readAllBytes(canonical));
        assertEquals("old-body", new HttpDiskCache(canonical).get("configs").body);
        assertEquals("another writer's staging file", Files.readString(unrelatedTemp));
        try (var remaining = Files.list(tempDir)) {
            assertThat(remaining.toList()).containsExactlyInAnyOrder(canonical, unrelatedTemp);
        }
    }

    @Test
    void interleavedSavesFromIndependentCaches_publishTheirOwnSnapshots() throws Exception {
        Path canonical = tempDir.resolve("shared-cache.json");
        ObjectMapper mapper = new ObjectMapper();
        AtomicReference<Path> firstSource = new AtomicReference<>();
        AtomicReference<JsonNode> firstPublished = new AtomicReference<>();
        AtomicReference<IOException> secondMoveFailure = new AtomicReference<>();

        HttpDiskCache second = new HttpDiskCache(canonical, (source, target, options) -> {
            assertEquals(tempDir, source.getParent());
            // Both snapshots are staged now. Publish and inspect the first before moving the second.
            Files.move(firstSource.get(), target, StandardCopyOption.REPLACE_EXISTING);
            firstPublished.set(mapper.readTree(target.toFile()));
            try {
                return Files.move(source, target, StandardCopyOption.REPLACE_EXISTING);
            } catch (IOException e) {
                secondMoveFailure.set(e);
                throw e;
            }
        });
        HttpDiskCache first = new HttpDiskCache(canonical, (source, target, options) -> {
            assertEquals(tempDir, source.getParent());
            firstSource.set(source);
            second.put("second-url", "second-etag", "second-body");
            return target;
        });

        first.put("first-url", "first-etag", "first-body");

        JsonNode expectedFirst = mapper.valueToTree(Map.of(
                "first-url", new HttpDiskCache.Entry("first-etag", "first-body")));
        JsonNode expectedSecond = mapper.valueToTree(Map.of(
                "second-url", new HttpDiskCache.Entry("second-etag", "second-body")));
        assertAll(
                () -> assertEquals(expectedFirst, firstPublished.get(), "first published snapshot"),
                () -> assertNull(secondMoveFailure.get(), "second move failure"),
                () -> assertEquals(expectedSecond, mapper.readTree(canonical.toFile()), "final snapshot"));
        try (var remaining = Files.list(tempDir)) {
            assertEquals(List.of(canonical), remaining.toList());
        }
    }

    @Test
    void concurrentWrites_leaveOneCompleteReadableCache() throws Exception {
        Path canonical = tempDir.resolve("concurrent-cache.json");
        HttpDiskCache cache = new HttpDiskCache(canonical);
        ExecutorService executor = Executors.newFixedThreadPool(4);
        List<Callable<Void>> writes = IntStream.range(0, 20)
                .mapToObj(index -> (Callable<Void>) () -> {
                    cache.put("url-" + index, "etag-" + index, "body-" + index);
                    return null;
                })
                .toList();

        try {
            for (Future<Void> result : executor.invokeAll(writes)) {
                result.get();
            }
        } finally {
            executor.shutdownNow();
        }

        HttpDiskCache reloaded = new HttpDiskCache(canonical);
        for (int index = 0; index < 20; index++) {
            assertEquals("body-" + index, reloaded.get("url-" + index).body);
        }
    }
}
