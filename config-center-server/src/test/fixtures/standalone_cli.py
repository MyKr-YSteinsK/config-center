"""Exercise the copied client JAR against an isolated H2 server."""
import json
import os
from pathlib import Path
import re
import shutil
import tempfile

from jar_process import LoggedProcess, resolve_java
from write_outcome import CONFIGS, JAR, ROOT, request


CLIENT_JAR = ROOT / "config-center-client/target/config-center-client-1.0.0.jar"
SCOPE = {"app": "cli-smoke", "env": "dev"}
KEY = "cli-fixture-only"
USER = "smoke-user"


def seed(port):
    headers = {"Content-Type": "application/json", "X-API-Key": KEY}
    request(port, "POST", CONFIGS,
            json.dumps({**SCOPE, "key": "smoke.config", "value": "from-h2"}), headers).expect()
    request(port, "POST", "/api/features",
            json.dumps({**SCOPE, "name": "smoke-feature", "enabled": True,
                        "rolloutPercentage": 0, "allowlist": [USER]}), headers).expect()


def smoke_client(java, isolated_jar, port, run, env):
    home = isolated_jar.parent
    command = [str(java), f"-Duser.home={home}", "-jar", str(isolated_jar),
               "--spring.config.location=classpath:/", f"--demo.baseUrl=http://127.0.0.1:{port}",
               f"--demo.app={SCOPE['app']}", f"--demo.env={SCOPE['env']}",
               "--demo.featureName=smoke-feature", f"--demo.userId={USER}", "--demo.watch.enabled=false"]
    for attempt, source, hits in ((1, "http-200", 0), (2, "etag-304", 1)):
        log = run / f"client-{attempt}.log"
        with LoggedProcess(command, log, stage=f"client run {attempt}", cwd=ROOT.parent,
                           env=env, stop_timeout=10) as child:
            assert child.wait(30) == 0, f"Client exited unsuccessfully. Log: {log}"
        output = log.read_text(encoding="utf-8", errors="replace")
        assert f"source={source}" in output, log
        assert f"cacheHit={hits}, etag304={hits}" in output, log
        assert re.search(r'"value"\s*:\s*"from-h2"', output), log
        assert re.search(r'"enabled"\s*:\s*true', output), log
        assert re.search(r'"bucket"\s*:\s*-1\b', output), log
        assert (home / ".config-center-client-cache-exact-v1.json").is_file(), log
        print(f"Client run {attempt}: {source}, config and allowlisted feature read, exit 0", flush=True)


def main():
    assert JAR.is_file() and CLIENT_JAR.is_file(), "Build both JARs with the Maven Wrapper first."
    target = ROOT / "target"
    target.mkdir(exist_ok=True)
    run = Path(tempfile.mkdtemp(prefix="standalone-cli-", dir=target))
    client_home = run / "client"
    client_home.mkdir()
    isolated_jar = client_home / CLIENT_JAR.name
    shutil.copyfile(CLIENT_JAR, isolated_jar)
    print(f"Logs: {run}", flush=True)
    java = resolve_java()
    excluded = ("SPRING_", "SERVER_", "SECURITY_", "LOGGING_", "MANAGEMENT_", "RATE_LIMIT_",
                "CONFIG_CENTER_", "DEMO_", "JDK_JAVA_OPTIONS", "_JAVA_OPTIONS", "JAVA_TOOL_OPTIONS")
    env = {name: value for name, value in os.environ.items() if not name.upper().startswith(excluded)}
    env["JAVA_TOOL_OPTIONS"] = f'-Djava.io.tmpdir="{run.as_posix()}" -Dfile.encoding=UTF-8'
    command = [str(java), "-jar", str(JAR), "--spring.config.location=classpath:/",
               "--spring.profiles.active=local", "--server.address=127.0.0.1", "--server.port=0",
               "--rate-limit.enabled=false", f"--security.api-keys[0].key={KEY}",
               f"--security.api-keys[0].app={SCOPE['app']}", f"--security.api-keys[0].env={SCOPE['env']}"]
    server = LoggedProcess(command, run / "server.log", stage="standalone CLI H2 server", cwd=run,
                           env=env, stop_timeout=15)
    with server.serving(80) as port:
        seed(port)
        smoke_client(java, isolated_jar, port, run, env)


if __name__ == "__main__":
    main()
