# config-center

`config-center` lets Java applications read configuration, receive changes while they run, and turn features on for selected users. It keeps version history so you can see what changed or restore an older setting. It runs on Java 17 and Spring Boot, with H2 for local demos and MySQL with Flyway for persistent storage.

## Download and verify the interview demos

1. Sign in to GitHub, open a recent successful CI run for `master`, and select `config-center-interview-demos` under **Artifacts** at the bottom of the run summary. [Open CI runs](https://github.com/MyKr-YSteinsK/config-center/actions/workflows/ci.yml)
2. Extract the ZIP and open its `README.md`. It points to the first file to read for each of the four demos.
3. Open a terminal in the extracted folder that contains `verify.py` and `manifest.json`. With Python 3.11 or later, run the command below. On installations that use `python3`, use that command name.

```powershell
python -B verify.py
```

After the file checks pass, the tool lists `PASS` or `FAIL` for each demo and totals the results. Use the file, line, or stage named in a failure to find the first mismatch in that demo. [Demo guide and troubleshooting in Chinese](docs/project/INTERVIEW.md#面试演示索引)

## Prerequisites and build

Open a terminal in the repository root, where `pom.xml` and `mvnw.cmd` are located. Run `java -version` and `javac -version` to confirm both report version 17. If either command is missing or reports another version, check your JDK installation, `PATH`, and `JAVA_HOME` before building.

Keep internet access available for the first build. The Maven Wrapper downloads Maven 3.9.16 and any missing project dependencies. Run the command for your terminal.

Windows PowerShell

```powershell
.\mvnw.cmd -q -B clean verify
```

Unix-like shell

```bash
./mvnw -q -B clean verify
```

The build runs both modules' tests and creates the server and client JARs in their respective `target/` directories. Each module has a test coverage report under `target/site/jacoco/index.html`.

## Run the first demo

Check that `python --version` reports Python 3.11 or later. Use `python3` in both commands if that is how your installation names it. From the same terminal, run the demo. The script starts its own empty H2 test service and Java exporter, then stops them when it finishes.

```powershell
python -X utf8 -B config-center-server/src/test/fixtures/interview_demo.py
```

Look for `PASS` at the end and `Logs:` near the start. Open `client-export.log` in the printed directory and look for `Export result`. One batch of 15 records yields **10 → 15 → 10** as the configured limit changes and then rolls back. The lost-reply retry retrieves the original result. The same batch also shows how the rollout affects an allowlisted user and two users on either side of the 50% cutoff. [Three-minute interview walkthrough in Chinese](docs/project/INTERVIEW.md)

If the script lists missing JARs, run the Maven Wrapper command it prints from the repository root. If Java is missing or the wrong version, check `java -version` in the same terminal. If the demo service stops during startup, open the server log at the printed path. [Startup troubleshooting in Chinese](docs/project/INTERVIEW.md#演示没启动时怎么查)

## Where to go next

| What you want to see | Start here |
| --- | --- |
| Start the server yourself and check that it responds | [Local H2 startup](#quick-start-h2) |
| Show a file export, an interrupted run, and a successful retry from an empty database | [File recovery walkthrough in Chinese](docs/project/INTERVIEW.md#从空库演示导出中断和恢复) |
| Prepare a résumé or explain the implementation in an interview | [Résumé bullets, follow-up questions, and source code in Chinese](docs/project/INTERVIEW.md#简历亮点与面试追问) |
| Save an example configuration and compare versions in a browser | [Hands-on walkthrough in Chinese](docs/project/DEMO.md) |
| Keep data after a restart | [MySQL with Docker Compose](#persistent-start-mysql--docker-compose) · [MySQL restart walkthrough](docs/project/DEMO.md#重启服务后继续导出) |
| Diagnose a rejected save or a connection that closed before the reply | [Write troubleshooting walkthrough](docs/project/DEMO.md#排查写入拒绝和断线) |
| Check how backups, saved replies, and concurrent writes are tested | [MySQL recovery reports](docs/project/RUNBOOK.md#从空库演示备份恢复与并发核对) |

For automated results, open a run of [GitHub Actions CI](https://github.com/MyKr-YSteinsK/config-center/actions/workflows/ci.yml) and check its commit SHA. The job list shows build, client, and MySQL checks. The Artifacts section includes the recovery reports described in the runbook. For local results by scenario, see [current verification](docs/project/CURRENT_STATE.md).

## Repository capabilities

- Configuration upsert and reads by `app + env + key`
- Append-only configuration history with bounded reverse-chronological reads and rollback as a new business version
- Feature Flag upsert, bounded history reads, rollback, allowlist, and stable percentage rollout
- `ETag` / `If-None-Match` configuration reads with HTTP 304
- Long-poll configuration watch based on a persistent `app + env` namespace revision
- Optional write identifiers with transactionally stored success receipts for configuration and flag writes
- API Key authorization for configuration and Feature Flag writes
- Optimistic-lock conflict handling and consistent HTTP error statuses
- Java CLI client with retry, circuit breaking, ETag cache, transient-failure fallback, and watch refresh
- Local read-only page for comparing the current configuration with a historical version
- Trace IDs, rate limiting, Actuator, Micrometer/Prometheus, JaCoCo, and CI verification

## Architecture

```mermaid
flowchart LR
    Caller["HTTP caller"] --> Trace["TraceIdFilter"]
    Demo["Java demo client\nretry + ETag + disk cache"] --> Trace
    Trace --> Rate["RateLimitInterceptor"]
    Rate --> Controllers["Config / Feature controllers"]
    Controllers --> Services["Transactional services"]
    Services --> Repositories["Spring Data JPA repositories"]
    Repositories --> H2["Profile-selected persistence\nH2 local/test; MySQL + Flyway persistent"]
    Services -. "after commit" .-> Watch["In-memory watch notifier"]
    Watch -. "complete long poll" .-> Controllers
    Metrics["Actuator + Micrometer"] --> Registry["Health / metrics / Prometheus"]
    Rate --> Metrics
```

## Quick start: H2

After the build, start the executable server jar:

```powershell
java -jar config-center-server/target/config-center-server-1.0.0.jar --spring.profiles.active=local
```

Leave that terminal running and open `http://127.0.0.1:8080/actuator/health` once the server reports that it has started. The response should include `"status":"UP"`. If startup reports that port 8080 is already in use, add `--server.port=8081` and use `http://127.0.0.1:8081` for health, the walkthrough, the history page, and the CLI's `--demo.baseUrl`. Press `Ctrl+C` in the server terminal when finished.

Omitting `spring.profiles.active` also selects `local`. Automated server tests activate the isolated `test` profile.
Direct local and MySQL JAR processes listen on `127.0.0.1` by default through `SERVER_ADDRESS`; change that process-level address only when a different direct-runtime boundary is intended.

The local profile stores configuration and history in memory. After you stop and start the server, it begins with an empty list. Run the [local walkthrough](#local-walkthrough) again to recreate the demo data. Use [MySQL with Docker Compose](#persistent-start-mysql--docker-compose) when you want to keep data across restarts.

To follow the manual walkthrough below, start a fresh H2 server with local rate limiting turned off. If you already started a demo server, stop that process with `Ctrl+C` before running this command in the same terminal. Keep your `--server.port` argument if you chose a different port.

```powershell
java -jar config-center-server/target/config-center-server-1.0.0.jar --spring.profiles.active=local --rate-limit.enabled=false
```

These links use the default port. Substitute your server port if you changed it.

- Swagger UI: `http://127.0.0.1:8080/swagger-ui/index.html`
- H2 Console: `http://127.0.0.1:8080/h2-console`
- Health: `http://127.0.0.1:8080/actuator/health`
- Metrics: `http://127.0.0.1:8080/actuator/metrics`
- Prometheus: `http://127.0.0.1:8080/actuator/prometheus`

## Persistent start: MySQL + Docker Compose

For Compose on Windows, start Docker Desktop and run `docker info --format '{{.OSType}}'`. Continue when it reports `linux`. If the command cannot reach the Docker pipe, wait for the Linux engine to start. A manually managed database requires MySQL 8.0.17 or later with `utf8mb4_0900_bin`.

On Windows, a fresh Git checkout keeps the root `mvnw` script in LF even with `core.autocrlf=true`, so the Linux image can execute it. `git ls-files --eol -- mvnw` should show `w/lf`. [Windows checkout verification](docs/project/CURRENT_STATE.md#config-plan15--2026-12-01)

Create the local environment file if you do not have one.

```powershell
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
```

Edit `.env` and set `MYSQL_PASSWORD`, `MYSQL_ROOT_PASSWORD`, and `CONFIG_CENTER_API_KEY` to your development credentials. Then start the two services and wait for their health checks. Git ignores `.env`.

```powershell
docker compose up -d --build --wait
docker compose ps
```

Open `http://127.0.0.1:8080/actuator/health` and check for `UP`. If you changed `SERVER_PORT`, open the same path on that port. Compose starts `mysql` and `config-center-server`. MySQL 8.4 stores data in the project's named `mysql-data` volume without publishing a host port. The server waits for MySQL to become healthy. Compose sets `SERVER_ADDRESS=0.0.0.0` inside the container and uses `SERVER_BIND_ADDRESS=127.0.0.1` by default for the host port.

Useful diagnostics:

```powershell
docker compose logs --no-color config-center-server
docker compose logs --no-color mysql
```

`docker compose down` removes containers and the network but preserves MySQL data. `docker compose down -v` also deletes the named volume. Use it only for an authorized reset of development data. A fresh volume applies Flyway V1 through V5.

To see persistence on a test stack, save a configuration and check its version in the history page. Run `docker compose down`, then `docker compose up -d --wait` from the same project. The same database volume keeps the saved value and its history. [H2 and MySQL restart results](docs/project/CURRENT_STATE.md#config-plan43--2026-12-02)

### Verify a numbered write across a volume-preserving rebuild

From the repository root, with Python 3.11+ and a running local Linux Docker Engine with Compose:

```powershell
python -B config-center-server/src/test/fixtures/compose_receipt_rebuild.py
```

The rehearsal archives committed HEAD, creates an isolated Compose project with a fresh volume and a private fixture environment file, then runs `up -d --build --wait`. Expect V1–V5, two healthy services, and an HTTP 200 v1 write with `Idempotency-Replayed: false`. It runs `down` and `up -d --no-build --wait` with the same project and volume. Expect two new containers, the original configuration and one history entry, and an HTTP 200 replay with the original `data` and `Idempotency-Replayed: true`. Final teardown removes the rehearsal containers and network and leaves its named test volume. The fixture publishes only the server on loopback. [Measured evidence and build identity](docs/project/CURRENT_STATE.md#config-plan14--2026-12-01)

For an existing V3 volume, stop all writers before applying V4. Back up the database, verify a restore on a separate instance, and run the read-only preflight with the effective write grants. If names have ambiguous owners, the check reports the groups and stops. [V4 upgrade, mapping, and recovery](docs/project/RUNBOOK.md#config-plan06-精确名称与迁移)

On a V4 database, stop the old writers before enabling numbered writes. V5 adds the receipt table and preserves the existing schema and data. Use the current server for numbered writes and keep receipts together with business tables in consistent backups. [V5 cutover and rehearsal](docs/project/RUNBOOK.md#config-plan07-幂等写入与回执)

For a manually managed empty MySQL database, grant a dedicated non-root account access to the schema, set the required values, and select `mysql`:

```powershell
$env:CONFIG_CENTER_DB_URL = "jdbc:mysql://localhost:3306/config_center?useUnicode=true&characterEncoding=utf8&serverTimezone=Asia/Shanghai&useSSL=false&allowPublicKeyRetrieval=true"
$env:CONFIG_CENTER_DB_USERNAME = "config_center_app"
$env:CONFIG_CENTER_DB_PASSWORD = "replace-with-local-password"
$env:CONFIG_CENTER_API_KEY = "replace-with-local-api-key"
java -jar config-center-server/target/config-center-server-1.0.0.jar --spring.profiles.active=mysql
```

On MySQL, Flyway applies V1 through V5 before Hibernate validates the schema. The MySQL profile requires a nonblank `CONFIG_CENTER_API_KEY`.

V1 creates the schema, V2 adds history-version uniqueness, and V3 widens the nullable history reasons to `VARCHAR(600)`. Java V4 applies precise identities and links historical snapshots to current row IDs, preserving the original history fields. V5 adds `write_receipt`. Preserve V1 through V5 and append future migrations from V6. Check the server log for the applied schema version.

```powershell
docker compose logs --no-color config-center-server | Select-String "Migrating schema|up to date"
```

If host port `8080` is occupied, set `SERVER_PORT=8081` (or another free port) in `.env` before `docker compose up`. The default `SERVER_BIND_ADDRESS=127.0.0.1` keeps the server local-only; change it explicitly only when another host interface is required. MySQL deliberately has no host-port mapping in the persistent Compose path, so it does not contend for local port `3306`.

To run the isolated MySQL regression locally, start only the dedicated test database, export credentials matching `MYSQL_USER` and `MYSQL_PASSWORD` in the ignored `.env`, then activate the Maven profile:

```powershell
docker compose -p config-center-it -f compose.yml -f compose.mysql-it.yml up -d --wait mysql
$env:CONFIG_CENTER_DB_URL = "jdbc:mysql://127.0.0.1:33306/config_center_it?useUnicode=true&characterEncoding=utf8&serverTimezone=Asia/Shanghai&useSSL=false&allowPublicKeyRetrieval=true"
$env:CONFIG_CENTER_DB_USERNAME = "replace-with-MYSQL_USER"
$env:CONFIG_CENTER_DB_PASSWORD = "replace-with-MYSQL_PASSWORD"
$env:CONFIG_CENTER_API_KEY = "replace-with-MYSQL_API_KEY"
.\mvnw.cmd -q -B -Pmysql-it verify
docker compose -p config-center-it -f compose.yml -f compose.mysql-it.yml down -v
```

The `mysql-it` profile uses the disposable `config_center_it` schema. Failsafe covers fresh installation, the populated V2→V3→V4→V5 upgrade, mixed-name migration, exact identity, concurrent writes and receipt rollback. Upgrade fixtures rebuild the test tables and Flyway history in the test schema. The normal `clean verify` uses H2 and requires no Docker. [MySQL tests and real replay rehearsal](docs/project/RUNBOOK.md#config-plan07-幂等写入与回执)

The packaged restart rehearsal leaves the CLI and its isolated MySQL database running while it replaces the server process at the same address. It checks both configuration values, their histories, and the shared revision before verifying the next update on the same CLI. Find the rehearsal in the `mysql-restart` CI job. [Restart rehearsal](docs/project/RUNBOOK.md#mysql-服务重启) · [Walkthrough with the history page](docs/project/DEMO.md#重启服务后继续导出)

The backup rehearsal restores a copy from revision 2 into a second MySQL instance, then switches the service at the same address while the CLI has confirmed revision 4. The CLI reads the two restored values when it observes the lower revision and then receives the first update on the restored database. [Restore rehearsal](docs/project/RUNBOOK.md#mysql-较早备份恢复) · [Measured results](docs/project/CURRENT_STATE.md#config-plan51--2026-12-03)

## Local walkthrough

Open a second PowerShell terminal and keep the H2 server running in the first one. Set `$base` to the address you used for the health check, including its port. The block checks that it reached H2 and that `demo-app/dev` is empty before writing. If you set `CONFIG_CENTER_API_KEY` when starting the server, use the same development key in `$writeHeaders`.

```powershell
$base = "http://127.0.0.1:8080"
$health = Invoke-RestMethod -Uri "$base/actuator/health" -ErrorAction Stop
if ($health.status -ne "UP" -or $health.components.db.details.database -ne "H2") {
  throw 'Start the local H2 demo and check the port in $base.'
}

$scope = "app=demo-app&env=dev"
$existingConfigs = Invoke-RestMethod -Uri "$base/api/configs?$scope" -ErrorAction Stop
$existingFlags = Invoke-RestMethod -Uri "$base/api/features?$scope" -ErrorAction Stop
if ($existingConfigs.data.Count -ne 0 -or $existingFlags.data.Count -ne 0) {
  throw "Start a fresh H2 demo before running this walkthrough. demo-app/dev already has data."
}
$writeHeaders = @{ "X-API-Key" = "kr-dev-key" }

$configBody = @{
  app = "demo-app"
  env = "dev"
  key = "db.pool.size"
  value = "10"
  description = "pool size"
  operator = "demo"
  reason = "local verification"
} | ConvertTo-Json

$config = Invoke-RestMethod -Method Post `
  -Uri "$base/api/configs" `
  -Headers $writeHeaders `
  -ContentType "application/json" -ErrorAction Stop `
  -Body $configBody

$list = Invoke-WebRequest -UseBasicParsing -Uri "$base/api/configs?app=demo-app&env=dev"
$etag = [string](@($list.Headers["ETag"])[0])
try {
  $notModified = (Invoke-WebRequest -UseBasicParsing -ErrorAction Stop `
    -Uri "$base/api/configs?app=demo-app&env=dev" `
    -Headers @{ "If-None-Match" = $etag }).StatusCode
} catch {
  if ([int]$_.Exception.Response.StatusCode -ne 304) { throw }
  $notModified = 304
}

$featureBody = @{
  app = "demo-app"
  env = "dev"
  name = "new-checkout"
  enabled = $true
  rolloutPercentage = 30
  allowlist = @("u1000", "u2000", "a+b")
  operator = "demo"
  reason = "local verification"
} | ConvertTo-Json

$feature = Invoke-RestMethod -Method Post `
  -Uri "$base/api/features" `
  -Headers $writeHeaders `
  -ContentType "application/json" -ErrorAction Stop `
  -Body $featureBody

$evaluationResponse = Invoke-WebRequest -UseBasicParsing `
  -Uri "$base/api/features/evaluate?app=demo-app&env=dev&name=new-checkout&userId=u1000"
$evaluation = [System.Text.Encoding]::UTF8.GetString(
  $evaluationResponse.RawContentStream.ToArray()
) | ConvertFrom-Json
$watch = Invoke-RestMethod `
  -Uri "$base/api/configs/watch?app=demo-app&env=dev&sinceVersion=0&timeoutSeconds=1"

$config.data | Select-Object key, value, version
$notModified
$feature.data | Select-Object name, enabled, version
$evaluation.data | Select-Object userId, enabled, decision
$watch.data | Select-Object changed, latestVersion
```

Expected stable fields from a fresh server:

```text
key=db.pool.size, value=10, version=1
304
name=new-checkout, enabled=True, version=1
userId=u1000, enabled=True, decision=allowlist 命中
changed=True, latestVersion=1
```

`traceId`, timestamps, and the ETag hash are intentionally omitted because they vary by request or data state.

The example works in Windows PowerShell 5.1 and PowerShell 7. The first read takes the ETag from the returned configuration list. The second read sends that tag back. HTTP 304 means the list still matches the first read, so the server skips sending the list again. The flag response uses explicit UTF-8 decoding for the decision text.

If a write returns HTTP 403, check the development key and the exact `demo-app/dev` scope. To repeat the walkthrough after it has already written data, stop and restart the H2 demo in the first terminal.

### Browse configuration history

Complete the [local walkthrough](#local-walkthrough) on a fresh H2 demo first. It saves `db.pool.size` with the value `10` as version 1. In the same PowerShell window, change it to `20` and then restore the value from version 1.

```powershell
$identity = @{
  app = "demo-app"
  env = "dev"
  key = "db.pool.size"
}
$change = $identity + @{
  value = "20"
  description = "pool size"
  expectedVersion = 1
  reason = "Try a larger pool size"
}
$updated = Invoke-RestMethod -Method Post -Uri "$base/api/configs" `
  -Headers $writeHeaders -ContentType "application/json" -ErrorAction Stop `
  -Body ($change | ConvertTo-Json)

$restore = $identity + @{
  targetVersion = 1
  reason = "Restore the original pool size"
}
$restored = Invoke-RestMethod -Method Post -Uri "$base/api/configs/rollback" `
  -Headers $writeHeaders -ContentType "application/json" -ErrorAction Stop `
  -Body ($restore | ConvertTo-Json)

$updated.data | Select-Object version, value
$restored.data | Select-Object version, value
```

The update returns `v2 = 20`. Restoring the original value creates `v3 = 10` and keeps both earlier versions in the history.

1. In the second terminal, run `"$base/config-history/index.html"` to print the browser address. Open that address. Enter `demo-app` in **应用**, `dev` in **环境**, and `db.pool.size` in **配置键**. Click **查询**. [Open the history page on the default port](http://127.0.0.1:8080/config-history/index.html)
2. The first comparison shows **v2** (`20`) beside **当前 v3** (`10`). Open **逐行差异** to see `20` removed and `10` added. Look for the rollback reason under **v3** in **变更历史**.
3. Click **v1** in **变更历史** to set it as **起始版本**. Both sides show `10` and the page says **值相同，版本不同**. The two versions record separate saves.

The page reads the latest 50 history entries for the exact app, env and key. Each entry shows the action, timestamp and any recorded reason. You can also choose the starting version in the **起始版本** selector. Choose a previous entry in **对照版本** to compare two historical versions. Choose **当前 v…** to return to the current snapshot.

If the page finds no configurations, check the names and whether you saved a configuration in that application and environment. If only the key is missing, check its case and any leading or trailing spaces. If the page cannot connect, check `$base/actuator/health` on the same port for `UP`. If the example update returns HTTP 409, compare the current version with `expectedVersion`. The example expects the initial v1 on a fresh H2 demo. [Check health on the default port](http://127.0.0.1:8080/actuator/health)

If the connection fails when you query the same app, environment, and key again, the open tab keeps the last successful comparison and labels it **上次读取**. Click **查询** when the service is back. The page will show the latest result, including an empty result if the H2 server started with a fresh database. [Browser and CLI restart walkthrough](docs/project/DEMO.md#重启服务后继续导出)

If the current configuration and the latest history entry disagree, the page reads both again once. If the second pair still disagrees, the page asks you to run a new search before showing a comparison. [Lookup recovery acceptance](docs/project/CURRENT_STATE.md#config-plan35--2026-12-02)

Use **加载更早版本** to append up to 50 earlier entries to both selectors. Both keep their selections while earlier entries load. Submit the search again to refresh the current snapshot and select it as the target.

Open **逐行差异** when the values differ. The view lists removed and added lines from the starting version to the target version. Each change shows its source line number and ending, including CRLF, LF, CR or no ending. After a rollback, equal values can appear under different version numbers.

To reproduce the browser check on Windows, install JDK 17 and use a Python 3.11+ virtual environment. For an installed Microsoft Edge, use `--browser msedge` and omit the Chromium installation command.

```powershell
python -m pip install playwright==1.61.0
python -m playwright install --only-shell chromium
.\mvnw.cmd -q -B clean verify
python -X utf8 -B config-center-server/src/test/fixtures/config_history_browser.py
```

The fixture starts a loopback H2 server, compares two historical versions after a rollback, and loads 105 versions across three pages. It verifies exact line changes, including a final newline change, and checks desktop and narrow browser viewports. Screenshots and the server log are under `target/config-history-*/`. [Initial page acceptance](docs/project/CURRENT_STATE.md#config-plan30--2026-12-02) · [Pagination acceptance](docs/project/CURRENT_STATE.md#config-plan31--2026-12-02) · [Line diff acceptance](docs/project/CURRENT_STATE.md#config-plan32--2026-12-02) · [Historical pair acceptance](docs/project/CURRENT_STATE.md#config-plan33--2026-12-02)

The fixture also connects the packaged CLI and the history page to the same server. After two keys in one environment are created and updated, it rolls back one of them and compares the whole list, the two histories, and the final client cache. The batch limit ends at v3 with its original value, and the notice mode retains its v2 value. [Multi-key acceptance](docs/project/CURRENT_STATE.md#config-plan49--2026-12-03)

GitHub Actions runs the fixture in headless Chromium in `export-and-history`, using the JARs from the same run's `build-test` job. If the browser step fails, the job uploads the available service and CLI logs and screenshots as `config-history-browser`. [CI workflow](.github/workflows/ci.yml) · [CI timing and coverage](docs/project/CURRENT_STATE.md#config-plan97--2026-12-05)

## Run the demo client

Build the executable client JAR with the Maven Wrapper. After seeding the configuration and Feature Flag above, run the JAR with Java 17:

```powershell
.\mvnw.cmd -q -B -pl config-center-client package
java -jar config-center-client/target/config-center-client-1.0.0.jar --demo.watch.enabled=false
```

On macOS or Linux, use `./mvnw` for the build. You can copy the JAR to any directory and run it with Java 17 and access to the service. Pass `--demo.baseUrl=http://127.0.0.1:8080` or another service URL to override the default `http://localhost:8080`.

If the CLI prints `Invalid --demo.baseUrl`, include `http://` or `https://`, a host, and a valid port if you specify one. If it asks you to check that Config Center is running, open the health page on the same host and port. A healthy local server returns `UP`. If the message asks you to check the host name, verify the address in `--demo.baseUrl`. [Check local server health](http://127.0.0.1:8080/actuator/health)

If a proxy mounts the service under an encoded path prefix, include the prefix in `--demo.baseUrl`. For example, use `--demo.baseUrl=http://127.0.0.1:8080/config%20demo` for a proxy that serves that path. The CLI preserves the encoding in the base URL and encodes configuration, Watch, and feature evaluation query values separately. [Encoded base URL acceptance](docs/project/CURRENT_STATE.md#config-plan36--2026-12-02)

From a source checkout, the Maven run command also works:

```powershell
.\mvnw.cmd -q -B -pl config-center-client spring-boot:run '-Dspring-boot.run.arguments=--demo.watch.enabled=false'
```

Remove the argument to use the configured five Watch rounds. A normal no-change poll or a completed configuration confirmation finishes one round. Each round can recover from temporary failures, including the last one. The final `cacheHit` and `etag304` counts include the initial read, verified 304 responses and stale fallbacks during Watch.

The client reads and writes `${user.home}/.config-center-client-cache-exact-v1.json`. Both earlier files, `.config-center-client-cache.json` and `.config-center-demo-client-cache.json`, stay on disk. The first request in the new cache generation has no validator and requires an online 200. Confirm that 200 comes from the V4 server for the approved exact name before relying on cached reads. [CLI cutover](docs/project/RUNBOOK.md#config-plan06-精确名称与迁移)

The cache file contains one complete JSON object. If the file is damaged, the CLI shows its path and tries to fetch the configuration from the service. A successful download can replace the damaged file. Within a readable cache object, the CLI skips individual entries it cannot decode. Other entries can still supply a validated ETag or a stale fallback on temporary HTTP failures. [Damaged file and restart acceptance](docs/project/CURRENT_STATE.md#config-plan47--2026-12-03) · [Partial cache recovery](docs/project/CURRENT_STATE.md#config-plan37--2026-12-02)

If the CLI reads a new configuration and prints `WARN: failed to save cache file`, it can use the new value for this run. After a restart while the service is unavailable, it can use the last valid copy saved on disk. Check the reported file and directory, then run the CLI with the service reachable so it can save a fresh copy. [Cache troubleshooting](docs/project/RUNBOOK.md#config-plan21-cli-独立-jar)

The CLI checks that each configuration list entry is a JSON object before caching the list or using it to confirm Watch progress. An HTTP 200 containing a non-object entry produces `HTTP_200_PROTOCOL_ERROR: CONFIG_ROW_TYPE`. [Watch and cache acceptance](docs/project/CURRENT_STATE.md#config-plan38--2026-12-02)

The client retries 5xx and network failures, including an interrupted HTTP 200 body. A complete HTTP 200 body with invalid JSON is a protocol error. Only exhausted transient attempts permit stale fallback. A cached configuration must have integral `code: 0` and array `data` to supply an ETag or satisfy a 304 or fallback. A complete HTTP 4xx response, including 429, is terminal and counts as an availability success. An open circuit rejects the request. [Interrupted responses and validation](docs/project/CURRENT_STATE.md#config-plan55--2026-12-03)

Fresh HTTP 200 responses must contain integral `code: 0` and non-null `data`. Configuration data must be an array, while Watch data requires boolean `changed` and a non-negative integral `latestVersion`. A cached body with a missing or unusable ETag remains eligible for transient-failure fallback and sends an unconditional request. Accepting 304 requires a valid cached body and its concrete validator on the request. An ETag returned with the 304 must weakly match that validator. Malformed successful responses are protocol errors. Cache writes use a completed file in the same directory and atomic replacement when supported. The CLI encodes query values once. With the walkthrough data, `--demo.userId=a+b` gives the same allowlist decision as a direct HTTP request using `userId=a%2Bb`.

The demo and export modes both validate the flag name, user ID, Boolean `enabled`, bucket and decision text in an evaluation response. The demo reports an invalid response as `ERROR: evaluate failed` after the configuration read. Export reports the error with the affected batch and keeps its duplicate IDs. [Evaluation response acceptance](docs/project/CURRENT_STATE.md#config-plan39--2026-12-02)

When an HTTP failure includes a usable `X-Trace-Id` response header, the CLI includes `traceId=…` in its diagnostic. A Watch can receive HTTP 429 when requests are arriving too fast or when no waiting slot is available. With the two server loggers set to `DEBUG`, searching for the same ID shows which limit rejected the request. [Watch logs and rejection counters](docs/project/RUNBOOK.md#config-plan12-watch-异步回包与限流)

On HTTP 429, the Watch client also explains whether it stopped during the first configuration read, while waiting for changes, or while reading configuration after a Watch response. Let the limit clear, then restart with the same service address, configuration scope and user home to reuse the cache. The first successful read can confirm the cached value with 304 or fetch the current value with 200. If several clients start together and the first read is refused, start them one at a time. [Manual restart and export checks](docs/project/RUNBOOK.md#429-后手动恢复) · [Concurrent startup and post-save checks](docs/project/CURRENT_STATE.md#config-plan60--2026-12-03)

A Watch that already has a newer revision to report returns immediately. A request that needs to wait uses a slot under both the exact `app`/`env` limit and the process-wide limit. An update or a completed timeout frees that slot. If the client closes its connection early, the slot can stay occupied until the server finishes the poll. [Packaged Watch capacity checks](docs/project/CURRENT_STATE.md#config-plan48--2026-12-03)

### Watch recovery

If the service reports a change while the configuration read is failing, the CLI can show the old cached value and keep the update pending. When reads work again, it fetches directly and applies the result even if the service has received no further writes.

The session subscribes from 0 and reads again after its first valid Watch observation, including an empty namespace at revision 0. `observedRevision` reports what Watch saw. `confirmedCursor` advances only after a valid list 200 or a verified 304, up to the revision observed before the read. A smaller observed revision also triggers a read and can reset the cursor. Watch timeouts report the revision captured during registration. [Rehearse multi-key catch-up after a disconnect](docs/project/RUNBOOK.md#多键更新与断线补读)

When a Watch poll succeeds after an HTTP retry or after the CLI has reported a temporary polling failure, it triggers a conditional list read even at the same revision. This lets a switch to a restored database update the cache when the values differ. [Short interruption and same-revision recovery](docs/project/CURRENT_STATE.md#config-plan54--2026-12-03)

To catch a database switch while Watch requests keep succeeding, add `--demo.watch.recheckOnIdle=true` to the Watch or export command. After two consecutive successful polls report no change, the CLI checks the configuration list with the saved ETag. A verified 304 confirms the cached value. A valid 200 applies the returned configuration. Each successful read resets the count, including reads after changes and during recovery. Scheduled reads use the same recovery window. [Silent-switch acceptance](docs/project/CURRENT_STATE.md#config-plan57--2026-12-03)

The recovery window starts on the first recoverable failure in a logical round. It includes later failures, stale fallbacks and open-breaker refusals. The default is 30 seconds to start new recovery calls, with at least 1 second between failed calls and the next attempt. An in-flight call may finish its internal retries and timeouts after that window, or confirm on success unless the thread was cancelled. Budget exhaustion, terminal HTTP or protocol errors, and cancellation end the Watch session with a nonzero exit. The final status includes the confirmed cursor, pending sync status and end reason. [Reproduce recovery, H2 restart and budget exhaustion](docs/project/RUNBOOK.md#config-plan04-watch-演练)

Watch logs the first recovery warning and reports changes in the request stage, progress, failure or trace ID. It skips consecutive identical warnings and reports how many it skipped as `suppressedRecoveryWarnings` when the round succeeds or the session ends. A successful `Watch round` line shows where the client caught up. [Reading recovery warnings](docs/project/RUNBOOK.md#怎样判断最后一次请求为什么失败)

### Rehearse a configuration change

From the repository root, use JDK 17 and Python 3.11 or newer. On Linux or macOS, use `./mvnw` and `python3` for the same steps.

```powershell
.\mvnw.cmd -q -B clean verify
python -B config-center-server/src/test/fixtures/standalone_cli.py --scenario config-change
```

The walkthrough starts an isolated loopback H2 server and runs a copy of the client JAR with its own cache. One Watch session confirms revisions `1`, `2` and `3` and reads the values `10`, `20` and `10`. A fixture drops the successful v2 update response. Retrying its number recovers the v2 result. A stale write receives `409`, and the same numbered retry after rollback still returns v2 while v3 is current. The script prints the HTTP results, history, Watch confirmations and both JAR fingerprints. Server and client logs are under `target/standalone-cli-*/`. The `cli-recovery` CI job runs the smoke test and configuration walkthrough and uploads fixture logs on failure. [Verified results](docs/project/CURRENT_STATE.md#config-plan65--2026-12-03) · [CI jobs](docs/project/RUNBOOK.md#查看-github-ci)

### Export records with a live configuration limit

Run this walkthrough after building both JARs. It uses an isolated H2 server, a private client cache and 15 synthetic record IDs.

```powershell
python -B config-center-server/src/test/fixtures/standalone_cli.py --scenario export
```

The same Java process takes the same ordered batch six times. It exports the first 10 IDs at v1 and all 15 after the numbered update commits as v2 and its reply is lost. The original-number retry and a rejected stale write both leave the export at 15. Rolling back saves v3 and restores the first 10 IDs. A later retry returns the original v2 result. The exporter still produces 10 IDs at v3. The fixture checks each ordered export and independently reads the current value, history and namespace revision over HTTP. [Lost-reply walkthrough in Chinese](docs/project/DEMO.md#保存成功但没收到回复)

To try the consumer interactively, choose an existing configuration in your local server. For example, set `export.limit` to `2` in `demo-app/dev` and start the CLI:

```powershell
java -jar config-center-client/target/config-center-client-1.0.0.jar --demo.export.key=export.limit --demo.app=demo-app --demo.env=dev
```

The limit accepts ASCII decimal digits in the range `1..2147483647`. After the `Export policy` line shows the adopted key version and limit, enter a JSON array of string IDs on one UTF-8 line, such as `["r-3","r-1","r-2"]`. The `Export result` line contains the key version and the first two IDs in input order. Duplicate IDs are preserved. Edit the limit in another terminal, wait for the new policy, then submit the same batch again. A missing key or invalid limit at startup produces an explanatory error when you request an export. Export mode watches until standard input ends (Ctrl+Z then Enter on Windows, Ctrl+D on Unix) or Watch encounters a terminal failure.

When redirecting a UTF-8 batch file to either export mode, the file may begin with a single byte-order mark (BOM).

If the exporter starts with an invalid limit, each submitted batch receives an error until a usable limit arrives. Once a usable limit is active, a later invalid value leaves that limit in use. A rollback to usable content takes effect under the new version created by the server. [Limit repair and rollback verification](docs/project/CURRENT_STATE.md#config-plan74--2026-12-04)

With a valid export policy, each input line produces one `Export result`. A malformed line returns an `error` result, then the exporter processes the next line. End of input can still produce exit code 0 after batch errors, so check each result when processing a file. [Mixed-file verification](docs/project/CURRENT_STATE.md#config-plan73--2026-12-04)

If the program receiving the results closes its pipe early, the exporter reports the failed write on standard error and exits with an error. Keep standard error available to diagnose an interrupted export. [Closed-output verification](docs/project/CURRENT_STATE.md#config-plan75--2026-12-04)

### Save export results for another program

Save one UTF-8 JSON array per line in `batches.jsonl`. With the local server running and `export.limit` set in `demo-app/dev`, run the helper with Python 3 from the repository root.

```powershell
python -B config-center-client/scripts/export_jsonl.py --input batches.jsonl --output results.jsonl --log export.log -- java "-Dfile.encoding=UTF-8" -jar config-center-client/target/config-center-client-1.0.0.jar --demo.export.key=export.limit --demo.app=demo-app --demo.env=dev
```

Read `results.jsonl` after exit code 0. The helper checks for one result per input batch. A top-level `error` counts as that batch's result, and later batches can still succeed. Empty input can produce an empty file. If the exporter exits with an error or the counts differ, the helper returns a nonzero status, preserves any previous results file and appends diagnostics to `export.log`. Use distinct paths for input, output and diagnostics. [Verification and file behavior](docs/project/RUNBOOK.md#导出为下游结果文件)

The helper reports `Export summary` on standard error and appends it to the diagnostic log. `Published` confirms that the complete results file is ready and lists the totals for successful batches and batches that returned errors. The summary lists the first ten input line numbers with errors and the number of any further errors. Match result rows to input lines to find every error. `File delivery failed` means this attempt produced no new results file. Once the Java exporter has announced its selection, `Selected scope` shows the application, environment and key on both success and failure. Check `Export policy` in the log for the configuration actually read. [Read the summary](docs/project/RUNBOOK.md#读懂导出结束汇总)

Fix a malformed batch at its input line. For `export key missing`, read back the exact application, environment and key, then create the limit if it is absent. [One walkthrough for all three cases](docs/project/DEMO.md#导出失败后重跑)

If the server is unreachable or Watch runs out of recovery time, look for `Watch ended` in the latest part of `export.log`. When `failure` reads `CIRCUIT_OPEN`, `lastRequestFailure` shows the latest request that failed during that recovery window, when available. A failed run can log rows it generated before stopping. After the service is healthy, rerun the same command with the same input. It processes the file from the first batch and replaces the results only after the complete run succeeds. [Interrupted export walkthrough](docs/project/DEMO.md#导出失败后重跑)

If replacement fails, the terminal and the diagnostics file name the results path. On Windows, close any program holding that file open, then retry the same export. The previous results remain available during the failed attempt. [File replacement verification](docs/project/CURRENT_STATE.md#config-plan83--2026-12-04)

Give parallel exports separate result and log files when you need to keep both runs. With a shared result path, each successful replacement publishes one complete file, and the last successful replacement determines the final contents. [Parallel export verification](docs/project/CURRENT_STATE.md#config-plan84--2026-12-04)

To see two exports from the same input, start with an empty H2 database, save a limit of 3, then raise it to 5. The walkthrough compares the two result files and their configuration history. [File export walkthrough in Chinese](docs/project/DEMO.md#从空库导出两份结果文件)

Two environments can use the same export key at the same version with different limits. If an export succeeds with unexpected results, check `Selected scope` and read back that exact configuration before retrying. [Wrong-environment walkthrough](docs/project/DEMO.md#导出已成功但环境选错)

### Export during a configuration read outage

After building both JARs, run the recovery scenario from the repository root:

```powershell
python -B config-center-server/src/test/fixtures/standalone_cli.py --scenario export-recovery
```

A loopback proxy returns HTTP 503 for configuration-list reads while Watch can still reach the isolated server. The consumer sees revision 2, keeps its confirmed cursor at 1, and exports the first 10 IDs with its previously adopted v1 limit. Once reads resume, it picks up v2 and exports all 15 IDs without another write. The fixture also submits an invalid limit. Watch can confirm that it read revision 3 while the exporter explains the invalid value and continues using v2. The version on each `Export result` identifies the policy used for that batch. [Acceptance results](docs/project/CURRENT_STATE.md#config-plan28--2026-12-02)

`Export status` distinguishes a temporary configuration outage, a missing export key, and an unusable limit. When the exporter can continue, the message gives the last usable version and limit. It reports the active limit again once it confirms a usable value. A freshly started exporter with only cached data waits for the server to confirm a configuration before releasing the first batch. If the recovery window expires, it exits with an error and preserves the cache. [Read the export messages during a restart](docs/project/DEMO.md#看懂导出客户端的状态) · [Startup outage and recovery checks](docs/project/CURRENT_STATE.md#config-plan71--2026-12-04)

Watch's `confirmedCursor` is progress for the whole application and environment. The version in each `Export result` is the limit actually used for that batch. The file wrapper saves these results to JSONL and writes the status messages to its log file. [Saving results for another program](#save-export-results-for-another-program)

### Roll out export deduplication

Build both JARs and run the isolated walkthrough. The same Java process handles the same record IDs with the flag off, with access limited to the allowlist, at a 50% rollout, and after rollback. It compares actual outputs for users in buckets 49 and 50 and checks that the configuration limit and its history stay the same. [Two-user walkthrough in Chinese](docs/project/DEMO.md#给部分用户开启导出去重)

```powershell
python -B config-center-server/src/test/fixtures/standalone_cli.py --scenario export-rollout
```

For an interactive run, set `export.limit` to `5` in `demo-app/dev`. In the same namespace, create `export.deduplicate` with `enabled: true`, `rolloutPercentage: 50` and `allowlist: ["qa+rollout"]`. [Local write examples](#local-walkthrough)

```powershell
java -jar config-center-client/target/config-center-client-1.0.0.jar --demo.export.key=export.limit --demo.export.deduplicateFlag=export.deduplicate --demo.app=demo-app --demo.env=dev
```

In this mode, send each batch as a single JSON line with `userId` and `ids`.

```json
{"userId":"qa+rollout","ids":["r-3","r-3","r-1","r-2"]}
```

The CLI fetches the flag decision for each valid batch. An enabled decision keeps each ID's first occurrence before applying the configured limit. A disabled decision keeps duplicates. If evaluation fails, the result keeps duplicates and reports the error in `deduplication`. In `Export result`, `version` identifies the configuration used for that batch, and `deduplication` includes the flag decision and bucket or the evaluation error. Start with just `--demo.export.key` to use array input and export duplicates. [Acceptance results](docs/project/CURRENT_STATE.md#config-plan29--2026-12-02)

The same flag name can have different settings in each environment. The isolated walkthrough enables deduplication for a pilot user in development and checks the resulting file and flag history for both environments. [Per-environment verification](docs/project/RUNBOOK.md#按环境启用导出去重)

Each batch uses the export limit in effect when it starts processing. An update or rollback while that batch waits for its flag decision takes effect for the next batch once the client has confirmed the new limit, including when the next line is already queued. [In-flight batch verification](docs/project/CURRENT_STATE.md#config-plan76--2026-12-04)

If the flag request receives a 503 and succeeds on retry, the retry can pick up a flag change. The batch still uses the limit it started with. The next batch uses the newly confirmed limit. [Retry walkthrough](docs/project/RUNBOOK.md#去重重试期间调整设置)

If flag evaluation keeps returning 503, export continues with duplicates and the client temporarily pauses its flag requests. Configuration updates can still change the limit for later batches. The same process resumes deduplication when evaluation succeeds again. [Recovery walkthrough](docs/project/RUNBOOK.md#去重服务持续报错后恢复)

Configuration reads and flag evaluation can recover independently. If evaluation recovers first, batches can deduplicate using the last usable limit. If configuration reads recover first, batches can use the new limit while keeping duplicates. The same process applies both when the two reads are available again. [Both recovery orders](docs/project/RUNBOOK.md#配置读取与去重同时故障)

## Concurrent writes and lost responses

If two updates to the same configuration use the same `expectedVersion`, only one can save from that version. The competing write returns HTTP 409. Read the current row and history before choosing whether to submit a new write. `expectedVersion` checks an existing row. Creating a missing row and updating without a version condition remain supported. Configuration writes commit the current row, history and namespace revision together, and Watch signals after commit.

On HTTP 403, check whether the write key is authorized for the exact `app` and `env`. On HTTP 409, read the message as well as the code. A stale version calls for reading the current value before deciding on a new save. A message that the number belongs to a different write calls for checking the original body and using a fresh number for a new operation. Keep the response's `X-Trace-Id` to locate the attempt in the logs. [Rehearse both 409 responses, a rejected write, and a lost reply](docs/project/DEMO.md#排查写入拒绝和断线)

A lost connection on an unnumbered write leaves the result uncertain. Use a new connection to read the current value and history. History can show that the intended value was saved even when a later write replaced it. [Unnumbered write readback](docs/project/RUNBOOK.md#config-plan05-并发与结果读回)

Exact namespaces have separate revisions and Watch waiters. InnoDB may still abort one of two concurrent inserts. The aborted write returns 409 and leaves no partial state. [MySQL concurrency and V3 comparison](docs/project/WRITE_CONSISTENCY.md) · [Reproduce the concurrency and lost-response scenarios](docs/project/RUNBOOK.md#config-plan05-并发与结果读回)

### Retrying a numbered write

All four existing write paths accept the optional `Idempotency-Key` header. Generate a number before sending a new operation and keep it with the original body. Use 1–128 ASCII letters, digits, dots, underscores or hyphens. The exact app/env and the case-sensitive number identify a receipt across all four paths.

The first success returns `Idempotency-Replayed: false`. While the database retains the receipt, retrying the same number and intent returns the original `data` and `Idempotency-Replayed: true`, even if a later write has updated the object. Each response carries the trace for its own HTTP attempt. A number used with a different intent returns 409. Current write authorization applies to every attempt. If claim contention returns 409, retry with the original number and body after checking the response message. Use a new number for a new operation. [HTTP examples](examples.http) · [Receipt contract and retention](docs/project/WRITE_RECEIPTS.md)

After restoring an older backup, a successful write made after the backup can be missing along with its receipt. The same request can save again if its version condition still matches, or receive HTTP 409 if it conflicts with the restored state. Check the original request and the recovered history before resuming retries. [MySQL recovery rehearsal](docs/project/RUNBOOK.md#mysql-较早备份恢复)

The same request number can be used for separate flag saves in two environments. The export walkthrough checks each original receipt, the two flag histories and the resulting files after retrying both saves. [Same-number flag walkthrough](docs/project/RUNBOOK.md#两个环境用同一编号保存开关)

After rolling a flag back, retrying the earlier numbered save returns its original receipt. A fresh evaluation and export use the current flag. [Interview walkthrough and result files](docs/project/INTERVIEW.md#演示回滚后的旧回执与当前导出)

The walkthrough also sends a new flag setting under the old number. The service returns `409` and exports keep using the current setting. Sending the same new setting under a fresh number saves it and updates the export. [Number-conflict rehearsal](docs/project/RUNBOOK.md#两个环境用同一编号保存开关)

When two clients send flag saves with the same number together, the concurrent walkthrough checks which setting was saved, what each client received, and which setting the exported files use. [Concurrent flag saves](docs/project/RUNBOOK.md#并发使用同一编号保存开关)

If the connection closes during a flag save, retry with the same number and body. The disconnect walkthrough compares an undelivered request with a save whose reply was lost, using real export files on each side of the retry. [Flag saves after a disconnect](docs/project/RUNBOOK.md#保存开关时连接断开)

The MySQL restart walkthrough recovers the original flag receipt in a new service process, saves a newer setting under a new number, and checks which version the export uses. [Flag receipts after a server restart](docs/project/RUNBOOK.md#重启服务后重试开关保存)

The flag restore walkthrough uses two private MySQL instances to compare retrying a receipt preserved by the backup with retrying a write made after that backup. Both databases are checked against the actual export files. [Flag receipts after restoring a backup](docs/project/RUNBOOK.md#恢复较早备份后重试开关保存)

The same walkthrough can save a different setting on the restored database first. It then checks the stale request's version conflict and saves the intended change under a fresh number using the current version. [Interview comparison and result files](docs/project/INTERVIEW.md#演示恢复备份后的两种重试结果) · [Version conflict procedure](docs/project/RUNBOOK.md#恢复库已有更新时重试开关保存)

The four write handlers share a web adapter for authorization, request numbers and response envelopes. Each service uses one persistence path for saves and rollbacks. The packaged rehearsal compares both builds against identical data and replays the baseline's four receipts on the same V5 database. [Write architecture](docs/project-map.md#numbered-writes) · [Compatibility rehearsal](docs/project/RUNBOOK.md#config-plan08-写入调用链对照)

### Follow a save in the history page

On a fresh local demo, send the numbered requests for `receipt.demo` in order. Replaying the first request after saving the second value returns the saved result from version 1. The current-value and history requests then show that version 2 is active and there are two saves. [Numbered requests](examples.http)

In the [history page](#browse-configuration-history), query `demo-app`, `dev`, and `receipt.demo`. Compare the current version 2 with version 1 to see the values `next` and `first`. Read **当前版本** when you need the value in use, and read the receipt when you need the result of one particular save.

The automated browser check also has two clients save from version 1 at the same time. One creates version 2 and the other receives HTTP 409. It drops the reply to the successful version 3 write, then saves version 4. Repeating the original body and number returns version 3. The page shows version 4 as current and four saved versions in total. [Browser check](#browse-configuration-history) · [Measured results](docs/project/CURRENT_STATE.md#config-plan45--2026-12-02)

## Public API

| Method | Path | Write authorization | Purpose |
| --- | --- | --- | --- |
| `GET` | `/api/ping` | none | Liveness-style application response |
| `POST` | `/api/configs` | `X-API-Key` | Create or update a configuration |
| `GET` | `/api/configs` | none | List configurations; supports `If-None-Match` |
| `GET` | `/api/configs/{key}` | none | Read one configuration |
| `GET` | `/api/configs/history` | none | Read bounded configuration history |
| `POST` | `/api/configs/rollback` | `X-API-Key` | Restore a snapshot as a new version |
| `GET` | `/api/configs/watch` | none | Long-poll a namespace revision |
| `POST` | `/api/features` | `X-API-Key` | Create or update a Feature Flag |
| `GET` | `/api/features` | none | List Feature Flags |
| `GET` | `/api/features/evaluate` | none | Evaluate one user; `userId` must be nonblank and at most 200 characters |
| `GET` | `/api/features/history` | none | Read bounded Feature Flag history |
| `POST` | `/api/features/rollback` | `X-API-Key` | Restore a Feature Flag snapshot as a new version |

All normal JSON responses use `code`, `message`, `data`, and `traceId`. Matching entity tags and a standalone `If-None-Match: *` return HTTP 304 with ETag, trace ID and an empty body for both empty and populated configuration lists. See `examples.http` for ready-to-run requests.

Both databases compare `app`, `env`, configuration keys and flag names exactly, including case, accents, leading and trailing spaces and Unicode composition. Use the exact spelling for writes, reads and Watch. An absent spelling has an empty list and revision 0 or a 404 for an individual lookup or evaluation. Authorized writes apply to the configured exact scope. Local reads retain their existing access rules. The rollout bucket remains stable for the current flag's exact name and user ID.

History reads return newest business versions first and keep the existing list response envelope. Both history endpoints default to the newest 50 snapshots; `limit` accepts `1..200`, and an optional positive `beforeVersion` is an exclusive business-version cursor. To read the next page, use the smallest `version` from the current page as `beforeVersion`. Calls that previously omitted pagination now receive at most 50 snapshots rather than the complete history.

History and rollback use the precise current object's ID. A migrated history entry may show its original spelling for audit. Use the current exact name to query or roll back that entry.

Configuration-list data and its weak ETag come from one ordered in-memory snapshot. Database sort orders can differ. The hash encodes the length and value of each response item field, so reset business versions cannot hide changed values or descriptions.

Configuration watch requires `sinceVersion >= 0` and `timeoutSeconds` within `1..60`. Each completed long-poll response preserves its own request trace ID in both the `X-Trace-Id` header and JSON body, including timeout and write-triggered notification paths. Pending watch requests are bounded per server process: the global and per-namespace limits reject excess requests with the standard HTTP 429/code `4290` error envelope instead of allocating another waiter.

Within one server process, concurrent first writes to different keys in the same `app + env` namespace are serialized through a bounded 256-stripe lock, so both writes commit with distinct history rows and a monotonic namespace revision.

Write requests validate string lengths and require positive expected and rollback target versions when supplied. Rollback reasons allow up to 500 UTF-16 code units. Both histories retain the target-version prefix and full input, up to 533 code units. Feature Flag allowlists accept at most 20 non-blank entries of 32 characters each. Invalid bodies or query types return HTTP 400/code `4001`. Unexpected server failures return code `5000` and `系统异常`. Diagnostic details and the stack trace are logged with the response trace ID.

The local rate limiter groups requests by source address, HTTP method, and matched route pattern, with an access-order bucket cap to bound memory use. Micrometer exposes the monotonic FunctionCounter as `config_center_rate_limit_blocked`; Prometheus renders the counter sample as `config_center_rate_limit_blocked_total`. Watch metrics expose current pending waiters and active namespaces as `config_center_watch_pending` and `config_center_watch_namespaces`, while the monotonic rejection FunctionCounter `config_center_watch_rejected` is rendered by Prometheus as `config_center_watch_rejected_total`.

## Main configuration

| Setting | Default | Meaning |
| --- | --- | --- |
| `server.port` | `8080` | Server HTTP port |
| `server.address` / `SERVER_ADDRESS` | `127.0.0.1` | Direct JAR process listening address; Compose overrides it to `0.0.0.0` only inside the container |
| `SERVER_BIND_ADDRESS` (Compose) | `127.0.0.1` | Host address for the published container port; distinct from `SERVER_ADDRESS` |
| `spring.profiles.default` | `local` | Uses the zero-dependency H2 development profile when no profile is selected |
| `spring.datasource.url` (`local`) | in-memory H2 | Local persistence; data is lost when the process ends |
| `CONFIG_CENTER_DB_URL` / `CONFIG_CENTER_DB_USERNAME` / `CONFIG_CENTER_DB_PASSWORD` (`mysql`) | none | Required MySQL connection settings; startup fails when any value is missing |
| `rate-limit.enabled` | `true` | Enables per-process API rate limiting |
| `rate-limit.capacity` | `5` | Initial token-bucket capacity |
| `rate-limit.refill-per-second` | `5` | Token refill rate |
| `rate-limit.max-buckets` | `256` | Maximum process-local rate-limit buckets; least-recently-used entries are evicted |
| `config-watch.max-pending-waiters` | `256` | Maximum pending Watch requests in one server process |
| `config-watch.max-pending-per-namespace` | `64` | Maximum pending Watch requests for one `app/env` namespace |
| `security.api-keys` | one local/test `demo-app/dev` key | Configuration and Feature Flag write authorization mappings; MySQL requires nonblank `CONFIG_CENTER_API_KEY` and does not use the development fallback |
| `demo.http.*` | `800/3000 ms` | Client connect/read timeouts |
| `demo.watch.timeoutSeconds` / `demo.watch.readTimeoutMarginMs` | `10 s` / `2000 ms` | Long-poll timeout and extra client read margin |
| `demo.watch.rounds` | `5` | Maximum completed logical rounds. Set 0 for the one-shot read and feature evaluation |
| `demo.watch.recheckOnIdle` | `false` | Opt in to a conditional list read after two consecutive no-change polls in Watch and export |
| `demo.watch.recoveryTimeoutSeconds` / `demo.watch.recoveryRetryIntervalMs` | `30 s` / `1000 ms` | Recovery scheduling window and minimum retry interval. Both must be positive and convertible to nanoseconds |

## Known limits

- The `local` profile uses in-memory H2 and Hibernate `ddl-auto=update`. The persistent Compose path and MySQL integration job each use a single MySQL version and a single server process; there is no database-version matrix.
- Persistent data is a local Docker named volume, not a backup or production migration strategy. `down -v` intentionally destroys that development data and rebuilds an empty schema through Flyway.
- The configured API Key is plaintext and intended only for local learning; it is not a replacement for secret management or user authentication.
- Rate-limit buckets and long-poll waiters are process-local; multiple server instances do not coordinate them.
- The client is a demonstration CLI, not a published SDK, and its Java package still uses the legacy name `com.example.democlient`.
- The cache is a user-home JSON file without encryption or cross-process locking.
- Successful numbered writes retain one private receipt each. Plan backups for both history and receipts. Replays depend on stored receipts and a server that supports numbered writes.
- The browser history page provides local read-only inspection. Operator authentication, RBAC, multi-tenancy, and distributed deployment are outside the current scope.

## Project documentation

- [Architecture map](docs/project-map.md) and [example requests](examples.http)
- [Current verification](docs/project/CURRENT_STATE.md) and [runbook](docs/project/RUNBOOK.md)
- [Exact identity and V4 migration](docs/project/IDENTITY_MIGRATION.md)
- [Numbered writes and durable receipts](docs/project/WRITE_RECEIPTS.md)
- [Maintainer entry point](AGENTS.md) and [documentation index](docs/project/SUPPORTING_DOCS_MANIFEST.md)
- [GPT Project setup](docs/项目源文件/00-START_HERE.md) and [proposed upgrade roadmap](docs/项目源文件/UPGRADE_ROADMAP.md)
