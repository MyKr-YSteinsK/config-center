"""Rehearse missing configuration, malformed input and interrupted JSONL exports."""

import hashlib
import json
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
from urllib.parse import parse_qs, urlencode, urlsplit

from identity_upgrade import wait_until
from standalone_cli import (
    CACHE_FILE, CLIENT_JAR, CONFIG_KEY, EXPORT_FLAG, FEATURES, SCOPE, FixtureReadProxy,
    cached_etag, check_state, client_command, copy_client_jar, export_scope_summary, local_h2_process, pending_waiters,
    demo_build_info, demo_server_port, missing_demo_jars, post_scoped, print_jar_hashes, read_proxy, resolve_demo_java,
    write_config,
)
from write_outcome import CONFIGS, JAR, ROOT, request
from write_receipt_restore import write_json


WRAPPER = ROOT / "config-center-client/scripts/export_jsonl.py"
EVALUATE = FEATURES + "/evaluate"
WATCH = CONFIGS + "/watch"
USERS = ("retry-first", "retry-second", "retry-third")
IDS = (["中文", "b", "a"], ["é", "tail", "next"], ["最后", "end", "finish"])


def captured_results(log):
    prefix = "Export result "
    return [json.loads(line.removeprefix(prefix)) for line in log.splitlines() if line.startswith(prefix)]


def run_export(args, run, env, stage, exit_code, *, batches="3 succeeded, 0 returned errors, 3 total."):
    diagnostics = run / "export.log"
    previous_log = diagnostics.read_bytes() if diagnostics.exists() else b""
    process = subprocess.run(args, cwd=run, env={**env, "PYTHONIOENCODING": "utf-8"},
                             capture_output=True, timeout=55, check=False)
    console = run / f"{stage}-console.log"
    console.write_bytes(process.stderr)
    assert process.returncode == exit_code and not process.stdout, (stage, process, diagnostics)
    appended = diagnostics.read_bytes()
    assert appended.startswith(previous_log), (stage, diagnostics)
    log = appended[len(previous_log):].decode("utf-8")
    output = run / "output/results.jsonl"
    if exit_code:
        failure = f"Exporter exited with status {exit_code}."
        assert failure in log and failure.encode() in process.stderr, (stage, diagnostics, console)
        summary = f"Export summary: File delivery failed for {output}."
    else:
        assert not captured_results(log), (stage, diagnostics)
        summary = f"Export summary: Published {output}. Batch results: {batches}"
    summary += export_scope_summary()
    assert process.stderr.decode("utf-8").splitlines()[-1:] == [summary], (stage, console)
    assert log.splitlines()[-1:] == [summary], (stage, diagnostics)
    print(f"{stage}: exit {exit_code}. {summary}", flush=True)
    return log, process.returncode


def exercise(java, jar, run, env, port):
    source, output = run / "input.jsonl", run / "output/results.jsonl"
    output.parent.mkdir()
    input_bytes = "".join(json.dumps({"userId": user, "ids": [ids[0], *ids]}, ensure_ascii=False) + "\n"
                          for user, ids in zip(USERS, IDS, strict=True)).encode("utf-8")
    source.write_bytes(input_bytes)
    wrapper = [sys.executable, "-B", str(WRAPPER), "--input", str(source), "--output", str(output),
               "--log", str(run / "export.log"), "--"]
    settings = [f"--demo.export.key={CONFIG_KEY}", f"--demo.export.deduplicateFlag={EXPORT_FLAG}",
                "--demo.watch.timeoutSeconds=2", "--demo.watch.recoveryTimeoutSeconds=3",
                "--demo.watch.recoveryRetryIntervalMs=250", "--demo.http.readTimeoutMs=25000"]
    decision = {"enabled": True, "bucket": -1, "decision": "allowlist 命中"}
    old_results = [{"version": 1, "ids": ids[:2], "deduplication": decision} for ids in IDS]
    current_results = [{"version": 2, "ids": ids, "deduplication": decision} for ids in IDS]

    list_route = CONFIGS + "?" + urlencode(SCOPE)
    assert request(port, "GET", list_route).expect() == []
    assert post_scoped(port, FEATURES, name=EXPORT_FLAG, enabled=True, rolloutPercentage=0,
                       allowlist=list(USERS)).expect()["version"] == 1
    history_route = FEATURES + "/history?" + urlencode({**SCOPE, "name": EXPORT_FLAG})
    flags = request(port, "GET", history_route).expect()
    old_home = run / "previous-client"
    old_home.mkdir()
    local_args = [*wrapper, *client_command(java, jar, port, home=old_home), *settings]
    run_export(local_args, run, env, "missing-limit", 0,
               batches="0 succeeded, 3 returned errors, 3 total. Errors on input lines 1, 2, 3.")
    missing = output.read_bytes()
    assert [json.loads(row) for row in missing.splitlines()] == [{"error": "export key missing"}] * 3
    assert request(port, "GET", list_route).expect() == [] and source.read_bytes() == input_bytes
    (run / "missing-limit-results.jsonl").write_bytes(missing)
    initial_reason = "Set the export limit to two"
    update_reason = "Raise the export limit to three"
    created = write_config(port, value="2", reason=initial_reason)
    assert created.expect()["version"] == 1
    run_export(local_args, run, env, "limit-added", 0)
    assert source.read_bytes() == input_bytes
    assert [json.loads(row) for row in output.read_bytes().splitlines()] == old_results
    before_bad_line = check_state(port, "Limit added", created, revision=1, versions=[(1, "2")])

    valid_lines = input_bytes.splitlines(keepends=True)
    edited_lines = valid_lines.copy()
    edited_lines[1] = b'{"userId":\n'
    broken = b"".join(edited_lines)
    source.write_bytes(broken)
    (run / "bad-line-input.jsonl").write_bytes(broken)
    run_export(local_args, run, env, "bad-line", 0,
               batches="2 succeeded, 1 returned errors, 3 total. Errors on input lines 2.")
    mixed = output.read_bytes()
    expected_error = {"error": "expected a JSON object with userId and an ids array of strings"}
    assert [json.loads(row) for row in mixed.splitlines()] == [old_results[0], expected_error, old_results[2]]
    (run / "bad-line-results.jsonl").write_bytes(mixed)
    edited_lines[1] = valid_lines[1]
    source.write_bytes(b"".join(edited_lines))
    run_export(local_args, run, env, "line-fixed", 0)
    previous = output.read_bytes()
    assert [json.loads(row) for row in previous.splitlines()] == old_results, output
    assert source.read_bytes() == input_bytes
    assert check_state(port, "After editing line 2", created, revision=1, versions=[(1, "2")]) == before_bad_line
    (run / "previous-results.jsonl").write_bytes(previous)
    previous_hash = hashlib.sha256(previous).hexdigest()
    wait_until(lambda: pending_waiters(port) == 0, 8, "previous export Watch to release")

    saved = write_config(port, value="3", expectedVersion=1, reason=update_reason)
    saved.expect()
    versions = [(2, "3"), (1, "2")]
    state = check_state(port, "Before failed attempts", saved, revision=2, versions=versions)
    cache = jar.parent / CACHE_FILE
    # A bound, non-listening loopback port guarantees a real connection refusal for the first attempt.
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as unavailable:
        unavailable.bind(("127.0.0.1", 0))
        listen_port = unavailable.getsockname()[1]
        args = [*wrapper, *client_command(java, jar, listen_port), *settings]
        startup, startup_exit = run_export(args, run, env, "startup", 1)
    startup_rows = captured_results(startup)
    assert not cache.exists() and not startup_rows, run
    assert "Export status: waiting for a confirmed configuration from the server." in startup, run
    assert "ConnectException" in startup, run
    assert ("Watch ended: reason=recovery-budget-exhausted, observedRevision=unknown, "
            "confirmedCursor=unconfirmed, pendingSync=true, source=none") in startup, run
    (startup_end,) = (line for line in startup.splitlines() if line.startswith("Watch ended:"))
    assert "lastRequestFailure=Network request failed after 3 attempts (ConnectException)" in startup_end, run
    assert "WARN: Watch recovery pending (initial fetch):" in startup, run
    assert "WARN: Watch recovery pending (watch poll):" in startup, run
    after_startup = output.read_bytes()
    assert after_startup == previous and list(output.parent.iterdir()) == [output], output
    print(f"Startup: connection refused; exit 1, zero generated rows, previous SHA-256 {previous_hash}.", flush=True)

    second_batch = threading.Event()
    release_second_batch = threading.Event()
    visible_at_second_batch = []

    class InterruptedExport(FixtureReadProxy):
        def do_GET(self):
            route = urlsplit(self.path)
            if (self.server.block_reads.is_set() and route.path == EVALUATE
                    and parse_qs(route.query).get("userId") == [USERS[1]]):
                # The exporter evaluates batches in order, after printing the preceding result.
                visible_at_second_batch.append(output.read_bytes())
                second_batch.set()
                if release_second_batch.wait(15):
                    return
            super().do_GET()

        def should_block(self, path):
            return (path == WATCH and second_batch.is_set() and self.server.block_reads.is_set()
                    and parse_qs(urlsplit(self.path).query).get("sinceVersion") == ["2"])

    with read_proxy(port, handler=InterruptedExport, listen_port=listen_port) as proxy:
        proxy.block_reads.set()
        try:
            partial, partial_exit = run_export(args, run, env, "partial", 1)
        finally:
            proxy.block_reads.clear()
            release_second_batch.set()
        assert visible_at_second_batch == [previous], run
        partial_rows = captured_results(partial)
        assert partial_rows == current_results[:1], run
        warnings = [line for line in partial.splitlines() if line.startswith("WARN: Watch recovery pending (watch poll):")]
        assert len(warnings) == 2, (warnings, run)
        request_failure, breaker_pause = warnings
        assert "failure=HTTP_503 after 3 attempts" in request_failure, run
        assert "failure=CIRCUIT_OPEN: state=OPEN" in breaker_pause, run
        assert ("Watch ended: reason=recovery-budget-exhausted, observedRevision=2, "
                "confirmedCursor=2, pendingSync=false" in partial), run
        (partial_end,) = (line for line in partial.splitlines() if line.startswith("Watch ended:"))
        assert "lastRequestFailure=HTTP_503 after 3 attempts" in partial_end, run
        assert "suppressedRecoveryWarnings=" in partial_end, run
        initial_list = next(read for read in proxy.reads if read[0] == CONFIGS)
        assert initial_list[2:] == (None, 200), proxy.reads
        assert sum(path == WATCH and status == 503 for path, _, _, status in proxy.reads) == 3, proxy.reads
        after_partial = output.read_bytes()
        assert after_partial == previous and list(output.parent.iterdir()) == [output], output
        cached_tag = cached_etag(cache, versions[0])
        cached = cache.read_bytes()
        wait_until(lambda: pending_waiters(port) == 0, 8, "interrupted export Watch to release")
        assert check_state(port, "After interrupted export", saved, revision=2, versions=versions) == state
        print(f"Midway: HTTP 503 exhausted Watch recovery; exit 1, one generated row; same SHA-256 {previous_hash}.",
              flush=True)

        health = request(listen_port, "GET", "/actuator/health")
        assert health.status == 200 and health.body["status"] == "UP", health
        start = len(proxy.reads)
        recovered, retry_exit = run_export(args, run, env, "retry", 0)
        reads = proxy.reads[start:]
        first_list = next(read for read in reads if read[0] == CONFIGS)
        assert first_list[2:] == (cached_tag, 304) and cache.read_bytes() == cached, reads
        assert "Watch ended: reason=recovery-budget-exhausted" not in recovered, run
        evaluations = [(query["userId"], status) for path, query, _, status in reads if path == EVALUATE]
        assert evaluations == [([user], 200) for user in USERS], evaluations
        published = output.read_bytes()
        published_rows = [json.loads(row) for row in published.splitlines()]
        assert published_rows == current_results, output
        assert source.read_bytes() == input_bytes and list(output.parent.iterdir()) == [output], run
        assert request(port, "GET", history_route).expect() == flags
        current, history, watch = check_state(port, "After retry", saved, revision=2, versions=versions)
        assert (current, history, watch) == state
        assert [row["reason"] for row in history] == [update_reason, initial_reason], history
        wait_until(lambda: pending_waiters(port) == 0, 8, "retried export Watch to release")
        print("Retry: identical command, initial HTTP 304, exit 0, all three v2 rows in input order.", flush=True)
    write_json(run / "config-history.json", {"current": current, "history": history, "watch": watch})
    write_json(run / "delivery.json", {
        "startup-refused": {"exitCode": startup_exit, "generatedBatches": len(startup_rows),
                            "destinationSha256": hashlib.sha256(after_startup).hexdigest()},
        "partial-503": {"exitCode": partial_exit, "generatedBatches": len(partial_rows),
                        "secondBatchSha256": hashlib.sha256(visible_at_second_batch[0]).hexdigest(),
                        "destinationSha256": hashlib.sha256(after_partial).hexdigest()},
        "retry": {"exitCode": retry_exit, "publishedBatches": len(published_rows), "initialConfigStatus": first_list[-1],
                  "destinationSha256": hashlib.sha256(published).hexdigest()},
    })
    return listen_port


def write_demo_evidence(run, jar_hashes):
    evidence = run / "demo-evidence"
    evidence.mkdir()
    for source, destination in (
            ("input.jsonl", "input.jsonl"),
            ("previous-results.jsonl", "previous-results.jsonl"),
            ("output/results.jsonl", "recovered-results.jsonl"),
            ("delivery.json", "delivery.json"),
            ("config-history.json", "config-history.json")):
        shutil.copyfile(run / source, evidence / destination)

    build = demo_build_info(jar_hashes)
    (evidence / "build.json").write_text(json.dumps(build, indent=2) + "\n", encoding="utf-8")
    (evidence / "README.md").write_text(
        "# 配置变更、导出中断与恢复\n\n"
        "用文本编辑器打开下面的文件。每个 JSONL 文件的一行代表一批合成数据。\n\n"
        "1. `input.jsonl` 是两次成功交付共同使用的三批输入。\n"
        "2. `previous-results.jsonl` 每批 2 条，采用第 1 版配置。演练验证了连接被拒绝和中途收到 503 时，已交付的文件都原样保留。\n"
        "3. `recovered-results.jsonl` 每批 3 条，原命令在恢复后一次交付了全部三批。\n"
        "4. `config-history.json` 来自演练结束前的 HTTP 读回。历史只有第 2 版和第 1 版，各有保存原因。\n"
        "5. `delivery.json` 记录中断时目标文件的指纹、已生成的批次数，以及重跑发布的文件指纹。\n"
        "6. `build.json` 记录本次使用的两个 JAR 的 SHA-256。由 GitHub Actions 运行时也记录检出的提交。\n",
        encoding="utf-8")
    return evidence


def main():
    if not __debug__:
        raise SystemExit("Run with Python assertions enabled.")
    if error := missing_demo_jars(JAR, CLIENT_JAR):
        raise SystemExit(error)
    java = resolve_demo_java()
    target = ROOT / "target"
    target.mkdir(exist_ok=True)
    run = Path(tempfile.mkdtemp(prefix="export-file-recovery-", dir=target))
    print(f"Logs: {run}", flush=True)
    jar = copy_client_jar(run)
    jar_hashes = print_jar_hashes(jar)
    server, env = local_h2_process(java, run)
    with demo_server_port(server) as port:
        health = request(port, "GET", "/actuator/health")
        assert health.status == 200 and health.body["status"] == "UP", health
        assert health.body["components"]["db"]["details"]["database"] == "H2", health
        print(f"Isolated H2 service is UP at http://127.0.0.1:{port}.", flush=True)
        proxy_port = exercise(java, jar, run, env, port)
    assert server.process.poll() is not None
    for closed_port in (port, proxy_port):
        with socket.socket() as connection:
            connection.settimeout(1)
            assert connection.connect_ex(("127.0.0.1", closed_port)) != 0, closed_port
    print(f"Demo evidence: {write_demo_evidence(run, jar_hashes)}", flush=True)
    print("PASS: both failures kept the last complete JSONL; retry published all rows and released both ports.", flush=True)


if __name__ == "__main__":
    main()
