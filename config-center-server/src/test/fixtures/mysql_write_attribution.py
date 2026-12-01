"""Compare namespace lock contention on private MySQL, with and without a local JFR probe."""
import argparse
from collections import Counter
import hashlib
import json
import math
import os
from pathlib import Path
import platform
import shutil
import subprocess
import tempfile
from urllib.parse import urlsplit

from identity_upgrade import Jars, private_mysql, versions
from lock_wait_probe import LOCK_SOURCE, build_probe, dump_recording, recording_options
from mysql_write_baseline import (
    KEYS, REQUEST_TIMEOUT, SMOKE_WRITES, VALUE_BYTES, WARM_WRITES, WORKERS, WRITES,
    lock_stripe, payload, restore_seed, run_phase, seed_database, trace_id, value_at, write_record,
)
from write_outcome import JAR, ROOT


ORDERS = ("ABC", "BCA", "CAB")
TRACE_PREFIX = "plan19-"
MYSQL_SETTINGS = ("version", "transaction_isolation", "innodb_flush_log_at_trx_commit",
                  "innodb_buffer_pool_size", "innodb_lock_wait_timeout", "max_connections", "log_bin")
ENV_OVERRIDES = ("SPRING_", "SERVER_", "SECURITY_", "LOGGING_", "RATE_LIMIT_", "MANAGEMENT_",
                 "JDK_JAVA_OPTIONS", "_JAVA_OPTIONS")


def groups_and_scopes():
    candidates = [(f"plan19-ns{i:04d}", "bench") for i in range(10_000)]
    anchor = candidates[0]
    collision = [scope for scope in candidates if lock_stripe(scope) == lock_stripe(anchor)][:WORKERS]
    first_by_stripe = {}
    for scope in candidates:
        first_by_stripe.setdefault(lock_stripe(scope), scope)
    spread = list(first_by_stripe.values())[:WORKERS]
    groups = {
        "A": tuple((*anchor, key) for key in KEYS),
        "B": tuple((*scope, key) for scope, key in zip(collision, KEYS, strict=True)),
        "C": tuple((*scope, key) for scope, key in zip(spread, KEYS, strict=True)),
    }
    for group, expected in (("A", (1, 1)), ("B", (WORKERS, 1)), ("C", (WORKERS, WORKERS))):
        targets = groups[group]
        namespaces = {target[:2] for target in targets}
        if (len(namespaces), len({lock_stripe(scope) for scope in namespaces})) != expected:
            raise RuntimeError(f"Wrong namespace/stripe topology for {group}")
    return groups, tuple(sorted({target[:2] for targets in groups.values() for target in targets}))


def tool_env(environment):
    return {key: value for key, value in environment.items() if not key.upper().startswith(ENV_OVERRIDES)}


def build_normal(jars, directory):
    tracked_inputs = (".mvn", "mvnw", "mvnw.cmd", "pom.xml", "config-center-client/pom.xml",
                      "config-center-server/pom.xml", "config-center-server/src/main")
    if subprocess.check_output(["git", "status", "--porcelain", "--untracked-files=all", "--", *tracked_inputs],
                               cwd=ROOT, timeout=15):
        raise RuntimeError("Build the comparison from committed production sources and Maven settings")
    head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True, timeout=15).strip()
    build_tmp = directory / "build-tmp"
    build_tmp.mkdir()
    wrapper = ROOT / ("mvnw.cmd" if os.name == "nt" else "mvnw")
    build_env = {**tool_env(os.environ), "JAVA_HOME": str(jars.java.parent.parent),
                 "JAVA_TOOL_OPTIONS": f'-Djava.io.tmpdir="{build_tmp.as_posix()}" -Dfile.encoding=UTF-8'}
    with (directory / "build.log").open("wb") as log:
        subprocess.run([str(wrapper), "-q", "-B", "-pl", "config-center-server", "-am", "-DskipTests",
                        "clean", "package"], cwd=ROOT, env=build_env, stdout=log, stderr=subprocess.STDOUT,
                       check=True, timeout=300)
    source = subprocess.check_output(["git", "show", f"{head}:{LOCK_SOURCE}"], cwd=ROOT, timeout=15).decode("utf-8")
    if subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True, timeout=15).strip() != head:
        raise RuntimeError("Source HEAD changed while building")
    ordinary = directory / "ordinary.jar"
    shutil.copyfile(JAR, ordinary)
    return head, ordinary, source.replace("\r\n", "\n")


def check_mysql_identity(sql, environment, directory):
    uri = urlsplit(environment["CONFIG_CENTER_DB_URL"].removeprefix("jdbc:"))
    catalog, account, data, port, bind, uuid = sql.select(
        "SELECT DATABASE(),CURRENT_USER(),@@datadir,@@port,@@bind_address,@@server_uuid")[0]
    if ((catalog, account, bind) != ("config_center_it", "it_app@127.0.0.1", "127.0.0.1")
            or int(port) != uri.port or uri.hostname != bind or Path(data).resolve() != (directory / "data").resolve()):
        raise RuntimeError("SQL did not confirm the owned MySQL instance")
    return {"catalog": catalog, "account": account, "port": int(port), "bind": bind, "uuid": uuid,
            **dict(zip(MYSQL_SETTINGS, sql.select(
                "SELECT " + ",".join("@@" + key for key in MYSQL_SETTINGS))[0], strict=True))}


def benchmark(jars, port, sql, output, groups, seed, reset, *, smoke_only):
    def phase(label, group, name, writes, before):
        return run_phase(sql, before, port, jars.keys, output, label, group, name, writes,
                         groups=groups, trace_prefix=TRACE_PREFIX + label)

    for group in groups:
        before = restore_seed(sql, seed, reset)
        phase(f"smoke-{group}", group, "smoke", SMOKE_WRITES, before)
    if smoke_only:
        return
    for number, order in enumerate(ORDERS, 1):
        for group in order:
            label = f"round-{number}-{group}"
            warmed = restore_seed(sql, seed, reset)
            for warm_group in groups:
                warmed = phase(f"{label}-warm-{warm_group}", warm_group, "warm", WARM_WRITES, warmed)
            before = restore_seed(sql, seed, reset)
            phase(label, group, "measure", WRITES, before)


def verify_waits(events, rounds, groups, output):
    synthetic = [event["values"] for event in events
                 if (event["values"]["traceId"] or "").startswith(TRACE_PREFIX)]
    ids = Counter(event["traceId"] for event in synthetic)
    observed = {event["traceId"]: event for event in synthetic}
    expected = {}
    for record in rounds:
        label, group = record["label"], record["group"]
        for worker, (target, samples) in enumerate(zip(groups[group], record["samples"], strict=True)):
            for ordinal, (start, finish, outcome, _) in enumerate(samples, 1):
                if outcome == "ok":
                    trace = trace_id(TRACE_PREFIX + label, worker, ordinal)
                    expected[trace] = (label, target[:2], finish - start)
    errors = {
        "missing": sorted(expected.keys() - observed.keys()),
        "unexpected": sorted(observed.keys() - expected.keys()),
        "duplicates": sorted(trace for trace, count in ids.items() if count != 1),
        "invalid_values": [],
    }
    by_round = {record["label"]: [] for record in rounds}
    for trace in expected.keys() & observed.keys():
        label, scope, http = expected[trace]
        event = observed[trace]
        wait = event["waitNanos"]
        if ((event["app"], event["env"]) != scope or event["stripe"] != lock_stripe(scope)
                or event["completionStatus"] != 0 or not 0 <= wait <= http):
            errors["invalid_values"].append(trace)
        by_round[label].append((wait, http))
    if any(errors.values()):
        write_record(output, {"valid": False, "errors": errors, "expected": len(expected), "recorded": len(synthetic)})
        raise RuntimeError(f"Lock samples did not match the HTTP requests. See {output}")
    for record in rounds:
        label = record["label"]
        pairs = by_round[label]
        waits = sorted(wait for wait, _ in pairs)
        total_http = sum(http for _, http in pairs)
        metrics = {
            "label": label, "phase": record["phase"], "group": record["group"], "valid": True,
            "samples": len(waits), "wait_mean_ms": sum(waits) / len(waits) / 1e6,
            "wait_p50_ms": waits[math.ceil(len(waits) * 0.50) - 1] / 1e6,
            "wait_p95_ms": waits[math.ceil(len(waits) * 0.95) - 1] / 1e6,
            "http_mean_ms": total_http / len(waits) / 1e6, "sum_wait_over_sum_http": sum(waits) / total_http,
        }
        write_record(output, metrics)
        if record["phase"] != "warm":
            print(json.dumps(metrics), flush=True)
    return len(expected)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--smoke-only", action="store_true", help="validate 3 x 24 writes per build before formal rounds")
    args = parser.parse_args()
    for program in ("mysqld", "mysql", "mysqladmin", "mysqldump"):
        if shutil.which(program) is None:
            parser.error(f"Put {program} on PATH.")
    groups, scopes = groups_and_scopes()
    body_sizes = {len(payload(target, value_at("measure", 1)))
                  for targets in groups.values() for target in targets}
    if len(body_sizes) != 1:
        raise RuntimeError("Unequal request payload size")
    qa = ROOT / "docs/delete/Config-Plan19"
    qa.mkdir(parents=True, exist_ok=True)
    directory = Path(tempfile.mkdtemp(prefix="write-attribution-", dir=qa))
    print(f"Artifacts: {directory}", flush=True)
    jars = Jars(JAR, directory, scopes)
    source_head, ordinary, lock_source = build_normal(jars, directory)
    probe = build_probe(ordinary, lock_source, directory, jars.java)
    probe_options = recording_options(directory)
    metadata_path = directory / "run.jsonl"

    with private_mysql(directory / "mysql") as (sql, environment, _):
        environment = tool_env(environment)
        mysql = check_mysql_identity(sql, environment, directory / "mysql")
        java = subprocess.check_output([str(jars.java), "-version"], stderr=subprocess.STDOUT, env=environment,
                                       text=True, errors="replace", timeout=10)
        metadata = {
            "source_head": source_head, "ordinary_jar_sha256": hashlib.sha256(ordinary.read_bytes()).hexdigest(),
            "probe_jar_sha256": hashlib.sha256(probe.read_bytes()).hexdigest(),
            "probe_source_sha256": hashlib.sha256((probe.parent / "NamespaceRevisionLock.java").read_bytes()).hexdigest(),
            "fixture_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
            "os": platform.platform(), "python": platform.python_version(), "java": java.splitlines()[-3:],
            "logical_processors": os.cpu_count(), "mysql": mysql,
            "jdbc_options": urlsplit(environment["CONFIG_CENTER_DB_URL"].removeprefix("jdbc:")).query,
            "rate_limit": False, "order": ORDERS, "workers": WORKERS, "value_bytes": VALUE_BYTES,
            "body_bytes": body_sizes.pop(), "timeout_seconds": REQUEST_TIMEOUT,
            "stripes": {"/".join(scope): lock_stripe(scope) for scope in scopes}, "targets": groups,
            "smoke_only": args.smoke_only,
        }
        write_record(metadata_path, metadata)
        print(json.dumps(metadata), flush=True)
        for name, jar, options in (("ordinary", ordinary, ()), ("probe", probe, probe_options)):
            output = directory / f"{name}-rounds.jsonl"
            with jars.launch(jar, environment, name, ("--spring.config.location=classpath:/",),
                             jvm_options=options) as child:
                port = child.wait_for_port(80)
                write_record(metadata_path, {"build": name, "pid": child.process.pid, "http_port": port})
                if name == "ordinary":
                    flyway = versions(sql)
                    if [(version, success) for version, _, success in flyway] != [(str(i), "1") for i in range(1, 6)]:
                        raise RuntimeError("Expected V1-V5 on the owned database")
                    seed, reset = seed_database(jars, port, sql, scopes=scopes)
                    write_record(metadata_path, {"seed_current": len(seed.current), "seed_history": len(seed.history),
                                                 "seed_scopes": len(seed.revisions), "revision_per_scope": WORKERS,
                                                 "restore_sql_sha256": hashlib.sha256(reset).hexdigest(), "flyway": flyway})
                benchmark(jars, port, sql, output, groups, seed, reset, smoke_only=args.smoke_only)
                if name == "probe":
                    events = dump_recording(jars.java, child.process.pid, directory)
            write_record(metadata_path, {"build": name, "exit_code": child.process.returncode})
            if child.process.poll() is None:
                raise RuntimeError(f"{name} JVM remained running")
        if versions(sql) != flyway or check_mysql_identity(sql, environment, directory / "mysql") != mysql:
            raise RuntimeError("MySQL identity, settings or migration history changed during measurement")
    rounds = [json.loads(line) for line in (directory / "probe-rounds.jsonl").read_text(encoding="utf-8").splitlines()]
    coverage = verify_waits(events, rounds, groups, directory / "wait-summary.jsonl")
    write_record(metadata_path, {"complete": True, "java_events_matched": coverage})
    print(f"Both builds passed SQL readback. Matched {coverage} HTTP writes to Java lock measurements.", flush=True)


if __name__ == "__main__":
    main()
