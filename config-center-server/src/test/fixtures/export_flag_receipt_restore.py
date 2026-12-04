"""Compare flag receipts and export files after restoring an older private MySQL backup."""

import argparse
from dataclasses import asdict
import hashlib
import json
from pathlib import Path
import shutil
import tempfile

from export_environment_flags import (
    BEFORE, FLAG, check_saved_flag, check_sql, export_commands, prepare_export_files, prepare_exports, read_state,
)
from export_environments import SCOPES, file_exports, read_rows
from export_flag_write_disconnect import expect_save
from identity_upgrade import Jars, backup, private_mysql, restore, versions, wait_until
from mysql_watch_restart import watch_environment
from standalone_cli import CLIENT_JAR, FEATURES, pending_waiters
from write_outcome import JAR, ROOT, TRACE, request
from write_receipt_restore import instance_identity, launch, write_json


BACKUP_NUMBER = "flag-before-backup"
LATER_NUMBER = "flag-after-backup"
ENABLE = {**FLAG, "enabled": True, "rolloutPercentage": 100, "expectedVersion": 1, "reason": "Deduplicate for all"}
DISABLE = {**FLAG, "enabled": False, "expectedVersion": 2, "reason": "Keep duplicate records"}
BACKED_UP = {**BEFORE, "dev": [(2, True, ENABLE["reason"]), *BEFORE["dev"]]}
LATER = {**BEFORE, "dev": [(3, False, DISABLE["reason"]), *BACKED_UP["dev"]]}


def exercise(run, source, source_env, target, target_env):
    original = instance_identity(source, source_env, run / "source-db")
    restored = instance_identity(target, target_env, run / "target-db")
    assert original["port"] != restored["port"] and original["server_uuid"] != restored["server_uuid"]
    print(f"Independent MySQL instances on 127.0.0.1:{original['port']} and 127.0.0.1:{restored['port']}.", flush=True)

    source_env = watch_environment(source_env, run)
    target_env = watch_environment(target_env, run)
    jars = Jars(JAR, run, scopes=[(scope["app"], scope["env"]) for scope in SCOPES.values()])
    keys = {name: jars.keys[(scope["app"], scope["env"])] for name, scope in SCOPES.items()}
    jar, batches = prepare_export_files(run)
    dump = run / "flag-v2.sql"

    def save(port, stage, number, intent, replayed):
        body = json.dumps({**SCOPES["dev"], **intent}).encode("utf-8")
        headers = {"Content-Type": "application/json", "X-API-Key": keys["dev"],
                   "Idempotency-Key": number, TRACE: stage}
        reply = request(port, "POST", FEATURES, body, headers)
        write_json(run / f"{stage}-reply.json", asdict(reply))
        saved = expect_save(reply, stage, replayed)
        print(f"{stage}: HTTP {reply.status}, replayed={reply.replayed}, flag v{saved['version']}.", flush=True)
        return saved

    def export(stage, state, commands, env):
        write_json(run / f"{stage}-state.json", state)
        rows = {name: scope["exports"] for name, scope in state.items()}
        return file_exports(stage, run, batches, commands, env, rows)

    with launch(jars, JAR, source_env, original, "source-server") as source_port:
        commands = prepare_exports(source_port, run, jars.java, jar, keys)
        initial = read_state(source_port, BEFORE, since=1)
        saved_v2 = save(source_port, "source-backup-write", BACKUP_NUMBER, ENABLE, "false")
        checkpoint = read_state(source_port, BACKED_UP, since=1, dev_rollout=100)
        check_saved_flag(initial, checkpoint, saved_v2)
        checkpoint_receipts = {BACKUP_NUMBER: saved_v2}
        checkpoint_sql = check_sql(run / "backup-point-sql.json", source, checkpoint_receipts, checkpoint)
        migrations = versions(source)
        assert [version for version, _, _ in migrations[:5]] == ["1", "2", "3", "4", "5"]
        assert all(success == "1" for _, _, success in migrations)
        backup(source, dump)
        backup_sha = hashlib.sha256(dump.read_bytes()).hexdigest()
        checkpoint_files = export("backup-point", checkpoint, commands, source_env)

        saved_v3 = save(source_port, "source-later-write", LATER_NUMBER, DISABLE, "false")
        source_later = read_state(source_port, LATER, since=1)
        check_saved_flag(checkpoint, source_later, saved_v3)
        source_receipts = {**checkpoint_receipts, LATER_NUMBER: saved_v3}
        source_sql = check_sql(run / "source-later-sql.json", source, source_receipts, source_later)
        source_files = export("source-later", source_later, commands, source_env)

        assert target.select("SHOW TABLES") == [], "The private restore target must be empty"
        assert hashlib.sha256(dump.read_bytes()).hexdigest() == backup_sha
        restore(target, dump)
        assert versions(target) == migrations
        imported_sql = check_sql(run / "target-import-sql.json", target, checkpoint_receipts, checkpoint)
        assert imported_sql == checkpoint_sql

        with launch(jars, JAR, target_env, restored, "target-server") as target_port:
            assert read_state(target_port, BACKED_UP, since=1, dev_rollout=100) == checkpoint
            old = save(target_port, "target-backup-replay", BACKUP_NUMBER, ENABLE, "true")
            assert old == saved_v2
            target_before = read_state(target_port, BACKED_UP, since=1, dev_rollout=100)
            assert target_before == checkpoint
            assert check_sql(run / "target-replay-sql.json", target, checkpoint_receipts, target_before) == imported_sql
            commands = export_commands(target_port, run, jars.java, jar)
            restored_files = export("target-replay", target_before, commands, target_env)
            for name in SCOPES:
                assert read_rows(restored_files[name]) == read_rows(checkpoint_files[name]), name

            written = save(target_port, "target-later-first-write", LATER_NUMBER, DISABLE, "false")
            assert {**written, "updatedAt": saved_v3["updatedAt"]} == saved_v3
            target_updated = read_state(target_port, LATER, since=1)
            check_saved_flag(target_before, target_updated, written)
            target_receipts = {**checkpoint_receipts, LATER_NUMBER: written}
            written_sql = check_sql(run / "target-written-sql.json", target, target_receipts, target_updated)
            assert save(target_port, "target-later-replay", LATER_NUMBER, DISABLE, "true") == written
            assert save(target_port, "target-old-replay", BACKUP_NUMBER, ENABLE, "true") == saved_v2
            target_final = read_state(target_port, LATER, since=1)
            assert target_final == target_updated
            assert check_sql(run / "target-final-sql.json", target, target_receipts, target_final) == written_sql
            final_files = export("target-final", target_final, commands, target_env)
            for name in SCOPES:
                assert read_rows(final_files[name]) == read_rows(source_files[name]), name
                assert (run / f"{name}-backup-point.jsonl").read_bytes() == checkpoint_files[name]
            wait_until(lambda: pending_waiters(target_port) == 0, 8, "restore target Watch slots to be released")

        source_final = read_state(source_port, LATER, since=1)
        assert source_final == source_later
        assert check_sql(run / "source-final-sql.json", source, source_receipts, source_final) == source_sql
        assert versions(source) == versions(target) == migrations
        wait_until(lambda: pending_waiters(source_port) == 0, 8, "source Watch slots to be released")

    write_json(run / "backup.json", {"source": original, "target": restored, "sha256": backup_sha,
                                    "bytes": dump.stat().st_size, "flyway": migrations})
    print("PASS: the old receipt survived restore, the later number wrote once on the target, "
          "and both export files matched the active setting.", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.parse_args()
    if not __debug__ or not JAR.is_file() or not CLIENT_JAR.is_file():
        parser.error("Enable Python assertions and build both JARs with Maven first.")
    for executable in ("mysql", "mysqldump", "mysqld", "mysqladmin"):
        if shutil.which(executable) is None:
            parser.error(f"Put {executable} on PATH.")

    target = ROOT / "target"
    target.mkdir(exist_ok=True)
    run = Path(tempfile.mkdtemp(prefix="export-flag-receipt-restore-", dir=target))
    print(f"Logs: {run}", flush=True)
    with private_mysql(run / "source-db") as (source, source_env, _), \
            private_mysql(run / "target-db") as (restored, target_env, _):
        exercise(run, source, source_env, restored, target_env)


if __name__ == "__main__":
    main()
