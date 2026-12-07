"""Verify independent and shared JSONL destinations with real Java exporters."""

from contextlib import ExitStack
import hashlib
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

from identity_upgrade import wait_until
from jar_process import LoggedProcess, resolve_java
from standalone_cli import (
    CLIENT_JAR, CONFIG_KEY, check_state, client_command, export_scope_summary, pending_waiters, serve_local_h2, write_config,
)
from write_outcome import JAR, ROOT


WRAPPER = ROOT / "config-center-client/scripts/export_jsonl.py"
BATCHES = {
    "a": [["a-3", "a-1", "a-3", "a-2"], ["a-end"]],
    "b": [["b-4"], ["b-3", "b-2", "b-1", "b-0"], ["b-end"]],
}
PREVIOUS = b'{"version":1,"ids":["previous"]}\n'

# Hold the actual wrapper just before its filesystem operation. Both Java children have exited at this point.
HOLD_REPLACE = """
from pathlib import Path
import runpy
import sys

replace = Path.replace
def held_replace(self, target):
    print(f"Ready to publish: {self}", flush=True)
    if sys.stdin.buffer.read(1) != b"1":
        raise RuntimeError("Publication gate closed without permission to continue")
    return replace(self, target)

Path.replace = held_replace
sys.argv = sys.argv[1:]
runpy.run_path(sys.argv[0], run_name="__main__")
"""


def staged_file(child):
    if child.process.poll() is not None:
        raise RuntimeError(f"Exporter exited before publication was released. Log: {child.log}")
    match = re.search(r"(?m)^Ready to publish: (.+)\n", child.log.read_text(encoding="utf-8"))
    return Path(match[1]) if match else None


def play_pair(run, env, port, java, jar, order, *, shared):
    run.mkdir()
    targets = {name: run / ("shared.jsonl" if shared else f"results-{name}.jsonl") for name in BATCHES}
    observed = dict.fromkeys(targets.values(), PREVIOUS)
    for target in observed:
        target.write_bytes(PREVIOUS)

    workers = {}
    diagnostics = {}
    contents = {}
    with ExitStack() as processes:
        for name, batches in BATCHES.items():
            home = run / f"home-{name}"
            home.mkdir()
            source = run / f"input-{name}.jsonl"
            source.write_text("".join(json.dumps(batch) + "\n" for batch in batches), encoding="utf-8")
            diagnostics[name] = run / f"export-{name}.log"
            args = [sys.executable, "-B", "-c", HOLD_REPLACE, str(WRAPPER), "--input", str(source),
                    "--output", str(targets[name]), "--log", str(diagnostics[name]), "--",
                    *client_command(java, jar, port, home=home),
                    f"--demo.export.key={CONFIG_KEY}", "--demo.watch.timeoutSeconds=2"]
            worker = LoggedProcess(args, run / f"wrapper-{name}.log", stage=f"{run.name} {name}", cwd=run,
                                   env={**env, "PYTHONIOENCODING": "utf-8"}, stop_timeout=10, stdin=subprocess.PIPE)
            workers[name] = processes.enter_context(worker)

        staged = {name: wait_until(lambda: staged_file(worker), 60, f"{name} to stage its results")
                  for name, worker in workers.items()}
        assert len(set(staged.values())) == len(BATCHES), staged
        for name, path in staged.items():
            assert path.parent == run and path.name.startswith(".export-"), path
            contents[name] = path.read_bytes()
            assert [json.loads(row) for row in contents[name].splitlines()] == [
                {"version": 1, "ids": batch[:3]} for batch in BATCHES[name]], path
            assert "Export summary: " not in diagnostics[name].read_text(encoding="utf-8"), diagnostics[name]
        assert {target: target.read_bytes() for target in observed} == observed
        print(f"{run.name}: both workers staged separate files before either publication.", flush=True)

        for name in order:
            child = workers[name]
            child.process.stdin.write(b"1")
            child.process.stdin.close()
            assert child.wait(15) == 0, child.log
            published = targets[name]
            observed[published] = contents[name]
            assert {target: target.read_bytes() for target in observed} == observed, published
            count = len(BATCHES[name])
            summary = (f"Export summary: Published {published}. Batch results: "
                       f"{count} succeeded, 0 returned errors, {count} total." + export_scope_summary())
            assert child.log.read_text(encoding="utf-8").splitlines()[-1:] == [summary], child.log
            assert diagnostics[name].read_text(encoding="utf-8").splitlines()[-1:] == [summary], diagnostics[name]
            (run / f"published-after-{name}.jsonl").write_bytes(contents[name])
            print(f"{run.name}: {name} published all {len(BATCHES[name])} rows to {published.name}.", flush=True)

    pids = []
    for log in diagnostics.values():
        rendered = log.read_text(encoding="utf-8")
        assert "Export policy " in rendered and "Export result " not in rendered, log
        match = re.search(r"\bwith PID (\d+)\b", rendered)
        assert match, log
        pids.append(match[1])
    assert len(set(pids)) == len(BATCHES), pids
    assert not list(run.glob(".export-*")), run
    wait_until(lambda: pending_waiters(port) == 0, 8, "parallel exporters to release their Watch slots")
    print(f"{run.name}: Java PIDs {pids}, separate diagnostics, no staged files left.", flush=True)


def main():
    if not __debug__:
        raise SystemExit("Run without Python optimization to keep the acceptance checks enabled.")
    target = ROOT / "target"
    target.mkdir(exist_ok=True)
    run = Path(tempfile.mkdtemp(prefix="export-parallel-", dir=target))
    print(f"Logs: {run}", flush=True)
    jar = run / CLIENT_JAR.name
    shutil.copyfile(CLIENT_JAR, jar)
    for path in (JAR, jar):
        with path.open("rb") as artifact:
            print(f"{path.name} SHA-256: {hashlib.file_digest(artifact, 'sha256').hexdigest()}", flush=True)
    java = resolve_java()
    with serve_local_h2(java, run) as (port, env):
        created = write_config(port, value="3")
        created.expect()
        check_state(port, "Initial limit", created, revision=1, versions=[(1, "3")])
        play_pair(run / "independent", env, port, java, jar, ("a", "b"), shared=False)
        play_pair(run / "shared-a-first", env, port, java, jar, ("a", "b"), shared=True)
        play_pair(run / "shared-b-first", env, port, java, jar, ("b", "a"), shared=True)
        check_state(port, "After both publication orders", created, revision=1, versions=[(1, "3")])
    print("PASS: independent exports retained both results, both shared-file orders published whole snapshots.", flush=True)


if __name__ == "__main__":
    main()
