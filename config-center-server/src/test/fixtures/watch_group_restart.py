"""Compare the files from five live exporters after restarting only the two rejected with 429."""

import argparse
from contextlib import ExitStack
import io
import json
from pathlib import Path
import runpy
import shutil
import tempfile
import time

from identity_upgrade import private_mysql, wait_until
from jar_process import resolve_java
from mysql_watch_default_limits import ORDINARY_LIMIT, list_requests, verify_reason
from mysql_watch_recheck_load import start_cli, trace_proxy
from mysql_watch_restart import FIXTURE_KEY, LIMIT, MODE, check_snapshot, config_rows, server_process, watch_environment
from standalone_cli import (
    CACHE_FILE, CLIENT_JAR, FEATURES, KEY, SCOPE, USER, check_export_batch, demo_build_info, local_h2_process,
    post_scoped, print_jar_hashes, read_export_event,
)
from watch_group_recovery import CLIENTS, LIST, START, assert_cache, forward_refreshes, progress, save
from watch_rate_limit import METRICS, observe
from write_diagnostics import assert_closed
from write_outcome import CONFIGS, JAR, ROOT, request
from write_receipt_restore import instance_identity, write_json


WATCH_SECONDS = 6
FULL_REFILL_SECONDS = 5.1
MIDDLE = {LIMIT: [(2, "20"), *START[LIMIT]], MODE: START[MODE]}
FINAL = {LIMIT: [(3, "30"), *MIDDLE[LIMIT]], MODE: START[MODE]}
RESULT_PREFIX = b"Export result "
EXPORT_BATCHES = (
    [f"记录-{number:02d}" for number in range(36, 0, -1)],
    [f"sample-{number:02d}" for number in range(34)],
    ["终点-2", "短批-1", "终点-2", "短批-3", "短批-4", "短批-5", "短批-6"],
)


def queue_input(child, payload):
    child.process.stdin.write(payload)
    child.process.stdin.flush()


def collect_files(run, clients, offsets, expected):
    script = ROOT / "config-center-client/scripts/export_jsonl.py"
    write_results = runpy.run_path(str(script))["write_results"]
    destination = run / "exports"
    destination.mkdir()
    files = {}
    for name, child in clients.items():
        path = destination / f"{name}.jsonl"
        with child.log.open("rb") as source, path.open("wb") as output:
            source.seek(offsets[name])
            assert write_results(source, output, io.BytesIO()) == (len(expected), 0, [])
        assert [json.loads(row) for row in path.read_bytes().splitlines()] == expected, path
        files[name] = path.relative_to(run).as_posix()
    return files


def exercise(run, port, sql, java, env, api_key, server_log):
    input_file = run / "input.jsonl"
    input_file.write_text("".join(json.dumps(batch, ensure_ascii=False) + "\n" for batch in EXPORT_BATCHES),
                          encoding="utf-8", newline="\n")
    payload = input_file.read_bytes()
    expected_exports = [{"version": 3, "ids": batch[:30]} for batch in EXPORT_BATCHES]
    save(port, START, api_key=api_key)
    post_scoped(port, FEATURES, api_key=api_key, name="smoke-feature", enabled=True,
                rolloutPercentage=0, allowlist=[USER]).expect()
    initial = check_snapshot(port, sql, START, 2, scope=SCOPE)
    caches = {name: run / name / CACHE_FILE for name in CLIENTS}
    metrics = {}

    def record_metrics(label, expected):
        wait_until(lambda: observe(port) == expected, 5, label)
        metrics[label] = dict(zip(METRICS, expected))

    # The snapshot above spent one list token and one Watch token. The test refills one per second.
    time.sleep(1.1)
    with trace_proxy(run, CLIENTS, port, upstream_timeout=WATCH_SECONDS + 4) as proxy, ExitStack() as children:
        originals = {name: start_cli(children, run, java, env, proxy, name, False, 4, scope=SCOPE,
                                     timeout_seconds=WATCH_SECONDS, export_key=LIMIT) for name in CLIENTS}
        events = {name: children.enter_context(child.log.open("rb")) for name, child in originals.items()}
        pids = {name: child.process.pid for name, child in originals.items()}
        proxy.ready(1, 0)
        assert all(row["status"] == 200 and row["validator"] is None for row in list_requests(proxy, 0, 5))
        time.sleep(FULL_REFILL_SECONDS)
        proxy.allow(1, port)
        proxy.ready(2, 2)
        proxy.replies(1, 2, changed=True)
        old_tags = {name: assert_cache(cache, initial["http"]["current"]) for name, cache in caches.items()}
        old_bytes = {name: cache.read_bytes() for name, cache in caches.items()}
        assert {row["client"]: (row["status"], row["validator"]) for row in list_requests(proxy, 1, 5)} == {
            name: (304, tag) for name, tag in old_tags.items()}
        for name, child in originals.items():
            check_export_batch(child, events[name], f"{name} before either save",
                               {"version": 1, "ids": EXPORT_BATCHES[0][:10]}, batch=EXPORT_BATCHES[0])

        time.sleep(FULL_REFILL_SECONDS)
        with proxy.condition:
            proxy.held_lists[2] = set(CLIENTS)
        proxy.allow(2, port)
        record_metrics("waiting-before-first-save", (0, 0, 5, 1))
        middle_trace = save(port, {LIMIT: MIDDLE[LIMIT]}, api_key=api_key)[LIMIT]
        with proxy.condition:
            proxy.wait_for(lambda: proxy.list_arrivals[2] == set(CLIENTS), "five refreshes after the first save")
        proxy.replies(2, 3, changed=True)
        readers = [request(port, "GET", LIST) for _ in range(2)]
        middle_rows = readers[0].expect()
        assert readers[1].expect() == middle_rows
        assert config_rows(middle_rows) == [(key, *versions[0]) for key, versions in MIDDLE.items()]
        refreshes = forward_refreshes(proxy, staggered=False)
        assert {row["client"] for row in refreshes} == set(CLIENTS)
        assert all(row["status"] in (200, 429) and row["validator"] == old_tags[row["client"]] for row in refreshes)
        blocked = {row["client"]: row["trace"] for row in refreshes if row["status"] == 429}
        assert len(blocked) == 2, refreshes
        live = set(CLIENTS) - blocked.keys()
        assert proxy.ready(3, 3, count=3).keys() == live
        middle_tags = {name: assert_cache(caches[name], middle_rows) for name in live}
        assert all(middle_tags[name] != old_tags[name] for name in live)
        for name in sorted(live):
            check_export_batch(originals[name], events[name], f"{name} after the first save",
                               {"version": 2, "ids": EXPORT_BATCHES[0][:20]}, batch=EXPORT_BATCHES[0])
        export_offsets = {name: events[name].tell() for name in live}
        record_metrics("after-two-failures", (2, 0, 0, 0))
        for name, trace in blocked.items():
            child = originals[name]
            assert child.wait(15) == 1
            ending = progress(child, "Watch ended:", f"traceId={trace}, failureStage=watch-refresh")
            assert "observedRevision=3, confirmedCursor=2, pendingSync=true" in ending
            assert caches[name].read_bytes() == old_bytes[name]
            assert sum(line.startswith(RESULT_PREFIX) for line in child.log.read_bytes().splitlines()) == 1
            verify_reason(server_log, trace, ORDINARY_LIMIT)

        time.sleep(FULL_REFILL_SECONDS)
        with proxy.condition:
            offset = len(proxy.requests)
            proxy.list_arrivals[2].difference_update(blocked)
            proxy.held_lists[2] = set(blocked)
            proxy.held_lists[3] = set(blocked)
        replacements = {name: start_cli(children, run, java, env, proxy, name, False, 2, scope=SCOPE,
                                        timeout_seconds=WATCH_SECONDS, restart=True, export_key=LIMIT) for name in blocked}
        assert all(child.process.pid != pids[name] for name, child in replacements.items())
        for name, child in replacements.items():
            events[name] = children.enter_context(child.log.open("rb"))
            export_offsets[name] = 0
            queue_input(child, payload)
        with proxy.condition:
            proxy.wait_for(lambda: proxy.list_arrivals[2] == set(CLIENTS), "both restart reads to arrive")
        assert all(caches[name].read_bytes() == old_bytes[name] for name in blocked)
        proxy.allow(3, port)
        record_metrics("waiting-during-restart", (2, 0, 3, 1))
        latest_trace = save(port, {LIMIT: FINAL[LIMIT]}, api_key=api_key)[LIMIT]
        saved_at = time.perf_counter()
        for child in replacements.values():
            assert not any(line.startswith((RESULT_PREFIX, b"Export policy "))
                           for line in child.log.read_bytes().splitlines()), child.log
        with proxy.condition:
            del proxy.held_lists[2]
            proxy.condition.notify_all()
            proxy.wait_for(lambda: proxy.list_arrivals[3] == set(CLIENTS), "refreshes and restart confirmations")
            proxy.wait_for(lambda: sum(row["path"] == CONFIGS for row in proxy.requests[offset:]) == 5,
                           "five reads of the latest values")
            reads = [row for row in proxy.requests[offset:] if row["path"] == CONFIGS]
        assert {row["client"]: (row["round"], row["status"], row["validator"]) for row in reads} == {
            **{name: (3, 200, middle_tags[name]) for name in live},
            **{name: (2, 200, old_tags[name]) for name in blocked},
        }, reads
        assert all(row["started"] >= saved_at for row in reads if row["client"] in blocked)

        # The five latest reads spent the list quota. The two restarted clients still have to confirm it.
        time.sleep(FULL_REFILL_SECONDS)
        with proxy.condition:
            del proxy.held_lists[3]
            proxy.condition.notify_all()
        proxy.ready(4, 4)
        proxy.replies(3, 4, changed=True)
        assert {name: row["since"] for name, row in proxy.arrivals[3].items()} == {
            **dict.fromkeys(live, 3), **dict.fromkeys(blocked, 0)}
        assert all(originals[name].process.poll() is None and originals[name].process.pid == pids[name] for name in live)
        final_clients = {**originals, **replacements}
        for name in sorted(live):
            queue_input(final_clients[name], payload)
        for name, child in final_clients.items():
            actual = [read_export_event(child, events[name], RESULT_PREFIX) for _ in expected_exports]
            assert actual == expected_exports, (name, actual, child.log)
        proxy.allow(4, port)
        record_metrics("waiting-after-confirmation", (2, 0, 5, 1))
        final_pids = {name: child.process.pid for name, child in final_clients.items()}
        proxy.ready(5, 4)
        for child in final_clients.values():
            child.process.stdin.close()
        for child in final_clients.values():
            assert child.wait(15) == 0
        proxy.replies(4, 4)
        record_metrics("after-exit", (2, 0, 0, 0))
        confirmations = list_requests(proxy, 3, 5)
        assert not proxy.errors, proxy.errors

    assert_closed(proxy.server_port)
    final = check_snapshot(port, sql, FINAL, 4, scope=SCOPE)
    final_tags = {name: assert_cache(cache, final["http"]["current"]) for name, cache in caches.items()}
    assert {row["client"]: (row["status"], row["validator"]) for row in confirmations} == {
        **{name: (200, middle_tags[name]) for name in live},
        **{name: (304, final_tags[name]) for name in blocked},
    }
    assert all(final_tags[name] != old_tags[name] for name in CLIENTS)
    files = collect_files(run, final_clients, export_offsets, expected_exports)
    write_json(run / "result.json", {"rejected": blocked, "competingReaders": [reader.trace for reader in readers],
                                    "firstSave": middle_trace, "saveDuringRestart": latest_trace,
                                    "originalPids": pids, "finalPids": final_pids,
                                    "export": {"input": input_file.name, "files": files, "version": 3,
                                               "batchCounts": [30, 30, 7], "queuedBeforeConfirmation": sorted(blocked)},
                                    "metrics": metrics, "initial": initial, "final": final})
    print("PASS: restarted only two clients; all five files used version 3 with 30, 30 and 7 IDs; no waiters remained.",
          flush=True)


def write_demo_evidence(run, destination, jar_hashes):
    destination.mkdir(parents=True)
    for name in ("input.jsonl", "requests.json", "result.json", "watch-arrivals.json"):
        shutil.copyfile(run / name, destination / name)
    shutil.copytree(run / "exports", destination / "exports")
    with (destination / "recovery.log").open("w", encoding="utf-8", newline="\n") as recovery:
        for name in CLIENTS:
            for filename in ("client.log", "restart.log"):
                log = run / name / filename
                if log.is_file():
                    for line in log.read_text(encoding="utf-8").splitlines():
                        if line.startswith(("Watch ended: reason=terminal-error", "Export policy ")):
                            recovery.write(f"{name}/{filename} {line}\n")
    write_json(destination / "build.json", demo_build_info(jar_hashes))
    (destination / "README.md").write_text("""# 限流恢复后的五份导出

1. 在 `result.json` 对照原进程和最终进程编号。只有两次补读遇到 429 的客户端重启。
2. 打开 `recovery.log` 查看两条终止记录与各进程实际采用的导出上限。可用追踪号在 `requests.json` 找到拒绝的请求。
3. 比较 `input.jsonl` 和 `exports/` 下五份结果。三批输入分别有 36、34、7 条，每份结果按第 3 版上限依次导出 30、30、7 条，顺序与输入一致。
4. 用 `watch-arrivals.json` 和 `result.json` 核对五个客户端确认进度 4，退出后等待位归零。`build.json` 记录构建指纹，CI 产物还包含完整提交 SHA。
""", encoding="utf-8")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mysql", action="store_true", help="use a new isolated native MySQL instance")
    parser.add_argument("--evidence-dir", type=Path, help="new directory for the portable demo files")
    args = parser.parse_args()
    if not __debug__ or not JAR.is_file() or not CLIENT_JAR.is_file():
        parser.error("Build both JARs and run with Python assertions enabled.")
    target = ROOT / "target"
    target.mkdir(exist_ok=True)
    run = Path(tempfile.mkdtemp(prefix="watch-group-restart-", dir=target))
    print(f"Evidence: {run}", flush=True)
    java = resolve_java()
    jar_hashes = print_jar_hashes(CLIENT_JAR)
    options = ["--rate-limit.refill-per-second=1",
               "--logging.level.com.example.configcenter.web.RateLimitInterceptor=DEBUG"]
    with ExitStack() as database:
        sql, identity, key = None, None, KEY
        if args.mysql:
            directory = run / "mysql"
            sql, environment, _ = database.enter_context(private_mysql(directory))
            identity = instance_identity(sql, environment, directory)
            assert sql.select("SHOW TABLES") == [], identity
            write_json(run / "mysql-instance.json", identity)
            env, key = watch_environment(environment, run), FIXTURE_KEY
            server = server_process(java, run, env, "server", scope=SCOPE, rate_limited=True)
            server.command.extend(options)
        else:
            server, env = local_h2_process(java, run, *options, rate_limited=True)
        with server.serving(80) as port:
            exercise(run, port, sql, java, env, key, server.log)
        assert_closed(port)
    if identity is not None:
        assert_closed(identity["port"])
    if args.evidence_dir is not None:
        write_demo_evidence(run, args.evidence_dir, jar_hashes)


if __name__ == "__main__":
    main()
