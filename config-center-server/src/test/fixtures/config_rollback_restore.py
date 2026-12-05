"""Inspect a numbered configuration rollback after restore and verify the packaged Watch client."""
import argparse
from functools import partial
import hashlib
import json
from pathlib import Path
import shutil
import tempfile

from identity_upgrade import Jars, backup, private_mysql, restore, versions
from mysql_watch_restart import LIMIT, MODE, check_snapshot, config_rows, watch_environment, watch_process
from standalone_cli import (CACHE_FILE, CLIENT_JAR, FEATURES, USER, config_value, pending_waiters, post_scoped,
                            wait_for_confirmed_round)
from write_chain_comparison import stored_rows
from write_outcome import CONFIGS, JAR, ROOT, MysqlReadback
from write_receipt_restore import (check_database_pair, ci_restore_environments, launch, recovery_report,
                                   run_recovery_check, write_json)


SCOPE = {"app": "config-rollback-restore", "env": "dev"}
FIRST_DESCRIPTION = "synthetic-original-limit"
LOCAL_DESCRIPTION = "synthetic-after-restore-limit"
ROLLBACK = {"key": LIMIT, "targetVersion": 1, "operator": "restore-fixture", "reason": "Restore the original limit"}
FLAG_ROLLBACK = {"name": "smoke-feature", "targetVersion": 1, "reason": "Preserve the fixture flag"}
FLAG_NUMBER = "restore-fixture-flag-rollback"
BEFORE_ROLLBACK = [(2, "20"), (1, "10")]
AFTER_ROLLBACK = [(3, "10"), *BEFORE_ROLLBACK]
WATCH_TIMEOUT = 20


def capture(run, stage, port, sql, limit_history, revision):
    histories = {LIMIT: limit_history, MODE: [(1, "normal")]}
    state = check_snapshot(port, sql, histories, revision, scope=SCOPE)
    state["tables"] = stored_rows(sql)
    write_json(run / f"{stage}.json", state)
    return state


def rollback(run, save, stage, number, *, replayed, version):
    reply = save(CONFIGS + "/rollback", number=number, **ROLLBACK)
    data = reply.expect()
    assert reply.replayed == replayed, (stage, reply)
    assert config_value(data) == (version, "10") and data["description"] == FIRST_DESCRIPTION, data
    write_json(run / f"{stage}.json", {"replayed": reply.replayed, "data": data})
    print(f"{stage}: HTTP 200, replayed={replayed}, config v{version}.", flush=True)
    return data


def check_appended_rollback(before, after, original):
    before, after = before["tables"], after["tables"]
    for table in ("config_item_history", "write_receipt"):
        assert after[table][:-1] == before[table], table
    receipt = after["write_receipt"][-1]
    assert receipt["operation"] == "CONFIG_ROLLBACK" and json.loads(receipt["result_json"]) == original, receipt
    assert after["config_item_history"][-1]["action"] == "ROLLBACK"
    assert [row for row in after["config_item"] if row["config_key"] == MODE] == [
        row for row in before["config_item"] if row["config_key"] == MODE]
    assert after["feature_flag"] == before["feature_flag"]
    assert after["feature_flag_history"] == before["feature_flag_history"]


def exercise(run, source, source_env, target, target_env, *, missing_receipt, ci_mysql):
    source_id, target_id = check_database_pair(run, source, source_env, target, target_env, ci_mysql=ci_mysql)
    source_env = watch_environment(source_env, run)
    target_env = watch_environment(target_env, run)
    scope_pair = (SCOPE["app"], SCOPE["env"])
    jars = Jars(JAR, run, scopes=[scope_pair])
    sender = partial(post_scoped, scope=SCOPE, api_key=jars.keys[scope_pair])
    number = "config-rollback-after-backup" if missing_receipt else "config-rollback-before-backup"
    checkpoint_history = BEFORE_ROLLBACK if missing_receipt else AFTER_ROLLBACK
    checkpoint_version = checkpoint_history[0][0]
    checkpoint_revision = checkpoint_version + 1  # The other configuration key has one write.
    dump = run / f"config-rollback-v{checkpoint_version}.sql"

    flag_request = {**SCOPE, **FLAG_ROLLBACK}
    flag_report = {"database": "config_center_it", "serverUuid": target_id["server_uuid"], **SCOPE,
                   "name": FLAG_ROLLBACK["name"], "number": FLAG_NUMBER, "targetVersion": 1,
                   "status": "MATCHING_RECEIPT",
                   "receipt": {"version": 2, "enabled": True, "rolloutPercentage": 0, "allowlistCount": 1}}
    flag_report["current"] = flag_report["receipt"]
    flag_report["target"] = {**flag_report["receipt"], "version": 1}
    lookups = [{"number": number, "request": {**SCOPE, **ROLLBACK}},
               {"number": FLAG_NUMBER, "request": flag_request},
               {"number": FLAG_NUMBER, "request": {**flag_request, "reason": "Different request"}},
               {"number": FLAG_NUMBER, "request": {**flag_request, "env": "qa"}}]

    def read_report(stage, status, current_version, revision, receipt_version, matches_target, *, intent=ROLLBACK):
        report = recovery_report(run, stage, jars.java, target_env, target_id["port"], number,
                                 {**SCOPE, **intent}, status)
        assert report == {"database": "config_center_it", "serverUuid": target_id["server_uuid"], **SCOPE, "key": LIMIT,
                          "number": number, "targetVersion": 1, "status": status,
                          "receipt": {"version": receipt_version} if receipt_version is not None else None,
                          "current": {"version": current_version}, "target": {"version": 1},
                          "namespaceRevision": revision, "currentMatchesTarget": matches_target}, report
        print(f"{stage}: {status}, config v{current_version}, target v1, namespace revision {revision}.", flush=True)
        return report

    def check_batch(stage, requests, reports):
        path = run / f"{stage}-input.json"
        write_json(path, requests)
        matched = sum(report["status"] == "MATCHING_RECEIPT" for report in reports)
        needs_review = len(reports) - matched
        args = ["--batch", str(target_id["port"]), "config_center_it", str(path)]
        report = run_recovery_check(run, stage, jars.java, target_env, args, 2 if needs_review else 0)
        assert report == {"total": len(reports), "matched": matched,
                          "needsReview": needs_review, "reports": reports}, report
        print(f"{stage}: matched={matched}, needsReview={needs_review}, "
              f"statuses={[item['status'] for item in reports]}.", flush=True)

    with launch(jars, JAR, source_env, source_id, "source-server") as source_port:
        save = partial(sender, source_port)
        assert config_value(save(CONFIGS, key=LIMIT, value="10", description=FIRST_DESCRIPTION).expect()) == (1, "10")
        assert config_value(save(CONFIGS, key=MODE, value="normal").expect()) == (1, "normal")
        assert config_value(save(CONFIGS, key=LIMIT, value="20", expectedVersion=1).expect()) == (2, "20")
        save(FEATURES, name="smoke-feature", enabled=True, rolloutPercentage=0, allowlist=[USER]).expect()
        flag_reply = save(FEATURES + "/rollback", number=FLAG_NUMBER, **FLAG_ROLLBACK)
        assert flag_reply.expect()["version"] == 2 and flag_reply.replayed == "false", flag_reply
        if not missing_receipt:
            original = rollback(run, save, "source-rollback", number, replayed="false", version=3)
        checkpoint = capture(run, "backup-point", source_port, source, checkpoint_history, checkpoint_revision)
        assert len(checkpoint["tables"]["write_receipt"]) == 1 + int(not missing_receipt)
        backup(source, dump)
        backup_sha = hashlib.sha256(dump.read_bytes()).hexdigest()
        if missing_receipt:
            original = rollback(run, save, "source-rollback", number, replayed="false", version=3)
        source_after = capture(run, "source-after-rollback", source_port, source, AFTER_ROLLBACK, 4)
        original_receipt, = (row for row in source_after["tables"]["write_receipt"] if row["operation"] == "CONFIG_ROLLBACK")
        assert json.loads(original_receipt["result_json"]) == original

        assert target.select("SHOW TABLES") == []
        assert hashlib.sha256(dump.read_bytes()).hexdigest() == backup_sha
        restore(target, dump)
        assert stored_rows(target) == checkpoint["tables"]
        assert versions(target) == versions(source)

        with launch(jars, JAR, target_env, target_id, "restored-server") as port:
            imported = capture(run, "target-imported", port, target, checkpoint_history, checkpoint_revision)
            assert imported["tables"] == checkpoint["tables"]
            save = partial(sender, port)
            current_version = checkpoint_version + 1
            current_revision = checkpoint_revision + 1
            updated = save(CONFIGS, key=LIMIT, value="30", description=LOCAL_DESCRIPTION,
                           expectedVersion=checkpoint_version).expect()
            assert config_value(updated) == (current_version, "30"), updated
            current_history = [(current_version, "30"), *checkpoint_history]
            before = capture(run, "target-before-lookup", port, target, current_history, current_revision)
            config_report = read_report("target-check-before", "NO_RECEIPT" if missing_receipt else "MATCHING_RECEIPT",
                                        current_version, current_revision, None if missing_receipt else 3, False)
            if not missing_receipt:
                read_report("target-check-other-intent", "DIFFERENT_REQUEST", current_version, current_revision,
                            None, False, intent={**ROLLBACK, "reason": "Different request"})
            different_flag = {**flag_report, "status": "DIFFERENT_REQUEST", "receipt": None}
            missing_flag = {**flag_report, "env": "qa", "status": "NO_RECEIPT",
                            "receipt": None, "current": None, "target": None}
            check_batch("target-batch-mixed", lookups, [config_report, flag_report, different_flag, missing_flag])
            assert capture(run, "target-after-lookup", port, target, current_history, current_revision) == before

            rounds = 3 if missing_receipt else 2
            cache_path = run / "client" / CACHE_FILE
            replay_result = original
            replay_state = before
            with watch_process(jars.java, run, target_env, port, scope=SCOPE, rounds=rounds, timeout=WATCH_TIMEOUT) as cli:
                wait_for_confirmed_round(cli, port, current_revision, [(LIMIT, current_version, "30"), (MODE, 1, "normal")],
                                         rounds=rounds, round_number=1, wait_for_next=True)
                if missing_receipt:
                    current_version += 1
                    current_revision += 1
                    replay_result = rollback(run, save, "target-first-rollback", number,
                                             replayed="false", version=current_version)
                    current_history = [(current_version, "10"), *current_history]
                    wait_for_confirmed_round(cli, port, current_revision, [(LIMIT, current_version, "10"), (MODE, 1, "normal")],
                                             rounds=rounds, round_number=2, wait_for_next=True)
                    replay_state = capture(run, "target-after-write", port, target, current_history, current_revision)
                    check_appended_rollback(before, replay_state, replay_result)
                previous_cache = cache_path.read_bytes()
                saved = rollback(run, save, "target-replay", number,
                                 replayed="true", version=replay_result["version"])
                assert saved == replay_result
                assert cli.wait(WATCH_TIMEOUT + 15) == 0, cli.log
                trace = cli.log.read_text(encoding="utf-8")
                idle = (f"watch result: changed=false, latestVersion={current_revision}, "
                        f"observedRevision={current_revision}, confirmedCursor={current_revision}, pendingSync=false")
                assert idle in trace, cli.log
                assert (f"Watch ended: reason=completed, observedRevision={current_revision}, "
                        f"confirmedCursor={current_revision}, pendingSync=false") in trace, cli.log
                assert cache_path.read_bytes() == previous_cache
                cached, = json.loads(previous_cache).values()
                assert config_rows(json.loads(cached["body"])["data"]) == [
                    (LIMIT, *current_history[0]), (MODE, 1, "normal")]

            assert pending_waiters(port) == 0
            assert capture(run, "target-after-replay", port, target, current_history, current_revision) == replay_state
            print(f"CLI stayed at namespace revision {current_revision} after replay, with identical cached rows.", flush=True)
            if missing_receipt:
                config_report = read_report("target-check-after", "MATCHING_RECEIPT", current_version, current_revision,
                                            current_version, True)
            check_batch("target-batch-matched", lookups[:2], [config_report, flag_report])
            assert stored_rows(target) == replay_state["tables"]
            if missing_receipt:
                # Damage the version of one synthetic receipt, then check that a mixed report still completes.
                flag_receipt, = (row for row in replay_state["tables"]["write_receipt"]
                                 if row["operation"] == "FEATURE_ROLLBACK")
                row_id, version = int(flag_receipt["id"]), int(flag_receipt["snapshot_version"])
                target.select(f"UPDATE write_receipt SET snapshot_version={version + 1} WHERE id={row_id}")
                try:
                    damaged = stored_rows(target)
                    invalid_flag = {**flag_report, "status": "INVALID_RECEIPT", "receipt": None}
                    check_batch("target-batch-invalid", lookups[:2], [config_report, invalid_flag])
                    assert stored_rows(target) == damaged
                finally:
                    target.select(f"UPDATE write_receipt SET snapshot_version={version} WHERE id={row_id}")
                assert stored_rows(target) == replay_state["tables"]
        assert capture(run, "source-final", source_port, source, AFTER_ROLLBACK, 4) == source_after

    write_json(run / "backup.json", {"source": source_id, "target": target_id, "sha256": backup_sha,
                                    "checkpointVersion": checkpoint_version, "checkpointRevision": checkpoint_revision})
    print("PASS: configuration rollback lookup, database state and live CLI Watch agreed.", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--missing-receipt", action="store_true", help="take the backup before the source rollback")
    parser.add_argument("--ci-mysql", action="store_true", help="use both dedicated MySQL services in GitHub Actions")
    args = parser.parse_args()
    ci_envs = ci_restore_environments(parser) if args.ci_mysql else None
    if not __debug__ or not JAR.is_file() or not CLIENT_JAR.is_file():
        parser.error("Enable Python assertions and build both JARs with Maven first.")
    executables = ("mysql", "mysqldump") if args.ci_mysql else ("mysql", "mysqldump", "mysqld", "mysqladmin")
    for executable in executables:
        if shutil.which(executable) is None:
            parser.error(f"Put {executable} on PATH.")

    parent = ROOT / "target"
    parent.mkdir(exist_ok=True)
    run = Path(tempfile.mkdtemp(prefix="config-rollback-restore-", dir=parent))
    print(f"Logs: {run}", flush=True)
    for label, jar in (("Server", JAR), ("Client", CLIENT_JAR)):
        with jar.open("rb") as file:
            print(f"{label} JAR SHA-256: {hashlib.file_digest(file, 'sha256').hexdigest()}", flush=True)
    if ci_envs is not None:
        source_env, target_env = ci_envs
        exercise(run, MysqlReadback(source_env), source_env, MysqlReadback(target_env), target_env,
                 missing_receipt=args.missing_receipt, ci_mysql=True)
    else:
        with private_mysql(run / "source-db") as (source, source_env, _), \
                private_mysql(run / "target-db") as (target, target_env, _):
            exercise(run, source, source_env, target, target_env, missing_receipt=args.missing_receipt, ci_mysql=False)


if __name__ == "__main__":
    main()
