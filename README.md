# config-center

A Java 17 and Spring Boot configuration center for application settings and feature flags. An application can read its own settings, respond to changes while it runs, and roll out a feature to selected users. Operators can inspect version history and roll back by creating a new version.

Start with the [three-minute interview demo](docs/project/INTERVIEW.md) or use the [Java consumer guide](docs/project/INTEGRATION.md) to read settings from another application.

## Download and verify the interview demos

1. Sign in to GitHub, open a successful CI run for `master`, and download `config-center-interview-demos` under **Artifacts**. [GitHub Actions](https://github.com/MyKr-YSteinsK/config-center/actions/workflows/ci.yml)
2. Extract the ZIP and open its `README.md`. It points you to the first file for each of the four demos.
3. With Python 3.11 or later, run `python -B verify.py` in the folder containing `manifest.json` and `verify.py`. Append `--commit` and the full SHA from the CI run to verify that exact build.

The download shows a lost write reply recovered from MySQL, a flag rolled out and withdrawn, an interrupted export retried, and Watch clients recovered after rate limiting. The verifier checks the build, file digests and actual results, then reports each demo separately. [Evidence index](docs/project/EVIDENCE.md)

## Prerequisites and build

Use a JDK 17. The Maven Wrapper fetches Maven and the dependencies on the first build. Python 3.11 or later runs the demos. Docker is used for the persistent local stack.

```powershell
.\mvnw.cmd -q -B clean verify
```

On Linux or macOS, use `./mvnw` in place of `.\mvnw.cmd`. The server and CLI produce executable JARs. The consumer module produces a regular Maven library.

## Run the first demo

From the repository root, run the packaged demo. It starts an empty in-memory H2 service on a temporary loopback port and closes the service and CLI when it finishes.

```powershell
python -X utf8 -B config-center-server/src/test/fixtures/interview_demo.py
```

Follow the saved version, the recovered original write result, and the actual exported rows. [Walkthrough](docs/project/DEMO.md)

## Quick start: H2

Start the default profile for interactive use. Its in-memory state lasts for the life of this process.

```powershell
java -jar config-center-server/target/config-center-server-1.0.0.jar
```

Use [examples.http](examples.http) to make a sample write. It uses the built-in local H2 key for `demo-app/dev` unless you have overridden it. See the local endpoints for [Health](http://127.0.0.1:8080/actuator/health), [Swagger UI](http://127.0.0.1:8080/swagger-ui/index.html), and [read-only history](http://127.0.0.1:8080/config-history/index.html).

Read the same namespace with the standalone CLI.

```powershell
java -jar config-center-client/target/config-center-client-1.0.0.jar --demo.baseUrl=http://127.0.0.1:8080 --demo.app=demo-app --demo.env=dev
```

See the [runbook](docs/project/RUNBOOK.md) for Watch, file export, cache, and recovery commands.

## Persistent start: MySQL + Docker Compose

Create a private `.env` from [the example](.env.example) if you do not already have one. Choose local credentials for MySQL and the API key before running Compose. The application uses the dedicated MySQL application account, and Compose publishes the HTTP port on host loopback by default.

```powershell
docker compose up -d --build --wait
docker compose ps
```

Flyway applies V1 through V5 on a fresh database. For an existing pre-V4 database, follow the [identity migration and backup procedure](docs/project/IDENTITY_MIGRATION.md) first. `docker compose down` stops services and retains the database volume for the next startup. [Persistent stack and isolated tests](docs/project/RUNBOOK.md#mysql-和-compose)

## Architecture

| Component | What it demonstrates |
| --- | --- |
| `config-center-server` | Scoped HTTP API, Spring transactions, JPA with MySQL and Flyway, versioned writes and rollback, request receipts, long polling, rate limits and Micrometer |
| `config-center-client` | Standalone Java CLI with conditional reads, bounded Watch recovery, disk cache and file export |
| `config-center-consumer` | Java 17 library with typed configuration snapshots and server-side flag evaluation over the existing read routes |

A configuration write commits the current value, history and namespace revision together. A numbered write also commits its original success result. Watch wakes after commit, and the CLI confirms the change by reading it. [Architecture map](docs/project-map.md) · [Numbered write contract](docs/project/WRITE_RECEIPTS.md)

## Public API

Use exact `app` and `env` strings in queries and request bodies. Configuration keys and flag names also match exactly. Writes use a scoped `X-API-Key` and may carry `Idempotency-Key`. See [working requests](examples.http) and [Swagger UI on the local server](http://127.0.0.1:8080/swagger-ui/index.html).

| Method and path | Purpose |
| --- | --- |
| `GET /api/ping` | Service check |
| `GET /api/configs` | List one namespace, with ETag and conditional 304 |
| `GET /api/configs/{key}` | Read a key |
| `POST /api/configs` | Save a configuration |
| `GET /api/configs/history` | Read version history using a bounded cursor |
| `POST /api/configs/rollback` | Save a new version from an old one |
| `GET /api/configs/watch` | Wait for a namespace revision change |
| `POST /api/features` | Save a feature flag |
| `GET /api/features` | List flags in one namespace |
| `GET /api/features/evaluate` | Evaluate a flag for a user |
| `GET /api/features/history` | Read flag version history |
| `POST /api/features/rollback` | Withdraw a flag change with a new version |

## Known limits

The service targets one local instance. Keep traffic on the existing trusted/loopback boundary. Read routes carry no user authorization. Watch slots and HTTP rate-limit state are process-local. The history page is read-only, and the repository provides neither a hosted service nor a published Maven library. [Scope and compatibility](docs/project/PROJECT_BRIEF.md)

## Project documentation

- [Three-minute interview demo and talking points](docs/project/INTERVIEW.md)
- [Evidence index with CI, reproducible scenarios and archived reports](docs/project/EVIDENCE.md)
- [Java integration guide](docs/project/INTEGRATION.md)
- [Current state](docs/project/CURRENT_STATE.md) · [Stage review](docs/project/STAGE_REVIEW.md) · [Maintainer entry](AGENTS.md)
