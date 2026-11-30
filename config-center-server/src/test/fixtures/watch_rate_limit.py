"""Exercise Watch dispatch through real loopback HTTP with an isolated H2 JAR."""
import argparse
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
from pathlib import Path
import tempfile
import time

from jar_process import LoggedProcess, resolve_java
from write_outcome import CONFIGS, JAR, ROOT, TRACE, request


APP = "plan12"
ENV = "dev"
API_KEY = "plan12-fixture-key"
WATCH = CONFIGS + "/watch"
METRICS = ("config_center_rate_limit_blocked", "config_center_watch_rejected",
           "config_center_watch_pending", "config_center_watch_namespaces")


def observe(port):
    return tuple(request(port, "GET", "/actuator/metrics/" + name).body["measurements"][0]["value"]
                 for name in METRICS)


def check_metrics(port, expected):
    actual = observe(port)
    assert actual == expected, dict(zip(METRICS, actual))
    print(json.dumps(dict(zip(METRICS, actual))), flush=True)


def await_pending(port, future):
    deadline = time.monotonic() + 5
    while time.monotonic() < deadline:
        assert not future.done(), "Watch completed before its pending slot was observed"
        if observe(port) == (0, 0, 1, 1):
            return
        time.sleep(0.08)
    raise AssertionError("Watch never occupied a pending slot")


def watch(port, trace, timeout):
    return request(port, "GET", f"{WATCH}?app={APP}&env={ENV}&sinceVersion=0&timeoutSeconds={timeout}",
                   headers={TRACE: trace})


def check_response(reply, trace, status, data=None, *, baseline_masked=False):
    print(json.dumps({"status": reply.status, "header_trace": reply.trace, **reply.body}), flush=True)
    assert reply.trace == trace, reply
    assert reply.status == status and reply.body["code"] == (0 if status == 200 else 4290), reply
    assert reply.body["traceId"] == (None if baseline_masked else trace), reply
    assert reply.body["data"] == data, reply


def check_dispatch(log, requests, async_responses):
    lines = [line for line in log.read_text(encoding="utf-8", errors="replace").splitlines()
             if 'GET "/api/configs/watch' in line]
    async_lines = [line for line in lines if '"ASYNC" dispatch' in line]
    assert len(lines) - len(async_lines) == requests and len(async_lines) == async_responses, lines
    for line in lines:
        print(line, flush=True)


def timeout_case(port, log, pool, baseline):
    trace = "plan12-timeout"
    pending = pool.submit(watch, port, trace, 3)
    await_pending(port, pending)
    check_metrics(port, (0, 0, 1, 1))
    reply = pending.result()
    if baseline:
        check_response(reply, trace, 429, baseline_masked=True)
    else:
        check_response(reply, trace, 200, {"changed": False, "latestVersion": 0})
    check_dispatch(log, 1, 1)
    check_metrics(port, (int(baseline), 0, 0, 0))
    # Reusing the same trace header must not affect the verdict for a new request.
    check_response(watch(port, trace, 1), trace, 429)
    check_dispatch(log, 2, 1)
    check_metrics(port, (1 + int(baseline), 0, 0, 0))


def capacity_case(port, log, pool, baseline):
    trace = "plan12-change"
    pending = pool.submit(watch, port, trace, 7)
    await_pending(port, pending)
    capacity_trace = "plan12-full"
    check_response(watch(port, capacity_trace, 1), capacity_trace, 429, baseline_masked=baseline)
    check_metrics(port, (int(baseline), 1, 1, 1))
    assert not pending.done()
    saved = request(port, "POST", CONFIGS,
                    json.dumps(dict(app=APP, env=ENV, key="test-key", value="test-value")),
                    {"X-API-Key": API_KEY, "Content-Type": "application/json"}).expect()
    assert saved["version"] == 1
    reply = pending.result()
    if baseline:
        check_response(reply, trace, 429, baseline_masked=True)
    else:
        check_response(reply, trace, 200, {"changed": True, "latestVersion": 1})
    check_dispatch(log, 2, 2)
    check_metrics(port, (2 * int(baseline), 1, 0, 0))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--jar", type=Path, default=JAR)
    parser.add_argument("--baseline", action="store_true", help="expect redispatch to reach ordinary rate limiting")
    args = parser.parse_args()
    jar = args.jar.resolve()
    if not jar.is_file():
        parser.error("Build the packaged server first.")
    qa = ROOT / "docs/delete/Config-Plan12"
    qa.mkdir(parents=True, exist_ok=True)
    run = Path(tempfile.mkdtemp(prefix="watch-limit-", dir=qa))
    print(f"Evidence: {run}\nJAR SHA-256: {hashlib.sha256(jar.read_bytes()).hexdigest()}", flush=True)
    java = resolve_java()
    excluded = ("SPRING_", "SERVER_", "SECURITY_", "LOGGING_", "MANAGEMENT_", "RATE_LIMIT_",
                "CONFIG_WATCH_", "JDK_JAVA_OPTIONS", "_JAVA_OPTIONS")
    env = {key: value for key, value in os.environ.items() if not key.upper().startswith(excluded)}
    env["JAVA_TOOL_OPTIONS"] = f'-Djava.io.tmpdir="{run.as_posix()}" -Dfile.encoding=UTF-8'
    for case, tokens in ((timeout_case, 1), (capacity_case, 2)):
        log = run / (case.__name__ + ".log")
        command = [str(java), "-jar", str(jar), "--spring.profiles.active=local",
                   "--spring.config.location=classpath:/", "--server.address=127.0.0.1", "--server.port=0",
                   "--spring.datasource.url=jdbc:h2:mem:plan12;MODE=MySQL;DB_CLOSE_DELAY=-1",
                   "--spring.datasource.username=sa", "--spring.datasource.password=", "--spring.flyway.enabled=false",
                   "--rate-limit.enabled=true", f"--rate-limit.capacity={tokens}", "--rate-limit.refill-per-second=0",
                   "--config-watch.max-pending-waiters=1", "--config-watch.max-pending-per-namespace=1",
                   "--logging.level.org.springframework.web.servlet.DispatcherServlet=DEBUG",
                   f"--security.api-keys[0].key={API_KEY}",
                   f"--security.api-keys[0].app={APP}", f"--security.api-keys[0].env={ENV}"]
        child = LoggedProcess(command, log, stage=case.__name__, cwd=ROOT, env=env, stop_timeout=15)
        with child.serving(80) as port, ThreadPoolExecutor(max_workers=1) as pool:
            print(f"{case.__name__}, capacity={tokens}, refill=0, port={port}", flush=True)
            check_metrics(port, (0, 0, 0, 0))
            case(port, log, pool, args.baseline)


if __name__ == "__main__":
    main()
