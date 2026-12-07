"""Show versioned limits, a lost reply and gradual rollout with one packaged exporter."""
import argparse
import json
from pathlib import Path
import socket
import tempfile
import time
from urllib.parse import urlencode

from identity_upgrade import wait_until
from standalone_cli import (CLIENT_JAR, EXPORT_FLAG, FEATURES, SCOPE, client_command, demo_build_info, demo_server_port,
                            export_session, local_h2_process, missing_demo_jars, pending_waiters, post_scoped,
                            print_jar_hashes, read_config_state, resolve_demo_java, submit_export_batch,
                            verified_config_changes, wait_for_watch_progress, write_config)
from write_outcome import CONFIGS, JAR, ROOT, request
from write_receipt_restore import write_json


PILOT_USER = "qa+rollout"
REGULAR_USER = "user-20"
OUTSIDE_USER = "user-16"
BATCH_IDS = [f"record-{n:02d}" for n in (14, 14, 3, 12, 3, 7, 1, 1, 15, 4, 4, 7, 9, 14, 9)]
UNIQUE_IDS = [f"record-{n:02d}" for n in (14, 3, 12, 7, 1, 15, 4, 9)]


def exercise(port, run, java, env):
    scope_query = urlencode(SCOPE)
    assert request(port, "GET", f"{CONFIGS}?{scope_query}").expect() == []
    assert request(port, "GET", f"{FEATURES}?{scope_query}").expect() == []
    print(f"Empty H2 service on loopback port {port}. One exporter will use the same batch of 15 records.", flush=True)

    flag = {"name": EXPORT_FLAG, "allowlist": [PILOT_USER]}
    flag_reasons = ("Start with deduplication off", "Enable deduplication for the pilot",
                    "Open deduplication to half of the buckets", "Withdraw the rollout")
    off = post_scoped(port, FEATURES, **flag, enabled=False, rolloutPercentage=50, reason=flag_reasons[0]).expect()
    assert off["version"] == 1, off
    created = write_config(port, value="10")
    home = run / "client"
    home.mkdir()
    command = [*client_command(java, CLIENT_JAR, port, home=home), f"--demo.export.deduplicateFlag={EXPORT_FLAG}"]
    batches = [{"userId": user, "ids": BATCH_IDS} for user in (PILOT_USER, REGULAR_USER, OUTSIDE_USER)]
    results = []

    with export_session(command, run, env) as (child, events):
        print(f"Exporter PID {child.process.pid}", flush=True)

        def show_export(stage, batch, version, limit, expected_decision):
            user = batch["userId"]
            query = urlencode({**SCOPE, "name": EXPORT_FLAG, "userId": user})
            decision = request(port, "GET", f"{FEATURES}/evaluate?{query}").expect()
            assert (decision["name"], decision["userId"]) == (EXPORT_FLAG, user), decision
            assert (decision["enabled"], decision["bucket"]) == expected_decision, decision
            ids = UNIQUE_IDS if decision["enabled"] else BATCH_IDS
            details = {field: decision[field] for field in ("enabled", "bucket", "decision")}
            result = submit_export_batch(child, events, batch)
            assert result == {"version": version, "ids": ids[:limit], "deduplication": details}, (stage, result)
            print(f"{stage} ({user}): {len(result['ids'])} records, config v{result['version']}. "
                  f"{result['deduplication']['decision']}", flush=True)
            return {"userId": user, "evaluation": decision, "export": result}

        print("\nSave a limit, recover the lost reply, and roll back", flush=True)
        for stage, version, value in verified_config_changes(port, created):
            if stage in ("create", "update", "rollback"):
                progress = f"observedRevision={version}, confirmedCursor={version}, pendingSync=false"
                wait_for_watch_progress(child, events, "Watch round ", progress)
            show_export(stage, batches[0], version, int(value), (False, -1))

        configuration = read_config_state(port)
        print("\nCompare the same batch for three users", flush=True)

        def compare(stage, version, decisions):
            for batch, expected in zip(batches, decisions, strict=True):
                sample = show_export(stage, batch, 3, 10, expected)
                results.append({"flagVersion": version, **sample})
            assert read_config_state(port) == configuration, stage

        disabled = ((False, -1),) * len(batches)
        compare("Flag v1 off", off["version"], disabled)
        for version, percentage, regular in ((2, 0, (False, 49)), (3, 50, (True, 49))):
            saved = post_scoped(port, FEATURES, **flag, enabled=True, rolloutPercentage=percentage,
                                expectedVersion=version - 1, reason=flag_reasons[version - 1]).expect()
            assert saved["version"] == version, saved
            compare(f"Flag v{version} at {percentage}%", saved["version"], ((True, -1), regular, (False, 50)))

        reverted = post_scoped(port, FEATURES + "/rollback", name=EXPORT_FLAG, targetVersion=1,
                               reason=flag_reasons[-1]).expect()
        assert reverted["version"] == 4, reverted
        compare("Flag v4 rolled back", reverted["version"], disabled)
        (current_flag,) = request(port, "GET", f"{FEATURES}?{scope_query}").expect()
        assert {field: current_flag[field] for field in (*flag, "version", "enabled", "rolloutPercentage")} == {
            **flag, "version": 4, "enabled": False, "rolloutPercentage": 50}, current_flag
        history = request(port, "GET", f"{FEATURES}/history?{scope_query}&name={EXPORT_FLAG}").expect()
        assert [(row["version"], row["enabled"], row["rolloutPercentage"], row["action"]) for row in history] == [
            (4, False, 50, "ROLLBACK"), (3, True, 50, "UPSERT"), (2, True, 0, "UPSERT"), (1, False, 50, "UPSERT")], history
        assert all(row["allowlist"] == [PILOT_USER] for row in history), history
        assert [row["reason"] for row in history] == [f"rollback-to=1, {flag_reasons[-1]}", *reversed(flag_reasons[:3])]
    wait_until(lambda: pending_waiters(port) == 0, 8, "release of the exporter Watch")
    print("Final histories: configuration v3, v2, v1. Deduplication flag v4, v3, v2, v1.", flush=True)
    current, changes, watch = configuration
    return {
        "batches": batches,
        "results": results,
        "flag": {"current": current_flag, "history": history},
        "configuration": {"current": current, "history": changes, "watch": watch},
    }


def write_demo_evidence(run, report, jar_hashes):
    evidence = run / "demo-evidence"
    evidence.mkdir()
    for name, rows in (("input.jsonl", report["batches"]), ("rollout-results.jsonl", report["results"])):
        (evidence / name).write_text("".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows),
                                    encoding="utf-8")
    write_json(evidence / "flag-history.json", report["flag"])
    write_json(evidence / "config-history.json", report["configuration"])
    write_json(evidence / "build.json", demo_build_info(jar_hashes))
    (evidence / "README.md").write_text(
        "# 灰度去重与撤回\n\n"
        "用文本编辑器打开 `input.jsonl` 和 `rollout-results.jsonl`。"
        "同一批 15 条合成记录有 8 个不同 ID，三个用户每轮都提交这批记录。\n\n"
        "| 开关版本 | 名单用户 | 普通用户，桶 49 | 普通用户，桶 50 |\n"
        "| --- | ---: | ---: | ---: |\n"
        "| v1 关闭 | 10 | 10 | 10 |\n"
        "| v2 仅名单 | 8 | 10 | 10 |\n"
        "| v3 开放 50% | 8 | 8 | 10 |\n"
        "| v4 撤回 | 10 | 10 | 10 |\n\n"
        "每条结果的 `evaluation` 来自独立的 HTTP 评估，`export` 是 Java 客户端实际输出。"
        "50% 开放桶 0 到 49，所以两个普通用户的结果不同。\n\n"
        "`flag-history.json` 记录开关的四个版本，包括最后一次撤回。"
        "`config-history.json` 记录这四轮导出均使用第 3 版配置，每批上限都是 10，订阅进度也保持在 3。"
        "`build.json` 记录两个 JAR 的指纹，CI 运行时还记录源码提交。\n",
        encoding="utf-8")
    return evidence


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.parse_args()
    if not __debug__:
        parser.error("Run with Python assertions enabled.")
    if error := missing_demo_jars(JAR, CLIENT_JAR):
        parser.exit(2, error + "\n")

    started = time.monotonic()
    java = resolve_demo_java()
    target = ROOT / "target"
    target.mkdir(exist_ok=True)
    run = Path(tempfile.mkdtemp(prefix="interview-demo-", dir=target))
    print(f"Logs: {run}", flush=True)
    jar_hashes = print_jar_hashes(CLIENT_JAR)
    server, env = local_h2_process(java, run)
    with demo_server_port(server) as port:
        report = exercise(port, run, java, env)
    with socket.socket() as connection:
        connection.settimeout(1)
        assert connection.connect_ex(("127.0.0.1", port)) != 0, "The fixture service port is still listening"
    print(f"Demo evidence: {write_demo_evidence(run, report, jar_hashes)}", flush=True)
    print(f"PASS: one isolated H2 service and one exporter completed the walkthrough in "
          f"{time.monotonic() - started:.1f}s. The demonstration processes have stopped.", flush=True)


if __name__ == "__main__":
    main()
