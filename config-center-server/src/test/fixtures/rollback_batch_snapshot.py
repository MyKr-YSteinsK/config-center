"""Pause a real rollback batch between reads and commit a numbered rollback via HTTP."""
from functools import partial
import hashlib
import json
from pathlib import Path
import socket
import subprocess
import tempfile
import time

from identity_upgrade import Jars, private_mysql, wait_until
from jar_process import LoggedProcess
from standalone_cli import FEATURES, config_value, post_scoped
from write_chain_comparison import stored_rows
from write_outcome import CONFIGS, JAR, ROOT, MysqlReadback
from write_receipt_restore import instance_identity, launch, run_recovery_check, write_json


ANCHOR = {"app": "snapshot-anchor", "env": "dev"}
LATE = {"app": "snapshot-late", "env": "qa"}
KEY = "batch.limit"
FLAG = "snapshot-gate"
PENDING = "snapshot-pending"
WAIT_STATES = {"Waiting for table metadata lock", "Waiting for table level lock"}


def history_waiter(reader):
    rows = reader.select("""
        SELECT ID, STATE, REPLACE(REPLACE(INFO, CHAR(10), ' '), CHAR(13), ' ')
        FROM information_schema.PROCESSLIST
        WHERE ID <> CONNECTION_ID() AND DB = DATABASE()
          AND INFO LIKE '%FROM feature_flag_history WHERE owner_id=%'
        """)
    if rows:
        (connection, state, statement), = rows
        if state in WAIT_STATES:
            return {"connection": connection, "state": state, "statement": statement}
    return None


def committed_while_waiting(sql):
    row, = sql.select("""
        SELECT item.version, item.config_value, history.version, history.config_value, progress.revision,
               receipt.operation, JSON_EXTRACT(receipt.result_json, '$.version')
        FROM config_item AS item
        JOIN config_item_history AS history ON history.owner_id = item.id AND history.version = 3
        JOIN config_namespace_revision AS progress ON progress.app = item.app AND progress.env = item.env
        JOIN write_receipt AS receipt ON receipt.app = item.app AND receipt.env = item.env
                                      AND receipt.request_key = 'snapshot-pending'
        WHERE item.app = 'snapshot-late' AND item.env = 'qa' AND item.config_key = 'batch.limit'
        """)
    assert row == ["3", "10", "3", "10", "3", "CONFIG_ROLLBACK", "3"], row
    fields = ("currentVersion", "currentValue", "historyVersion", "historyValue", "namespaceRevision",
              "operation", "receiptVersion")
    return dict(zip(fields, row, strict=True))


def read_across_commit(run, sql, reader_env, java, args, write):
    reader = MysqlReadback(reader_env)
    credentials = {**reader_env, "CONFIG_CENTER_READONLY_USER": reader_env["CONFIG_CENTER_DB_USERNAME"],
                   "CONFIG_CENTER_READONLY_PASSWORD": reader_env["CONFIG_CENTER_DB_PASSWORD"]}
    command = [str(java), "-Dloader.main=com.example.configcenter.receipt.RollbackRecoveryCheck", "-cp", str(JAR),
               "org.springframework.boot.loader.launch.PropertiesLauncher", *args]
    with LoggedProcess([*sql.command, "--unbuffered"], run / "history-lock.log", stage="history lock",
                       cwd=run, env=sql.environment, stdin=subprocess.PIPE, stop_timeout=8) as locker:
        locker.process.stdin.write(b"LOCK TABLES feature_flag_history WRITE;\nSELECT 'locked';\n")
        locker.process.stdin.flush()
        wait_until(lambda: b"locked" in locker.log.read_bytes().splitlines(), 10, "the history table lock")
        with LoggedProcess(command, run / "overlap.log", stage="batch across a commit", cwd=run, env=credentials,
                           separate_stdout=True, stop_timeout=8) as batch:
            waiting = wait_until(lambda: history_waiter(reader), 16, "the batch waiting on flag history")
            print(f"Batch connection {waiting['connection']} is waiting on flag history.", flush=True)
            start = time.monotonic()
            reply = write(CONFIGS + "/rollback", number=PENDING, key=KEY, targetVersion=1)
            data = reply.expect()
            assert reply.replayed == "false" and config_value(data) == (3, "10"), reply
            readback = committed_while_waiting(sql)
            assert history_waiter(reader) == waiting, "The original batch must still be at the lock after SQL readback"
            interval = time.monotonic() - start
            write_json(run / "commit-while-waiting.json", {"waiting": waiting, "http": reply.status,
                       "replayed": reply.replayed, "data": data, "independentRead": readback,
                       "secondsFromObservedWait": interval})
            locker.process.communicate(b"UNLOCK TABLES;\nSELECT 'released';\n", timeout=10)
            assert locker.process.returncode == 0 and b"released" in locker.log.read_bytes().splitlines()
            result, _ = batch.process.communicate(timeout=28)
            (run / "overlap.json").write_bytes(result)
            assert batch.process.returncode == 2, batch.log
            print(f"HTTP 200 and SQL saw version 3 before unlock after {interval:.3f}s.", flush=True)
            return json.loads(result)


def expected_reports(identity, lookups, *, committed):
    def report(index, **facts):
        entry = lookups[index]
        return {"database": "config_center_it", "serverUuid": identity["server_uuid"],
                "number": entry["number"], **entry["request"], **facts}

    flag = {"version": 2, "enabled": True, "rolloutPercentage": 25, "allowlistCount": 0}
    current = {"version": 3 if committed else 2}
    revision = 3 if committed else 2
    reports = [
        report(0, status="MATCHING_RECEIPT", receipt={"version": 2}, current={"version": 2},
               target={"version": 1}, namespaceRevision=2, currentMatchesTarget=True),
        report(1, status="MATCHING_RECEIPT", receipt=flag, current=flag, target={**flag, "version": 1}),
        report(2, status="MATCHING_RECEIPT" if committed else "NO_RECEIPT", receipt={"version": 3} if committed else None,
               current=current, target={"version": 1}, namespaceRevision=revision, currentMatchesTarget=committed),
        report(3, status="DIFFERENT_REQUEST" if committed else "NO_RECEIPT", receipt=None, current=current,
               target={"version": 3} if committed else None, namespaceRevision=revision,
               currentMatchesTarget=True if committed else None),
    ]
    matched = 3 if committed else 2
    return {"total": len(reports), "matched": matched, "needsReview": len(reports) - matched, "reports": reports}


def exercise(run, sql, env, reader, identity):
    anchor, late = [(scope["app"], scope["env"]) for scope in (ANCHOR, LATE)]
    jars = Jars(JAR, run, scopes=[anchor, late])
    with launch(jars, JAR, env, identity, "snapshot-server") as port:
        first = partial(post_scoped, port, scope=ANCHOR, api_key=jars.keys[anchor])
        write = partial(post_scoped, port, scope=LATE, api_key=jars.keys[late])
        assert config_value(first(CONFIGS, key=KEY, value="10").expect()) == (1, "10")
        assert config_value(first(CONFIGS + "/rollback", number="snapshot-anchor", key=KEY,
                                  targetVersion=1).expect()) == (2, "10")
        assert first(FEATURES, name=FLAG, enabled=True, rolloutPercentage=25, allowlist=[]).expect()["version"] == 1
        assert first(FEATURES + "/rollback", name=FLAG, number="snapshot-flag", targetVersion=1).expect()["version"] == 2
        assert config_value(write(CONFIGS, key=KEY, value="10").expect()) == (1, "10")
        assert config_value(write(CONFIGS, key=KEY, value="20", expectedVersion=1).expect()) == (2, "20")
        lookups = [
            {"number": "snapshot-anchor", "request": {**ANCHOR, "key": KEY, "targetVersion": 1}},
            {"number": "snapshot-flag", "request": {**ANCHOR, "name": FLAG, "targetVersion": 1}},
            {"number": PENDING, "request": {**LATE, "key": KEY, "targetVersion": 1}},
            {"number": PENDING, "request": {**LATE, "key": KEY, "targetVersion": 3}},
        ]
        path = run / "snapshot-input.json"
        write_json(path, lookups)
        args = ["--batch", str(identity["port"]), "config_center_it", str(path)]
        before = stored_rows(sql)
        original = run_recovery_check(run, "before", jars.java, reader, args, 2)
        assert original == expected_reports(identity, lookups, committed=False), original
        overlap = read_across_commit(run, sql, reader, jars.java, args, write)
        assert overlap == original, overlap
        after = stored_rows(sql)
        fresh = run_recovery_check(run, "fresh", jars.java, reader, args, 2)
        assert fresh == expected_reports(identity, lookups, committed=True), fresh
        assert stored_rows(sql) == after
        for table in ("config_item_history", "write_receipt"):
            assert after[table][:-1] == before[table] and len(after[table]) == len(before[table]) + 1, table
        for table in ("feature_flag", "feature_flag_history"):
            assert after[table] == before[table], table
        for table in ("config_item", "config_namespace_revision"):
            assert len(after[table]) == len(before[table]), table
            assert [row for row in after[table] if row["app"] != LATE["app"]] == [
                row for row in before[table] if row["app"] != LATE["app"]], table
        write_json(run / "rows-before.json", before)
        write_json(run / "rows-after.json", after)


def main():
    if not __debug__ or not JAR.is_file():
        raise SystemExit("Enable Python assertions and build the server JAR first.")
    parent = ROOT / "docs/delete/Config-Plan105"
    parent.mkdir(parents=True, exist_ok=True)
    run = Path(tempfile.mkdtemp(prefix="batch-snapshot-", dir=parent))
    print(f"Evidence: {run}", flush=True)
    database = run / "db"
    with private_mysql(database) as (sql, env, reader):
        identity = instance_identity(sql, env, database)
        assert sql.select("SHOW TABLES") == []
        sql.select("REVOKE INSERT, UPDATE ON config_center_it.* FROM 'it_limited'@'127.0.0.1'")
        exercise(run, sql, env, reader, identity)
    for port in (identity["port"], identity["http_port"]):
        with socket.socket() as connection:
            connection.settimeout(0.4)
            assert connection.connect_ex(("127.0.0.1", port)) != 0, port
    identity["jar_sha256"] = hashlib.sha256(JAR.read_bytes()).hexdigest()
    write_json(run / "identity.json", identity)
    print("PASS: the overlapping batch agreed with the pre-write report; a fresh batch saw the commit.", flush=True)


if __name__ == "__main__":
    main()
