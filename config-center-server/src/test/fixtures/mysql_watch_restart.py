"""Verify that a packaged CLI keeps watching across a server restart on isolated MySQL."""
import argparse
from contextlib import ExitStack
from functools import partial
import hashlib
import json
import os
from pathlib import Path
import shutil
import socket
import tempfile
import time
from urllib.parse import urlencode

from identity_upgrade import private_mysql, versions, wait_until
from jar_process import LoggedProcess, resolve_java
from standalone_cli import (CACHE_FILE, CLIENT_JAR, FEATURES, USER, client_command, config_value, pending_waiters,
                            post_scoped, wait_for_confirmed_round, wait_for_watch_progress)
from write_outcome import CONFIGS, JAR, ROOT, MysqlReadback, request
from write_receipt_restore import instance_identity, write_json


SCOPE = {"app": "mysql-watch-restart", "env": "dev"}
FIXTURE_KEY = "mysql-watch-restart-fixture-only"
LIMIT, MODE = "batch.limit", "notice.mode"
SCOPE_QUERY = urlencode(SCOPE)
HISTORIES = {LIMIT: [(3, "10"), (2, "20"), (1, "10")], MODE: [(2, "compact"), (1, "normal")]}
WATCH_TIMEOUT = 10
RECOVERY_TIMEOUT = 120


def server_process(java, run, env, stage, port=0, *, scope=SCOPE, rate_limited=False):
    command = [str(java), "-jar", str(JAR), "--spring.config.location=classpath:/",
               "--spring.profiles.active=mysql", "--server.address=127.0.0.1", f"--server.port={port}",
               "--server.shutdown=immediate",
               f"--security.api-keys[0].key={FIXTURE_KEY}", f"--security.api-keys[0].app={scope['app']}",
               f"--security.api-keys[0].env={scope['env']}",
               "--logging.level.org.springframework.web.servlet.DispatcherServlet=DEBUG"]
    if not rate_limited:
        command.append("--rate-limit.enabled=false")
    return LoggedProcess(command, run / f"{stage}.log", stage=stage, cwd=run, env=env, stop_timeout=15)


def sql_snapshot(sql, *, scope=SCOPE):
    app = scope["app"].encode("utf-8").hex()
    env = scope["env"].encode("utf-8").hex()
    match = f"app = X'{app}' AND env = X'{env}'"
    return {
        "current": sql.select(f"SELECT id, config_key, version, config_value, lock_version, updated_at, description "
                              f"FROM config_item WHERE {match} ORDER BY config_key"),
        "history": sql.select(f"SELECT owner_id, config_key, version, config_value, id, action, operator, reason, "
                              f"created_at, description FROM config_item_history WHERE {match} "
                              "ORDER BY config_key, version DESC"),
        "revision": sql.select(f"SELECT revision, id, lock_version FROM config_namespace_revision WHERE {match}"),
        "flyway": versions(sql),
        "database": sql.select("SELECT @@server_uuid"),
    }


def config_rows(rows):
    return [(row["key"], *config_value(row)) for row in rows]


def check_snapshot(port, sql, histories, revision, *, scope=SCOPE):
    expected = [(key, *history[0]) for key, history in histories.items()]
    scope_query = urlencode(scope)
    current = request(port, "GET", f"{CONFIGS}?{scope_query}").expect()
    assert config_rows(current) == expected, current
    history = {key: request(port, "GET", f"{CONFIGS}/history?{urlencode({**scope, 'key': key})}").expect()
               for key in histories}
    assert {key: [config_value(row) for row in entries] for key, entries in history.items()} == histories, history
    watch = request(port, "GET", f"{CONFIGS}/watch?{scope_query}&sinceVersion=0&timeoutSeconds=1").expect()
    assert watch == {"changed": True, "latestVersion": revision}, watch
    snapshot = {"http": {"current": current, "history": history, "watch": watch}}
    if sql is None:
        return snapshot

    stored = sql_snapshot(sql, scope=scope)
    assert [(key, int(ver), value) for _, key, ver, value, *_ in stored["current"]] == expected, stored
    owners = {key: identifier for identifier, key, *_ in stored["current"]}
    assert [row[:4] for row in stored["history"]] == [
        [owners[key], key, str(ver), value] for key, entries in histories.items() for ver, value in entries], stored
    assert [int(row[0]) for row in stored["revision"]] == [revision], stored
    assert [row[0] for row in stored["flyway"]][:5] == ["1", "2", "3", "4", "5"], stored
    assert all(row[2] == "1" for row in stored["flyway"]), stored
    snapshot["sql"] = stored
    return snapshot


def seed(save):
    for key, value in ((LIMIT, "10"), (MODE, "normal")):
        assert config_value(save(CONFIGS, key=key, value=value).expect()) == (1, value)
    for key, value in ((LIMIT, "20"), (MODE, "compact")):
        assert config_value(save(CONFIGS, key=key, value=value, expectedVersion=1).expect()) == (2, value)
    restored = save(CONFIGS + "/rollback", key=LIMIT, targetVersion=1, reason="Restart fixture rollback").expect()
    assert config_value(restored) == (3, "10"), restored
    save(FEATURES, name="smoke-feature", enabled=True, rolloutPercentage=0, allowlist=[USER]).expect()


def watch_environment(environment, run):
    excluded = ("SPRING_", "SERVER_", "SECURITY_", "LOGGING_", "MANAGEMENT_", "RATE_LIMIT_", "CONFIG_WATCH_",
                "DEMO_", "JDK_JAVA_OPTIONS", "_JAVA_OPTIONS", "JAVA_TOOL_OPTIONS")
    env = {key: value for key, value in environment.items() if not key.upper().startswith(excluded)}
    env["JAVA_TOOL_OPTIONS"] = f'-Djava.io.tmpdir="{run.as_posix()}" -Dfile.encoding=UTF-8'
    return env


def watch_process(java, run, env, port, *, scope, rounds, timeout):
    home = run / "client"
    home.mkdir()
    client_jar = home / CLIENT_JAR.name
    shutil.copyfile(CLIENT_JAR, client_jar)
    command = client_command(java, client_jar, port, scope=scope)
    command.extend((f"--demo.watch.rounds={rounds}", f"--demo.watch.timeoutSeconds={timeout}",
                    f"--demo.watch.recoveryTimeoutSeconds={RECOVERY_TIMEOUT}"))
    return LoggedProcess(command, run / "client.log", stage="MySQL Watch CLI", cwd=run, env=env, stop_timeout=10)


def stop_server_for_watch_outage(server):
    # End the fixture JVM while the poll is pending, before shutdown hooks can write a response.
    stopped_at = time.monotonic()
    server.process.kill()
    server.wait(15)
    return stopped_at


def wait_for_watch_outage(client, port, revision, *, source="etag-304"):
    with socket.socket() as connection:
        connection.settimeout(1)
        assert connection.connect_ex(("127.0.0.1", port)) != 0, "Expected the service port to be unavailable"
    with client.log.open("rb") as log:
        progress = f"observedRevision={revision}, confirmedCursor={revision}, pendingSync=false, source={source}"
        failure = wait_for_watch_progress(client, log, "WARN: Watch recovery pending (watch poll):", progress)
        assert "Network request failed after 3 attempts" in failure, failure
        return log.tell()


def exercise(run, sql, environment):
    env = watch_environment(environment, run)
    java = resolve_java()
    cache = run / "client" / CACHE_FILE
    old_server = server_process(java, run, env, "before-restart")
    initial_rows = [(key, *history[0]) for key, history in HISTORIES.items()]
    with ExitStack() as client_lifetime:
        with old_server.serving(80) as port:
            empty = sql_snapshot(sql)
            assert not (empty["current"] or empty["history"] or empty["revision"]), "Expected a fresh fixture scope"
            save = partial(post_scoped, port, scope=SCOPE, api_key=FIXTURE_KEY)
            seed(save)
            before = check_snapshot(port, sql, HISTORIES, 5)
            assert before["http"]["history"][LIMIT][0]["action"] == "ROLLBACK", before
            write_json(run / "before-restart.json", before)

            client = client_lifetime.enter_context(watch_process(java, run, env, port, scope=SCOPE,
                                                                rounds=3, timeout=WATCH_TIMEOUT))
            source = wait_for_confirmed_round(client, port, 5, initial_rows, rounds=3, round_number=1, wait_for_next=True)
            assert source == "etag-304", source
            before_cache = cache.read_bytes()
            stopped_at = stop_server_for_watch_outage(old_server)

        assert old_server.process.poll() is not None, old_server.log
        wait_for_watch_outage(client, port, 5)
        assert cache.read_bytes() == before_cache
        during = sql_snapshot(sql)
        assert during == before["sql"], "MySQL changed during the service outage"
        write_json(run / "during-outage.json", during)

        restarted = server_process(java, run, env, "after-restart", port=port)
        with restarted.serving(80) as new_port:
            assert new_port == port and restarted.process.pid != old_server.process.pid, restarted.log
            restored = check_snapshot(port, sql, HISTORIES, 5)
            assert restored == before, "Restart changed the current rows, history or revision"
            write_json(run / "after-restart.json", restored)
            with client.log.open("rb") as log:
                recovered = wait_for_watch_progress(
                    client, log, "Watch round 2/3 complete:",
                    "observedRevision=5, confirmedCursor=5, pendingSync=false, source=etag-304")
            assert "recoveryElapsedMs=" in recovered, recovered
            wait_until(lambda: pending_waiters(port) == 1, 22, "Watch registration after the 304 recheck")
            request_log = restarted.log.read_text(encoding="utf-8", errors="replace")
            expected_watch = f'{CONFIGS}/watch?{SCOPE_QUERY}&sinceVersion=5&timeoutSeconds={WATCH_TIMEOUT}'
            assert f'GET "{expected_watch}"' in request_log, restarted.log
            assert request_log.count(f'GET "{CONFIGS}?{SCOPE_QUERY}"') == 2, restarted.log
            assert client.process.poll() is None
            assert cache.read_bytes() == before_cache, "The cache changed before the next update"
            print(f"Server PID {old_server.process.pid} → {restarted.process.pid}, port {port}. "
                  f"CLI PID {client.process.pid} rechecked revision 5 with HTTP 304 and registered again "
                  f"after {time.monotonic() - stopped_at:.2f}s. HTTP and SQL snapshots match the state before restart.",
                  flush=True)

            assert config_value(save(CONFIGS, key=MODE, value="verbose", expectedVersion=2).expect()) == (3, "verbose")
            final_histories = {**HISTORIES, MODE: [(3, "verbose"), *HISTORIES[MODE]]}
            final_rows = [(key, *history[0]) for key, history in final_histories.items()]
            assert wait_for_confirmed_round(client, port, 6, final_rows, rounds=3, round_number=3) == "http-200"
            assert client.wait(15) == 0, client.log
            assert "Watch ended: reason=completed, observedRevision=6, confirmedCursor=6, pendingSync=false" in (
                client.log.read_text(encoding="utf-8", errors="replace")), client.log
            cached, = json.loads(cache.read_text(encoding="utf-8")).values()
            assert config_rows(json.loads(cached["body"])["data"]) == final_rows
            assert pending_waiters(port) == 0
            final = check_snapshot(port, sql, final_histories, 6)
            assert final["http"]["history"][LIMIT] == before["http"]["history"][LIMIT]
            assert final["sql"]["current"][0] == before["sql"]["current"][0]
            write_json(run / "after-update.json", final)
            print("One save advanced revision 5 → 6. The same CLI read both values and exited 0.", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ci-mysql", action="store_true", help="use the dedicated MySQL service in GitHub Actions")
    args = parser.parse_args()
    if not __debug__:
        parser.error("Run with Python assertions enabled.")
    if not JAR.is_file() or not CLIENT_JAR.is_file():
        parser.error("Build the server and client JARs with Maven first.")
    parent = ROOT / ("target" if args.ci_mysql else "docs/delete/Config-Plan50")
    parent.mkdir(parents=True, exist_ok=True)
    run = Path(tempfile.mkdtemp(prefix="mysql-watch-restart-", dir=parent))
    print(f"Evidence: {run}", flush=True)
    for label, artifact in (("Server", JAR), ("Client", CLIENT_JAR)):
        with artifact.open("rb") as file:
            print(f"{label} JAR SHA-256: {hashlib.file_digest(file, 'sha256').hexdigest()}", flush=True)

    if args.ci_mysql:
        if os.environ.get("GITHUB_ACTIONS") != "true" or os.environ.get("CONFIG_CENTER_DB_USERNAME") != "config_center_it":
            parser.error("Use --ci-mysql only with the workflow's isolated test service and account.")
        exercise(run, MysqlReadback(os.environ), os.environ)
    else:
        instance = run / "mysql"
        with private_mysql(instance) as (sql, env, _):
            instance_identity(sql, env, instance)
            exercise(run, sql, env)


if __name__ == "__main__":
    main()
