"""Regression checks for the portable interview bundle."""

import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from bundle_interview_evidence import assemble
from verify_interview_evidence import DEMO_FILES, DEMOS, REPLY_DEMO, WATCH_DEMO, WATCH_EXPORTS, file_checksums, verify


COMMIT = "1" * 40
OLDER_COMMIT = "2" * 40
HASHES = {"server": "a" * 64, "client": "b" * 64}


class InterviewEvidenceTest(unittest.TestCase):
    def setUp(self):
        target = Path(__file__).resolve().parents[4] / "target"
        target.mkdir(exist_ok=True)
        self.parent = Path(self.enterContext(TemporaryDirectory(dir=target)))
        self.source = self.parent / "source"
        self.bundle = self.parent / "combined demos"
        for name in DEMO_FILES:
            file = self.source / name
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_text("fixture data\n", encoding="utf-8")
        for demo in DEMOS:
            self.write_build(self.source, demo, COMMIT)
        self.write_reply_demo()
        watch = self.source / WATCH_DEMO
        batches = [[f"id-{index}" for index in range(size)] for size in (36, 34, 7)]
        self.write_lines(watch / "input.jsonl", batches)
        for name in WATCH_EXPORTS.values():
            self.write_lines(watch / name, [{"version": 3, "ids": batch[:30]} for batch in batches])
        rejected = {"cli-2": "a" * 32, "cli-4": "b" * 32}
        (watch / "result.json").write_text(json.dumps({
            "export": {"input": "input.jsonl", "files": WATCH_EXPORTS, "version": 3, "batchCounts": [30, 30, 7]},
            "rejected": rejected,
        }), encoding="utf-8")
        (watch / "requests.json").write_text(json.dumps([
            {"client": client, "status": 429, "path": "/api/configs", "trace": trace}
            for client, trace in rejected.items()
        ]), encoding="utf-8")
        (watch / "recovery.log").write_text("".join(
            f"{client}/client.log Watch ended: reason=terminal-error, observedRevision=3, "
            f"failure=HTTP_429_TOO_MANY_REQUESTS, traceId={trace}, failureStage=watch-refresh\n"
            for client, trace in rejected.items()
        ), encoding="utf-8")

    def write_lines(self, path, rows):
        path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")

    def write_reply_demo(self):
        demo = self.source / REPLY_DEMO
        identity = {"app": "fixture", "env": "dev", "key": "batch-limit"}
        original = {**identity, "version": 4, "value": "25", "updatedAt": "original"}
        later = {**identity, "version": 5, "value": "30", "updatedAt": "later"}

        def event(trace, data, number, caller, replayed):
            return {"trace": trace, "number": number, "caller": caller, "upstream": {
                "status": 200, "replayed": replayed, "body": {"code": 0, "traceId": trace, "data": data},
            }}

        http = {
            "lost-reply": event("original", original, "saved", "RemoteDisconnected", "false"),
            "replay": event("replay", original, "saved", "HTTP response", "true"),
            "later-update": event("later", later, None, "HTTP response", None),
        }
        requests = {"lost-reply": {"number": "saved", "body": {**identity, "expectedVersion": 3, "value": "25"}}}
        receipt = {"digest": "fixture digest", "data": original}
        snapshot = {"config_item": {"version": 5, "value": "30"}, "config_namespace_revision": 5,
                    "config_item_history": [{"version": v, "value": value} for v, value in
                                            ((5, "30"), (4, "25"), (3, "20"), (2, "15"), (1, "10"))],
                    "write_receipt": {"saved": receipt, "other": {"data": {"version": 3}}}}
        sql = {"after-lost-reply": {"write_receipt": {"saved": receipt}},
               "before-replay": snapshot, "after-replay": snapshot}
        for name, report in (("http.json", http), ("requests.json", requests), ("mysql.json", sql)):
            (demo / name).write_text(json.dumps(report), encoding="utf-8")

    def refresh_manifest(self):
        path = self.bundle / "manifest.json"
        manifest = json.loads(path.read_text(encoding="utf-8"))
        manifest["files"] = file_checksums(self.bundle)
        path.write_text(json.dumps(manifest), encoding="utf-8")

    def write_build(self, directory, demo, commit, *, server_hash=HASHES["server"]):
        build = {"sourceCommit": commit}
        if demo == "write-reply-demo":
            build["serverJarSha256"] = server_hash
        else:
            build["jarSha256"] = {**HASHES, "server": server_hash}
        (directory / demo / "build.json").write_text(json.dumps(build), encoding="utf-8")

    def test_extracted_verifier_works_from_another_directory(self):
        assemble(self.source, self.bundle, COMMIT)
        result = subprocess.run([sys.executable, "-B", str(self.bundle / "verify.py"), "--commit", COMMIT],
                                cwd=self.parent, capture_output=True, text=True, timeout=15, check=True)
        self.assertIn(f"one build at {COMMIT}", result.stdout)

    def test_missing_file_names_the_demo(self):
        assemble(self.source, self.bundle, COMMIT)
        name = "flag-rollout-demo/rollout-results.jsonl"
        (self.bundle / name).unlink()
        with self.assertRaisesRegex(ValueError, f"Missing file {name}"):
            verify(self.bundle)

    def test_mixed_commits_fail_assembly_and_verification(self):
        assemble(self.source, self.bundle, COMMIT)
        for directory in (self.source, self.bundle):
            self.write_build(directory, "write-reply-demo", OLDER_COMMIT)
        unpublished = self.parent / "invalid bundle"
        with self.assertRaisesRegex(ValueError, f"Mixed commits.*{OLDER_COMMIT}.*{COMMIT}"):
            assemble(self.source, unpublished, COMMIT)
        self.assertFalse(unpublished.exists())
        with self.assertRaisesRegex(ValueError, "Mixed commits in write-reply-demo/build.json"):
            verify(self.bundle)

    def test_mismatched_jar_with_the_same_commit_is_rejected(self):
        assemble(self.source, self.bundle, COMMIT)
        self.write_build(self.bundle, "write-reply-demo", COMMIT, server_hash="c" * 64)
        with self.assertRaisesRegex(ValueError, "Mismatched server JAR fingerprint"):
            verify(self.bundle)

    def test_changed_file_names_the_demo(self):
        assemble(self.source, self.bundle, COMMIT)
        name = "watch-restart-demo/exports/cli-5.jsonl"
        (self.bundle / name).write_text("changed file\n", encoding="utf-8")
        with self.assertRaisesRegex(ValueError, f"Checksum mismatch for {name}"):
            verify(self.bundle)

    def test_rehashed_export_mismatches_name_file_line_and_position(self):
        assemble(self.source, self.bundle, COMMIT)
        name = f"{WATCH_DEMO}/exports/cli-5.jsonl"
        path = self.bundle / name
        good = path.read_text(encoding="utf-8").splitlines()
        for kind, message in (
                ("version", rf"Version mismatch in {name}, line 2"),
                ("count", rf"ID count mismatch in {name}, line 2.*Expected 30, found 29"),
                ("order", rf"ID mismatch in {name}, line 2, position 1"),
                ("batch", rf"Batch count mismatch in {name}.*Expected 3, found 2")):
            with self.subTest(kind=kind):
                rows = [json.loads(line) for line in good]
                if kind == "version":
                    rows[1]["version"] = 2
                elif kind == "count":
                    rows[1]["ids"].pop()
                elif kind == "order":
                    ids = rows[1]["ids"]
                    ids[0], ids[1] = ids[1], ids[0]
                else:
                    rows.pop()
                self.write_lines(path, rows)
                self.refresh_manifest()
                with self.assertRaisesRegex(ValueError, message):
                    verify(self.bundle)

    def test_rehashed_wrong_client_in_429_request_is_rejected(self):
        assemble(self.source, self.bundle, COMMIT)
        path = self.bundle / WATCH_DEMO / "requests.json"
        rows = json.loads(path.read_text(encoding="utf-8"))
        rows[0]["client"] = "cli-1"
        path.write_text(json.dumps(rows), encoding="utf-8")
        self.refresh_manifest()
        with self.assertRaisesRegex(ValueError, rf"429 trace mismatch for cli-2 .*{WATCH_DEMO}/requests.json"):
            verify(self.bundle)

    def test_rehashed_wrong_trace_in_recovery_log_is_rejected(self):
        assemble(self.source, self.bundle, COMMIT)
        path = self.bundle / WATCH_DEMO / "recovery.log"
        log = path.read_text(encoding="utf-8")
        path.write_text(log.replace("b" * 32, "c" * 32), encoding="utf-8")
        self.refresh_manifest()
        with self.assertRaisesRegex(ValueError, rf"429 trace mismatch for cli-4 .*{WATCH_DEMO}/recovery.log"):
            verify(self.bundle)

    def test_rehashed_reply_mismatches_name_the_evidence(self):
        assemble(self.source, self.bundle, COMMIT)
        for filename, path, value, message in (
                ("http.json", ("replay", "upstream", "body", "data", "version"), 5, "Receipt body mismatch"),
                ("http.json", ("replay", "upstream", "replayed"), "false", "Unexpected receipt response"),
                ("http.json", ("replay", "number"), "different", "Receipt number mismatch"),
                ("mysql.json", ("after-replay", "config_item", "version"), 4, "Replay changed config_item between"),
                ("mysql.json", ("after-replay", "config_item_history"), [], "Replay changed config_item_history"),
                ("mysql.json", ("after-replay", "config_namespace_revision"), 6, "Replay changed config_namespace_revision"),
                ("mysql.json", ("after-replay", "write_receipt", "saved", "digest"), "changed", "Replay changed write_receipt"),
                ("mysql.json", ("after-lost-reply", "write_receipt", "saved", "digest"), "changed", "differs between after-lost-reply")):
            with self.subTest(path=path):
                name = f"{REPLY_DEMO}/{filename}"
                candidate = self.bundle / name
                original = (self.source / name).read_bytes()
                report = json.loads(original)
                node = report
                for field in path[:-1]:
                    node = node[field]
                node[path[-1]] = value
                try:
                    candidate.write_text(json.dumps(report), encoding="utf-8")
                    self.refresh_manifest()
                    with self.assertRaisesRegex(ValueError, message) as failure:
                        verify(self.bundle)
                    self.assertIn(name, str(failure.exception))
                finally:
                    candidate.write_bytes(original)
                    self.refresh_manifest()


if __name__ == "__main__":
    unittest.main(verbosity=2)
