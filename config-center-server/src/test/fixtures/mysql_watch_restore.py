"""Verify Watch and numbered writes after restoring an older backup on another MySQL instance."""
import argparse
from contextlib import ExitStack, contextmanager
from functools import partial
import hashlib
from http.server import ThreadingHTTPServer
import json
import os
from pathlib import Path
import shutil
import tempfile
import threading
import time
from urllib.parse import urlencode, urlsplit

from identity_upgrade import CliProxy, backup, private_mysql, restore, wait_until
from jar_process import resolve_java
from mysql_watch_restart import (FIXTURE_KEY, LIMIT, MODE, check_snapshot, config_rows, server_process, sql_snapshot,
                                 stop_server_for_watch_outage, wait_for_watch_outage, watch_environment, watch_process)
from standalone_cli import (CACHE_FILE, CLIENT_JAR, FEATURES, USER, config_value, pending_waiters, post_scoped,
                            wait_for_confirmed_round, wait_for_watch_progress)
from write_outcome import CONFIGS, JAR, ROOT, MysqlReadback
from write_receipt_restore import instance_identity, write_json


SCOPE = {"app": "mysql-watch-restore", "env": "dev"}
BACKED_UP = {LIMIT: [(1, "10")], MODE: [(1, "normal")]}
LATER = {LIMIT: [(2, "20"), *BACKED_UP[LIMIT]], MODE: [(2, "compact"), *BACKED_UP[MODE]]}
NEXT = {**BACKED_UP, MODE: [(2, "quiet"), *BACKED_UP[MODE]]}
AFTER_RETRY = {**NEXT, LIMIT: LATER[LIMIT]}
BEFORE_BACKUP_NUMBER = "restore-before-backup-mode"
AFTER_BACKUP_NUMBERS = {LIMIT: "restore-after-backup-limit", MODE: "restore-after-backup-mode"}
BEFORE_BACKUP_WRITE = {"key": MODE, "value": BACKED_UP[MODE][0][1]}
AFTER_BACKUP_WRITES = {
    key: {"key": key, "value": history[0][1], "expectedVersion": 1} for key, history in LATER.items()
}
WATCH_TIMEOUT = 10


def receipts(sql):
    app = SCOPE["app"].encode("utf-8").hex()
    env = SCOPE["env"].encode("utf-8").hex()
    fields = ("id", "operation", "intent_version", "intent_digest", "snapshot_version", "result_json", "created_at")
    rows = sql.select(f"SELECT HEX(request_key), {', '.join(fields)} FROM write_receipt "
                      f"WHERE app = X'{app}' AND env = X'{env}' ORDER BY request_key")
    return {bytes.fromhex(number).decode("ascii"): dict(zip(fields, values, strict=True))
            for number, *values in rows}


def capture(run, phase, port, sql, histories, revision):
    snapshot = check_snapshot(port, sql, histories, revision, scope=SCOPE)
    snapshot["receipts"] = receipts(sql)
    write_json(run / f"{phase}.json", snapshot)
    return snapshot


def numbered_write(save, run, phase, number, intent, *, replayed="false", status=200, code=0):
    reply = save(CONFIGS, number=number, **intent)
    write_json(run / f"{phase}.json", {"status": reply.status, "replayed": reply.replayed, "body": reply.body})
    reply.expect(status, code)
    assert reply.replayed == replayed, (phase, reply)
    print(f"{phase}: HTTP {status}/{code}, Idempotency-Replayed={replayed}", flush=True)
    return reply.body


def check_retries(run, port, target, save, before, original, source_receipts):
    preserved = numbered_write(save, run, "target-preserved-replay", BEFORE_BACKUP_NUMBER,
                               BEFORE_BACKUP_WRITE, replayed="true")
    assert preserved["data"] == original, preserved
    assert capture(run, "target-after-preserved-replay", port, target, NEXT, 3) == before

    conflict = numbered_write(save, run, "target-missing-receipt-conflict", AFTER_BACKUP_NUMBERS[MODE],
                              AFTER_BACKUP_WRITES[MODE], replayed=None, status=409, code=4091)
    assert "当前 version=2, expectedVersion=1" in conflict["message"], conflict
    assert capture(run, "target-after-conflict", port, target, NEXT, 3) == before

    number, intent = AFTER_BACKUP_NUMBERS[LIMIT], AFTER_BACKUP_WRITES[LIMIT]
    applied = numbered_write(save, run, "target-missing-receipt-written", number, intent)["data"]
    assert config_value(applied) == LATER[LIMIT][0], applied
    after_write = capture(run, "target-after-numbered-write", port, target, AFTER_RETRY, 4)
    assert after_write["sql"]["history"][1:] == before["sql"]["history"]
    assert after_write["sql"]["current"][1] == before["sql"]["current"][1]
    new_receipt = after_write["receipts"][number]
    assert after_write["receipts"] == {**before["receipts"], number: new_receipt}
    assert new_receipt["intent_digest"] == source_receipts[number]["intent_digest"]
    assert json.loads(new_receipt["result_json"]) == applied

    replay = numbered_write(save, run, "target-new-receipt-replay", number, intent, replayed="true")
    assert replay["data"] == applied, replay
    assert capture(run, "target-after-new-receipt-replay", port, target, AFTER_RETRY, 4) == after_write


class WatchCutoverProxy(CliProxy):
    def should_block(self, path):
        if path != f"{CONFIGS}/watch":
            return False
        self.server.watch_requests += 1
        if self.server.watch_requests != 3:
            return False
        self.server.upstream = self.server.restored_port
        return True


def check_short_retry(run, java, env, source_port, restored_port, restored_rows):
    with ThreadingHTTPServer(("127.0.0.1", 0), WatchCutoverProxy) as proxy:
        proxy.upstream, proxy.restored_port = source_port, restored_port
        proxy.watch_requests, proxy.reads = 0, []
        worker = threading.Thread(target=proxy.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        worker.start()
        try:
            with watch_process(java, run, env, proxy.server_port, scope=SCOPE, rounds=4, timeout=2) as client:
                assert client.wait(40) == 0, client.log
        finally:
            proxy.shutdown()
            worker.join()

    cache, = json.loads((run / "client" / CACHE_FILE).read_bytes()).values()
    cached_rows = config_rows(json.loads(cache["body"])["data"])
    config_reads = [status for path, _, _, status in proxy.reads if path == CONFIGS]
    watch_attempts = [(query, status) for path, query, _, status in proxy.reads if path == f"{CONFIGS}/watch"]
    watches = [(query["sinceVersion"], status) for query, status in watch_attempts]
    write_json(run / "proxy-requests.json", proxy.reads)
    print(f"Short cutover: Watch={watches}, configuration GET={config_reads}, "
          f"CLI cache={cached_rows}, restored database={restored_rows}.", flush=True)
    assert watches == [(["0"], 200), (["4"], 200), (["4"], 503), (["4"], 200), (["4"], 200)]
    assert watch_attempts[2][0] == watch_attempts[3][0]
    output = client.log.read_text(encoding="utf-8")
    assert "WARN: Watch recovery pending" not in output
    assert "Watch ended: reason=completed, observedRevision=4, confirmedCursor=4, pendingSync=false" in output
    assert cached_rows == restored_rows, (cached_rows, restored_rows)
    assert [(path, status) for path, _, _, status in proxy.reads] == [
        (CONFIGS, 200), (f"{CONFIGS}/watch", 200), (CONFIGS, 304),
        (f"{CONFIGS}/watch", 200), (f"{CONFIGS}/watch", 503), (f"{CONFIGS}/watch", 200),
        (CONFIGS, 200), (f"{CONFIGS}/watch", 200), (FEATURES + "/evaluate", 200),
    ]
    validators = [validator for path, _, validator, _ in proxy.reads if path == CONFIGS]
    assert validators[0] is None and validators[1] and validators[1] == validators[2] != cache["etag"]
    assert pending_waiters(source_port) == pending_waiters(restored_port) == 0


def check_equal_revision(run, java, source, source_env, target, target_environment, old_server, port, source_before):
    target_env = watch_environment(target_environment, run)
    cache = run / "client" / CACHE_FILE
    old_rows = [(key, *history[0]) for key, history in LATER.items()]
    restored_histories = AFTER_RETRY
    restored_rows = [(key, *history[0]) for key, history in restored_histories.items()]
    rounds = 5
    with watch_process(java, run, source_env, port, scope=SCOPE, rounds=rounds, timeout=WATCH_TIMEOUT) as client:
        assert wait_for_confirmed_round(client, port, 4, old_rows, rounds=rounds, round_number=1,
                                        wait_for_next=True) == "etag-304"
        cached_before = cache.read_bytes()
        stopped_at = stop_server_for_watch_outage(old_server)

        assert old_server.process.poll() is not None
        after_outage = wait_for_watch_outage(client, port, 4)
        assert cache.read_bytes() == cached_before

        restored_server = server_process(java, run, target_env, "restored-server", port=port, scope=SCOPE)
        with restored_server.serving(80) as restored_port:
            assert restored_port == port and restored_server.process.pid != old_server.process.pid
            target_before = capture(run, "target-before-refresh", port, target, restored_histories, 4)
            with client.log.open("rb") as events:
                # Shutdown can complete a pending poll on the source before the first network error.
                events.seek(after_outage)
                progress = "observedRevision=4, confirmedCursor=4, pendingSync=false"
                recovered = wait_for_watch_progress(client, events, "Watch round ", progress)
                recovered_round = int(recovered.split()[2].split("/")[0])
                assert recovered_round in (2, 3), recovered
                recovered_cache = cache.read_bytes()
                cached, = json.loads(recovered_cache).values()
                cached_rows = config_rows(json.loads(cached["body"])["data"])
                print(f"Same revision after reconnect: CLI cache={cached_rows}, database={restored_rows}.", flush=True)
                assert "recoveryElapsedMs=" in recovered and "source=http-200" in recovered, recovered
                assert cached_rows == restored_rows, cached_rows
                old_entry, = json.loads(cached_before).values()
                assert cached["etag"] != old_entry["etag"]
                assert ("watch result: changed=false, latestVersion=4, observedRevision=4, "
                        "confirmedCursor=4, pendingSync=true") in client.log.read_text(encoding="utf-8")
                print(f"CLI PID {client.process.pid} rechecked revision 4 at the same port {port} "
                      f"after {time.monotonic() - stopped_at:.2f}s.", flush=True)

                config_get = f'GET "{CONFIGS}?{urlencode(SCOPE)}"'
                reads = restored_server.log.read_text(encoding="utf-8").count(config_get)
                assert reads == 2, "Expected one independent read and one CLI recovery read"
                idle = wait_for_watch_progress(
                    client, events, f"Watch round {recovered_round + 1}/{rounds} complete:", progress)
                assert "source=http-200" in idle and "recoveryElapsedMs=" not in idle, idle
                assert restored_server.log.read_text(encoding="utf-8").count(config_get) == reads
                assert cache.read_bytes() == recovered_cache
                assert capture(run, "target-after-idle", port, target, restored_histories, 4) == target_before

            wait_until(lambda: pending_waiters(port) == 1, 20, "next Watch after the idle round")
            saved = post_scoped(port, CONFIGS, scope=SCOPE, api_key=FIXTURE_KEY, key=LIMIT,
                                value="30", expectedVersion=2).expect()
            assert config_value(saved) == (3, "30"), saved
            final_histories = {**restored_histories, LIMIT: [(3, "30"), *restored_histories[LIMIT]]}
            final_rows = [(key, *history[0]) for key, history in final_histories.items()]
            assert wait_for_confirmed_round(client, port, 5, final_rows, rounds=rounds,
                                            round_number=recovered_round + 2) == "http-200"
            assert client.wait(25) == 0 and pending_waiters(port) == 0
            after_write = capture(run, "target-after-write", port, target, final_histories, 5)
            assert after_write["receipts"] == target_before["receipts"]
            source_after = {"sql": sql_snapshot(source, scope=SCOPE), "receipts": receipts(source)}
            write_json(run / "source-after-switch.json", source_after)
            assert source_after == {"sql": source_before["sql"], "receipts": source_before["receipts"]}


@contextmanager
def check_lower_revision(run, java, source, source_environment, target, target_environment, target_uuid):
    source_env = watch_environment(source_environment, run)
    target_env = watch_environment(target_environment, run)
    cache = run / "client" / CACHE_FILE
    dump = run / "revision-2.sql"
    old_server = server_process(java, run, source_env, "source-server", scope=SCOPE)
    with ExitStack() as client_lifetime:
        with old_server.serving(80) as port:
            empty = sql_snapshot(source, scope=SCOPE)
            assert not (empty["current"] or empty["history"] or empty["revision"]), "Expected a fresh source scope"
            assert not receipts(source), "Expected an empty source receipt scope"
            save = partial(post_scoped, port, scope=SCOPE, api_key=FIXTURE_KEY)
            limit = save(CONFIGS, key=LIMIT, value=BACKED_UP[LIMIT][0][1]).expect()
            assert config_value(limit) == BACKED_UP[LIMIT][0], limit
            original = numbered_write(save, run, "source-before-backup-write", BEFORE_BACKUP_NUMBER,
                                      BEFORE_BACKUP_WRITE)["data"]
            assert config_value(original) == BACKED_UP[MODE][0], original
            save(FEATURES, name="smoke-feature", enabled=True, rolloutPercentage=0, allowlist=[USER]).expect()
            checkpoint = capture(run, "backup-point", port, source, BACKED_UP, 2)
            assert set(checkpoint["receipts"]) == {BEFORE_BACKUP_NUMBER}
            assert json.loads(checkpoint["receipts"][BEFORE_BACKUP_NUMBER]["result_json"]) == original
            backup(source, dump)
            backup_sha = hashlib.sha256(dump.read_bytes()).hexdigest()
            print(f"Revision 2 backup SHA-256: {backup_sha}", flush=True)

            later_results = {}
            for key, number in AFTER_BACKUP_NUMBERS.items():
                later_results[number] = numbered_write(save, run, f"source-after-backup-{key}", number,
                                                       AFTER_BACKUP_WRITES[key])["data"]
                assert config_value(later_results[number]) == LATER[key][0], later_results[number]
            before_switch = capture(run, "source-before-switch", port, source, LATER, 4)
            source_receipts = before_switch["receipts"]
            assert set(source_receipts) == {BEFORE_BACKUP_NUMBER, *later_results}
            assert source_receipts[BEFORE_BACKUP_NUMBER] == checkpoint["receipts"][BEFORE_BACKUP_NUMBER]
            for number, data in later_results.items():
                assert json.loads(source_receipts[number]["result_json"]) == data

            assert target.select("SHOW TABLES") == [], "The restore target must be empty at import"
            assert hashlib.sha256(dump.read_bytes()).hexdigest() == backup_sha
            restore(target, dump)
            expected_target = {**checkpoint["sql"], "database": [[target_uuid]]}
            restored_sql = sql_snapshot(target, scope=SCOPE)
            assert restored_sql == expected_target, "The restored SQL rows differ from the backup point"
            restored_receipts = receipts(target)
            assert restored_receipts == checkpoint["receipts"], "The restored receipts differ from the backup point"
            write_json(run / "target-after-import.json", {"sql": restored_sql, "receipts": restored_receipts})

            later_rows = [(key, *history[0]) for key, history in LATER.items()]
            client = client_lifetime.enter_context(watch_process(java, run, source_env, port, scope=SCOPE,
                                                                rounds=3, timeout=WATCH_TIMEOUT))
            assert wait_for_confirmed_round(client, port, 4, later_rows, rounds=3, round_number=1,
                                            wait_for_next=True) == "etag-304"
            cached_before = cache.read_bytes()
            stopped_at = stop_server_for_watch_outage(old_server)

        assert old_server.process.poll() is not None, old_server.log
        wait_for_watch_outage(client, port, 4)
        assert cache.read_bytes() == cached_before

        restored_server = server_process(java, run, target_env, "restored-server", port=port, scope=SCOPE)
        with restored_server.serving(80) as restored_port:
            assert restored_port == port and restored_server.process.pid != old_server.process.pid, restored_server.log
            restored = capture(run, "target-before-update", port, target, BACKED_UP, 2)
            assert restored == {**checkpoint, "sql": expected_target}

            restored_rows = [(key, *history[0]) for key, history in BACKED_UP.items()]
            assert wait_for_confirmed_round(client, port, 2, restored_rows, rounds=3, round_number=2,
                                            wait_for_next=True) == "http-200"
            output = client.log.read_text(encoding="utf-8", errors="replace")
            assert ("watch result: changed=false, latestVersion=2, observedRevision=2, "
                    "confirmedCursor=4, pendingSync=true") in output, client.log
            server_log = restored_server.log.read_text(encoding="utf-8", errors="replace")
            for revision in (4, 2):
                route = f"{CONFIGS}/watch?{urlencode(SCOPE)}&sinceVersion={revision}&timeoutSeconds={WATCH_TIMEOUT}"
                assert f'GET "{route}"' in server_log, restored_server.log
            restored_cache, = json.loads(cache.read_text(encoding="utf-8")).values()
            assert config_rows(json.loads(restored_cache["body"])["data"]) == restored_rows, restored_cache
            print(f"CLI PID {client.process.pid} confirmed 4 → 2 and resumed waiting since 2 "
                  f"after {time.monotonic() - stopped_at:.2f}s on the original HTTP port {port}.", flush=True)

            assert config_value(save(CONFIGS, key=MODE, value="quiet", expectedVersion=1).expect()) == NEXT[MODE][0]
            next_rows = [(key, *history[0]) for key, history in NEXT.items()]
            assert wait_for_confirmed_round(client, port, 3, next_rows, rounds=3, round_number=3) == "http-200"
            assert client.wait(15) == 0, client.log
            assert "Watch ended: reason=completed, observedRevision=3, confirmedCursor=3, pendingSync=false" in (
                client.log.read_text(encoding="utf-8", errors="replace")), client.log
            final_cache, = json.loads(cache.read_text(encoding="utf-8")).values()
            assert config_rows(json.loads(final_cache["body"])["data"]) == next_rows, final_cache
            assert pending_waiters(port) == 0
            final = capture(run, "target-after-update", port, target, NEXT, 3)
            assert final["http"]["history"][LIMIT] == checkpoint["http"]["history"][LIMIT]
            assert final["receipts"] == restored_receipts
            print("The CLI observed the unnumbered write at revision 3.", flush=True)
            check_retries(run, port, target, save, final, original, source_receipts)
            source_after = {"sql": sql_snapshot(source, scope=SCOPE), "receipts": receipts(source)}
            write_json(run / "source-after-retries.json", source_after)
            assert source_after == {"sql": before_switch["sql"], "receipts": source_receipts}, (
                "The original MySQL changed after the switch")
            print("The restored database accepted one new numbered write. The source remained unchanged.", flush=True)
            yield restored_server, restored_port


def exercise(run, source, source_environment, target, target_environment):
    source_url = urlsplit(source_environment["CONFIG_CENTER_DB_URL"].removeprefix("jdbc:"))
    target_url = urlsplit(target_environment["CONFIG_CENTER_DB_URL"].removeprefix("jdbc:"))
    assert source_url.port != target_url.port, "Source and target share the same endpoint"
    source_uuid, = source.select("SELECT @@server_uuid")[0]
    target_uuid, = target.select("SELECT @@server_uuid")[0]
    assert source_uuid != target_uuid, "Source and target share the same MySQL server UUID"
    print(f"Separate MySQL instances verified on loopback ports {source_url.port} and {target_url.port}.", flush=True)

    java = resolve_java()
    equal_run = run / "equal-revision"
    equal_run.mkdir()
    source_env = watch_environment(source_environment, equal_run)
    old_server = server_process(java, equal_run, source_env, "source-server", scope=SCOPE)
    with ExitStack() as source_lifetime:
        with check_lower_revision(run, java, source, source_environment, target, target_environment,
                                  target_uuid) as (short_target, target_port):
            port = source_lifetime.enter_context(old_server.serving(80))
            source_before = capture(equal_run, "source-before-switch", port, source, LATER, 4)
            short_run = run / "short-retry"
            short_run.mkdir()
            short_env = watch_environment(target_environment, short_run)
            restored_rows = [(key, *history[0]) for key, history in AFTER_RETRY.items()]
            short_before = capture(short_run, "target-before-switch", target_port, target, AFTER_RETRY, 4)
            print(f"Short cutover reuses restore JVM PID {short_target.process.pid} on port {target_port}.", flush=True)
            check_short_retry(short_run, java, short_env, port, target_port, restored_rows)
            assert capture(short_run, "target-after-switch", target_port, target, AFTER_RETRY, 4) == short_before
            assert capture(short_run, "source-after-switch", port, source, LATER, 4) == source_before

        assert short_target.process.poll() is not None, short_target.log
        check_equal_revision(equal_run, java, source, source_env, target, target_environment, old_server, port,
                             source_before)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ci-mysql", action="store_true", help="use both dedicated MySQL services in GitHub Actions")
    args = parser.parse_args()
    if not __debug__:
        parser.error("Run with Python assertions enabled.")
    if not JAR.is_file() or not CLIENT_JAR.is_file():
        parser.error("Build the server and client JARs with Maven first.")
    executables = ("mysql", "mysqldump") if args.ci_mysql else ("mysql", "mysqldump", "mysqld", "mysqladmin")
    for executable in executables:
        if shutil.which(executable) is None:
            parser.error(f"Put {executable} on PATH.")
    parent = ROOT / ("target" if args.ci_mysql else "docs/delete/Config-Plan54")
    parent.mkdir(parents=True, exist_ok=True)
    run = Path(tempfile.mkdtemp(prefix="mysql-watch-restore-", dir=parent))
    print(f"Evidence: {run}", flush=True)
    for label, artifact in (("Server", JAR), ("Client", CLIENT_JAR)):
        with artifact.open("rb") as file:
            print(f"{label} JAR SHA-256: {hashlib.file_digest(file, 'sha256').hexdigest()}", flush=True)

    if args.ci_mysql:
        source_env = os.environ
        if source_env.get("GITHUB_ACTIONS") != "true" or source_env.get("CONFIG_CENTER_DB_USERNAME") != "config_center_it":
            parser.error("Use --ci-mysql only in the workflow with its dedicated source and restore services.")
        target_port = int(source_env["CONFIG_CENTER_RESTORE_PORT"])
        source_url = urlsplit(source_env["CONFIG_CENTER_DB_URL"].removeprefix("jdbc:"))
        target_env = {**source_env,
                      "CONFIG_CENTER_DB_URL": f"jdbc:mysql://127.0.0.1:{target_port}/config_center_it?{source_url.query}",
                      "CONFIG_CENTER_DB_USERNAME": "config_center_restore_it",
                      "CONFIG_CENTER_DB_PASSWORD": source_env["CONFIG_CENTER_RESTORE_PASSWORD"]}
        exercise(run, MysqlReadback(source_env), source_env, MysqlReadback(target_env), target_env)
    else:
        source_dir, target_dir = run / "source-db", run / "target-db"
        with private_mysql(source_dir) as (source, source_env, _), private_mysql(target_dir) as (target, target_env, _):
            instance_identity(source, source_env, source_dir)
            instance_identity(target, target_env, target_dir)
            exercise(run, source, source_env, target, target_env)


if __name__ == "__main__":
    main()
