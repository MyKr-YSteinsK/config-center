"""Exercise CLI cold starts and the next Watch after a save on private MySQL."""
import argparse
from collections import Counter
from contextlib import ExitStack
import hashlib
import json
from pathlib import Path
import tempfile
import time
from urllib.parse import urlencode

from identity_upgrade import private_mysql
from jar_process import resolve_java
from mysql_watch_default_limits import (DEFAULT_TIMEOUT, ORDINARY_LIMIT, REFERENCE, REFILL_SECONDS, SCOPE,
                                        check_sql, expected_rows, list_requests, save, verify_reason)
from mysql_watch_recheck_load import EVALUATE, WATCH, start_cli, trace_proxy
from mysql_watch_restart import FIXTURE_KEY, config_rows, pending_waiters, server_process, watch_environment
from mysql_watch_silent_switch import cache_entry
from standalone_cli import CACHE_FILE, CLIENT_JAR, FEATURES, USER, post_scoped
from watch_rate_limit import observe
from write_outcome import CONFIGS, JAR, ROOT, request
from write_receipt_restore import instance_identity, write_json


HINTS = {
    "initial-fetch": "HTTP 429 while reading the initial configuration.",
    "watch-refresh": "HTTP 429 while reading configuration after a Watch response.",
    "watch-poll": "HTTP 429 while waiting for configuration changes.",
}


def launch_clients(stack, run, java, env, proxy, names, rounds):
    return {name: start_cli(stack, run, java, env, proxy, name, False, rounds, scope=SCOPE, timeout_seconds=None)
            for name in names}


def phase_of(event):
    if event["path"] == WATCH:
        return "watch-poll"
    assert event["path"] == CONFIGS, event
    return "initial-fetch" if event["round"] == 0 else "watch-refresh"


def inspect_cli(run, client, proxy, server_log, version, *, baseline):
    code = client.wait(30)
    events = [event for event in proxy.requests if event["client"] == client.stage]
    output = client.log.read_text(encoding="utf-8")
    ending, = [line for line in output.splitlines() if line.startswith("Watch ended:")]
    hints = [line for line in output.splitlines() if line.startswith("HTTP 429 while ")]
    blocked = [event for event in events if event["status"] == 429]
    cache = run / client.stage / CACHE_FILE
    assert "WARN: Watch recovery pending" not in output, client.log
    assert all(event["timeout"] == [str(DEFAULT_TIMEOUT)] for event in events if event["path"] == WATCH), events
    if not blocked:
        assert code == 0 and ending.startswith("Watch ended: reason=completed,"), ending
        assert cache_entry(cache)[1] == expected_rows(version)
        assert events[-1]["path"] == EVALUATE and events[-1]["status"] == 200
        assert not hints, hints
        return {"exit_code": code, "ending": ending}

    failure, = blocked
    stage = phase_of(failure)
    assert code != 0 and failure == events[-1], events
    assert ending.startswith("Watch ended: reason=terminal-error,"), ending
    assert f"failure=HTTP_429_TOO_MANY_REQUESTS, traceId={failure['trace']}" in ending, ending
    assert ending.endswith(f", failureStage={stage}"), ending
    if stage == "initial-fetch":
        assert not cache.exists() and "confirmedCursor=unconfirmed" in ending
    else:
        assert cache_entry(cache)[1] == expected_rows(version)
    if baseline:
        assert not hints, hints
    else:
        hint, = hints
        assert hint.startswith(HINTS[stage]) and "trace ID above" in hint, hint
    return {"exit_code": code, "stage": stage, "ending": ending, "hint": hints,
            "server_log": verify_reason(server_log, failure["trace"], ORDINARY_LIMIT)}


def inspect_cohort(run, proxy, clients, server_log, version, port, before, *, baseline):
    results = {}
    for name, client in clients.items():
        results[name] = inspect_cli(run, client, proxy, server_log, version, baseline=baseline)
    assert not proxy.errors, proxy.errors
    stages = Counter(item["stage"] for item in results.values() if "stage" in item)
    after = observe(port)
    assert after == (before[0] + sum(stages.values()), before[1], 0, 0), (before, after)
    write_json(run / "results.json", {"clients": results, "failure_stages": stages,
                                    "metrics_before": before, "metrics_after": after})
    print(f"{run.name}: {dict(stages)}, completed={len(clients) - sum(stages.values())}.", flush=True)
    return stages


def cold_start(run, java, env, port, server_log, *, baseline):
    run.mkdir()
    names = [f"cli-{n}" for n in range(1, 7)]
    # Warm the service's list path first. These CLI processes and caches start empty.
    prior = request(port, "GET", f"{CONFIGS}?{urlencode(SCOPE)}")
    assert config_rows(prior.expect()) == expected_rows(1)
    time.sleep(REFILL_SECONDS)
    before = observe(port)
    with trace_proxy(run, names, port, upstream_timeout=18) as proxy, ExitStack() as stack:
        with proxy.condition:
            proxy.routes.pop(0)
        clients = launch_clients(stack, run, java, env, proxy, names, rounds=1)
        with proxy.condition:
            proxy.wait_for(lambda: len(proxy.list_arrivals[0]) == len(names), "cold CLI initial reads to arrive")
        proxy.allow(1, port)
        # Gate the initial calls together. The CLI's subsequent Watch and list reads flow straight through.
        proxy.allow(0, port)
        stages = inspect_cohort(run, proxy, clients, server_log, 1, port, before, baseline=baseline)
        assert stages["initial-fetch"] > 0, stages


def first_refresh(run, java, env, port, server_log, *, baseline):
    run.mkdir()
    names = [f"cli-{n}" for n in range(1, 6)]
    time.sleep(REFILL_SECONDS)
    before = observe(port)
    with trace_proxy(run, names, port, upstream_timeout=18) as proxy, ExitStack() as stack:
        clients = launch_clients(stack, run, java, env, proxy, names, rounds=1)
        proxy.ready(1, 0)
        assert all(event["status"] == 200 for event in list_requests(proxy, 0, 5))
        time.sleep(REFILL_SECONDS)
        with proxy.condition:
            proxy.held_lists[1] = set(names)
        proxy.allow(1, port)
        with proxy.condition:
            proxy.wait_for(lambda: len(proxy.list_arrivals[1]) == len(names), "first CLI refreshes to arrive")
        proxy.replies(1, 2, changed=True)
        # Let a separate ordinary list read arrive together with the first Watch refreshes.
        other = request(port, "GET", f"{CONFIGS}?{urlencode(SCOPE)}")
        assert config_rows(other.expect()) == expected_rows(1)
        with proxy.condition:
            del proxy.held_lists[1]
            proxy.condition.notify_all()
        write_json(run / "coincident-read.json", {"trace": other.trace, "status": other.status})
        stages = inspect_cohort(run, proxy, clients, server_log, 1, port, before, baseline=baseline)
        assert stages["watch-refresh"] > 0 and stages["watch-refresh"] == sum(stages.values()), stages


def next_poll(run, java, env, port, server_log, *, baseline):
    run.mkdir()
    names = [f"cli-{n}" for n in range(1, 6)]
    time.sleep(REFILL_SECONDS)
    before = observe(port)
    with trace_proxy(run, names, port, upstream_timeout=18) as proxy, ExitStack() as stack:
        clients = launch_clients(stack, run, java, env, proxy, names, rounds=3)
        proxy.ready(1, 0)
        assert all(event["status"] == 200 for event in list_requests(proxy, 0, 5))
        time.sleep(REFILL_SECONDS)
        proxy.allow(1, port)
        proxy.ready(2, 2)
        proxy.replies(1, 2, changed=True)
        assert all(event["status"] == 304 for event in proxy.list_reads(1, 5))
        time.sleep(REFILL_SECONDS)

        proxy.allow(3, port)
        proxy.allow(2, port)
        deadline = time.monotonic() + 5
        while pending_waiters(port) != 5:
            assert time.monotonic() < deadline, "Five Watch requests did not register before the save"
            time.sleep(0.01)
        write = save(port, 2)
        write_json(run / "save.json", write)
        stages = inspect_cohort(run, proxy, clients, server_log, 2, port, before, baseline=baseline)
        assert stages["watch-poll"] > 0 and stages["watch-poll"] == sum(stages.values()), stages
        proxy.replies(2, 3, changed=True)
        assert all(event["status"] == 200 for event in proxy.list_reads(2, 5))
        assert len(proxy.arrivals[3]) == 5 and all(event["since"] == 3 for event in proxy.arrivals[3].values())
        assert all(event["status"] in (200, 429) for event in proxy.requests
                   if event["path"] == WATCH and event["round"] == 3)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", action="store_true", help="Expect a previous CLI without the new 429 hints")
    args = parser.parse_args()
    parent = ROOT / "docs/delete/Config-Plan60"
    parent.mkdir(parents=True, exist_ok=True)
    run = Path(tempfile.mkdtemp(prefix="mysql-watch-rate-limit-hints-", dir=parent))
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
        server.command.append("--logging.level.com.example.configcenter.web.RateLimitInterceptor=DEBUG")
        cli_env = {**environment, "JAVA_TOOL_OPTIONS": environment["JAVA_TOOL_OPTIONS"]
                   + " -XX:ActiveProcessorCount=2 -Xms32m -Xmx192m"}
        with server.serving(90) as port:
            save(port, 1)
            post_scoped(port, CONFIGS, scope=SCOPE, api_key=FIXTURE_KEY, key=REFERENCE, value="stable").expect()
            post_scoped(port, FEATURES, scope=SCOPE, api_key=FIXTURE_KEY,
                        name="smoke-feature", enabled=True, rolloutPercentage=0, allowlist=[USER]).expect()
            seeded = check_sql(sql, 1)
            cold_start(run / "cold-start", java, cli_env, port, server.log, baseline=args.baseline)
            assert check_sql(sql, 1) == seeded
            write_json(run / "sql-after-cold-start.json", seeded)
            first_refresh(run / "first-refresh", java, cli_env, port, server.log, baseline=args.baseline)
            after_refresh = check_sql(sql, 1)
            assert after_refresh == seeded
            write_json(run / "sql-after-first-refresh.json", after_refresh)
            next_poll(run / "next-poll", java, cli_env, port, server.log, baseline=args.baseline)
            write_json(run / "sql-after-save.json", check_sql(sql, 2))
    print("All CLI scenarios passed and the private MySQL instance stopped.", flush=True)


if __name__ == "__main__":
    main()
