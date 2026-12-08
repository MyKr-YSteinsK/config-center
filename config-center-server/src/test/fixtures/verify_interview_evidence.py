"""Check an extracted config-center interview bundle using only local files."""

import argparse
import hashlib
import json
from pathlib import Path
import re
import sys


RECOVERY_DEMO = "export-recovery-demo"
DELIVERY_FILE = f"{RECOVERY_DEMO}/delivery.json"
REPLY_DEMO = "write-reply-demo"
FLAG_DEMO = "flag-rollout-demo"
FLAG_NAME = "export.deduplicate"
FLAG_USERS = ("qa+rollout", "user-20", "user-16")
FLAG_PHASES = {1: (False, 50), 2: (True, 0), 3: (True, 50), 4: (False, 50)}
WATCH_DEMO = "watch-restart-demo"
WATCH_EXPORTS = {f"cli-{index}": f"exports/cli-{index}.jsonl" for index in range(1, 6)}
WATCH_RECOVERY_LINE = re.compile(
    r"(cli-[1-5])/client\.log Watch ended: reason=terminal-error, .*"
    r"failure=HTTP_429_TOO_MANY_REQUESTS, traceId=([a-f0-9]{32}), failureStage=watch-refresh"
)
DEMOS = {
    RECOVERY_DEMO: ("input.jsonl", "previous-results.jsonl", "recovered-results.jsonl", "config-history.json",
                    "delivery.json"),
    REPLY_DEMO: ("requests.json", "http.json", "mysql.json"),
    FLAG_DEMO: ("input.jsonl", "rollout-results.jsonl", "flag-history.json", "config-history.json"),
    WATCH_DEMO: ("input.jsonl", "requests.json", "result.json", "watch-arrivals.json", "recovery.log",
                 *WATCH_EXPORTS.values()),
}
DEMO_FILES = tuple(f"{demo}/{name}" for demo, names in DEMOS.items() for name in ("README.md", "build.json", *names))
BUNDLE_FILES = ("README.md", "verify.py", *DEMO_FILES)
LEGACY_BUNDLE_FILES = tuple(name for name in BUNDLE_FILES if name != DELIVERY_FILE)


def required_file(directory, name):
    path = directory / name
    if not path.is_file():
        raise ValueError(f"Missing file {name}.")
    if path.is_symlink():
        raise ValueError(f"Expected a regular file at {name}.")
    return path


def read_json(directory, name):
    path = required_file(directory, name)
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (ValueError, RecursionError) as error:
        raise ValueError(f"Invalid JSON in {name}.") from error
def read_object(directory, name):
    value = read_json(directory, name)
    if not isinstance(value, dict):
        raise ValueError(f"Expected a JSON object in {name}.")
    return value


def hex_value(value, length, label):
    if not isinstance(value, str) or not re.fullmatch(rf"[0-9a-f]{{{length}}}", value):
        raise ValueError(f"Invalid {label}. Expected {length} lowercase hexadecimal characters.")
    return value


def demo_jar_hashes(directory, expected_commit):
    hex_value(expected_commit, 40, "source commit")
    hashes = {}
    for demo in DEMOS:
        name = f"{demo}/build.json"
        build = read_object(directory, name)
        commit = hex_value(build.get("sourceCommit"), 40, f"source commit in {name}")
        if commit != expected_commit:
            raise ValueError(f"Mixed commits in {name}. Found {commit}, expected {expected_commit}.")
        if demo == REPLY_DEMO:
            values = {"server": build.get("serverJarSha256")}
            modules = ("server",)
        else:
            values = build.get("jarSha256")
            if not isinstance(values, dict):
                raise ValueError(f"Missing JAR fingerprints in {name}.")
            modules = ("server", "client")
        for module in modules:
            digest = hex_value(values.get(module), 64, f"{module} JAR fingerprint in {name}")
            previous = hashes.setdefault(module, digest)
            if digest != previous:
                raise ValueError(f"Mismatched {module} JAR fingerprint in {name}.")
    return hashes


def file_checksums(directory, names=BUNDLE_FILES):
    sums = {}
    for name in names:
        with required_file(directory, name).open("rb") as contents:
            sums[name] = hashlib.file_digest(contents, "sha256").hexdigest()
    return sums


def object_at(document, name, *fields):
    location = name
    for field in fields:
        location += f"/{field}"
        document = document.get(field)
        if not isinstance(document, dict):
            raise ValueError(f"Expected an object at {location}.")
    return document


def write_reply_data(http, name, stage, caller, replayed):
    event = object_at(http, name, stage)
    upstream = object_at(event, f"{name}/{stage}", "upstream")
    body = object_at(upstream, f"{name}/{stage}/upstream", "body")
    if (event.get("caller"), upstream.get("status"), body.get("code"), upstream.get("replayed")) != (
            caller, 200, 0, replayed):
        raise ValueError(f"Unexpected receipt response at {name}/{stage}.")
    trace = event.get("trace")
    if not isinstance(trace, str) or not trace or trace != body.get("traceId"):
        raise ValueError(f"Trace mismatch at {name}/{stage}.")
    return object_at(body, f"{name}/{stage}/upstream/body", "data")


def verify_write_reply(directory):
    http_name = f"{REPLY_DEMO}/http.json"
    sql_name = f"{REPLY_DEMO}/mysql.json"
    requests_name = f"{REPLY_DEMO}/requests.json"
    http = read_object(directory, http_name)
    requests = read_object(directory, requests_name)
    original = write_reply_data(http, http_name, "lost-reply", "RemoteDisconnected", "false")
    replay = write_reply_data(http, http_name, "replay", "HTTP response", "true")
    later = write_reply_data(http, http_name, "later-update", "HTTP response", None)
    if replay != original:
        raise ValueError(f"Receipt body mismatch between lost-reply and replay in {http_name}.")
    if http["lost-reply"]["trace"] == http["replay"]["trace"]:
        raise ValueError(f"Expected distinct original and replay traces in {http_name}.")
    request = object_at(requests, requests_name, "lost-reply")
    number = request.get("number")
    if not isinstance(number, str) or not number or any(http[stage].get("number") != number
                                                         for stage in ("lost-reply", "replay")):
        raise ValueError(f"Receipt number mismatch between {requests_name}/lost-reply and {http_name}/replay.")
    intent = object_at(request, f"{requests_name}/lost-reply", "body")
    scope = ("app", "env", "key")
    if any(not isinstance(intent.get(field), str) or not intent[field]
           or original.get(field) != intent[field] or later.get(field) != intent[field] for field in scope):
        raise ValueError(f"Configuration identity mismatch between {requests_name} and {http_name}.")
    if intent.get("expectedVersion") != 3 or intent.get("value") != original.get("value"):
        raise ValueError(f"Original write intent in {requests_name}/lost-reply disagrees with {http_name}/lost-reply.")
    if (original.get("version"), original.get("value")) != (4, "25"):
        raise ValueError(f"Expected the original version 4 with value 25 in {http_name}/lost-reply.")
    if (later.get("version"), later.get("value")) != (5, "30"):
        raise ValueError(f"Expected later version 5 with value 30 in {http_name}/later-update.")

    sql = read_object(directory, sql_name)
    before = object_at(sql, sql_name, "before-replay")
    after = object_at(sql, sql_name, "after-replay")
    for field in ("config_item", "config_item_history", "config_namespace_revision", "write_receipt"):
        if before.get(field) != after.get(field):
            raise ValueError(f"Replay changed {field} between before-replay and after-replay in {sql_name}.")
    current = object_at(after, f"{sql_name}/after-replay", "config_item")
    if (current.get("version"), current.get("value")) != (later["version"], later["value"]):
        raise ValueError(f"MySQL current value in {sql_name}/after-replay differs from {http_name}/later-update.")
    if after.get("config_namespace_revision") != 5:
        raise ValueError(f"Expected namespace revision 5 in {sql_name}/after-replay.")
    history = after.get("config_item_history")
    if not isinstance(history, list) or any(not isinstance(row, dict) for row in history):
        raise ValueError(f"Expected history rows in {sql_name}/after-replay.")
    if [row.get("version") for row in history] != [5, 4, 3, 2, 1]:
        raise ValueError(f"Expected exactly history versions 5 through 1 in {sql_name}/after-replay.")
    if (history[0].get("value"), history[1].get("value")) != (later["value"], original["value"]):
        raise ValueError(f"History values for versions 5 and 4 disagree with {http_name} in {sql_name}/after-replay.")
    receipts = object_at(after, f"{sql_name}/after-replay", "write_receipt")
    if len(receipts) != 2:
        raise ValueError(f"Expected two saved receipts in {sql_name}/after-replay/write_receipt.")
    persisted = object_at(receipts, f"{sql_name}/after-replay/write_receipt", number)
    if persisted.get("data") != original:
        raise ValueError(f"Saved receipt {number} in {sql_name} differs from the original HTTP result.")
    committed = object_at(sql, sql_name, "after-lost-reply", "write_receipt", number)
    if committed != persisted:
        raise ValueError(f"Saved receipt {number} in {sql_name} differs between after-lost-reply and after-replay.")


def read_json_lines(directory, name):
    with required_file(directory, name).open("rb") as contents:
        for number, line in enumerate(contents, start=1):
            try:
                yield json.loads(line.decode("utf-8"))
            except (ValueError, RecursionError) as error:
                raise ValueError(f"Invalid JSONL in {name}, line {number}.") from error


def verify_export_rows(directory, name, version, expected):
    rows = list(read_json_lines(directory, name))
    if len(rows) != len(expected):
        raise ValueError(f"Batch count mismatch in {name}. Expected {len(expected)}, found {len(rows)}.")
    for number, (row, ids) in enumerate(zip(rows, expected), start=1):
        location = f"{name}, line {number}"
        if not isinstance(row, dict):
            raise ValueError(f"Expected an export result object in {location}.")
        actual_version = row.get("version")
        if type(actual_version) is not int or actual_version != version:
            raise ValueError(f"Version mismatch in {location}. Expected {version}, found {actual_version!r}.")
        actual = row.get("ids")
        if not isinstance(actual, list):
            raise ValueError(f"Expected an IDs array in {location}.")
        if len(actual) != len(ids):
            raise ValueError(f"ID count mismatch in {location}. Expected {len(ids)}, found {len(actual)}.")
        for index, (received, wanted) in enumerate(zip(actual, ids), start=1):
            if received != wanted:
                raise ValueError(f"ID mismatch in {location}, position {index}.")
    return rows


def verify_export_recovery(directory, checksums):
    input_name = f"{RECOVERY_DEMO}/input.jsonl"
    batches = list(read_json_lines(directory, input_name))
    users = ("retry-first", "retry-second", "retry-third")
    if len(batches) != len(users):
        raise ValueError(f"Expected three batches in {input_name}.")
    deduplicated = []
    for number, (row, user) in enumerate(zip(batches, users), start=1):
        ids = row.get("ids") if isinstance(row, dict) else None
        if (not isinstance(ids, list) or len(ids) != 4 or any(not isinstance(item, str) for item in ids)
                or ids[0] != ids[1] or len(set(ids)) != 3 or row.get("userId") != user):
            raise ValueError(f"Unexpected input batch for {user} in {input_name}, line {number}.")
        deduplicated.append(list(dict.fromkeys(ids)))

    history_name = f"{RECOVERY_DEMO}/config-history.json"
    report = read_object(directory, history_name)
    current = object_at(report, history_name, "current")
    if (current.get("key"), current.get("version"), current.get("value")) != ("smoke.config", 2, "3"):
        raise ValueError(f"Expected the current export limit 3 at version 2 in {history_name}.")
    history = report.get("history")
    if (not isinstance(history, list) or any(not isinstance(row, dict) for row in history)
            or [(row.get("version"), row.get("value"), row.get("action")) for row in history] !=
            [(2, "3", "UPSERT"), (1, "2", "UPSERT")]):
        raise ValueError(f"Expected two saves with limits 3 and 2 in {history_name}/history.")
    for field in ("app", "env", "key"):
        if not isinstance(current.get(field), str) or not current[field] or any(
                row.get(field) != current[field] for row in history):
            raise ValueError(f"Configuration {field} differs between current and history in {history_name}.")
    if report.get("watch") != {"changed": True, "latestVersion": 2}:
        raise ValueError(f"Expected Watch revision 2 in {history_name}.")

    previous = f"{RECOVERY_DEMO}/previous-results.jsonl"
    recovered = f"{RECOVERY_DEMO}/recovered-results.jsonl"
    decision = {"enabled": True, "bucket": -1, "decision": "allowlist 命中"}
    for name, config in ((previous, history[1]), (recovered, current)):
        expected = [ids[:int(config["value"])] for ids in deduplicated]
        rows = verify_export_rows(directory, name, config["version"], expected)
        for number, row in enumerate(rows, start=1):
            if row.get("deduplication") != decision:
                raise ValueError(f"Deduplication decision mismatch in {name}, line {number}.")

    if DELIVERY_FILE not in checksums:
        return
    delivery = read_object(directory, DELIVERY_FILE)
    old_sha = checksums[previous]
    for stage, expected in (
            ("startup-refused", {"exitCode": 1, "generatedBatches": 0, "destinationSha256": old_sha}),
            ("partial-503", {"exitCode": 1, "generatedBatches": 1, "secondBatchSha256": old_sha,
                             "destinationSha256": old_sha}),
            ("retry", {"exitCode": 0, "publishedBatches": len(batches), "initialConfigStatus": 304,
                       "destinationSha256": checksums[recovered]})):
        observed = object_at(delivery, DELIVERY_FILE, stage)
        for field, value in expected.items():
            actual = observed.get(field)
            if type(actual) is not type(value) or actual != value:
                raise ValueError(f"Delivery evidence mismatch for {stage}/{field} in {DELIVERY_FILE}.")


def verify_flag_history(directory):
    name = f"{FLAG_DEMO}/flag-history.json"
    report = read_object(directory, name)
    history = report.get("history")
    if not isinstance(history, list) or len(history) != 4 or any(not isinstance(row, dict) for row in history):
        raise ValueError(f"Expected four flag history rows in {name}.")
    for version, row in zip(reversed(FLAG_PHASES), history):
        enabled, percentage = FLAG_PHASES[version]
        action = "ROLLBACK" if version == 4 else "UPSERT"
        if (row.get("version"), row.get("name"), row.get("enabled"), row.get("rolloutPercentage"),
                row.get("allowlist"), row.get("action")) != (version, FLAG_NAME, enabled, percentage, [FLAG_USERS[0]], action):
            raise ValueError(f"Flag settings mismatch for version {version} in {name}.")
    reason = history[0].get("reason")
    if not isinstance(reason, str) or reason.split(",", 1)[0] != "rollback-to=1":
        raise ValueError(f"Expected version 4 to roll back to version 1 in {name}.")
    current = object_at(report, name, "current")
    for field in ("app", "env", "name", "version", "enabled", "rolloutPercentage", "allowlist"):
        if field not in current or current[field] != history[0].get(field):
            raise ValueError(f"Current flag {field} differs from the rollback row in {name}.")

    name = f"{FLAG_DEMO}/config-history.json"
    report = read_object(directory, name)
    current = object_at(report, name, "current")
    history = report.get("history")
    if (current.get("key"), current.get("version"), current.get("value")) != ("smoke.config", 3, "10"):
        raise ValueError(f"Expected export limit 10 at config version 3 in {name}.")
    if (not isinstance(history, list) or any(not isinstance(row, dict) for row in history)
            or [(row.get("version"), row.get("value")) for row in history] != [(3, "10"), (2, "20"), (1, "10")]):
        raise ValueError(f"Export config history mismatch in {name}.")
    if report.get("watch") != {"changed": True, "latestVersion": 3}:
        raise ValueError(f"Expected config Watch revision 3 in {name}.")


def flag_bucket(user):
    digest = hashlib.sha256(f"{user}:{FLAG_NAME}".encode("utf-8")).digest()
    return (int.from_bytes(digest[:4], "big") & 0x7fffffff) % 100


def flag_decision(version, user):
    enabled, percentage = FLAG_PHASES[version]
    if not enabled:
        return {"enabled": False, "bucket": -1, "decision": "enabled=false（总开关已关闭）"}
    if user == FLAG_USERS[0]:
        return {"enabled": True, "bucket": -1, "decision": "allowlist 命中"}
    bucket = flag_bucket(user)
    return {"enabled": bucket < percentage, "bucket": bucket,
            "decision": f"灰度分桶：bucket={bucket}, rollout={percentage}%"}


def verify_flag_rollout(directory):
    verify_flag_history(directory)
    input_name = f"{FLAG_DEMO}/input.jsonl"
    batches = list(read_json_lines(directory, input_name))
    if len(batches) != len(FLAG_USERS):
        raise ValueError(f"Expected one input batch per demo user in {input_name}.")
    inputs = {}
    for number, (row, user) in enumerate(zip(batches, FLAG_USERS), start=1):
        ids = row.get("ids") if isinstance(row, dict) else None
        if (not isinstance(ids, list) or len(ids) != 15 or any(not isinstance(item, str) for item in ids)
                or len(set(ids)) != 8 or row.get("userId") != user):
            raise ValueError(f"Expected 15 IDs with 8 distinct values for {user} in {input_name}, line {number}.")
        inputs[user] = ids
    if any(ids != inputs[FLAG_USERS[0]] for ids in inputs.values()):
        raise ValueError(f"Input batches differ between demo users in {input_name}.")
    if tuple(map(flag_bucket, FLAG_USERS[1:])) != (49, 50):
        raise ValueError(f"Expected demo users on both sides of the 50% boundary in {input_name}.")

    results_name = f"{FLAG_DEMO}/rollout-results.jsonl"
    cases = [(version, user) for version in FLAG_PHASES for user in FLAG_USERS]
    rows = list(read_json_lines(directory, results_name))
    if len(rows) != len(cases):
        raise ValueError(f"Expected {len(cases)} results in {results_name}, found {len(rows)}.")
    for number, (row, (version, user)) in enumerate(zip(rows, cases), start=1):
        location = f"{results_name}, line {number} (flag v{version}, {user})"
        if not isinstance(row, dict) or (row.get("flagVersion"), row.get("userId")) != (version, user):
            raise ValueError(f"Rollout case mismatch in {location}.")
        decision = flag_decision(version, user)
        if row.get("evaluation") != {"name": FLAG_NAME, "userId": user, **decision}:
            raise ValueError(f"HTTP evaluation mismatch in {location}.")
        export = object_at(row, location, "export")
        if export.get("version") != 3 or export.get("deduplication") != decision:
            raise ValueError(f"Export version or deduplication decision mismatch in {location}.")
        expected = list(dict.fromkeys(inputs[user]))[:10] if decision["enabled"] else inputs[user][:10]
        if export.get("ids") != expected:
            raise ValueError(f"Export IDs mismatch in {location}. Expected {len(expected)} IDs in input order.")


def verify_watch_exports(directory, report):
    source = f"{WATCH_DEMO}/input.jsonl"
    batches = list(read_json_lines(directory, source))
    if len(batches) != 3:
        raise ValueError(f"Expected 3 input batches in {source}, found {len(batches)}.")
    for number, (batch, size) in enumerate(zip(batches, (36, 34, 7)), start=1):
        if not isinstance(batch, list) or len(batch) != size or any(not isinstance(item, str) for item in batch):
            raise ValueError(f"Expected {size} string IDs in {source}, line {number}.")
    expected = [batch[:30] for batch in batches]
    for output in WATCH_EXPORTS.values():
        verify_export_rows(directory, f"{WATCH_DEMO}/{output}", 3, expected)
    summary = report.get("export")
    if not isinstance(summary, dict) or summary.get("files") != WATCH_EXPORTS or summary.get("input") != "input.jsonl":
        raise ValueError(f"Export paths mismatch in {WATCH_DEMO}/result.json.")
    if summary.get("version") != 3 or summary.get("batchCounts") != [len(ids) for ids in expected]:
        raise ValueError(f"Export version or batch counts mismatch in {WATCH_DEMO}/result.json.")


def verify_watch_traces(directory, report):
    rejected = report.get("rejected")
    if not isinstance(rejected, dict) or len(rejected) != 2 or rejected.keys() - WATCH_EXPORTS.keys():
        raise ValueError(f"Expected two rejected clients in {WATCH_DEMO}/result.json.")
    for client, trace in rejected.items():
        hex_value(trace, 32, f"429 trace for {client} in {WATCH_DEMO}/result.json")
    if len(set(rejected.values())) != 2:
        raise ValueError(f"Duplicate 429 trace in {WATCH_DEMO}/result.json.")

    request_name = f"{WATCH_DEMO}/requests.json"
    requests = read_json(directory, request_name)
    if not isinstance(requests, list) or any(not isinstance(row, dict) for row in requests):
        raise ValueError(f"Expected a list of HTTP request objects in {request_name}.")
    requests_429 = [(row.get("client"), row.get("trace")) for row in requests
                    if row.get("status") == 429 and row.get("path") == "/api/configs"]
    log_name = f"{WATCH_DEMO}/recovery.log"
    log_traces = []
    for number, line in enumerate(required_file(directory, log_name).read_text(encoding="utf-8").splitlines(), start=1):
        if "Watch ended: reason=terminal-error" in line:
            match = WATCH_RECOVERY_LINE.fullmatch(line)
            if not match:
                raise ValueError(f"Invalid 429 recovery record in {log_name}, line {number}.")
            log_traces.append(match.groups())
    for name, traces in ((request_name, requests_429), (log_name, log_traces)):
        for client, trace in rejected.items():
            count = traces.count((client, trace))
            if count != 1:
                raise ValueError(f"429 trace mismatch for {client} ({trace}) in {name}. Expected one match, found {count}.")
        if len(traces) != len(rejected):
            raise ValueError(f"Unexpected extra 429 records in {name}.")


def verify_integrity(directory, expected_commit=None):
    manifest = read_object(directory, "manifest.json")
    commit = hex_value(manifest.get("sourceCommit"), 40, "source commit in manifest.json")
    if expected_commit is not None and commit != hex_value(expected_commit, 40, "expected source commit"):
        raise ValueError(f"Wrong source commit. Found {commit}, expected {expected_commit}.")
    if demo_jar_hashes(directory, commit) != manifest.get("jarSha256"):
        raise ValueError("JAR fingerprints do not match manifest.json.")

    recorded = manifest.get("files")
    names = BUNDLE_FILES
    if isinstance(recorded, dict) and set(recorded) == set(LEGACY_BUNDLE_FILES) and not (directory / DELIVERY_FILE).exists():
        names = LEGACY_BUNDLE_FILES
    if not isinstance(recorded, dict) or set(recorded) != set(names):
        raise ValueError("The file list in manifest.json does not match the expected bundle.")
    checksums = file_checksums(directory, names)
    for name, digest in checksums.items():
        if digest != recorded[name]:
            raise ValueError(f"Checksum mismatch for {name}.")
    return commit, checksums


def verify_watch_restart(directory):
    report = read_object(directory, f"{WATCH_DEMO}/result.json")
    verify_watch_exports(directory, report)
    verify_watch_traces(directory, report)


def demo_results(directory, checksums):
    for name, check, args in (
            (RECOVERY_DEMO, verify_export_recovery, (directory, checksums)),
            (REPLY_DEMO, verify_write_reply, (directory,)),
            (FLAG_DEMO, verify_flag_rollout, (directory,)),
            (WATCH_DEMO, verify_watch_restart, (directory,))):
        try:
            check(*args)
        except (OSError, ValueError) as error:
            yield name, error
        else:
            yield name, None


def verify(directory, expected_commit=None):
    commit, checksums = verify_integrity(directory, expected_commit)
    for _, error in demo_results(directory, checksums):
        if error is not None:
            raise error
    return commit


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--directory", type=Path, default=Path(__file__).resolve().parent,
                        help="extracted bundle directory (defaults to this script's directory)")
    parser.add_argument("--commit", help="optional full commit SHA from the CI run")
    args = parser.parse_args()
    try:
        commit, checksums = verify_integrity(args.directory, args.commit)
    except (OSError, ValueError) as error:
        raise SystemExit(f"Verification failed. {error}") from None
    results = list(demo_results(args.directory, checksums))
    failed = sum(error is not None for _, error in results)
    integrity = f"{len(checksums)} file checksums, one build at {commit}."
    summary = integrity if failed else f"{len(results)} demos, {integrity}"
    print(f"PASS: {summary}", flush=True)
    details = {
        RECOVERY_DEMO: "The previous version 1 export has 2 IDs per batch and the recovered version 2 export has 3.",
        REPLY_DEMO: "The replay returned version 4. MySQL retained version 5, five history rows, and two receipts.",
        FLAG_DEMO: "All 12 rollout results match the allowlist, the 49/50 boundary, and the rollback.",
        WATCH_DEMO: "Five exports use version 3 and preserve 30, 30, and 7 IDs. Both 429 traces match.",
    }
    if DELIVERY_FILE in checksums:
        details[RECOVERY_DEMO] += " The delivery records show that both interruptions kept the previous file."
    for name, error in results:
        if error is None:
            print(f"PASS: {name}. {details[name]}", flush=True)
        else:
            print(f"FAIL: {name}. {error}", file=sys.stderr, flush=True)
    print(f"Demos checked: {len(results)}. Passed: {len(results) - failed}. Failed: {failed}.", flush=True)
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
