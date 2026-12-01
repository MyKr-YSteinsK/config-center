# Project Map

Architecture review updated on 2026-11-23. See [current verification](project/CURRENT_STATE.md) for the tested candidate and deployment limits.

## 1. Project boundary

`config-center` is a lightweight configuration center and Feature Flag learning project.

Its current learning focus is:

- Spring Boot layered architecture
- Configuration versioning and rollback
- Conditional HTTP requests
- Long-polling notification
- Client retry, cache, fallback, and circuit breaking
- Basic authorization
- Observability and automated verification

The current baseline is intentionally local and single-process. It is not intended to become a production-grade enterprise control plane without a separately approved expansion of scope.

## 2. Repository structure

```text
config-center/
├── pom.xml
├── README.md
├── AGENTS.md
├── examples.http
├── .env.example
├── .dockerignore
├── compose.yml
├── compose.mysql-it.yml
├── mvnw
├── mvnw.cmd
├── .mvn/
│   ├── wrapper/
│   └── docker-settings.xml
├── .github/
│   └── workflows/
│       └── ci.yml
├── docs/
│   ├── project-map.md
│   ├── 项目源文件/         # GPT Project setup and upgrade proposal
│   └── project/
│       ├── PROJECT_BRIEF.md
│       ├── DECISIONS.md
│       ├── CURRENT_STATE.md
│       ├── IDENTITY_MIGRATION.md
│       ├── WRITE_RECEIPTS.md
│       ├── RUNBOOK.md
│       ├── HISTORY.md
│       └── SUPPORTING_DOCS_MANIFEST.md
├── config-center-server/
│   ├── Dockerfile
│   ├── pom.xml
│   └── src/
│       ├── main/
│       │   ├── java/com/example/configcenter/
│       │   │   ├── config/
│       │   │   ├── controller/
│       │   │   ├── domain/
│       │   │   ├── dto/
│       │   │   ├── exception/
│       │   │   ├── metrics/
│       │   │   ├── migration/
│       │   │   ├── receipt/
│       │   │   ├── repository/
│       │   │   ├── service/
│       │   │   ├── validation/
│       │   │   └── web/
│       │   └── resources/
│       │       ├── application.yml
│       │       ├── application-local.yml
│       │       ├── application-mysql.yml
│       │       ├── db/migration/V1__init_schema.sql
│       │       ├── db/migration/V2__add_history_version_unique_constraints.sql
│       │       ├── db/migration/V3__widen_rollback_history_reasons.sql
│       │       └── db/migration/V5__add_write_receipt.sql
│       └── test/
│           ├── fixtures/
│           │   ├── identity_upgrade.py
│           │   ├── idempotency_replay.py
│           │   ├── write_chain_comparison.py
│           │   └── write_outcome.py
│           ├── java/com/example/configcenter/MysqlPersistenceIT.java
│           └── resources/
│               ├── application.properties
│               └── application-test.yml
└── config-center-client/
    ├── pom.xml
    └── src/
        ├── main/
        │   ├── java/com/example/democlient/
        │   └── resources/application.yml
        └── test/
            ├── java/com/example/democlient/WatchCliTest.java
            └── fixtures/watch_recovery.py
```

## 3. Maven modules

The Maven Wrapper is the canonical build entry point. Use `./mvnw` on Unix-like systems or `./mvnw.cmd` on Windows; it pins Maven 3.9.16. Java 17 remains required.

### `config-center-server`

Responsibilities:

- Store current configurations and Feature Flags
- Maintain history snapshots
- Apply rollback
- Evaluate Feature Flags
- Produce ETag responses
- Register and notify long-polling requests
- Enforce basic write authorization
- Apply basic request rate limiting
- Expose health and metrics

Main package: `com.example.configcenter`

### `config-center-client`

Responsibilities:

- Fetch configurations over HTTP
- Reuse only structurally valid ETag and local disk cache entries
- Retry 5xx and network failures according to policy
- Reject 400/403/404 and 429 without retrying
- Fall back to a structurally valid cached configuration only after exhausted transient failures
- Run a basic availability circuit breaker that counts 5xx and network failures only
- Use a dedicated watch timeout larger than the server long-poll timeout
- Observe Watch and confirm progress separately through `WatchSession`. Retry pending reads within the logical round even when the service receives no more writes.
- Call Feature Flag evaluation API
- Build configuration, Watch, and evaluation URLs from URI templates. `DemoRunner` encodes the template variables once. `ReliableHttp` passes the resulting URI to Spring's URI overload. The encoded string remains the cache key.
- Reject malformed HTTP 200 envelopes before caching or acting on them

Current package: `com.example.democlient`

The CLI retains its original package name.

The client uses `.config-center-client-cache-exact-v1.json` in the user home directory. An initial request for each exact URL obtains a valid 200 before it can send a cached validator or use a transient-failure fallback. The two earlier cache generations remain on disk and outside the current lookup path, including when the new file is empty or malformed. Cached responses must have integral `code` equal to `0` and an array `data`. An ETag is sent only when it represents a single concrete entity tag. Writes are serialized within the client instance. Each save stages its complete snapshot in a dedicated temporary file in the same directory. It uses atomic replacement when supported and regular replacement as the fallback. Cleanup is limited to the temporary path allocated by that save.

## 4. Server architecture

Typical call path:

```text
HTTP request
  -> Controller
  -> Service
  -> Repository
  -> profile-selected H2 or MySQL database
```

Cross-cutting paths:

```text
Trace filter -> MDC traceId -> ApiResponse / logs
RateLimitInterceptor -> matched route pattern + bounded LRU TokenBucket map -> 429 response / instance-scoped monotonic blocked counter
GlobalExceptionHandler -> unified error body
Actuator / Micrometer -> health and metrics endpoints
```

For incoming requests, `app` is at most 100 characters, `env` 50, configuration/feature keys 200, configuration values 2000, descriptions/reasons 500, and operators 100. Rollback reasons use Java string length. The history representation adds up to 33 code units to the 500-unit input. Both nullable V3 history columns allow 600 characters. Expected and rollback target versions must be positive. Feature allowlists accept at most 20 non-blank entries of at most 32 characters each, keeping worst-case JSON escaping within the 4000-character column.

Validation failures, missing parameters, malformed JSON, and query type mismatches return HTTP 400 with code `4001`. Unknown exceptions are logged server-side with the request trace ID and full stack trace, while the external HTTP 500 body remains the stable, non-sensitive code `5000` / message `系统异常` envelope.

## 5. Current domain model

### Current configuration

Entity: `ConfigItem`

Business key:

```text
app + env + configKey
```

Important fields:

- `configValue`
- `description`
- `version`
- `lockVersion`
- `updatedAt`

`version` is the per-configuration business version.

`lockVersion` is the JPA optimistic-lock version.

These two concepts must remain distinct.

### Configuration history

Entity: `ConfigItemHistory`

Behavior:

- Append one snapshot after upsert or rollback, with the current row's ID as `owner_id`.
- Keep old timestamps, payloads and spellings as recorded. `owner_id, version` uniquely identifies a snapshot.

### Configuration namespace revision

Entity: `ConfigNamespaceRevision`

Business key:

```text
app + env
```

The persistent `revision` is the monotonic watch cursor for the namespace. It advances once inside every successful configuration upsert or rollback transaction. A pessimistic database write lock serializes updates to an existing namespace row, and watchers are notified only after commit.

First-row creation is additionally protected by `NamespaceRevisionLock`, a fixed array of 256 JVM-local `ReentrantLock` stripes selected from the `(app, env)` hash. The stripe is acquired before the revision-row lookup and released from transaction `afterCompletion`, so a second local transaction cannot query before the first insert commits or rolls back. Hash collisions may serialize unrelated namespaces but the lock count stays bounded. The database `(app, env)` unique constraint remains the final data invariant; no `REQUIRES_NEW` transaction is used.

### Current Feature Flag

Entity: `FeatureFlag`

Business key:

```text
app + env + name
```

Important fields:

- `enabled`
- `rolloutPercentage`
- `allowlist`
- `version`
- `lockVersion`
- `updatedAt`

The allowlist is currently stored as JSON in one column. API validation bounds it to 20 non-blank entries of 32 characters each so even worst-case escaped content fits the 4000-character column.

### Feature history

Entity: `FeatureFlagHistory`

Behavior mirrors configuration history. The `owner_id` refers to a current Feature Flag ID.

### History read contract

`GET /api/configs/history` and `GET /api/features/history` find the current object's ID through its exact identity and page its snapshots in descending business-version order. Rollback uses the same owner lookup. Returned historical fields preserve the original spelling and are usable as audit evidence. The endpoints keep the `ApiResponse<List<...>>` envelope and accept `limit` (default `50`, range `1..200`) plus an optional positive, exclusive `beforeVersion` cursor. For the next page, pass the smallest `version` from the previous page.

## 6. Public API map

### Configuration

- `POST /api/configs` (`X-API-Key` required)
- `GET /api/configs`
- `GET /api/configs/{key}`
- `GET /api/configs/history` (`limit=1..200`, optional exclusive `beforeVersion`)
- `POST /api/configs/rollback` (`X-API-Key` required)
- `GET /api/configs/watch`

### Feature Flag

- `POST /api/features` (`X-API-Key` required)
- `GET /api/features`
- `GET /api/features/evaluate` (nonblank `userId`, maximum 200 characters)
- `GET /api/features/history` (`limit=1..200`, optional exclusive `beforeVersion`)
- `POST /api/features/rollback` (`X-API-Key` required)

### Operations

- `GET /api/ping`
- `/actuator/health`
- `/actuator/metrics`
- `/actuator/prometheus`
- `/swagger-ui/index.html`
- `/h2-console`

## 7. Important behavior paths

### Configuration upsert

```text
request
  -> API Key authorization
  -> load by app/env/key
  -> optional expectedVersion check
  -> create version 1 or increment current version
  -> save current row
  -> append history snapshot
  -> advance the persistent app/env namespace revision
  -> after transaction commit, notify watchers
```

Configuration upsert and rollback both require an API Key authorized for the requested `app` and `env`. Missing or unauthorized keys return HTTP 403 with error code `4031`.

### Concurrent writes and readback

Service transactions keep updates, history and configuration revision atomic. The existing-row `expectedVersion` check protects a stale conditional upsert. Unique business keys, unique history versions and JPA optimistic locking protect competing transactions. A translated `CannotAcquireLockException` returns 409/4091 after rollback. For a lost response, separate current and history reads show persisted effects. The caller can use the revision to check configuration progress. [Real HTTP/MySQL evidence and readback procedure](project/WRITE_CONSISTENCY.md)

### Numbered writes

The four POST controllers keep their routes, validation, DTOs and OpenAPI declarations. After validation, they pass the same request's scope and write to `WriteHttpAdapter`. The adapter checks exact app/env permission before inspecting any request number. It calls the proxied service directly for an unnumbered write, without creating an intent. For a numbered write, it checks the intent's scope, then passes it to `IdempotentWrites`. The adapter builds the response envelope and replay header with the current trace.

| Responsibility | Before Plan08 | Current path |
| --- | --- | --- |
| HTTP and authorization | Each controller authorized writes, then the receipt component parsed headers and built responses. | One `WriteHttpAdapter.respond` checks permission, parses headers and creates responses. |
| Domain persistence | Upsert and rollback each saved current data and history. Config also repeated revision and Watch registration. | One private `persistChange` in each domain saves current data and owner history in order. Only config then advances revision and registers Watch. |
| Shared write rules | Both services repeated the update-version check and rollback reason formatting. | `WriteRules` applies those two rules. The services own entity fields, timestamps and business version changes. |
| Transaction ownership | The receipt component also handled HTTP. | `IdempotentWrites.execute` handles the numbered transaction. Both service methods still enter through their Spring proxies, independently for unnumbered writes or joining the numbered transaction. |

The numbered transaction checks the receipt, claims the unique `(app, env, request_key)` via JDBC, runs the business write and saves the response snapshot before commit. The configuration notification runs after commit.

A replay has the original business data and its own HTTP trace. A losing claim exits its transaction before checking for the committed receipt. Business conflicts keep their original mapping. The receipt table persists the digest of the typed DTO intent and the versioned original result. Its private data belongs in the same consistent backup as the other five tables. [Receipt contract and limits](project/WRITE_RECEIPTS.md) · [Source and comparison evidence](project/CURRENT_STATE.md#config-plan08--2026-11-25)

### Configuration rollback

Intended behavior:

```text
request
  -> API Key authorization
  -> load current row
  -> load target history snapshot
  -> copy historical value into current row
  -> increment current business version
  -> save current row
  -> append ROLLBACK history
  -> advance the persistent app/env namespace revision
  -> after transaction commit, notify watchers
```

### Write authorization scope

Configuration and Feature Flag upsert/rollback endpoints use the same lightweight API Key mapping from key to authorized `app/env`. Missing or unauthorized keys return HTTP 403/code `4031`; list, history, watch, and Feature Flag evaluation remain unauthenticated. API Key entries require non-blank key/app/env values, with app/env lengths matching request boundaries. Local and test use the development fallback unless overridden through `CONFIG_CENTER_API_KEY`; the MySQL profile requires a nonblank explicit `CONFIG_CENTER_API_KEY` and does not inherit that fallback.

Java authorization, revision locks, Watch keys and both persistence profiles use exact app/env equality. The current objects and revision in MySQL use `utf8mb4_0900_bin` on identity columns. Leading and trailing spaces, case, accents and Unicode composition can distinguish objects. HTTP identities and configured grant scopes require valid Unicode. Other business columns keep their previous comparison semantics. [Exact identity and V4 migration](project/IDENTITY_MIGRATION.md)

### Feature evaluation

Rule order:

1. `enabled == false` -> false
2. user is in allowlist -> true
3. stable bucket is lower than rollout percentage -> true
4. otherwise -> false

The hash input is `userId + ":" + featureName`. An evaluation resolves the exact current flag first, preserving the bucket for the same user and flag name. Another spelling can have its own bucket after it is created.

### ETag fetch

```text
server loads one ordered configuration snapshot
  -> map the snapshot to response DTOs once
  -> length-prefix all response fields and hash them into a weak ETag
  -> use the same DTO snapshot for conditional comparison and the 200 body
  -> standalone * returns 304 for every valid list, including []; MVC compares other entity tags weakly
  -> matching responses retain ETag and trace ID with an empty body

client validates cached configuration body before use
  -> valid body and a concrete ETag: GET /api/configs with If-None-Match
  -> missing usable validator or invalid cached body: unconditional GET
  -> 304: require valid cache and its sent validator; compare any returned ETag weakly
  -> 200: require numeric code 0 and array data, then persist new ETag and body
  -> 400/403/404/429: fail without retry or cache fallback
  -> 5xx/network failure: retry, then use valid cache when available
```

The client circuit breaker is scoped to service availability. HTTP 4xx responses, including 429, prove that the service was reachable and therefore do not open the breaker; they still fail immediately without cache fallback. Only exhausted 5xx or network failures are cache-fallback eligible, and a request rejected by an already-open breaker is not treated as a fresh transient failure. After the open interval, one HALF_OPEN probe is admitted. Success closes the breaker, availability failures reopen it, and cancellation releases the probe held by the interrupted caller. The client checks interruption around requests and retry waits.

HTTP 200 responses are not trusted solely because of their status. Configuration and Feature Flag evaluation responses require an integral `code` equal to `0` and non-null `data`; configuration data must be an array. The same configuration shape is required before persisted cache data is trusted for conditional requests, 304 bodies, or fallback. Watch data must be an object with a boolean `changed` and a non-negative integral `latestVersion`. Invalid JSON, missing fields, wrong types, or nonzero codes are protocol errors and are not written to cache or treated as cache-fallback-eligible failures.

### Configuration watch

Current endpoint shape:

```text
GET /api/configs/watch
  ?app=...
  &env=...
  &sinceVersion=...
  &timeoutSeconds=...
```

The watch implementation uses the persistent `app/env` namespace revision rather than the maximum per-item configuration version.

Current behavior:

- `sinceVersion` and `latestVersion` remain the external field names for compatibility.
- These fields represent namespace revision, not per-item version.
- Every successful configuration upsert and rollback advances the revision inside its transaction.
- Waiting clients are notified after commit with the committed revision.
- Rolled-back transactions neither expose a new revision nor notify clients.
- The controller rechecks the revision after registering a waiter so a change cannot be lost between the initial read and registration.
- Each waiter retains its own `sinceVersion`; a notification removes and completes only waiters whose cursor is strictly behind the committed revision. Future-cursor waiters remain pending for a later revision or timeout.
- Waiters are indexed by an immutable `(app, env)` key, so separator characters in either value cannot collide.
- Each waiter stores its originating request trace ID; timeout and change responses build an independent body whose `traceId` matches that request's `X-Trace-Id` response header.
- Registration atomically enforces both the global `config-watch.max-pending-waiters` capacity and the per-namespace `config-watch.max-pending-per-namespace` capacity. A full limit returns the normal `code/message/data/traceId` error envelope with HTTP 429/code `4290`, without adding a waiter.
- Timeout, notification, and async completion release capacity idempotently and discard empty namespace entries. Notification callbacks run after the internal state lock is released.
- `sinceVersion` must be non-negative and `timeoutSeconds` must be within `1..60`; violations return HTTP 400.

### CLI Watch synchronization

`ConfigClient.observeWatch` validates one Watch result. The existing `watchOnce` entry wraps that observation with a single refresh on a change. `DemoRunner` uses `WatchSession` for finite polling and reports the source of each displayed configuration.

```text
initial list read -> subscribe from 0 -> save first valid observation
  -> fetch list (valid 200 or validated conditional 304)
  -> adopt result and confirm the preceding observation
  -> next Watch uses the confirmed cursor
```

The same sequence applies on updates and detected revision decreases. A fresh read can already include a later write. The confirmed cursor stays at the earlier observed revision because the list carries no revision, so a later Watch may cause a safe repeat read. Subsequent ordinary no-change observations need no extra configuration read. Watch timeout `latestVersion` was captured at registration. Reset detection relies on observing a lower value and cannot distinguish a rebuilt namespace that already reached the old cursor.

A failed Watch is retried using the confirmed cursor. After an observation that needs a read, only the list is retried. A transient fallback stays pending. The default monotonic scheduling window is 30 seconds from the first failure, with a 1000 ms wait clipped to the remaining time. A successful Watch awaiting a list read keeps the same window. Each transport keeps its own breaker and up to three internal attempts. In-flight I/O can finish after the outer deadline. Beginning the next request or confirming a read checks thread interruption. Client and protocol errors immediately end the session. [Timing and loopback verification](project/RUNBOOK.md#config-plan04-watch-演练)

## 8. Runtime configuration baseline

Server common defaults:

- Port `8080`
- Direct local and MySQL JAR processes listen on `127.0.0.1` by default through `SERVER_ADDRESS`
- Default profile `local` and Open Session in View disabled
- Rate limiting enabled with capacity `5`, refill rate `5` tokens per second, and at most `256` process-local buckets
- Rate-limit capacity and bucket limits must be positive; refill rate must be non-negative
- Micrometer meter `config_center_rate_limit_blocked` is a FunctionCounter; Prometheus exports it as `config_center_rate_limit_blocked_total`
- Watch waiting capacity defaults to `256` globally and `64` per `app/env` namespace; both limits must be positive
- Micrometer exposes current watch waiters and namespaces as `config_center_watch_pending` and `config_center_watch_namespaces`, plus rejected registrations as FunctionCounter `config_center_watch_rejected` (Prometheus sample `config_center_watch_rejected_total`)
- Actuator exposes health, info, metrics, and Prometheus
- One local API Key mapping: `${CONFIG_CENTER_API_KEY:kr-dev-key}` -> `demo-app/dev`

Persistence profiles:

- `local`: in-memory H2 in MySQL compatibility mode, Hibernate `ddl-auto=update`, Flyway disabled, and H2 Console enabled at `/h2-console`
- `test`: randomized in-memory H2 database, Hibernate `ddl-auto=create-drop`, Flyway disabled, and H2 Console disabled; its `application-test.yml` stays in `src/test/resources`, where server tests activate it from `application.properties`
- `mysql`: uses Connector/J, requires `CONFIG_CENTER_DB_URL`, `CONFIG_CENTER_DB_USERNAME`, `CONFIG_CENTER_DB_PASSWORD`, and a nonblank `CONFIG_CENTER_API_KEY`, applies Flyway migrations before Hibernate `ddl-auto=validate`, and disables H2 Console; missing variables fail before data-source creation and values are never logged by the validator
- `.env` is ignored. `.env.example` contains placeholders only for the Compose and manually managed MySQL paths.

MySQL schema baseline:

See [current verification](project/CURRENT_STATE.md) for the latest tested environments. Earlier persistence milestones are indexed in the [history](project/HISTORY.md).

- V1 creates the five business tables. V2 adds the original history-version unique indexes and V3 widens both history reason columns to `VARCHAR(600) NULL`. Flyway owns `flyway_schema_history`.
- V4 first checks the five tables and configured grants under the V3 comparison rules. It backfills `owner_id` in both history tables and gives them `UNIQUE(owner_id, version)` lookup indexes. Only current identity and revision identity columns switch to `utf8mb4_0900_bin`. Original history fields and unaffected column definitions remain intact. Ambiguous scope changes require an approved mapping. MySQL DDL can leave partial changes on failure, so the recovery path uses a separate V3 restore. [Migration contract](project/IDENTITY_MIGRATION.md)
- V5 adds only `write_receipt`. The unique index combines exact `utf8mb4_0900_bin` app/env and a binary request key. The snapshot stores the JSON data and original response instant. H2 creates a compatible table from the receipt entity mapping.
- Primary keys use MySQL identity columns. Current-row and namespace composite uniqueness and history owner/version uniqueness mirror the JPA annotations.
- Optimistic-lock columns, string lengths/nullability, `DATETIME(6)` timestamps, 4000-character allowlist JSON columns, and `utf8mb4` are explicit.
- The two-service Compose runtime uses `mysql:8.4`, named volume `config-center_mysql-data`, MySQL/server healthchecks, internal-only MySQL networking, and a default host binding of `127.0.0.1:8080`. Compose sets `SERVER_ADDRESS=0.0.0.0` for the container-internal listener. `SERVER_BIND_ADDRESS` controls host publication.
- The `mysql-it` Maven profile uses Failsafe and the dedicated `config_center_it` schema. `MysqlPersistenceIT` verifies fresh V1–V5, repeat migration, schema validation and persisted behavior. `MysqlV2UpgradeIT` checks populated V2→V3→V4→V5 in stages, including the original rows, checksums and 533-unit rollback reasons. `MysqlV4MigrationIT` targets V4 for mixed V3 groups and fail-closed preflight. `MysqlWriteReceiptIT` exercises real HTTP, independent SQL, conflicts and rollback. The packaged rehearsal proves that receipts survive a process restart with the same MySQL data.
- `compose.mysql-it.yml` exposes only the isolated test database on loopback port `${MYSQL_IT_PORT:-33306}` when combined with `compose.yml` under project name `config-center-it`; the separate project name also isolates its volume from the persistent development runtime.
- GitHub Actions keeps the H2 `build-test` job and adds an independent MySQL 8.4 service-container job that executes the same `-Pmysql-it verify` command with per-run credentials and uploads test, application, and database logs on failure.
- The server image is built from the repository root with Maven Wrapper on Maven 3.9.16/JDK 17, then copies only the executable server JAR into a Java 17 JRE image and runs it as a non-root user.

Client defaults:

- Server base URL `http://localhost:8080`
- Standard connect/read timeouts `800 ms / 3000 ms`
- Watch timeout `10 s`, read-timeout margin `2000 ms`, and `5` logical rounds
- Watch recovery scheduling window `30 s` and retry interval `1000 ms`
- Retry policy: 3 attempts with exponential backoff and jitter
- Circuit breaker: open after 2 recorded failures for 5 seconds
- Current cache `${user.home}/.config-center-client-cache-exact-v1.json`

## 9. Known limits

The current implementation has these limits.

- Persistent MySQL startup and automated MySQL 8.4 regression are available; the CI coverage intentionally has no multi-version database matrix.
- The named Docker volume stores development data. V4 upgrade rehearsals use isolated backups and restores. Production or mixed-version operation needs a separate decision.
- The local API Key model is plaintext configuration for learning use and has no accounts, roles, JWT, or tenant model.
- Rate-limit buckets and long-poll waiters are process-local and do not coordinate across server instances.
- The client is a CLI demonstration rather than a published SDK; its package remains `com.example.democlient`.
- The JSON disk cache has no encryption or cross-process locking. When clients share a cache path, the last successful replacement determines the disk snapshot and can discard entries written by another instance.
- RBAC, multi-tenancy, frontend administration, and distributed deployment are not implemented.

## 10. Documentation ownership

- `AGENTS.md`: repo-specific governance, safety boundaries, and canonical-owner pointers
- `README.md`: public capability overview, build/run guide, and local demonstration
- `docs/project/PROJECT_BRIEF.md`: stable product boundary and non-goals
- `docs/project/DECISIONS.md`: durable decisions and rationale
- `docs/project/CURRENT_STATE.md`: current identity, verification cutoff, risks, and delivery state
- `docs/project/RUNBOOK.md`: local operation, data boundaries, and recovery
- `docs/project/IDENTITY_MIGRATION.md`: exact names and migration behavior
- `docs/project/WRITE_RECEIPTS.md`: numbered write protocol and receipt retention
- `docs/project/SUPPORTING_DOCS_MANIFEST.md`: supporting-asset ownership and currentness
- `docs/project-map.md`: detailed current architecture and behavior
- `examples.http`: request examples aligned with current authorization and response behavior
- `config-center-server/src/main/resources/db/migration/` and the server `migration` package: append-only Flyway schema history

When code changes any architecture or behavior described here, update this file in the same patch. Do not use this file as a per-task progress log.
