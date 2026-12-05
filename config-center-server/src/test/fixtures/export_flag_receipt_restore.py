"""Compare flag receipts and export files after restoring an older private MySQL backup."""

import argparse
from dataclasses import asdict
from functools import partial
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
from urllib.parse import urlsplit

from export_environment_flags import (
    BEFORE, FLAG, check_saved_flag, check_sql, export_commands, prepare_export_files, prepare_exports, read_state,
)
from export_environments import SCOPES, file_exports, read_rows
from export_flag_write_disconnect import expect_save
from identity_upgrade import Jars, backup, private_mysql, restore, versions, wait_until
from mysql_watch_restart import watch_environment
from standalone_cli import CLIENT_JAR, FEATURES, pending_waiters
from write_chain_comparison import stored_rows
from write_outcome import JAR, ROOT, TRACE, MysqlReadback, request
from write_receipt_restore import instance_identity, launch, write_json


BACKUP_NUMBER = "flag-before-backup"
LATER_NUMBER = "flag-after-backup"
LOCAL_NUMBER = "flag-restored-local-change"
CONFIRMED_NUMBER = "flag-restored-confirmed-change"
ENABLE = {**FLAG, "enabled": True, "rolloutPercentage": 100, "expectedVersion": 1, "reason": "Deduplicate for all"}
DISABLE = {**FLAG, "enabled": False, "expectedVersion": 2, "reason": "Keep duplicate records"}
LOCAL = {**FLAG, "enabled": True, "expectedVersion": 2, "reason": "Deduplicate for the pilot"}
BACKED_UP = {**BEFORE, "dev": [(2, True, ENABLE["reason"]), *BEFORE["dev"]]}
LATER = {**BEFORE, "dev": [(3, False, DISABLE["reason"]), *BACKED_UP["dev"]]}
LOCAL_HISTORY = {**BEFORE, "dev": [(3, True, LOCAL["reason"]), *BACKED_UP["dev"]]}
CONFIRMED_HISTORY = {**BEFORE, "dev": [(4, False, DISABLE["reason"]), *LOCAL_HISTORY["dev"]]}
ROLLBACK_NUMBER = "flag-rollback-before-backup"
AFTER_RESTORE_NUMBER = "flag-save-after-rollback-restore"
ROLLBACK_PATH = FEATURES + "/rollback"
ROLLBACK = {"name": FLAG["name"], "targetVersion": 1, "reason": "Restore the initial export setting"}
AFTER_RESTORE = {**LOCAL, "reason": "Deduplicate only for the pilot after restore"}
ROLLED_BACK = {**BEFORE, "dev": [(3, False, f"rollback-to=1, {ROLLBACK['reason']}"), *BACKED_UP["dev"]]}


def ci_identity(sql, env):
    (uuid, catalog, account, version), = sql.select(
        "SELECT @@server_uuid, DATABASE(), CURRENT_USER(), VERSION()")
    assert account.split("@", 1)[0] == env["CONFIG_CENTER_DB_USERNAME"], (
        "Independent SQL did not reach the dedicated CI database account")
    endpoint = urlsplit(env["CONFIG_CENTER_DB_URL"].removeprefix("jdbc:"))
    return {"server_uuid": uuid, "port": endpoint.port, "catalog": catalog, "account": account, "version": version}


def check_database_pair(run, source, source_env, target, target_env, *, ci_mysql):
    if ci_mysql:
        original = ci_identity(source, source_env)
        restored = ci_identity(target, target_env)
    else:
        original = instance_identity(source, source_env, run / "source-db")
        restored = instance_identity(target, target_env, run / "target-db")
    assert original["port"] != restored["port"], "Source and restore target share the same loopback port"
    assert original["server_uuid"] != restored["server_uuid"], "Source and restore target share the same MySQL server UUID"
    assert source.select("SHOW TABLES") == [], "The test source must start empty"
    assert target.select("SHOW TABLES") == [], "The test restore target must start empty"
    print(f"Independent MySQL instances on 127.0.0.1:{original['port']} and 127.0.0.1:{restored['port']}.", flush=True)
    print("Both test databases started empty.", flush=True)
    return original, restored


def prepare_jars(run):
    jars = Jars(JAR, run, scopes=[(scope["app"], scope["env"]) for scope in SCOPES.values()])
    keys = {name: jars.keys[(scope["app"], scope["env"])] for name, scope in SCOPES.items()}
    jar, batches = prepare_export_files(run)
    return jars, keys, jar, batches


def send_flag(run, key, port, stage, number, intent, *, endpoint=FEATURES):
    body = json.dumps({**SCOPES["dev"], **intent}).encode("utf-8")
    headers = {"Content-Type": "application/json", "X-API-Key": key, "Idempotency-Key": number, TRACE: stage}
    reply = request(port, "POST", endpoint, body, headers)
    write_json(run / f"{stage}-reply.json", asdict(reply))
    return reply


def save_flag(send, port, stage, number, intent, replayed, *, endpoint=FEATURES):
    reply = send(port, stage, number, intent, endpoint=endpoint)
    saved = expect_save(reply, stage, replayed)
    print(f"{stage}: HTTP {reply.status}, replayed={reply.replayed}, flag v{saved['version']}.", flush=True)
    return saved


def export_stage(run, batches, stage, state, commands, env):
    write_json(run / f"{stage}-state.json", state)
    rows = {name: scope["exports"] for name, scope in state.items()}
    return file_exports(stage, run, batches, commands, env, rows)


def exercise(run, source, source_env, target, target_env, *, version_conflict=False, ci_mysql=False):
    original, restored = check_database_pair(run, source, source_env, target, target_env, ci_mysql=ci_mysql)
    source_env = watch_environment(source_env, run)
    target_env = watch_environment(target_env, run)
    jars, keys, jar, batches = prepare_jars(run)
    dump = run / "flag-v2.sql"
    send = partial(send_flag, run, keys["dev"])
    save = partial(save_flag, send)
    export = partial(export_stage, run, batches)

    def verify_stale_retry(port, before, receipts, commands):
        local = save(port, "target-local-write", LOCAL_NUMBER, LOCAL, "false")
        local_state = read_state(port, LOCAL_HISTORY, since=1)
        check_saved_flag(before, local_state, local)
        receipts = {**receipts, LOCAL_NUMBER: local}
        local_sql = check_sql(run / "target-local-sql.json", target, receipts, local_state)
        local_files = export("target-local", local_state, commands, target_env)

        stage = "target-stale-write"
        rejected = send(port, stage, LATER_NUMBER, DISABLE)
        assert rejected.expect(409, 4091) is None and rejected.replayed is None and rejected.trace == stage, rejected
        assert "当前 version=3, expectedVersion=2" in rejected.body["message"], rejected
        after_conflict = read_state(port, LOCAL_HISTORY, since=1)
        assert after_conflict == local_state
        assert check_sql(run / "target-conflict-sql.json", target, receipts, after_conflict) == local_sql
        conflict_files = export("target-conflict", after_conflict, commands, target_env)
        for name, raw in local_files.items():
            assert read_rows(conflict_files[name]) == read_rows(raw), name
            assert (run / f"{name}-target-local.jsonl").read_bytes() == raw
        print("target-stale-write: HTTP 409/4091, no receipt or flag change.", flush=True)
        return after_conflict, receipts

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

            target_receipts = checkpoint_receipts
            if version_conflict:
                target_before, target_receipts = verify_stale_retry(
                    target_port, target_before, target_receipts, commands)
                current_version = target_before["dev"]["flag"]["version"]
                number = CONFIRMED_NUMBER
                intent = {**DISABLE, "expectedVersion": current_version}
                history = CONFIRMED_HISTORY
                write_stage, replay_stage = "target-confirmed-write", "target-confirmed-replay"
            else:
                number, intent, history = LATER_NUMBER, DISABLE, LATER
                write_stage, replay_stage = "target-later-first-write", "target-later-replay"
            written = save(target_port, write_stage, number, intent, "false")
            if not version_conflict:
                assert {**written, "updatedAt": saved_v3["updatedAt"]} == saved_v3
            target_updated = read_state(target_port, history, since=1)
            check_saved_flag(target_before, target_updated, written)
            target_receipts = {**target_receipts, number: written}
            written_sql = check_sql(run / "target-written-sql.json", target, target_receipts, target_updated)
            assert save(target_port, replay_stage, number, intent, "true") == written
            assert save(target_port, "target-old-replay", BACKUP_NUMBER, ENABLE, "true") == saved_v2
            target_final = read_state(target_port, history, since=1)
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
                                    "bytes": dump.stat().st_size, "flyway": migrations,
                                    "versionConflict": version_conflict})
    if version_conflict:
        print("PASS: the stale request preserved the restore-side edit. A fresh number saved the confirmed change once.",
              flush=True)
    else:
        print("PASS: the old receipt survived restore, the later number wrote once on the target, "
              "and both export files matched the active setting.", flush=True)


def rollback_sql(run, stage, sql, receipts, state):
    snapshot = stored_rows(sql)
    operations = {(row["app"], row["env"], bytes.fromhex(row["request_key"]).decode("ascii")):
                  (row["operation"], json.loads(row["result_json"])) for row in snapshot["write_receipt"]}
    dev = SCOPES["dev"]
    assert operations == {(dev["app"], dev["env"], number): value for number, value in receipts.items()}, operations
    current = sorted((row["env"], int(row["version"]), bool(int(row["enabled"])), int(row["rollout_percentage"]))
                     for row in snapshot["feature_flag"])
    assert current == sorted((name, scope["flag"]["version"], scope["flag"]["enabled"],
                              scope["flag"]["rolloutPercentage"]) for name, scope in state.items()), current
    history = sorted((row["env"], int(row["version"]), row["action"], row["reason"])
                     for row in snapshot["feature_flag_history"])
    assert history == sorted((name, row["version"], row["action"], row["reason"])
                             for name, scope in state.items() for row in scope["history"]), history
    write_json(run / f"{stage}-sql.json", snapshot)
    return snapshot


def source_rollback(port, save, active, number, receipts):
    rolled_back = save(port, "source-rollback", number, ROLLBACK, "false", endpoint=ROLLBACK_PATH)
    state = read_state(port, ROLLED_BACK, since=1)
    check_saved_flag(active, state, rolled_back, action="ROLLBACK")
    return rolled_back, state, {**receipts, number: ("FEATURE_ROLLBACK", rolled_back)}


def check_rollback_append(before, after):
    for table in ("feature_flag_history", "write_receipt"):
        assert after[table][:-1] == before[table], table
    qa_before = [row for row in before["feature_flag"] if row["env"] == "qa"]
    assert [row for row in after["feature_flag"] if row["env"] == "qa"] == qa_before
    for table in before.keys() - {"feature_flag", "feature_flag_history", "write_receipt"}:
        assert after[table] == before[table], table


def exercise_numbered_rollback(run, source, source_env, target, target_env, *, backup_before_rollback=False,
                               ci_mysql=False):
    original, restored = check_database_pair(run, source, source_env, target, target_env, ci_mysql=ci_mysql)
    source_env = watch_environment(source_env, run)
    target_env = watch_environment(target_env, run)
    jars, keys, jar, batches = prepare_jars(run)
    send = partial(send_flag, run, keys["dev"])
    save = partial(save_flag, send)
    export = partial(export_stage, run, batches)
    checkpoint_history = BACKED_UP if backup_before_rollback else ROLLED_BACK
    checkpoint_version = checkpoint_history["dev"][0][0]
    rollback_number = "flag-rollback-after-backup" if backup_before_rollback else ROLLBACK_NUMBER
    dump = run / f"flag-rollback-v{checkpoint_version}.sql"

    def check_recovery_tool(stage, request, status, state, receipt):
        path = run / f"{stage}-request.json"
        write_json(path, {**SCOPES["dev"], **request})
        command = [str(jars.java), "-Dloader.main=com.example.configcenter.receipt.RollbackRecoveryCheck",
                   "-cp", str(JAR), "org.springframework.boot.loader.launch.PropertiesLauncher",
                   str(restored["port"]), "config_center_it", rollback_number, str(path)]
        env = {**target_env, "CONFIG_CENTER_READONLY_USER": target_env["CONFIG_CENTER_DB_USERNAME"],
               "CONFIG_CENTER_READONLY_PASSWORD": target_env["CONFIG_CENTER_DB_PASSWORD"]}
        checked = subprocess.run(command, cwd=run, env=env, capture_output=True, encoding="utf-8", timeout=30)
        (run / f"{stage}.log").write_text(checked.stderr, encoding="utf-8")
        assert checked.returncode == (0 if status == "MATCHING_RECEIPT" else 2), (stage, checked.returncode)
        found = json.loads(checked.stdout)
        write_json(run / f"{stage}.json", found)
        dev = state["dev"]
        target_version = request["targetVersion"]
        history, = (entry for entry in dev["history"] if entry["version"] == target_version)

        def summary(flag):
            if flag is None:
                return None
            allowlist = flag["allowlist"]
            return {"version": flag["version"], "enabled": flag["enabled"],
                    "rolloutPercentage": flag["rolloutPercentage"],
                    "allowlistCount": None if allowlist is None else len(allowlist)}

        assert found == {"database": "config_center_it", "serverUuid": restored["server_uuid"],
                         **SCOPES["dev"], "name": ROLLBACK["name"], "number": rollback_number,
                         "targetVersion": target_version, "status": status, "receipt": summary(receipt),
                         "current": summary(dev["flag"]), "target": summary(history)}, found
        print(f"{stage}: {status}, current v{found['current']['version']}, target v{target_version}.", flush=True)

    with launch(jars, JAR, source_env, original, "source-server") as source_port:
        commands = prepare_exports(source_port, run, jars.java, jar, keys)
        initial = read_state(source_port, BEFORE, since=1)
        enabled = save(source_port, "source-enable", BACKUP_NUMBER, ENABLE, "false")
        active = read_state(source_port, BACKED_UP, since=1, dev_rollout=100)
        check_saved_flag(initial, active, enabled)
        export("source-enabled", active, commands, source_env)

        checkpoint, checkpoint_receipts = active, {BACKUP_NUMBER: ("FEATURE_UPSERT", enabled)}
        if not backup_before_rollback:
            rolled_back, checkpoint, checkpoint_receipts = source_rollback(
                source_port, save, active, rollback_number, checkpoint_receipts)
        checkpoint_sql = rollback_sql(run, "backup-point", source, checkpoint_receipts, checkpoint)
        migrations = versions(source)
        assert [version for version, _, _ in migrations[:5]] == ["1", "2", "3", "4", "5"]
        assert all(success == "1" for _, _, success in migrations)
        backup(source, dump)
        backup_sha = hashlib.sha256(dump.read_bytes()).hexdigest()
        checkpoint_files = export("backup-point", checkpoint, commands, source_env)

        source_state, source_receipts, source_sql = checkpoint, checkpoint_receipts, checkpoint_sql
        if backup_before_rollback:
            rolled_back, source_state, source_receipts = source_rollback(
                source_port, save, active, rollback_number, checkpoint_receipts)
            source_sql = rollback_sql(run, "source-rolled-back", source, source_receipts, source_state)
            export("source-rolled-back", source_state, commands, source_env)

        assert target.select("SHOW TABLES") == [], "The private restore target must be empty"
        assert hashlib.sha256(dump.read_bytes()).hexdigest() == backup_sha
        restore(target, dump)
        assert versions(target) == migrations
        assert rollback_sql(run, "target-import", target, checkpoint_receipts, checkpoint) == checkpoint_sql

        with launch(jars, JAR, target_env, restored, "target-server") as target_port:
            imported = read_state(target_port, checkpoint_history, since=1,
                                  dev_rollout=checkpoint["dev"]["flag"]["rolloutPercentage"])
            assert imported == checkpoint
            commands = export_commands(target_port, run, jars.java, jar)
            restored_files = export("target-restored", imported, commands, target_env)
            for name in SCOPES:
                assert read_rows(restored_files[name]) == read_rows(checkpoint_files[name]), name

            intent = {**AFTER_RESTORE, "expectedVersion": checkpoint_version}
            written = save(target_port, "target-new-save", AFTER_RESTORE_NUMBER, intent, "false")
            local_version = checkpoint_version + 1
            live_history = {**BEFORE, "dev": [(local_version, True, intent["reason"]), *checkpoint_history["dev"]]}
            current = read_state(target_port, live_history, since=1)
            check_saved_flag(imported, current, written)
            target_receipts = {**checkpoint_receipts, AFTER_RESTORE_NUMBER: ("FEATURE_UPSERT", written)}
            live_sql = rollback_sql(run, "target-before-retry", target, target_receipts, current)
            before_files = export("target-before-retry", current, commands, target_env)
            live_files = before_files
            expected_receipt = rolled_back

            if backup_before_rollback:
                check_recovery_tool("target-check-before", ROLLBACK, "NO_RECEIPT", current, None)
            else:
                check_recovery_tool("target-check-before", ROLLBACK, "MATCHING_RECEIPT", current, rolled_back)
            check_recovery_tool("target-check-other-intent", {**ROLLBACK, "reason": "Different rollback reason"},
                                "NO_RECEIPT" if backup_before_rollback else "DIFFERENT_REQUEST", current, None)
            assert rollback_sql(run, "target-after-check", target, target_receipts, current) == live_sql

            if backup_before_rollback:
                applied = save(target_port, "target-rollback-first-write", rollback_number, ROLLBACK, "false",
                               endpoint=ROLLBACK_PATH)
                assert {**applied, "version": rolled_back["version"], "updatedAt": rolled_back["updatedAt"]} == rolled_back
                rollback_entry = (local_version + 1, False, ROLLED_BACK["dev"][0][2])
                live_history = {**BEFORE, "dev": [rollback_entry, *live_history["dev"]]}
                after_first = read_state(target_port, live_history, since=1)
                check_saved_flag(current, after_first, applied, action="ROLLBACK")
                target_receipts[rollback_number] = ("FEATURE_ROLLBACK", applied)
                after_first_sql = rollback_sql(run, "target-rollback-applied", target, target_receipts, after_first)
                check_rollback_append(live_sql, after_first_sql)
                live_files = export("target-rollback-applied", after_first, commands, target_env)
                check_recovery_tool("target-check-after", ROLLBACK, "MATCHING_RECEIPT", after_first, applied)
                current, live_sql, expected_receipt = after_first, after_first_sql, applied

            repeated = save(target_port, "target-rollback-replay", rollback_number, ROLLBACK, "true",
                            endpoint=ROLLBACK_PATH)
            assert repeated == expected_receipt
            assert rollback_sql(run, "target-after-replay", target, target_receipts, current) == live_sql

            stage = "target-different-rollback"
            rejected = send(target_port, stage, rollback_number, {**ROLLBACK, "targetVersion": 2}, endpoint=ROLLBACK_PATH)
            assert rejected.expect(409, 4091) is None and rejected.replayed is None and rejected.trace == stage, rejected
            print(f"{stage}: HTTP 409/4091, rollback target changed.", flush=True)
            after_retry = read_state(target_port, live_history, since=1)
            assert after_retry == current
            assert rollback_sql(run, "target-after-retry", target, target_receipts, after_retry) == live_sql
            after_files = export("target-after-retry", after_retry, commands, target_env)
            for name in SCOPES:
                assert read_rows(after_files[name]) == read_rows(live_files[name]), name
                assert (run / f"{name}-target-before-retry.jsonl").read_bytes() == before_files[name], name
            wait_until(lambda: pending_waiters(target_port) == 0, 8, "restore target Watch slots to be released")

        assert read_state(source_port, ROLLED_BACK, since=1) == source_state
        assert rollback_sql(run, "source-final", source, source_receipts, source_state) == source_sql
        assert versions(source) == versions(target) == migrations
        wait_until(lambda: pending_waiters(source_port) == 0, 8, "source Watch slots to be released")

    write_json(run / "backup.json", {"source": original, "target": restored, "sha256": backup_sha,
                                    "bytes": dump.stat().st_size, "flyway": migrations,
                                    "checkpointVersion": checkpoint_version})
    if backup_before_rollback:
        print("PASS: without the original receipt, the rollback applied once as v4 on the restore target.",
              flush=True)
    else:
        print("PASS: the original v3 rollback receipt survived restore, and v4 SQL and exported records stayed unchanged.",
              flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--ci-mysql", action="store_true", help="use the two dedicated MySQL services in GitHub Actions")
    scenario = parser.add_mutually_exclusive_group()
    scenario.add_argument("--version-conflict", action="store_true",
                          help="add a restore-side edit before retrying the later write")
    scenario.add_argument("--numbered-rollback", action="store_true",
                          help="replay a rollback from backup after a new save on the restore target")
    scenario.add_argument("--rollback-missing-receipt", action="store_true",
                          help="restore a backup taken before rollback and retry its number after a new save")
    args = parser.parse_args()
    if args.ci_mysql and (os.environ.get("GITHUB_ACTIONS") != "true"
                          or os.environ.get("CONFIG_CENTER_DB_USERNAME") != "config_center_it"):
        parser.error("Use --ci-mysql only in the workflow with its dedicated source and restore services.")
    if not __debug__ or not JAR.is_file() or not CLIENT_JAR.is_file():
        parser.error("Enable Python assertions and build both JARs with Maven first.")
    executables = ("mysql", "mysqldump") if args.ci_mysql else ("mysql", "mysqldump", "mysqld", "mysqladmin")
    for executable in executables:
        if shutil.which(executable) is None:
            parser.error(f"Put {executable} on PATH.")

    target = ROOT / "target"
    target.mkdir(exist_ok=True)
    run = Path(tempfile.mkdtemp(prefix="export-flag-receipt-restore-", dir=target))
    print(f"Logs: {run}", flush=True)
    for label, jar in (("Server", JAR), ("Client", CLIENT_JAR)):
        with jar.open("rb") as file:
            print(f"{label} JAR SHA-256: {hashlib.file_digest(file, 'sha256').hexdigest()}", flush=True)

    if args.numbered_rollback or args.rollback_missing_receipt:
        exercise_mode = partial(exercise_numbered_rollback, backup_before_rollback=args.rollback_missing_receipt)
    else:
        exercise_mode = partial(exercise, version_conflict=args.version_conflict)
    if args.ci_mysql:
        source_env = os.environ
        target_port = int(source_env["CONFIG_CENTER_RESTORE_PORT"])
        source_url = urlsplit(source_env["CONFIG_CENTER_DB_URL"].removeprefix("jdbc:"))
        target_env = {**source_env,
                      "CONFIG_CENTER_DB_URL": f"jdbc:mysql://127.0.0.1:{target_port}/config_center_it?{source_url.query}",
                      "CONFIG_CENTER_DB_USERNAME": "config_center_restore_it",
                      "CONFIG_CENTER_DB_PASSWORD": source_env["CONFIG_CENTER_RESTORE_PASSWORD"]}
        exercise_mode(run, MysqlReadback(source_env), source_env, MysqlReadback(target_env), target_env, ci_mysql=True)
    else:
        with private_mysql(run / "source-db") as (source, source_env, _), \
                private_mysql(run / "target-db") as (restored, target_env, _):
            exercise_mode(run, source, source_env, restored, target_env)


if __name__ == "__main__":
    main()
