"""Verify export diagnostics and the applied limits through a real H2 service restart."""

from contextlib import ExitStack
import json
from pathlib import Path
import socket
import tempfile

from identity_upgrade import wait_until
from jar_process import resolve_java
from mysql_watch_restart import RECOVERY_TIMEOUT, stop_server_for_watch_outage, wait_for_watch_outage
from standalone_cli import (
    CACHE_FILE, CLIENT_JAR, EXPORT_IDS, cached_etag, check_export_batch, check_state, client_command,
    copy_client_jar, export_session, local_h2_process, pending_waiters, print_jar_hashes,
    wait_for_watch_progress, write_config,
)
from write_outcome import JAR, ROOT


OUTAGE = "configuration temporarily unavailable. Using last usable version 3 (limit 10)."
MISSING = "the returned configuration is unusable (export key missing). Using last usable version 3 (limit 10)."
INVALID = ("configuration version 1 has an invalid export limit. Enter digits for a value from 1 to 2147483647. "
           "Using last usable version 3 (limit 10).")
RECOVERED = "configuration confirmed. Using version 2 (limit 8)."


def check_status(child, events, message):
    assert wait_for_watch_progress(child, events, "Export status: ", message) == f"Export status: {message}"


def check_revision(child, events, revision, source):
    return wait_for_watch_progress(child, events, "Watch round ",
                                   f"observedRevision={revision}, confirmedCursor={revision}, "
                                   f"pendingSync=false, source={source}")


def exercise(java, run, jar):
    home = jar.parent
    cache = home / CACHE_FILE
    old_policy = {"version": 3, "ids": EXPORT_IDS[:10]}
    new_policy = {"version": 2, "ids": EXPORT_IDS[:8]}
    server, env = local_h2_process(java, run, name="before-restart")

    with ExitStack() as session:
        with server.serving(80) as port:
            for limit in ("6", "12", "10"):
                created = write_config(port, value=limit)
                created.expect()
            check_state(port, "Before restart", created, revision=3, versions=[(3, "10"), (2, "12"), (1, "6")])
            command = [*client_command(java, jar, port), f"--demo.watch.recoveryTimeoutSeconds={RECOVERY_TIMEOUT}"]
            child, events = session.enter_context(export_session(command, run, env))
            check_revision(child, events, 3, "etag-304")
            cached_etag(cache, (3, "10"))
            before = cache.read_bytes()
            check_export_batch(child, events, "Initially using v3", old_policy)
            wait_until(lambda: pending_waiters(port) == 1, 10, "the exporter's pending Watch")
            stop_server_for_watch_outage(server)

        offset = wait_for_watch_outage(child, port, 3)
        with child.log.open("rb") as log:
            log.seek(offset)
            paused = wait_for_watch_progress(child, log, "WARN: Watch recovery pending (watch poll):",
                                             "failure=CIRCUIT_OPEN: state=OPEN")
            assert "confirmedCursor=3, pendingSync=false" in paused, paused
        check_status(child, events, OUTAGE)
        assert cache.read_bytes() == before
        check_export_batch(child, events, "Service unavailable", old_policy)

        restarted, _ = local_h2_process(java, run, port=port, name="after-restart")
        with restarted.serving(80) as restored_port:
            assert restored_port == port and restarted.process.pid != server.process.pid
            check_status(child, events, MISSING)
            recovered = check_revision(child, events, 0, "http-200")
            assert "recoveryElapsedMs=" in recovered
            empty, = json.loads(cache.read_bytes()).values()
            assert json.loads(empty["body"])["data"] == [], empty
            check_export_batch(child, events, "Configuration missing", old_policy)

            too_large = "2147483648"
            saved = write_config(port, value=too_large)
            saved.expect()
            check_status(child, events, INVALID)
            check_revision(child, events, 1, "http-200")
            cached_etag(cache, (1, too_large))
            check_export_batch(child, events, "Configuration invalid", old_policy)

            valid = write_config(port, value="8", expectedVersion=1)
            valid.expect()
            check_status(child, events, RECOVERED)
            check_revision(child, events, 2, "http-200")
            cached_etag(cache, (2, "8"))
            check_export_batch(child, events, "Valid configuration applied", new_policy)
            check_state(port, "After restart", valid, revision=2, versions=[(2, "8"), (1, too_large)])
            session.close()
            wait_until(lambda: pending_waiters(port) == 0, 8, "release of the exporter Watch")

    lines = child.log.read_text(encoding="utf-8").splitlines()
    prefix = "Export status: "
    statuses = [line.removeprefix(prefix) for line in lines if line.startswith(prefix)]
    assert statuses == [OUTAGE, MISSING, INVALID, RECOVERED], (statuses, child.log)
    assert sum(line.startswith("Export result ") for line in lines) == 5, child.log
    assert all(process.process.poll() is not None for process in (server, restarted, child))
    with socket.socket() as connection:
        connection.settimeout(1)
        assert connection.connect_ex(("127.0.0.1", port)) != 0, port
    print("PASS: one exporter used v3 during the outage, missing key and invalid limit, then switched to v2.", flush=True)


def main():
    if not __debug__:
        raise SystemExit("Run with Python assertions enabled.")
    if not JAR.is_file() or not CLIENT_JAR.is_file():
        raise SystemExit("Build the server and client JARs with the Maven Wrapper first.")
    parent = ROOT / "docs/delete/Config-Plan122"
    parent.mkdir(parents=True, exist_ok=True)
    run = Path(tempfile.mkdtemp(prefix="export-notices-", dir=parent))
    print(f"Evidence: {run}", flush=True)
    jar = copy_client_jar(run)
    print_jar_hashes(jar)
    exercise(resolve_java(), run, jar)


if __name__ == "__main__":
    main()
