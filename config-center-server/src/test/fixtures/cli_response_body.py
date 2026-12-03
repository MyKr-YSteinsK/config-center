"""Check interrupted HTTP response bodies and complete invalid JSON with the packaged CLI."""
import argparse
from dataclasses import dataclass
import hashlib
from http.server import BaseHTTPRequestHandler, HTTPServer
import json
import os
from pathlib import Path
import shutil
import tempfile
import threading
from urllib.parse import urlencode

from jar_process import LoggedProcess, resolve_java
from standalone_cli import CACHE_FILE, CLIENT_JAR, CONFIGS, CONFIG_KEY, FEATURES, ROOT, SCOPE, USER, client_command


LIST = f"{CONFIGS}?{urlencode(SCOPE)}"
EVALUATE = f"{FEATURES}/evaluate?{urlencode({**SCOPE, 'name': 'smoke-feature', 'userId': USER})}"
PARTIAL = b'{"code":0,"data":'
OLD_TAG = '"old"'
NEW_TAG = '"new"'


def payload(data):
    return json.dumps({"code": 0, "data": data}, ensure_ascii=False).encode("utf-8")


def watch_url(since):
    return f"{CONFIGS}/watch?{urlencode({**SCOPE, 'sinceVersion': since, 'timeoutSeconds': 1})}"


OLD = payload([{"key": CONFIG_KEY, "version": 1, "value": "old"}])
NEW = payload([{"key": CONFIG_KEY, "version": 2, "value": "new-新"}])
UNCHANGED = payload({"changed": False, "latestVersion": 4})


@dataclass(frozen=True)
class Reply:
    path: str
    status: int = 200
    body: bytes = b""
    validator: str | None = None
    etag: str | None = None
    cut: str | None = None

    def record(self):
        return self.path, self.validator, self.status, self.cut


@dataclass(frozen=True)
class Case:
    rounds: int
    replies: tuple[Reply, ...]
    exit_code: int
    cached_body: bytes
    log_markers: tuple[str, ...]


WARMUP = (Reply(LIST, body=OLD, etag=OLD_TAG),
          Reply(watch_url(0), body=payload({"changed": True, "latestVersion": 4})),
          Reply(LIST, 304, validator=OLD_TAG, etag=OLD_TAG))
FEATURE = Reply(EVALUATE, body=payload({"name": "smoke-feature", "userId": USER,
                                        "enabled": True, "bucket": -1, "decision": "allowlist"}))
FRESH = Reply(LIST, body=NEW, validator=OLD_TAG, etag=NEW_TAG)
CHANGED = Reply(watch_url(4), body=payload({"changed": True, "latestVersion": 5}))
CUT_LIST = Reply(LIST, body=PARTIAL, validator=OLD_TAG, etag=NEW_TAG, cut="chunked")


def recovered_poll(framing):
    return Case(3, (Reply(watch_url(4), body=PARTIAL, cut=framing),
                    Reply(watch_url(4), body=UNCHANGED), FRESH, Reply(watch_url(4), body=UNCHANGED), FEATURE),
                0, NEW, ("Watch round 2/3 complete: observedRevision=4, confirmedCursor=4, pendingSync=false, source=http-200",
                         "Watch ended: reason=completed, observedRevision=4, confirmedCursor=4"))


CASES = {
    "interrupted-poll": recovered_poll("chunked"),
    "short-content-length": recovered_poll("fixed-length"),
    "invalid-poll": Case(
        2, (Reply(watch_url(4), body=PARTIAL),), 1, OLD,
        ("Watch ended: reason=terminal-error, observedRevision=4, confirmedCursor=4",
         "HTTP_200_PROTOCOL_ERROR: WATCH_INVALID_JSON, traceId=invalid-poll-4, failureStage=watch-poll")),
    "interrupted-refresh": Case(
        2, (CHANGED, *((CUT_LIST,) * 3), FRESH, FEATURE),
        0, NEW, ("WARN: Watch recovery pending (watch refresh): observedRevision=5, "
                 "confirmedCursor=4, pendingSync=true, source=stale-cache",
                 "Network request failed after 3 attempts",
                 "Watch ended: reason=completed, observedRevision=5, confirmedCursor=5")),
    "invalid-refresh": Case(
        2, (CHANGED, Reply(LIST, body=PARTIAL, validator=OLD_TAG, etag=NEW_TAG)), 1, OLD,
        ("Watch ended: reason=terminal-error, observedRevision=5, confirmedCursor=4, pendingSync=true",
         "HTTP_200_PROTOCOL_ERROR: CONFIG_INVALID_JSON, traceId=invalid-refresh-5, failureStage=watch-refresh")),
    "interrupted-429": Case(
        2, (Reply(watch_url(4), 429, body=PARTIAL, cut="chunked"),), 1, OLD,
        ("Watch ended: reason=terminal-error, observedRevision=4, confirmedCursor=4",)),
}


class ScriptedServer(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def do_GET(self):
        number = len(self.server.requests)
        validator = self.headers.get("If-None-Match")
        if number >= len(self.server.replies) or (
                (self.path, validator) != (self.server.replies[number].path, self.server.replies[number].validator)):
            self.server.requests.append((self.path, validator, 400, None))
            self.send_error(400, "Unexpected request in this fixture")
            return
        reply = self.server.replies[number]
        self.server.requests.append(reply.record())
        self.send_response(reply.status)
        self.send_header("Content-Type", "application/json")
        self.send_header("X-Trace-Id", f"{self.server.case}-{number + 1}")
        self.send_header("Connection", "close")
        if reply.etag:
            self.send_header("ETag", reply.etag)
        if reply.cut == "chunked":
            self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()
            self.wfile.write(f"{len(reply.body) + 8:x}\r\n".encode("ascii"))
        else:
            expected_length = len(reply.body) + (8 if reply.cut == "fixed-length" else 0)
            self.send_header("Content-Length", str(expected_length))
            self.end_headers()
        self.wfile.write(reply.body)
        self.wfile.flush()
        self.close_connection = True

    def log_message(self, *_):
        pass


def exercise(run, java, name):
    case = CASES[name]
    home = run / name
    home.mkdir()
    jar = home / CLIENT_JAR.name
    shutil.copyfile(CLIENT_JAR, jar)
    env = {key: value for key, value in os.environ.items() if not key.upper().startswith(
        ("SPRING_", "DEMO_", "JDK_JAVA_OPTIONS", "_JAVA_OPTIONS", "JAVA_TOOL_OPTIONS"))}
    env["JAVA_TOOL_OPTIONS"] = f'-Djava.io.tmpdir="{home.as_posix()}" -Dfile.encoding=UTF-8'
    log = home / "client.log"
    replies = (*WARMUP, *case.replies)
    with HTTPServer(("127.0.0.1", 0), ScriptedServer) as server:
        server.replies, server.requests, server.case = replies, [], name
        worker = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        worker.start()
        try:
            command = [*client_command(java, jar, server.server_port), "--demo.watch.timeoutSeconds=1",
                       f"--demo.watch.rounds={case.rounds}"]
            with LoggedProcess(command, log, stage=name, cwd=home, env=env, stop_timeout=10) as client:
                exit_code = client.wait(35)
        finally:
            server.shutdown()
            worker.join()
    (home / "requests.json").write_text(json.dumps(server.requests, indent=2), encoding="utf-8")
    cache, = json.loads((home / CACHE_FILE).read_bytes()).values()
    cached_value, = json.loads(cache["body"])["data"]
    print(f"{name}: exit={exit_code}, requests={[(s, cut) for _, _, s, cut in server.requests]}, "
          f"cached={cached_value['value']}", flush=True)
    assert exit_code == case.exit_code, log
    assert server.requests == [reply.record() for reply in replies], server.requests
    assert cache["body"].encode("utf-8") == case.cached_body, cache
    assert cache["etag"] == (NEW_TAG if case.cached_body == NEW else OLD_TAG), cache
    output = log.read_text(encoding="utf-8")
    for marker in case.log_markers:
        assert marker in output, (marker, log)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--case", action="append", choices=CASES, help="run selected cases")
    args = parser.parse_args()
    if not __debug__ or not CLIENT_JAR.is_file():
        parser.error("Build the client JAR and run with Python assertions enabled.")
    parent = ROOT / ("target" if os.environ.get("GITHUB_ACTIONS") == "true" else "docs/delete/Config-Plan55")
    parent.mkdir(parents=True, exist_ok=True)
    run = Path(tempfile.mkdtemp(prefix="cli-response-body-", dir=parent))
    print(f"Evidence: {run}", flush=True)
    with CLIENT_JAR.open("rb") as artifact:
        print(f"Client JAR SHA-256: {hashlib.file_digest(artifact, 'sha256').hexdigest()}", flush=True)
    java = resolve_java()
    for name in args.case or CASES:
        exercise(run, java, name)


if __name__ == "__main__":
    main()
