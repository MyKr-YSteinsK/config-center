"""Verify the default Watch timeout, rate-limit outcomes and update delivery on private MySQL."""
from contextlib import ExitStack
import hashlib
import json
from pathlib import Path
import tempfile
import time
from urllib.parse import urlencode

from identity_upgrade import private_mysql, wait_until
from jar_process import resolve_java
from mysql_watch_recheck_load import EVALUATE, WATCH, start_cli, trace_proxy
from mysql_watch_restart import FIXTURE_KEY, config_rows, pending_waiters, server_process, sql_snapshot, watch_environment
from mysql_watch_silent_switch import cache_entry
from standalone_cli import CACHE_FILE, CLIENT_JAR, FEATURES, USER, config_value, post_scoped
from watch_capacity import open_watch
from watch_rate_limit import METRICS, observe
from write_outcome import CONFIGS, JAR, ROOT, TRACE, Reply, request
from write_receipt_restore import instance_identity, write_json


SCOPE = {"app": "watch-default-limits", "env": "dev"}
KEY, REFERENCE = "live.config", "reference.config"
ORDINARY_LIMIT = "Rate limit rejected request"
WAITING_LIMIT = "Watch waiting limit rejected request"
DEFAULT_TIMEOUT = 10
REFILL_SECONDS = 1.1


def value(version):
    return f"value-{version:02d}"


def expected_rows(version):
    return [(KEY, version, value(version)), (REFERENCE, 1, "stable")]


def save(port, version):
    intent = {"expectedVersion": version - 1} if version > 1 else {}
    started = time.perf_counter()
    reply = post_scoped(port, CONFIGS, scope=SCOPE, api_key=FIXTURE_KEY, key=KEY, value=value(version), **intent)
    elapsed_ms = (time.perf_counter() - started) * 1000
    assert config_value(reply.expect()) == (version, value(version)), reply
    return {"status": reply.status, "trace": reply.trace, "version": version, "elapsed_ms": elapsed_ms}


def check_sql(sql, version):
    snapshot = sql_snapshot(sql, scope=SCOPE)
    assert [(key, int(ver), stored) for _, key, ver, stored, *_ in snapshot["current"]] == expected_rows(version)
    owners = {key: owner for owner, key, *_ in snapshot["current"]}
    expected_history = [[owners[KEY], KEY, str(ver), value(ver)] for ver in range(version, 0, -1)]
    expected_history.append([owners[REFERENCE], REFERENCE, "1", "stable"])
    assert [row[:4] for row in snapshot["history"]] == expected_history, snapshot["history"]
    assert [int(row[0]) for row in snapshot["revision"]] == [version + 1], snapshot["revision"]
    assert [row[0] for row in snapshot["flyway"]] == ["1", "2", "3", "4", "5"]
    assert all(row[2] == "1" for row in snapshot["flyway"])
    assert sql.select("SELECT COUNT(*) FROM write_receipt") == [["0"]]
    return snapshot


def verify_reason(log, trace, reason):
    assert trace, "A rejection must carry its trace ID"
    matches = [line for line in log.read_text(encoding="utf-8").splitlines()
               if f"traceId={trace} " in line and line.endswith(reason)]
    assert len(matches) == 1, (trace, reason, matches)
    return matches[0]


def list_requests(proxy, poll, count):
    def matching():
        return [event for event in proxy.requests if event["round"] == poll and event["path"] == CONFIGS]
    with proxy.condition:
        if count:
            proxy.wait_for(lambda: len(matching()) >= count, f"collecting configuration reads for round {poll}")
        events = matching()
    assert len(events) == count, events
    return events


def quiet_prefix(proxy, port, revision, *, enabled):
    for poll in (2, 3, 4):
        proxy.allow(poll, port)
        proxy.ready(poll + 1, revision)
        proxy.replies(poll, revision)
        expected_count = 5 if enabled and poll == 3 else 0
        reads = proxy.list_reads(poll, expected_count)
        assert all(event["status"] == 304 and event["bytes"] == 0 for event in reads)
    return 5 if enabled else 0


def exercise_cli(run, java, env, port, server_log, version, *, enabled):
    run.mkdir()
    names = [f"cli-{n}" for n in range(1, 6)]
    revision = version + 1
    baseline = observe(port)
    assert baseline[2:] == (0, 0)
    with trace_proxy(run, names, port, upstream_timeout=18) as proxy, ExitStack() as stack:
        clients = {name: start_cli(stack, run, java, env, proxy, name, enabled, 6, scope=SCOPE, timeout_seconds=None)
                   for name in names}
        proxy.ready(1, 0)
        assert all(event["status"] == 200 for event in list_requests(proxy, 0, 5))
        # Finish the initial reads in two batches, with full default quotas at each batch.
        time.sleep(REFILL_SECONDS)
        proxy.allow(1, port)
        proxy.ready(2, revision)
        proxy.replies(1, revision, changed=True)
        assert all(event["status"] == 304 for event in proxy.list_reads(1, 5))
        time.sleep(REFILL_SECONDS)

        quiet = quiet_prefix(proxy, port, revision, enabled=enabled)
        proxy.allow(5, port, hold=True)
        proxy.replies(5, revision, hold=True)
        # One other normal reader arrives at the end of the second idle poll.
        other = request(port, "GET", f"{CONFIGS}?{urlencode(SCOPE)}")
        assert config_rows(other.expect()) == expected_rows(version)
        with proxy.condition:
            proxy.held.remove(5)
            proxy.condition.notify_all()
        reads = list_requests(proxy, 5, 5) if enabled else []
        assert sorted(event["status"] for event in reads) == ([304] * 4 + [429] if enabled else [])
        assert all(event["validator"] for event in reads)
        blocked = {event["client"]: event["trace"] for event in reads if event["status"] == 429}
        live = set(names) - blocked.keys()
        assert set(proxy.ready(6, revision, count=len(live))) == live
        if not enabled:
            list_requests(proxy, 5, 0)

        # Measure the next normal update after the list quota has had time to refill.
        time.sleep(REFILL_SECONDS)
        proxy.allow(6, port)
        wait_until(lambda: pending_waiters(port) == len(live), 5, "surviving CLI Watch requests to register")
        write = save(port, version + 1)
        for name, child in clients.items():
            code = child.wait(25)
            log = child.log.read_text(encoding="utf-8")
            if name in blocked:
                assert code != 0 and "reason=terminal-error" in log and "failureStage=watch-refresh" in log, child.log
                assert "failure=HTTP_429_TOO_MANY_REQUESTS" in log and f"traceId={blocked[name]}" in log, child.log
            else:
                assert code == 0 and f"observedRevision={revision + 1}, confirmedCursor={revision + 1}" in log, child.log
            assert "WARN: Watch recovery pending" not in log, child.log
            final_version = version + 1 if name in live else version
            assert cache_entry(run / name / CACHE_FILE)[1] == expected_rows(final_version)

        final_watches = [event for event in proxy.requests if event["round"] == 6 and event["path"] == WATCH]
        assert len(final_watches) == len(live) and {event["client"] for event in final_watches} == live
        assert all(event["status"] == 200 and event["data"] == {"changed": True, "latestVersion": revision + 1}
                   for event in final_watches)
        assert all(event["status"] == 200 for event in list_requests(proxy, 6, len(live)))
        assert len([event for event in proxy.requests if event["path"] == EVALUATE and event["status"] == 200]) == len(live)
        assert all(event["timeout"] == [str(DEFAULT_TIMEOUT)] for event in proxy.requests if event["path"] == WATCH)
        idle = [event["finished"] - event["started"] for event in proxy.requests
                if event["path"] == WATCH and 2 <= event["round"] <= 5]
        assert not proxy.errors, proxy.errors

    after = observe(port)
    assert after == (baseline[0] + len(blocked), baseline[1], 0, 0), (baseline, after)
    reasons = [verify_reason(server_log, trace, ORDINARY_LIMIT) for trace in blocked.values()]
    result = {"enabled": enabled, "quiet_304": quiet, "idle_seconds": [min(idle), max(idle)],
              "coincident_reader": other.trace, "coincident_cli_statuses": [event["status"] for event in reads],
              "confirmed_after_save": sorted(live), "write": write, "rejections": reasons,
              "metrics_before": dict(zip(METRICS, baseline)), "metrics_after": dict(zip(METRICS, after))}
    write_json(run / "result.json", result)
    print(f"{run.name}: quiet 304={quiet}; coincident CLI 429={len(blocked)}; "
          f"save {write['status']}; {len(live)}/5 CLI confirmed the update.", flush=True)
    return result


def exercise_rejection(port, server_log, version, *, capacity):
    allowed, timeout = (64, 60) if capacity else (5, DEFAULT_TIMEOUT)
    label = "capacity" if capacity else "burst"
    time.sleep(REFILL_SECONDS)
    before = observe(port)
    assert before[2:] == (0, 0)
    with ExitStack() as connections:
        pending = []
        for number in range(allowed + 1):
            if capacity and number:
                time.sleep(0.25)
            trace = f"default-{label}-{number + 1:02d}"
            pending.append((trace, connections.enter_context(
                open_watch(port, SCOPE, trace, since=version + 1, timeout=timeout))))
        during = (before[0] + int(not capacity), before[1] + int(capacity), allowed, 1)
        wait_until(lambda: observe(port) == during, 4, f"{label} rejection and {allowed} admitted waiters")
        write = save(port, version + 1)
        responses = []
        for trace, connection in pending:
            with connection.getresponse() as response:
                reply = Reply(response.status, response.getheader(TRACE), json.loads(response.read()))
            assert reply.trace == trace
            if reply.status == 429:
                assert reply.expect(429, 4290) is None
            else:
                assert reply.expect() == {"changed": True, "latestVersion": version + 2}
            responses.append({"trace": trace, "status": reply.status})
    rejected, = [event["trace"] for event in responses if event["status"] == 429]
    assert sum(event["status"] == 200 for event in responses) == allowed
    reason = verify_reason(server_log, rejected, WAITING_LIMIT if capacity else ORDINARY_LIMIT)
    after = observe(port)
    assert after == (*during[:2], 0, 0), after
    print(f"{label}: {allowed} waiters updated after save {write['status']}; {reason.rsplit(' - ', 1)[-1]}.", flush=True)
    return {"watch_timeout": timeout, "rejection": reason, "responses": responses, "write": write,
            "metrics_at_rejection": dict(zip(METRICS, during)), "metrics_after": dict(zip(METRICS, after))}


def main():
    parent = ROOT / "docs/delete/Config-Plan59"
    parent.mkdir(parents=True, exist_ok=True)
    run = Path(tempfile.mkdtemp(prefix="mysql-watch-default-limits-", dir=parent))
    print(f"Evidence: {run}", flush=True)
    artifacts = {}
    for label, artifact in (("server", JAR), ("client", CLIENT_JAR)):
        with artifact.open("rb") as file:
            artifacts[label] = hashlib.file_digest(file, "sha256").hexdigest()
    write_json(run / "artifacts.json", artifacts)
    java = resolve_java()
    directory = run / "db"
    with private_mysql(directory) as (sql, env, _):
        write_json(run / "mysql-instance.json", instance_identity(sql, env, directory))
        environment = watch_environment(env, run)
        server = server_process(java, run, environment, "server", scope=SCOPE, rate_limited=True)
        server.command.extend(("--logging.level.com.example.configcenter.web.RateLimitInterceptor=DEBUG",
                               "--logging.level.com.example.configcenter.service.ConfigWatchNotifier=DEBUG"))
        cli_env = {**environment, "JAVA_TOOL_OPTIONS": environment["JAVA_TOOL_OPTIONS"]
                   + " -XX:ActiveProcessorCount=2 -Xms32m -Xmx192m"}
        with server.serving(90) as port:
            save(port, 1)
            post_scoped(port, CONFIGS, scope=SCOPE, api_key=FIXTURE_KEY, key=REFERENCE, value="stable").expect()
            post_scoped(port, FEATURES, scope=SCOPE, api_key=FIXTURE_KEY,
                        name="smoke-feature", enabled=True, rolloutPercentage=0, allowlist=[USER]).expect()
            results = {}
            write_json(run / "sql-seed.json", check_sql(sql, 1))
            for version, enabled in enumerate((False, True), start=1):
                mode = "on" if enabled else "off"
                time.sleep(REFILL_SECONDS)
                results[mode] = exercise_cli(run / mode, java, cli_env, port, server.log, version, enabled=enabled)
                write_json(run / f"sql-{mode}.json", check_sql(sql, version + 1))
            results["watch-burst"] = exercise_rejection(port, server.log, 3, capacity=False)
            write_json(run / "sql-burst.json", check_sql(sql, 4))
            results["watch-capacity"] = exercise_rejection(port, server.log, 4, capacity=True)
            write_json(run / "sql-capacity.json", check_sql(sql, 5))
            write_json(run / "results.json", results)
    print("Default-limit scenarios passed and the private MySQL instance stopped.", flush=True)


if __name__ == "__main__":
    main()
