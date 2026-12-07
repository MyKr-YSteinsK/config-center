"""Watch five packaged CLI clients reconnect together with the default rate limits."""

from contextlib import ExitStack
import json
from pathlib import Path
import tempfile
import time
from urllib.parse import urlencode

from identity_upgrade import wait_until
from jar_process import resolve_java
from mysql_watch_default_limits import ORDINARY_LIMIT, REFILL_SECONDS, list_requests, verify_reason
from mysql_watch_recheck_load import start_cli, trace_proxy
from mysql_watch_restart import LIMIT, MODE, check_snapshot
from standalone_cli import (
    CACHE_FILE, CLIENT_JAR, FEATURES, SCOPE, USER, config_value, local_h2_process, post_scoped,
    print_jar_hashes, wait_for_watch_progress,
)
from watch_rate_limit import METRICS, observe
from write_diagnostics import assert_closed
from write_outcome import CONFIGS, JAR, ROOT, request
from write_receipt_restore import write_json


CLIENTS = tuple(f"cli-{index}" for index in range(1, 6))
START = {LIMIT: [(1, "10")], MODE: [(1, "normal")]}
LATEST = {LIMIT: [(2, "20"), *START[LIMIT]], MODE: [(2, "compact"), *START[MODE]]}
LIST = CONFIGS + "?" + urlencode(SCOPE)


def progress(child, prefix, marker):
    with child.log.open("rb") as lines:
        return wait_for_watch_progress(child, lines, prefix, marker)


def assert_cache(path, snapshot):
    (entry,) = json.loads(path.read_bytes()).values()
    assert json.loads(entry["body"])["data"] == snapshot["http"]["current"], path
    assert entry["etag"], path
    return entry["etag"]


def save(port, history):
    for name, [(version, value), *_] in history.items():
        expected = {"expectedVersion": version - 1} if version > 1 else {}
        reply = post_scoped(port, CONFIGS, key=name, value=value, **expected).expect()
        assert config_value(reply) == (version, value), reply


def exercise(port, run, java, env, log, *, competing_reads):
    save(port, START)
    post_scoped(port, FEATURES, name="smoke-feature", enabled=True, rolloutPercentage=0, allowlist=[USER]).expect()
    initial = check_snapshot(port, None, START, 2, scope=SCOPE)
    before = observe(port)
    assert before == (0, 0, 0, 0), before
    # The independent initial read used one list token. Refill the default quota before startup.
    time.sleep(REFILL_SECONDS)

    with trace_proxy(run, CLIENTS, port) as proxy, ExitStack() as children:
        clients = {name: start_cli(children, run, java, env, proxy, name, False, 3, scope=SCOPE, timeout_seconds=3)
                   for name in CLIENTS}
        proxy.ready(1, 0)
        assert all(event["status"] == 200 for event in list_requests(proxy, 0, len(CLIENTS)))
        time.sleep(REFILL_SECONDS)
        with proxy.condition:
            proxy.disconnect_since = 2
        proxy.allow(1, port)
        old_bytes, old_etags = {}, {}
        for name, child in clients.items():
            warning = progress(child, "WARN: Watch recovery pending (watch poll):",
                               "observedRevision=2, confirmedCursor=2, pendingSync=false, source=etag-304")
            assert "Network request failed after 3 attempts" in warning, warning
            cache = run / name / CACHE_FILE
            old_etags[name] = assert_cache(cache, initial)
            old_bytes[name] = cache.read_bytes()

        save(port, LATEST)
        during = check_snapshot(port, None, LATEST, 4, scope=SCOPE)
        assert all((run / name / CACHE_FILE).read_bytes() == raw for name, raw in old_bytes.items())
        assert observe(port) == before
        # The independent snapshot used list, Watch, and save routes. Refill before the synchronized retry.
        time.sleep(REFILL_SECONDS)
        with proxy.condition:
            assert {event["client"] for event in proxy.disconnects} == set(CLIENTS)
            proxy.disconnect_since = None
            proxy.held_lists.add(2)
        proxy.ready(2, 2)
        proxy.allow(2, port)
        with proxy.condition:
            proxy.wait_for(lambda: proxy.list_arrivals[2] == set(CLIENTS), "all reconnect list requests")
        proxy.replies(2, 4, changed=True)

        readers = [request(port, "GET", LIST) for _ in range(competing_reads)]
        assert all(reader.expect() == during["http"]["current"] for reader in readers)
        with proxy.condition:
            proxy.held_lists.remove(2)
            proxy.condition.notify_all()
            proxy.wait_for(lambda: sum(row["path"] == CONFIGS and row["round"] == 2 for row in proxy.requests)
                           == len(CLIENTS), "all list responses")
        replies = [row for row in proxy.requests if row["path"] == CONFIGS and row["round"] == 2]
        assert {row["client"] for row in replies} == set(CLIENTS)
        assert all(row["status"] in (200, 429) and row["validator"] == old_etags[row["client"]] for row in replies)
        blocked = {row["client"]: row["trace"] for row in replies if row["status"] == 429}
        # Refill runs continuously. The number denied in the pressure wave depends on actual timing.
        assert len(blocked) <= competing_reads, blocked
        live = set(CLIENTS) - blocked.keys()
        assert set(proxy.ready(3, 4, count=len(live))) == live
        time.sleep(REFILL_SECONDS)
        proxy.allow(3, port)
        held = (before[0] + len(blocked), before[1], len(live), 1)
        wait_until(lambda: observe(port) == held, 5, "the recovered clients to occupy Watch slots")
        client_results = {}
        for name, child in clients.items():
            code = child.wait(15)
            cache = run / name / CACHE_FILE
            if name in blocked:
                line = progress(child, "Watch ended:", "reason=terminal-error")
                assert code == 1 and "failureStage=watch-refresh" in line and f"traceId={blocked[name]}" in line
                assert "confirmedCursor=2" in line and cache.read_bytes() == old_bytes[name], line
                verify_reason(log, blocked[name], ORDINARY_LIMIT)
            else:
                assert code == 0
                progress(child, "Watch ended:", "confirmedCursor=4, pendingSync=false")
                assert assert_cache(cache, during) != old_etags[name]
            client_results[name] = {"exit": code, "confirmedRevision": 2 if name in blocked else 4}
        wait_until(lambda: observe(port) == (len(blocked), 0, 0, 0), 5, "all Watch slots to be released")
        assert not proxy.errors, proxy.errors
    assert_closed(proxy.server_port)
    assert check_snapshot(port, None, LATEST, 4, scope=SCOPE) == during
    write_json(run / "result.json", {"competingReaders": [reader.trace for reader in readers], "blocked": blocked,
                                    "clients": client_results, "metricsAtWait": dict(zip(METRICS, held)),
                                    "metricsAfter": dict(zip(METRICS, observe(port))), "state": during})
    print(f"{run.name}: {len(live)}/5 recovered, {len(blocked)} ordinary rejections, no remaining waiters.", flush=True)


def main():
    if not __debug__ or not JAR.is_file() or not CLIENT_JAR.is_file():
        raise SystemExit("Build both JARs and run with Python assertions enabled.")
    target = ROOT / "target"
    target.mkdir(exist_ok=True)
    root = Path(tempfile.mkdtemp(prefix="watch-group-recovery-", dir=target))
    print(f"Evidence: {root}", flush=True)
    java = resolve_java()
    print_jar_hashes(CLIENT_JAR)
    for name, readers in (("five-clients", 0), ("two-extra-readers", 2)):
        run = root / name
        run.mkdir()
        server, env = local_h2_process(
            java, run, "--logging.level.org.springframework.web.servlet.DispatcherServlet=DEBUG",
            "--logging.level.com.example.configcenter.web.RateLimitInterceptor=DEBUG", rate_limited=True)
        with server.serving(80) as port:
            exercise(port, run, java, env, server.log, competing_reads=readers)
        assert_closed(port)
    print("PASS: both reconnect waves accounted for all clients and released their Watch slots.", flush=True)


if __name__ == "__main__":
    main()
