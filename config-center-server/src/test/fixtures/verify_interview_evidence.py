"""Check an extracted config-center interview bundle using only local files."""

import argparse
import hashlib
import json
from pathlib import Path
import re


REPLY_DEMO = "write-reply-demo"
WATCH_DEMO = "watch-restart-demo"
WATCH_EXPORTS = {f"cli-{index}": f"exports/cli-{index}.jsonl" for index in range(1, 6)}
WATCH_RECOVERY_LINE = re.compile(
    r"(cli-[1-5])/client\.log Watch ended: reason=terminal-error, .*"
    r"failure=HTTP_429_TOO_MANY_REQUESTS, traceId=([a-f0-9]{32}), failureStage=watch-refresh"
)
DEMOS = {
    "export-recovery-demo": ("input.jsonl", "previous-results.jsonl", "recovered-results.jsonl", "config-history.json"),
    REPLY_DEMO: ("requests.json", "http.json", "mysql.json"),
    "flag-rollout-demo": ("input.jsonl", "rollout-results.jsonl", "flag-history.json", "config-history.json"),
    WATCH_DEMO: ("input.jsonl", "requests.json", "result.json", "watch-arrivals.json", "recovery.log",
                 *WATCH_EXPORTS.values()),
}
DEMO_FILES = tuple(f"{demo}/{name}" for demo, names in DEMOS.items() for name in ("README.md", "build.json", *names))
BUNDLE_FILES = ("README.md", "verify.py", *DEMO_FILES)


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


def file_checksums(directory):
    sums = {}
    for name in BUNDLE_FILES:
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
        name = f"{WATCH_DEMO}/{output}"
        rows = list(read_json_lines(directory, name))
        if len(rows) != len(expected):
            raise ValueError(f"Batch count mismatch in {name}. Expected {len(expected)}, found {len(rows)}.")
        for number, (row, ids) in enumerate(zip(rows, expected), start=1):
            location = f"{name}, line {number}"
            if not isinstance(row, dict):
                raise ValueError(f"Expected an export result object in {location}.")
            version = row.get("version")
            if type(version) is not int or version != 3:
                raise ValueError(f"Version mismatch in {location}. Expected 3, found {version!r}.")
            actual = row.get("ids")
            if not isinstance(actual, list):
                raise ValueError(f"Expected an IDs array in {location}.")
            if len(actual) != len(ids):
                raise ValueError(f"ID count mismatch in {location}. Expected {len(ids)}, found {len(actual)}.")
            for index, (received, wanted) in enumerate(zip(actual, ids), start=1):
                if received != wanted:
                    raise ValueError(f"ID mismatch in {location}, position {index}.")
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


def verify(directory, expected_commit=None):
    manifest = read_object(directory, "manifest.json")
    commit = hex_value(manifest.get("sourceCommit"), 40, "source commit in manifest.json")
    if expected_commit is not None and commit != hex_value(expected_commit, 40, "expected source commit"):
        raise ValueError(f"Wrong source commit. Found {commit}, expected {expected_commit}.")
    if demo_jar_hashes(directory, commit) != manifest.get("jarSha256"):
        raise ValueError("JAR fingerprints do not match manifest.json.")

    recorded = manifest.get("files")
    if not isinstance(recorded, dict) or set(recorded) != set(BUNDLE_FILES):
        raise ValueError("The file list in manifest.json does not match the expected bundle.")
    for name, digest in file_checksums(directory).items():
        if digest != recorded[name]:
            raise ValueError(f"Checksum mismatch for {name}.")
    verify_write_reply(directory)
    report = read_object(directory, f"{WATCH_DEMO}/result.json")
    verify_watch_exports(directory, report)
    verify_watch_traces(directory, report)
    return commit


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--directory", type=Path, default=Path(__file__).resolve().parent,
                        help="extracted bundle directory (defaults to this script's directory)")
    parser.add_argument("--commit", help="optional full commit SHA from the CI run")
    args = parser.parse_args()
    try:
        commit = verify(args.directory, args.commit)
    except (OSError, ValueError) as error:
        raise SystemExit(f"Verification failed. {error}") from None
    print(f"PASS: {len(DEMOS)} demos, {len(BUNDLE_FILES)} file checksums, one build at {commit}.")
    print("PASS: the replay returned version 4; MySQL retained version 5, five history rows, and two receipts.")
    print("PASS: five Watch exports use version 3 and preserve 30, 30, and 7 IDs; both 429 traces match.")


if __name__ == "__main__":
    main()
