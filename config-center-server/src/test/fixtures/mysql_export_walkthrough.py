"""Replay the packaged export demo through a service restart on private MySQL."""
import argparse
from contextlib import ExitStack
from functools import partial
import hashlib
import json
from pathlib import Path
import shutil
import tempfile

from playwright.sync_api import sync_playwright

from config_history_browser import (WALKTHROUGH_KEY, WALKTHROUGH_REASON, WALKTHROUGH_SCOPE, check_walkthrough_history,
                                    confirm_walkthrough_export, replay_walkthrough_writes, seed_export_walkthrough)
from identity_upgrade import private_mysql, wait_until
from jar_process import resolve_java
from mysql_watch_restart import (FIXTURE_KEY, RECOVERY_TIMEOUT, check_snapshot, config_rows, server_process,
                                 sql_snapshot, stop_server_for_watch_outage, wait_for_watch_outage, watch_environment)
from standalone_cli import (CACHE_FILE, CLIENT_JAR, EXPORT_IDS, check_export_batch, client_command, config_value,
                            export_session, pending_waiters, post_scoped)
from write_outcome import CONFIGS, JAR, ROOT
from write_receipt_restore import instance_identity, write_json


HISTORIES = {WALKTHROUGH_KEY: [(3, "10"), (2, "20"), (1, "10")]}


def capture(run, phase, port, sql, histories, revision):
    snapshot = check_snapshot(port, sql, histories, revision, scope=WALKTHROUGH_SCOPE)
    assert [row[0] for row in snapshot["sql"]["flyway"]] == ["1", "2", "3", "4", "5"], snapshot
    assert sql.select("SELECT COUNT(*) FROM write_receipt") == [["0"]], "Unexpected numbered writes"
    write_json(run / f"{phase}.json", snapshot)
    return snapshot


def exercise(browser, run, sql, environment):
    java = resolve_java()
    env = watch_environment(environment, run)
    home = run / "exporter"
    home.mkdir()
    cache = home / CACHE_FILE
    server = server_process(java, run, env, "before-restart", scope=WALKTHROUGH_SCOPE)

    with ExitStack() as consumer:
        with server.serving(80) as port:
            empty = sql_snapshot(sql, scope=WALKTHROUGH_SCOPE)
            assert not (empty["current"] or empty["history"] or empty["revision"]), empty
            save = partial(post_scoped, port, scope=WALKTHROUGH_SCOPE, api_key=FIXTURE_KEY, key=WALKTHROUGH_KEY)
            seed_export_walkthrough(save)
            command = client_command(java, CLIENT_JAR, port, scope=WALKTHROUGH_SCOPE, home=home)
            command.append(f"--demo.watch.recoveryTimeoutSeconds={RECOVERY_TIMEOUT}")
            child, events = consumer.enter_context(export_session(command, home, env, key=WALKTHROUGH_KEY))
            replay_walkthrough_writes(save, child, events)

            before = capture(run, "before-restart", port, sql, HISTORIES, 3)
            assert before["sql"]["history"][0][5] == "ROLLBACK", before
            assert before["sql"]["history"][0][7] == f"rollback-to=1, {WALKTHROUGH_REASON}", before
            before_cache = cache.read_bytes()
            wait_until(lambda: pending_waiters(port) == 1, 8, "a live exporter Watch before restart")
            stop_server_for_watch_outage(server)

        wait_for_watch_outage(child, port, 3, source="http-200")
        during = sql_snapshot(sql, scope=WALKTHROUGH_SCOPE)
        assert during == before["sql"], "MySQL changed while the service was stopped"
        assert cache.read_bytes() == before_cache, "The outage changed the confirmed cache"
        write_json(run / "during-outage.json", during)
        check_export_batch(child, events, "Export during outage", {"version": 3, "ids": EXPORT_IDS[:10]})

        restarted = server_process(java, run, env, "after-restart", port=port, scope=WALKTHROUGH_SCOPE)
        with restarted.serving(80) as new_port:
            assert new_port == port and restarted.process.pid != server.process.pid, restarted.log
            after = capture(run, "after-restart", port, sql, HISTORIES, 3)
            assert after == before, "Restart changed the HTTP or SQL snapshot"
            recovery = confirm_walkthrough_export(child, events, 3, 10, "Export after restart", "etag-304")
            assert "recoveryElapsedMs=" in recovery and cache.read_bytes() == before_cache, recovery
            check_walkthrough_history(browser, port, run)
            print(f"PASS: server PID {server.process.pid} → {restarted.process.pid} on port {port}. "
                  "MySQL and HTTP still show v3 and the same history. Browser shows the rollback.", flush=True)

            wait_until(lambda: pending_waiters(port) == 1, 8, "the recovered exporter Watch")
            updated = save(CONFIGS, value="8", expectedVersion=3, reason="Confirm exports after restart").expect()
            assert config_value(updated) == (4, "8"), updated
            confirm_walkthrough_export(child, events, 4, 8, "Export after the next save", "http-200")
            saved, = json.loads(cache.read_bytes()).values()
            assert config_rows(json.loads(saved["body"])["data"]) == [(WALKTHROUGH_KEY, 4, "8")], saved
            consumer.close()
            wait_until(lambda: pending_waiters(port) == 0, 8, "release of the exporter Watch")

            final = capture(run, "after-update", port, sql, {WALKTHROUGH_KEY: [(4, "8"), *HISTORIES[WALKTHROUGH_KEY]]}, 4)
            assert final["sql"]["history"][1:] == before["sql"]["history"], final
            assert final["http"]["history"][WALKTHROUGH_KEY][1:] == before["http"]["history"][WALKTHROUGH_KEY], final
            write_json(run / "processes.json", {"server_before": server.process.pid, "server_after": restarted.process.pid,
                                                "exporter": child.process.pid, "http_port": port})

    assert all(process.process.poll() is not None for process in (server, restarted, child))
    print("PASS: one additional save advanced the revision to 4 and preserved the original three history rows. "
          "The same exporter exited 0 and both service processes stopped.", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--browser", choices=("chromium", "msedge"), default="chromium")
    args = parser.parse_args()
    if not __debug__:
        parser.error("Run with Python assertions enabled.")
    if not JAR.is_file() or not CLIENT_JAR.is_file():
        parser.error("Build the server and client JARs with Maven first.")
    for executable in ("mysql", "mysqld", "mysqladmin"):
        if shutil.which(executable) is None:
            parser.error(f"Put {executable} on PATH.")
    parent = ROOT / "docs/delete/Config-Plan63"
    parent.mkdir(parents=True, exist_ok=True)
    run = Path(tempfile.mkdtemp(prefix="mysql-export-", dir=parent))
    print(f"Evidence: {run}", flush=True)
    hashes = {}
    for label, artifact in (("server", JAR), ("client", CLIENT_JAR)):
        with artifact.open("rb") as jar:
            hashes[label] = hashlib.file_digest(jar, "sha256").hexdigest()
        print(f"{label} JAR SHA-256: {hashes[label]}", flush=True)
    write_json(run / "jars.json", hashes)

    options = {"channel": "msedge"} if args.browser == "msedge" else {}
    with sync_playwright() as playwright, playwright.chromium.launch(**options) as browser:
        print(f"Browser: {args.browser} {browser.version}", flush=True)
        instance = run / "mysql"
        with private_mysql(instance) as (sql, env, _):
            identity = instance_identity(sql, env, instance)
            write_json(run / "mysql.json", identity)
            print(f"Private MySQL {identity['version']} on loopback port {identity['port']}", flush=True)
            exercise(browser, run, sql, env)
    print("Private MySQL stopped.", flush=True)


if __name__ == "__main__":
    main()
