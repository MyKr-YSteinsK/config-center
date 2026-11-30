"""Build the tracked Compose stack and verify a numbered write across a volume-preserving rebuild."""
from contextlib import closing
import hashlib
import http.client
import json
import os
from pathlib import Path
import secrets
import socket
import subprocess
import tempfile
from zipfile import ZipFile

from identity_upgrade import get
from write_chain_comparison import KEY, REPLAYED, data_bytes, stored_rows, version_rows
from write_outcome import CONFIGS, ROOT, TRACE, request


SCOPE = ("demo-app", "dev")
NAME = "plan14-receipt"
VALUE = "retained-test-volume"
SERVER = "config-center-server"


class Rehearsal:
    def __init__(self, output):
        self.output = output
        self.source = output / "source"
        self.project = "config-center-plan14-" + secrets.token_hex(5)
        self.volume = self.project + "_mysql-data"
        self.api_key = secrets.token_hex(20)
        with socket.socket() as address:
            address.bind(("127.0.0.1", 0))
            self.port = address.getsockname()[1]
        variables = {
            "MYSQL_DATABASE": "config_center_it", "MYSQL_USER": "plan14_app",
            "MYSQL_PASSWORD": secrets.token_hex(20), "MYSQL_ROOT_PASSWORD": secrets.token_hex(20),
            "CONFIG_CENTER_API_KEY": self.api_key,
            "SERVER_BIND_ADDRESS": "127.0.0.1", "SERVER_PORT": str(self.port),
        }
        self.env_file = output / "compose-test.env"
        self.env_file.write_text("".join(f"{key}={value}\n" for key, value in variables.items()), encoding="ascii")
        self.env = {key: value for key, value in os.environ.items()
                    if key.upper() not in {*variables, "MAVEN_REPOSITORY", "DOCKER_HOST", "DOCKER_CONTEXT"}
                    and not key.upper().startswith("COMPOSE_")}
        context = subprocess.check_output(["docker", "context", "show"], cwd=ROOT, text=True).strip()
        endpoint = subprocess.check_output(
            ["docker", "context", "inspect", context, "--format", '{{(index .Endpoints "docker").Host}}'],
            cwd=ROOT, env=self.env, text=True).strip()
        if not endpoint.startswith(("npipe://", "unix://")):
            raise RuntimeError("Use a local Docker Engine context.")
        self.docker = ["docker", "--context", context]
        self.compose = [*self.docker, "compose", "-p", self.project, "--env-file", str(self.env_file),
                        "-f", str(self.source / "compose.yml")]

    def read(self, args, *command, input=None):
        return subprocess.check_output([*args, *command], cwd=self.source, env=self.env, input=input,
                                       text=True, encoding="utf-8").strip()

    def log(self, name, *command):
        path = self.output / name
        print(f"{self.project}: {' '.join(command)} (log: {path})", flush=True)
        with path.open("wb") as output:
            subprocess.run([*self.compose, *command], cwd=self.source, env=self.env,
                           stdout=output, stderr=subprocess.STDOUT, check=True)

    def preflight(self):
        assert self.read(self.docker, "version", "--format", "{{.Server.Os}}") == "linux"
        label = f"label=com.docker.compose.project={self.project}"
        assert self.volume not in self.read(self.docker, "volume", "ls", "-q").splitlines()
        assert not self.read(self.docker, "ps", "-aq", "--filter", label)
        assert not self.read(self.docker, "network", "ls", "-q", "--filter", label)
        config = json.loads(self.read(self.compose, "config", "--format", "json"))
        assert config["name"] == self.project and set(config["services"]) == {"mysql", SERVER}
        mysql, server = (config["services"][name] for name in ("mysql", SERVER))
        assert not mysql.get("ports") and not server.get("volumes")
        mount, = mysql["volumes"]
        assert (mount["type"], mount["source"], mount["target"]) == ("volume", "mysql-data", "/var/lib/mysql")
        name, = config["volumes"]
        volume = config["volumes"][name]
        assert name == "mysql-data" and volume["name"] == self.volume and not volume.get("external")
        published, = server["ports"]
        assert (published["host_ip"], str(published["published"]), published["target"]) == (
            "127.0.0.1", str(self.port), 8080)
        assert all(not service.get("network_mode") for service in (mysql, server))
        assert Path(server["build"]["context"]).resolve() == self.source.resolve()
        assert server["build"]["dockerfile"] == "config-center-server/Dockerfile"

    def running(self):
        services = {}
        for name in ("mysql", SERVER):
            container = self.read(self.compose, "ps", "-q", name)
            info, = json.loads(self.read(self.docker, "inspect", "--type", "container", container))
            assert info["Config"]["Labels"]["com.docker.compose.project"] == self.project
            assert info["State"]["Health"]["Status"] == "healthy"
            bindings = info["HostConfig"]["PortBindings"]
            if name == "mysql":
                assert not bindings
                data, = info["Mounts"]
                assert (data["Type"], data["Name"], data["Destination"]) == (
                    "volume", self.volume, "/var/lib/mysql")
            else:
                assert bindings == {"8080/tcp": [{"HostIp": "127.0.0.1", "HostPort": str(self.port)}]}
                assert "SPRING_PROFILES_ACTIVE=mysql" in info["Config"]["Env"]
            services[name] = {"container": info["Id"], "image": info["Image"]}
        volume, = json.loads(self.read(self.docker, "volume", "inspect", self.volume))
        assert volume["Labels"]["com.docker.compose.project"] == self.project
        assert request(self.port, "GET", "/actuator/health").body["status"] == "UP"
        services["jar_sha256"] = self.read(self.compose, "exec", "-T", SERVER, "sha256sum", "/app/app.jar").split()[0]
        services["volume"] = {key: volume[key] for key in ("Name", "CreatedAt", "Mountpoint", "Driver")}
        return services

    def select(self, query):
        client = ('export MYSQL_PWD="$MYSQL_PASSWORD"; '
                  'exec mysql --no-defaults --protocol=TCP -h 127.0.0.1 -u "$MYSQL_USER" "$MYSQL_DATABASE" -BNr')
        return [line.split("\t") for line in self.read(
            self.compose, "exec", "-T", "mysql", "sh", "-c", client, input=query + ";\n").splitlines()]

    def post(self, payload, trace, expected):
        with closing(http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)) as conn:
            conn.request("POST", CONFIGS, payload, {"Content-Type": "application/json", "X-API-Key": self.api_key,
                                                     TRACE: trace, KEY: "plan14-original"})
            response = conn.getresponse()
            raw = response.read().decode("utf-8")
        body = json.loads(raw)
        assert (response.status, body["code"], response.getheader(REPLAYED)) == (200, 0, expected)
        assert response.getheader(TRACE) == body["traceId"] == trace
        assert (body["data"]["version"], body["data"]["value"]) == (1, VALUE)
        print(f"{trace}: HTTP 200, v1, replayed={expected}", flush=True)
        return data_bytes(raw)

    def readback(self):
        current = get(self.port, CONFIGS + "/" + NAME, SCOPE).expect()
        history = get(self.port, CONFIGS + "/history", SCOPE, key=NAME).expect()
        assert (current["version"], current["value"]) == (1, VALUE)
        assert [(row["version"], row["value"]) for row in history] == [(1, VALUE)]
        tables = stored_rows(self)
        assert [len(tables[table]) for table in
                ("config_item", "config_item_history", "config_namespace_revision", "write_receipt")] == [1] * 4
        assert tables["config_namespace_revision"][0]["revision"] == "1"
        return {"current": current, "history": history, "tables": tables, "flyway": version_rows(self)}

    def exercise(self):
        self.preflight()
        payload = json.dumps(dict(app=SCOPE[0], env=SCOPE[1], key=NAME, value=VALUE)).encode("utf-8")
        try:
            self.log("up-build.log", "up", "-d", "--build", "--wait", "--wait-timeout", "180")
            first = self.running()
            identity = self.select("SELECT @@server_uuid, VERSION(), DATABASE(), CURRENT_USER()")
            assert identity[0][2:] == ["config_center_it", "plan14_app@%"]
            assert not any(stored_rows(self).values()), "Fresh stack already contains application data"
            assert self.select("SELECT version,success FROM flyway_schema_history ORDER BY installed_rank") == [
                [str(i), "1"] for i in range(1, 6)]
            original = self.post(payload, "plan14-first", "false")
            before = self.readback()
            self.log("initial-server.log", "logs", "--no-color", SERVER)
            assert "Successfully applied 5 migrations" in (self.output / "initial-server.log").read_text(encoding="utf-8")
            self.log("down-first.log", "down")
            self.log("up-rebuild.log", "up", "-d", "--no-build", "--wait", "--wait-timeout", "180")
            second = self.running()
            for service in ("mysql", SERVER):
                assert first[service]["container"] != second[service]["container"]
                assert first[service]["image"] == second[service]["image"]
            assert (first["volume"], first["jar_sha256"]) == (second["volume"], second["jar_sha256"])
            assert self.select("SELECT @@server_uuid, VERSION(), DATABASE(), CURRENT_USER()") == identity
            self.log("rebuilt-server.log", "logs", "--no-color", SERVER)
            assert "No migration necessary" in (self.output / "rebuilt-server.log").read_text(encoding="utf-8")
            assert self.readback() == before, "Readback differed after the volume-preserving rebuild"
            assert self.post(payload, "plan14-replay", "true") == original
            assert self.readback() == before, "Readback differed after replay"
        except BaseException:
            self.log("failure-containers.log", "ps", "-a")
            self.log("failure-services.log", "logs", "--no-color")
            raise
        finally:
            self.log("down-final.log", "down")
        label = f"label=com.docker.compose.project={self.project}"
        assert not self.read(self.docker, "ps", "-aq", "--filter", label)
        assert not self.read(self.docker, "network", "ls", "-q", "--filter", label)
        volume, = json.loads(self.read(self.docker, "volume", "inspect", self.volume))
        assert {key: volume[key] for key in first["volume"]} == first["volume"]
        return {"project": self.project, "host_port": self.port, "initial": first, "rebuilt": second,
                "mysql_identity": identity, "data_sha256": hashlib.sha256(original).hexdigest(),
                "readback": before, "test_volume": "retained", "containers_and_network": "removed"}


def main():
    if not __debug__:
        raise SystemExit("Enable Python assertions for this rehearsal.")
    qa = ROOT / "docs/delete/Config-Plan14"
    qa.mkdir(parents=True, exist_ok=True)
    output = Path(tempfile.mkdtemp(prefix="compose-rebuild-", dir=qa))
    head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
    archive = output / "source.zip"
    # The Linux builder executes the archived shell wrapper even when this host uses CRLF.
    subprocess.run(["git", "-c", "core.autocrlf=false", "-c", "core.eol=lf",
                    "archive", "--format=zip", "-o", str(archive), head], cwd=ROOT, check=True)
    with ZipFile(archive) as source:
        source.extractall(output / "source")
    print(f"Evidence: {output}\nBuild context at {head}", flush=True)
    result = {"source_sha": head, **Rehearsal(output).exercise()}
    (output / "evidence.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"PASS: {result['project']}, v1 and one history entry after replay. Test volume retained.", flush=True)


if __name__ == "__main__":
    main()
