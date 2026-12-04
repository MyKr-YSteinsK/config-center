"""Check concurrent flag saves under one request number and export the resulting data."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
import json
from pathlib import Path
import shutil
import tempfile
from threading import Barrier
import time

from export_environment_flags import BATCHES, BEFORE, FLAG, prepare_exports, read_state, serve_flags_h2
from export_environments import QA_KEY, SCOPES, file_exports
from identity_upgrade import Jars, private_mysql, wait_until
from jar_process import resolve_java
from standalone_cli import CLIENT_JAR, FEATURES, KEY, pending_waiters, post_scoped
from write_outcome import JAR, ROOT
from write_receipt_restore import instance_identity, launch, write_json


NUMBER_CONFLICT = "请求编号已用于不同的写入"
NUMBER_PENDING = "请求编号正在竞争，请使用相同编号和原请求再次尝试"


def check_duplicate(reply, same_intent, saved, *, allow_pending=False):
    if same_intent and reply.status == 200:
        assert reply.expect() == saved and reply.replayed == "true", reply
        return
    assert reply.expect(409, 4091) is None and reply.replayed is None, reply
    if allow_pending and reply.body["message"] == NUMBER_PENDING:
        return
    assert not same_intent and reply.body["message"] == NUMBER_CONFLICT, reply


def race(port, run, number, intents, key):
    ready = Barrier(2, timeout=8)

    def send(intent):
        return post_scoped(port, FEATURES, number=number, api_key=key, **intent)

    def send_together(intent):
        ready.wait()
        started = time.monotonic_ns()
        reply = send(intent)
        return started, time.monotonic_ns(), reply

    with ThreadPoolExecutor(max_workers=2) as pool:
        pending = [pool.submit(send_together, intent) for intent in intents]
        attempts = [task.result() for task in pending]
    replies = [reply for _, _, reply in attempts]
    overlap_ms = max(0, min(end for _, end, _ in attempts) - max(start for start, _, _ in attempts)) / 1_000_000
    evidence = {"number": number, "intents": intents, "clientOverlapMs": overlap_ms,
                "initial": [asdict(reply) for reply in replies]}
    proof = run / f"{number}-replies.json"
    write_json(proof, evidence)

    assert overlap_ms > 0, evidence
    winners = [index for index, reply in enumerate(replies) if reply.replayed == "false"]
    assert len(winners) == 1, evidence
    winner = winners[0]
    other = 1 - winner
    saved = replies[winner].expect()
    same_intent = intents[winner] == intents[other]
    check_duplicate(replies[other], same_intent, saved, allow_pending=True)
    settled = [send(intent) for intent in intents]
    check_duplicate(settled[winner], True, saved)
    check_duplicate(settled[other], same_intent, saved)
    traces = {reply.trace for reply in replies + settled}
    assert len(traces) == 4 and all(traces), traces
    write_json(proof, {**evidence, "winner": winner + 1, "settled": [asdict(reply) for reply in settled]})
    print(f"{number}: requests overlapped by {overlap_ms:.2f} ms at the clients. "
          f"Request {winner + 1} saved v{saved['version']} (replayed=false). "
          f"Other reply HTTP {replies[other].status}, replayed={replies[other].replayed}, "
          f"after settle HTTP {settled[other].status}.", flush=True)
    return saved, intents[winner]


def exercise(port, run, env, java, keys):
    jar = run / CLIENT_JAR.name
    shutil.copyfile(CLIENT_JAR, jar)
    source = run / "input.jsonl"
    source.write_text("".join(json.dumps(batch, ensure_ascii=False) + "\n" for batch in BATCHES), encoding="utf-8")
    commands = prepare_exports(port, run, java, jar, keys)
    previous = read_state(port, BEFORE, since=1)
    expected = BEFORE.copy()
    pilot = {**FLAG, "enabled": True, "reason": "Enable pilot deduplication"}
    off = {**FLAG, "enabled": False, "reason": "Keep duplicates for everyone"}
    full = {**FLAG, "enabled": True, "rolloutPercentage": 100, "reason": "Deduplicate for everyone"}
    receipts = {}
    # Both calls omit expectedVersion so the request number alone protects against a second save.
    for number, intents in (("same-intent", (pilot, pilot)), ("different-intents", (off, full))):
        saved, intent = race(port, run, number, intents, keys["dev"])
        version = expected["dev"][0][0] + 1
        expected["dev"] = [(version, intent["enabled"], intent["reason"]), *expected["dev"]]
        state = read_state(port, expected, since=1, dev_rollout=intent["rolloutPercentage"])
        current = state["dev"]["flag"]
        assert {name: value for name, value in saved.items() if name != "updatedAt"} == {
            name: value for name, value in current.items() if name != "updatedAt"}, (saved, current)
        history = state["dev"]["history"]
        assert history[1:] == previous["dev"]["history"], history
        assert (history[0]["action"], history[0]["rolloutPercentage"], history[0]["allowlist"]) == (
            "UPSERT", intent["rolloutPercentage"], intent["allowlist"]), history[0]
        assert state["qa"] == previous["qa"] and state["dev"]["config"] == previous["dev"]["config"], state
        file_exports(number, run, source, commands, env, {name: row["exports"] for name, row in state.items()})
        write_json(run / f"{number}-state.json", state)
        receipts[number] = saved
        previous = state
    wait_until(lambda: pending_waiters(port) == 0, 8, "file export Watch slots to be released")
    return receipts, previous


def check_sql(run, sql, receipts, state):
    rows = sql.select("SELECT app, env, CONVERT(request_key USING utf8mb4), operation, result_json "
                      "FROM write_receipt ORDER BY request_key")
    stored = {number: json.loads(snapshot) for _, _, number, _, snapshot in rows}
    assert len(rows) == len(receipts) and stored == receipts, rows
    assert [(app, env, operation) for app, env, _, operation, _ in rows] == [
        (SCOPES["dev"]["app"], SCOPES["dev"]["env"], "FEATURE_UPSERT")] * len(rows), rows
    current = sql.select("SELECT env, version, enabled + 0, rollout_percentage FROM feature_flag ORDER BY env")
    flags = [scope["flag"] for scope in state.values()]
    assert current == [[row["env"], str(row["version"]), str(int(row["enabled"])), str(row["rolloutPercentage"])]
                       for row in flags], current
    history = sql.select("SELECT env, version, enabled + 0, rollout_percentage, reason "
                         "FROM feature_flag_history ORDER BY env, version DESC")
    assert history == [[name, str(row["version"]), str(int(row["enabled"])), str(row["rolloutPercentage"]),
                        row["reason"]] for name in SCOPES for row in state[name]["history"]], history
    write_json(run / "mysql-readback.json", {"receipts": stored, "current": current, "history": history})
    print("MySQL readback: two committed receipts and one new history row per round.", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mysql", action="store_true", help="start a private native MySQL instead of in-memory H2")
    args = parser.parse_args()
    if not __debug__ or not JAR.is_file() or not CLIENT_JAR.is_file():
        parser.error("Enable Python assertions and build both JARs with Maven first.")
    target = ROOT / "target"
    target.mkdir(exist_ok=True)
    run = Path(tempfile.mkdtemp(prefix="export-flag-receipt-race-", dir=target))
    print(f"Logs: {run}", flush=True)
    if args.mysql:
        instance = run / "mysql"
        scopes = {name: (scope["app"], scope["env"]) for name, scope in SCOPES.items()}
        jars = Jars(JAR, run, scopes=scopes.values())
        keys = {name: jars.keys[scope] for name, scope in scopes.items()}
        with private_mysql(instance) as (sql, env, _):
            identity = instance_identity(sql, env, instance)
            with launch(jars, JAR, env, identity, "server") as port:
                receipts, state = exercise(port, run, env, jars.java, keys)
                check_sql(run, sql, receipts, state)
        write_json(run / "mysql-identity.json", identity)
    else:
        java = resolve_java()
        with serve_flags_h2(java, run) as (port, env):
            exercise(port, run, env, java, {"dev": KEY, "qa": QA_KEY})
    print("PASS: each round committed exactly one flag update and only the winning setting affected exports.",
          flush=True)


if __name__ == "__main__":
    main()
