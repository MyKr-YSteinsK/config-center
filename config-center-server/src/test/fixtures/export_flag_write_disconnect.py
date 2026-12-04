"""Exercise numbered flag saves when the caller loses the connection before seeing a reply."""

import argparse
from dataclasses import asdict
import json
from pathlib import Path
import tempfile

from export_environment_flags import (
    BEFORE, FLAG, check_saved_flag, check_sql, prepare_export_files, prepare_exports, read_state, serve_flags,
)
from export_environments import SCOPES, file_exports, read_rows
from identity_upgrade import wait_until
from standalone_cli import CLIENT_JAR, FEATURES, pending_waiters
from write_outcome import JAR, ROOT, TRACE, drop, request
from write_receipt_restore import write_json


def expect_save(reply, trace, replayed):
    saved = reply.expect()
    assert reply.trace == trace and reply.replayed == replayed, reply
    return saved


def exercise(port, run, env, java, keys, sql):
    jar, source = prepare_export_files(run)
    commands = prepare_exports(port, run, java, jar, keys)
    previous = read_state(port, BEFORE, since=1)
    expected = BEFORE
    receipts = {}

    def export_stage(stage, state):
        write_json(run / f"{stage}-state.json", state)
        if sql is not None:
            check_sql(run / f"{stage}-mysql.json", sql, receipts, state)
        return file_exports(stage, run, source, commands, env, {name: row["exports"] for name, row in state.items()})

    pilot = {**FLAG, "enabled": True, "reason": "Enable pilot deduplication"}
    full = {**FLAG, "enabled": True, "rolloutPercentage": 100, "reason": "Deduplicate for everyone"}
    for number, forward, intent in (("not-forwarded", False, pilot), ("reply-lost", True, full)):
        body = {**SCOPES["dev"], **intent}
        payload = json.dumps(body).encode("utf-8")
        headers = {"Content-Type": "application/json", "X-API-Key": keys["dev"], "Idempotency-Key": number}
        initial_trace = f"{number}-initial"
        upstream = drop(port, payload, {**headers, TRACE: initial_trace}, forward, FEATURES)
        assert (upstream is not None) == forward
        proof = run / f"{number}-attempts.json"
        evidence = {"number": number, "intent": body, "callerError": "RemoteDisconnected", "forwarded": forward,
                    "upstream": asdict(upstream) if upstream is not None else None}
        write_json(proof, evidence)

        version = expected["dev"][0][0] + 1
        saved_history = {**expected, "dev": [(version, intent["enabled"], intent["reason"]), *expected["dev"]]}
        rollout = intent["rolloutPercentage"]
        before_retry = read_state(port, saved_history if forward else expected, since=1,
                                  dev_rollout=rollout if forward else previous["dev"]["flag"]["rolloutPercentage"])
        if upstream is not None:
            original = expect_save(upstream, initial_trace, "false")
            check_saved_flag(previous, before_retry, original)
            receipts[number] = original
        else:
            assert before_retry == previous, (previous, before_retry)
        before_stage = f"{number}-before-retry"
        before_files = export_stage(before_stage, before_retry)

        retry_trace = f"{number}-retry"
        retry = request(port, "POST", FEATURES, payload, {**headers, TRACE: retry_trace})
        saved = expect_save(retry, retry_trace, "true" if forward else "false")
        confirm_trace = f"{number}-confirm"
        confirmation = request(port, "POST", FEATURES, payload, {**headers, TRACE: confirm_trace})
        assert expect_save(confirmation, confirm_trace, "true") == saved, confirmation
        write_json(proof, {**evidence, "retry": asdict(retry), "confirmation": asdict(confirmation)})

        after_retry = read_state(port, saved_history, since=1, dev_rollout=rollout)
        if forward:
            assert saved == receipts[number] and after_retry == before_retry, (saved, after_retry)
        else:
            check_saved_flag(previous, after_retry, saved)
        receipts[number] = saved
        after_files = export_stage(f"{number}-after-retry", after_retry)

        for name in SCOPES:
            assert (run / f"{name}-{before_stage}.jsonl").read_bytes() == before_files[name]
            if forward or name == "qa":
                assert read_rows(before_files[name]) == read_rows(after_files[name]), name
        print(f"{number}: retry HTTP {retry.status}, replayed={retry.replayed}, "
              f"dev flag v{before_retry['dev']['flag']['version']} before retry and v{saved['version']} after.",
              flush=True)
        expected = saved_history
        previous = after_retry

    wait_until(lambda: pending_waiters(port) == 0, 8, "file export Watch slots to be released")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mysql", action="store_true", help="start a private native MySQL instead of in-memory H2")
    args = parser.parse_args()
    if not __debug__ or not JAR.is_file() or not CLIENT_JAR.is_file():
        parser.error("Enable Python assertions and build both JARs with Maven first.")
    target = ROOT / "target"
    target.mkdir(exist_ok=True)
    run = Path(tempfile.mkdtemp(prefix="export-flag-write-disconnect-", dir=target))
    print(f"Logs: {run}", flush=True)
    with serve_flags(run, mysql=args.mysql) as (port, env, java, keys, sql):
        exercise(port, run, env, java, keys, sql)
    print("PASS: the missing save committed on retry, and the lost reply replayed without another write.",
          flush=True)


if __name__ == "__main__":
    main()
