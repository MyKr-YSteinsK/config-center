"""Verify Watch re-sync after switching to an older backup on another MySQL instance."""
import argparse
from contextlib import ExitStack
from functools import partial
import hashlib
import json
import os
from pathlib import Path
import shutil
import tempfile
import time
from urllib.parse import urlencode, urlsplit

from identity_upgrade import backup, private_mysql, restore
from jar_process import resolve_java
from mysql_watch_restart import (FIXTURE_KEY, LIMIT, MODE, check_snapshot, config_rows, server_process, sql_snapshot,
                                 wait_for_watch_outage, watch_environment, watch_process)
from standalone_cli import (CACHE_FILE, CLIENT_JAR, FEATURES, USER, config_value, pending_waiters, post_scoped,
                            wait_for_confirmed_round)
from write_outcome import CONFIGS, JAR, ROOT, MysqlReadback
from write_receipt_restore import instance_identity, write_json


SCOPE = {"app": "mysql-watch-restore", "env": "dev"}
BACKED_UP = {LIMIT: [(1, "10")], MODE: [(1, "normal")]}
LATER = {LIMIT: [(2, "20"), *BACKED_UP[LIMIT]], MODE: [(2, "compact"), *BACKED_UP[MODE]]}
NEXT = {**BACKED_UP, MODE: [(2, "quiet"), *BACKED_UP[MODE]]}
WATCH_TIMEOUT = 10


def exercise(run, source, source_environment, target, target_environment):
    source_url = urlsplit(source_environment["CONFIG_CENTER_DB_URL"].removeprefix("jdbc:"))
    target_url = urlsplit(target_environment["CONFIG_CENTER_DB_URL"].removeprefix("jdbc:"))
    assert source_url.port != target_url.port, "Source and target share the same endpoint"
    source_uuid, = source.select("SELECT @@server_uuid")[0]
    target_uuid, = target.select("SELECT @@server_uuid")[0]
    assert source_uuid != target_uuid, "Source and target share the same MySQL server UUID"
    print(f"Separate MySQL instances verified on loopback ports {source_url.port} and {target_url.port}.", flush=True)

    java = resolve_java()
    source_env = watch_environment(source_environment, run)
    target_env = watch_environment(target_environment, run)
    cache = run / "client" / CACHE_FILE
    dump = run / "revision-2.sql"
    old_server = server_process(java, run, source_env, "source-server", scope=SCOPE)
    with ExitStack() as client_lifetime:
        with old_server.serving(80) as port:
            empty = sql_snapshot(source, scope=SCOPE)
            assert not (empty["current"] or empty["history"] or empty["revision"]), "Expected a fresh source scope"
            save = partial(post_scoped, port, scope=SCOPE, api_key=FIXTURE_KEY)
            for key, history in BACKED_UP.items():
                assert config_value(save(CONFIGS, key=key, value=history[0][1]).expect()) == history[0]
            save(FEATURES, name="smoke-feature", enabled=True, rolloutPercentage=0, allowlist=[USER]).expect()
            checkpoint = check_snapshot(port, source, BACKED_UP, 2, scope=SCOPE)
            write_json(run / "backup-point.json", checkpoint)
            backup(source, dump)
            backup_sha = hashlib.sha256(dump.read_bytes()).hexdigest()
            print(f"Revision 2 backup SHA-256: {backup_sha}", flush=True)

            for key, history in LATER.items():
                assert config_value(save(CONFIGS, key=key, value=history[0][1], expectedVersion=1).expect()) == history[0]
            before_switch = check_snapshot(port, source, LATER, 4, scope=SCOPE)
            write_json(run / "source-before-switch.json", before_switch)

            assert target.select("SHOW TABLES") == [], "The restore target must be empty at import"
            assert hashlib.sha256(dump.read_bytes()).hexdigest() == backup_sha
            restore(target, dump)
            expected_target = {**checkpoint["sql"], "database": [[target_uuid]]}
            restored_sql = sql_snapshot(target, scope=SCOPE)
            assert restored_sql == expected_target, "The restored SQL rows differ from the backup point"
            write_json(run / "target-after-import.json", restored_sql)

            later_rows = [(key, *history[0]) for key, history in LATER.items()]
            client = client_lifetime.enter_context(watch_process(java, run, source_env, port, scope=SCOPE,
                                                                rounds=3, timeout=WATCH_TIMEOUT))
            assert wait_for_confirmed_round(client, port, 4, later_rows, rounds=3, round_number=1,
                                            wait_for_next=True) == "etag-304"
            cached_before = cache.read_bytes()
            stopped_at = time.monotonic()

        assert old_server.process.poll() is not None, old_server.log
        wait_for_watch_outage(client, port, 4)
        assert cache.read_bytes() == cached_before

        restored_server = server_process(java, run, target_env, "restored-server", port=port, scope=SCOPE)
        with restored_server.serving(80) as restored_port:
            assert restored_port == port and restored_server.process.pid != old_server.process.pid, restored_server.log
            restored = check_snapshot(port, target, BACKED_UP, 2, scope=SCOPE)
            assert restored == {"http": checkpoint["http"], "sql": expected_target}
            write_json(run / "target-before-update.json", restored)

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
            final = check_snapshot(port, target, NEXT, 3, scope=SCOPE)
            assert final["http"]["history"][LIMIT] == checkpoint["http"]["history"][LIMIT]
            source_after = sql_snapshot(source, scope=SCOPE)
            assert source_after == before_switch["sql"], "The original MySQL changed after the switch"
            write_json(run / "target-after-update.json", final)
            write_json(run / "source-after-target-update.json", source_after)
            print("One write advanced the restored database to revision 3. The source remained at revision 4.", flush=True)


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
    parent = ROOT / ("target" if args.ci_mysql else "docs/delete/Config-Plan51")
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
