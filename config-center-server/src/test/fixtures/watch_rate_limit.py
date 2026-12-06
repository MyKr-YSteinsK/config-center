"""Exercise Watch dispatch through real loopback HTTP with an isolated H2 JAR."""
import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from functools import partial
import hashlib
import json
import os
from pathlib import Path
import re
import tempfile
import time

from jar_process import LoggedProcess, resolve_java
from standalone_cli import CLIENT_JAR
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
                   headers={TRACE: trace}, timeout=timeout + 5)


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


def check_cli_rejection(port, log, reason, *, java, run, env):
    home = run / (log.stem + "-home")
    home.mkdir()
    cli_log = run / (log.stem + "-cli.log")
    command = [str(java), f"-Duser.home={home}", "-jar", str(CLIENT_JAR), "--spring.config.location=classpath:/",
               f"--demo.baseUrl=http://127.0.0.1:{port}", f"--demo.app={APP}", f"--demo.env={ENV}",
               "--demo.watch.enabled=true", "--demo.watch.rounds=1", "--demo.watch.timeoutSeconds=1"]
    with LoggedProcess(command, cli_log, stage=f"CLI {reason}", cwd=run, env=env, stop_timeout=10) as child:
        code = child.wait(30)
    output = cli_log.read_text(encoding="utf-8", errors="replace")
    summaries = [line for line in output.splitlines() if line.startswith("Watch ended:")]
    assert code != 0 and len(summaries) == 1 and "Watch recovery pending" not in output, cli_log
    summary = summaries[0]
    assert summary.startswith("Watch ended: reason=terminal-error,"), summary
    assert ", failure=HTTP_429_TOO_MANY_REQUESTS," in summary, summary
    assert summary.endswith(", failureStage=watch-poll"), summary
    hint, = [line for line in output.splitlines() if line.startswith("HTTP 429 while waiting for configuration changes.")]
    assert "Watch waiting slots may be full" in hint and "Use the trace ID above" in hint, hint
    match = re.search(r", traceId=([a-f0-9]{32}),", summary)
    assert match, summary
    matching = [line for line in log.read_text(encoding="utf-8", errors="replace").splitlines()
                if f"traceId={match[1]} " in line and line.endswith(reason)]
    assert len(matching) == 1, (summary, log, matching)
    print(f"{summary}\n{matching[0]}\nCLI exited {code}", flush=True)


def timeout_case(port, log, pool, baseline, cli_check):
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
    if cli_check:
        cli_check(port, log, "Rate limit rejected request")
        check_dispatch(log, 3, 1)
        check_metrics(port, (2, 0, 0, 0))


def capacity_case(port, log, pool, baseline, cli_check):
    trace = "plan12-change"
    pending = pool.submit(watch, port, trace, 30 if cli_check else 7)
    await_pending(port, pending)
    capacity_trace = "plan12-full"
    check_response(watch(port, capacity_trace, 1), capacity_trace, 429, baseline_masked=baseline)
    check_metrics(port, (int(baseline), 1, 1, 1))
    rejections = 1
    if cli_check:
        cli_check(port, log, "Watch waiting limit rejected request")
        rejections += 1
        check_metrics(port, (0, rejections, 1, 1))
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
    check_dispatch(log, 1 + rejections, 1 + rejections)
    check_metrics(port, (2 * int(baseline), rejections, 0, 0))


def server_process(java, jar, run, env, name, tokens, check_cli):
    temp = run / name
    temp.mkdir()
    command = [str(java), "-jar", str(jar), "--spring.profiles.active=local",
               "--spring.config.location=classpath:/", "--server.address=127.0.0.1", "--server.port=0",
               "--spring.datasource.url=jdbc:h2:mem:plan12;MODE=MySQL;DB_CLOSE_DELAY=-1",
               "--spring.datasource.username=sa", "--spring.datasource.password=", "--spring.flyway.enabled=false",
               "--rate-limit.enabled=true", f"--rate-limit.capacity={tokens}", "--rate-limit.refill-per-second=0",
               "--config-watch.max-pending-waiters=1", "--config-watch.max-pending-per-namespace=1",
               "--logging.level.org.springframework.web.servlet.DispatcherServlet=DEBUG",
               f"--security.api-keys[0].key={API_KEY}",
               f"--security.api-keys[0].app={APP}", f"--security.api-keys[0].env={ENV}"]
    if check_cli:
        command.extend(("--logging.level.com.example.configcenter.web.RateLimitInterceptor=DEBUG",
                        "--logging.level.com.example.configcenter.service.ConfigWatchNotifier=DEBUG"))
    server_env = {**env, "JAVA_TOOL_OPTIONS": f'-Djava.io.tmpdir="{temp.as_posix()}" -Dfile.encoding=UTF-8'}
    return LoggedProcess(command, run / f"{name}.log", stage=name, cwd=temp, env=server_env, stop_timeout=15)


def check_case(case, tokens, child, port, *, baseline, cli_check):
    print(f"{case.__name__}, capacity={tokens}, refill=0, port={port}", flush=True)
    with ThreadPoolExecutor(max_workers=1) as pool:
        check_metrics(port, (0, 0, 0, 0))
        case(port, child.log, pool, baseline, cli_check)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--jar", type=Path, default=JAR)
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--baseline", action="store_true", help="expect redispatch to reach ordinary rate limiting")
    mode.add_argument("--check-cli", action="store_true", help="match CLI traces to both server rejection reasons")
    args = parser.parse_args()
    jar = args.jar.resolve()
    if not jar.is_file():
        parser.error("Build the packaged server first.")
    if args.check_cli and not CLIENT_JAR.is_file():
        parser.error("Build the packaged client first.")
    qa = ROOT / ("target" if args.check_cli else "docs/delete/Config-Plan12")
    qa.mkdir(parents=True, exist_ok=True)
    run = Path(tempfile.mkdtemp(prefix="watch-limit-", dir=qa))
    print(f"Evidence: {run}\nJAR SHA-256: {hashlib.sha256(jar.read_bytes()).hexdigest()}", flush=True)
    if args.check_cli:
        print(f"CLI JAR SHA-256: {hashlib.sha256(CLIENT_JAR.read_bytes()).hexdigest()}", flush=True)
    java = resolve_java()
    excluded = ("SPRING_", "SERVER_", "SECURITY_", "LOGGING_", "MANAGEMENT_", "RATE_LIMIT_",
                "CONFIG_WATCH_", "DEMO_", "JDK_JAVA_OPTIONS", "_JAVA_OPTIONS")
    env = {key: value for key, value in os.environ.items() if not key.upper().startswith(excluded)}
    env["JAVA_TOOL_OPTIONS"] = f'-Djava.io.tmpdir="{run.as_posix()}" -Dfile.encoding=UTF-8'
    cli_check = partial(check_cli_rejection, java=java, run=run, env=env) if args.check_cli else None
    capacity_tokens = 3 if args.check_cli else 2
    timeout_server = server_process(java, jar, run, env, "timeout_case", 1, args.check_cli)
    capacity_server = server_process(java, jar, run, env, "capacity_case", capacity_tokens, args.check_cli)
    with ExitStack() as processes:
        timeout_port = processes.enter_context(timeout_server.serving(80))
        processes.enter_context(capacity_server)
        print(f"Started the capacity test JVM PID {capacity_server.process.pid} before the timeout checks.", flush=True)
        check_case(timeout_case, 1, timeout_server, timeout_port, baseline=args.baseline, cli_check=cli_check)
        capacity_port = capacity_server.wait_for_port(80)
        check_case(capacity_case, capacity_tokens, capacity_server, capacity_port,
                   baseline=args.baseline, cli_check=cli_check)


if __name__ == "__main__":
    main()
