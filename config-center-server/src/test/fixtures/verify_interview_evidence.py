"""Check an extracted config-center interview bundle using only local files."""

import argparse
import hashlib
import json
from pathlib import Path
import re


DEMOS = {
    "export-recovery-demo": ("input.jsonl", "previous-results.jsonl", "recovered-results.jsonl", "config-history.json"),
    "write-reply-demo": ("requests.json", "http.json", "mysql.json"),
    "flag-rollout-demo": ("input.jsonl", "rollout-results.jsonl", "flag-history.json", "config-history.json"),
    "watch-restart-demo": ("input.jsonl", "requests.json", "result.json", "watch-arrivals.json", "recovery.log",
                           *(f"exports/cli-{index}.jsonl" for index in range(1, 6))),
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


def read_object(directory, name):
    path = required_file(directory, name)
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (ValueError, RecursionError) as error:
        raise ValueError(f"Invalid JSON in {name}.") from error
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
        if demo == "write-reply-demo":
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


if __name__ == "__main__":
    main()
