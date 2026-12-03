"""Verify a manual CLI restart after each kind of Watch 429 on private MySQL."""
from concurrent.futures import ThreadPoolExecutor
import hashlib
from pathlib import Path
import tempfile
import time

from identity_upgrade import private_mysql, wait_until
from jar_process import resolve_java
from mysql_watch_default_limits import ORDINARY_LIMIT, REFILL_SECONDS, WAITING_LIMIT, verify_reason
from mysql_watch_recheck_load import WATCH, trace_proxy
from mysql_watch_restart import FIXTURE_KEY, server_process, sql_snapshot, watch_environment
from mysql_watch_silent_switch import cache_entry
from standalone_cli import (CACHE_FILE, CLIENT_JAR, EXPORT_IDS, check_export_batch, client_command, config_value,
                            export_session, pending_waiters, post_scoped, wait_for_watch_progress)
from watch_capacity import finish_watch, open_watch, watch_route
from watch_rate_limit import METRICS, observe
from write_outcome import CONFIGS, JAR, ROOT, request
from write_receipt_restore import instance_identity, write_json


SCOPE = {"app": "watch-manual-restart", "env": "dev"}
KEY = "batch.limit"
CLIENT = "exporter"
LIMITS = {1: 10, 2: 7, 3: 12, 4: 8}


def rows(version):
    return [(KEY, version, str(LIMITS[version]))]


def save(port, version):
    intent = {"expectedVersion": version - 1} if version > 1 else {}
    reply = post_scoped(port, CONFIGS, scope=SCOPE, api_key=FIXTURE_KEY, key=KEY,
                        value=str(LIMITS[version]), **intent)
    assert config_value(reply.expect()) == (version, str(LIMITS[version])), reply
    return {"status": reply.status, "trace": reply.trace, "version": version}


def read_sql(sql, version):
    snapshot = sql_snapshot(sql, scope=SCOPE)
    assert [(key, int(ver), value) for _, key, ver, value, *_ in snapshot["current"]] == rows(version)
    (owner, *_), = snapshot["current"]
    assert [row[:4] for row in snapshot["history"]] == [
        [owner, KEY, str(ver), str(LIMITS[ver])] for ver in range(version, 0, -1)]
    assert [int(row[0]) for row in snapshot["revision"]] == [version]
    assert [row[0] for row in snapshot["flyway"]] == ["1", "2", "3", "4", "5"]
    assert all(row[2] == "1" for row in snapshot["flyway"])
    assert sql.select("SELECT COUNT(*) FROM write_receipt") == [["0"]]
    return snapshot


def wait_for_slots(port, count):
    wait_until(lambda: pending_waiters(port) == count, 6, f"{count} pending Watch requests")


def watch_round(child, events, number, version, source):
    return wait_for_watch_progress(
        child, events, f"Watch round {number} complete:",
        f"observedRevision={version}, confirmedCursor={version}, pendingSync=false, source={source}")


def export_version(child, events, label, version):
    check_export_batch(child, events, label, {"version": version, "ids": EXPORT_IDS[:LIMITS[version]]})


def reject_watch(proxy, child, port, version, server_log, reason):
    proxy.allow(2, port)
    # Keep stdin open until the real HTTP 429 ends the process.
    assert child.wait(20) == 1, child.log
    failure = proxy.requests[-1]
    assert (failure["round"], failure["path"], failure["status"]) == (2, WATCH, 429), failure
    output = child.log.read_text(encoding="utf-8")
    ending, = [line for line in output.splitlines() if line.startswith("Watch ended:")]
    assert ending == (f"Watch ended: reason=terminal-error, observedRevision={version}, confirmedCursor={version}, "
                      f"pendingSync=false, source=etag-304, failure=HTTP_429_TOO_MANY_REQUESTS, "
                      f"traceId={failure['trace']}, failureStage=watch-poll"), ending
    assert "HTTP 429 while waiting for configuration changes." in output
    assert "WARN: Watch recovery pending" not in output
    return verify_reason(server_log, failure["trace"], reason)


def cause_rejection(proxy, child, port, version, server_log, *, capacity):
    before = observe(port)
    assert before[2:] == (0, 0), before
    if capacity:
        trace = "manual-restart-slot"
        with open_watch(port, SCOPE, trace, since=version, timeout=6) as holder:
            wait_for_slots(port, 1)
            reason = reject_watch(proxy, child, port, version, server_log, WAITING_LIMIT)
            during = observe(port)
            assert during == (before[0], before[1] + 1, 1, 1), during
            finish_watch(holder, trace, changed=False, revision=version)
    else:
        time.sleep(REFILL_SECONDS)
        route = watch_route(SCOPE, since=0)
        # These five ordinary observations have a newer revision to report immediately.
        with ThreadPoolExecutor(max_workers=5) as peers:
            replies = list(peers.map(lambda _: request(port, "GET", route), range(5)))
        assert all(reply.expect() == {"changed": True, "latestVersion": version} for reply in replies)
        reason = reject_watch(proxy, child, port, version, server_log, ORDINARY_LIMIT)
        during = observe(port)
        assert during == (before[0] + 1, before[1], 0, 0), during
    after = observe(port)
    assert after == (*during[:2], 0, 0), after
    return {"log": reason, "before": dict(zip(METRICS, before)), "during": dict(zip(METRICS, during)),
            "after": dict(zip(METRICS, after))}


def transfers(events):
    return [(event["path"], event["status"]) for event in events]


def exercise(run, java, env, port, sql, server_log, *, capacity):
    run.mkdir()
    before_run, after_run, home = (run / name for name in ("before", "restart", "home"))
    for directory in before_run, after_run, home:
        directory.mkdir()
    cache = home / CACHE_FILE
    original = 3 if capacity else 1
    current = original if capacity else original + 1
    seeded = read_sql(sql, original)
    write_json(run / "sql-before.json", seeded)
    with trace_proxy(run, [CLIENT], port) as proxy:
        command = client_command(java, CLIENT_JAR, proxy.server_port, prefix=f"/{CLIENT}", scope=SCOPE, home=home)
        command.append("--demo.watch.readTimeoutMarginMs=12000")
        proxy.allow(1, port)
        with export_session(command, before_run, env, key=KEY, exit_code=1) as (client, events):
            watch_round(client, events, 1, original, "etag-304")
            proxy.ready(2, original)
            export_version(client, events, "Before the rejection", original)
            cached = cache.read_bytes()
            old_tag, cached_rows = cache_entry(cache)
            assert cached_rows == rows(original)
            first_pid = client.process.pid
            refusal = cause_rejection(proxy, client, port, original, server_log, capacity=capacity)

        assert cache.read_bytes() == cached
        assert transfers(proxy.requests) == [(CONFIGS, 200), (WATCH, 200), (CONFIGS, 304), (WATCH, 429)]
        assert read_sql(sql, original) == seeded, "The rejected CLI must leave MySQL unchanged"
        offset = len(proxy.requests)
        missed_write = None if capacity else save(port, current)
        write_json(run / "sql-before-restart.json", read_sql(sql, current))
        time.sleep(REFILL_SECONDS)
        proxy.allow(3, port)
        with export_session(command, after_run, env, key=KEY) as (client, events):
            second_pid = client.process.pid
            assert second_pid != first_pid
            watch_round(client, events, 1, current, "etag-304")
            assert proxy.arrivals[3][CLIENT]["since"] == 0
            proxy.ready(4, current)
            new_tag, current_rows = cache_entry(cache)
            assert current_rows == rows(current)
            assert (new_tag == old_tag) == capacity
            if capacity:
                assert cache.read_bytes() == cached
            export_version(client, events, "Immediately after manual restart", current)

            proxy.allow(4, port)
            wait_for_slots(port, 1)
            next_write = save(port, current + 1)
            watch_round(client, events, 2, current + 1, "http-200")
            proxy.ready(5, current + 1)
            export_version(client, events, "After one more save", current + 1)
            assert cache_entry(cache)[1] == rows(current + 1)

        recovered = proxy.requests[offset:]
        initial_status = 304 if capacity else 200
        assert transfers(recovered) == [(CONFIGS, initial_status), (WATCH, 200), (CONFIGS, 304),
                                        (WATCH, 200), (CONFIGS, 200)], recovered
        assert [event["validator"] for event in recovered if event["path"] == CONFIGS] == [old_tag, new_tag, new_tag]
        assert observe(port) == tuple(refusal["after"].values()) and not proxy.errors

    write_json(run / "sql-after.json", read_sql(sql, current + 1))
    write_json(run / "result.json", {"first_pid": first_pid, "new_pid": second_pid, "rejection": refusal,
                                    "restart_status": initial_status, "offline_save": missed_write,
                                    "next_save": next_write, "export_counts": [LIMITS[original], LIMITS[current],
                                                                              LIMITS[current + 1]]})
    print(f"{run.name}: 429 then manual restart {initial_status}; "
          f"export counts {LIMITS[original]} / {LIMITS[current]} / {LIMITS[current + 1]}.", flush=True)


def main():
    parent = ROOT / "docs/delete/Config-Plan61"
    parent.mkdir(parents=True, exist_ok=True)
    run = Path(tempfile.mkdtemp(prefix="mysql-watch-manual-restart-", dir=parent))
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
        server.command.extend(("--config-watch.max-pending-per-namespace=1",
                               "--logging.level.com.example.configcenter.web.RateLimitInterceptor=DEBUG",
                               "--logging.level.com.example.configcenter.service.ConfigWatchNotifier=DEBUG"))
        with server.serving(90) as port:
            save(port, 1)
            exercise(run / "rate-limit", java, environment, port, sql, server.log, capacity=False)
            exercise(run / "waiting-slot", java, environment, port, sql, server.log, capacity=True)
    print("Both manual restarts passed and the private MySQL instance stopped.", flush=True)


if __name__ == "__main__":
    main()
