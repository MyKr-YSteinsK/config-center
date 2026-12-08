"""Run a plain Java consumer of the thin JAR against the real, isolated H2 server."""
import argparse
import hashlib
import os
from pathlib import Path
import subprocess
import tempfile

from identity_upgrade import wait_until
from jar_process import LoggedProcess, resolve_java
from standalone_cli import CONFIGS, FEATURES, local_h2_process, post_scoped
from write_outcome import JAR, ROOT


CONSUMER = ROOT / "config-center-consumer"
CLIENT_JAR = CONSUMER / "target/config-center-consumer-1.0.0.jar"
EXAMPLE = CONSUMER / "src/test/fixtures/ConsumerSmoke.java"
APP, PRIMARY_ENV, SECONDARY_ENV = "配置 +%", "dev & blue ", "dev & blue"
FLAG, USER = "导出 +%", "试用+1 &中文"
EARLY_MARKER = "FIRST_READ_CONFIRMED"


def write_seed(port, environment, value, enabled, key):
    scope = {"app": APP, "env": environment}
    saved = post_scoped(port, CONFIGS, scope=scope, api_key=key, key="batch.limit", value=value).expect()
    assert saved["version"] == 1 and saved["value"] == value, saved
    post_scoped(port, FEATURES, scope=scope, api_key=key, name=FLAG, enabled=enabled,
                rolloutPercentage=0, allowlist=[USER]).expect()


def run(output):
    jackson = sorted((CONSUMER / "target/dependency").glob("jackson-*.jar"))
    if not CLIENT_JAR.is_file() or len(jackson) != 3:
        raise RuntimeError("Build the consumer JAR and copy its runtime dependencies first. See INTEGRATION.md.")
    classpath = os.pathsep.join(map(str, [CLIENT_JAR, *jackson]))
    java = resolve_java()
    output.mkdir(parents=True, exist_ok=True)
    result = output / "consumer.log"
    key = "consumer-fixture-only"
    options = [f"--security.api-keys[{index}].{field}={value}"
               for index, environment in enumerate((PRIMARY_ENV, SECONDARY_ENV), 1)
               for field, value in (("key", key + str(index)), ("app", APP), ("env", environment))]
    server, env = local_h2_process(java, output, *options)
    with server.serving(80) as port:
        write_seed(port, PRIMARY_ENV, "10", True, key + "1")
        write_seed(port, SECONDARY_ENV, "99", False, key + "2")
        command = [str(java), "--class-path", classpath, str(EXAMPLE), f"http://127.0.0.1:{port}",
                   APP, PRIMARY_ENV, SECONDARY_ENV, FLAG, USER]
        with LoggedProcess(command, result, stage="thin consumer JAR", cwd=output, env=env,
                           stop_timeout=10, stdin=subprocess.PIPE) as consumer:
            def initial_read_confirmed():
                if consumer.process.poll() is not None:
                    raise RuntimeError(f"Consumer exited before its initial read. Log: {result}")
                return EARLY_MARKER in result.read_text(encoding="utf-8")

            wait_until(initial_read_confirmed, 30, "consumer initial read")
            saved = post_scoped(port, CONFIGS, scope={"app": APP, "env": PRIMARY_ENV}, api_key=key + "1",
                                key="batch.limit", value="20", expectedVersion=1).expect()
            assert saved["version"] == 2 and saved["value"] == "20", saved
            consumer.process.stdin.write(b"\n")
            consumer.process.stdin.close()
            assert consumer.wait(20) == 0, f"Consumer failed. Log: {result}"
    print(result.read_text(encoding="utf-8").strip())
    for label, jar in (("Server", JAR), ("Consumer", CLIENT_JAR)):
        with jar.open("rb") as artifact:
            print(f"{label} JAR SHA-256: {hashlib.file_digest(artifact, 'sha256').hexdigest()}")
    print(f"Evidence: {output}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path)
    options = parser.parse_args()
    if options.output:
        output = (ROOT / options.output).resolve()
    else:
        target = ROOT / "target"
        target.mkdir(exist_ok=True)
        output = Path(tempfile.mkdtemp(prefix="consumer-smoke-", dir=target))
    run(output)


if __name__ == "__main__":
    main()
