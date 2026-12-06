"""Verify same-name deduplication flags are independent across export environments."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, contextmanager
import json
from pathlib import Path
import shutil
import tempfile
from urllib.parse import urlencode

from export_environments import (QA_KEY, SCOPES, exercise as check_config_isolation, file_exports, read_final_state,
                                 read_rows, read_scope)
from identity_upgrade import Jars, private_mysql, wait_until
from jar_process import resolve_java
from standalone_cli import (
    CACHE_FILE, CLIENT_JAR, CONFIG_KEY, EXPORT_FLAG, FEATURES, KEY, cached_etag, check_export_batch,
    client_command, config_value, export_session, pending_waiters, post_scoped, read_export_event,
    serve_local_h2, wait_for_watch_progress,
)
from write_outcome import CONFIGS, JAR, ROOT, request
from write_receipt_restore import instance_identity, launch, write_json


PILOT = "pilot+export"
USERS = (PILOT, "ordinary-export")
IDS = ["record-3", "record-3", "record-1", "中文", "record-1", "é"]
DEDUPLICATED = ["record-3", "record-1", "中文", "é"]
BATCHES = [{"userId": user, "ids": IDS} for user in USERS]
FLAG = {"name": EXPORT_FLAG, "allowlist": [PILOT], "rolloutPercentage": 0}
CONFIG = (1, 5)
BEFORE = {name: [(1, False, "Initial flag")] for name in SCOPES}
AFTER = {**BEFORE, "dev": [(2, True, "Enable dev pilot"), *BEFORE["dev"]]}
NUMBER = "two-environments-flag-save"
NUMBERED = {**AFTER, "qa": [(2, False, "Keep QA disabled"), *BEFORE["qa"]]}


def read_state(port, expected, *, since, dev_rollout=0, scopes=SCOPES):
    state = {}
    for name, scope in scopes.items():
        query = urlencode(scope)
        current, = request(port, "GET", FEATURES + "?" + query).expect()
        history = request(port, "GET", FEATURES + "/history?" + urlencode({**scope, "name": EXPORT_FLAG})).expect()
        assert [(entry["version"], entry["enabled"], entry["reason"]) for entry in history] == expected[name], history
        version, enabled, _ = expected[name][0]
        rollout = dev_rollout if name == "dev" else 0
        flag = {**scope, **FLAG, "version": version, "enabled": enabled, "rolloutPercentage": rollout}
        assert {field: current[field] for field in flag} == flag, current
        rows = []
        for user in USERS:
            params = urlencode({**scope, "name": EXPORT_FLAG, "userId": user})
            decision = request(port, "GET", FEATURES + "/evaluate?" + params).expect()
            allowed = enabled and (user == PILOT or rollout == 100)
            assert (decision["name"], decision["userId"], decision["enabled"]) == (EXPORT_FLAG, user, allowed), decision
            bucket = decision["bucket"]
            assert (bucket == -1 if user == PILOT or not enabled else 0 <= bucket < 100), decision
            rows.append({"version": 1, "ids": DEDUPLICATED if allowed else IDS[:5],
                         "deduplication": {key: decision[key] for key in ("enabled", "bucket", "decision")}})
        state[name] = {"flag": current, "history": history, "exports": rows}

    # The two scopes can finish their independent Watch reads during the same interval.
    with ThreadPoolExecutor(max_workers=2) as readers:
        configs = readers.map(lambda name: read_scope(port, name, versions=[CONFIG], since=since, scopes=scopes), scopes)
        for name, config in zip(scopes, configs, strict=True):
            state[name]["config"] = config
    return state


def live_exports(clients, stage, state):
    for name, (child, events) in clients.items():
        for batch, expected in zip(BATCHES, state[name]["exports"], strict=True):
            check_export_batch(child, events, f"{stage} {name}/{batch['userId']}", expected, batch=batch)


@contextmanager
def serve_flags(run, *, mysql=False, h2_options=()):
    if not mysql:
        qa = SCOPES["qa"]
        java = resolve_java()
        with serve_local_h2(java, run, f"--security.api-keys[1].key={QA_KEY}",
                            f"--security.api-keys[1].app={qa['app']}",
                            f"--security.api-keys[1].env={qa['env']}", *h2_options) as (port, env):
            yield port, env, java, {"dev": KEY, "qa": QA_KEY}, None
        return

    instance = run / "mysql"
    scopes = {name: (scope["app"], scope["env"]) for name, scope in SCOPES.items()}
    jars = Jars(JAR, run, scopes=scopes.values())
    keys = {name: jars.keys[scope] for name, scope in scopes.items()}
    with private_mysql(instance) as (sql, env, _):
        identity = instance_identity(sql, env, instance)
        with launch(jars, JAR, env, identity, "server") as port:
            yield port, env, jars.java, keys, sql
    write_json(run / "mysql-identity.json", identity)


def prepare_export_files(run):
    jar = run / CLIENT_JAR.name
    shutil.copyfile(CLIENT_JAR, jar)
    source = run / "input.jsonl"
    source.write_text("".join(json.dumps(batch, ensure_ascii=False) + "\n" for batch in BATCHES), encoding="utf-8")
    return jar, source


def prepare_exports(port, run, java, jar, keys, *, scopes=SCOPES):
    for name, scope in scopes.items():
        key = keys[name]
        limit = post_scoped(port, CONFIGS, scope=scope, api_key=key, key=CONFIG_KEY, value="5").expect()
        assert config_value(limit) == (1, "5"), limit
        post_scoped(port, FEATURES, scope=scope, api_key=key, **FLAG, enabled=False, reason="Initial flag").expect()
    return export_commands(port, run, java, jar, scopes=scopes)


def export_commands(port, run, java, jar, *, scopes=SCOPES):
    commands = {}
    for name, scope in scopes.items():
        home = run / f"file-{name}"
        home.mkdir(exist_ok=True)
        commands[name] = [*client_command(java, jar, port, scope=scope, home=home),
                          f"--demo.export.deduplicateFlag={EXPORT_FLAG}"]
    return commands


def check_saved_flag(before, state, receipt, *, action="UPSERT"):
    current = state["dev"]["flag"]
    # The receipt preserves its original timestamp even when the database rounds the current row.
    assert {name: value for name, value in receipt.items() if name != "updatedAt"} == {
        name: value for name, value in current.items() if name != "updatedAt"}, (receipt, current)
    history = state["dev"]["history"]
    assert history[1:] == before["dev"]["history"], history
    assert history[0]["action"] == action, history[0]
    for name in ("app", "env", "name", "version", "enabled", "rolloutPercentage", "allowlist"):
        assert history[0][name] == current[name], history[0]
    assert state["qa"] == before["qa"] and state["dev"]["config"] == before["dev"]["config"], state


def check_sql(path, sql, receipts, state, *, app=None):
    match = f" WHERE app = X'{app.encode('utf-8').hex()}'" if app is not None else ""
    rows = sql.select("SELECT app, env, CONVERT(request_key USING utf8mb4), operation, result_json "
                      f"FROM write_receipt{match} ORDER BY request_key")
    stored = {number: json.loads(snapshot) for _, _, number, _, snapshot in rows}
    assert len(rows) == len(receipts) and stored == receipts, rows
    assert [(row_app, env, operation) for row_app, env, _, operation, _ in rows] == [
        (state["dev"]["flag"]["app"], state["dev"]["flag"]["env"], "FEATURE_UPSERT")] * len(rows), rows
    current = sql.select("SELECT env, version, enabled + 0, rollout_percentage "
                         f"FROM feature_flag{match} ORDER BY env")
    flags = [scope["flag"] for scope in state.values()]
    assert current == [[row["env"], str(row["version"]), str(int(row["enabled"])), str(row["rolloutPercentage"])]
                       for row in flags], current
    history = sql.select("SELECT env, version, enabled + 0, rollout_percentage, reason "
                         f"FROM feature_flag_history{match} ORDER BY env, version DESC")
    assert history == [[name, str(row["version"]), str(int(row["enabled"])), str(row["rolloutPercentage"]),
                        row["reason"]] for name in state for row in state[name]["history"]], history
    snapshot = {"receipts": stored, "current": current, "history": history}
    write_json(path, snapshot)
    return snapshot


def numbered_exports(port, run, env, source, commands):
    def save(name):
        _, enabled, reason = NUMBERED[name][0]
        key = KEY if name == "dev" else QA_KEY
        return post_scoped(port, FEATURES, scope=SCOPES[name], api_key=key, number=NUMBER,
                           **FLAG, enabled=enabled, expectedVersion=1, reason=reason)

    receipts = {}
    for name in SCOPES:
        response = save(name)
        data = response.expect()
        version, enabled, _ = NUMBERED[name][0]
        assert response.trace and response.replayed == "false", response
        assert {field: data[field] for field in ("app", "env", "name", "version", "enabled")} == {
            **SCOPES[name], "name": EXPORT_FLAG, "version": version, "enabled": enabled,
        }, data
        receipts[name] = {"trace": response.trace, "replayed": response.replayed, "data": data}
        print(f"{name} first save: HTTP {response.status}, replayed={response.replayed}, v{version}, "
              f"enabled={enabled}, trace={response.trace}", flush=True)

    saved = read_state(port, NUMBERED, since=1)
    expected_rows = {name: row["exports"] for name, row in saved.items()}
    first_files = file_exports("first-save", run, source, commands, env, expected_rows)

    def replay(name):
        response = save(name)
        data = response.expect()
        assert response.replayed == "true" and response.trace and response.trace != receipts[name]["trace"], response
        assert data == receipts[name]["data"], (name, data, receipts[name])
        print(f"{name} retry: HTTP {response.status}, replayed={response.replayed}, "
              f"trace={response.trace}; original v2 receipt returned.", flush=True)
        return {"trace": response.trace, "replayed": response.replayed, "data": data}

    replays = {name: replay(name) for name in reversed(SCOPES)}
    after = read_state(port, NUMBERED, since=1)
    assert after == saved, (saved, after)
    retried_files = file_exports("retry", run, source, commands, env, expected_rows)
    for name in SCOPES:
        assert read_rows(first_files[name]) == read_rows(retried_files[name]), name
        assert (run / f"{name}-first-save.jsonl").read_bytes() == first_files[name]

    reason = "Restore original dev flag"
    rollback = post_scoped(port, FEATURES + "/rollback", name=EXPORT_FLAG, targetVersion=1, reason=reason)
    restored = rollback.expect()
    assert rollback.trace and rollback.replayed is None
    assert (restored["env"], restored["name"], restored["version"], restored["enabled"]) == (
        SCOPES["dev"]["env"], EXPORT_FLAG, 3, False), restored
    expected_history = {**NUMBERED, "dev": [(3, False, f"rollback-to=1, {reason}"), *NUMBERED["dev"]]}
    rolled_back = read_state(port, expected_history, since=1)
    assert [row["action"] for row in rolled_back["dev"]["history"]] == ["ROLLBACK", "UPSERT", "UPSERT"]
    assert rolled_back["dev"]["history"][1:] == saved["dev"]["history"]
    assert rolled_back["qa"] == saved["qa"] and rolled_back["dev"]["config"] == saved["dev"]["config"]
    print(f"dev rollback: HTTP {rollback.status}, current v3 disabled, trace={rollback.trace}.", flush=True)

    old_receipt = replay("dev")
    final = read_state(port, expected_history, since=1)
    assert final == rolled_back, (rolled_back, final)
    final_files = file_exports("after-rollback-retry", run, source, commands, env,
                               {name: row["exports"] for name, row in final.items()})
    assert read_rows(final_files["qa"]) == read_rows(first_files["qa"])
    assert all((run / f"{name}-first-save.jsonl").read_bytes() == contents for name, contents in first_files.items())
    assert len({row["trace"] for row in (*receipts.values(), *replays.values(), old_receipt)}
               | {rollback.trace}) == 6

    reason = "Enable deduplication for all dev users"
    intent = {**FLAG, "rolloutPercentage": 100, "enabled": True, "expectedVersion": 3, "reason": reason}
    conflict = post_scoped(port, FEATURES, number=NUMBER, **intent)
    assert conflict.expect(409, 4091) is None and conflict.replayed is None and conflict.trace, conflict
    rejected = read_state(port, expected_history, since=1)
    assert rejected == final, (final, rejected)
    rejected_files = file_exports("conflict", run, source, commands, env,
                                  {name: row["exports"] for name, row in rejected.items()})
    for name in SCOPES:
        assert read_rows(rejected_files[name]) == read_rows(final_files[name]), name
    print(f"dev changed intent with old number: HTTP {conflict.status}/{conflict.body['code']}, "
          f"trace={conflict.trace}; history and exports unchanged.", flush=True)
    receipt_after_conflict = replay("dev")

    new_number = "two-environments-dev-open-all"
    fresh = post_scoped(port, FEATURES, number=new_number, **intent)
    data = fresh.expect()
    assert fresh.replayed == "false" and fresh.trace, fresh
    assert (data["env"], data["name"], data["version"], data["enabled"], data["rolloutPercentage"]) == (
        SCOPES["dev"]["env"], EXPORT_FLAG, 4, True, 100), data
    updated_history = {**expected_history, "dev": [(4, True, reason), *expected_history["dev"]]}
    updated = read_state(port, updated_history, since=1, dev_rollout=100)
    assert updated["dev"]["history"][0]["action"] == "UPSERT"
    assert updated["dev"]["history"][1:] == final["dev"]["history"]
    assert updated["qa"] == final["qa"] and updated["dev"]["config"] == final["dev"]["config"]
    updated_files = file_exports("fresh-number", run, source, commands, env,
                                 {name: row["exports"] for name, row in updated.items()})
    assert read_rows(updated_files["qa"]) == read_rows(rejected_files["qa"])
    for name in SCOPES:
        assert (run / f"{name}-conflict.jsonl").read_bytes() == rejected_files[name]
    print(f"dev same intent with new number: HTTP {fresh.status}, replayed={fresh.replayed}, "
          f"v4 enabled for all users, trace={fresh.trace}.", flush=True)

    (run / "numbered-state.json").write_text(json.dumps(
        {"number": NUMBER, "first": receipts, "retry": replays, "afterFirstWrite": saved, "afterRetry": after,
         "rollback": {"trace": rollback.trace, "data": restored}, "afterRollback": rolled_back,
         "retryAfterRollback": old_receipt, "afterRollbackRetry": final,
         "changedIntent": {"intent": intent, "conflict": {"status": conflict.status, "body": conflict.body},
                           "afterConflict": rejected, "originalReceipt": receipt_after_conflict,
                           "newNumber": new_number, "newReceipt": {"trace": fresh.trace, "replayed": fresh.replayed,
                                                                  "data": data}, "afterNewWrite": updated}},
        ensure_ascii=False, indent=2), encoding="utf-8")
    wait_until(lambda: pending_waiters(port) == 0, 8, "numbered export Watch slots to be released")
    print("PASS: two independent writes under the same number, two exact replays, no extra history, "
          "and identical parsed exports before and after replay.", flush=True)
    print("PASS: retry after rollback returned enabled v2; current v3 and exports stayed disabled; qa stayed unchanged.",
          flush=True)


def check_environment_flags(port, run, env, java, jar, source, commands):
    before = read_state(port, BEFORE, since=0)
    before_files = file_exports("before", run, source, commands, env,
                                {name: row["exports"] for name, row in before.items()})
    (run / "before-state.json").write_text(json.dumps(before, ensure_ascii=False, indent=2), encoding="utf-8")
    wait_until(lambda: pending_waiters(port) == 0, 8, "first file exports to release their Watch slots")

    with ExitStack() as processes:
        clients = {}
        cache_paths = {}
        for name, scope in SCOPES.items():
            home = run / f"live-{name}"
            home.mkdir()
            command = [*client_command(java, jar, port, scope=scope, home=home),
                       f"--demo.export.deduplicateFlag={EXPORT_FLAG}"]
            clients[name] = processes.enter_context(export_session(command, home, env))
            cache_paths[name] = home / CACHE_FILE
        for client in clients.values():
            read_export_event(*client, b"Export policy ", expected={"version": 1, "limit": 5})
            wait_for_watch_progress(*client, "Watch round ",
                                    "observedRevision=1, confirmedCursor=1, pendingSync=false")
        live_exports(clients, "before", before)
        for cache in cache_paths.values():
            cached_etag(cache, (1, "5"))
        original_cache = {name: path.read_bytes() for name, path in cache_paths.items()}
        wait_until(lambda: pending_waiters(port) == 2, 10, "both clients to wait for configuration updates")

        post_scoped(port, FEATURES, **FLAG, enabled=True, expectedVersion=1, reason="Enable dev pilot").expect()
        after = read_state(port, AFTER, since=1)
        live_exports(clients, "after", after)
        assert {name: path.read_bytes() for name, path in cache_paths.items()} == original_cache
    wait_until(lambda: pending_waiters(port) == 0, 8, "live exports to release their Watch slots")
    after_files = file_exports("after", run, source, commands, env,
                               {name: row["exports"] for name, row in after.items()})
    assert read_rows(after_files["qa"]) == read_rows(before_files["qa"])
    assert all((run / f"{name}-before.jsonl").read_bytes() == contents for name, contents in before_files.items())
    assert after["qa"]["flag"] == before["qa"]["flag"] and after["qa"]["history"] == before["qa"]["history"]
    for name in SCOPES:
        for field in ("current", "history"):
            assert after[name]["config"][field] == before[name]["config"][field], after[name]
    (run / "after-state.json").write_text(json.dumps(after, ensure_ascii=False, indent=2), encoding="utf-8")
    wait_until(lambda: pending_waiters(port) == 0, 8, "remaining file exports to release their Watch slots")
    print("PASS: only the dev pilot deduplicated after activation, exact files and histories, config revision 1 in both.",
          flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--numbered", action="store_true", help="check receipts, replay after rollback and number reuse")
    mode.add_argument("--with-config-isolation", action="store_true",
                      help="also check configuration isolation on the same H2 server")
    args = parser.parse_args()
    if not __debug__:
        parser.error("Run without Python optimization to keep the acceptance checks enabled.")
    target = ROOT / "target"
    target.mkdir(exist_ok=True)
    run = Path(tempfile.mkdtemp(prefix="export-environment-flags-", dir=target))
    print(f"Logs: {run}", flush=True)
    jar, source = prepare_export_files(run)
    options = []
    if args.with_config_isolation:
        config_scopes = {name: {**scope, "app": "cli-smoke-export-config"} for name, scope in SCOPES.items()}
        config_keys = {name: f"export-config-{name}-fixture-only" for name in config_scopes}
        for index, (name, scope) in enumerate(config_scopes.items(), 2):
            options.extend((f"--security.api-keys[{index}].key={config_keys[name]}",
                            f"--security.api-keys[{index}].app={scope['app']}",
                            f"--security.api-keys[{index}].env={scope['env']}"))
    with serve_flags(run, h2_options=options) as (port, env, java, keys, _):
        if args.with_config_isolation:
            config_run = run / "config-isolation"
            config_state = check_config_isolation(port, config_run, env, java, scopes=config_scopes, keys=config_keys)
            config_caches = {config_run / f"live-{name}" / CACHE_FILE for name in config_scopes}
            cache_bytes = {path: path.read_bytes() for path in config_caches}
        commands = prepare_exports(port, run, java, jar, keys)
        if args.numbered:
            numbered_exports(port, run, env, source, commands)
            return
        check_environment_flags(port, run, env, java, jar, source, commands)
        if args.with_config_isolation:
            assert read_final_state(port, config_scopes) == config_state, "Flag scenario changed configuration data"
            assert {path: path.read_bytes() for path in config_caches} == cache_bytes, "Flag scenario changed export caches"
            print("PASS: configuration and flag isolation used one H2 server; configuration state and caches stayed intact.",
                  flush=True)


if __name__ == "__main__":
    main()
