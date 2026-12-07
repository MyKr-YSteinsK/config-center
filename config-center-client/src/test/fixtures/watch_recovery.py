"""Run the built server and Java CLI on loopback with a controlled outage."""
import argparse
from contextlib import ExitStack
import hashlib
import http.client
import json
import os
import re
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

ROOT = Path(__file__).resolve().parents[4]
sys.path.insert(0, str(ROOT / "config-center-server/src/test/fixtures"))
from jar_process import LoggedProcess, resolve_java


JAR = ROOT / "config-center-server/target/config-center-server-1.0.0.jar"
CLIENT_JAR = ROOT / "config-center-client/target/config-center-client-1.0.0.jar"
QUERY = "?app=demo-app&env=dev"
CONFIGS = "/api/configs"
WATCH = CONFIGS + "/watch"
RECOVERY_SECONDS = 6
READ_TIMEOUT_MS = 900
SCENARIOS = ("recover", "restart", "503", "connection", "timeout")


class LocalServer:
    def __init__(self, directory, env, running):
        self.directory = directory
        self.env = env
        self.running = running
        self.java = resolve_java(report=False)
        self.starts = 0
        self.port = None

    def start(self):
        self.starts += 1
        log = self.directory / f"server-{self.starts}.log"
        command = [str(self.java), "-jar", str(JAR), "--spring.config.location=classpath:/",
                   "--spring.profiles.active=local",
                   "--server.address=127.0.0.1", "--server.port=0", "--rate-limit.enabled=false",
                   "--spring.datasource.url=jdbc:h2:mem:watch-smoke;MODE=MySQL;DB_CLOSE_DELAY=-1",
                   "--spring.datasource.driver-class-name=org.h2.Driver", "--spring.datasource.username=sa",
                   "--spring.datasource.password=", "--spring.flyway.enabled=false"]
        child = LoggedProcess(command, log, stage=f"Watch {log.stem}", cwd=self.directory,
                              env=self.env, stop_timeout=15)
        self.port = self.running.enter_context(child.serving(75))

    def stop(self):
        self.port = None
        self.running.close()

    def request(self, method, path, body=None, headers=None):
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=65)
        try:
            connection.request(method, path, body=body, headers=headers or {})
            response = connection.getresponse()
            return response.status, dict(response.getheaders()), response.read()
        finally:
            connection.close()

    def seed_feature(self):
        self.put("/api/features", name="new-checkout", enabled=True, rolloutPercentage=0, allowlist=["u3000"])

    def put(self, path, **fields):
        body = json.dumps(dict(app="demo-app", env="dev", **fields))
        status, _, payload = self.request("POST", path, body,
                                         {"X-API-Key": "kr-dev-key", "Content-Type": "application/json"})
        assert status == 200, (status, payload)
        return json.loads(payload)["data"]["version"]


class FaultProxy(ThreadingHTTPServer):
    """Forward scoped GETs to one local JAR and stage faults after a Watch notification."""
    def __init__(self, backend, scenario):
        super().__init__(("127.0.0.1", 0), ProxyHandler)
        # A restart handler can own a new JVM. Join it before closing the process stack.
        self.daemon_threads = scenario != "restart"
        self.backend = backend
        self.scenario = scenario
        self.origin = f"http://127.0.0.1:{self.server_port}"
        self.started = time.monotonic()
        self.watches = []
        self.config_status = []
        self.update_versions = []
        self.fault_times = []
        self.recovered_at = None
        self.release = threading.Event()

    def log(self, message):
        print(f"{time.monotonic() - self.started:7.3f}s {message}", flush=True)

    def get(self, path, validator):
        route = urlsplit(path).path
        if route == WATCH:
            since = int(parse_qs(urlsplit(path).query)["sinceVersion"][0])
            if len(self.watches) == 1:
                if self.scenario == "restart":
                    self.backend.stop()
                    self.backend.start()
                    self.log("RESTART local H2 with an empty configuration namespace")
                    self.backend.seed_feature()
                else:
                    self.write("recovered")
            elif len(self.watches) == 2 and self.scenario == "restart":
                self.write("after-restart")

            status, headers, body = self.backend.request("GET", path)
            assert status == 200, (status, body)
            data = json.loads(body)["data"]
            self.watches.append((since, data["changed"], data["latestVersion"]))
            self.log(f"WATCH since={since} -> changed={data['changed']} revision={data['latestVersion']}")
            if self.scenario == "connection" and len(self.watches) == 2:
                # Preserve this response, then make subsequent connections to the test port fail.
                self.shutdown()
                self.server_close()
                self.log("CLOSED listener; new connections receive connection refused")
            return status, headers, body

        if route == CONFIGS:
            if len(self.watches) >= 2 and self.scenario in ("recover", "503", "timeout"):
                if self.scenario == "timeout" or self.scenario == "503" or len(self.fault_times) < 3:
                    self.fault_times.append(time.monotonic())
                    if self.scenario == "timeout":
                        self.log("CONFIG GET -> withholding response beyond read timeout")
                        self.release.wait(25)
                        return None
                    self.log("CONFIG GET -> injected 503")
                    return 503, {}, b"temporary read failure"
                if self.recovered_at is None:
                    self.recovered_at = time.monotonic()

            request_headers = {"If-None-Match": validator} if validator else {}
            status, headers, body = self.backend.request("GET", path, headers=request_headers)
            self.config_status.append(status)
            values = [row["value"] for row in json.loads(body)["data"]] if status == 200 else []
            self.log(f"CONFIG GET validator={bool(validator)} -> {status} values={values}")
            return status, headers, body

        if route == "/api/features/evaluate":
            return self.backend.request("GET", path)
        return 404, {}, b"unknown fixture route"

    def write(self, value):
        version = self.backend.put(CONFIGS, key="sample", value=value)
        self.update_versions.append(version)
        self.log(f"WRITE value={value} version={version}")


class ProxyHandler(BaseHTTPRequestHandler):
    def do_GET(self):
        reply = self.server.get(self.path, self.headers.get("If-None-Match"))
        if reply is None:
            return
        status, headers, body = reply
        self.send_response(status)
        for header in ("Content-Type", "ETag", "X-Trace-Id"):
            if header in headers:
                self.send_header(header, headers[header])
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, fmt, *args):
        pass


def run_cli(proxy, directory, env, recovery_seconds):
    cache_dir = directory / "cache"
    cache_dir.mkdir()
    opts = ["--spring.config.location=classpath:/", f"--demo.baseUrl={proxy.origin}",
            "--demo.watch.timeoutSeconds=1", "--spring.main.banner-mode=off"]
    if proxy.scenario == "restart":
        opts += ["--demo.watch.rounds=3", "--demo.watch.readTimeoutMarginMs=75000"]
    elif proxy.scenario != "recover":
        opts += ["--demo.watch.rounds=2", f"--demo.watch.recoveryTimeoutSeconds={recovery_seconds}",
                 "--demo.watch.recoveryRetryIntervalMs=250", f"--demo.http.readTimeoutMs={READ_TIMEOUT_MS}"]
    command = [str(proxy.backend.java), f"-Duser.home={cache_dir}", "-Dfile.encoding=UTF-8",
               "-jar", str(CLIENT_JAR), *opts]
    log = directory / "cli.log"
    with LoggedProcess(command, log, stage=f"Watch CLI {proxy.scenario}", cwd=directory,
                       env=env, stop_timeout=15) as client:
        exit_code = client.wait(210)
    text = log.read_text(encoding="utf-8", errors="replace")
    for line in text.splitlines():
        if line.startswith(("Watch round", "Watch ended", "WARN: Watch recovery", "Using stale", "cacheHit=")):
            print(line)
    cache = json.loads((cache_dir / ".config-center-client-cache-exact-v1.json").read_text(encoding="utf-8"))
    config = json.loads(cache[proxy.origin + CONFIGS + QUERY]["body"])["data"]
    print(f"CLI exit={exit_code}; cached values={[row['value'] for row in config]}; logs={directory}")
    return exit_code, text, config


def verify(proxy, exit_code, text, config, *, recovery_seconds):
    assert proxy.config_status[:2] == [200, 304], proxy.config_status
    assert proxy.watches[0] == (0, True, 3 if proxy.scenario == "restart" else 1), proxy.watches
    assert proxy.watches[1][0] == proxy.watches[0][2], proxy.watches
    summary = None
    if proxy.scenario == "recover":
        assert exit_code == 0 and [row["value"] for row in config] == ["recovered"]
        assert "Evaluating feature..." in text and '"enabled" : true' in text
        assert proxy.update_versions == [2]
        assert proxy.watches[1:3] == [(1, True, 2), (2, False, 2)], proxy.watches
        assert len(proxy.watches) == 5 and proxy.config_status == [200, 304, 200]
        assert len(proxy.fault_times) == 3 and proxy.recovered_at - proxy.fault_times[-1] >= 4.8
        assert "Using stale configuration" in text and "CIRCUIT_OPEN: state=OPEN" in text
        assert "observedRevision=2, confirmedCursor=1, pendingSync=true, source=stale-cache" in text
        (summary,) = (line for line in text.splitlines() if line.startswith("Watch round 2/5 complete:"))
        assert "observedRevision=2, confirmedCursor=2, pendingSync=false" in summary, summary
        print(f"Breaker probe sent {proxy.recovered_at - proxy.fault_times[-1]:.3f}s after the last 503")
    elif proxy.scenario == "restart":
        assert exit_code == 0 and [row["value"] for row in config] == ["after-restart"]
        assert "Evaluating feature..." in text and '"enabled" : true' in text
        assert proxy.watches[1:] == [(3, False, 0), (0, True, 1)], proxy.watches
        assert proxy.config_status == [200, 304, 200, 200] and proxy.update_versions == [1]
        assert "Watch round 2/3 complete: observedRevision=0, confirmedCursor=0, pendingSync=false" in text
        assert "Watch round 3/3 complete: observedRevision=1, confirmedCursor=1, pendingSync=false" in text
    else:
        assert exit_code != 0 and [row["value"] for row in config] == ["old"]
        assert proxy.update_versions == [2] and proxy.watches[1:] == [(1, True, 2)]
        assert proxy.config_status == [200, 304], proxy.config_status
        if recovery_seconds <= 3 and proxy.scenario in ("503", "timeout"):
            assert len(proxy.fault_times) == 3, proxy.fault_times
        (ended,) = (line for line in text.splitlines() if line.startswith("Watch ended:"))
        summary = ended
        match = re.search(r"reason=recovery-budget-exhausted, observedRevision=2, confirmedCursor=1, "
                          r"pendingSync=true, source=stale-cache, recoveryElapsedMs=(\d+)", ended)
        assert match and "Evaluating feature..." not in text
        elapsed = int(match[1])
        assert recovery_seconds * 1000 <= elapsed < recovery_seconds * 1000 + 5000, elapsed
        marker = {"503": "HTTP_503", "timeout": "SocketTimeoutException", "connection": "ConnectException"}
        failure = ended.split(", failure=", 1)[1]
        detail = failure.partition(", lastRequestFailure=")[2] if failure.startswith("CIRCUIT_OPEN:") else failure
        assert marker[proxy.scenario] in detail and "CIRCUIT_OPEN: state=OPEN" in text, ended
        if proxy.scenario == "timeout":
            assert "The request timed out before the full response arrived." in detail, ended
        print(f"{proxy.scenario}: recovery window and in-flight retries ended after {elapsed}ms")

    if summary is not None:
        warnings = [re.sub(r", recoveryElapsedMs=\d+(?=, failure=)", "", line, count=1)
                    for line in text.splitlines() if line.startswith("WARN: Watch recovery pending")]
        assert len(warnings) >= 2 and all(first != second for first, second in zip(warnings, warnings[1:])), warnings
        hidden = re.search(r", suppressedRecoveryWarnings=([1-9]\d*)", summary)
        assert hidden, summary
        print(f"{proxy.scenario}: {len(warnings)} warning lines, {hidden[1]} repeated warnings summarized, "
              f"{len(proxy.fault_times)} failed configuration requests at the proxy")


def exercise(scenario, recovery_seconds):
    qa = ROOT / "docs/delete/Config-Plan04"
    qa.mkdir(parents=True, exist_ok=True)
    directory = Path(tempfile.mkdtemp(prefix=scenario + "-", dir=qa))
    excluded = ("SPRING_", "DEMO_", "SERVER_", "CONFIG_CENTER_", "SECURITY_", "RATE_LIMIT_", "CONFIG_WATCH_",
                "LOGGING_", "MANAGEMENT_", "JDK_JAVA_OPTIONS", "_JAVA_OPTIONS", "JAVA_TOOL_OPTIONS")
    env = {name: value for name, value in os.environ.items() if not name.upper().startswith(excluded)}
    env.update(CONFIG_CENTER_API_KEY="kr-dev-key", JAVA_TOOL_OPTIONS=f'-Djava.io.tmpdir="{directory.as_posix()}"')
    with ExitStack() as running:
        backend = LocalServer(directory, env, running)
        backend.start()
        for _ in range(3 if scenario == "restart" else 1):
            backend.put(CONFIGS, key="sample", value="old")
        backend.seed_feature()
        with FaultProxy(backend, scenario) as proxy:
            worker = threading.Thread(target=proxy.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
            worker.start()
            try:
                verify(proxy, *run_cli(proxy, directory, env, recovery_seconds), recovery_seconds=recovery_seconds)
            finally:
                proxy.release.set()
                proxy.shutdown()
                worker.join()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("scenario", choices=(*SCENARIOS, "all"))
    parser.add_argument("--recovery-seconds", type=int, default=RECOVERY_SECONDS,
                        help="recovery window in seconds for the 503, connection and timeout cases")
    args = parser.parse_args()
    if args.recovery_seconds < 1:
        parser.error("Use a positive recovery window.")
    if not JAR.is_file() or not CLIENT_JAR.is_file():
        parser.error("Build both JARs with the Maven wrapper's clean verify first.")
    for label, archive in (("Server", JAR), ("Client", CLIENT_JAR)):
        with archive.open("rb") as jar:
            print(f"{label} JAR SHA-256 {hashlib.file_digest(jar, 'sha256').hexdigest()}", flush=True)
    for scenario in SCENARIOS if args.scenario == "all" else [args.scenario]:
        print(f"\n=== {scenario} ===", flush=True)
        exercise(scenario, args.recovery_seconds)


if __name__ == "__main__":
    main()
