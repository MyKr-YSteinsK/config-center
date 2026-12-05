"""Restore a V5 receipt into another private native MySQL and replay it through the packaged server."""
import argparse
from contextlib import closing, contextmanager
import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
from urllib.parse import urlsplit

from identity_upgrade import Jars, backup, get, private_mysql, restore, structure, versions
from write_chain_comparison import KEY, REPLAYED, data_bytes, stored_rows, version_rows
from write_outcome import CONFIGS, JAR, ROOT, TRACE


SCOPE = ("Plan13-restore", "dev")
NAME = "recovery-key"
NUMBER = "plan13-original-v2"
VALUES = ("seed-v1", "numbered-v2", "overwrite-v3")
COUNTS = {
    "config_item": 1, "config_item_history": 3, "config_namespace_revision": 1,
    "feature_flag": 0, "feature_flag_history": 0, "write_receipt": 1,
}


def write_json(path, data):
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def instance_identity(sql, env, directory):
    (uuid, port, data, bind_address, catalog, account, version), = sql.select(
        "SELECT @@server_uuid, @@port, @@datadir, @@bind_address, DATABASE(), CURRENT_USER(), VERSION()")
    endpoint = urlsplit(env["CONFIG_CENTER_DB_URL"].removeprefix("jdbc:"))
    identity = {
        "server_uuid": uuid, "port": int(port), "data_directory": Path(data).resolve().as_posix(),
        "bind_address": bind_address, "catalog": catalog, "account": account, "version": version,
    }
    if (identity["port"] != endpoint.port or bind_address != "127.0.0.1" or catalog != "config_center_it"
            or account != "it_app@127.0.0.1" or Path(data).resolve() != (directory / "data").resolve()):
        raise RuntimeError("Independent SQL did not reach the fixture-owned database")
    return identity


def ci_restore_environments(parser):
    source = os.environ
    if source.get("GITHUB_ACTIONS") != "true" or source.get("CONFIG_CENTER_DB_USERNAME") != "config_center_it":
        parser.error("Use --ci-mysql only in the workflow with its dedicated source and restore services.")
    port = int(source["CONFIG_CENTER_RESTORE_PORT"])
    url = urlsplit(source["CONFIG_CENTER_DB_URL"].removeprefix("jdbc:"))
    target = {**source,
              "CONFIG_CENTER_DB_URL": f"jdbc:mysql://127.0.0.1:{port}/config_center_it?{url.query}",
              "CONFIG_CENTER_DB_USERNAME": "config_center_restore_it",
              "CONFIG_CENTER_DB_PASSWORD": source["CONFIG_CENTER_RESTORE_PASSWORD"]}
    return source, target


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


def recovery_report(run, stage, java, environment, port, number, body, expected_status):
    path = run / f"{stage}-request.json"
    write_json(path, body)
    report = run_recovery_check(run, stage, java, environment, [str(port), "config_center_it", number, str(path)],
                                0 if expected_status == "MATCHING_RECEIPT" else 2)
    assert report["status"] == expected_status, (stage, report)
    return report


def run_recovery_check(run, stage, java, environment, arguments, expected_exit):
    command = [str(java), "-Dloader.main=com.example.configcenter.receipt.RollbackRecoveryCheck",
               "-cp", str(JAR), "org.springframework.boot.loader.launch.PropertiesLauncher", *arguments]
    env = {**environment, "CONFIG_CENTER_READONLY_USER": environment["CONFIG_CENTER_DB_USERNAME"],
           "CONFIG_CENTER_READONLY_PASSWORD": environment["CONFIG_CENTER_DB_PASSWORD"]}
    checked = subprocess.run(command, cwd=run, env=env, capture_output=True, encoding="utf-8", timeout=30)
    (run / f"{stage}.log").write_text(checked.stderr, encoding="utf-8")
    assert checked.returncode == expected_exit, (stage, checked.returncode)
    report = json.loads(checked.stdout)
    write_json(run / f"{stage}.json", report)
    return report


@contextmanager
def launch(jars, jar, env, identity, name):
    overrides = ("SPRING_", "SERVER_", "SECURITY_", "LOGGING_", "RATE_LIMIT_", "MANAGEMENT_",
                 "CONFIG_WATCH_", "JDK_JAVA_OPTIONS", "_JAVA_OPTIONS")
    env = {key: value for key, value in env.items() if not key.upper().startswith(overrides)}
    with jars.launch(jar, env, name, ("--spring.config.location=classpath:/",)) as child:
        port = child.wait_for_port(80)
        log = child.log.read_text(encoding="utf-8", errors="replace")
        jdbc = f"Database: jdbc:mysql://127.0.0.1:{identity['port']}/config_center_it?"
        assert jdbc in log and "Initialized JPA EntityManagerFactory" in log, name
        if name == "restored-server":
            assert "Successfully validated 5 migrations" in log and "No migration necessary" in log, name
        identity["jvm_pid"] = child.process.pid
        identity["http_port"] = port
        yield port
    assert child.process.poll() is not None, name
    print(f"{name}: JVM PID {identity['jvm_pid']} exited", flush=True)


def numbered_post(port, payload, headers, trace, expected_replayed, output):
    with closing(http.client.HTTPConnection("127.0.0.1", port, timeout=12)) as connection:
        connection.request("POST", CONFIGS, payload, {**headers, TRACE: trace})
        response = connection.getresponse()
        raw = response.read()
        header_trace = response.getheader(TRACE)
        replayed = response.getheader(REPLAYED)
        status = response.status
    output.write_bytes(raw)
    body = json.loads(raw)
    assert (status, body["code"], replayed) == (200, 0, expected_replayed), (output, status, body, replayed)
    assert header_trace == body["traceId"] == trace, (output, header_trace, body)
    assert_config(body["data"], 2)
    print(f"{output.stem}: HTTP {status}, replayed={replayed}, version=2, trace={trace}", flush=True)
    return body["data"], data_bytes(raw.decode("utf-8"))


def assert_config(data, version):
    assert (data["app"], data["env"], data["key"], data["version"], data["value"]) == (
        *SCOPE, NAME, version, VALUES[version - 1]), data


def snapshot(sql, output, phase):
    tables = stored_rows(sql)
    assert {row[0] for row in sql.select("SHOW TABLES")} == {*COUNTS, "flyway_schema_history"}, phase
    state = {"tables": tables, "flyway": version_rows(sql), "columns_and_indexes": structure(sql)}
    write_json(output / f"{phase}.json", state)
    return state


def check_source(state, original):
    tables = state["tables"]
    assert {name: len(rows) for name, rows in tables.items()} == COUNTS, "A backup-point row counts"
    current, = tables["config_item"]
    assert (current["app"], current["env"], current["config_key"], current["version"], current["config_value"]) == (
        *SCOPE, NAME, "3", VALUES[2]), "A current row"
    history = [(row["owner_id"], row["app"], row["env"], row["config_key"], row["version"],
                row["config_value"], row["action"]) for row in tables["config_item_history"]]
    assert history == [(current["id"], *SCOPE, NAME, str(version), value, "UPSERT")
                       for version, value in enumerate(VALUES, 1)], "A history ownership or rows"
    revision, = tables["config_namespace_revision"]
    assert (revision["app"], revision["env"], revision["revision"]) == (*SCOPE, "3"), "A revision"
    receipt, = tables["write_receipt"]
    assert (receipt["app"], receipt["env"], receipt["request_key"], receipt["operation"],
            receipt["intent_version"], receipt["snapshot_version"]) == (
        *SCOPE, NUMBER.encode("ascii").hex().upper(), "CONFIG_UPSERT", "1", "1"), "A receipt identity"
    assert re.fullmatch(r"[0-9a-f]{64}", receipt["intent_digest"]), "A receipt digest"
    assert json.loads(receipt["result_json"]) == original, "A receipt snapshot"


def exercise(output, jar):
    jars = Jars(jar, output, (SCOPE,))
    payload = json.dumps(dict(app=SCOPE[0], env=SCOPE[1], key=NAME, value=VALUES[1])).encode("utf-8")
    headers = {"Content-Type": "application/json", "X-API-Key": jars.keys[SCOPE], KEY: NUMBER}
    source_dir, target_dir = output / "source-mysql", output / "target-mysql"
    dump = output / "v5-with-receipt.sql"

    with private_mysql(source_dir) as (source, source_env, _):
        source_identity = instance_identity(source, source_env, source_dir)
        assert source.select("SHOW TABLES") == [], "A was not empty"
        print("A: write v1, numbered v2 and unnumbered v3", flush=True)
        with launch(jars, jar, source_env, source_identity, "source-server") as port:
            assert [(v, ok) for v, _, ok in versions(source)] == [(str(i), "1") for i in range(1, 6)]
            assert_config(jars.post(port, CONFIGS, SCOPE, key=NAME, value=VALUES[0]).expect(), 1)
            original, original_bytes = numbered_post(
                port, payload, headers, "plan13-first", "false", output / "first-response.json")
            assert_config(jars.post(port, CONFIGS, SCOPE, key=NAME, value=VALUES[2]).expect(), 3)

        print("A: verify committed SQL and take one complete V5 backup", flush=True)
        backed_up = snapshot(source, output, "source-backup-point")
        check_source(backed_up, original)
        backup(source, dump)
        dump_sha = hashlib.sha256(dump.read_bytes()).hexdigest()
        print(f"Backup: {dump.stat().st_size} bytes, SHA-256 {dump_sha}", flush=True)

        with private_mysql(target_dir) as (target, target_env, _):
            target_identity = instance_identity(target, target_env, target_dir)
            for field in ("server_uuid", "port", "data_directory"):
                assert target_identity[field] != source_identity[field], f"A and B share {field}"
            assert source_env["CONFIG_CENTER_DB_PASSWORD"] != target_env["CONFIG_CENTER_DB_PASSWORD"]
            write_json(output / "instances-before-restore.json", {"A": source_identity, "B": target_identity})
            assert target.select("SHOW TABLES") == [], "B was not empty"
            assert hashlib.sha256(dump.read_bytes()).hexdigest() == dump_sha, "Backup changed before restore"
            print("B: restore the same backup into a distinct empty MySQL", flush=True)
            restore(target, dump)
            assert snapshot(target, output, "target-restored") == backed_up, "B restore differs from A backup point"

            print("B: start the same JAR and verify startup against its restored schema", flush=True)
            with launch(jars, jar, target_env, target_identity, "restored-server") as port:
                before = snapshot(target, output, "target-before-replay")
                assert before == backed_up, "B changed during startup"
                print("B: replay original request and read current value independently", flush=True)
                _, replayed_bytes = numbered_post(
                    port, payload, headers, "plan13-replay", "true", output / "replay-response.json")
                assert replayed_bytes == original_bytes, "B replay did not return byte-identical original data"
                current = get(port, CONFIGS + "/" + NAME, SCOPE).expect()
                assert_config(current, 3)
                write_json(output / "current-get-data.json", current)
                assert snapshot(target, output, "target-after-replay") == before, "B changed during replay/readback"
                print("B: current GET v3, six tables and Flyway metadata unchanged", flush=True)

    return {
        "instances": {"A": source_identity, "B": target_identity},
        "backup_sha256": dump_sha, "backup_bytes": dump.stat().st_size, "row_counts": COUNTS,
        "v2_data_sha256": hashlib.sha256(original_bytes).hexdigest(),
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--jar", type=Path, default=JAR, help="server JAR for both instances")
    args = parser.parse_args()
    if not __debug__:
        parser.error("Enable Python assertions for this rehearsal.")
    if not args.jar.is_file():
        parser.error("Build the packaged server with Maven Wrapper first.")
    for executable in ("mysqld", "mysql", "mysqladmin", "mysqldump"):
        if shutil.which(executable) is None:
            parser.error(f"Put {executable} on PATH.")
    qa = ROOT / "docs/delete/Config-Plan13"
    qa.mkdir(parents=True, exist_ok=True)
    output = Path(tempfile.mkdtemp(prefix="receipt-restore-", dir=qa))
    jar = output / "server.jar"
    shutil.copyfile(args.jar, jar)
    fingerprint = hashlib.sha256(jar.read_bytes()).hexdigest()
    head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    print(f"Evidence: {output}\nCheckout HEAD: {head}\nBoth JARs SHA-256: {fingerprint}", flush=True)
    proof = exercise(output, jar)
    assert hashlib.sha256(jar.read_bytes()).hexdigest() == fingerprint, "Server artifact changed"
    write_json(output / "summary.json", {"checkout_head": head, "jar_sha256": fingerprint, **proof})


if __name__ == "__main__":
    main()
