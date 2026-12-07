"""Keep one browser tab and exporter open during a service restart on private MySQL or H2."""
import argparse
from contextlib import ExitStack, nullcontext
from functools import partial
import hashlib
import json
import os
from pathlib import Path
import shutil
import tempfile

from playwright.sync_api import expect, sync_playwright

from config_history_browser import (WALKTHROUGH_KEY, WALKTHROUGH_REASON, WALKTHROUGH_SCOPE, check_disconnected_lookup,
                                    check_key_history, confirm_walkthrough_export, open_walkthrough_history,
                                    replay_walkthrough_writes, search, seed_export_walkthrough)
from identity_upgrade import private_mysql, wait_until
from jar_process import LoggedProcess, resolve_java
from mysql_watch_restart import (FIXTURE_KEY, RECOVERY_TIMEOUT, check_snapshot, config_rows, server_process,
                                 sql_snapshot, stop_server_for_watch_outage, wait_for_watch_outage, watch_environment)
from standalone_cli import (CACHE_FILE, CLIENT_JAR, EXPORT_IDS, check_export_batch, client_command, config_value,
                            export_session, pending_waiters, post_scoped, wait_for_watch_progress)
from write_outcome import CONFIGS, JAR, ROOT
from write_receipt_restore import instance_identity, write_json


HISTORIES = {WALKTHROUGH_KEY: [(3, "10"), (2, "20"), (1, "10")]}


def capture(run, phase, port, sql, histories, revision):
    snapshot = check_snapshot(port, sql, histories, revision, scope=WALKTHROUGH_SCOPE)
    assert [row[0] for row in snapshot["sql"]["flyway"]] == ["1", "2", "3", "4", "5"], snapshot
    assert sql.select("SELECT COUNT(*) FROM write_receipt") == [["0"]], "Unexpected numbered writes"
    write_json(run / f"{phase}.json", snapshot)
    return snapshot


def walkthrough_server(java, run, env, stage, *, mysql, port=0):
    if mysql:
        return server_process(java, run, env, stage, port=port, scope=WALKTHROUGH_SCOPE)
    command = [str(java), "-jar", str(JAR), "--spring.config.location=classpath:/",
               "--spring.profiles.active=local", "--server.address=127.0.0.1", f"--server.port={port}",
               "--rate-limit.enabled=false", f"--security.api-keys[0].key={FIXTURE_KEY}",
               f"--security.api-keys[0].app={WALKTHROUGH_SCOPE['app']}",
               f"--security.api-keys[0].env={WALKTHROUGH_SCOPE['env']}"]
    return LoggedProcess(command, run / f"{stage}.log", stage=stage, cwd=run, env=env, stop_timeout=15)


def cached_rows(cache):
    saved, = json.loads(cache.read_bytes()).values()
    return config_rows(json.loads(saved["body"])["data"])


def exercise(browser, run, sql, environment):
    java = resolve_java()
    env = watch_environment(environment, run)
    home = run / "exporter"
    home.mkdir()
    cache = home / CACHE_FILE
    server = walkthrough_server(java, run, env, "before-restart", mysql=sql is not None)
    histories = HISTORIES[WALKTHROUGH_KEY]

    with ExitStack() as session:
        with server.serving(80) as port:
            if sql is not None:
                empty = sql_snapshot(sql, scope=WALKTHROUGH_SCOPE)
                assert not (empty["current"] or empty["history"] or empty["revision"]), empty
            save = partial(post_scoped, port, scope=WALKTHROUGH_SCOPE, api_key=FIXTURE_KEY, key=WALKTHROUGH_KEY)
            seed_export_walkthrough(save)
            command = client_command(java, CLIENT_JAR, port, scope=WALKTHROUGH_SCOPE, home=home)
            command.append(f"--demo.watch.recoveryTimeoutSeconds={RECOVERY_TIMEOUT}")
            child, events = session.enter_context(export_session(command, home, env, key=WALKTHROUGH_KEY))
            replay_walkthrough_writes(save, child, events)

            if sql is not None:
                before = capture(run, "before-restart", port, sql, HISTORIES, 3)
                assert before["sql"]["history"][0][5] == "ROLLBACK", before
                assert before["sql"]["history"][0][7] == f"rollback-to=1, {WALKTHROUGH_REASON}", before
            before_cache = cache.read_bytes()
            page, requests = session.enter_context(open_walkthrough_history(browser, port))
            latest = check_key_history(page, requests, WALKTHROUGH_KEY, histories, scope=WALKTHROUGH_SCOPE)
            assert latest["action"] == "ROLLBACK" and WALKTHROUGH_REASON in latest["reason"], latest
            page.get_by_text("逐行差异", exact=True).click()
            expect(page.locator("#diff-lines [data-line-text]")).to_have_text(["20", "10"])
            page.screenshot(path=run / "export-walkthrough-rollback.png", full_page=True)
            page.locator("#version").select_option("1")
            page.locator("#target-version").select_option("2")
            expect(page.locator("#diff-lines [data-line-text]")).to_have_text(["10", "20"])
            failures = []
            page.on("requestfailed", lambda failed: failures.append(failed.failure))
            wait_until(lambda: pending_waiters(port) == 1, 8, "a live exporter Watch before restart")
            stop_server_for_watch_outage(server)

        wait_for_watch_outage(child, port, 3, source="http-200")
        if sql is not None:
            during = sql_snapshot(sql, scope=WALKTHROUGH_SCOPE)
            assert during == before["sql"], "MySQL changed while the service was stopped"
            write_json(run / "during-outage.json", during)
        assert cache.read_bytes() == before_cache, "The outage changed the confirmed cache"
        check_export_batch(child, events, "Export during outage", {"version": 3, "ids": EXPORT_IDS[:10]})
        check_disconnected_lookup(page, requests, WALKTHROUGH_KEY, scope=WALKTHROUGH_SCOPE)
        assert "net::ERR_CONNECTION_REFUSED" in failures, failures
        expect(page.locator("#diff-lines [data-line-text]")).to_have_text(["10", "20"])
        page.screenshot(path=run / "history-offline.png", full_page=True)
        print("Browser kept the selected history comparison and labeled it as last read during a real outage.",
              flush=True)

        restarted = walkthrough_server(java, run, env, "after-restart", mysql=sql is not None, port=port)
        with restarted.serving(80) as new_port:
            assert new_port == port and restarted.process.pid != server.process.pid, restarted.log
            if sql is not None:
                after = capture(run, "after-restart", port, sql, HISTORIES, 3)
                assert after == before, "Restart changed the HTTP or SQL snapshot"
                recovery = confirm_walkthrough_export(child, events, 3, 10, "Export after restart", "etag-304")
                assert cache.read_bytes() == before_cache, recovery
                check_key_history(page, requests, WALKTHROUGH_KEY, histories, scope=WALKTHROUGH_SCOPE)
                expect(page.locator("#target-title")).to_have_text("当前版本")
                expect(page.locator("#lookup-status")).to_be_empty()
                expect(page.locator("#history")).to_contain_text(WALKTHROUGH_REASON)
                version, earlier = 4, histories
                print("MySQL recovery restored the browser's current v3 and confirmed the same cache with HTTP 304.",
                      flush=True)
            else:
                recovery = wait_for_watch_progress(child, events, "Watch round ",
                                                   "observedRevision=0, confirmedCursor=0, pendingSync=false, source=http-200")
                assert cached_rows(cache) == []
                search(page, WALKTHROUGH_KEY)
                expect(page.locator("#lookup-status")).to_contain_text("该应用和环境下未找到配置")
                expect(page.locator("#results")).to_be_hidden()
                log = child.log.read_text(encoding="utf-8")
                assert 'Export policy {"error":"export key missing"}' in log
                assert ("Export status: the returned configuration is unusable (export key missing). "
                        "Using last usable version 3 (limit 10).") in log
                check_export_batch(child, events, "Export after H2 reset", {"version": 3, "ids": EXPORT_IDS[:10]})
                version, earlier = 1, []
                print("H2 recovery showed no history and confirmed revision 0. The exporter retained usable v3.",
                      flush=True)
            assert "recoveryElapsedMs=" in recovery, recovery
            page.screenshot(path=run / "history-recovered.png", full_page=True)

            wait_until(lambda: pending_waiters(port) == 1, 8, "the recovered exporter Watch")
            updated = save(CONFIGS, value="8", expectedVersion=earlier[0][0] if earlier else None,
                           reason="Confirm exports after restart").expect()
            assert config_value(updated) == (version, "8"), updated
            confirm_walkthrough_export(child, events, version, 8, "Export after the next save", "http-200")
            assert cached_rows(cache) == [(WALKTHROUGH_KEY, version, "8")]
            final_history = [(version, "8"), *earlier]
            check_key_history(page, requests, WALKTHROUGH_KEY, final_history, scope=WALKTHROUGH_SCOPE)
            expect(page.locator("#lookup-status")).to_be_empty()
            expect(page.locator("#target-version option").first).to_have_text(f"当前 v{version}")
            assert page.url == f"http://127.0.0.1:{port}/config-history/index.html"
            page.screenshot(path=run / "history-next-save.png", full_page=True)
            session.close()
            wait_until(lambda: pending_waiters(port) == 0, 8, "release of the exporter Watch")

            if sql is not None:
                final = capture(run, "after-update", port, sql, {WALKTHROUGH_KEY: final_history}, version)
                assert final["sql"]["history"][1:] == before["sql"]["history"], final
                assert final["http"]["history"][WALKTHROUGH_KEY][1:] == before["http"]["history"][WALKTHROUGH_KEY], final
            write_json(run / "processes.json", {"server_before": server.process.pid, "server_after": restarted.process.pid,
                                                "exporter": child.process.pid, "http_port": port})

    assert all(process.process.poll() is not None for process in (server, restarted, child))
    print(f"PASS: one browser tab and one exporter read v{version} after the next save. "
          "The exporter exited 0 and both service processes stopped.", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--browser", choices=("chromium", "msedge"), default="chromium")
    parser.add_argument("--h2", action="store_true", help="use an empty in-memory database after restart")
    args = parser.parse_args()
    if not __debug__:
        parser.error("Run with Python assertions enabled.")
    if not JAR.is_file() or not CLIENT_JAR.is_file():
        parser.error("Build the server and client JARs with Maven first.")
    if not args.h2:
        for executable in ("mysql", "mysqld", "mysqladmin"):
            if shutil.which(executable) is None:
                parser.error(f"Put {executable} on PATH.")
    parent = ROOT / "docs/delete" / ("Config-Plan121" if args.h2 else "Config-Plan63")
    parent.mkdir(parents=True, exist_ok=True)
    run = Path(tempfile.mkdtemp(prefix="h2-export-" if args.h2 else "mysql-export-", dir=parent))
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
        database = nullcontext((None, os.environ, None)) if args.h2 else private_mysql(instance)
        with database as (sql, env, _):
            if sql is not None:
                identity = instance_identity(sql, env, instance)
                write_json(run / "mysql.json", identity)
                print(f"Private MySQL {identity['version']} on loopback port {identity['port']}", flush=True)
            exercise(browser, run, sql, env)
    if not args.h2:
        print("Private MySQL stopped.", flush=True)


if __name__ == "__main__":
    main()
