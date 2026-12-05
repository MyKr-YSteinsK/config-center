"""Measure rollback batch reads in a private MySQL restored from the synthetic config fixture."""
import argparse
import hashlib
import json
from pathlib import Path
import socket
from statistics import median
import subprocess
import tempfile
import time

from identity_upgrade import private_mysql, restore
from jar_process import resolve_java
from write_chain_comparison import stored_rows
from write_outcome import ROOT
from write_receipt_restore import instance_identity, write_json


SIZES = (10, 100, 1000)
REPEATS = 3
STATEMENT = "SHOW GLOBAL STATUS LIKE 'Com_select'"
EXPECTED = ["MATCHING_RECEIPT", "MATCHING_RECEIPT", "DIFFERENT_REQUEST", "NO_RECEIPT",
            "DIFFERENT_REQUEST", "NO_RECEIPT", "DIFFERENT_REQUEST", "DIFFERENT_REQUEST",
            "DIFFERENT_REQUEST", "NO_RECEIPT"]
DIGITS = " UNION ALL ".join(f"SELECT {value} AS d" for value in range(10))
POSITIONS = f"""
    SELECT h.d * 100 + t.d * 10 + u.d AS pos
    FROM ({DIGITS}) AS h CROSS JOIN ({DIGITS}) AS t CROSS JOIN ({DIGITS}) AS u
"""


def fixture(checkpoint):
    dump = checkpoint / "config-rollback-v3.sql"
    info = json.loads((checkpoint / "backup.json").read_bytes())
    assert info["checkpointVersion"] == 3 and info["source"]["catalog"] == "config_center_it"
    assert hashlib.sha256(dump.read_bytes()).hexdigest() == info["sha256"]
    lookups = json.loads((checkpoint / "target-batch-mixed-input.json").read_bytes())
    config, flag, _, _ = lookups
    assert config["request"]["app"] == flag["request"]["app"] == "config-rollback-restore"
    assert config["request"]["env"] == flag["request"]["env"] == "dev"
    assert config["request"]["key"] == "batch.limit" and flag["request"]["name"] == "smoke-feature"
    lookups.extend([
        {**config, "request": {**config["request"], "targetVersion": 2}},
        {**config, "number": "benchmark-no-receipt"},
        {**config, "request": {**config["request"], "key": "benchmark-missing-key"}},
        {**flag, "request": {**flag["request"], "targetVersion": 2}},
        {**flag, "request": {**flag["request"], "targetVersion": 99}},
        {**config, "request": {**config["request"], "app": config["request"]["app"].upper()}},
    ])
    return dump, lookups


def seed_distinct_receipts(sql, lookups):
    # Keep the status mix identical when only the receipt numbers become distinct.
    original_config = lookups[0]["number"].encode("ascii").hex()
    original_flag = lookups[1]["number"].encode("ascii").hex()
    sql.select(f"""
        INSERT INTO write_receipt
            (app, env, request_key, operation, intent_version, intent_digest, snapshot_version, result_json, created_at)
        SELECT receipt.app, receipt.env, CONCAT('benchmark-distinct-', LPAD(numbers.pos, 4, '0')),
               receipt.operation, receipt.intent_version, receipt.intent_digest, receipt.snapshot_version,
               receipt.result_json, receipt.created_at
        FROM ({POSITIONS}) AS numbers
        JOIN write_receipt AS receipt ON receipt.request_key = CASE
            WHEN MOD(numbers.pos, 10) IN (0, 4, 6) THEN X'{original_config}'
            WHEN MOD(numbers.pos, 10) IN (1, 2, 7, 8) THEN X'{original_flag}'
        END
        WHERE receipt.app = 'config-rollback-restore' AND receipt.env = 'dev'
        """)
    (rows,), = sql.select("SELECT COUNT(*) FROM write_receipt WHERE request_key LIKE 'benchmark-distinct-%'")
    assert int(rows) == 700, rows


def seed_distinct_objects(sql):
    sql.select(f"""
        INSERT INTO config_item (app, env, config_key, config_value, version, lock_version, updated_at)
        SELECT 'benchmark-many-keys', 'dev', CONCAT('limit-', LPAD(numbers.pos, 4, '0')),
               '20', 2, 1, CURRENT_TIMESTAMP(6)
        FROM ({POSITIONS}) AS numbers
        UNION ALL
        SELECT CONCAT('benchmark-scope-', LPAD(numbers.pos, 4, '0')), 'dev', 'batch.limit',
               '20', 2, 1, CURRENT_TIMESTAMP(6)
        FROM ({POSITIONS}) AS numbers
        """)
    scope_filter = "app = 'benchmark-many-keys' OR app LIKE 'benchmark-scope-%'"
    sql.select(f"""
        INSERT INTO config_item_history (owner_id, app, env, config_key, config_value, version, action, created_at)
        SELECT item.id, item.app, item.env, item.config_key, IF(versions.version = 1, '10', item.config_value),
               versions.version, IF(versions.version = 1, 'CREATE', 'UPDATE'), item.updated_at
        FROM config_item AS item CROSS JOIN (SELECT 1 AS version UNION ALL SELECT 2) AS versions
        WHERE {scope_filter}
        """)
    sql.select(f"""
        INSERT INTO config_namespace_revision (app, env, revision, lock_version)
        SELECT app, env, COUNT(*) * 2, COUNT(*) * 2 - 1
        FROM config_item WHERE {scope_filter} GROUP BY app, env
        """)


def receipt_cases(lookups):
    for layout in ("repeated", "distinct-numbers"):
        for size in SIZES:
            requests = [lookups[index % len(lookups)] for index in range(size)]
            if layout == "distinct-numbers":
                requests = [{**entry, "number": f"benchmark-distinct-{index:04}"} for index, entry in enumerate(requests)]
            yield layout, requests, EXPECTED * (size // len(EXPECTED))


def object_cases():
    same_scope = [{"number": f"pending-{index:04}", "request": {
        "app": "benchmark-many-keys", "env": "dev", "key": f"limit-{index:04}", "targetVersion": 1}}
        for index in range(max(SIZES))]
    separate_scopes = [{"number": f"pending-{index:04}", "request": {
        "app": f"benchmark-scope-{index:04}", "env": "dev", "key": "batch.limit", "targetVersion": 1}}
        for index in range(max(SIZES))]
    for layout, requests in (("distinct-keys", same_scope), ("distinct-scopes", separate_scopes)):
        for size in SIZES:
            yield layout, requests[:size], ["NO_RECEIPT"] * size


def check_object_reports(run, cases, uuid):
    for layout, requests, _ in cases:
        path = run / f"{layout}-{len(requests)}-report.json"
        reports = json.loads(path.read_bytes())["reports"]
        revision = 2000 if layout == "distinct-keys" else 2
        assert reports == [
            {"database": "config_center_it", "serverUuid": uuid, **entry["request"], "number": entry["number"],
             "status": "NO_RECEIPT", "receipt": None, "current": {"version": 2}, "target": {"version": 1},
             "namespaceRevision": revision, "currentMatchesTarget": False}
            for entry in requests
        ], path


def select_count(sql):
    (name, value), = sql.select(STATEMENT)
    assert name == "Com_select"
    return int(value)


def measure(java, jar, directory, env, port, path, sql, observer_cost, expected_statuses):
    command = [str(java), "-Dloader.main=com.example.configcenter.receipt.RollbackRecoveryCheck",
               "-cp", str(jar), "org.springframework.boot.loader.launch.PropertiesLauncher",
               "--batch", str(port), "config_center_it", str(path)]
    before = select_count(sql)
    start = time.perf_counter()
    completed = subprocess.run(command, cwd=directory, env=env, capture_output=True, timeout=60)
    elapsed = time.perf_counter() - start
    selects = select_count(sql) - before - observer_cost
    assert completed.returncode == 2, completed.stderr.decode("utf-8", errors="replace")
    payload = json.loads(completed.stdout)
    assert [report["status"] for report in payload["reports"]] == expected_statuses
    matched = expected_statuses.count("MATCHING_RECEIPT")
    assert (payload["total"], payload["matched"], payload["needsReview"]) == (
        len(expected_statuses), matched, len(expected_statuses) - matched)
    return completed.stdout, {"seconds": elapsed, "selects": selects}


def compare(run, sql, reader, port, cases, jars):
    java = resolve_java()
    credentials = {**reader, "CONFIG_CENTER_READONLY_USER": reader["CONFIG_CENTER_DB_USERNAME"],
                   "CONFIG_CENTER_READONLY_PASSWORD": reader["CONFIG_CENTER_DB_PASSWORD"]}
    idle = [select_count(sql) for _ in range(4)]
    offsets = {later - earlier for earlier, later in zip(idle, idle[1:])}
    assert len(offsets) == 1, idle
    observer_cost = offsets.pop()
    print(f"Counter observer overhead: {observer_cost} SELECT(s) per observation.", flush=True)
    warmup = run / "warmup-input.json"
    _, warmup_requests, warmup_statuses = cases[1]
    write_json(warmup, warmup_requests)
    for jar in jars.values():
        measure(java, jar, run, credentials, port, warmup, sql, observer_cost, warmup_statuses)
    results = []
    for layout, requests, expected in cases:
        size = len(requests)
        path = run / f"{layout}-{size}-input.json"
        write_json(path, requests)
        samples = {label: [] for label in jars}
        baseline = None
        for attempt in range(REPEATS):
            order = list(jars)
            if attempt % 2:
                order.reverse()
            for label in order:
                body, metrics = measure(java, jars[label], run, credentials, port, path, sql, observer_cost, expected)
                if baseline is None:
                    baseline = body
                    (run / f"{layout}-{size}-report.json").write_bytes(body)
                assert body == baseline, (layout, size, label, "report changed")
                samples[label].append(metrics)
        for label, readings in samples.items():
            counts = {sample["selects"] for sample in readings}
            assert len(counts) == 1, readings
            row = {"layout": layout, "size": size, "jar": label, "selects": counts.pop(),
                   "medianSeconds": median(sample["seconds"] for sample in readings), "samples": readings}
            results.append(row)
            print(f"{layout:16} {size:4} {label:9} SELECTs={row['selects']:4} median={row['medianSeconds']:.3f}s",
                  flush=True)
    return {"observerSelects": observer_cost, "measurements": results}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--checkpoint", type=Path, required=True, help="output directory from config_rollback_restore.py")
    parser.add_argument("--before", type=Path, required=True, help="packaged baseline server JAR")
    parser.add_argument("--after", type=Path, help="packaged candidate server JAR")
    parser.add_argument("--distinct-objects", action="store_true", help="measure distinct keys and distinct scopes")
    args = parser.parse_args()
    if not __debug__:
        parser.error("Run with Python assertions enabled.")
    jars = {"baseline": args.before.resolve(strict=True)}
    if args.after is not None:
        jars["candidate"] = args.after.resolve(strict=True)
    dump, lookups = fixture(args.checkpoint)
    plan = "Config-Plan105" if args.distinct_objects else "Config-Plan104"
    parent = ROOT / "docs/delete" / plan
    parent.mkdir(parents=True, exist_ok=True)
    run = Path(tempfile.mkdtemp(prefix="batch-benchmark-", dir=parent))
    print(f"Evidence: {run}", flush=True)
    database = run / "db"
    with private_mysql(database) as (sql, environment, reader):
        identity = instance_identity(sql, environment, database)
        assert sql.select("SHOW TABLES") == []
        restore(sql, dump)
        sql.select("REVOKE INSERT, UPDATE ON config_center_it.* FROM 'it_limited'@'127.0.0.1'")
        try:
            if args.distinct_objects:
                seed_distinct_objects(sql)
                cases = list(object_cases())
            else:
                seed_distinct_receipts(sql, lookups)
                cases = list(receipt_cases(lookups))
        except subprocess.CalledProcessError as error:
            raise RuntimeError(f"Could not seed benchmark data: {error.stderr.strip()}") from None
        before = stored_rows(sql)
        metrics = compare(run, sql, reader, identity["port"], cases, jars)
        if args.distinct_objects:
            check_object_reports(run, cases, identity["server_uuid"])
        assert stored_rows(sql) == before
    with socket.socket() as connection:
        connection.settimeout(0.4)
        assert connection.connect_ex(("127.0.0.1", identity["port"])) != 0, "Benchmark MySQL did not stop"
    metrics["mysql"] = identity
    metrics["jars"] = {key: hashlib.sha256(jar.read_bytes()).hexdigest() for key, jar in jars.items()}
    write_json(run / "measurements.json", metrics)
    print("PASS: exact reports and all six business/receipt tables agreed.", flush=True)


if __name__ == "__main__":
    main()
