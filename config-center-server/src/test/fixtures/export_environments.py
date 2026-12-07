"""Verify live and file exports from two environments on one packaged server."""

from contextlib import ExitStack
import json
from pathlib import Path
import shutil
import sys
import tempfile
from urllib.parse import parse_qs, urlencode, urlsplit

from identity_upgrade import wait_until
from jar_process import LoggedProcess, resolve_java
from standalone_cli import (
    CACHE_FILE, CLIENT_JAR, CONFIG_KEY, KEY, SCOPE, cached_etag, check_export_batch, client_command,
    config_value, export_scope_summary, export_session, pending_waiters, post_scoped, read_export_event, read_proxy, serve_local_h2,
    wait_for_watch_progress, write_config,
)
from write_outcome import CONFIGS, ROOT, request


WRAPPER = ROOT / "config-center-client/scripts/export_jsonl.py"
SCOPES = {"dev": SCOPE, "qa": {**SCOPE, "env": "qa"}}
QA_KEY = "fixture-qa-only"
KEYS = {"dev": KEY, "qa": QA_KEY}
BATCHES = [
    ["record-3", "中文", "record-1", "é", "record-2", "record-4"],
    ["last-6", "last-4", "last-6", "last-1", "last-3", "last-2"],
]
BEFORE = {"dev": (1, 2), "qa": (1, 4)}
AFTER = {**BEFORE, "dev": (2, 5)}


def rows_for(policy):
    version, limit = policy
    return [{"version": version, "ids": batch[:limit]} for batch in BATCHES]


def read_rows(contents):
    return [json.loads(line) for line in contents.splitlines()]


def read_scope(port, name, *, versions, since, scopes=SCOPES):
    scope = scopes[name]
    query = urlencode(scope)
    current = request(port, "GET", f"{CONFIGS}/{CONFIG_KEY}?{query}").expect()
    listing = request(port, "GET", f"{CONFIGS}?{query}").expect()
    history = request(port, "GET", f"{CONFIGS}/history?{query}&key={CONFIG_KEY}").expect()
    watch = request(port, "GET", f"{CONFIGS}/watch?{query}&sinceVersion={since}&timeoutSeconds=1").expect()
    expected = [(version, str(limit)) for version, limit in versions]
    revision = versions[0][0]
    assert {field: current[field] for field in ("app", "env", "key")} == {**scope, "key": CONFIG_KEY}, current
    assert config_value(current) == expected[0] and listing == [current], (listing, current)
    assert [config_value(row) for row in history] == expected, history
    assert watch == {"changed": revision > since, "latestVersion": revision}, watch
    return {"current": current, "history": history, "watch": watch}


def read_final_state(port, scopes):
    return {
        "dev": read_scope(port, "dev", versions=[AFTER["dev"], BEFORE["dev"]], since=1, scopes=scopes),
        "qa": read_scope(port, "qa", versions=[AFTER["qa"]], since=1, scopes=scopes),
    }


def export_command(source, output, diagnostics, command):
    return [sys.executable, "-B", str(WRAPPER), "--input", str(source),
            "--output", str(output), "--log", str(diagnostics), "--", *command,
            f"--demo.export.key={CONFIG_KEY}", "--demo.watch.timeoutSeconds=2"]


def file_exports(stage, run, source, commands, env, expected_rows):
    outputs = {}
    with ExitStack() as processes:
        running = {}
        for name, command in commands.items():
            output = run / f"{name}-{stage}.jsonl"
            outputs[name] = output
            diagnostics = run / f"{name}-{stage}.log"
            args = export_command(source, output, diagnostics, command)
            running[name] = processes.enter_context(LoggedProcess(
                args, run / f"{name}-{stage}-wrapper.log", stage=f"{stage} export for {name}",
                cwd=run, env=env, stop_timeout=10))
        for name, child in running.items():
            assert child.wait(50) == 0, child.log
            rows = read_rows(outputs[name].read_bytes())
            assert rows == expected_rows[name], (stage, name, rows, child.log)
            print(f"{stage} {name} file: version and ID count per batch "
                  f"{[(row['version'], len(row['ids'])) for row in rows]}.", flush=True)
    return {name: output.read_bytes() for name, output in outputs.items()}


def check_scope_retry(port, run, source, env, java, jar, scopes, baseline):
    output, diagnostics = run / "scope-retry.jsonl", run / "scope-retry.log"
    home = run / "scope-retry-client"
    home.mkdir()
    cache_path = home / CACHE_FILE
    original_input = source.read_bytes()
    evidence, cache_entries, commands = {}, {}, {}
    with read_proxy(port) as proxy:
        # Both processes use the same address, cache directory, input and output.
        for name in ("qa", "dev"):
            command = client_command(java, jar, proxy.server_port, scope=scopes[name], home=home)
            args = export_command(source, output, diagnostics, command)
            commands[name] = args
            log = run / f"scope-{name}-console.log"
            start = len(proxy.reads)
            with LoggedProcess(args, log, stage=f"scope retry {name}", cwd=run, env=env, stop_timeout=10) as child:
                assert child.wait(50) == 0, child.log
            wait_until(lambda: pending_waiters(port) == 0, 8, "scope retry Watch to release")
            expected = (f"Export summary: Published {output}. Batch results: "
                        "2 succeeded, 0 returned errors, 2 total." + export_scope_summary(scopes[name]))
            assert log.read_text(encoding="utf-8").splitlines()[-1:] == [expected], log
            assert diagnostics.read_text(encoding="utf-8").splitlines()[-1:] == [expected], diagnostics
            reads = proxy.reads[start:]
            scope = {field: [value] for field, value in scopes[name].items()}
            assert reads[0] == (CONFIGS, scope, None, 200), reads
            assert all(all(query.get(field) == value for field, value in scope.items())
                       for _, query, _, _ in reads), reads
            contents = output.read_bytes()
            assert read_rows(contents) == rows_for(BEFORE[name]), output
            (run / f"scope-{name}-results.jsonl").write_bytes(contents)
            evidence[name] = {"configuration": baseline[name]["current"], "reads": reads}
            cache = json.loads(cache_path.read_text(encoding="utf-8"))
            url, = [url for url in cache if parse_qs(urlsplit(url).query) == scope]
            assert cache[url]["etag"] and json.loads(cache[url]["body"])["data"] == [baseline[name]["current"]]
            cache_entries[url] = cache[url]
            assert cache == cache_entries, cache_path
            print(f"scope {name}: exit 0, HTTP 200, v1, {BEFORE[name][1]} IDs per batch.", flush=True)
    assert [(a, b) for a, b in zip(commands["qa"], commands["dev"], strict=True) if a != b] == [
        (f"--demo.env={scopes['qa']['env']}", f"--demo.env={scopes['dev']['env']}")]
    assert source.read_bytes() == original_input
    assert {name: read_scope(port, name, versions=[policy], since=0, scopes=scopes)
            for name, policy in BEFORE.items()} == baseline
    (run / "scope-retry-evidence.json").write_text(json.dumps(evidence, ensure_ascii=False, indent=2), encoding="utf-8")
    print("PASS: correcting the environment replaced both batches while preserving both scoped cache entries.", flush=True)


def live_update(port, run, env, java, jar, scopes, keys):
    homes = {name: run / f"live-{name}" for name in scopes}
    with ExitStack() as processes:
        clients = {}
        for name, home in homes.items():
            home.mkdir()
            command = client_command(java, jar, port, scope=scopes[name], home=home)
            clients[name] = processes.enter_context(export_session(command, home, env))
        for name, (child, events) in clients.items():
            _, limit = BEFORE[name]
            read_export_event(child, events, b"Export policy ", expected={"version": 1, "limit": limit})
            wait_for_watch_progress(child, events, "Watch round ",
                                    "observedRevision=1, confirmedCursor=1, pendingSync=false")
            check_export_batch(child, events, f"{name} before save", rows_for(BEFORE[name])[0], batch=BATCHES[0])
        wait_until(lambda: pending_waiters(port) == 2, 10, "both environment watchers to register")
        dev_cache = homes["dev"] / CACHE_FILE
        old_tag = cached_etag(dev_cache, (1, "2"))
        qa_cache = homes["qa"] / CACHE_FILE
        cached_etag(qa_cache, (1, "4"))
        qa_before = qa_cache.read_bytes()

        updated = write_config(port, scope=scopes["dev"], api_key=keys["dev"], value="5", expectedVersion=1,
                               reason="Only update dev").expect()
        assert config_value(updated) == (2, "5"), updated
        wait_for_watch_progress(*clients["dev"], "Watch round ",
                                "observedRevision=2, confirmedCursor=2, pendingSync=false, source=http-200")
        assert cached_etag(dev_cache, (2, "5")) != old_tag
        qa_child, _ = clients["qa"]
        idle = "watch result: changed=false, latestVersion=1, observedRevision=1, confirmedCursor=1, pendingSync=false"
        qa_idle_count = qa_child.log.read_text(encoding="utf-8").count(idle)
        wait_until(lambda: qa_child.log.read_text(encoding="utf-8").count(idle) > qa_idle_count,
                   10, "qa to finish an idle Watch after the dev save")
        assert qa_cache.read_bytes() == qa_before, qa_cache
        for name, (child, events) in clients.items():
            check_export_batch(child, events, f"{name} after save", rows_for(AFTER[name])[0], batch=BATCHES[0])
    print("Live exporters: dev confirmed revision 2; qa completed a later idle round at revision 1.", flush=True)


def exercise(port, run, env, java, *, scopes=SCOPES, keys=KEYS):
    run.mkdir(exist_ok=True)
    jar = run / CLIENT_JAR.name
    shutil.copyfile(CLIENT_JAR, jar)
    source = run / "input.jsonl"
    source.write_text("".join(json.dumps(batch, ensure_ascii=False) + "\n" for batch in BATCHES), encoding="utf-8")
    first_dev = write_config(port, scope=scopes["dev"], api_key=keys["dev"], value="2",
                             reason="Dev initial limit").expect()
    first_qa = write_config(port, scope=scopes["qa"], api_key=keys["qa"], value="4",
                            reason="QA initial limit").expect()
    assert config_value(first_dev) == (1, "2") and config_value(first_qa) == (1, "4")
    baseline = {name: read_scope(port, name, versions=[policy], since=0, scopes=scopes)
                for name, policy in BEFORE.items()}
    (run / "before-state.json").write_text(json.dumps(baseline, indent=2), encoding="utf-8")
    check_scope_retry(port, run, source, env, java, jar, scopes, baseline)
    commands = {}
    for name, scope in scopes.items():
        home = run / f"file-{name}"
        home.mkdir()
        commands[name] = client_command(java, jar, port, scope=scope, home=home)
    before_files = file_exports("before", run, source, commands, env,
                                {name: rows_for(policy) for name, policy in BEFORE.items()})
    wait_until(lambda: pending_waiters(port) == 0, 8, "first file exporters to release Watch slots")
    live_update(port, run, env, java, jar, scopes, keys)
    wait_until(lambda: pending_waiters(port) == 0, 8, "both live exporters to release Watch slots")
    after_files = file_exports("after", run, source, commands, env,
                               {name: rows_for(policy) for name, policy in AFTER.items()})
    assert read_rows(after_files["qa"]) == read_rows(before_files["qa"])
    assert all((run / f"{name}-before.jsonl").read_bytes() == contents for name, contents in before_files.items())
    state = read_final_state(port, scopes)
    assert state["qa"]["current"] == baseline["qa"]["current"]
    assert state["qa"]["history"] == baseline["qa"]["history"]
    assert [row["reason"] for row in state["dev"]["history"]] == ["Only update dev", "Dev initial limit"]
    (run / "after-state.json").write_text(json.dumps(state, indent=2), encoding="utf-8")
    wait_until(lambda: pending_waiters(port) == 0, 8, "remaining file exporters to release Watch slots")
    assert not list(run.glob(".export-*")), run
    print("PASS: separate files, preserved qa cache and history, independent Watch revisions, all exporters exited 0.",
          flush=True)
    return state


def main():
    if not __debug__:
        raise SystemExit("Run without Python optimization to keep the acceptance checks enabled.")
    target = ROOT / "target"
    target.mkdir(exist_ok=True)
    run = Path(tempfile.mkdtemp(prefix="export-environments-", dir=target))
    print(f"Logs: {run}", flush=True)
    qa = SCOPES["qa"]
    java = resolve_java()
    with serve_local_h2(java, run, f"--security.api-keys[1].key={QA_KEY}",
                        f"--security.api-keys[1].app={qa['app']}", f"--security.api-keys[1].env={qa['env']}") as (port, env):
        exercise(port, run, env, java)


if __name__ == "__main__":
    main()
