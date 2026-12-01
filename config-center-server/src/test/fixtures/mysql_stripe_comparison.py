"""Replay Plan19's fixed names on two ordinary server JARs from the Plan20 review base."""
import argparse
from collections import Counter
from contextlib import ExitStack
import difflib
import hashlib
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import tempfile
from zipfile import ZipFile

from identity_upgrade import Jars, private_mysql, versions
from lock_wait_probe import CLASSES, LOCK_CLASS, LOCK_SOURCE, tool
from mysql_write_attribution import ORDERS, check_mysql_identity, tool_env
from mysql_write_baseline import (
    KEYS, REQUEST_TIMEOUT, SMOKE_WRITES, VALUE_BYTES, WARM_WRITES, WORKERS, WRITES,
    lock_stripe, payload, restore_seed, run_phase, seed_database, value_at, write_record,
)
from write_outcome import JAR, ROOT


SOURCE = "c31fedefaf7e101f5d85331a10ca4a9c863489d0"
GROUPS = {
    group: tuple((f"plan19-ns{suffix:04}", "bench", key) for suffix, key in zip(names, KEYS, strict=True))
    for group, names in {"A": (0,) * WORKERS, "B": (0, 22, 44, 66, 88, 121, 143, 165), "C": range(8)}.items()
}
SCOPES = tuple(sorted({target[:2] for targets in GROUPS.values() for target in targets}))
COUNTS = (64, 256)


def build_pair(directory, java):
    archive = directory / "source.zip"
    subprocess.run(["git", "-c", "core.autocrlf=false", "-c", "core.eol=lf", "archive", "--format=zip",
                    "-o", str(archive), SOURCE], cwd=ROOT, check=True, timeout=30)
    source = directory / "source"
    with ZipFile(archive) as bundle:
        bundle.extractall(source)
    lock_file = source / LOCK_SOURCE
    original = lock_file.read_bytes()
    old = b"private static final int STRIPE_COUNT = 64;"
    new = b"private static final int STRIPE_COUNT = 256;"
    if original.count(old) != 1:
        raise RuntimeError("Expected the Plan19 64-stripe constant")
    candidate = original.replace(old, new)
    delta = difflib.unified_diff(original.decode().splitlines(keepends=True),
                                 candidate.decode().splitlines(keepends=True),
                                 fromfile="a/" + LOCK_SOURCE, tofile="b/" + LOCK_SOURCE)
    (directory / "candidate.diff").write_text("".join(delta), encoding="utf-8")
    tmp = directory / "java-tmp"
    tmp.mkdir()
    env = {**tool_env(os.environ), "JAVA_HOME": str(java.parent.parent),
           "JAVA_TOOL_OPTIONS": f'-Djava.io.tmpdir="{tmp.as_posix()}" -Dfile.encoding=UTF-8'}
    wrapper = source / ("mvnw.cmd" if os.name == "nt" else "mvnw")
    jars = {}
    for count in COUNTS:
        if count == 256:
            lock_file.write_bytes(candidate)
        print(f"Building ordinary {count}-stripe JAR", flush=True)
        with (directory / f"build-{count}.log").open("wb") as log:
            subprocess.run([str(wrapper), "-q", "-B", "-pl", "config-center-server", "-am",
                            "-DskipTests", "clean", "package"], cwd=source, env=env,
                           stdout=log, stderr=subprocess.STDOUT, check=True, timeout=300)
        jars[count] = directory / f"server-{count}.jar"
        shutil.copyfile(source / JAR.relative_to(ROOT), jars[count])

    entry = CLASSES + LOCK_CLASS + ".class"
    with ZipFile(jars[64]) as first, ZipFile(jars[256]) as second:
        names = {name for name in first.namelist() if name.startswith(CLASSES)}
        if (names != {name for name in second.namelist() if name.startswith(CLASSES)}
                or {name for name in names if first.read(name) != second.read(name)} != {entry}):
            raise RuntimeError("Only the ordinary NamespaceRevisionLock class should differ")
    for count, jar in jars.items():
        class_file = directory / f"lock-{count}.class"
        with ZipFile(jar) as package:
            class_file.write_bytes(package.read(entry))
        bytecode = subprocess.check_output([str(tool(java, "javap")), "-p", "-c", "-constants", str(class_file)],
                                           text=True, timeout=20)
        (directory / f"lock-{count}.javap.txt").write_text(bytecode, encoding="utf-8")
        if (f"STRIPE_COUNT = {count};" not in bytecode
                or not re.search(rf"(bipush|sipush)\s+{count}\s+\d+: anewarray", bytecode)
                or not all(symbol in bytecode for symbol in ("java/util/Objects.hash", "java/lang/Math.floorMod",
                                                            "ReentrantLock.lock"))):
            raise RuntimeError(f"Unexpected {count}-stripe bytecode")
    return jars


def check_mapping():
    mapping = {count: {group: [lock_stripe(target[:2], count) for target in targets]
                       for group, targets in GROUPS.items()} for count in COUNTS}
    for count, groups in mapping.items():
        if len(set(groups["A"])) != 1 or len(set(groups["C"])) != WORKERS:
            raise RuntimeError(f"Unexpected {count}-stripe controls")
    if (mapping[64]["B"] != [16] * WORKERS
            or Counter(mapping[256]["B"]) != {144: 3, 16: 2, 80: 2, 208: 1}
            or any(len({target[:2] for target in GROUPS[group]}) != WORKERS for group in ("B", "C"))):
        raise RuntimeError("Unexpected mapping for the fixed Plan19 names")
    return mapping


def benchmark(jars, ports, sql, output, seed, reset, smoke_only):
    def phase(count, label, group, kind, writes, before):
        return run_phase(sql, before, ports[count], jars.keys, output, label, group, kind, writes,
                         groups=GROUPS, trace_prefix="plan20-" + label.replace("-64-", "-064-"))

    for count in COUNTS:
        for group in GROUPS:
            before = restore_seed(sql, seed, reset)
            phase(count, f"smoke-{count}-{group}", group, "smoke", SMOKE_WRITES, before)
    if smoke_only:
        return
    for pair, order in enumerate(ORDERS, 1):
        for count in (COUNTS if pair % 2 else COUNTS[::-1]):
            for group in order:
                label = f"pair-{pair}-{count}-{group}"
                warmed = restore_seed(sql, seed, reset)
                for warm_group in GROUPS:
                    warmed = phase(count, f"{label}-warm-{warm_group}", warm_group, "warm", WARM_WRITES, warmed)
                before = restore_seed(sql, seed, reset)
                phase(count, label, group, "measure", WRITES, before)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--smoke-only", action="store_true", help="only check the six small HTTP/SQL runs")
    args = parser.parse_args()
    for program in ("mysqld", "mysql", "mysqladmin", "mysqldump"):
        if shutil.which(program) is None:
            parser.error(f"Put {program} on PATH.")
    mapping = check_mapping()
    sizes = {len(payload(target, value_at("measure", 1))) for targets in GROUPS.values() for target in targets}
    if len(sizes) != 1:
        raise RuntimeError("Request lengths differ")
    qa = ROOT / "docs/delete/Config-Plan20"
    qa.mkdir(parents=True, exist_ok=True)
    directory = Path(tempfile.mkdtemp(prefix="stripes-", dir=qa))
    print(f"Artifacts: {directory}", flush=True)
    jars = Jars(JAR, directory, SCOPES)
    builds = build_pair(directory, jars.java)
    output = directory / "rounds.jsonl"
    with private_mysql(directory / "mysql") as (sql, environment, _), ExitStack() as stack:
        environment = tool_env(environment)
        mysql = check_mysql_identity(sql, environment, directory / "mysql")
        metadata = {
            "source": SOURCE, "jar_sha256": {count: hashlib.sha256(jar.read_bytes()).hexdigest()
                                           for count, jar in builds.items()},
            "fixture_sha256": hashlib.sha256(Path(__file__).read_bytes()).hexdigest(),
            "mysql": mysql, "java": subprocess.check_output([str(jars.java), "-version"],
                                                             stderr=subprocess.STDOUT, text=True, timeout=15).splitlines()[-3],
            "os": platform.platform(), "python": platform.python_version(), "workers": WORKERS,
            "payload_bytes": sizes.pop(), "value_bytes": VALUE_BYTES, "timeout_seconds": REQUEST_TIMEOUT,
            "targets": GROUPS, "stripes": mapping, "orders": ORDERS, "smoke_only": args.smoke_only,
        }
        write_record(output, metadata)
        ports = {}
        for count, jar in builds.items():
            child = stack.enter_context(jars.launch(jar, environment, f"server-{count}",
                                                    ("--spring.config.location=classpath:/",)))
            ports[count] = child.wait_for_port(80)
            write_record(output, {"stripes_count": count, "pid": child.process.pid, "port": ports[count]})
        flyway = versions(sql)
        if [(version, success) for version, _, success in flyway] != [(str(i), "1") for i in range(1, 6)]:
            raise RuntimeError("Expected V1–V5")
        seed, reset = seed_database(jars, ports[64], sql, scopes=SCOPES)
        write_record(output, {"seed_current": len(seed.current), "seed_history": len(seed.history),
                              "seed_scopes": len(seed.revisions), "per_scope_revision": WORKERS,
                              "flyway": flyway, "seed_sha256": hashlib.sha256(reset).hexdigest()})
        benchmark(jars, ports, sql, output, seed, reset, args.smoke_only)
        if versions(sql) != flyway or check_mysql_identity(sql, environment, directory / "mysql") != mysql:
            raise RuntimeError("MySQL identity, settings or migration history changed")
    write_record(output, {"complete": True})
    print("All scheduled HTTP and SQL checks passed.", flush=True)


if __name__ == "__main__":
    main()
