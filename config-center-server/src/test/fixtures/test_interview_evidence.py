"""Regression checks for the portable interview bundle."""

import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

from bundle_interview_evidence import assemble
from verify_interview_evidence import DEMO_FILES, DEMOS, verify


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


if __name__ == "__main__":
    unittest.main(verbosity=2)
