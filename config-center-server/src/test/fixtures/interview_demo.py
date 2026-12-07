"""Show versioned limits, a lost reply and gradual rollout with one packaged exporter."""
import argparse
from pathlib import Path
import socket
import tempfile
import time
from urllib.parse import urlencode

from identity_upgrade import wait_until
from standalone_cli import (CLIENT_JAR, EXPORT_FLAG, FEATURES, SCOPE, client_command, export_session, pending_waiters,
                            demo_server_port, local_h2_process, missing_demo_jars, post_scoped, read_config_state,
                            resolve_demo_java, submit_export_batch, verified_config_changes,
                            wait_for_watch_progress, write_config)
from write_outcome import CONFIGS, JAR, ROOT, request


PILOT_USER = "qa+rollout"
REGULAR_USER = "user-20"
BATCH_IDS = [f"record-{n:02d}" for n in (14, 14, 3, 12, 3, 7, 1, 1, 15, 4, 4, 7, 9, 14, 9)]
UNIQUE_IDS = [f"record-{n:02d}" for n in (14, 3, 12, 7, 1, 15, 4, 9)]


def exercise(port, run, java, env):
    scope_query = urlencode(SCOPE)
    assert request(port, "GET", f"{CONFIGS}?{scope_query}").expect() == []
    assert request(port, "GET", f"{FEATURES}?{scope_query}").expect() == []
    print(f"Empty H2 service on loopback port {port}. One exporter will use the same batch of 15 records.", flush=True)

    flag = {"name": EXPORT_FLAG, "allowlist": [PILOT_USER]}
    off = post_scoped(port, FEATURES, **flag, enabled=False, rolloutPercentage=50).expect()
    assert off["version"] == 1, off
    created = write_config(port, value="10")
    home = run / "client"
    home.mkdir()
    command = [*client_command(java, CLIENT_JAR, port, home=home), f"--demo.export.deduplicateFlag={EXPORT_FLAG}"]

    with export_session(command, run, env) as (child, events):
        print(f"Exporter PID {child.process.pid}", flush=True)

        def show_export(stage, user, version, limit, expected_decision):
            query = urlencode({**SCOPE, "name": EXPORT_FLAG, "userId": user})
            decision = request(port, "GET", f"{FEATURES}/evaluate?{query}").expect()
            assert (decision["name"], decision["userId"]) == (EXPORT_FLAG, user), decision
            assert (decision["enabled"], decision["bucket"]) == expected_decision, decision
            ids = UNIQUE_IDS if decision["enabled"] else BATCH_IDS
            details = {field: decision[field] for field in ("enabled", "bucket", "decision")}
            result = submit_export_batch(child, events, {"userId": user, "ids": BATCH_IDS})
            assert result == {"version": version, "ids": ids[:limit], "deduplication": details}, (stage, result)
            print(f"{stage} ({user}): {len(result['ids'])} records, config v{result['version']}. "
                  f"{result['deduplication']['decision']}", flush=True)

        print("\nSave a limit, recover the lost reply, and roll back", flush=True)
        for stage, version, value in verified_config_changes(port, created):
            if stage in ("create", "update", "rollback"):
                progress = f"observedRevision={version}, confirmedCursor={version}, pendingSync=false"
                wait_for_watch_progress(child, events, "Watch round ", progress)
            show_export(stage, PILOT_USER, version, int(value), (False, -1))

        configuration = read_config_state(port)
        print("\nCompare the same batch for two users", flush=True)

        def compare(stage, pilot, regular):
            show_export(stage, PILOT_USER, 3, 10, pilot)
            show_export(stage, REGULAR_USER, 3, 10, regular)
            assert read_config_state(port) == configuration, stage

        compare("Flag v1 off", (False, -1), (False, -1))
        for version, percentage, regular in ((2, 0, (False, 49)), (3, 50, (True, 49))):
            saved = post_scoped(port, FEATURES, **flag, enabled=True, rolloutPercentage=percentage,
                                expectedVersion=version - 1).expect()
            assert saved["version"] == version, saved
            compare(f"Flag v{version} at {percentage}%", (True, -1), regular)

        reverted = post_scoped(port, FEATURES + "/rollback", name=EXPORT_FLAG, targetVersion=1).expect()
        assert reverted["version"] == 4, reverted
        compare("Flag v4 rolled back", (False, -1), (False, -1))
        history = request(port, "GET", f"{FEATURES}/history?{scope_query}&name={EXPORT_FLAG}").expect()
        assert [(row["version"], row["enabled"], row["rolloutPercentage"], row["action"]) for row in history] == [
            (4, False, 50, "ROLLBACK"), (3, True, 50, "UPSERT"), (2, True, 0, "UPSERT"), (1, False, 50, "UPSERT")], history
    wait_until(lambda: pending_waiters(port) == 0, 8, "release of the exporter Watch")
    print("Final histories: configuration v3, v2, v1. Deduplication flag v4, v3, v2, v1.", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.parse_args()
    if not __debug__:
        parser.error("Run with Python assertions enabled.")
    if error := missing_demo_jars(JAR, CLIENT_JAR):
        parser.exit(2, error + "\n")

    started = time.monotonic()
    java = resolve_demo_java()
    target = ROOT / "target"
    target.mkdir(exist_ok=True)
    run = Path(tempfile.mkdtemp(prefix="interview-demo-", dir=target))
    print(f"Logs: {run}", flush=True)
    server, env = local_h2_process(java, run)
    with demo_server_port(server) as port:
        exercise(port, run, java, env)
    with socket.socket() as connection:
        connection.settimeout(1)
        assert connection.connect_ex(("127.0.0.1", port)) != 0, "The fixture service port is still listening"
    print(f"PASS: one isolated H2 service and one exporter completed the walkthrough in "
          f"{time.monotonic() - started:.1f}s. The demonstration processes have stopped.", flush=True)


if __name__ == "__main__":
    main()
