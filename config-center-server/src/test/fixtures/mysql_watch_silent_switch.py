"""Measure quiet Watch cutover and conditional recheck costs on two private MySQL instances."""
import argparse
from contextlib import closing, contextmanager
from functools import partial
import hashlib
from http.client import HTTPConnection
from http.server import ThreadingHTTPServer
import json
from pathlib import Path
import shutil
import tempfile
import threading
import time
from urllib.parse import parse_qs, urlencode, urlsplit

from identity_upgrade import CliProxy, backup, private_mysql, restore, wait_until
from jar_process import resolve_java
from mysql_watch_restart import (FIXTURE_KEY, LIMIT, config_rows, server_process, sql_snapshot,
                                 watch_environment, watch_process)
from mysql_watch_restore import BACKED_UP, LATER, NEXT, SCOPE, capture, receipts
from standalone_cli import (CACHE_FILE, CLIENT_JAR, EXPORT_IDS, FEATURES, USER, check_export_batch, client_command,
                            config_value, export_session, pending_waiters, post_scoped, wait_for_confirmed_round,
                            wait_for_watch_progress)
from write_outcome import CONFIGS, JAR, ROOT
from write_receipt_restore import instance_identity, write_json


WATCH = CONFIGS + "/watch"
IDLE_ROUNDS = 8
WATCH_TIMEOUT = 2
INTERVALS = (1, 2, 4)
RESTORED = {**NEXT, LIMIT: LATER[LIMIT]}
RECHECK_RESTORED = {**RESTORED, LIMIT: [(2, "12"), *BACKED_UP[LIMIT]]}
RECHECK_UPDATED = {**RECHECK_RESTORED, LIMIT: [(3, "8"), *RECHECK_RESTORED[LIMIT]]}


class SilentSwitchProxy(CliProxy):
    def do_GET(self):
        proxy = self.server
        route = urlsplit(self.path)
        if (route.path == CONFIGS and proxy.disconnect_at is not None
                and len(proxy.watch_routes) >= proxy.disconnect_at and not proxy.reconnected.is_set()):
            proxy.reads.append((CONFIGS, parse_qs(route.query), self.headers.get("If-None-Match"), "closed"))
            self.close_connection = True
            return
        super().do_GET()

    def should_block(self, path):
        if path == WATCH:
            if len(self.server.watch_routes) == self.server.switch_idle:
                self.server.upstream = self.server.restored_port
                self.server.switched_at = time.monotonic()
            self.server.watch_routes.append(self.server.upstream)
        return False


@contextmanager
def switch_proxy(source_port, restored_port, switch_idle, *, disconnect_at=None):
    with ThreadingHTTPServer(("127.0.0.1", 0), SilentSwitchProxy) as proxy:
        proxy.daemon_threads = False
        proxy.upstream, proxy.restored_port = source_port, restored_port
        proxy.switch_idle, proxy.watch_routes, proxy.reads = switch_idle, [], []
        proxy.disconnect_at, proxy.reconnected = disconnect_at, threading.Event()
        worker = threading.Thread(target=proxy.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        worker.start()
        try:
            yield proxy
        finally:
            proxy.shutdown()
            worker.join()


def conditional_list(port, validator=None):
    with closing(HTTPConnection("127.0.0.1", port, timeout=5)) as connection:
        connection.request("GET", f"{CONFIGS}?{urlencode(SCOPE)}",
                           headers={"If-None-Match": validator} if validator else {})
        response = connection.getresponse()
        return response.status, response.getheader("ETag"), response.read()


def latest(histories):
    return [(key, *history[0]) for key, history in histories.items()]


def measure_check(port, switched_at, idle, tag, expected, switched, previous):
    status, returned_tag, body = conditional_list(port, tag)
    elapsed = round(time.monotonic() - switched_at, 3) if switched else None
    first_changed = switched and all(check["status"] == 304 for check in previous)
    if first_changed:
        assert status == 200 and returned_tag and returned_tag != tag, (status, returned_tag, tag)
        payload = json.loads(body)
        assert payload["code"] == 0 and config_rows(payload["data"]) == expected, payload
    else:
        assert (status, returned_tag, body) == (304, tag, b""), (status, returned_tag, body)
    previous.append({"idle_round": idle, "database": "restored" if switched else "source",
                     "status": status, "body_bytes": len(body), "seconds_after_switch": elapsed,
                     "sent_etag": tag, "returned_etag": returned_tag})
    return returned_tag


def measure_trial(run, java, environment, source_port, target_port, switch_idle, *, write_after_idle):
    run.mkdir()
    old_rows, restored_rows = latest(LATER), latest(RESTORED)
    rounds = 1 + IDLE_ROUNDS + int(write_after_idle)
    status, source_tag, body = conditional_list(source_port)
    assert status == 200 and source_tag and config_rows(json.loads(body)["data"]) == old_rows, body
    tags = dict.fromkeys(INTERVALS, source_tag)
    checks = {interval: [] for interval in INTERVALS}
    cache_file = run / "client" / CACHE_FILE
    idle_seconds = []
    with switch_proxy(source_port, target_port, switch_idle) as proxy:
        with watch_process(java, run, watch_environment(environment, run), proxy.server_port,
                           scope=SCOPE, rounds=rounds, timeout=WATCH_TIMEOUT) as client:
            with client.log.open("rb") as events:
                progress = "observedRevision=4, confirmedCursor=4, pendingSync=false, source=etag-304"
                wait_for_watch_progress(client, events, f"Watch round 1/{rounds} complete:", progress)
                cached = cache_file.read_bytes()
                entry, = json.loads(cached).values()
                assert entry["etag"] == source_tag and config_rows(json.loads(entry["body"])["data"]) == old_rows
                for idle in range(1, IDLE_ROUNDS + 1):
                    wait_for_watch_progress(client, events, f"Watch round {idle + 1}/{rounds} complete:", progress)
                    assert cache_file.read_bytes() == cached, f"Cache changed in idle round {idle}"
                    port = proxy.watch_routes[idle]
                    switched = idle >= switch_idle
                    assert port == (target_port if switched else source_port), proxy.watch_routes
                    idle_seconds.append(round(time.monotonic() - proxy.switched_at, 3) if switched else None)
                    for interval in INTERVALS:
                        if idle % interval == 0:
                            tags[interval] = measure_check(port, getattr(proxy, "switched_at", None), idle,
                                                           tags[interval], restored_rows, switched, checks[interval])

            if write_after_idle:
                wait_until(lambda: pending_waiters(target_port) == 1, WATCH_TIMEOUT, "the last quiet Watch")
                saved = post_scoped(target_port, CONFIGS, scope=SCOPE, api_key=FIXTURE_KEY, key=LIMIT,
                                    value="30", expectedVersion=2).expect()
                assert config_value(saved) == (3, "30"), saved
                final_rows = latest({**RESTORED, LIMIT: [(3, "30"), *RESTORED[LIMIT]]})
                assert wait_for_confirmed_round(client, target_port, 5, final_rows, rounds=rounds,
                                                round_number=rounds) == "http-200"
                entry, = json.loads(cache_file.read_bytes()).values()
                assert config_rows(json.loads(entry["body"])["data"]) == final_rows, entry
            assert client.wait(20) == 0, client.log

    write_json(run / "proxy-requests.json", proxy.reads)
    expected_revisions = ["0"] + ["4"] * (rounds - 1)
    assert [(query["sinceVersion"], status) for path, query, _, status in proxy.reads if path == WATCH] == [
        ([str(revision)], 200) for revision in expected_revisions], proxy.reads
    expected = [(CONFIGS, 200), (WATCH, 200), (CONFIGS, 304)] + [(WATCH, 200)] * IDLE_ROUNDS
    if write_after_idle:
        expected += [(WATCH, 200), (CONFIGS, 200)]
    assert [(path, status) for path, _, _, status in proxy.reads] == expected + [(FEATURES + "/evaluate", 200)]
    output = client.log.read_text(encoding="utf-8")
    assert output.count("watch result: changed=false, latestVersion=4,") == IDLE_ROUNDS, client.log
    assert "WARN: Watch recovery pending" not in output and "recoveryElapsedMs=" not in output, client.log
    assert pending_waiters(source_port) == pending_waiters(target_port) == 0
    for interval, probes in checks.items():
        assert len(probes) == IDLE_ROUNDS // interval, probes
        detected, = (probe for probe in probes if probe["status"] == 200)
        print(f"{run.name}, switch at idle {switch_idle}, recheck every {interval}: {len(probes)} GET, "
              f"detected after {detected['seconds_after_switch']:.3f}s; unchanged CLI cache for "
              f"{idle_seconds[-1]:.3f}s.", flush=True)
    result = {"switch_idle_round": switch_idle, "watch_timeout_seconds": WATCH_TIMEOUT,
              "watch_routes": proxy.watch_routes, "idle_round_seconds_after_switch": idle_seconds,
              "conditional_checks": checks, "final_write": write_after_idle}
    write_json(run / "results.json", result)
    return result


def cache_entry(cache_file):
    entry, = json.loads(cache_file.read_bytes()).values()
    return entry["etag"], config_rows(json.loads(entry["body"])["data"])


def check_default_cli(run, java, environment, source_port, target_port):
    run.mkdir()
    with switch_proxy(source_port, target_port, switch_idle=1) as proxy:
        with watch_process(java, run, watch_environment(environment, run), proxy.server_port,
                           scope=SCOPE, rounds=3, timeout=WATCH_TIMEOUT) as client:
            assert client.wait(35) == 0, client.log
    write_json(run / "proxy-requests.json", proxy.reads)
    assert proxy.watch_routes == [source_port, target_port, target_port]
    assert [(path, status) for path, _, _, status in proxy.reads] == [
        (CONFIGS, 200), (WATCH, 200), (CONFIGS, 304), (WATCH, 200), (WATCH, 200), (FEATURES + "/evaluate", 200)]
    assert cache_entry(run / "client" / CACHE_FILE)[1] == latest(LATER)
    print("Default CLI: two quiet polls after cutover, zero list GETs in those polls, old value retained.", flush=True)


def check_enabled_export(run, java, environment, source_port, target_port):
    run.mkdir()
    client_jar = run / CLIENT_JAR.name
    shutil.copyfile(CLIENT_JAR, client_jar)
    cache_file = run / CACHE_FILE
    with switch_proxy(source_port, target_port, switch_idle=3, disconnect_at=7) as proxy:
        command = client_command(java, client_jar, proxy.server_port, scope=SCOPE)
        command.append("--demo.watch.recheckOnIdle=true")
        with export_session(command, run, watch_environment(environment, run), key=LIMIT) as (client, events):
            at_four = "observedRevision=4, confirmedCursor=4, pendingSync=false"
            wait_for_watch_progress(client, events, "Watch round 1 complete:", at_four + ", source=etag-304")
            source_bytes = cache_file.read_bytes()
            old_tag, old_rows = cache_entry(cache_file)
            assert old_rows == latest(LATER)
            check_export_batch(client, events, "Source database", {"version": 2, "ids": EXPORT_IDS})

            wait_for_watch_progress(client, events, "Watch round 3 complete:", at_four + ", source=etag-304")
            assert cache_file.read_bytes() == source_bytes
            wait_for_watch_progress(client, events, "Watch round 5 complete:", at_four + ", source=http-200")
            switch_seconds = round(time.monotonic() - proxy.switched_at, 3)
            restored_bytes = cache_file.read_bytes()
            new_tag, new_rows = cache_entry(cache_file)
            assert new_tag != old_tag and new_rows == latest(RECHECK_RESTORED), new_rows
            restored_batch = {"version": 2, "ids": EXPORT_IDS[:12]}
            check_export_batch(client, events, "After silent switch at the same revision", restored_batch)

            wait_for_watch_progress(client, events, "WARN: Watch recovery pending (watch refresh):",
                                    "observedRevision=4, confirmedCursor=4, pendingSync=true, source=stale-cache")
            assert cache_file.read_bytes() == restored_bytes
            check_export_batch(client, events, "While the list connection is closed", restored_batch)
            proxy.reconnected.set()
            recovered = wait_for_watch_progress(client, events, "Watch round 7 complete:",
                                                at_four + ", source=etag-304")
            assert "recoveryElapsedMs=" in recovered and cache_file.read_bytes() == restored_bytes

            wait_for_watch_progress(client, events, "Watch round 8 complete:", at_four)
            saved = post_scoped(target_port, CONFIGS, scope=SCOPE, api_key=FIXTURE_KEY, key=LIMIT,
                                value="8", expectedVersion=2).expect()
            assert config_value(saved) == (3, "8"), saved
            at_five = "observedRevision=5, confirmedCursor=5, pendingSync=false, source=http-200"
            wait_for_watch_progress(client, events, "Watch round 9 complete:", at_five)
            check_export_batch(client, events, "After one ordinary write", {"version": 3, "ids": EXPORT_IDS[:8]})
            wait_for_watch_progress(client, events, "Watch round 10 complete:", at_five)
            assert cache_entry(cache_file)[1] == latest(RECHECK_UPDATED)

    write_json(run / "proxy-requests.json", proxy.reads)
    closed = sum(1 for _, _, _, status in proxy.reads if status == "closed")
    assert closed > 0, proxy.reads
    watch, downloaded, matched = (WATCH, 200), (CONFIGS, 200), (CONFIGS, 304)
    expected = [
        downloaded, watch, matched, watch, watch, matched, watch, watch, downloaded,
        watch, watch, *([(CONFIGS, "closed")] * closed), matched, watch, watch, downloaded, watch,
    ]
    trace = proxy.reads[:len(expected)]
    assert [(path, status) for path, _, _, status in trace] == expected, proxy.reads
    assert [query["sinceVersion"] for path, query, _, _ in trace if path == WATCH] == (
        [["0"]] + [["4"]] * 8 + [["5"]])
    assert [tag for path, _, tag, _ in trace if path == CONFIGS] == (
        [None, old_tag, old_tag, old_tag] + [new_tag] * (closed + 2))
    assert proxy.watch_routes[:10] == [source_port] * 3 + [target_port] * 7
    assert pending_waiters(source_port) == pending_waiters(target_port) == 0
    write_json(run / "results.json", {"seconds_after_switch": switch_seconds, "closed_list_connections": closed,
                                    "exported_record_counts": [len(EXPORT_IDS), 12, 12, 8]})
    print(f"Enabled CLI: new cache after {switch_seconds:.3f}s at revision 4, then {closed} closed connections "
          "and a 304 within one round. Ordinary write confirmed revision 5; export exited 0.", flush=True)


def exercise(run, source, source_env, target, target_env, *, check_cli):
    java = resolve_java()
    original = server_process(java, run, watch_environment(source_env, run), "source-server", scope=SCOPE)
    restored = server_process(java, run, watch_environment(target_env, run), "restored-server", scope=SCOPE)
    with original.serving(80) as source_port:
        save = partial(post_scoped, source_port, scope=SCOPE, api_key=FIXTURE_KEY)
        for key, history in BACKED_UP.items():
            version, value = history[0]
            assert config_value(save(CONFIGS, key=key, value=value).expect()) == (version, value)
        save(FEATURES, name="smoke-feature", enabled=True, rolloutPercentage=0, allowlist=[USER]).expect()
        before_backup = capture(run, "source-before-backup", source_port, source, BACKED_UP, 2)
        assert target.select("SHOW TABLES") == []
        dump = run / "source.sql"
        backup(source, dump)
        restore(target, dump)
        imported = sql_snapshot(target, scope=SCOPE)
        assert imported == {**before_backup["sql"], "database": imported["database"]}, imported
        write_json(run / "target-after-import.json", imported)

        for key, history in LATER.items():
            version, value = history[0]
            assert config_value(save(CONFIGS, key=key, value=value, expectedVersion=1).expect()) == (version, value)
        source_before = capture(run, "source-before-idle", source_port, source, LATER, 4)
        with restored.serving(80) as target_port:
            save = partial(post_scoped, target_port, scope=SCOPE, api_key=FIXTURE_KEY)
            restored_history = RECHECK_RESTORED if check_cli else RESTORED
            for key, history in restored_history.items():
                version, value = history[0]
                assert config_value(save(CONFIGS, key=key, value=value, expectedVersion=1).expect()) == (version, value)
            target_before = capture(run, "target-before-idle", target_port, target, restored_history, 4)
            if check_cli:
                check_default_cli(run / "default", java, source_env, source_port, target_port)
                assert capture(run, "target-after-default", target_port, target, restored_history, 4) == target_before
                check_enabled_export(run / "enabled", java, source_env, source_port, target_port)
                final_history = RECHECK_UPDATED
            else:
                trials = []
                for number, switch_idle in enumerate((1, 4, 1), start=1):
                    trials.append(measure_trial(run / f"trial-{number}", java, source_env, source_port, target_port,
                                                switch_idle, write_after_idle=number == 3))
                    if number < 3:
                        target_after = capture(run, f"target-after-trial-{number}", target_port, target, RESTORED, 4)
                        assert target_after == target_before
                final_history = {**RESTORED, LIMIT: [(3, "30"), *RESTORED[LIMIT]]}
                write_json(run / "summary.json", trials)
            after_write = capture(run, "target-after-write", target_port, target, final_history, 5)
            assert after_write["receipts"] == target_before["receipts"] == {}
        assert capture(run, "source-after-switch", source_port, source, LATER, 4) == source_before
        assert receipts(source) == {}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check-cli", action="store_true", help="Check the packaged opt-in and its default-off control")
    args = parser.parse_args()
    parent = ROOT / "docs/delete" / ("Config-Plan57" if args.check_cli else "Config-Plan56")
    parent.mkdir(parents=True, exist_ok=True)
    run = Path(tempfile.mkdtemp(prefix="mysql-watch-silent-switch-", dir=parent))
    print(f"Evidence: {run}", flush=True)
    artifacts = {}
    for label, artifact in (("server", JAR), ("client", CLIENT_JAR)):
        with artifact.open("rb") as file:
            artifacts[label] = hashlib.file_digest(file, "sha256").hexdigest()
    write_json(run / "artifacts.json", artifacts)
    source_dir, target_dir = run / "source-db", run / "target-db"
    with private_mysql(source_dir) as (source, source_env, _), private_mysql(target_dir) as (target, target_env, _):
        original = instance_identity(source, source_env, source_dir)
        restored = instance_identity(target, target_env, target_dir)
        assert all(original[key] != restored[key] for key in ("port", "server_uuid"))
        write_json(run / "mysql-instances.json", {"source": original, "restored": restored})
        exercise(run, source, source_env, target, target_env, check_cli=args.check_cli)
    trials = "Opt-in acceptance" if args.check_cli else "Three trials"
    print(f"{trials} passed and both private MySQL instances stopped.", flush=True)


if __name__ == "__main__":
    main()
