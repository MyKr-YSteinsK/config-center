"""Exercise the copied client JAR against an isolated H2 server."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import tempfile
import time
from urllib.parse import urlencode

from jar_process import LoggedProcess, resolve_java
from write_outcome import CONFIGS, JAR, ROOT, request


CLIENT_JAR = ROOT / "config-center-client/target/config-center-client-1.0.0.jar"
SCOPE = {"app": "cli-smoke", "env": "dev"}
KEY = "cli-fixture-only"
USER = "smoke-user"
CONFIG_KEY = "smoke.config"


def write_config(port, path=CONFIGS, *, number=None, **intent):
    headers = {"Content-Type": "application/json", "X-API-Key": KEY}
    if number is not None:
        headers["Idempotency-Key"] = number
    return request(port, "POST", path, json.dumps({**SCOPE, "key": CONFIG_KEY, **intent}), headers)


def seed(port, value):
    created = write_config(port, value=value)
    created.expect()
    request(port, "POST", "/api/features",
            json.dumps({**SCOPE, "name": "smoke-feature", "enabled": True,
                        "rolloutPercentage": 0, "allowlist": [USER]}),
            {"Content-Type": "application/json", "X-API-Key": KEY}).expect()
    return created


def client_command(java, isolated_jar, port):
    home = isolated_jar.parent
    return [str(java), f"-Duser.home={home}", "-jar", str(isolated_jar),
            "--spring.config.location=classpath:/", f"--demo.baseUrl=http://127.0.0.1:{port}",
            f"--demo.app={SCOPE['app']}", f"--demo.env={SCOPE['env']}",
            "--demo.featureName=smoke-feature", f"--demo.userId={USER}"]


def smoke_client(command, home, run, env):
    for attempt, source, hits in ((1, "http-200", 0), (2, "etag-304", 1)):
        log = run / f"client-{attempt}.log"
        with LoggedProcess([*command, "--demo.watch.enabled=false"], log,
                           stage=f"client run {attempt}", cwd=ROOT.parent,
                           env=env, stop_timeout=10) as child:
            assert child.wait(30) == 0, f"Client exited unsuccessfully. Log: {log}"
        output = log.read_text(encoding="utf-8", errors="replace")
        assert f"source={source}" in output, log
        assert f"cacheHit={hits}, etag304={hits}" in output, log
        assert re.search(r'"value"\s*:\s*"from-h2"', output), log
        assert re.search(r'"enabled"\s*:\s*true', output), log
        assert re.search(r'"bucket"\s*:\s*-1\b', output), log
        assert (home / ".config-center-client-cache-exact-v1.json").is_file(), log
        print(f"Client run {attempt}: {source}, config and allowlisted feature read, exit 0", flush=True)


def config_value(row):
    return row["version"], row["value"]


def check_state(port, stage, reply, *, revision, versions):
    current = request(port, "GET", f"{CONFIGS}/{CONFIG_KEY}?{urlencode(SCOPE)}").expect()
    history = request(port, "GET", f"{CONFIGS}/history?{urlencode({**SCOPE, 'key': CONFIG_KEY})}").expect()
    watch = request(port, "GET", f"{CONFIGS}/watch?{urlencode({**SCOPE, 'sinceVersion': 0, 'timeoutSeconds': 1})}").expect()
    returned = config_value(reply.body["data"]) if reply.body["data"] is not None else None
    current_value = config_value(current)
    history_values = [config_value(row) for row in history]
    print(f"{stage}: HTTP {reply.status}/{reply.body['code']}, trace={reply.trace}, "
          f"replayed={reply.replayed}, returned={returned}, current={current_value}, history={history_values}, "
          f"revision={watch['latestVersion']}", flush=True)
    assert reply.trace, (stage, reply)
    assert current_value == versions[0] and current["key"] == CONFIG_KEY, (stage, current)
    assert history_values == versions, (stage, history)
    assert watch == {"changed": True, "latestVersion": revision}, (stage, watch)
    return current, history, watch


def pending_waiters(port):
    metrics = request(port, "GET", "/actuator/metrics/config_center_watch_pending").body
    return metrics["measurements"][0]["value"]


def wait_for_confirmed_round(child, port, revision, value, *, wait_for_next=False):
    marker = (f"\nWatch round {revision}/3 complete: observedRevision={revision}, "
              f"confirmedCursor={revision}, pendingSync=false, source=")
    deadline = time.monotonic() + 25
    while True:
        output = child.log.read_text(encoding="utf-8", errors="replace")
        before, found, after = output.partition(marker)
        source, newline, _ = after.partition("\n")
        if found and newline and (not wait_for_next or pending_waiters(port) == 1):
            _, refresh, rendered = before.rpartition("\nwatch refresh: ")
            assert refresh, f"Missing configuration refresh for revision {revision}"
            result = json.loads(rendered.split("\n", 1)[1])
            assert result["code"] == 0, result
            assert [(row["key"], *config_value(row)) for row in result["data"]] == [
                (CONFIG_KEY, revision, value)], result
            assert source == "http-200" or (revision == 1 and source == "etag-304"), source
            print(f"CLI confirmed revision {revision}: value={value}, source={source}", flush=True)
            return
        exit_code = child.process.poll()
        if exit_code is not None:
            raise RuntimeError(f"CLI exited {exit_code} while waiting for revision {revision}. Log: {child.log}")
        if time.monotonic() >= deadline:
            raise RuntimeError(f"Timed out waiting for CLI revision {revision} and its expected Watch state. "
                               f"Log: {child.log}")
        time.sleep(0.1)


def play_config_change(port, command, run, env, created):
    first_version = [(1, "10")]
    updated_versions = [(2, "20"), *first_version]
    rolled_back_versions = [(3, "10"), *updated_versions]
    number = "config-change-update"
    intent = {"value": "20", "expectedVersion": 1}
    check_state(port, "Create v1", created, revision=1, versions=first_version)

    watch_command = [*command, "--demo.watch.enabled=true", "--demo.watch.rounds=3",
                     "--demo.watch.timeoutSeconds=30"]
    with LoggedProcess(watch_command, run / "client-watch.log", stage="config change Watch",
                       cwd=run, env=env, stop_timeout=10) as child:
        wait_for_confirmed_round(child, port, 1, "10", wait_for_next=True)

        updated = write_config(port, number=number, **intent)
        saved = updated.expect()
        assert updated.replayed == "false" and config_value(saved) == (2, "20"), updated
        committed = check_state(port, "Numbered update v2", updated, revision=2, versions=updated_versions)
        wait_for_confirmed_round(child, port, 2, "20", wait_for_next=True)

        conflict = write_config(port, value="stale-value", expectedVersion=1)
        conflict.expect(409, 4091)
        after_conflict = check_state(port, "Stale write rejected", conflict, revision=2, versions=updated_versions)
        assert after_conflict == committed, "Stale write changed the committed state"

        rolled_back = write_config(port, CONFIGS + "/rollback", targetVersion=1)
        assert config_value(rolled_back.expect()) == (3, "10"), rolled_back
        restored = check_state(port, "Rollback to original value", rolled_back, revision=3, versions=rolled_back_versions)
        wait_for_confirmed_round(child, port, 3, "10")
        assert child.wait(35) == 0, f"CLI exited unsuccessfully. Log: {child.log}"
        end = child.log.read_text(encoding="utf-8", errors="replace")
        assert "Watch ended: reason=completed, observedRevision=3, confirmedCursor=3, pendingSync=false" in end, child.log

        replay = write_config(port, number=number, **intent)
        assert replay.expect() == saved and replay.replayed == "true" and replay.trace != updated.trace, replay
        after_replay = check_state(port, "Replay original v2", replay, revision=3, versions=rolled_back_versions)
        assert after_replay == restored, "Replay changed the rolled-back state"
        assert pending_waiters(port) == 0, "Watch left a pending waiter after completion"
        print("PASS: CLI exited 0 after confirming revisions 1, 2 and 3; replay left v3 in place.", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scenario", choices=("smoke", "config-change"), default="smoke",
                        help="run the default CLI smoke or the configuration change walkthrough")
    args = parser.parse_args()
    if not __debug__:
        parser.error("Run without Python optimization to keep the acceptance checks enabled.")
    assert JAR.is_file() and CLIENT_JAR.is_file(), "Build both JARs with the Maven Wrapper first."
    target = ROOT / "target"
    target.mkdir(exist_ok=True)
    run = Path(tempfile.mkdtemp(prefix="standalone-cli-", dir=target))
    client_home = run / "client"
    client_home.mkdir()
    isolated_jar = client_home / CLIENT_JAR.name
    shutil.copyfile(CLIENT_JAR, isolated_jar)
    print(f"Logs: {run}", flush=True)
    java = resolve_java()
    if args.scenario == "config-change":
        for label, path in (("Server", JAR), ("Client", isolated_jar)):
            with path.open("rb") as artifact:
                print(f"{label} JAR SHA-256: {hashlib.file_digest(artifact, 'sha256').hexdigest()}", flush=True)
    excluded = ("SPRING_", "SERVER_", "SECURITY_", "LOGGING_", "MANAGEMENT_", "RATE_LIMIT_", "CONFIG_WATCH_",
                "CONFIG_CENTER_", "DEMO_", "JDK_JAVA_OPTIONS", "_JAVA_OPTIONS", "JAVA_TOOL_OPTIONS")
    env = {name: value for name, value in os.environ.items() if not name.upper().startswith(excluded)}
    env["JAVA_TOOL_OPTIONS"] = f'-Djava.io.tmpdir="{run.as_posix()}" -Dfile.encoding=UTF-8'
    command = [str(java), "-jar", str(JAR), "--spring.config.location=classpath:/",
               "--spring.profiles.active=local", "--server.address=127.0.0.1", "--server.port=0",
               "--rate-limit.enabled=false", f"--security.api-keys[0].key={KEY}",
               f"--security.api-keys[0].app={SCOPE['app']}", f"--security.api-keys[0].env={SCOPE['env']}"]
    server = LoggedProcess(command, run / "server.log", stage="standalone CLI H2 server", cwd=run,
                           env=env, stop_timeout=15)
    with server.serving(80) as port:
        cli = client_command(java, isolated_jar, port)
        if args.scenario == "config-change":
            play_config_change(port, cli, run, env, seed(port, "10"))
        else:
            seed(port, "from-h2")
            smoke_client(cli, client_home, run, env)


if __name__ == "__main__":
    main()
