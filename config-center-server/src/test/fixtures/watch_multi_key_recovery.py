"""Exercise real Watch reconnect and list refresh across multiple writes."""

import argparse
from contextlib import ExitStack
import json
from pathlib import Path
import tempfile
import threading
from urllib.parse import parse_qs, urlsplit

from identity_upgrade import private_mysql
from jar_process import LoggedProcess, resolve_java
from mysql_watch_restart import FIXTURE_KEY, LIMIT, MODE, check_snapshot, config_rows, server_process, watch_environment
from standalone_cli import (
    CACHE_FILE, CLIENT_JAR, FEATURES, KEY, SCOPE, USER, FixtureReadProxy, client_command, config_value,
    copy_client_jar, local_h2_process, pending_waiters, post_scoped, print_jar_hashes, read_proxy,
    wait_for_confirmed_round, wait_for_watch_progress,
)
from write_diagnostics import assert_closed
from write_outcome import CONFIGS, JAR, ROOT
from write_receipt_restore import instance_identity, write_json


WATCH = CONFIGS + "/watch"


class ReconnectProxy(FixtureReadProxy):
    def do_GET(self):
        route = urlsplit(self.path)
        query = parse_qs(route.query)
        since = query.get("sinceVersion")
        proxy = self.server
        if route.path == WATCH and since == ["2"] and not proxy.resumed.is_set():
            # Close the real connection without sending headers or contacting the backend.
            proxy.reads.append((route.path, query, self.headers.get("If-None-Match"), None))
            self.close_connection = True
            return
        if route.path == CONFIGS and proxy.resumed.is_set() and not proxy.release_list.is_set():
            if not self.pause(proxy.list_requested, proxy.release_list):
                return
        if route.path == WATCH and since == ["5"]:
            if not self.pause(proxy.confirmation_requested, proxy.release_confirmation):
                return
        super().do_GET()

    def pause(self, requested, release):
        requested.set()
        if release.wait(20):
            return True
        self.send_error(504, "The fixture did not release the request")
        return False


def read_cache(cache, proxy, snapshot):
    raw = cache.read_bytes()
    ((url, entry),) = json.loads(raw).items()
    address = urlsplit(url)
    assert (address.hostname, address.port, address.path) == ("127.0.0.1", proxy.server_port, CONFIGS), url
    assert parse_qs(address.query) == {name: [value] for name, value in SCOPE.items()}, url
    body = json.loads(entry["body"])
    assert body["code"] == 0 and body["data"] == snapshot["http"]["current"], body
    assert entry["etag"], entry
    return entry["etag"], raw


def exercise(port, sql, run, java, jar, env, key):
    history = {LIMIT: [], MODE: []}

    def save(name, value):
        previous = history[name]
        expected = {"expectedVersion": previous[0][0]} if previous else {}
        result = post_scoped(port, CONFIGS, api_key=key, key=name, value=value, **expected).expect()
        current = config_value(result)
        assert current == (len(previous) + 1, value), result
        previous.insert(0, current)

    save(LIMIT, "10")
    save(MODE, "normal")
    post_scoped(port, FEATURES, api_key=key, name="smoke-feature", enabled=True,
                rolloutPercentage=0, allowlist=[USER]).expect()
    start = check_snapshot(port, sql, history, 2, scope=SCOPE)
    cache = jar.parent / CACHE_FILE
    with read_proxy(port, handler=ReconnectProxy) as proxy:
        proxy.resumed = threading.Event()
        proxy.list_requested = threading.Event()
        proxy.release_list = threading.Event()
        proxy.confirmation_requested = threading.Event()
        proxy.release_confirmation = threading.Event()
        command = [*client_command(java, jar, proxy.server_port), "--demo.watch.rounds=4",
                   "--demo.watch.timeoutSeconds=2", "--demo.http.readTimeoutMs=25000"]
        try:
            with LoggedProcess(command, run / "client.log", stage="multi-key Watch",
                               cwd=run, env=env, stop_timeout=10) as child, child.log.open("rb") as events:
                try:
                    assert wait_for_confirmed_round(child, port, 2, config_rows(start["http"]["current"]),
                                                    rounds=4, round_number=1) == "etag-304"
                    old_tag, old_cache = read_cache(cache, proxy, start)
                    (run / "cache-before.json").write_bytes(old_cache)
                    warning = wait_for_watch_progress(child, events, "WARN: Watch recovery pending (watch poll):",
                                                      "observedRevision=2, confirmedCursor=2, pendingSync=false")
                    assert "Network request failed after 3 attempts" in warning, warning

                    save(LIMIT, "20")
                    save(MODE, "compact")
                    save(LIMIT, "30")
                    outage = check_snapshot(port, sql, history, 5, scope=SCOPE)
                    assert cache.read_bytes() == old_cache, "The cache changed while the Watch was disconnected"
                    proxy.resumed.set()

                    assert proxy.list_requested.wait(22), "The reconnected CLI did not request the list"
                    wait_for_watch_progress(child, events, "watch result:",
                                            "observedRevision=5, confirmedCursor=2, pendingSync=true")
                    assert cache.read_bytes() == old_cache, "The CLI changed the cache before the list response"
                    save(MODE, "verbose")
                    committed = check_snapshot(port, sql, history, 6, scope=SCOPE)
                    proxy.release_list.set()

                    assert proxy.confirmation_requested.wait(15), "The CLI did not poll from its confirmed revision 5"
                    assert wait_for_confirmed_round(child, port, 5, config_rows(committed["http"]["current"]),
                                                    rounds=4, round_number=2) == "http-200"
                    new_tag, new_cache = read_cache(cache, proxy, committed)
                    assert new_tag != old_tag
                    proxy.release_confirmation.set()
                    wait_for_watch_progress(child, events, "Watch round 3/4 complete:",
                                            "observedRevision=6, confirmedCursor=6, pendingSync=false, source=etag-304")
                    assert child.wait(15) == 0, child.log
                    assert cache.read_bytes() == new_cache, "The 304 changed the verified cache"
                    (run / "cache-after.json").write_bytes(new_cache)
                    assert pending_waiters(port) == 0
                finally:
                    proxy.release_list.set()
                    proxy.release_confirmation.set()

            relevant = [(path, query.get("sinceVersion", [None])[0], tag, status)
                        for path, query, tag, status in proxy.reads if path in (CONFIGS, WATCH)]
            for path, query, _, _ in proxy.reads:
                if path in (CONFIGS, WATCH):
                    assert all(query.get(name) == [value] for name, value in SCOPE.items()), query
            closed = [item for item in relevant if item[3] is None]
            assert closed and all(item == (WATCH, "2", None, None) for item in closed), relevant
            assert relevant == [(CONFIGS, None, None, 200), (WATCH, "0", None, 200), (CONFIGS, None, old_tag, 304),
                                *closed, (WATCH, "2", None, 200), (CONFIGS, None, old_tag, 200),
                                (WATCH, "5", None, 200), (CONFIGS, None, new_tag, 304), (WATCH, "6", None, 200)], relevant
            assert check_snapshot(port, sql, history, 6, scope=SCOPE) == committed
            write_json(run / "state.json", {"initial": start, "during-outage": outage, "after-reconnect": committed})
            return proxy.server_port
        finally:
            write_json(run / "requests.json", proxy.reads)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mysql", action="store_true", help="use a new isolated native MySQL instance")
    args = parser.parse_args()
    if not __debug__:
        parser.error("Run with Python assertions enabled.")
    if not JAR.is_file() or not CLIENT_JAR.is_file():
        parser.error("Build both JARs with the Maven Wrapper first.")
    target = ROOT / "target"
    target.mkdir(exist_ok=True)
    run = Path(tempfile.mkdtemp(prefix="watch-multi-key-", dir=target))
    print(f"Evidence: {run}", flush=True)
    java = resolve_java()
    jar = copy_client_jar(run)
    print_jar_hashes(jar)
    with ExitStack() as database:
        sql, identity, key = None, None, KEY
        if args.mysql:
            directory = run / "mysql"
            sql, environment, _ = database.enter_context(private_mysql(directory))
            identity = instance_identity(sql, environment, directory)
            assert sql.select("SHOW TABLES") == [], identity
            env, key = watch_environment(environment, run), FIXTURE_KEY
            server = server_process(java, run, env, "server", scope=SCOPE)
        else:
            server, env = local_h2_process(java, run)
        with server.serving(80) as port:
            proxy_port = exercise(port, sql, run, java, jar, env, key)
        assert_closed(port)
        assert_closed(proxy_port)
    if identity is not None:
        assert_closed(identity["port"])
    print("PASS: one CLI caught up from revision 2 through 5 to 6; both keys match HTTP and disk.", flush=True)


if __name__ == "__main__":
    main()
