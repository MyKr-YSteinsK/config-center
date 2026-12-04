"""Verify a lost flag-save receipt survives a MySQL-backed server restart."""

import argparse
from dataclasses import asdict
import json
import os
from pathlib import Path
import secrets
import socket
import tempfile
from urllib.parse import urlsplit

from export_environment_flags import (
    BEFORE, FLAG, check_saved_flag, check_sql, export_commands, prepare_export_files, prepare_exports, read_state,
)
from export_environments import SCOPES, file_exports, read_rows
from export_flag_write_disconnect import expect_save
from identity_upgrade import Jars, private_mysql, versions, wait_until
from mysql_watch_restart import watch_environment
from standalone_cli import CLIENT_JAR, FEATURES, pending_waiters
from write_outcome import JAR, ROOT, TRACE, MysqlReadback, drop, request
from write_receipt_restore import instance_identity, launch, write_json


ORIGINAL = "restart-original-flag"
NEW = "restart-new-flag"
ENABLE = {**FLAG, "enabled": True, "rolloutPercentage": 100, "expectedVersion": 1, "reason": "Deduplicate for all"}
DISABLE = {**FLAG, "enabled": False, "expectedVersion": 2, "reason": "Keep duplicate records"}
ENABLED = {**BEFORE, "dev": [(2, True, ENABLE["reason"]), *BEFORE["dev"]]}
DISABLED = {**BEFORE, "dev": [(3, False, DISABLE["reason"]), *ENABLED["dev"]]}


def exercise(run, sql, env, identity):
    env = watch_environment(env, run)
    app = f"flag-restart-{secrets.token_hex(6)}"
    scopes = {name: {**scope, "app": app} for name, scope in SCOPES.items()}
    jars = Jars(JAR, run, scopes=[(scope["app"], scope["env"]) for scope in scopes.values()])
    keys = {name: jars.keys[(scope["app"], scope["env"])] for name, scope in scopes.items()}
    jar, source = prepare_export_files(run)
    original_body = json.dumps({**scopes["dev"], **ENABLE}).encode("utf-8")
    headers = {"Content-Type": "application/json", "X-API-Key": keys["dev"], "Idempotency-Key": ORIGINAL}
    first_server, next_server = identity.copy(), identity.copy()

    def read_enabled(port):
        return read_state(port, ENABLED, since=1, dev_rollout=100, scopes=scopes)

    def export(stage, state, commands):
        write_json(run / f"{stage}-state.json", state)
        return file_exports(stage, run, source, commands, env, {name: row["exports"] for name, row in state.items()})

    with launch(jars, JAR, env, first_server, "before-restart") as first_port:
        commands = prepare_exports(first_port, run, jars.java, jar, keys, scopes=scopes)
        initial = read_state(first_port, BEFORE, since=1, scopes=scopes)
        trace = "flag-restart-lost-reply"
        upstream = drop(first_port, original_body, {**headers, TRACE: trace}, True, FEATURES)
        assert upstream is not None
        receipt = expect_save(upstream, trace, "false")
        write_json(run / "lost-reply.json", {"number": ORIGINAL, "callerError": "RemoteDisconnected",
                                            "upstream": asdict(upstream)})
        enabled = read_enabled(first_port)
        check_saved_flag(initial, enabled, receipt)
        first_sql = check_sql(run / "before-restart-sql.json", sql, {ORIGINAL: receipt}, enabled, app=app)
        (database_uuid,), = sql.select("SELECT @@server_uuid")
        migration_rows = versions(sql)
        assert [version for version, _, _ in migration_rows[:5]] == ["1", "2", "3", "4", "5"], migration_rows
        assert all(success == "1" for _, _, success in migration_rows), migration_rows
        before_files = export("before-restart", enabled, commands)
        wait_until(lambda: pending_waiters(first_port) == 0, 8, "first server Watch slots to be released")

    with socket.socket() as connection:
        connection.settimeout(1)
        assert connection.connect_ex(("127.0.0.1", first_port)) != 0, first_server
    assert check_sql(run / "server-stopped-sql.json", sql, {ORIGINAL: receipt}, enabled, app=app) == first_sql

    with launch(jars, JAR, env, next_server, "after-restart") as port:
        assert first_server["jvm_pid"] != next_server["jvm_pid"], (first_server, next_server)
        assert sql.select("SELECT @@server_uuid") == [[database_uuid]] and versions(sql) == migration_rows
        assert read_enabled(port) == enabled
        commands = export_commands(port, run, jars.java, jar, scopes=scopes)
        trace = "flag-restart-first-replay"
        replay = request(port, "POST", FEATURES, original_body, {**headers, TRACE: trace})
        assert expect_save(replay, trace, "true") == receipt
        replayed = read_enabled(port)
        assert replayed == enabled
        assert check_sql(run / "after-restart-sql.json", sql, {ORIGINAL: receipt}, replayed, app=app) == first_sql
        replay_files = export("after-restart", replayed, commands)
        assert {name: read_rows(raw) for name, raw in replay_files.items()} == {
            name: read_rows(raw) for name, raw in before_files.items()}

        trace = "flag-restart-new-write"
        new_body = json.dumps({**scopes["dev"], **DISABLE}).encode("utf-8")
        saved = request(port, "POST", FEATURES, new_body, {**headers, "Idempotency-Key": NEW, TRACE: trace})
        new_receipt = expect_save(saved, trace, "false")
        updated = read_state(port, DISABLED, since=1, scopes=scopes)
        check_saved_flag(replayed, updated, new_receipt)
        trace = "flag-restart-old-replay"
        old = request(port, "POST", FEATURES, original_body, {**headers, TRACE: trace})
        assert expect_save(old, trace, "true") == receipt
        final = read_state(port, DISABLED, since=1, scopes=scopes)
        assert final == updated
        check_sql(run / "after-new-write-sql.json", sql, {ORIGINAL: receipt, NEW: new_receipt}, final, app=app)
        final_files = export("after-new-write", final, commands)
        assert read_rows(final_files["qa"]) == read_rows(before_files["qa"])
        for name, raw in before_files.items():
            assert (run / f"{name}-before-restart.jsonl").read_bytes() == raw
        wait_until(lambda: pending_waiters(port) == 0, 8, "restarted server Watch slots to be released")
        write_json(run / "replies.json", {"afterRestart": asdict(replay), "newWrite": asdict(saved),
                                         "oldNumberAfterNewWrite": asdict(old)})

    write_json(run / "restart.json", {"databaseUuid": database_uuid, "flyway": migration_rows,
                                      "before": first_server, "after": next_server})
    print(f"JVM {first_server['jvm_pid']} → {next_server['jvm_pid']} against the same MySQL instance. "
          "The old number returned v2 after restart and after the new v3 save.", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ci-mysql", action="store_true", help="use the dedicated MySQL service in GitHub Actions")
    args = parser.parse_args()
    if not __debug__ or not JAR.is_file() or not CLIENT_JAR.is_file():
        parser.error("Enable Python assertions and build both JARs with Maven first.")
    if args.ci_mysql and (os.environ.get("GITHUB_ACTIONS") != "true" or
                          os.environ.get("CONFIG_CENTER_DB_USERNAME") != "config_center_it"):
        parser.error("Use --ci-mysql only with the workflow's isolated test service and account.")
    target = ROOT / "target"
    target.mkdir(exist_ok=True)
    run = Path(tempfile.mkdtemp(prefix="export-flag-receipt-restart-", dir=target))
    print(f"Logs: {run}", flush=True)
    if args.ci_mysql:
        sql = MysqlReadback(os.environ)
        endpoint = urlsplit(os.environ["CONFIG_CENTER_DB_URL"].removeprefix("jdbc:"))
        exercise(run, sql, os.environ, {"port": endpoint.port})
    else:
        instance = run / "mysql"
        with private_mysql(instance) as (sql, env, _):
            exercise(run, sql, env, instance_identity(sql, env, instance))
    print("PASS: the persisted receipt survived restart, and the exported files followed the current flag.",
          flush=True)


if __name__ == "__main__":
    main()
