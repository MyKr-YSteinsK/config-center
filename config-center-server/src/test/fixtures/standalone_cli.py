"""Exercise the copied client JAR against an isolated H2 server."""
import argparse
from contextlib import ExitStack, contextmanager
import hashlib
from http.server import ThreadingHTTPServer
import json
import os
from pathlib import Path
from queue import Empty, SimpleQueue
import re
import shutil
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import time
from urllib.parse import urlencode, urlsplit

from identity_upgrade import CliProxy, wait_until
from jar_process import JavaProbeError, LoggedProcess, ProcessStartupError, resolve_java
from write_outcome import CONFIGS, JAR, ROOT, TRACE, drop, request


CLIENT_JAR = ROOT / "config-center-client/target/config-center-client-1.0.0.jar"
CACHE_FILE = ".config-center-client-cache-exact-v1.json"
SCOPE = {"app": "cli-smoke", "env": "dev"}
KEY = "cli-fixture-only"
USER = "smoke-user"
CONFIG_KEY = "smoke.config"
FEATURES = "/api/features"
EXPORT_FLAG = "export.deduplicate"
URL_PREFIX = "/config%20demo/%E5%8C%BA"
# Non-sorted input detects exporters which reorder IDs before truncating.
EXPORT_IDS = [f"record-{i:02d}" for i in (14, 3, 12, 7, 1, 15, 4, 9, 11, 2, 10, 13, 6, 8, 5)]


def post_scoped(port, path, *, number=None, scope=SCOPE, api_key=KEY, **intent):
    headers = {"Content-Type": "application/json", "X-API-Key": api_key}
    if number is not None:
        headers["Idempotency-Key"] = number
    return request(port, "POST", path, json.dumps({**scope, **intent}), headers)


def write_config(port, path=CONFIGS, *, number=None, scope=SCOPE, api_key=KEY, **intent):
    return post_scoped(port, path, number=number, scope=scope, api_key=api_key, key=CONFIG_KEY, **intent)


def seed(port, value, *, scope=SCOPE, api_key=KEY):
    created = write_config(port, value=value, scope=scope, api_key=api_key)
    created.expect()
    post_scoped(port, FEATURES, scope=scope, api_key=api_key, name="smoke-feature", enabled=True,
                rolloutPercentage=0, allowlist=[USER]).expect()
    return created


def client_command(java, isolated_jar, port, *, prefix="", scope=SCOPE, home=None):
    if home is None:
        home = isolated_jar.parent
    return [str(java), f"-Duser.home={home}", "-jar", str(isolated_jar),
            "--spring.config.location=classpath:/", f"--demo.baseUrl=http://127.0.0.1:{port}{prefix}",
            f"--demo.app={scope['app']}", f"--demo.env={scope['env']}",
            "--demo.featureName=smoke-feature", f"--demo.userId={USER}"]


def smoke_startup_diagnostics(command, home, run, env):
    # Keep a test port bound without listening, so another process cannot take it.
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as closed:
        closed.bind(("127.0.0.1", 0))
        address = f"127.0.0.1:{closed.getsockname()[1]}"
        cases = (
            ("missing-scheme", address, "ERROR: Invalid --demo.baseUrl."),
            ("connection-refused", f"http://{address}",
             "Check that Config Center is running and the port in --demo.baseUrl is correct."),
        )
        for stage, url, hint in cases:
            args = [arg for arg in command if not arg.startswith("--demo.baseUrl=")]
            args.extend([f"--demo.baseUrl={url}", "--demo.watch.enabled=false"])
            log = run / f"client-{stage}.log"
            with LoggedProcess(args, log, stage=stage, cwd=run, env=env, stop_timeout=10) as child:
                assert child.wait(30) != 0, log
            output = log.read_text(encoding="utf-8", errors="replace")
            assert hint in output, log
            if stage == "connection-refused":
                assert "Network request failed after 3 attempts" in output, log
            else:
                assert "Network request failed" not in output, log
            print(f"{stage}: actionable hint, nonzero exit", flush=True)
    assert not (home / CACHE_FILE).exists()


def smoke_client(command, home, run, env):
    cache_file = home / CACHE_FILE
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
        assert cache_file.is_file(), log
        print(f"Client run {attempt}: {source}, config and allowlisted feature read, exit 0", flush=True)
        if attempt == 1:
            entries = json.loads(cache_file.read_text(encoding="utf-8"))
            entries["unrelated-test-entry"] = {"etag": {"invalid": True}, "body": '{"code":0,"data":[]}'}
            cache_file.write_text(json.dumps(entries), encoding="utf-8")
            print("Added an unrelated malformed entry before restarting the CLI.", flush=True)


def smoke_prefixed_client(command, run, env, proxy):
    log = run / "client-prefixed.log"
    args = [*command, "--demo.watch.rounds=1", "--demo.watch.timeoutSeconds=1"]
    with LoggedProcess(args, log, stage="client with encoded base URL", cwd=run,
                       env=env, stop_timeout=10) as child:
        assert child.wait(30) == 0, f"Client exited unsuccessfully. Log: {log}"
    scope = {name: [value] for name, value in SCOPE.items()}
    expected = [
        (CONFIGS, scope, 200),
        (CONFIGS + "/watch", {**scope, "sinceVersion": ["0"], "timeoutSeconds": ["1"]}, 200),
        (CONFIGS, scope, 304),
        (FEATURES + "/evaluate", {**scope, "name": ["smoke-feature"], "userId": [USER]}, 200),
    ]
    assert proxy.prefixed_paths == [proxy.prefix + path for path, _, _ in expected], proxy.prefixed_paths
    assert [(path, query, status) for path, query, _, status in proxy.reads] == expected, proxy.reads
    output = log.read_text(encoding="utf-8", errors="replace")
    assert re.search(r'"value"\s*:\s*"from-h2"', output), log
    assert "Watch round 1/1 complete: observedRevision=1, confirmedCursor=1, pendingSync=false" in output, log
    assert re.search(r'"enabled"\s*:\s*true', output), log
    print(f"Encoded base prefix {proxy.prefix}: config 200, Watch 200, refresh 304, flag 200, exit 0", flush=True)


def config_value(row):
    return row["version"], row["value"]


def read_config_state(port, *, scope=SCOPE):
    current = request(port, "GET", f"{CONFIGS}/{CONFIG_KEY}?{urlencode(scope)}").expect()
    history = request(port, "GET", f"{CONFIGS}/history?{urlencode({**scope, 'key': CONFIG_KEY})}").expect()
    watch = request(port, "GET", f"{CONFIGS}/watch?{urlencode({**scope, 'sinceVersion': 0, 'timeoutSeconds': 1})}").expect()
    return current, history, watch


def check_state(port, stage, reply, *, revision, versions, scope=SCOPE):
    current, history, watch = read_config_state(port, scope=scope)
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


def wait_for_confirmed_round(child, port, revision, expected_rows, *, rounds=3, round_number=None, wait_for_next=False):
    number = revision if round_number is None else round_number
    marker = (f"\nWatch round {number}/{rounds} complete: observedRevision={revision}, "
              f"confirmedCursor={revision}, pendingSync=false, source=")
    deadline = time.monotonic() + 25
    while True:
        output = child.log.read_text(encoding="utf-8", errors="replace")
        before, found, after = output.partition(marker)
        details, newline, _ = after.partition("\n")
        if found and newline and (not wait_for_next or pending_waiters(port) == 1):
            _, refresh, rendered = before.rpartition("\nwatch refresh: ")
            assert refresh, f"Missing configuration refresh for revision {revision}"
            result = json.loads(rendered.split("\n", 1)[1])
            assert result["code"] == 0, result
            assert [(row["key"], *config_value(row)) for row in result["data"]] == expected_rows, result
            source = details.partition(",")[0]
            assert source == "http-200" or (number == 1 and source == "etag-304"), details
            print(f"CLI confirmed revision {revision}: rows={expected_rows}, source={details}", flush=True)
            return source
        exit_code = child.process.poll()
        if exit_code is not None:
            raise RuntimeError(f"CLI exited {exit_code} while waiting for revision {revision}. Log: {child.log}")
        if time.monotonic() >= deadline:
            raise RuntimeError(f"Timed out waiting for CLI revision {revision} and its expected Watch state. "
                               f"Log: {child.log}")
        time.sleep(0.1)


def verified_config_changes(port, created):
    """Read back real writes, including a numbered save whose first reply was dropped."""
    first_version = [(1, "10")]
    updated_versions = [(2, "20"), *first_version]
    rolled_back_versions = [(3, "10"), *updated_versions]
    assert config_value(created.expect()) == first_version[0], created
    check_state(port, "Create v1", created, revision=1, versions=first_version)
    yield "create", 1, "10"

    payload = json.dumps({**SCOPE, "key": CONFIG_KEY, "value": "20", "expectedVersion": 1}).encode("utf-8")
    headers = {"Content-Type": "application/json", "X-API-Key": KEY,
               "Idempotency-Key": "config-change-update", TRACE: "plan65-original"}
    updated = drop(port, payload, headers, forward=True)
    saved = updated.expect()
    assert updated.replayed == "false" and config_value(saved) == (2, "20"), updated
    committed = check_state(port, "Read back v2 after reply loss", updated, revision=2, versions=updated_versions)
    yield "update", 2, "20"

    def retry_original(trace):
        reply = request(port, "POST", CONFIGS, payload, {**headers, TRACE: trace})
        assert reply.expect() == saved and reply.replayed == "true" and reply.trace == trace, reply
        return reply

    retry = retry_original("plan65-retry")
    after_retry = check_state(port, "Recover the original reply", retry, revision=2, versions=updated_versions)
    assert after_retry == committed, "Retry changed the committed state"
    yield "retry", 2, "20"

    conflict = write_config(port, value="stale-value", expectedVersion=1)
    conflict.expect(409, 4091)
    after_conflict = check_state(port, "Stale write rejected", conflict, revision=2, versions=updated_versions)
    assert after_conflict == committed, "Stale write changed the committed state"
    yield "conflict", 2, "20"

    rolled_back = write_config(port, CONFIGS + "/rollback", targetVersion=1)
    assert config_value(rolled_back.expect()) == (3, "10"), rolled_back
    restored = check_state(port, "Rollback to original value", rolled_back, revision=3, versions=rolled_back_versions)
    yield "rollback", 3, "10"

    replay = retry_original("plan65-replay")
    after_replay = check_state(port, "Replay original v2", replay, revision=3, versions=rolled_back_versions)
    assert after_replay == restored, "Replay changed the rolled-back state"
    yield "replay", 3, "10"


def play_config_change(port, command, run, env, created):
    watch_command = [*command, "--demo.watch.enabled=true", "--demo.watch.rounds=3",
                     "--demo.watch.timeoutSeconds=30"]
    with LoggedProcess(watch_command, run / "client-watch.log", stage="config change Watch",
                       cwd=run, env=env, stop_timeout=10) as child:
        for stage, revision, value in verified_config_changes(port, created):
            if stage in ("create", "update", "rollback"):
                wait_for_confirmed_round(child, port, revision, [(CONFIG_KEY, revision, value)],
                                         wait_for_next=revision < 3)
            if stage == "rollback":
                assert child.wait(35) == 0, f"CLI exited unsuccessfully. Log: {child.log}"
                end = child.log.read_text(encoding="utf-8", errors="replace")
                assert "Watch ended: reason=completed, observedRevision=3, confirmedCursor=3, pendingSync=false" in end, child.log
        assert pending_waiters(port) == 0, "Watch left a pending waiter after completion"
        print("PASS: CLI exited 0 after confirming revisions 1, 2 and 3; replay left v3 in place.", flush=True)


def complete_log_lines(child, log, expectation):
    deadline = time.monotonic() + 25
    while time.monotonic() < deadline:
        position = log.tell()
        line = log.readline()
        if line.endswith(b"\n"):
            yield line
            continue
        log.seek(position)
        if child.process.poll() is not None:
            raise RuntimeError(f"Export client exited while waiting for {expectation}. Log: {child.log}")
        time.sleep(0.05)
    raise RuntimeError(f"Timed out waiting for {expectation}. Log: {child.log}")


def read_export_event(child, log, prefix, *, expected=None):
    for line in complete_log_lines(child, log, f"{prefix!r} {expected}"):
        if line.startswith(prefix):
            event = json.loads(line[len(prefix):])
            if expected is None or event == expected:
                return event


def wait_for_watch_progress(child, log, prefix, progress, *, expect_no_policy=False):
    for line in complete_log_lines(child, log, progress):
        if expect_no_policy:
            assert not line.startswith(b"Export policy "), f"Unconfirmed policy during outage: {line!r}"
        rendered = line.decode("utf-8").strip()
        if rendered.startswith(prefix) and progress in rendered:
            print(rendered, flush=True)
            return rendered


@contextmanager
def export_session(command, run, env, *, key=CONFIG_KEY, exit_code=0):
    command = [*command, f"--demo.export.key={key}", "--demo.watch.timeoutSeconds=2"]
    with LoggedProcess(command, run / "client-export.log", stage="export consumer", cwd=run,
                       env=env, stdin=subprocess.PIPE, stop_timeout=10) as child:
        with child.process.stdin, child.log.open("rb") as events:
            yield child, events
        assert child.wait(15) == exit_code, f"Unexpected consumer exit status. Log: {child.log}"


def send_export_batch(child, batch):
    child.process.stdin.write((json.dumps(batch) + "\n").encode("utf-8"))
    child.process.stdin.flush()


def submit_export_batch(child, events, batch):
    send_export_batch(child, batch)
    return read_export_event(child, events, b"Export result ")


def check_export_batch(child, events, stage, expected, *, batch=EXPORT_IDS):
    result = submit_export_batch(child, events, batch)
    assert result == expected, (stage, result, child.log)
    print(f"{stage}: consumer PID {child.process.pid}, {result}", flush=True)


def play_export(port, command, run, env):
    with export_session(command, run, env) as (child, events):
        missing = {"error": "export key missing"}
        read_export_event(child, events, b"Export policy ", expected=missing)
        check_export_batch(child, events, "Before key creation", missing)
        for stage, version, value in verified_config_changes(port, write_config(port, value="10")):
            if stage in ("create", "update", "rollback"):
                policy = {"version": version, "limit": int(value)}
                read_export_event(child, events, b"Export policy ", expected=policy)
            check_export_batch(child, events, stage, {"version": version, "ids": EXPORT_IDS[:int(value)]})
    print("PASS: one Java consumer exported 10, 15, 15, 15, 10, 10 records in input order and exited 0. "
          "The numbered update has one history row.", flush=True)


def play_export_closed_output(port, command, run, env, *, scope=SCOPE, api_key=KEY):
    created = write_config(port, value="10", scope=scope, api_key=api_key)
    created.expect()
    before = check_state(port, "Before export", created, revision=1, versions=[(1, "10")], scope=scope)
    stdout_log = run / "client-before-pipe-close.log"
    stderr_log = run / "client-after-pipe-close.log"
    batch = (json.dumps(EXPORT_IDS) + "\n").encode("utf-8")
    args = [*command, f"--demo.export.key={CONFIG_KEY}", "--demo.watch.timeoutSeconds=10"]
    messages = SimpleQueue()
    prefix = b"Export result "

    def receive_first_export(stdout):
        with stdout_log.open("wb") as log:
            for line in stdout:
                log.write(line)
                if line.startswith(prefix):
                    messages.put(line)
                    return
        messages.put(None)

    # On timeout, stop the child before closing a pipe the reader thread may be using.
    with ExitStack() as pipes, LoggedProcess(args, stderr_log, stage="export into a pipe", cwd=run, env=env,
                                             stop_timeout=10, stdin=subprocess.PIPE, separate_stdout=True) as child:
        sender = pipes.enter_context(child.process.stdin)
        receiver = pipes.enter_context(child.process.stdout)
        reader = threading.Thread(target=receive_first_export, args=(receiver,), daemon=True)
        reader.start()
        sender.write(batch)
        sender.flush()
        try:
            received = messages.get(timeout=35)
        except Empty:
            raise AssertionError(f"No first export received. Logs: {stdout_log}, {stderr_log}") from None
        assert received is not None, (stdout_log, stderr_log)
        reader.join(2)
        assert not reader.is_alive(), stdout_log
        assert json.loads(received[len(prefix):]) == {"version": 1, "ids": EXPORT_IDS[:10]}, received
        wait_until(lambda: pending_waiters(port) == 1, 10, "exporter Watch registration")
        print("First batch delivered 10 records; one Watch request is waiting.", flush=True)
        receiver.close()
        sender.write(batch)
        sender.flush()
        code = child.wait(12)  # Keep stdin open until the exporter handles the failed write.
        print(f"Closed the stdout reader and submitted the second batch; exit {code}.", flush=True)

    assert code == 1, (code, stderr_log)
    wait_until(lambda: pending_waiters(port) == 0, 15, "Watch slot to be released after exporter exit")
    assert check_state(port, "After pipe failure", created, revision=1, versions=[(1, "10")], scope=scope) == before
    print("Watch waiters returned to zero; current value and history are intact.", flush=True)
    assert stderr_log.read_text(encoding="utf-8").splitlines().count("ERROR: could not write export output") == 1, stderr_log
    print("The output error reached stderr with the result pipe closed.", flush=True)


def play_export_limit_repair(port, command, run, env):
    invalid = {"error": "export limit must be a positive integer"}
    history = []
    cache = run / "client" / CACHE_FILE
    created = write_config(port, value="0")
    created.expect()
    with export_session(command, run, env) as (child, events):
        def check(stage, reply, version, value, policy, result):
            assert config_value(reply.expect()) == (version, value), reply
            history.insert(0, (version, value))
            state = check_state(port, stage, reply, revision=version, versions=history)
            assert read_export_event(child, events, b"Export policy ") == policy, child.log
            if version == 3:
                wait_for_watch_progress(child, events, "Export status:",
                                        "configuration version 3 has an invalid export limit. "
                                        "Enter digits for a value from 1 to 2147483647. "
                                        "Using last usable version 2 (limit 12).")
            wait_for_watch_progress(child, events, "Watch round ",
                                    f"observedRevision={version}, confirmedCursor={version}, pendingSync=false")
            cached_etag(cache, (version, value))
            check_export_batch(child, events, stage, result)
            return state

        check("Invalid on startup", created, 1, "0", invalid, invalid)
        v2 = {"version": 2, "ids": EXPORT_IDS[:12]}
        check("Valid update", write_config(port, value="12", expectedVersion=1), 2, "12",
              {"version": 2, "limit": 12}, v2)
        check("Invalid update", write_config(port, value="2147483648", expectedVersion=2), 3, "2147483648",
              invalid, v2)
        rolled_back = write_config(port, CONFIGS + "/rollback", targetVersion=2, expectedVersion=3,
                                   reason="Restore a usable export limit")
        _, rows, _ = check("Rollback", rolled_back, 4, "12", {"version": 4, "limit": 12},
                           {"version": 4, "ids": EXPORT_IDS[:12]})
        assert rows[0]["action"] == "ROLLBACK" and rows[0]["reason"] == (
            "rollback-to=2, Restore a usable export limit"), rows[0]
    results = [line for line in child.log.read_text(encoding="utf-8").splitlines() if line.startswith("Export result ")]
    assert len(results) == 4, results
    wait_until(lambda: pending_waiters(port) == 0, 8, "policy repair export to release its Watch waiter")
    print("PASS: one exporter handled invalid v1, valid v2, invalid v3 and rollback v4; exit 0.", flush=True)


def check_mixed_export_file(command, run, env, mode, cases):
    batch_file = run / f"mixed-{mode}.jsonl"
    batch_file.write_bytes("\n".join(line for line, _ in cases).encode("utf-8"))
    log = run / f"client-mixed-{mode}.log"
    args = [*command, f"--demo.export.key={CONFIG_KEY}", "--demo.watch.timeoutSeconds=2"]
    with batch_file.open("rb") as batch, LoggedProcess(args, log, stage=f"mixed {mode} export", cwd=run, env=env,
                                                      stdin=batch, stop_timeout=10) as child:
        code = child.wait(30)
    prefix = "Export result "
    results = [json.loads(line.removeprefix(prefix)) for line in log.read_text(encoding="utf-8").splitlines()
               if line.startswith(prefix)]
    assert results == [expected for _, expected in cases], (mode, results, log)
    assert code == 0, (mode, code, log)
    for number, result in enumerate(results, 1):
        print(f"{mode} line {number}: {json.dumps(result, ensure_ascii=False)}", flush=True)
    print(f"{mode}: {len(results)} ordered results; exit {code}", flush=True)


def play_export_mixed(port, command, run, env, proxy):
    created = write_config(port, value="3")
    assert config_value(created.expect()) == (1, "3"), created
    initial = check_state(port, "Before mixed files", created, revision=1, versions=[(1, "3")])

    ids = ["record-14", "record-03", "record-14", "record-07"]
    array_error = {"error": "expected a JSON array of string IDs"}
    plain = [
        (json.dumps(ids), {"version": 1, "ids": ids[:3]}),
        ('["truncated"', array_error),
        ("[]", {"version": 1, "ids": []}),
        ("", array_error),
        (json.dumps(ids[::-1]), {"version": 1, "ids": ids[::-1][:3]}),
        (json.dumps([*ids, 17]), array_error),
        ('["valid"] {}', array_error),
        ('["末尾", "é"]', {"version": 1, "ids": ["末尾", "é"]}),
    ]
    check_mixed_export_file(command, run, env, "plain", plain)
    evaluate_path = FEATURES + "/evaluate"
    assert not any(path == evaluate_path for path, _, _, _ in proxy.reads)

    allowed, outside = "qa+mixed", "outside-mixed"
    post_scoped(port, FEATURES, name=EXPORT_FLAG, enabled=True, rolloutPercentage=0, allowlist=[allowed]).expect()
    decisions = {}
    for user, enabled in ((allowed, True), (outside, False)):
        decision = request(port, "GET", evaluate_path + "?" + urlencode(
            {**SCOPE, "name": EXPORT_FLAG, "userId": user})).expect()
        assert (decision["name"], decision["userId"], decision["enabled"]) == (EXPORT_FLAG, user, enabled), decision
        decisions[user] = {key: decision[key] for key in ("enabled", "bucket", "decision")}
    shape_error = {"error": "expected a JSON object with userId and an ids array of strings"}
    user_error = {"error": "expected a nonblank userId of at most 200 characters"}
    flagged = [
        (json.dumps({"userId": allowed, "ids": ids}),
         {"version": 1, "ids": ["record-14", "record-03", "record-07"], "deduplication": decisions[allowed]}),
        ('{"userId":', shape_error),
        (json.dumps({"userId": outside, "ids": ids}),
         {"version": 1, "ids": ids[:3], "deduplication": decisions[outside]}),
        (json.dumps({"userId": allowed, "ids": [*ids, 17]}), shape_error),
        (json.dumps({"userId": " ", "ids": ids}), user_error),
        (json.dumps(ids), shape_error),
        (json.dumps({"userId": allowed, "ids": ["末尾", "末尾", "é"]}, ensure_ascii=False),
         {"version": 1, "ids": ["末尾", "é"], "deduplication": decisions[allowed]}),
    ]
    check_mixed_export_file([*command, f"--demo.export.deduplicateFlag={EXPORT_FLAG}"], run, env, "flagged", flagged)
    actual = [(query, validator, status) for path, query, validator, status in proxy.reads if path == evaluate_path]
    expected = [({**{key: [value] for key, value in SCOPE.items()}, "name": [EXPORT_FLAG], "userId": [user]}, None, 200)
                for user in (allowed, outside, allowed)]
    assert actual == expected, actual
    print("Only the three valid flagged batches evaluated the feature.", flush=True)
    assert check_state(port, "After mixed files", created, revision=1, versions=[(1, "3")]) == initial
    return initial


def run_export_mixed(port, java, jar, run, env):
    with read_proxy(port) as proxy:
        state = play_export_mixed(port, client_command(java, jar, proxy.server_port), run, env, proxy)
    assert pending_waiters(port) == 0, "Mixed export left a pending Watch waiter"
    return state


def export_scope_summary(scope=SCOPE, key=CONFIG_KEY):
    return " Selected scope: " + json.dumps({**scope, "key": key}, ensure_ascii=False)


def play_export_jsonl(port, command, run, env):
    created = seed(port, "3")
    assert config_value(created.expect()) == (1, "3"), created
    ordinary = [*command, "--demo.watch.enabled=false"]
    missing_key = CONFIG_KEY + "-缺失"
    missing_limit = [*command, f"--demo.export.key={missing_key}", "--demo.watch.timeoutSeconds=2"]
    command = [*command, f"--demo.export.key={CONFIG_KEY}", "--demo.watch.timeoutSeconds=2"]
    source = run / "input.jsonl"
    output = run / "results.jsonl"
    wrapper = ROOT / "config-center-client/scripts/export_jsonl.py"
    wrapper_args = [sys.executable, "-B", str(wrapper), "--input", str(source), "--output", str(output), "--log"]
    error = {"error": "expected a JSON array of string IDs"}
    first = {"version": 1, "ids": ["中文", "é", "中文"]}
    last = {"version": 1, "ids": ["末尾"]}

    def export(stage, child_command, code, *, batch_summary=None, error_text=None, scope_key=None, properties=None):
        diagnostics = run / f"export-jsonl-{stage}.log"
        child_env = {**env, "PYTHONIOENCODING": "utf-8"}
        if properties is not None:
            child_env["SPRING_APPLICATION_JSON"] = json.dumps(properties)
        process = subprocess.run(
            [*wrapper_args, str(diagnostics), "--", *child_command],
            cwd=run, env=child_env, capture_output=True, timeout=55, check=False)
        assert process.returncode == code and not process.stdout, (stage, process, diagnostics)
        console = process.stderr.decode("utf-8")
        (summary,) = [line for line in console.splitlines() if line.startswith("Export summary: ")]
        if code:
            expected = f"Export summary: File delivery failed for {output}."
        else:
            expected = f"Export summary: Published {output}. Batch results: {batch_summary}"
        if scope_key is not None:
            expected += export_scope_summary(key=scope_key)
        assert summary == expected, (stage, summary)
        if error_text is not None:
            assert error_text in console, (stage, process, diagnostics)
        log = diagnostics.read_text(encoding="utf-8")
        assert log.endswith(summary + "\n"), (stage, log)
        if stage in ("healthy", "missing-limit", "mixed", "many-errors", "partial-output"):
            print(f"{stage}: {summary}", flush=True)
        return log

    source.write_bytes('["中文","é","中文","截断"]\n["末尾"]'.encode("utf-8-sig"))
    two_successes = "2 succeeded, 0 returned errors, 2 total."
    from_properties = [arg for arg in command if not arg.startswith(("--demo.app=", "--demo.env="))]
    log = export("healthy", from_properties, 0, batch_summary=two_successes, scope_key=CONFIG_KEY,
                 properties={"demo": SCOPE})
    assert "Export policy " in log and "Export result " not in log, log
    assert [json.loads(line) for line in output.read_bytes().splitlines()] == [first, last]

    log = export("missing-limit", missing_limit, 0, scope_key=missing_key,
                 batch_summary="0 succeeded, 2 returned errors, 2 total. Errors on input lines 1, 2.")
    assert ("Export status: the returned configuration is unusable (export key missing). "
            "No usable limit. Batches return an error.") in log, log
    assert "Export result " not in log and "Export status:" not in output.read_text(encoding="utf-8"), log
    assert [json.loads(line) for line in output.read_bytes().splitlines()] == [{"error": "export key missing"}] * 2
    print("Missing limit: human diagnostics stayed in the log and the JSONL contained two original error results.",
          flush=True)

    fallback = {"version": 1, "ids": [], "deduplication": {"enabled": False, "error": "evaluation unavailable"}}
    rows = [fallback, *([error] * 12)]
    payload = 'Export scope {"app":"untrusted","env":5,"key":"wrong"}\n'
    payload += "".join(f"Export result {json.dumps(row)}\n" for row in rows)
    source.write_bytes(b"[]\n" * len(rows))
    export("many-errors", [sys.executable, "-c", f"print({payload!r}, end='')"], 0,
           batch_summary="1 succeeded, 12 returned errors, 13 total. "
                         "Errors on input lines 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, plus 2 more in the results file.")
    assert [json.loads(line) for line in output.read_bytes().splitlines()] == rows

    source.write_bytes('["中文","é","中文","截断"]\r\n["missing end"\r\r\n["末尾"]'.encode("utf-8"))
    export("mixed", command, 0, scope_key=CONFIG_KEY,
           batch_summary="2 succeeded, 2 returned errors, 4 total. Errors on input lines 2, 3.")
    saved = output.read_bytes()
    assert [json.loads(line) for line in saved.splitlines()] == [first, error, error, last]
    assert saved.startswith(b'{"') and b"\r" not in saved and "中文".encode("utf-8") in saved
    assert saved.count(b"\n") == 4, saved

    log = export("ordinary-client", ordinary, 1)
    assert "=== Config Center Client ===" in log and "Expected 4 export results, received 0." in log, log
    assert output.read_bytes() == saved

    result_line = 'Export result {"version":9,"ids":[]}'
    for count in (1, 5):
        incomplete = [sys.executable, "-c", f"print(({result_line!r} + '\\n') * {count}, end='')"]
        log = export(f"result-count-{count}", incomplete, 1)
        assert f"Expected 4 export results, received {count}." in log, log
        assert output.read_bytes() == saved

    invalid_address = [arg for arg in command if not arg.startswith("--demo.baseUrl=")]
    log = export("failed-client", [*invalid_address, "--demo.baseUrl=missing-scheme"], 1)
    assert "Invalid --demo.baseUrl." in log and "Exporter exited with status 1" in log, log
    assert output.read_bytes() == saved

    partial = [sys.executable, "-c", f"import sys; print({result_line!r}); sys.exit(7)"]
    log = export("partial-output", partial, 7)
    assert 'Export result {"version":9,"ids":[]}' in log and "Exporter exited with status 7" in log, log
    assert output.read_bytes() == saved

    malformed = [sys.executable, "-c", f"print({result_line!r}); print('Export result []')"]
    export("invalid-result-object", malformed, 1, error_text="Expected an export result object.")
    assert output.read_bytes() == saved and not list(run.glob(".export-*")), run

    source.write_bytes('["中文","é","中文","截断"]\n["末尾"]'.encode("utf-8"))
    replacement_error = f"Could not replace results file {output}"
    with ExitStack() as release:
        prior = output
        if os.name == "nt":
            holder_log = run / "result-holder.log"
            holder_script = ('import sys\nwith open(sys.argv[1], "rb"):\n'
                             '    print("held", flush=True)\n    sys.stdin.buffer.read(1)')
            holder = release.enter_context(LoggedProcess(
                [sys.executable, "-B", "-c", holder_script, str(output)], holder_log, stage="result file holder",
                cwd=run, env=env, stop_timeout=5, stdin=subprocess.PIPE))
            wait_until(lambda: b"held" in holder_log.read_bytes(), 5, "results file to be held")
        else:
            prior = run / "previous-results.jsonl"
            output.rename(prior)
            release.callback(prior.rename, output)
            output.mkdir()
            release.callback(output.rmdir)
        log = export("replace", command, 1, error_text=replacement_error, scope_key=CONFIG_KEY)
        assert replacement_error in log and "Export policy " in log, log
        assert prior.read_bytes() == saved and not list(run.glob(".export-*"))
        if os.name == "nt":
            assert "close it before retrying" in log and holder.process.poll() is None
            holder.process.stdin.close()
            assert holder.wait(5) == 0
    assert output.read_bytes() == saved
    log = export("replace", command, 0, batch_summary=two_successes, scope_key=CONFIG_KEY)
    assert log.count(replacement_error) == 1, log
    assert [json.loads(line) for line in output.read_bytes().splitlines()] == [first, last]

    source.write_bytes(b"[]\n")
    closed_log = run / "export-jsonl-closed-console.log"
    read_end, write_end = os.pipe()
    os.close(read_end)
    with os.fdopen(write_end, "wb") as closed_console:
        delivered = subprocess.run(
            [*wrapper_args, str(closed_log), "--", sys.executable, "-c", f"print({result_line!r})"],
            cwd=run, env=env, stdout=subprocess.PIPE, stderr=closed_console, timeout=15, check=False)
        rejected = subprocess.run(
            [*wrapper_args, str(closed_log), "--", *partial],
            cwd=run, env=env, stdout=subprocess.PIPE, stderr=closed_console, timeout=15, check=False)
    assert delivered.returncode == 0 and not delivered.stdout, delivered
    assert rejected.returncode == 7 and not rejected.stdout, rejected
    assert [json.loads(line) for line in output.read_bytes().splitlines()] == [{"version": 9, "ids": []}]
    closed_summaries = [line for line in closed_log.read_text(encoding="utf-8").splitlines()
                        if line.startswith("Export summary: ")]
    assert closed_summaries == [
        f"Export summary: Published {output}. Batch results: 1 succeeded, 0 returned errors, 1 total.",
        f"Export summary: File delivery failed for {output}.",
    ], closed_summaries

    for stage, content in (("empty", b""), ("bom-only", bytes.fromhex("efbbbf"))):
        source.write_bytes(content)
        export(stage, command, 0, batch_summary="0 succeeded, 0 returned errors, 0 total.", scope_key=CONFIG_KEY)
        assert output.read_bytes() == b"", stage
    source.write_bytes(bytes.fromhex("efbb"))
    export("incomplete-bom", command, 0, scope_key=CONFIG_KEY,
           batch_summary="0 succeeded, 1 returned errors, 1 total. Errors on input lines 1.")
    assert [json.loads(line) for line in output.read_bytes().splitlines()] == [error]
    assert not list(run.glob(".export-*")), run
    check_state(port, "After file exports", created, revision=1, versions=[(1, "3")])
    wait_until(lambda: pending_waiters(port) == 0, 8, "file exports to release Watch slots")
    print("PASS: complete JSONL, preserved files on failures, successful retry after a blocked replacement, "
          "and accepted empty or BOM-only input.", flush=True)


class FixtureReadProxy(CliProxy):
    def do_GET(self):
        prefix = self.server.prefix
        if prefix:
            path = urlsplit(self.path).path
            self.server.prefixed_paths.append(path)
            if not path.startswith(prefix + "/"):
                self.send_error(404)
                return
            self.path = self.path.removeprefix(prefix)
        super().do_GET()

    def should_block(self, path):
        return path == self.server.blocked_path and self.server.block_reads.is_set()

    def response_headers(self, path, status, headers):
        if path != CONFIGS or status != 304:
            return headers
        replacement = self.server.config_304_etag
        outgoing = [(name, replacement if replacement and name.lower() == "etag" else value)
                    for name, value in headers]
        original_tag = next((value for name, value in headers if name.lower() == "etag"), None)
        outgoing_tag = next((value for name, value in outgoing if name.lower() == "etag"), None)
        self.server.config_304_headers.append((original_tag, outgoing_tag))
        return outgoing


@contextmanager
def read_proxy(port, blocked_path=None, *, prefix="", handler=FixtureReadProxy, listen_port=0):
    with ThreadingHTTPServer(("127.0.0.1", listen_port), handler) as proxy:
        # Finish any in-flight two-second Watch while the isolated backend is still alive.
        proxy.daemon_threads = False
        proxy.upstream = port
        proxy.blocked_path = blocked_path
        proxy.block_reads = threading.Event()
        proxy.reads = []
        proxy.config_304_etag = None
        proxy.config_304_headers = []
        proxy.prefix = prefix
        proxy.prefixed_paths = []
        worker = threading.Thread(target=proxy.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        worker.start()
        try:
            yield proxy
        finally:
            proxy.shutdown()
            worker.join()


@contextmanager
def block_cache_write(cache_file):
    if os.name == "nt":
        # An open CRT read handle shares reads but denies replacing the file on Windows.
        with cache_file.open("rb"):
            yield
    else:
        home = cache_file.parent
        original_mode = stat.S_IMODE(home.stat().st_mode)
        home.chmod(original_mode & ~0o222)
        try:
            yield
        finally:
            home.chmod(original_mode)


def read_cache_cli(command, run, env, proxy, stage, *, status, validator=None, expected=None):
    log = run / f"cache-{stage}.log"
    before = len(proxy.reads)
    with LoggedProcess([*command, "--demo.watch.enabled=false"], log, stage=stage,
                       cwd=run, env=env, stop_timeout=10) as child:
        code = child.wait(30)
    reads = [(tag, response) for path, _, tag, response in proxy.reads[before:] if path == CONFIGS]
    output = log.read_text(encoding="utf-8", errors="replace")
    _, marker, tail = output.partition("\ninitial fetch: ")
    headline, _, rendered = tail.partition("\n")
    print(f"{stage}: exit={code}, list HTTP={reads}, result={headline or 'no configuration'}", flush=True)
    assert reads == [(validator, status)] * (3 if status == 503 else 1), (reads, log)
    if expected is None:
        assert code == 1 and not marker and "HTTP_503 after 3 attempts" in output, log
    else:
        source = {200: "http-200", 304: "etag-304", 503: "stale-cache"}[status]
        assert code == 0 and marker and headline.endswith(f"source={source}"), log
        body, _ = json.JSONDecoder().raw_decode(rendered)
        assert body["code"] == 0 and [(row["key"], *config_value(row)) for row in body["data"]] == [
            (CONFIG_KEY, *expected)], (body, log)
    return output


def cached_etag(cache_file, expected):
    entry, = json.loads(cache_file.read_text(encoding="utf-8")).values()
    body = json.loads(entry["body"])
    assert body["code"] == 0 and [config_value(row) for row in body["data"]] == [expected], body
    assert entry["etag"], entry
    return entry["etag"]


def play_cache_recovery(port, command, home, run, env, proxy):
    cache_file = home / CACHE_FILE
    v1, v2 = (1, "saved-v1"), (2, "updated-v2")
    assert config_value(seed(port, v1[1]).expect()) == v1
    read_cache_cli(command, run, env, proxy, "seed", status=200, expected=v1)
    old_tag = cached_etag(cache_file, v1)
    old_bytes = cache_file.read_bytes()
    changed = write_config(port, value=v2[1], expectedVersion=v1[0])
    assert config_value(changed.expect()) == v2

    with block_cache_write(cache_file):
        blocked = read_cache_cli(command, run, env, proxy, "blocked-save", status=200, validator=old_tag, expected=v2)
        assert "WARN: failed to save cache file" in blocked and cache_file.read_bytes() == old_bytes
        assert not list(home.glob("config-cache-*.tmp")), "Failed save left a temporary file"

    proxy.block_reads.set()
    read_cache_cli(command, run, env, proxy, "restart-outage", status=503, validator=old_tag, expected=v1)
    assert cache_file.read_bytes() == old_bytes
    proxy.block_reads.clear()
    restored = read_cache_cli(command, run, env, proxy, "restore-save", status=200, validator=old_tag, expected=v2)
    assert "WARN: failed to save cache file" not in restored
    new_tag = cached_etag(cache_file, v2)
    assert new_tag != old_tag

    # A valid prefix followed by another JSON value is a corrupted cache file.
    damaged = cache_file.read_bytes() + b"\n{}"
    cache_file.write_bytes(damaged)
    proxy.block_reads.set()
    damaged_outage = read_cache_cli(command, run, env, proxy, "damaged-outage", status=503)
    assert cache_file.read_bytes() == damaged
    proxy.block_reads.clear()
    repaired = read_cache_cli(command, run, env, proxy, "damaged-online", status=200, expected=v2)
    assert cached_etag(cache_file, v2) == new_tag
    read_cache_cli(command, run, env, proxy, "restart-after-repair", status=304, validator=new_tag, expected=v2)

    assert f"WARN: failed to save cache file {cache_file}" in blocked
    assert "After restart, offline reads use the last saved copy if available." in blocked
    for output in (damaged_outage, repaired):
        assert f"WARN: failed to load cache file {cache_file}" in output
        assert "The client will try to read configuration from the service." in output


def play_export_recovery(port, command, run, env, proxy):
    v1, v2, invalid = (1, "10"), (2, "20"), (3, "invalid")
    first = write_config(port, value=v1[1])
    assert config_value(first.expect()) == v1
    check_state(port, "Initial limit", first, revision=1, versions=[v1])
    with export_session(command, run, env) as (child, events):
        read_export_event(child, events, b"Export policy ", expected={"version": 1, "limit": 10})
        wait_for_watch_progress(child, events, "Watch round ", "observedRevision=1, confirmedCursor=1, pendingSync=false")
        previous = {"version": 1, "ids": EXPORT_IDS[:10]}
        check_export_batch(child, events, "Healthy", previous)

        # Arm before the write so even the fastest notification cannot let the new list through.
        proxy.block_reads.set()
        start = len(proxy.reads)
        updated = write_config(port, value=v2[1], expectedVersion=1)
        assert config_value(updated.expect()) == v2
        committed = check_state(port, "Committed update", updated, revision=2, versions=[v2, v1])
        wait_for_watch_progress(child, events, "Export status:",
                                "configuration temporarily unavailable. Using last usable version 1 (limit 10).",
                                expect_no_policy=True)
        wait_for_watch_progress(child, events, "WARN: Watch recovery pending (watch refresh):",
                                "observedRevision=2, confirmedCursor=1, pendingSync=true, source=stale-cache",
                                expect_no_policy=True)
        check_export_batch(child, events, "While list reads return 503", previous)
        statuses = [status for path, _, _, status in proxy.reads[start:] if path == CONFIGS]
        assert statuses and set(statuses) == {503}, statuses
        print(f"Injected list responses before release: {statuses}", flush=True)
        proxy.block_reads.clear()

        active = {"version": 2, "ids": EXPORT_IDS}
        read_export_event(child, events, b"Export policy ", expected={"version": 2, "limit": 20})
        wait_for_watch_progress(child, events, "Watch round ",
                                "observedRevision=2, confirmedCursor=2, pendingSync=false, source=http-200")
        reads = proxy.reads[start:]
        transfers = [(path, status) for path, _, _, status in reads]
        first_failure = transfers.index((CONFIGS, 503))
        fresh_read = transfers.index((CONFIGS, 200))
        assert 0 < first_failure < fresh_read, transfers
        path, params, _, status = reads[first_failure - 1]
        assert (path, params["sinceVersion"], status) == (CONFIGS + "/watch", ["1"], 200), reads
        assert all(item == (CONFIGS, 503) for item in transfers[first_failure:fresh_read]), transfers
        print("Watch since=1 notified; only list retries until the fresh 200.", flush=True)
        check_export_batch(child, events, "After reconnect without another write", active)
        recovered = check_state(port, "Readback after recovery (original write response)", updated,
                                revision=2, versions=[v2, v1])
        assert recovered == committed, "Recovery changed server state"

        rejected = write_config(port, value=invalid[1], expectedVersion=2)
        assert config_value(rejected.expect()) == invalid
        check_state(port, "Invalid export limit committed", rejected, revision=3, versions=[invalid, v2, v1])
        reason = {"error": "export limit must be a positive integer"}
        read_export_event(child, events, b"Export policy ", expected=reason)
        print(f"Rejected policy: {reason['error']}", flush=True)
        wait_for_watch_progress(child, events, "Export status:",
                                "configuration version 3 has an invalid export limit. "
                                "Enter digits for a value from 1 to 2147483647. "
                                "Using last usable version 2 (limit 20).")
        wait_for_watch_progress(child, events, "Watch round ",
                                "observedRevision=3, confirmedCursor=3, pendingSync=false, source=http-200")
        check_export_batch(child, events, "Confirmed revision 3 with last valid key version 2", active)
    print("PASS: consumer exited 0; outage kept v1, recovery applied v2, invalid v3 preserved v2.", flush=True)


def play_export_startup(port, command, home, run, env, proxy, *, unchanged=False, scope=SCOPE, api_key=KEY):
    v1, v2 = (1, "10"), (2, "20")
    created = seed(port, v1[1], scope=scope, api_key=api_key)
    assert config_value(created.expect()) == v1
    read_cache_cli(command, run, env, proxy, "export-startup-seed", status=200, expected=v1)
    cache = home / CACHE_FILE
    old_tag, old_bytes = cached_etag(cache, v1), cache.read_bytes()
    saved = created if unchanged else write_config(port, value=v2[1], expectedVersion=1, scope=scope, api_key=api_key)
    versions = [v1] if unchanged else [v2, v1]
    revision, limit = versions[0]
    committed = check_state(port, "Saved before either restart", saved, revision=revision, versions=versions, scope=scope)

    batch_file = run / "export-startup-batch.jsonl"
    batch_file.write_text(json.dumps(EXPORT_IDS) + "\n", encoding="utf-8")
    query_scope = {name: [value] for name, value in scope.items()}
    blocked_read = (CONFIGS, query_scope, old_tag, 503)
    expected_result = {"version": revision, "ids": EXPORT_IDS[:int(limit)]}
    cases = (("matching-304", 304, None), ("mismatched-304", 304, '"fixture-mismatched"')) if unchanged else (
        ("outage", None, None), ("recovery", 200, None))

    for stage, expected_status, replacement in cases:
        budget = 3 if expected_status is None else 30
        proxy.block_reads.set()
        proxy.config_304_etag = replacement
        start = len(proxy.reads)
        start_headers = len(proxy.config_304_headers)
        log = run / f"client-export-startup-{stage}.log"
        args = [*command, f"--demo.export.key={CONFIG_KEY}", "--demo.watch.timeoutSeconds=2",
                f"--demo.watch.recoveryTimeoutSeconds={budget}"]
        with batch_file.open("rb") as batch, LoggedProcess(args, log, stage=f"export startup {stage}", cwd=run, env=env,
                                                          stdin=batch, stop_timeout=10) as child:
            with log.open("rb") as events:
                initial = wait_for_watch_progress(
                    child, events, "WARN: Watch recovery pending (initial fetch):",
                    "observedRevision=unknown, confirmedCursor=unconfirmed, pendingSync=true, source=stale-cache")
                wait_for_watch_progress(
                    child, events, "WARN: Watch recovery pending (watch refresh):",
                    f"observedRevision={revision}, confirmedCursor=unconfirmed, pendingSync=true, source=stale-cache")
            assert "HTTP_503 after 3 attempts" in initial, log
            waiting = log.read_text(encoding="utf-8").splitlines()
            assert "Export status: waiting for a confirmed configuration from the server." in waiting, log
            assert not any(line.startswith(("Export policy ", "Export result ")) for line in waiting), log
            blocked = proxy.reads[start:]
            initial_watch = (CONFIGS + "/watch", {**query_scope, "sinceVersion": ["0"], "timeoutSeconds": ["2"]},
                             None, 200)
            assert initial_watch in blocked, (stage, blocked)
            # A previous process can leave a final established-cursor poll in flight.
            assert [read for read in blocked[:blocked.index(initial_watch)] if read[0] == CONFIGS] == [
                blocked_read] * 3, (stage, blocked)
            assert all(read == blocked_read for read in blocked if read[0] == CONFIGS), (stage, blocked)
            assert cache.read_bytes() == old_bytes, log
            print(f"{stage}: queued batch waiting; list 503 with v1 validator; disk cache still v1", flush=True)
            if expected_status is not None:
                proxy.block_reads.clear()
            code = child.wait(20)

        lines = log.read_text(encoding="utf-8").splitlines()
        results = [json.loads(line.removeprefix("Export result ")) for line in lines if line.startswith("Export result ")]
        policies = [json.loads(line.removeprefix("Export policy ")) for line in lines if line.startswith("Export policy ")]
        lists = [read for read in proxy.reads[start:] if read[0] == CONFIGS]
        confirmed_reads = [read for read in lists if read[3] in (200, 304)]
        if expected_status is not None:
            assert confirmed_reads and confirmed_reads[0] == (CONFIGS, query_scope, old_tag, expected_status), lists
        if expected_status == 304:
            header_pairs = proxy.config_304_headers[start_headers:]
            assert header_pairs and all(pair == (old_tag, replacement or old_tag) for pair in header_pairs), header_pairs
            assert all(read == (CONFIGS, query_scope, old_tag, 304) for read in confirmed_reads), lists
            assert cache.read_bytes() == old_bytes, log
            print(f"{stage}: upstream ETag={old_tag}, wire ETag={replacement or old_tag}; original cache intact",
                  flush=True)
        if replacement:
            assert code == 1 and not policies and not results, (code, policies, results, log)
            assert len(confirmed_reads) == 1, lists
            assert any(line.startswith(f"Watch ended: reason=terminal-error, observedRevision={revision}, "
                                       "confirmedCursor=unconfirmed, pendingSync=true, source=stale-cache")
                       and "failure=HTTP_304_ETAG_MISMATCH" in line and "failureStage=watch-refresh" in line
                       for line in lines), log
            print(f"{stage}: HTTP_304_ETAG_MISMATCH during watch refresh; zero exports; exit 1", flush=True)
        elif expected_status is not None:
            assert code == 0 and results == [expected_result], (code, results, log)
            assert policies and all(policy == {"version": revision, "limit": int(limit)} for policy in policies), log
            if expected_status == 200:
                assert cached_etag(cache, v2) != old_tag, log
            print(f"{stage}: list {expected_status} confirmed v{revision}; one export in input order "
                  f"({len(results[0]['ids'])} IDs); exit 0",
                  flush=True)
        else:
            assert code == 1 and not policies and not results, (code, policies, results, log)
            assert all(read == blocked_read for read in lists), lists
            assert any(line.startswith("Watch ended: reason=recovery-budget-exhausted, "
                                       "observedRevision=2, confirmedCursor=unconfirmed, pendingSync=true, "
                                       "source=stale-cache") for line in lines), log
            assert cache.read_bytes() == old_bytes, log
            print(f"{stage}: recovery window exhausted; zero exports; v1 cache unchanged; exit 1", flush=True)

    checked = check_state(port, "Readback after both restarts", saved, revision=revision, versions=versions, scope=scope)
    assert checked == committed, "Restarting the exporter changed server state"
    return checked


def run_export_startup(port, java, jar, run, env, *, unchanged, scope=SCOPE, api_key=KEY):
    with read_proxy(port, CONFIGS) as proxy:
        command = client_command(java, jar, proxy.server_port, scope=scope)
        state = play_export_startup(port, command, jar.parent, run, env, proxy,
                                    unchanged=unchanged, scope=scope, api_key=api_key)
        assert all(params.get("app") == [scope["app"]] and params.get("env") == [scope["env"]]
                   for path, params, _, _ in proxy.reads if path in (CONFIGS, CONFIGS + "/watch")), proxy.reads
    assert pending_waiters(port) == 0, "Startup export left a pending Watch waiter"
    return state


def play_export_rollout(port, command, run, env, proxy):
    created = write_config(port, value="5")
    assert config_value(created.expect()) == (1, "5"), created
    initial = check_state(port, "Config limit", created, revision=1, versions=[(1, "5")])
    allowlisted = "qa+rollout"
    inside_rollout = "user-20"
    outside_rollout = "user-16"
    flag = {"name": EXPORT_FLAG, "rolloutPercentage": 50, "allowlist": [allowlisted]}
    disabled = post_scoped(port, FEATURES, **flag, enabled=False).expect()
    assert disabled["version"] == 1, disabled
    ids = ["record-14", "record-14", "record-03", "record-12", "record-03", "record-07"]
    unchanged = ids[:5]
    unique = ["record-14", "record-03", "record-12", "record-07"]
    evaluations = []

    with export_session([*command, f"--demo.export.deduplicateFlag={EXPORT_FLAG}"], run, env) as (child, events):
        read_export_event(child, events, b"Export policy ", expected={"version": 1, "limit": 5})

        def check_decision(stage, user, enabled, bucket):
            target = {**SCOPE, "name": EXPORT_FLAG, "userId": user}
            evaluate_path = FEATURES + "/evaluate?" + urlencode(target)
            decision = request(port, "GET", evaluate_path).expect()
            assert (decision["name"], decision["userId"], decision["enabled"], decision["bucket"]) == (
                EXPORT_FLAG, user, enabled, bucket), decision
            details = {key: decision[key] for key in ("enabled", "bucket", "decision")}
            check_export_batch(child, events, f"{stage} ({user})",
                               {"version": 1, "ids": unique if enabled else unchanged, "deduplication": details},
                               batch={"userId": user, "ids": ids})
            evaluations.append(user)

        check_decision("Flag v1 disabled", allowlisted, False, -1)
        check_decision("Flag v1 disabled", inside_rollout, False, -1)

        allowlist_only = {**flag, "rolloutPercentage": 0}
        pilot = post_scoped(port, FEATURES, **allowlist_only, enabled=True, expectedVersion=1).expect()
        assert pilot["version"] == 2, pilot
        check_decision("Flag v2 allowlist only", allowlisted, True, -1)
        check_decision("Flag v2 zero percent outside allowlist", inside_rollout, False, 49)

        enabled = post_scoped(port, FEATURES, **flag, enabled=True, expectedVersion=2).expect()
        assert enabled["version"] == 3, enabled
        check_decision("Flag v3 allowlist", allowlisted, True, -1)
        for sample in range(1, 3):
            check_decision(f"Flag v3 inside rollout, batch {sample}", inside_rollout, True, 49)
            check_decision(f"Flag v3 outside rollout, batch {sample}", outside_rollout, False, 50)

        rollback_reason = "End the rollout demo"
        rolled_back = post_scoped(port, FEATURES + "/rollback", name=EXPORT_FLAG, targetVersion=1,
                                  reason=rollback_reason).expect()
        assert rolled_back["version"] == 4, rolled_back
        check_decision("Flag v4 rolled back", allowlisted, False, -1)
        check_decision("Flag v4 rolled back", inside_rollout, False, -1)

        current = request(port, "GET", FEATURES + "?" + urlencode(SCOPE)).expect()
        history = request(port, "GET", FEATURES + "/history?" + urlencode({**SCOPE, "name": EXPORT_FLAG})).expect()
        assert len(current) == 1, current
        assert {field: current[0][field] for field in (*flag, "enabled", "version")} == {
            **flag, "enabled": False, "version": 4}, current
        expected_history = [(4, False, 50, [allowlisted]), (3, True, 50, [allowlisted]),
                            (2, True, 0, [allowlisted]), (1, False, 50, [allowlisted])]
        actual_history = [(row["version"], row["enabled"], row["rolloutPercentage"], row["allowlist"])
                          for row in history]
        assert actual_history == expected_history, history
        assert history[0]["action"] == "ROLLBACK", history[0]
        assert history[0]["reason"] == f"rollback-to=1, {rollback_reason}", history[0]
        state = check_state(port, "Config readback after flag rollback", created, revision=1, versions=[(1, "5")])
        assert state == initial
        print("Flag history versions [4, 3, 2, 1]. Configuration and Watch revision stayed at 1.", flush=True)

        def feature_reads():
            return [(query["userId"], query["name"], validator, status)
                    for path, query, validator, status in proxy.reads if path == FEATURES + "/evaluate"]

        expected_reads = [([user], [EXPORT_FLAG], None, 200) for user in evaluations]
        assert feature_reads() == expected_reads, feature_reads()
        proxy.block_reads.set()
        check_export_batch(child, events, "Evaluation HTTP 503",
                           {"version": 1, "ids": unchanged,
                            "deduplication": {"enabled": False, "error": "HTTP_503 after 3 attempts"}},
                           batch={"userId": allowlisted, "ids": ids})
        assert feature_reads() == expected_reads + [([allowlisted], [EXPORT_FLAG], None, 503)] * 3, feature_reads()

    print("PASS: one Java consumer applied the current rollout per batch, including rollback and fallback.", flush=True)


def play_export_limit_switch(port, java, isolated_jar, run, env):
    evaluate_path = FEATURES + "/evaluate"
    response_held, release_response = threading.Event(), threading.Event()

    class HoldEvaluationReply(FixtureReadProxy):
        def response_headers(self, path, status, headers):
            if path == evaluate_path and status == 200 and not release_response.is_set():
                # The upstream already finished; withhold its response from the exporter.
                response_held.set()
                if not release_response.wait(30):
                    raise TimeoutError("Timed out holding the export feature evaluation response")
            return super().response_headers(path, status, headers)

    created = write_config(port, value="3")
    assert config_value(created.expect()) == (1, "3"), created
    history = [(1, "3")]
    check_state(port, "Initial export limit", created, revision=1, versions=history)
    flag = post_scoped(port, FEATURES, name=EXPORT_FLAG, enabled=True, rolloutPercentage=0,
                       allowlist=[USER]).expect()
    assert flag["version"] == 1, flag
    query = {**SCOPE, "name": EXPORT_FLAG, "userId": USER}
    decision = request(port, "GET", evaluate_path + "?" + urlencode(query)).expect()
    assert (decision["name"], decision["userId"], decision["enabled"], decision["bucket"]) == (
        EXPORT_FLAG, USER, True, -1), decision
    deduplication = {key: decision[key] for key in ("enabled", "bucket", "decision")}
    evaluation = (evaluate_path, {key: [value] for key, value in query.items()}, None, 200)
    scope = {key: [value] for key, value in SCOPE.items()}
    ids = EXPORT_IDS[:6]
    batch = {"userId": USER, "ids": [ids[0], *ids, ids[2]]}
    cache = isolated_jar.parent / CACHE_FILE
    updates = (
        (2, "5", CONFIGS, {"value": "5", "expectedVersion": 1}),
        (3, "3", CONFIGS + "/rollback",
         {"targetVersion": 1, "expectedVersion": 2, "reason": "Restore the original batch limit"}),
    )
    expected_results = []

    with read_proxy(port, handler=HoldEvaluationReply) as proxy:
        command = client_command(java, isolated_jar, proxy.server_port)
        command += [f"--demo.export.deduplicateFlag={EXPORT_FLAG}", "--demo.http.readTimeoutMs=45000"]
        with export_session(command, run, env) as (child, events):
            read_export_event(child, events, b"Export policy ", expected={"version": 1, "limit": 3})
            wait_for_watch_progress(child, events, "Watch round ",
                                    "observedRevision=1, confirmedCursor=1, pendingSync=false")
            previous_tag = cached_etag(cache, history[0])
            try:
                for version, limit, path, intent in updates:
                    previous_version, previous_limit = history[0]
                    start = len(proxy.reads)
                    response_held.clear()
                    release_response.clear()
                    send_export_batch(child, batch)
                    assert response_held.wait(12), f"First batch did not reach evaluation. Log: {child.log}"
                    send_export_batch(child, batch)
                    print(f"v{previous_version}: first evaluation held after upstream 200; second batch queued.",
                          flush=True)

                    updated = write_config(port, path, **intent)
                    assert config_value(updated.expect()) == (version, limit), updated
                    history.insert(0, (version, limit))
                    cursor = f"observedRevision={version}, confirmedCursor={version}, pendingSync=false, source=http-200"
                    wait_for_watch_progress(child, events, "Watch round ", cursor)
                    reads = [read for read in proxy.reads[start:] if read[0] in (CONFIGS, evaluate_path)]
                    assert reads == [evaluation, (CONFIGS, scope, previous_tag, 200)], reads
                    new_tag = cached_etag(cache, (version, limit))
                    assert new_tag != previous_tag, new_tag
                    previous_tag = new_tag
                    published = child.log.read_text(encoding="utf-8").splitlines()
                    assert sum(line.startswith("Export result ") for line in published) == len(expected_results), child.log
                    _, history_rows, _ = check_state(port, "Confirmed while the evaluation was held", updated,
                                                     revision=version, versions=history)
                    if path.endswith("/rollback"):
                        assert history_rows[0]["action"] == "ROLLBACK", history_rows[0]
                        assert history_rows[0]["reason"] == "rollback-to=1, " + intent["reason"], history_rows[0]
                    release_response.set()

                    for stage, used_version, used_limit in (("in progress", previous_version, previous_limit),
                                                           ("queued", version, limit)):
                        expected = {"version": used_version, "ids": ids[:int(used_limit)],
                                    "deduplication": deduplication}
                        result = read_export_event(child, events, b"Export result ")
                        assert result == expected, (stage, result, child.log)
                        expected_results.append(expected)
                        print(f"{stage}: version={used_version}, ids={result['ids']}", flush=True)
            finally:
                release_response.set()
        evaluations = [read for read in proxy.reads if read[0] == evaluate_path]
        assert evaluations == [evaluation] * 4, evaluations

    prefix = "Export result "
    results = [json.loads(line.removeprefix(prefix)) for line in child.log.read_text(encoding="utf-8").splitlines()
               if line.startswith(prefix)]
    assert results == expected_results, (results, child.log)
    assert request(port, "GET", evaluate_path + "?" + urlencode(query)).expect() == decision
    wait_until(lambda: pending_waiters(port) == 0, 8, "export limit switch to release its Watch waiter")
    print("PASS: one exporter applied v1, v2, v2, v3 in order with four evaluations and exited 0.", flush=True)


def play_export_retry_switch(port, java, isolated_jar, run, env):
    evaluate_path = FEATURES + "/evaluate"
    fail_next, response_held, release_response = threading.Event(), threading.Event(), threading.Event()

    class HoldEvaluationFailure(FixtureReadProxy):
        def should_block(self, path):
            if path == evaluate_path and fail_next.is_set():
                fail_next.clear()
                return True
            return super().should_block(path)

        def response_headers(self, path, status, headers):
            if path == evaluate_path and status == 503:
                response_held.set()
                if not release_response.wait(30):
                    raise TimeoutError("Timed out holding the first export evaluation failure")
            return super().response_headers(path, status, headers)

    queued_user = "queued-export-user"
    flag = {"name": EXPORT_FLAG, "rolloutPercentage": 0, "allowlist": [USER, queued_user]}
    scope = {key: [value] for key, value in SCOPE.items()}

    def decision_for(user, enabled):
        url = evaluate_path + "?" + urlencode({**SCOPE, "name": EXPORT_FLAG, "userId": user})
        decision = request(port, "GET", url).expect()
        assert (decision["name"], decision["userId"], decision["enabled"], decision["bucket"]) == (
            EXPORT_FLAG, user, enabled, -1), decision
        return {key: decision[key] for key in ("enabled", "bucket", "decision")}

    def evaluation(user, status):
        return (evaluate_path, {**scope, "name": [EXPORT_FLAG], "userId": [user]}, None, status)

    first = write_config(port, value="3")
    assert config_value(first.expect()) == (1, "3"), first
    check_state(port, "Initial export limit", first, revision=1, versions=[(1, "3")])
    active_flag = post_scoped(port, FEATURES, **flag, enabled=True).expect()
    assert (active_flag["version"], active_flag["enabled"]) == (1, True), active_flag
    ids = EXPORT_IDS[:6]
    batch = {"userId": USER, "ids": [ids[0], *ids]}
    control = {"version": 1, "ids": ids[:3], "deduplication": decision_for(USER, True)}

    with read_proxy(port, handler=HoldEvaluationFailure) as proxy:
        command = client_command(java, isolated_jar, proxy.server_port)
        command += [f"--demo.export.deduplicateFlag={EXPORT_FLAG}", "--demo.http.readTimeoutMs=45000"]
        with export_session(command, run, env) as (child, events):
            read_export_event(child, events, b"Export policy ", expected={"version": 1, "limit": 3})
            wait_for_watch_progress(child, events, "Watch round ",
                                    "observedRevision=1, confirmedCursor=1, pendingSync=false")
            cache = isolated_jar.parent / CACHE_FILE
            old_tag = cached_etag(cache, (1, "3"))
            check_export_batch(child, events, "Control before failure", control, batch=batch)
            start = len(proxy.reads)
            try:
                fail_next.set()
                send_export_batch(child, batch)
                assert response_held.wait(12), f"Evaluation did not reach the held 503. Log: {child.log}"
                send_export_batch(child, {**batch, "userId": queued_user})
                print("First attempt recorded as 503; response held and the next batch queued.", flush=True)

                updated = write_config(port, value="5", expectedVersion=1)
                assert config_value(updated.expect()) == (2, "5"), updated
                disabled_flag = post_scoped(port, FEATURES, **flag, enabled=False, expectedVersion=1).expect()
                assert (disabled_flag["version"], disabled_flag["enabled"]) == (2, False), disabled_flag
                wait_for_watch_progress(child, events, "Watch round ",
                                        "observedRevision=2, confirmedCursor=2, pendingSync=false, source=http-200")
                assert cached_etag(cache, (2, "5")) != old_tag
                check_state(port, "Configuration confirmed before retry", updated,
                            revision=2, versions=[(2, "5"), (1, "3")])
                retry = {"version": 1, "ids": batch["ids"][:3], "deduplication": decision_for(USER, False)}
                queued = {"version": 2, "ids": batch["ids"][:5], "deduplication": decision_for(queued_user, False)}
                before_release = [read for read in proxy.reads[start:] if read[0] in (CONFIGS, evaluate_path)]
                assert before_release == [evaluation(USER, 503), (CONFIGS, scope, old_tag, 200)], before_release
                assert sum(line.startswith("Export result ") for line in
                           child.log.read_text(encoding="utf-8").splitlines()) == 1, child.log
                release_response.set()

                for stage, expected in (("Retried batch", retry), ("Queued batch", queued)):
                    result = read_export_event(child, events, b"Export result ")
                    assert result == expected, (stage, result, child.log)
                    print(f"{stage}: v{result['version']}, ids={result['ids']}, deduplication disabled.", flush=True)
            finally:
                release_response.set()
        evaluations = [read for read in proxy.reads if read[0] == evaluate_path]
        assert evaluations == [evaluation(USER, 200), evaluation(USER, 503), evaluation(USER, 200),
                               evaluation(queued_user, 200)], evaluations

    prefix = "Export result "
    results = [json.loads(line.removeprefix(prefix)) for line in child.log.read_text(encoding="utf-8").splitlines()
               if line.startswith(prefix)]
    assert results == [control, retry, queued], (results, child.log)
    flags = request(port, "GET", FEATURES + "?" + urlencode(SCOPE)).expect()
    expected_flag = {**SCOPE, **flag, "enabled": False, "version": 2}
    assert [{field: row[field] for field in expected_flag} for row in flags] == [expected_flag], flags
    history = request(port, "GET", FEATURES + "/history?" + urlencode({**SCOPE, "name": EXPORT_FLAG})).expect()
    assert [(row["version"], row["enabled"]) for row in history] == [(2, False), (1, True)], history
    wait_until(lambda: pending_waiters(port) == 0, 8, "export retry switch to release its Watch waiter")
    print("PASS: evaluation HTTP 200, 503, 200, 200; three ordered export results; exit 0.", flush=True)


def play_export_breaker_recovery(port, java, isolated_jar, run, env):
    evaluate_path = FEATURES + "/evaluate"
    third_failure = threading.Event()
    release_failure = threading.Event()

    class HoldThirdFailure(FixtureReadProxy):
        def response_headers(self, path, status, headers):
            if path == evaluate_path and status == 503:
                failures = sum(route == path and code == 503 for route, _, _, code in self.server.reads)
                if failures == 3:
                    third_failure.set()
                    if not release_failure.wait(15):
                        raise TimeoutError("Timed out holding the third evaluation failure")
            return super().response_headers(path, status, headers)

    created = write_config(port, value="3")
    assert config_value(created.expect()) == (1, "3"), created
    check_state(port, "Initial export limit", created, revision=1, versions=[(1, "3")])
    flag = post_scoped(port, FEATURES, name=EXPORT_FLAG, enabled=True, rolloutPercentage=0, allowlist=[USER]).expect()
    assert (flag["version"], flag["enabled"]) == (1, True), flag
    query = {**SCOPE, "name": EXPORT_FLAG, "userId": USER}
    evaluated = request(port, "GET", evaluate_path + "?" + urlencode(query)).expect()
    assert (evaluated["enabled"], evaluated["bucket"]) == (True, -1), evaluated
    decision = {field: evaluated[field] for field in ("enabled", "bucket", "decision")}
    unique_ids = EXPORT_IDS[:6]
    ids = [unique_ids[0], *unique_ids]
    batch = {"userId": USER, "ids": ids}
    control = {"version": 1, "ids": unique_ids[:3], "deduplication": decision}
    failed = {"version": 1, "ids": ids[:3],
              "deduplication": {"enabled": False, "error": "HTTP_503 after 3 attempts"}}
    recovered = {"version": 2, "ids": unique_ids[:5], "deduplication": decision}

    with read_proxy(port, evaluate_path, handler=HoldThirdFailure) as proxy:
        command = client_command(java, isolated_jar, proxy.server_port)
        command += [f"--demo.export.deduplicateFlag={EXPORT_FLAG}", "--demo.http.readTimeoutMs=20000"]
        with export_session(command, run, env) as (child, events):
            read_export_event(child, events, b"Export policy ", expected={"version": 1, "limit": 3})
            wait_for_watch_progress(child, events, "Watch round ",
                                    "observedRevision=1, confirmedCursor=1, pendingSync=false")
            check_export_batch(child, events, "Before evaluation outage", control, batch=batch)
            wait_until(lambda: pending_waiters(port) == 1, 10, "exporter's next Watch to register")
            cache = isolated_jar.parent / CACHE_FILE
            old_tag = cached_etag(cache, (1, "3"))
            try:
                proxy.block_reads.set()
                send_export_batch(child, batch)
                assert third_failure.wait(12), f"Third evaluation did not reach the proxy. Log: {child.log}"
                print("Two failures reached the exporter; the third reply is held.", flush=True)
                updated = write_config(port, value="5", expectedVersion=1)
                assert config_value(updated.expect()) == (2, "5"), updated
                wait_for_watch_progress(child, events, "Watch round ",
                                        "observedRevision=2, confirmedCursor=2, pendingSync=false, source=http-200")
                assert cached_etag(cache, (2, "5")) != old_tag
                send_export_batch(child, batch)
            finally:
                release_failure.set()

            result = read_export_event(child, events, b"Export result ")
            assert result == failed, (result, child.log)
            print(f"Exhausted three evaluation attempts: {result}", flush=True)
            paused = read_export_event(child, events, b"Export result ")
            error = paused["deduplication"].get("error", "")
            opened = re.fullmatch(r"CIRCUIT_OPEN: state=OPEN, failures=3, openUntilMs=(\d+)", error)
            assert opened and paused == {"version": 2, "ids": ids[:5],
                                         "deduplication": {"enabled": False, "error": error}}, (paused, child.log)
            attempts = [code for route, _, _, code in proxy.reads if route == evaluate_path]
            assert attempts == [200, 503, 503, 503], attempts
            print(f"During the five-second pause, the next batch made no evaluation request: {paused}", flush=True)

            proxy.block_reads.clear()
            remaining = int(opened[1]) / 1000 - time.time()
            assert remaining <= 5, (remaining, paused)
            time.sleep(max(0, remaining) + 0.05)
            check_export_batch(child, events, "First batch after evaluation recovered", recovered, batch=batch)
            check_export_batch(child, events, "Following healthy batch", recovered, batch=batch)
        evaluations = [read for read in proxy.reads if read[0] == evaluate_path]

    params = {field: [value] for field, value in query.items()}
    assert evaluations == [(evaluate_path, params, None, code) for code in (200, 503, 503, 503, 200, 200)], evaluations
    prefix = "Export result "
    results = [json.loads(line.removeprefix(prefix)) for line in child.log.read_text(encoding="utf-8").splitlines()
               if line.startswith(prefix)]
    assert results == [control, failed, paused, recovered, recovered], (results, child.log)
    check_state(port, "After evaluation recovered", updated, revision=2, versions=[(2, "5"), (1, "3")])
    history = request(port, "GET", FEATURES + "/history?" + urlencode({**SCOPE, "name": EXPORT_FLAG})).expect()
    assert [(row["version"], row["enabled"]) for row in history] == [(1, True)], history
    wait_until(lambda: pending_waiters(port) == 0, 8, "export breaker recovery to release its Watch waiter")
    print("PASS: three HTTP 503 replies, no request during the pause, two successful evaluations after recovery, "
          "five export results and exit 0.", flush=True)


def play_export_dual_recovery(port, java, isolated_jar, run, env, *, flag_first, scope=SCOPE, api_key=KEY):
    evaluate_path = FEATURES + "/evaluate"
    config_offline = threading.Event()

    class BlockConfigReads(FixtureReadProxy):
        def should_block(self, path):
            return (path == CONFIGS and config_offline.is_set()) or super().should_block(path)

    v1, v2, v3 = (1, "3"), (2, "5"), (3, "4")
    created = write_config(port, scope=scope, api_key=api_key, value=v1[1])
    assert config_value(created.expect()) == v1, created
    check_state(port, "Initial export limit", created, scope=scope, revision=1, versions=[v1])
    flag = post_scoped(port, FEATURES, scope=scope, api_key=api_key, name=EXPORT_FLAG, enabled=True,
                       rolloutPercentage=0, allowlist=[USER]).expect()
    assert (flag["version"], flag["enabled"]) == (1, True), flag
    query = {**scope, "name": EXPORT_FLAG, "userId": USER}
    evaluated = request(port, "GET", evaluate_path + "?" + urlencode(query)).expect()
    assert (evaluated["enabled"], evaluated["bucket"]) == (True, -1), evaluated
    decision = {field: evaluated[field] for field in ("enabled", "bucket", "decision")}
    unavailable = {"enabled": False, "error": "HTTP_503 after 3 attempts"}
    unique_ids = EXPORT_IDS[:6]
    original_ids = [unique_ids[0], *unique_ids]
    batch = {"userId": USER, "ids": original_ids}

    def result(policy, deduplication):
        version, limit = policy
        ids = unique_ids if deduplication["enabled"] else original_ids
        return {"version": version, "ids": ids[:int(limit)], "deduplication": deduplication}

    pending_progress = "observedRevision=2, confirmedCursor=1, pendingSync=true, source=stale-cache"
    fresh_progress = "observedRevision=2, confirmedCursor=2, pendingSync=false, source=http-200"
    pending_message = "WARN: Watch recovery pending (watch refresh):"
    control = result(v1, decision)
    degraded = result(v1, unavailable)
    partial = control if flag_first else result(v2, unavailable)
    restored = result(v2, decision)
    continued = result(v3, decision)
    first_path = "flag evaluation" if flag_first else "configuration reads"
    # The HTTP breaker can stay open for five seconds after an exhausted evaluation.
    # Allow that interval from the completed batch before sending a new probe.
    probe_delay = 5.1

    with read_proxy(port, evaluate_path, handler=BlockConfigReads) as proxy:
        command = client_command(java, isolated_jar, proxy.server_port, scope=scope)
        command += [f"--demo.export.deduplicateFlag={EXPORT_FLAG}", "--demo.watch.recoveryTimeoutSeconds=60"]
        with export_session(command, run, env) as (child, events):
            read_export_event(child, events, b"Export policy ", expected={"version": 1, "limit": 3})
            wait_for_watch_progress(child, events, "Watch round ",
                                    "observedRevision=1, confirmedCursor=1, pendingSync=false")
            check_export_batch(child, events, "Before either outage", control, batch=batch)
            cache = isolated_jar.parent / CACHE_FILE
            old_tag, old_bytes = cached_etag(cache, v1), cache.read_bytes()

            start = len(proxy.reads)
            config_offline.set()
            proxy.block_reads.set()
            updated = write_config(port, scope=scope, api_key=api_key, value=v2[1], expectedVersion=1)
            assert config_value(updated.expect()) == v2, updated
            wait_for_watch_progress(child, events, pending_message, pending_progress, expect_no_policy=True)
            check_export_batch(child, events, "Both endpoints unavailable", degraded, batch=batch)
            assert cache.read_bytes() == old_bytes, cache
            next_probe = time.monotonic() + probe_delay

            if flag_first:
                proxy.block_reads.clear()
            else:
                config_offline.clear()
                wait_for_watch_progress(child, events, "Watch round ", fresh_progress)
                assert cached_etag(cache, v2) != old_tag
            time.sleep(max(0, next_probe - time.monotonic()))
            check_export_batch(child, events, f"Only {first_path} restored", partial, batch=batch)

            if flag_first:
                later = len(proxy.reads)
                wait_until(lambda: any(path == CONFIGS and status == 503
                                       for path, _, _, status in proxy.reads[later:]),
                           10, "a list read to fail after evaluation recovered")
                wait_for_watch_progress(child, events, pending_message, pending_progress, expect_no_policy=True)
                assert cache.read_bytes() == old_bytes, cache
                config_offline.clear()
                wait_for_watch_progress(child, events, "Watch round ", fresh_progress)
            else:
                proxy.block_reads.clear()
                time.sleep(probe_delay)

            new_tag = cached_etag(cache, v2)
            assert new_tag != old_tag
            check_export_batch(child, events, "Both endpoints restored without another write", restored, batch=batch)
            check_state(port, "After both recoveries", updated, scope=scope, revision=2, versions=[v2, v1])

            following = write_config(port, scope=scope, api_key=api_key, value=v3[1], expectedVersion=2)
            assert config_value(following.expect()) == v3, following
            wait_for_watch_progress(child, events, "Watch round ",
                                    "observedRevision=3, confirmedCursor=3, pendingSync=false, source=http-200")
            assert cached_etag(cache, v3) != new_tag
            check_export_batch(child, events, "Export after the next ordinary update", continued, batch=batch)
        reads = proxy.reads[start:]
        first_refresh = next(index for index, read in enumerate(reads) if read[0] == CONFIGS and read[3] == 200)
        failed_reads = [(tag, status) for path, _, tag, status in reads[:first_refresh] if path == CONFIGS]
        assert failed_reads and set(failed_reads) == {(old_tag, 503)}, failed_reads
        assert reads[first_refresh][2] == old_tag, reads[first_refresh]
        partial_evaluation = [index for index, read in enumerate(reads) if read[0] == evaluate_path][3]
        assert (partial_evaluation < first_refresh) == flag_first, reads
        assert any(path == CONFIGS + "/watch" and params["sinceVersion"] == ["2"] and status == 200
                   for path, params, _, status in reads), reads
        assert all(params.get("app") == [scope["app"]] and params.get("env") == [scope["env"]]
                   for path, params, _, _ in proxy.reads if path in (CONFIGS, CONFIGS + "/watch")), proxy.reads
        evaluations = [read for read in proxy.reads if read[0] == evaluate_path]

    codes = [200, 503, 503, 503] + ([200] if flag_first else [503, 503, 503]) + [200, 200]
    params = {field: [value] for field, value in query.items()}
    assert evaluations == [(evaluate_path, params, None, code) for code in codes], evaluations
    prefix = "Export result "
    results = [json.loads(line.removeprefix(prefix)) for line in child.log.read_text(encoding="utf-8").splitlines()
               if line.startswith(prefix)]
    assert results == [control, degraded, partial, restored, continued], (results, child.log)
    final_config = check_state(port, "After the next ordinary update", following, scope=scope,
                               revision=3, versions=[v3, v2, v1])
    history = request(port, "GET", FEATURES + "/history?" + urlencode({**scope, "name": EXPORT_FLAG})).expect()
    assert [(row["version"], row["enabled"]) for row in history] == [(1, True)], history
    wait_until(lambda: pending_waiters(port) == 0, 8, "dual recovery to release its Watch waiter")
    print(f"PASS: {first_path} recovered first; evaluation HTTP {codes}; five export results; exit 0.", flush=True)
    return final_config, history


def missing_demo_jars(*jars):
    missing = [str(jar) for jar in jars if not jar.is_file()]
    if missing:
        wrapper = r".\mvnw.cmd" if os.name == "nt" else "./mvnw"
        return ("Missing build files:\n" + "\n".join(missing)
                + f"\nFrom the repository root, run {wrapper} -q -B verify, then retry the demo.")
    return None


def resolve_demo_java():
    try:
        return resolve_java()
    except JavaProbeError as error:
        raise SystemExit(f"{error} Put JDK 17 first on PATH, then check java -version and retry.") from None


@contextmanager
def demo_server_port(server):
    with ExitStack() as stack:
        try:
            port = stack.enter_context(server.serving(80))
        except ProcessStartupError as error:
            message = "\n".join((str(error), *getattr(error, "__notes__", ())))
            raise SystemExit(f"The demo service could not start. Open the server log below for the first Java error.\n"
                             f"{message}") from None
        yield port


def local_h2_process(java, run, *server_options, port=0, name="server", rate_limited=False):
    excluded = ("SPRING_", "SERVER_", "SECURITY_", "LOGGING_", "MANAGEMENT_", "RATE_LIMIT_", "CONFIG_WATCH_",
                "CONFIG_CENTER_", "DEMO_", "JDK_JAVA_OPTIONS", "_JAVA_OPTIONS", "JAVA_TOOL_OPTIONS")
    env = {name: value for name, value in os.environ.items() if not name.upper().startswith(excluded)}
    env["JAVA_TOOL_OPTIONS"] = f'-Djava.io.tmpdir="{run.as_posix()}" -Dfile.encoding=UTF-8'
    command = [str(java), "-jar", str(JAR), "--spring.config.location=classpath:/",
               "--spring.profiles.active=local", "--server.address=127.0.0.1", f"--server.port={port}",
               f"--rate-limit.enabled={str(rate_limited).lower()}", f"--security.api-keys[0].key={KEY}",
               f"--security.api-keys[0].app={SCOPE['app']}", f"--security.api-keys[0].env={SCOPE['env']}",
               *server_options]
    server = LoggedProcess(command, run / f"{name}.log", stage=f"standalone H2 {name}", cwd=run,
                           env=env, stop_timeout=15)
    return server, env


@contextmanager
def serve_local_h2(java, run, *server_options):
    server, env = local_h2_process(java, run, *server_options)
    with server.serving(80) as port:
        yield port, env


def copy_client_jar(run):
    client_home = run / "client"
    client_home.mkdir(parents=True)
    isolated_jar = client_home / CLIENT_JAR.name
    shutil.copyfile(CLIENT_JAR, isolated_jar)
    return isolated_jar


def print_jar_hashes(isolated_jar):
    hashes = {}
    for label, path in (("Server", JAR), ("Client", isolated_jar)):
        with path.open("rb") as artifact:
            digest = hashlib.file_digest(artifact, "sha256").hexdigest()
        hashes[label.lower()] = digest
        print(f"{label} JAR SHA-256: {digest}", flush=True)
    return hashes


def demo_build_info(jar_hashes):
    build = {"jarSha256": jar_hashes}
    source_sha = os.environ.get("GITHUB_SHA", "")
    if os.environ.get("GITHUB_ACTIONS") == "true" and re.fullmatch(r"[a-f0-9]{40}", source_sha):
        build["sourceCommit"] = source_sha
    return build


def play_export_startup_confirmation(java, run):
    recovery_run, validation_run = run / "export-startup", run / "export-startup-304"
    recovery_jar, validation_jar = copy_client_jar(recovery_run), copy_client_jar(validation_run)
    print_jar_hashes(recovery_jar)
    scope = {**SCOPE, "app": "cli-smoke-startup-304"}
    api_key = "cli-startup-304-fixture-only"
    with serve_local_h2(java, run, f"--security.api-keys[1].key={api_key}",
                        f"--security.api-keys[1].app={scope['app']}",
                        f"--security.api-keys[1].env={scope['env']}") as (port, env):
        recovery_state = run_export_startup(port, java, recovery_jar, recovery_run, env, unchanged=False)
        recovery_cache = recovery_jar.parent / CACHE_FILE
        recovery_bytes = recovery_cache.read_bytes()
        run_export_startup(port, java, validation_jar, validation_run, env, unchanged=True, scope=scope, api_key=api_key)
        assert read_config_state(port) == recovery_state, "304 validation changed the recovery scope"
        assert recovery_cache.read_bytes() == recovery_bytes, "304 validation changed the recovery cache"
    print("PASS: startup checks used one H2 server; the first scope and client cache stayed unchanged.", flush=True)


def play_export_recovery_orders(java, run):
    flag_run, config_run = run / "export-flag-first", run / "export-config-first"
    flag_jar, config_jar = copy_client_jar(flag_run), copy_client_jar(config_run)
    print_jar_hashes(flag_jar)
    scope = {**SCOPE, "app": "cli-smoke-config-first"}
    api_key = "cli-config-first-fixture-only"
    grant = (f"--security.api-keys[1].key={api_key}", f"--security.api-keys[1].app={scope['app']}",
             f"--security.api-keys[1].env={scope['env']}")
    with serve_local_h2(java, run, *grant) as (port, env):
        first_config, first_flag_history = play_export_dual_recovery(port, java, flag_jar, flag_run, env,
                                                                    flag_first=True)
        first_cache = flag_jar.parent / CACHE_FILE
        first_cache_bytes = first_cache.read_bytes()
        play_export_dual_recovery(port, java, config_jar, config_run, env, flag_first=False,
                                  scope=scope, api_key=api_key)
        assert read_config_state(port) == first_config, "Second recovery order changed the first configuration scope"
        history_path = FEATURES + "/history?" + urlencode({**SCOPE, "name": EXPORT_FLAG})
        assert request(port, "GET", history_path).expect() == first_flag_history, "First flag history changed"
        assert first_cache.read_bytes() == first_cache_bytes, "First client cache changed"
    print("PASS: both recovery orders used one H2 server; the first scope and client cache stayed unchanged.",
          flush=True)


def play_export_output_handling(java, run):
    mixed_run, pipe_run = run / "export-mixed", run / "export-closed-output"
    mixed_jar, pipe_jar = copy_client_jar(mixed_run), copy_client_jar(pipe_run)
    print_jar_hashes(mixed_jar)
    scope = {**SCOPE, "app": "cli-smoke-closed-output"}
    api_key = "cli-closed-output-fixture-only"
    with serve_local_h2(java, run, f"--security.api-keys[1].key={api_key}",
                        f"--security.api-keys[1].app={scope['app']}",
                        f"--security.api-keys[1].env={scope['env']}") as (port, env):
        mixed_state = run_export_mixed(port, java, mixed_jar, mixed_run, env)
        mixed_cache = mixed_jar.parent / CACHE_FILE
        cache_bytes = mixed_cache.read_bytes()
        flag_history = FEATURES + "/history?" + urlencode({**SCOPE, "name": EXPORT_FLAG})
        mixed_flag = request(port, "GET", flag_history).expect()
        play_export_closed_output(port, client_command(java, pipe_jar, port, scope=scope), pipe_run, env,
                                  scope=scope, api_key=api_key)
        assert read_config_state(port) == mixed_state, "Pipe failure changed the mixed export scope"
        assert request(port, "GET", flag_history).expect() == mixed_flag, "Pipe failure changed the mixed flag history"
        assert mixed_cache.read_bytes() == cache_bytes, "Pipe failure changed the mixed export cache"
    print("PASS: mixed files and closed output used one H2 server; mixed scope and cache stayed unchanged.", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--scenario", choices=("smoke", "config-change", "cache-recovery",
                                                "export", "export-mixed", "export-recovery", "export-startup", "export-startup-304",
                                                "export-startup-confirmation",
                                                "export-limit-repair", "export-limit-switch", "export-retry-switch",
                                                "export-breaker-recovery", "export-flag-first", "export-config-first",
                                                "export-recovery-orders",
                                                "export-closed-output", "export-output-handling",
                                                "export-rollout", "export-jsonl"),
                        default="smoke",
                        help="exercise standalone reads, cache recovery, watched changes, or exports")
    args = parser.parse_args()
    if not __debug__:
        parser.error("Run without Python optimization to keep the acceptance checks enabled.")
    assert JAR.is_file() and CLIENT_JAR.is_file(), "Build both JARs with the Maven Wrapper first."
    target = ROOT / "target"
    target.mkdir(exist_ok=True)
    run = Path(tempfile.mkdtemp(prefix="standalone-cli-", dir=target))
    print(f"Logs: {run}", flush=True)
    java = resolve_java()
    if args.scenario == "export-startup-confirmation":
        play_export_startup_confirmation(java, run)
        return
    if args.scenario == "export-recovery-orders":
        play_export_recovery_orders(java, run)
        return
    if args.scenario == "export-output-handling":
        play_export_output_handling(java, run)
        return
    isolated_jar = copy_client_jar(run)
    client_home = isolated_jar.parent
    if args.scenario != "smoke":
        print_jar_hashes(isolated_jar)
    with serve_local_h2(java, run) as (port, env):
        cli = client_command(java, isolated_jar, port)
        if args.scenario == "config-change":
            play_config_change(port, cli, run, env, seed(port, "10"))
        elif args.scenario == "cache-recovery":
            with read_proxy(port, CONFIGS) as proxy:
                play_cache_recovery(port, client_command(java, isolated_jar, proxy.server_port), client_home,
                                    run, env, proxy)
        elif args.scenario == "export":
            play_export(port, cli, run, env)
        elif args.scenario == "export-jsonl":
            play_export_jsonl(port, cli, run, env)
        elif args.scenario == "export-closed-output":
            play_export_closed_output(port, cli, run, env)
        elif args.scenario == "export-limit-repair":
            play_export_limit_repair(port, cli, run, env)
        elif args.scenario == "export-limit-switch":
            play_export_limit_switch(port, java, isolated_jar, run, env)
        elif args.scenario == "export-retry-switch":
            play_export_retry_switch(port, java, isolated_jar, run, env)
        elif args.scenario == "export-breaker-recovery":
            play_export_breaker_recovery(port, java, isolated_jar, run, env)
        elif args.scenario in ("export-flag-first", "export-config-first"):
            play_export_dual_recovery(port, java, isolated_jar, run, env,
                                      flag_first=args.scenario == "export-flag-first")
        elif args.scenario == "export-mixed":
            run_export_mixed(port, java, isolated_jar, run, env)
        elif args.scenario == "export-recovery":
            with read_proxy(port, CONFIGS) as proxy:
                play_export_recovery(port, client_command(java, isolated_jar, proxy.server_port), run, env, proxy)
        elif args.scenario in ("export-startup", "export-startup-304"):
            run_export_startup(port, java, isolated_jar, run, env, unchanged=args.scenario == "export-startup-304")
        elif args.scenario == "export-rollout":
            with read_proxy(port, FEATURES + "/evaluate") as proxy:
                play_export_rollout(port, client_command(java, isolated_jar, proxy.server_port), run, env, proxy)
        else:
            smoke_startup_diagnostics(cli, client_home, run, env)
            seed(port, "from-h2")
            smoke_client(cli, client_home, run, env)
            with read_proxy(port, prefix=URL_PREFIX) as proxy:
                prefixed = client_command(java, isolated_jar, proxy.server_port, prefix=URL_PREFIX)
                smoke_prefixed_client(prefixed, run, env, proxy)


if __name__ == "__main__":
    main()
