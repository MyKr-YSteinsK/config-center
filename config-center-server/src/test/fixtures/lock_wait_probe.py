"""Build a local diagnostic copy of the executable JAR for Plan19."""
from pathlib import Path
import json
import shutil
import subprocess
from zipfile import ZipFile


LOCK_CLASS = "com/example/configcenter/service/NamespaceRevisionLock"
LOCK_SOURCE = f"config-center-server/src/main/java/{LOCK_CLASS}.java"
CLASSES = "BOOT-INF/classes/"
EVENT = "configcenter.NamespaceLockWait"
RECORDING_NAME = "plan19"


def tool(java, name):
    return java.with_name(name + java.suffix)


def revised_source(source):
    replacements = (
        ("import java.util.Objects;", """import jdk.jfr.Event;
import jdk.jfr.Name;
import jdk.jfr.StackTrace;
import org.slf4j.MDC;

import java.util.Objects;"""),
        ("        ReentrantLock lock = stripes[Math.floorMod(Objects.hash(app, env), stripes.length)];\n"
         "        lock.lock();", """        int stripe = Math.floorMod(Objects.hash(app, env), stripes.length);
        ReentrantLock lock = stripes[stripe];
        long started = System.nanoTime();
        lock.lock();
        long waitNanos = System.nanoTime() - started;"""),
        ("                    lock.unlock();\n"
         "                }", """                    lock.unlock();
                    LockWaitEvent event = new LockWaitEvent();
                    event.traceId = MDC.get("traceId");
                    event.app = app;
                    event.env = env;
                    event.stripe = stripe;
                    event.waitNanos = waitNanos;
                    event.completionStatus = status;
                    event.commit();
                }"""),
    )
    for original, replacement in replacements:
        if source.count(original) != 1:
            raise RuntimeError("Review the lock implementation before reusing this diagnostic probe")
        source = source.replace(original, replacement, 1)
    return source.rstrip().removesuffix("}") + f'''
    @Name("{EVENT}")
    @StackTrace(false)
    static final class LockWaitEvent extends Event {{
        String traceId;
        String app;
        String env;
        int stripe;
        long waitNanos;
        int completionStatus;
    }}
}}
'''


def build_probe(normal_jar, source, directory, java):
    work = directory / "diagnostic"
    dependencies = work / "deps"
    classes = work / "classes"
    dependencies.mkdir(parents=True)
    classes.mkdir()
    diagnostic_source = work / "NamespaceRevisionLock.java"
    diagnostic_source.write_text(revised_source(source), encoding="utf-8")
    with ZipFile(normal_jar) as original:
        for name in original.namelist():
            if name.startswith("BOOT-INF/lib/") and name.endswith(".jar"):
                with original.open(name) as nested, (dependencies / Path(name).name).open("wb") as target:
                    shutil.copyfileobj(nested, target)
        old_class = work / "original.class"
        old_class.write_bytes(original.read(CLASSES + LOCK_CLASS + ".class"))
        subprocess.run([str(tool(java, "javac")), "--release", "17", "-encoding", "UTF-8",
                        "-cp", str(dependencies / "*"), "-d", str(classes), str(diagnostic_source)],
                       check=True, timeout=45)
        probe_classes = {CLASSES + path.relative_to(classes).as_posix(): path.read_bytes()
                         for path in classes.rglob("*.class")}
        replaced = {CLASSES + LOCK_CLASS + suffix + ".class" for suffix in ("", "$1")}
        added = CLASSES + LOCK_CLASS + "$LockWaitEvent.class"
        if set(probe_classes) != replaced | {added} or set(probe_classes) & set(original.namelist()) != replaced:
            raise RuntimeError("Unexpected class set for the lock probe")

        candidate = work / "lock-probe.jar"
        with ZipFile(candidate, "w") as output:
            for member in original.infolist():
                data = probe_classes[member.filename] if member.filename in replaced else original.read(member)
                # Spring Boot nested dependency entries must keep their original storage method.
                output.writestr(member, data)
            output.writestr(added, probe_classes[added])

    for label, class_file in (("ordinary", old_class), ("probe", classes / (LOCK_CLASS + ".class"))):
        bytecode = subprocess.check_output([str(tool(java, "javap")), "-p", "-c", str(class_file)],
                                           text=True, timeout=20)
        (work / f"{label}-lock.javap.txt").write_text(bytecode, encoding="utf-8")
        for expected in ("bipush        64", "java/util/Objects.hash",
                         "java/lang/Math.floorMod", "java/util/concurrent/locks/ReentrantLock.lock"):
            if expected not in bytecode:
                raise RuntimeError(f"{label} build does not have the expected Java lock mapping: {expected}")
    return candidate


def recording_options(directory):
    config = directory / "lock-wait.jfc"
    config.write_text(f'''<?xml version="1.0" encoding="UTF-8"?>
<configuration version="2.0" label="Config-Plan19 lock wait">
    <event name="{EVENT}">
        <setting name="enabled">true</setting>
        <setting name="stackTrace">false</setting>
    </event>
</configuration>
''', encoding="utf-8")
    repository = directory / "jfr-repository"
    repository.mkdir()
    return (f"-XX:FlightRecorderOptions=repository={repository.as_posix()}",
            f"-XX:StartFlightRecording=name={RECORDING_NAME},settings={config.as_posix()},disk=true")


def dump_recording(java, pid, directory):
    recording = directory / "lock-waits.jfr"
    subprocess.run([str(tool(java, "jcmd")), str(pid), "JFR.dump", f"name={RECORDING_NAME}",
                    f"filename={recording.as_posix()}"], check=True, timeout=40)
    raw = directory / "lock-events.json"
    with raw.open("wb") as output:
        subprocess.run([str(tool(java, "jfr")), "print", "--json", "--events", EVENT, str(recording)],
                       stdout=output, check=True, timeout=60)
    return json.loads(raw.read_text(encoding="utf-8"))["recording"]["events"]
