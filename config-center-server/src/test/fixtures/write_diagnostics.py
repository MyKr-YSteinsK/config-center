"""Rehearse rejected and interrupted writes against one packaged configuration service."""

import argparse
from contextlib import nullcontext
import hashlib
import json
import os
from pathlib import Path
import secrets
import socket
import tempfile

from identity_upgrade import private_mysql, versions
from write_outcome import CONFIGS, ENV, JAR, ROOT, TRACE, Exercise, MysqlReadback, drop, request, server
from write_receipt_restore import ci_identity, instance_identity, write_json


APP = "write-diagnostics"
NAME = "batch-limit"
BEFORE_DELIVERY = "diagnostics-before-delivery"
AFTER_SAVE = "diagnostics-after-save"
VALUES = ("10", "15", "20", "25", "30")
FORBIDDEN = "API Key 无权限，当前 app/env 不允许写入"
NUMBER_CONFLICT = "请求编号已用于不同的写入"


def read_receipts(sql):
    rows = sql.select("SELECT app,env,CONVERT(request_key USING ascii),operation,HEX(intent_digest),result_json "
                      "FROM write_receipt ORDER BY request_key")
    receipts = {}
    for app, env, number, operation, digest, data in rows:
        assert (app, env, operation) == (APP, ENV, "CONFIG_UPSERT"), (app, env, operation)
        receipts[number] = {"digest": digest, "data": json.loads(data)}
    return receipts


def exercise(port, key, other_key, sql):
    writer = Exercise(port, APP, key, sql)
    writes, snapshots, saved_receipts = {}, {}, {}

    def payload(value, reason, *, expected=None):
        return writer.submission(NAME, value, reason, expected)

    def headers(stage, *, number=None, api_key=key):
        result = {**writer.headers(f"write-diagnostics-{stage}"), "X-API-Key": api_key}
        if number is not None:
            result["Idempotency-Key"] = number
        return result

    def record(stage, sent, reply, *, status=200, code=0, replayed=None, message=None, disconnected=False):
        event = {"trace": sent[TRACE], "number": sent.get("Idempotency-Key"),
                 "caller": "RemoteDisconnected" if disconnected else "HTTP response"}
        if reply is None:
            assert disconnected, stage
            event["upstream"] = None
        else:
            data = reply.expect(status, code)
            assert reply.trace == sent[TRACE] and reply.replayed == replayed, (stage, reply)
            if message is not None:
                assert reply.body["message"] == message and data is None, (stage, reply)
            event["upstream"] = {"status": reply.status, "body": reply.body, "replayed": reply.replayed}
        writes[stage] = event
        print(f"{stage} caller={event['caller']}, trace={event['trace']}, "
              f"serverHTTP={status if reply else '-'}, replayed={replayed}", flush=True)
        return reply

    def send(stage, body, sent, **expected):
        return record(stage, sent, request(port, "POST", CONFIGS, body, sent), **expected)

    def snapshot(stage, version):
        observed = writer.readback_state(NAME, stage)
        current, history, revision = observed["current"], observed["history"], observed["revision"]
        expected = list(enumerate(VALUES[:version], start=1))[::-1]
        assert current == expected[0] and [entry[:2] for entry in history] == expected, (stage, current, history)
        assert revision == version, (stage, revision)
        if sql is not None:
            receipts = read_receipts(sql)
            assert {number: value["data"] for number, value in receipts.items()} == saved_receipts, (stage, receipts)
            observed["sql_receipts"] = receipts
        snapshots[stage] = observed
        return observed

    send("seed", payload("10", "Create the first limit"), headers("seed"))
    initial = snapshot("initial", 1)

    proposed = "diagnostics-proposed"
    stale = payload("20", "Raise the limit", expected=1)
    send("wrong-scope", stale, headers("wrong-scope", number=proposed, api_key=other_key),
         status=403, code=4031, message=FORBIDDEN)
    assert snapshot("after-wrong-scope", 1) == initial

    send("other-update", payload("15", "Another writer adjusts the limit", expected=1), headers("other-update"))
    before_conflict = snapshot("other-update", 2)
    send("stale-version", stale, headers("stale-version", number=proposed),
         status=409, code=4091, message="版本冲突：当前 version=2, expectedVersion=1")
    assert snapshot("after-stale-version", 2) == before_conflict

    pending = payload("20", "Raise the limit after reading v2", expected=2)
    missing = headers("not-delivered", number=BEFORE_DELIVERY)
    record("not-delivered", missing, drop(port, pending, missing, forward=False), disconnected=True)
    assert snapshot("after-not-delivered", 2) == before_conflict

    first = send("retry-not-delivered", pending, headers("retry-not-delivered", number=BEFORE_DELIVERY), replayed="false")
    saved_receipts[BEFORE_DELIVERY] = first.body["data"]
    assert (saved_receipts[BEFORE_DELIVERY]["version"], saved_receipts[BEFORE_DELIVERY]["value"]) == (3, "20")
    snapshot("after-retry-not-delivered", 3)

    committed = payload("25", "Raise the limit again", expected=3)
    original = headers("lost-reply", number=AFTER_SAVE)
    saved = drop(port, committed, original, forward=True)
    record("lost-reply", original, saved, replayed="false", disconnected=True)
    saved_receipts[AFTER_SAVE] = saved.body["data"]
    assert (saved_receipts[AFTER_SAVE]["version"], saved_receipts[AFTER_SAVE]["value"]) == (4, "25")
    snapshot("after-lost-reply", 4)

    send("later-update", payload("30", "Set the current limit", expected=4), headers("later-update"))
    current = snapshot("later-update", 5)
    replay = send("replay", committed, headers("replay", number=AFTER_SAVE), replayed="true")
    assert replay.body["data"] == saved_receipts[AFTER_SAVE]
    assert snapshot("after-replay", 5) == current

    changed = payload("40", "Try a different update with the old number", expected=5)
    send("changed-intent", changed, headers("changed-intent", number=AFTER_SAVE),
         status=409, code=4091, message=NUMBER_CONFLICT)
    assert snapshot("after-changed-intent", 5) == current

    send("unapproved-replay", committed, headers("unapproved-replay", number=AFTER_SAVE, api_key=other_key),
         status=403, code=4031, message=FORBIDDEN)
    assert snapshot("after-unapproved-replay", 5) == current
    requests = {
        "not-delivered": {"method": "POST", "path": CONFIGS,
                          "number": BEFORE_DELIVERY, "body": json.loads(pending)},
        "lost-reply": {"method": "POST", "path": CONFIGS,
                       "number": AFTER_SAVE, "body": json.loads(committed)},
    }
    return {"requests": requests, "writes": writes, "snapshots": snapshots}


def write_demo_evidence(run, result, digest, identity, *, ci_commit=None):
    evidence = run / "demo-evidence"
    evidence.mkdir()
    write_json(evidence / "requests.json", result["requests"])
    stages = ("not-delivered", "retry-not-delivered", "lost-reply", "later-update", "replay")
    write_json(evidence / "http.json", {stage: result["writes"][stage] for stage in stages})
    database = {}
    for label, stage in (
            ("before-not-delivered", "other-update"),
            ("after-not-delivered", "after-not-delivered"),
            ("after-first-save", "after-retry-not-delivered"),
            ("after-lost-reply", "after-lost-reply"),
            ("before-replay", "later-update"),
            ("after-replay", "after-replay")):
        snapshot = result["snapshots"][stage]
        rows = snapshot["sql"]
        ((version, value),) = rows["current"]
        ((revision,),) = rows["revision"]
        database[label] = {
            "config_item": {"version": int(version), "value": value},
            "config_item_history": [
                {"version": int(version), "value": value, "action": action, "reason": reason}
                for version, value, action, _, reason in rows["history"]],
            "config_namespace_revision": int(revision),
            "write_receipt": snapshot["sql_receipts"],
        }
    write_json(evidence / "mysql.json", database)
    build = {"serverJarSha256": digest, "mysqlVersion": identity["version"], "flyway": identity["migrations"]}
    if ci_commit is not None:
        build["sourceCommit"] = ci_commit
    write_json(evidence / "build.json", build)
    (evidence / "README.md").write_text(
        "# 保存成功但没收到回复\n\n"
        "用文本编辑器打开这次隔离 MySQL 演练的合成数据。\n\n"
        "1. 打开 `requests.json` 看两次断线各用的请求编号和内容。两次重试都保留对应的编号和原内容。\n"
        "2. 打开 `http.json`。两次断线时调用方都没收到回复。第一个请求没有送达服务，重发才保存第 3 版。"
        "第二个请求已经保存第 4 版，故障代理拿到的 HTTP 200 没有送到调用方。\n"
        "3. 一笔新的保存把当前配置升为第 5 版。用第二个请求的原编号重试，`replayed` 为 `true`，取回第 4 版原结果。\n"
        "4. 打开 `mysql.json`，比较 `before-replay` 和 `after-replay`。"
        "当前值仍是第 5 版的 30，五条历史、订阅进度和两条回执都相同。\n"
        "5. `build.json` 记录服务端 JAR 的 SHA-256、MySQL 版本和迁移。CI 演练也记录检出的提交。\n",
        encoding="utf-8")
    return evidence


def check_server_log(log, writes):
    lines = log.read_text(encoding="utf-8", errors="replace").splitlines()
    for stage, event in writes.items():
        matching = [line for line in lines if f"traceId={event['trace']} " in line]
        if event["upstream"] is None:
            assert not matching, stage
        else:
            status = event["upstream"]["status"]
            completed = [line for line in matching if f"Completed {status} " in line]
            assert len(completed) == 1, (stage, matching)
    assert sum("Config upsert(" in line for line in lines) == len(VALUES)


def assert_closed(port):
    with socket.socket() as probe:
        probe.settimeout(1)
        assert probe.connect_ex(("127.0.0.1", port)) != 0, port


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    databases = parser.add_mutually_exclusive_group()
    databases.add_argument("--mysql", action="store_true", help="start a private native MySQL instance instead of H2")
    databases.add_argument("--ci-mysql", action="store_true", help="use the dedicated MySQL service in GitHub Actions")
    args = parser.parse_args()
    if not __debug__:
        parser.error("Run with Python assertions enabled.")
    if not JAR.is_file():
        parser.error("Build the server JAR with the Maven Wrapper first.")
    if args.ci_mysql and (os.environ.get("GITHUB_ACTIONS") != "true"
                          or os.environ.get("GITHUB_JOB") != "mysql-write-reply"
                          or os.environ.get("CONFIG_CENTER_DB_USERNAME") != "config_center_it"):
        parser.error("Use --ci-mysql only with the dedicated CI job and MySQL account.")
    profile = "mysql" if args.mysql or args.ci_mysql else "local"
    parent = ROOT / ("target" if args.ci_mysql else "docs/delete/Config-Plan120")
    parent.mkdir(parents=True, exist_ok=True)
    run = Path(tempfile.mkdtemp(prefix=f"write-diagnostics-{profile}-", dir=parent))
    print(f"Evidence: {run}", flush=True)
    with JAR.open("rb") as artifact:
        digest = hashlib.file_digest(artifact, "sha256").hexdigest()
    print(f"Server JAR SHA-256: {digest}", flush=True)

    excluded = ("SPRING_", "SERVER_", "SECURITY_", "LOGGING_", "MANAGEMENT_", "RATE_LIMIT_", "CONFIG_WATCH_",
                "CONFIG_CENTER_", "JDK_JAVA_OPTIONS", "_JAVA_OPTIONS", "JAVA_TOOL_OPTIONS")
    isolated = {name: value for name, value in os.environ.items() if not name.upper().startswith(excluded)}
    key, other_key = secrets.token_hex(16), secrets.token_hex(16)
    options = ("--spring.config.location=classpath:/",
               "--logging.level.org.springframework.web.servlet.DispatcherServlet=DEBUG",
               f"--security.api-keys[1].key={other_key}", f"--security.api-keys[1].app={APP}",
               "--security.api-keys[1].env=qa")
    if args.ci_mysql:
        database = nullcontext((MysqlReadback(os.environ), os.environ, None))
    elif args.mysql:
        database = private_mysql(run / "mysql")
    else:
        database = nullcontext((None, {}, None))
    identity = None
    with database as (sql, env, _):
        if sql is not None:
            identity = ci_identity(sql, env) if args.ci_mysql else instance_identity(sql, env, run / "mysql")
            assert sql.select("SHOW TABLES") == [], identity
            names = ("CONFIG_CENTER_DB_URL", "CONFIG_CENTER_DB_USERNAME",
                     "CONFIG_CENTER_DB_PASSWORD", "CONFIG_CENTER_API_KEY")
            isolated.update({name: env[name] for name in names})
        with server(profile, APP, key, run, isolated, options=options) as port:
            result = exercise(port, key, other_key, sql)
            if sql is not None:
                migration_rows = versions(sql)
                assert [(row[0], row[2]) for row in migration_rows] == [(str(i), "1") for i in range(1, 6)]
                identity["migrations"] = [row[0] for row in migration_rows]
        assert_closed(port)
    if args.mysql:
        assert_closed(identity["port"])
    check_server_log(run / "server.log", result["writes"])
    write_json(run / "report.json", {"profile": profile, "server_sha256": digest,
                                     "http_port": port, "database": identity, **result})
    if identity is not None:
        ci_commit = os.environ["GITHUB_SHA"] if args.ci_mysql else None
        print(f"Demo evidence: {write_demo_evidence(run, result, digest, identity, ci_commit=ci_commit)}", flush=True)
    print("PASS: current v5 and replayed v4 were verified; the five history rows stayed intact.", flush=True)


if __name__ == "__main__":
    main()
