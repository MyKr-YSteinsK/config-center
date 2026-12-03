"""Verify Watch admission and slot reuse against an isolated packaged H2 server."""
from contextlib import ExitStack, closing, contextmanager
import hashlib
from http.client import HTTPConnection
import json
import os
from pathlib import Path
import socket
import struct
import tempfile
import time
from urllib.parse import urlencode

from identity_upgrade import wait_until
from jar_process import resolve_java
from standalone_cli import KEY, SCOPE, serve_local_h2
from watch_rate_limit import METRICS, check_response, observe
from write_outcome import CONFIGS, JAR, ROOT, TRACE, Reply, request


SIBLING = {**SCOPE, "env": "qa"}
SIBLING_KEY = "watch-capacity-fixture-qa"
OTHER = {"app": "capacity-other", "env": SCOPE["env"]}
LONG_WAIT = 40


def watch_route(scope, *, since=0, timeout=1):
    query = urlencode({**scope, "sinceVersion": since, "timeoutSeconds": timeout})
    return f"{CONFIGS}/watch?{query}"


@contextmanager
def open_watch(port, scope, trace, *, since=0, timeout=LONG_WAIT):
    with closing(HTTPConnection("127.0.0.1", port, timeout=8)) as connection:
        connection.request("GET", watch_route(scope, since=since, timeout=timeout), headers={TRACE: trace})
        yield connection


def wait_for_metrics(port, stage, *, rejected, pending, namespaces, timeout=5):
    expected = (0, rejected, pending, namespaces)
    deadline = time.monotonic() + timeout
    while True:
        actual = observe(port)
        if actual == expected:
            print(f"{stage}: {json.dumps(dict(zip(METRICS, actual)))}", flush=True)
            return time.monotonic()
        if time.monotonic() >= deadline:
            raise AssertionError(f"{stage}: expected {expected}, got {actual} for {METRICS}")
        time.sleep(0.10)


def finish_watch(connection, trace, *, changed, revision):
    with connection.getresponse() as response:
        reply = Reply(response.status, response.getheader(TRACE), json.loads(response.read()))
    check_response(reply, trace, 200, {"changed": changed, "latestVersion": revision})


def write_config(port, scope, api_key, version):
    reply = request(port, "POST", CONFIGS,
                    json.dumps({**scope, "key": "capacity.config", "value": f"value-{version}"}),
                    {"X-API-Key": api_key, "Content-Type": "application/json"})
    assert reply.expect()["version"] == version, reply


def check_capacity_and_reuse(port):
    wait_for_metrics(port, "Initial state", rejected=0, pending=0, namespaces=0)
    with ExitStack() as connections:
        first = connections.enter_context(open_watch(port, SCOPE, "primary-one"))
        second = connections.enter_context(open_watch(port, SCOPE, "primary-two"))
        wait_for_metrics(port, "One app/env has both of its slots", rejected=0, pending=2, namespaces=1)
        trace = "namespace-full"
        check_response(request(port, "GET", watch_route(SCOPE), headers={TRACE: trace}), trace, 429)
        wait_for_metrics(port, "Namespace rejected with global capacity left", rejected=1, pending=2, namespaces=1)

        sibling = connections.enter_context(open_watch(port, SIBLING, "sibling-one"))
        wait_for_metrics(port, "Another env uses the last global slot", rejected=1, pending=3, namespaces=2)
        trace = "global-full"
        check_response(request(port, "GET", watch_route(OTHER), headers={TRACE: trace}), trace, 429)
        wait_for_metrics(port, "Unused namespace rejected at global capacity", rejected=2, pending=3, namespaces=2)

        write_config(port, SIBLING, SIBLING_KEY, 1)
        finish_watch(sibling, "sibling-one", changed=True, revision=1)
        wait_for_metrics(port, "Commit released only the sibling slot", rejected=2, pending=2, namespaces=1)

        timeout_started = time.monotonic()
        with open_watch(port, OTHER, "timeout", timeout=4) as expires:
            wait_for_metrics(port, "New request uses the slot freed by the update", rejected=2, pending=3, namespaces=2)
            trace = "already-changed"
            reply = request(port, "GET", watch_route(SIBLING), headers={TRACE: trace})
            check_response(reply, trace, 200, {"changed": True, "latestVersion": 1})
            wait_for_metrics(port, "Known change does not need a waiting slot", rejected=2, pending=3, namespaces=2)
            finish_watch(expires, "timeout", changed=False, revision=0)
        print(f"No-change reply received {time.monotonic() - timeout_started:.2f}s after start "
              "(configured timeout 4s).", flush=True)
        wait_for_metrics(port, "No-change reply released the timeout slot", rejected=2, pending=2, namespaces=1)

        disconnect_timeout = 7
        request_started = time.monotonic()
        with open_watch(port, OTHER, "disconnected", timeout=disconnect_timeout):
            wait_for_metrics(port, "New request uses the slot freed by timeout", rejected=2, pending=3, namespaces=2)
            closing_at = time.monotonic()
        pending_after_close = observe(port)[2]
        released_at = wait_for_metrics(port, "Disconnected request released its slot", rejected=2, pending=2,
                                       namespaces=1, timeout=disconnect_timeout + 6)
        print(f"Client closed before a reply. First sample: {pending_after_close:g} pending. "
              f"Release observed {released_at - closing_at:.2f}s after close, "
              f"{released_at - request_started:.2f}s after start (configured timeout {disconnect_timeout}s).",
              flush=True)

        reused = connections.enter_context(open_watch(port, SIBLING, "sibling-reused", since=1))
        wait_for_metrics(port, "New request uses the slot freed after disconnect", rejected=2, pending=3, namespaces=2)
        write_config(port, SCOPE, KEY, 1)
        finish_watch(first, "primary-one", changed=True, revision=1)
        finish_watch(second, "primary-two", changed=True, revision=1)
        wait_for_metrics(port, "Commit released both primary slots", rejected=2, pending=1, namespaces=1)
        write_config(port, SIBLING, SIBLING_KEY, 2)
        finish_watch(reused, "sibling-reused", changed=True, revision=2)
        wait_for_metrics(port, "All slots returned", rejected=2, pending=0, namespaces=0)


def check_aborted_response(port, server_log):
    trace = "watch-response-aborted"
    offset = server_log.stat().st_size
    with open_watch(port, SCOPE, trace, since=1) as aborted:
        wait_for_metrics(port, "Watch registered before the connection reset", rejected=2, pending=1, namespaces=1)
        # Winsock uses two shorts for struct linger. POSIX uses two ints.
        linger_format = "HH" if os.name == "nt" else "ii"
        aborted.sock.setsockopt(socket.SOL_SOCKET, socket.SO_LINGER, struct.pack(linger_format, 1, 0))

    write_config(port, SCOPE, KEY, 2)
    wait_for_metrics(port, "Reset Watch returned its slot", rejected=2, pending=0, namespaces=0)

    def new_log():
        return server_log.read_bytes()[offset:].decode("utf-8", errors="replace")

    marker = f"Watch response discarded after client disconnect, traceId={trace}"
    wait_until(lambda: marker in new_log(), 5, f"the Watch disconnect log in {server_log}")
    with open_watch(port, SCOPE, "after-response-abort", since=2, timeout=2) as healthy:
        wait_for_metrics(port, "Healthy Watch reused the reset slot", rejected=2, pending=1, namespaces=1)
        finish_watch(healthy, "after-response-abort", changed=False, revision=2)
    wait_for_metrics(port, "The reused slot was returned", rejected=2, pending=0, namespaces=0)
    logged = new_log()
    assert logged.count(marker) == 1, server_log
    assert "Unhandled server exception" not in logged and "Failure in @ExceptionHandler" not in logged, server_log
    print("One disconnect diagnostic. The next Watch received its ordinary HTTP 200 reply.", flush=True)


def main():
    if not __debug__:
        raise RuntimeError("Run without Python optimization to keep the acceptance checks enabled.")
    if not JAR.is_file():
        raise RuntimeError("Build the packaged server with the Maven Wrapper first.")
    target = ROOT / "target"
    target.mkdir(exist_ok=True)
    run = Path(tempfile.mkdtemp(prefix="watch-capacity-", dir=target))
    with JAR.open("rb") as artifact:
        print(f"Logs: {run}\nServer JAR SHA-256: {hashlib.file_digest(artifact, 'sha256').hexdigest()}", flush=True)
    options = ["--config-watch.max-pending-waiters=3", "--config-watch.max-pending-per-namespace=2",
               f"--security.api-keys[1].key={SIBLING_KEY}", f"--security.api-keys[1].app={SIBLING['app']}",
               f"--security.api-keys[1].env={SIBLING['env']}",
               "--logging.level.com.example.configcenter.exception.GlobalExceptionHandler=DEBUG",
               "--logging.level.org.springframework.web.servlet.DispatcherServlet=DEBUG"]
    with serve_local_h2(resolve_java(), run, *options) as (port, _):
        check_capacity_and_reuse(port)
        check_aborted_response(port, run / "server.log")


if __name__ == "__main__":
    main()
