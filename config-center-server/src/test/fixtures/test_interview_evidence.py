"""Regression checks for the portable interview bundle."""

import hashlib
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from bundle_interview_evidence import assemble
from verify_interview_evidence import (
    DELIVERY_FILE, DEMO_FILES, DEMOS, FLAG_DEMO, RECOVERY_DEMO, REPLY_DEMO, WATCH_DEMO, WATCH_EXPORTS,
    file_checksums, verify,
)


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
        self.write_export_recovery_demo()
        self.write_reply_demo()
        self.write_flag_demo()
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

    def write_export_recovery_demo(self):
        demo = self.source / RECOVERY_DEMO
        users = ("retry-first", "retry-second", "retry-third")
        batches = (["中文", "b", "a"], ["é", "tail", "next"], ["最后", "end", "finish"])
        self.write_lines(demo / "input.jsonl", [{"userId": user, "ids": [ids[0], *ids]}
                                                for user, ids in zip(users, batches)])
        decision = {"enabled": True, "bucket": -1, "decision": "allowlist 命中"}
        previous, recovered = demo / "previous-results.jsonl", demo / "recovered-results.jsonl"
        self.write_lines(previous, [{"version": 1, "ids": ids[:2], "deduplication": decision} for ids in batches])
        self.write_lines(recovered, [{"version": 2, "ids": ids, "deduplication": decision} for ids in batches])
        old_sha, new_sha = (hashlib.sha256(path.read_bytes()).hexdigest() for path in (previous, recovered))
        delivery = {"startup-refused": {"exitCode": 1, "generatedBatches": 0, "destinationSha256": old_sha},
                    "partial-503": {"exitCode": 1, "generatedBatches": 1, "secondBatchSha256": old_sha,
                                    "destinationSha256": old_sha},
                    "retry": {"exitCode": 0, "publishedBatches": 3, "initialConfigStatus": 304,
                              "destinationSha256": new_sha}}
        (self.source / DELIVERY_FILE).write_text(json.dumps(delivery), encoding="utf-8")
        scope = {"app": "fixture", "env": "dev", "key": "smoke.config"}
        history = {"current": {**scope, "version": 2, "value": "3"},
                   "history": [{**scope, "version": v, "value": value, "action": "UPSERT"}
                               for v, value in ((2, "3"), (1, "2"))],
                   "watch": {"changed": True, "latestVersion": 2}}
        (demo / "config-history.json").write_text(json.dumps(history), encoding="utf-8")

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

    def write_flag_demo(self):
        demo = self.source / FLAG_DEMO
        users = ("qa+rollout", "user-20", "user-16")
        ids = ["record-0", "record-0", *(f"record-{number}" for number in range(1, 8)), *(["record-0"] * 6)]
        self.write_lines(demo / "input.jsonl", [{"userId": user, "ids": ids} for user in users])
        flag = {"app": "fixture", "env": "dev", "name": "export.deduplicate", "allowlist": [users[0]]}
        settings = ((False, 50), (True, 0), (True, 50), (False, 50))
        history = [{**flag, "version": version, "enabled": enabled, "rolloutPercentage": percentage,
                    "action": "ROLLBACK" if version == 4 else "UPSERT",
                    "reason": "rollback-to=1, fixture withdrawal" if version == 4 else None}
                   for version, (enabled, percentage) in enumerate(settings, start=1)]
        (demo / "flag-history.json").write_text(json.dumps({"current": history[-1], "history": history[::-1]}),
                                                encoding="utf-8")
        config = {"current": {"key": "smoke.config", "version": 3, "value": "10"},
                  "history": [{"version": v, "value": value} for v, value in ((3, "10"), (2, "20"), (1, "10"))],
                  "watch": {"changed": True, "latestVersion": 3}}
        (demo / "config-history.json").write_text(json.dumps(config), encoding="utf-8")
        closed = {"enabled": False, "bucket": -1, "decision": "enabled=false（总开关已关闭）"}
        pilot = {"enabled": True, "bucket": -1, "decision": "allowlist 命中"}
        decisions = (
            [closed] * 3,
            [pilot, {"enabled": False, "bucket": 49, "decision": "灰度分桶：bucket=49, rollout=0%"},
             {"enabled": False, "bucket": 50, "decision": "灰度分桶：bucket=50, rollout=0%"}],
            [pilot, {"enabled": True, "bucket": 49, "decision": "灰度分桶：bucket=49, rollout=50%"},
             {"enabled": False, "bucket": 50, "decision": "灰度分桶：bucket=50, rollout=50%"}],
            [closed] * 3,
        )
        results = []
        for version, phase in enumerate(decisions, start=1):
            for user, decision in zip(users, phase):
                results.append({"flagVersion": version, "userId": user,
                                "evaluation": {"name": flag["name"], "userId": user, **decision},
                                "export": {"version": 3, "deduplication": decision,
                                           "ids": list(dict.fromkeys(ids)) if decision["enabled"] else ids[:10]}})
        self.write_lines(demo / "rollout-results.jsonl", results)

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
        self.assertIn("both interruptions kept the previous file", result.stdout)
        self.assertIn("Demos checked: 4. Passed: 4. Failed: 0.", result.stdout)

    def test_cli_reports_two_content_failures_and_two_passes(self):
        assemble(self.source, self.bundle, COMMIT)
        recovered = self.bundle / RECOVERY_DEMO / "recovered-results.jsonl"
        rows = [json.loads(line) for line in recovered.read_text(encoding="utf-8").splitlines()]
        rows[0]["version"] = 1
        self.write_lines(recovered, rows)
        flag = self.bundle / FLAG_DEMO / "flag-history.json"
        history = json.loads(flag.read_text(encoding="utf-8"))
        history["history"][0]["reason"] = "rollback-to=2, wrong target"
        flag.write_text(json.dumps(history), encoding="utf-8")
        self.refresh_manifest()

        run = subprocess.run([sys.executable, "-B", "verify.py"], cwd=self.bundle, encoding="utf-8",
                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=15)
        self.assertEqual(run.returncode, 1, run.stdout)
        entries = [line for line in run.stdout.splitlines() if line.startswith(("PASS:", "FAIL:"))]
        self.assertEqual(len(entries), 5, run.stdout)
        for line, expected in zip(entries, (
                "PASS: 32 file checksums", f"FAIL: {RECOVERY_DEMO}. Version mismatch",
                f"PASS: {REPLY_DEMO}.", f"FAIL: {FLAG_DEMO}. Expected version 4 to roll back", f"PASS: {WATCH_DEMO}.")):
            self.assertTrue(line.startswith(expected), line)
        self.assertIn("Demos checked: 4. Passed: 2. Failed: 2.", run.stdout)

    def test_cli_reports_only_integrity_error_when_a_file_changed(self):
        assemble(self.source, self.bundle, COMMIT)
        file = f"{WATCH_DEMO}/recovery.log"
        with (self.bundle / file).open("ab") as output:
            output.write(b"\n")
        run = subprocess.run([sys.executable, "-B", "verify.py"], cwd=self.bundle, encoding="utf-8",
                             capture_output=True, timeout=15)
        self.assertEqual(run.returncode, 1, run)
        self.assertEqual(run.stdout, "")
        self.assertEqual(run.stderr.strip(), f"Verification failed. Checksum mismatch for {file}.")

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

    def test_rehashed_flag_evaluation_and_export_mismatches(self):
        assemble(self.source, self.bundle, COMMIT)
        name = f"{FLAG_DEMO}/rollout-results.jsonl"
        path = self.bundle / name
        good = path.read_text(encoding="utf-8").splitlines()
        for index, field, value, message in (
                (3, "enabled", False, "HTTP evaluation mismatch.*flag v2, qa\\+rollout"),
                (8, "enabled", True, "HTTP evaluation mismatch.*flag v3, user-16"),
                (7, "bucket", 50, "HTTP evaluation mismatch.*flag v3, user-20"),
                (9, "ids", None, "Export IDs mismatch.*flag v4, qa\\+rollout"),
                (10, "version", 2, "Export version or deduplication decision mismatch.*flag v4, user-20")):
            with self.subTest(index=index, field=field):
                rows = [json.loads(line) for line in good]
                row = rows[index]
                if field in ("enabled", "bucket"):
                    row["evaluation"][field] = value
                    row["export"]["deduplication"][field] = value
                elif field == "ids":
                    row["export"][field] = rows[6]["export"]["ids"]
                else:
                    row["export"][field] = value
                self.write_lines(path, rows)
                self.refresh_manifest()
                with self.assertRaisesRegex(ValueError, message) as failure:
                    verify(self.bundle)
                self.assertIn(name, str(failure.exception))

    def test_rehashed_flag_rollback_target_is_rejected(self):
        assemble(self.source, self.bundle, COMMIT)
        name = f"{FLAG_DEMO}/flag-history.json"
        path = self.bundle / name
        report = json.loads(path.read_text(encoding="utf-8"))
        report["history"][0]["reason"] = "rollback-to=2, wrong target"
        path.write_text(json.dumps(report), encoding="utf-8")
        self.refresh_manifest()
        with self.assertRaisesRegex(ValueError, rf"Expected version 4 to roll back to version 1 in {name}"):
            verify(self.bundle)


    def test_rehashed_recovery_output_mismatches(self):
        assemble(self.source, self.bundle, COMMIT)
        for filename, field, value, message in (
                ("previous-results.jsonl", "version", 2, "Version mismatch"),
                ("recovered-results.jsonl", "ids", ["tail", "é", "next"], "ID mismatch"),
                ("recovered-results.jsonl", "ids", ["é", "tail"], "ID count mismatch")):
            with self.subTest(filename=filename, field=field, value=value):
                name = f"{RECOVERY_DEMO}/{filename}"
                path = self.bundle / name
                original = path.read_bytes()
                rows = [json.loads(line) for line in original.splitlines()]
                rows[1][field] = value
                self.write_lines(path, rows)
                self.refresh_manifest()
                with self.assertRaisesRegex(ValueError, rf"{message} in {name}, line 2"):
                    verify(self.bundle)
                path.write_bytes(original)

    def test_rehashed_delivery_mismatch_names_the_interruption_or_retry(self):
        assemble(self.source, self.bundle, COMMIT)
        path = self.bundle / DELIVERY_FILE
        original = path.read_bytes()
        for stage, field, value in (("startup-refused", "destinationSha256", "0" * 64),
                                    ("partial-503", "secondBatchSha256", "0" * 64),
                                    ("partial-503", "destinationSha256", "0" * 64),
                                    ("retry", "publishedBatches", 1),
                                    ("retry", "destinationSha256", "0" * 64)):
            with self.subTest(stage=stage, field=field):
                report = json.loads(original)
                report[stage][field] = value
                path.write_text(json.dumps(report), encoding="utf-8")
                self.refresh_manifest()
                with self.assertRaisesRegex(ValueError, rf"Delivery evidence mismatch for {stage}/{field}"):
                    verify(self.bundle)

    def test_rehashed_recovery_history_must_match_the_two_saves(self):
        assemble(self.source, self.bundle, COMMIT)
        name = f"{RECOVERY_DEMO}/config-history.json"
        path = self.bundle / name
        state = json.loads(path.read_text(encoding="utf-8"))
        state["history"].insert(0, state["history"][0])
        path.write_text(json.dumps(state), encoding="utf-8")
        self.refresh_manifest()
        with self.assertRaisesRegex(ValueError, rf"Expected two saves.*{name}/history"):
            verify(self.bundle)

    def test_missing_current_delivery_evidence_is_rejected(self):
        assemble(self.source, self.bundle, COMMIT)
        (self.bundle / DELIVERY_FILE).unlink()
        with self.assertRaisesRegex(ValueError, rf"Missing file {DELIVERY_FILE}"):
            verify(self.bundle)


if __name__ == "__main__":
    unittest.main(verbosity=2)
