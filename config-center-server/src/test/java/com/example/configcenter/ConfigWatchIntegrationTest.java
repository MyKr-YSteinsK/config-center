package com.example.configcenter;

import com.example.configcenter.config.TraceIdFilter;
import com.example.configcenter.dto.request.RollbackConfigRequest;
import com.example.configcenter.dto.request.UpsertConfigRequest;
import com.example.configcenter.repository.ConfigItemHistoryRepository;
import com.example.configcenter.repository.ConfigItemRepository;
import com.example.configcenter.repository.ConfigNamespaceRevisionRepository;
import com.example.configcenter.service.ConfigService;
import com.example.configcenter.service.ConfigWatchNotifier;
import com.example.configcenter.service.NamespaceRevisionLock;
import com.fasterxml.jackson.databind.JsonNode;
import org.junit.jupiter.api.BeforeEach;
import org.junit.jupiter.api.Test;
import org.junit.jupiter.params.ParameterizedTest;
import org.junit.jupiter.params.provider.CsvSource;
import org.springframework.beans.factory.annotation.Autowired;
import org.springframework.boot.test.autoconfigure.web.servlet.AutoConfigureMockMvc;
import org.springframework.boot.test.context.SpringBootTest;
import org.springframework.boot.test.mock.mockito.SpyBean;
import org.springframework.boot.test.web.client.TestRestTemplate;
import org.springframework.http.HttpEntity;
import org.springframework.http.HttpHeaders;
import org.springframework.http.HttpMethod;
import org.springframework.http.MediaType;
import org.springframework.http.ResponseEntity;
import org.springframework.test.web.servlet.MockMvc;
import org.springframework.test.web.servlet.MvcResult;
import org.springframework.transaction.support.TransactionTemplate;

import java.time.Duration;
import java.util.concurrent.CountDownLatch;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import java.util.concurrent.Future;
import java.util.concurrent.TimeUnit;
import java.util.concurrent.atomic.AtomicInteger;

import static org.junit.jupiter.api.Assertions.assertAll;
import static org.junit.jupiter.api.Assertions.assertEquals;
import static org.mockito.ArgumentMatchers.anyLong;
import static org.mockito.ArgumentMatchers.eq;
import static org.mockito.Mockito.clearInvocations;
import static org.mockito.Mockito.doAnswer;
import static org.mockito.Mockito.doCallRealMethod;
import static org.mockito.Mockito.never;
import static org.mockito.Mockito.verify;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.asyncDispatch;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.get;
import static org.springframework.test.web.servlet.request.MockMvcRequestBuilders.post;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.header;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.jsonPath;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.request;
import static org.springframework.test.web.servlet.result.MockMvcResultMatchers.status;

@SpringBootTest(
        webEnvironment = SpringBootTest.WebEnvironment.RANDOM_PORT,
        properties = "rate-limit.enabled=false"
)
@AutoConfigureMockMvc
class ConfigWatchIntegrationTest {

    @SpyBean
    private ConfigService service;

    @Autowired
    private ConfigItemRepository itemRepository;

    @Autowired
    private ConfigItemHistoryRepository historyRepository;

    @Autowired
    private ConfigNamespaceRevisionRepository revisionRepository;

    @Autowired
    private TransactionTemplate transactionTemplate;

    @Autowired
    private MockMvc mockMvc;

    @Autowired
    private TestRestTemplate restTemplate;

    @SpyBean
    private ConfigWatchNotifier notifier;

    @SpyBean
    private NamespaceRevisionLock namespaceLock;

    @BeforeEach
    void cleanup() {
        historyRepository.deleteAll();
        itemRepository.deleteAll();
        revisionRepository.deleteAll();
        clearInvocations(notifier, namespaceLock);
    }

    @Test
    void initialRevision_isZero() {
        assertEquals(0, service.latestVersion("app", "dev"));
    }

    @Test
    void upsert_advancesRevisionForEverySuccessfulWrite() {
        service.upsert(config("key", "v1"));
        assertEquals(1, service.latestVersion("app", "dev"));

        service.upsert(config("key", "v2"));
        assertEquals(2, service.latestVersion("app", "dev"));
    }

    @Test
    void lowerVersionKeyUpdate_cannotBeHiddenByAnotherItemVersion() {
        service.upsert(config("high", "v1"));
        service.upsert(config("high", "v2"));
        service.upsert(config("high", "v3"));
        service.upsert(config("high", "v4"));
        service.upsert(config("low", "v1"));
        service.upsert(config("low", "v2"));

        long maximumItemVersion = service.list("app", "dev").stream()
                .mapToLong(item -> item.getVersion())
                .max()
                .orElse(0);

        assertEquals(4, maximumItemVersion);
        assertEquals(6, service.latestVersion("app", "dev"));
    }

    @Test
    void rollback_advancesRevisionAndNotifiesAfterCommit() {
        service.upsert(config("key", "v1"));
        service.upsert(config("key", "v2"));
        clearInvocations(notifier);

        service.rollback(rollback("key", 1));

        assertEquals(3, service.latestVersion("app", "dev"));
        verify(notifier).notifyChanged("app", "dev", 3);
    }

    @Test
    void rolledBackTransaction_doesNotExposeRevisionOrNotify() {
        transactionTemplate.executeWithoutResult(status -> {
            service.upsert(config("key", "v1"));
            status.setRollbackOnly();
        });

        assertEquals(0, service.latestVersion("app", "dev"));
        assertEquals(0, itemRepository.count());
        verify(notifier, never()).notifyChanged(eq("app"), eq("dev"), anyLong());
    }

    @Test
    void concurrentFirstWrites_areSerializedAndReachRevisionTwo() throws Exception {
        CountDownLatch bothAtNamespaceLock = new CountDownLatch(2);
        AtomicInteger interceptedCalls = new AtomicInteger();
        doAnswer(invocation -> {
            if (interceptedCalls.incrementAndGet() <= 2) {
                bothAtNamespaceLock.countDown();
                if (!bothAtNamespaceLock.await(5, TimeUnit.SECONDS)) {
                    throw new AssertionError("concurrent writes did not reach namespace lock together");
                }
            }
            invocation.callRealMethod();
            return null;
        }).when(namespaceLock).lockUntilTransactionCompletion("app", "dev");

        MvcResult firstWatcher = startWatch("app", "dev", "first-write-watch", 5);
        ExecutorService executor = Executors.newFixedThreadPool(2);
        try {
            Future<?> first = executor.submit(() -> service.upsert(config("first", "v1")));
            Future<?> second = executor.submit(() -> service.upsert(config("second", "v2")));

            first.get(10, TimeUnit.SECONDS);
            second.get(10, TimeUnit.SECONDS);
        } finally {
            executor.shutdownNow();
        }

        assertEquals(2, itemRepository.count());
        assertEquals(2, historyRepository.count());
        assertEquals(2, revisionRepository.findByAppAndEnv("app", "dev").orElseThrow().getRevision());
        verify(notifier).notifyChanged("app", "dev", 1);
        verify(notifier).notifyChanged("app", "dev", 2);

        firstWatcher.getAsyncResult(2_000);
        assertWatchChanged(firstWatcher, "first-write-watch", 1);

        MvcResult finalWatcher = startWatchSince("app", "dev", 1, "second-write-watch", 5);
        finalWatcher.getAsyncResult(2_000);
        assertWatchChanged(finalWatcher, "second-write-watch", 2);
    }

    @Test
    void uncommittedRevision_isInvisibleAndDoesNotNotify() throws Exception {
        CountDownLatch writePrepared = new CountDownLatch(1);
        CountDownLatch allowCommit = new CountDownLatch(1);
        ExecutorService executor = Executors.newSingleThreadExecutor();
        Future<?> write;
        try {
            write = executor.submit(() -> transactionTemplate.executeWithoutResult(status -> {
                service.upsert(config("pending", "v1"));
                writePrepared.countDown();
                try {
                    if (!allowCommit.await(5, TimeUnit.SECONDS)) {
                        throw new AssertionError("test did not release pending transaction");
                    }
                } catch (InterruptedException e) {
                    Thread.currentThread().interrupt();
                    throw new IllegalStateException(e);
                }
            }));

            if (!writePrepared.await(5, TimeUnit.SECONDS)) {
                throw new AssertionError("write did not reach pre-commit checkpoint");
            }
            assertEquals(0, service.latestVersion("app", "dev"));
            verify(notifier, never()).notifyChanged(eq("app"), eq("dev"), anyLong());
        } finally {
            allowCommit.countDown();
            executor.shutdown();
        }

        write.get(10, TimeUnit.SECONDS);
        assertEquals(1, service.latestVersion("app", "dev"));
        verify(notifier).notifyChanged("app", "dev", 1);
    }

    @Test
    void watchTimeout_preservesTraceIdAndRemovesNamespace() throws Exception {
        HttpHeaders headers = new HttpHeaders();
        headers.set(TraceIdFilter.HEADER, "watch-timeout");
        ResponseEntity<JsonNode> response = restTemplate.exchange(
                "/api/configs/watch?app=app&env=dev&sinceVersion=0&timeoutSeconds=1",
                HttpMethod.GET,
                new HttpEntity<>(headers),
                JsonNode.class);

        assertEquals(200, response.getStatusCode().value());
        assertEquals("watch-timeout", response.getHeaders().getFirst(TraceIdFilter.HEADER));
        assertEquals("watch-timeout", response.getBody().path("traceId").asText());
        assertEquals(false, response.getBody().path("data").path("changed").asBoolean());
        assertEquals(0, response.getBody().path("data").path("latestVersion").asLong());

        assertEquals(0, notifier.pendingNamespaceCount());
    }

    @Test
    void watchReturnsImmediatelyWhenRevisionIsNewer() throws Exception {
        service.upsert(config("key", "v1"));

        MvcResult result = mockMvc.perform(get("/api/configs/watch")
                        .param("app", "app")
                        .param("env", "dev")
                        .param("sinceVersion", "0")
                        .header(TraceIdFilter.HEADER, "watch-immediate"))
                .andExpect(request().asyncStarted())
                .andReturn();

        result.getAsyncResult(2_000);
        mockMvc.perform(asyncDispatch(result))
                .andExpect(status().isOk())
                .andExpect(header().string(TraceIdFilter.HEADER, "watch-immediate"))
                .andExpect(jsonPath("$.traceId").value("watch-immediate"))
                .andExpect(jsonPath("$.data.changed").value(true))
                .andExpect(jsonPath("$.data.latestVersion").value(1));
    }

    @ParameterizedTest(name = "existing waiter={0}, notification before failure={1}")
    @CsvSource({"false, false", "true, false", "true, true"})
    void failedRevisionRecheck_releasesOnlyItsRegistration(boolean existingWaiter, boolean notified)
            throws Exception {
        MvcResult existing = existingWaiter ? startWatchSince("app", "dev", 1, "watch-existing", 30) : null;
        int before = existingWaiter ? 1 : 0;
        long rejectedBefore = notifier.rejectedCount();
        doAnswer(invocation -> {
            assertEquals(before, notifier.pendingWaiterCount(), "initial read happens before registration");
            return invocation.callRealMethod();
        }).doAnswer(invocation -> {
            assertEquals(before + 1, notifier.pendingWaiterCount(), "recheck happens after registration");
            assertEquals(1, notifier.pendingNamespaceCount());
            if (notified) {
                notifier.notifyChanged("app", "dev", 1);
                assertEquals(before, notifier.pendingWaiterCount(), "notification already removed the failing waiter");
            }
            throw new IllegalStateException("synthetic Watch revision recheck failure");
        }).doCallRealMethod().when(service).latestVersion("app", "dev");

        try {
            mockMvc.perform(get("/api/configs/watch")
                            .param("app", "app")
                            .param("env", "dev")
                            .param("sinceVersion", "0")
                            .param("timeoutSeconds", "30")
                            .header(TraceIdFilter.HEADER, "watch-recheck-failure"))
                    .andExpect(request().asyncNotStarted())
                    .andExpect(status().isInternalServerError())
                    .andExpect(header().string(TraceIdFilter.HEADER, "watch-recheck-failure"))
                    .andExpect(jsonPath("$.traceId").value("watch-recheck-failure"))
                    .andExpect(jsonPath("$.code").value(5000))
                    .andExpect(jsonPath("$.message").value("系统异常"))
                    .andExpect(jsonPath("$.data").doesNotExist());

            assertAll(
                    () -> assertEquals(before, notifier.pendingWaiterCount(), "pending waiters after failure"),
                    () -> assertEquals(before, notifier.pendingNamespaceCount(), "pending namespaces after failure"),
                    () -> assertEquals(rejectedBefore, notifier.rejectedCount(), "rejections after failure"));

            MvcResult recovered = startWatch("app", "dev", "watch-recovered", 30);
            assertEquals(before + 1, notifier.pendingWaiterCount());
            service.upsert(config("key", "v1"));
            recovered.getAsyncResult(2_000);
            assertWatchChanged(recovered, "watch-recovered", 1);
            assertEquals(before, notifier.pendingWaiterCount());
            if (existing != null) {
                service.upsert(config("key", "v2"));
                existing.getAsyncResult(2_000);
                assertWatchChanged(existing, "watch-existing", 2);
            }
            assertEquals(0, notifier.pendingWaiterCount());
            assertEquals(0, notifier.pendingNamespaceCount());
            assertEquals(rejectedBefore, notifier.rejectedCount());
        } finally {
            // Drain any remaining registrations even when this regression runs on the unfixed baseline.
            notifier.notifyChanged("app", "dev", 2);
        }
    }

    @Test
    void revisionRecheck_catchesWriteCommittedBeforeRegistration() throws Exception {
        doAnswer(invocation -> {
            assertEquals(0, notifier.pendingWaiterCount());
            service.upsert(config("key", "v1"));
            return invocation.callRealMethod();
        }).when(notifier).register("app", "dev", Duration.ofSeconds(30), 0, 0, "watch-recheck-changed");

        MvcResult watcher = startWatch("app", "dev", "watch-recheck-changed", 30);

        watcher.getAsyncResult(2_000);
        assertWatchChanged(watcher, "watch-recheck-changed", 1);
        assertEquals(0, notifier.pendingWaiterCount());
        assertEquals(0, notifier.pendingNamespaceCount());
    }

    @Test
    void futureCursor_isNotWokenByLowerCommittedRevision() throws Exception {
        MvcResult futureWatcher = startWatchSince("future", "dev", 100, "future-watch", 5);

        service.upsert(config("future", "dev", "key", "v1"));

        assertEquals(1, service.latestVersion("future", "dev"));
        assertEquals(1, notifier.pendingWaiterCount());

        notifier.notifyChanged("future", "dev", 101);
        futureWatcher.getAsyncResult(2_000);
        assertWatchChanged(futureWatcher, "future-watch", 101);
        assertEquals(0, notifier.pendingWaiterCount());
    }

    @Test
    void mixedCursors_onlyWaiterBehindCommittedRevisionIsNotified() throws Exception {
        for (int index = 1; index <= 4; index++) {
            service.upsert(config("mixed", "dev", "key-" + index, "v" + index));
        }

        MvcResult normalWatcher = startWatchSince("mixed", "dev", 4, "normal-watch", 5);
        MvcResult futureWatcher = startWatchSince("mixed", "dev", 100, "future-watch", 5);

        service.upsert(config("mixed", "dev", "key-5", "v5"));

        normalWatcher.getAsyncResult(2_000);
        assertWatchChanged(normalWatcher, "normal-watch", 5);
        assertEquals(1, notifier.pendingWaiterCount());

        notifier.notifyChanged("mixed", "dev", 101);
        futureWatcher.getAsyncResult(2_000);
        assertWatchChanged(futureWatcher, "future-watch", 101);
        assertEquals(0, notifier.pendingWaiterCount());
    }

    @Test
    void twoWaitingWatchers_keepOwnTraceIdsWhenWriteRequestNotifies() throws Exception {
        MvcResult first = startWatch("demo-app", "dev", "watch-one", 5);
        MvcResult second = startWatch("demo-app", "dev", "watch-two", 5);

        mockMvc.perform(post("/api/configs")
                        .header("X-API-Key", "kr-dev-key")
                        .header(TraceIdFilter.HEADER, "write-trace")
                        .contentType(MediaType.APPLICATION_JSON)
                        .content("""
                                {
                                  "app": "demo-app",
                                  "env": "dev",
                                  "key": "key",
                                  "value": "v1"
                                }
                                """))
                .andExpect(status().isOk());

        first.getAsyncResult(2_000);
        second.getAsyncResult(2_000);
        assertWatchChanged(first, "watch-one", 1);
        assertWatchChanged(second, "watch-two", 1);
        assertEquals(0, notifier.pendingNamespaceCount());
    }

    @Test
    void separatorCharacters_doNotCollideNamespaces() throws Exception {
        MvcResult first = startWatch("a|b", "c", "separator-one", 5);
        MvcResult second = startWatch("a", "b|c", "separator-two", 5);

        service.upsert(config("a|b", "c", "key", "v1"));
        first.getAsyncResult(2_000);
        assertWatchChanged(first, "separator-one", 1);
        assertEquals(1, notifier.pendingNamespaceCount());

        service.upsert(config("a", "b|c", "key", "v1"));
        second.getAsyncResult(2_000);
        assertWatchChanged(second, "separator-two", 1);
        assertEquals(0, notifier.pendingNamespaceCount());
    }

    @Test
    void invalidWatchRevisionAndTimeout_return400() throws Exception {
        mockMvc.perform(get("/api/configs/watch")
                        .param("app", "app")
                        .param("env", "dev")
                        .param("sinceVersion", "-1"))
                .andExpect(status().isBadRequest())
                .andExpect(jsonPath("$.code").value(4001));

        for (String timeout : new String[]{"0", "61"}) {
            mockMvc.perform(get("/api/configs/watch")
                            .param("app", "app")
                            .param("env", "dev")
                            .param("sinceVersion", "0")
                            .param("timeoutSeconds", timeout))
                    .andExpect(status().isBadRequest())
                    .andExpect(jsonPath("$.code").value(4001));
        }
    }

    private MvcResult startWatch(String app, String env, String traceId, int timeoutSeconds)
            throws Exception {
        return startWatchSince(app, env, 0, traceId, timeoutSeconds);
    }

    private MvcResult startWatchSince(
            String app, String env, long sinceVersion, String traceId, int timeoutSeconds)
            throws Exception {
        return mockMvc.perform(get("/api/configs/watch")
                        .param("app", app)
                        .param("env", env)
                        .param("sinceVersion", Long.toString(sinceVersion))
                        .param("timeoutSeconds", Integer.toString(timeoutSeconds))
                        .header(TraceIdFilter.HEADER, traceId))
                .andExpect(request().asyncStarted())
                .andReturn();
    }

    private void assertWatchChanged(MvcResult result, String traceId, long latestVersion)
            throws Exception {
        mockMvc.perform(asyncDispatch(result))
                .andExpect(status().isOk())
                .andExpect(header().string(TraceIdFilter.HEADER, traceId))
                .andExpect(jsonPath("$.traceId").value(traceId))
                .andExpect(jsonPath("$.data.changed").value(true))
                .andExpect(jsonPath("$.data.latestVersion").value(latestVersion));
    }

    private UpsertConfigRequest config(String app, String env, String key, String value) {
        UpsertConfigRequest request = config(key, value);
        request.setApp(app);
        request.setEnv(env);
        return request;
    }

    private UpsertConfigRequest config(String key, String value) {
        UpsertConfigRequest request = new UpsertConfigRequest();
        request.setApp("app");
        request.setEnv("dev");
        request.setKey(key);
        request.setValue(value);
        return request;
    }

    private RollbackConfigRequest rollback(String key, long targetVersion) {
        RollbackConfigRequest request = new RollbackConfigRequest();
        request.setApp("app");
        request.setEnv("dev");
        request.setKey(key);
        request.setTargetVersion(targetVersion);
        return request;
    }
}
