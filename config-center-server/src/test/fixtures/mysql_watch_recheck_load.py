"""Compare real CLI Watch clients with idle rechecks off and on against private MySQL."""
import argparse
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, closing, contextmanager
import hashlib
from http.client import HTTPConnection, HTTPException
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
from statistics import median
import subprocess
import tempfile
import threading
import time
from urllib.parse import parse_qs, urlsplit

from identity_upgrade import backup, private_mysql, restore
from jar_process import LoggedProcess, resolve_java
from mysql_watch_restart import FIXTURE_KEY, server_process, sql_snapshot, watch_environment
from mysql_watch_silent_switch import cache_entry
from standalone_cli import CACHE_FILE, CLIENT_JAR, FEATURES, USER, client_command, config_value, pending_waiters, post_scoped
from write_outcome import CONFIGS, JAR, ROOT
from write_receipt_restore import instance_identity, write_json


SCOPE = {"app": "watch-recheck-load", "env": "dev"}
WATCH, EVALUATE = CONFIGS + "/watch", FEATURES + "/evaluate"
WATCH_SECONDS = 1
QUIET_ROUNDS = 4
WRITE_KEY, MARKER = "live.value", "switch.marker"
SOURCE_VALUE, RESTORED_VALUE = "source", "target"
SEED = {**{f"fixed.{i:02d}": f"{i:02d}" + "x" * 766 for i in range(62)},
        WRITE_KEY: "00" + "x" * 766, MARKER: "backup"}


class TraceHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        traffic = self.server
        route = urlsplit(self.path)
        name, _, remainder = route.path.removeprefix("/").partition("/")
        path = "/" + remainder
        if name not in traffic.polls or path not in (CONFIGS, WATCH, EVALUATE):
            self.send_error(404)
            return
        query = parse_qs(route.query)
        validator = self.headers.get("If-None-Match")
        try:
            with traffic.condition:
                if path == WATCH:
                    since = int(query["sinceVersion"][0])
                    if since == traffic.disconnect_since:
                        traffic.disconnects.append({"client": name, "since": since})
                        self.close_connection = True
                        return
                    traffic.polls[name] += 1
                    traffic.arrivals[traffic.polls[name]][name] = {
                        "at": time.perf_counter(), "since": since}
                    traffic.condition.notify_all()
                poll = traffic.polls[name]
                if path == CONFIGS:
                    traffic.list_arrivals[poll].add(name)
                    traffic.condition.notify_all()
                traffic.wait_for(lambda: poll in traffic.routes, f"forwarding Watch round {poll}")
                if path == CONFIGS:
                    traffic.wait_for(lambda: name not in traffic.held_lists.get(poll, ()),
                                     f"forwarding list read for round {poll}")
                port = traffic.routes[poll]

            started = time.perf_counter()
            with closing(HTTPConnection("127.0.0.1", port, timeout=traffic.upstream_timeout)) as connection:
                connection.request("GET", f"{path}?{route.query}",
                                   headers={"If-None-Match": validator} if validator else {})
                response = connection.getresponse()
                status, headers, body = response.status, response.getheaders(), response.read()
                trace = response.getheader("X-Trace-Id")
            finished = time.perf_counter()
            data = None
            if path == WATCH and status == 200:
                data = json.loads(body)["data"]
            with traffic.condition:
                traffic.requests.append({"client": name, "round": poll, "path": path, "port": port,
                                         "status": status, "trace": trace, "validator": validator, "bytes": len(body),
                                         "data": data, "timeout": query.get("timeoutSeconds"),
                                         "started": started, "finished": finished})
                traffic.condition.notify_all()
                traffic.wait_for(lambda: path != WATCH or poll not in traffic.held,
                                 f"returning Watch round {poll}")
            self.send_response(status)
            for header, value in headers:
                if header.lower() in ("content-type", "etag", "x-trace-id"):
                    self.send_header(header, value)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)
        except (OSError, HTTPException, KeyError, ValueError, RuntimeError) as failure:
            with traffic.condition:
                if not traffic.stopping:
                    traffic.errors.append(f"{name} {route.path}: {failure}")
                    traffic.condition.notify_all()
            self.close_connection = True

    def log_message(self, *_):
        pass


class WatchTraffic(ThreadingHTTPServer):
    # Several clients can reach the same gate together.
    request_queue_size = 32
    daemon_threads = False

    def __init__(self, names, port, upstream_timeout):
        super().__init__(("127.0.0.1", 0), TraceHandler)
        self.condition = threading.Condition()
        self.upstream_timeout = upstream_timeout
        self.polls = dict.fromkeys(names, 0)
        self.list_arrivals = defaultdict(set)
        self.arrivals = defaultdict(dict)
        self.requests = []
        self.errors = []
        self.routes = {0: port}
        self.held = set()
        self.held_lists = {}
        self.stopping = False
        self.disconnect_since = None
        self.disconnects = []

    def wait_for(self, ready, label):
        self.condition.wait_for(lambda: self.stopping or self.errors or ready(), timeout=40)
        if self.stopping or self.errors or not ready():
            raise RuntimeError(f"{label}: arrived={dict(self.polls)}, errors={self.errors}")

    def ready(self, poll, since, *, count=None):
        expected = len(self.polls) if count is None else count
        with self.condition:
            self.wait_for(lambda: len(self.arrivals[poll]) == expected, f"clients at Watch round {poll}")
            arrivals = dict(self.arrivals[poll])
        assert {event["since"] for event in arrivals.values()} == {since}, arrivals
        return arrivals

    def allow(self, poll, port, *, hold=False):
        with self.condition:
            if hold:
                self.held.add(poll)
            self.routes[poll] = port
            stamp = time.perf_counter()
            self.condition.notify_all()
        return stamp

    def replies(self, poll, revision, *, changed=False, hold=False):
        with self.condition:
            # Requests for a prior round are complete once every client reaches the next gate.
            def watches():
                return [event for event in self.requests if event["round"] == poll and event["path"] == WATCH]
            if hold:
                self.wait_for(lambda: len(watches()) == len(self.polls), f"holding replies for Watch round {poll}")
            events = watches()
        assert {event["client"] for event in events} == set(self.polls) and len(events) == len(self.polls), events
        assert all(event["status"] == 200 and event["data"] == {"changed": changed, "latestVersion": revision}
                   for event in events), events

    def list_reads(self, poll, count):
        with self.condition:
            events = [event for event in self.requests if event["round"] == poll and event["path"] == CONFIGS]
        assert len(events) == count, events
        if count:
            assert {event["client"] for event in events} == set(self.polls), events
            assert all(event["validator"] and event["status"] in (200, 304) for event in events), events
        return events


@contextmanager
def trace_proxy(run, names, port, *, upstream_timeout=8):
    proxy = WatchTraffic(names, port, upstream_timeout)
    worker = threading.Thread(target=proxy.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
    worker.start()
    try:
        yield proxy
    finally:
        with proxy.condition:
            proxy.stopping = True
            proxy.condition.notify_all()
        proxy.shutdown()
        worker.join()
        proxy.server_close()
        write_json(run / "requests.json", proxy.requests)
        write_json(run / "watch-arrivals.json", proxy.arrivals)
        if proxy.disconnects:
            write_json(run / "disconnects.json", proxy.disconnects)


def start_cli(stack, run, java, env, proxy, name, enabled, rounds, *, scope=SCOPE, timeout_seconds=WATCH_SECONDS,
              restart=False, export_key=None):
    home = run / name
    if not restart:
        home.mkdir()
    command = client_command(java, CLIENT_JAR, proxy.server_port, prefix=f"/{name}", scope=scope, home=home)
    if timeout_seconds is not None:
        command.append(f"--demo.watch.timeoutSeconds={timeout_seconds}")
    command.extend((f"--demo.watch.rounds={rounds}", "--demo.watch.readTimeoutMarginMs=60000",
                    "--demo.http.readTimeoutMs=10000",
                    f"--demo.watch.recheckOnIdle={str(enabled).lower()}"))
    if export_key is not None:
        command.append(f"--demo.export.key={export_key}")
    log = home / ("restart.log" if restart else "client.log")
    child = stack.enter_context(LoggedProcess(command, log, stage=name, cwd=home, env=env, stop_timeout=8,
                                              stdin=subprocess.PIPE if export_key is not None else None))
    if export_key is not None:
        stack.callback(child.process.stdin.close)
    return child


def save(port, key, value, previous=None):
    intent = {} if previous is None else {"expectedVersion": previous}
    reply = post_scoped(port, CONFIGS, scope=SCOPE, api_key=FIXTURE_KEY, key=key, value=value, **intent)
    assert config_value(reply.expect()) == (1 if previous is None else previous + 1, value), reply
    return reply.trace


def histories(marker, writes):
    values = {key: [(1, value)] for key, value in SEED.items()}
    values[MARKER].append((2, marker))
    values[WRITE_KEY].extend(enumerate(writes, start=2))
    return dict(sorted(values.items()))


def expected_rows(marker, writes):
    return [(key, *versions[-1]) for key, versions in histories(marker, writes).items()]


def check_sql(sql, marker, writes):
    snapshot = sql_snapshot(sql, scope=SCOPE)
    assert [(key, int(version), value) for _, key, version, value, *_ in snapshot["current"]] == (
        expected_rows(marker, writes))
    owners = {key: owner for owner, key, *_ in snapshot["current"]}
    assert [row[:4] for row in snapshot["history"]] == [
        [owners[key], key, str(version), value] for key, versions in histories(marker, writes).items()
        for version, value in reversed(versions)]
    assert [int(row[0]) for row in snapshot["revision"]] == [len(SEED) + 1 + len(writes)]
    assert [row[0] for row in snapshot["flyway"]] == ["1", "2", "3", "4", "5"]
    assert all(row[2] == "1" for row in snapshot["flyway"])
    assert sql.select("SELECT COUNT(*) FROM write_receipt") == [["0"]]
    return snapshot


def quiet_rounds(proxy, port, first, revision, *, enabled, cutover=False):
    started = proxy.allow(first, port)
    for offset in range(QUIET_ROUNDS):
        poll = first + offset
        if offset:
            proxy.allow(poll, port)
        arrivals = proxy.ready(poll + 1, revision)
        proxy.replies(poll, revision)
        reads = proxy.list_reads(poll, len(proxy.polls) if enabled and offset % 2 == 1 else 0)
        expected = 200 if cutover and offset == 1 else 304
        assert all(event["status"] == expected and (event["bytes"] == 0) == (expected == 304) for event in reads)
        if cutover and offset == 1 and enabled:
            detected = {name: 1000 * (entry["at"] - started) for name, entry in arrivals.items()}
    finished = max(entry["at"] for entry in arrivals.values())
    result = {"seconds": finished - started, "list_reads": 2 * len(proxy.polls) if enabled else 0}
    if cutover and enabled:
        result["detected_ms"] = detected
    return result


def timed_save(port, value, previous, began):
    started = time.perf_counter()
    began.set()
    trace = save(port, WRITE_KEY, value, previous)
    return started, time.perf_counter(), trace


def write_round(proxy, executor, port, poll, revision, version, value, enabled):
    proxy.allow(poll, port)
    proxy.ready(poll + 1, revision)
    proxy.replies(poll, revision)
    proxy.list_reads(poll, 0)
    proxy.allow(poll + 1, port, hold=True)
    proxy.replies(poll + 1, revision, hold=True)
    began = threading.Event()
    future = executor.submit(timed_save, port, value, version, began)
    if not began.wait(5):
        raise RuntimeError("The normal write did not start")
    with proxy.condition:
        proxy.routes[poll + 2] = port
        proxy.held.remove(poll + 1)
        proxy.condition.notify_all()
    started, finished, trace = future.result(timeout=10)
    arrivals = proxy.ready(poll + 3, revision + 1)
    proxy.replies(poll + 2, revision + 1, changed=True)
    proxy.list_reads(poll + 2, len(proxy.polls))
    checks = proxy.list_reads(poll + 1, len(proxy.polls) if enabled else 0)
    return {"trace": trace, "version": version + 1, "revision": revision + 1,
            "started": started, "finished": finished, "save_ms": 1000 * (finished - started),
            "last_confirmed_ms": 1000 * (max(event["at"] for event in arrivals.values()) - started),
            "scheduled_304": sum(event["status"] == 304 for event in checks),
            "overlap": sum(event["started"] < finished and started < event["finished"] for event in checks)}


def run_wave(run, java, env, source, target, source_port, target_port, earlier, batch, count, enabled):
    run.mkdir()
    names = [f"cli-{i + 1:02d}" for i in range(count)]
    cli_env = watch_environment(env, run)
    cli_env["JAVA_TOOL_OPTIONS"] += " -XX:ActiveProcessorCount=2 -Xms32m -Xmx192m"
    end_poll = 2 + 2 * QUIET_ROUNDS + 3 * len(batch)
    revision = len(SEED) + 1 + len(earlier)
    with trace_proxy(run, names, source_port) as proxy, ExitStack() as stack:
        clients = [start_cli(stack, run, java, cli_env, proxy, name, enabled, end_poll) for name in names]
        proxy.ready(1, 0)
        proxy.allow(1, source_port)
        proxy.ready(2, revision)
        proxy.replies(1, revision, changed=True)
        initial = [event for event in proxy.requests if event["path"] == CONFIGS and event["round"] == 0]
        assert {event["client"] for event in initial} == set(names) and len(initial) == count
        assert all(event["status"] == 200 and event["validator"] is None for event in initial)
        assert all(event["status"] == 304 for event in proxy.list_reads(1, count))
        quiet = quiet_rounds(proxy, source_port, 2, revision, enabled=enabled)
        poll = 2 + QUIET_ROUNDS
        writes = []
        with ThreadPoolExecutor(max_workers=1) as executor:
            for index, value in enumerate(batch):
                version = len(earlier) + index + 1
                writes.append(write_round(proxy, executor, source_port, poll, revision, version, value, enabled))
                poll += 3
                revision += 1

        # This work is outside both timed windows. The next Watch is still held at the proxy.
        for index, value in enumerate(batch):
            save(target_port, WRITE_KEY, value, len(earlier) + index + 1)
        all_writes = earlier + batch
        before = {"source": check_sql(source, SOURCE_VALUE, all_writes),
                  "target": check_sql(target, RESTORED_VALUE, all_writes)}
        write_json(run / "sql-before-switch.json", before)
        cut = quiet_rounds(proxy, target_port, poll, revision, enabled=enabled, cutover=True)
        end_marker = RESTORED_VALUE if enabled else SOURCE_VALUE
        for name in names:
            assert cache_entry(run / name / CACHE_FILE)[1] == expected_rows(end_marker, all_writes)
        proxy.allow(end_poll, target_port)
        for client in clients:
            assert client.wait(20) == 0, client.log
            log = client.log.read_text(encoding="utf-8")
            assert "WARN: Watch recovery pending" not in log and "Watch ended: reason=completed" in log, client.log
        proxy.replies(end_poll, revision)
        proxy.list_reads(end_poll, 0)
        assert len([event for event in proxy.requests if event["path"] == EVALUATE and event["status"] == 200]) == count
        assert not proxy.errors, proxy.errors
    after = {"source": check_sql(source, SOURCE_VALUE, all_writes),
             "target": check_sql(target, RESTORED_VALUE, all_writes)}
    assert after == before, "Read-only cutover changed stored data"
    assert pending_waiters(source_port) == pending_waiters(target_port) == 0
    write_json(run / "sql-after-switch.json", after)
    result = {"wave": run.name, "clients": count, "enabled": enabled, "quiet": quiet, "writes": writes, "cut": cut}
    write_json(run / "result.json", result)
    detected = cut.get("detected_ms", {}).values()
    detection = f"{min(detected):.0f}–{max(detected):.0f} ms" if detected else f"none in {cut['seconds']:.2f}s"
    print(f"{run.name}: quiet {quiet['list_reads']} list reads, write median "
          f"{median(item['save_ms'] for item in writes):.2f} ms, overlap {sum(item['overlap'] for item in writes)}, "
          f"cutover {detection}.", flush=True)
    return result


def exercise(run, source, source_env, target, target_env, *, smoke):
    java = resolve_java()
    source_app = server_process(java, run, watch_environment(source_env, run), "source-server", scope=SCOPE)
    target_app = server_process(java, run, watch_environment(target_env, run), "target-server", scope=SCOPE)
    with source_app.serving(90) as source_port:
        for key, value in SEED.items():
            save(source_port, key, value)
        post_scoped(source_port, FEATURES, scope=SCOPE, api_key=FIXTURE_KEY,
                    name="smoke-feature", enabled=True, rolloutPercentage=0, allowlist=[USER]).expect()
        assert target.select("SHOW TABLES") == []
        dump = run / "source.sql"
        backup(source, dump)
        restore(target, dump)
        save(source_port, MARKER, SOURCE_VALUE, 1)
        with target_app.serving(90) as target_port:
            save(target_port, MARKER, RESTORED_VALUE, 1)
            pairs = ((2, (False, True)),) if smoke else (
                (4, (False, True)), (8, (False, True)), (4, (True, False)), (8, (True, False)))
            sample_count = 2 if smoke else 4
            batch = [f"{i % sample_count:02d}" + "x" * 766 for i in range(1, sample_count + 1)]
            results, earlier = [], []
            for pair, (count, order) in enumerate(pairs, start=1):
                for enabled in order:
                    wave = run / f"pair-{pair}-{count}-{'on' if enabled else 'off'}"
                    print(f"Starting {wave.name}", flush=True)
                    results.append(run_wave(wave, java, source_env, source, target, source_port, target_port,
                                            earlier, batch, count, enabled))
                    earlier += batch
                    write_json(run / "results.json", results)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--smoke", action="store_true", help="Try the same procedure with two clients and two saves")
    args = parser.parse_args()
    parent = ROOT / "docs/delete/Config-Plan58"
    parent.mkdir(parents=True, exist_ok=True)
    run = Path(tempfile.mkdtemp(prefix="mysql-watch-recheck-load-", dir=parent))
    print(f"Evidence: {run}", flush=True)
    artifacts = {}
    for label, artifact in (("server", JAR), ("client", CLIENT_JAR)):
        with artifact.open("rb") as package:
            artifacts[label] = hashlib.file_digest(package, "sha256").hexdigest()
    write_json(run / "artifacts.json", artifacts)
    source_dir, target_dir = run / "source-db", run / "target-db"
    with private_mysql(source_dir) as (source, source_env, _), private_mysql(target_dir) as (target, target_env, _):
        original = instance_identity(source, source_env, source_dir)
        restored = instance_identity(target, target_env, target_dir)
        assert all(original[key] != restored[key] for key in ("port", "server_uuid"))
        write_json(run / "mysql-instances.json", {"source": original, "target": restored})
        exercise(run, source, source_env, target, target_env, smoke=args.smoke)
    print("All waves passed and both private MySQL instances stopped.", flush=True)


if __name__ == "__main__":
    main()
