"""Opt-in disposable TLS acceptance for two official Airflow providers.

Run only in the isolated fixture documented in CONNECTION-REQUEST-CONTRACT.
No external destinations, email delivery, real identities or service grants.
"""

import base64
import contextlib
import json
import os
import secrets
import shutil
import socketserver
import ssl
import subprocess
import sys
import tempfile
import threading
from importlib.metadata import version
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BACKEND = Path("/run/airflow-connections/connections.json")
PASSWORD = secrets.token_urlsafe(24)


class NoDelivery(socketserver.StreamRequestHandler):
    def handle(self):
        self.wfile.write(b"220 localhost fixture\r\n")
        authenticated = False
        for line in self.rfile:
            command = line.strip().split(b" ", 1)[0].upper()
            if command == b"EHLO":
                answer = b"250-localhost\r\n250 AUTH PLAIN"
            elif (
                command == b"AUTH"
                and line.strip()
                == b"AUTH PLAIN " + base64.b64encode(b"\0fixture\0" + PASSWORD.encode())
            ):
                authenticated = True
                answer = b"235 authenticated"
            elif command == b"NOOP" and authenticated:
                self.server.noops += 1
                answer = b"250 OK"
            else:
                answer = b"550 denied"
            self.wfile.write(answer + b"\r\n")


def run(*args, **kw):
    return subprocess.run(args, capture_output=True, check=True, timeout=60, **kw)


@contextlib.contextmanager
def endpoints(temp):
    key, cert = temp / "tls.key", temp / "tls.crt"
    run(
        "openssl",
        "req",
        "-new",
        "-x509",
        "-newkey",
        "rsa:2048",
        "-nodes",
        "-days",
        "1",
        "-subj",
        "/CN=localhost",
        "-addext",
        "subjectAltName=IP:127.0.0.1",
        "-keyout",
        key,
        "-out",
        cert,
    )
    key.chmod(0o600)
    os.environ["SSL_CERT_FILE"] = str(cert)
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert, key)
    with socketserver.TCPServer(("127.0.0.1", 0), NoDelivery) as smtp:
        smtp.socket = context.wrap_socket(smtp.socket, server_side=True)
        smtp.noops = 0
        thread = threading.Thread(target=smtp.serve_forever, daemon=True)
        thread.start()
        data = temp / "pg"
        run(
            "initdb",
            "-D",
            data,
            "-U",
            "admin",
            "--auth-local=trust",
            "--auth-host=scram-sha-256",
            "--no-sync",
        )
        options = f"-k {temp} -h 127.0.0.1 -c ssl=on -c ssl_cert_file={cert} -c ssl_key_file={key}"
        run("pg_ctl", "-D", data, "-l", temp / "pg.log", "-o", options, "-w", "start")
        try:
            run(
                "psql",
                "-X",
                "-v",
                "ON_ERROR_STOP=1",
                "-h",
                temp,
                "-U",
                "admin",
                "postgres",
                input=(
                    f"CREATE ROLE fixture LOGIN PASSWORD '{PASSWORD}'; REVOKE CREATE ON SCHEMA public FROM PUBLIC;"
                ).encode(),
            )
            yield smtp
        finally:
            run("pg_ctl", "-D", data, "-m", "fast", "-w", "stop")
            smtp.shutdown()
            thread.join(3)


def fixture_policy(temp):
    for folder in ("scripts", "validation"):
        (temp / folder).mkdir()
        for path in (ROOT / folder).glob("*.py"):
            shutil.copyfile(path, temp / folder / path.name)
    shutil.copytree(ROOT / "contracts", temp / "contracts")
    (temp / "runtime").mkdir()
    shutil.copyfile(
        ROOT / "runtime/constraints-3.12.txt", temp / "runtime/constraints-3.12.txt"
    )
    (temp / "policies").mkdir()
    shutil.copyfile(ROOT/"policies/environments.json",temp/"policies/environments.json")
    extra = {
        "disable_tls": True,
        "disable_ssl": False,
        "ssl_context": "default",
        "timeout": 3,
        "retry_limit": 0,
    }
    schema = {
        "type": "object",
        "properties": {
            "connection": {
                "properties": {
                    "conn_type": {"const": "smtp"},
                    "host": {"const": "127.0.0.1"},
                    "extra": {"const": extra},
                }
            }
        },
    }
    (temp / "contracts/v1/providers/smtp.schema.json").write_text(json.dumps(schema))
    providers = {
        name: {
            "package": "apache-airflow-providers-" + name,
            "hook": f"airflow.providers.{name}.hooks.{name}.{name.title()}Hook",
        }
        for name in ("postgres", "smtp")
    }
    return {"providers": providers, "credential_refs": {}}, extra


def exercise(temp, smtp):
    policy, smtp_extra = fixture_policy(temp)
    credentials = temp / "credentials.json"
    vault = {}
    entry = (
        "from native_connection import main; "
        f"main(credentials_file={str(credentials)!r},output_file={str(BACKEND)!r})"
    )
    env = os.environ | {
        "AIRFLOW__SECRETS__BACKEND": "airflow.secrets.local_filesystem.LocalFilesystemBackend",
        "AIRFLOW__SECRETS__BACKEND_KWARGS": json.dumps(
            {"connections_file_path": str(BACKEND)}
        ),
        "PYTHONPATH": os.pathsep.join(
            [str(temp), str(temp / "scripts"), os.environ.get("PYTHONPATH", "")]
        ),
    }

    def invoke(action, contract):
        result = run(
            sys.executable,
            "-c",
            entry,
            cwd=temp,
            env=env,
            input=json.dumps({"action": action, "contract": contract}).encode(),
        )
        assert PASSWORD.encode() not in result.stdout + result.stderr
        return json.loads(result.stdout.rstrip().splitlines()[-1])["status"]

    for provider, port, extra in [
        (
            "postgres",
            5432,
            {
                "sslmode": "verify-full",
                "sslrootcert": "/run/project-secrets/fixture.crt",
                "connect_timeout": 2,
            },
        ),
        ("smtp", smtp.server_address[1], smtp_extra),
    ]:
        name = "example_" + provider
        ref = name + "_ref"
        fields = {
            "conn_id": name,
            "conn_type": provider,
            "host": "127.0.0.1",
            "port": port,
            "schema": "postgres" if provider == "postgres" else None,
            "login": "fixture",
        }
        policy["credential_refs"][ref] = {"project_id": "example", **fields}
        (temp / "policies/resource-authority.json").write_text(json.dumps(policy))
        contract = {
            "contract_version": 1,
            "connection": fields
            | {"password": None, "extra": extra, "description": "Disposable fixture"},
            "credentials": {"secret_ref": ref},
            "request": {
                "project_id": "example",
                "required_by": ["example.fixture.check"],
                "justification": "Ensaio isolado de autorização e conectividade sem mensagens",
            },
        }
        assert invoke("grant", contract) == "PENDING_CREDENTIALS"
        vault[ref] = {"conn_type": provider, "login": "fixture", "password": PASSWORD}
        credentials.write_text(json.dumps(vault))
        assert invoke("grant", contract) == "VERIFIED"
        assert invoke("verify", contract) == "VERIFIED"
        original = BACKEND.read_bytes()
        manifest = temp / "policies/resource-authority.json"
        provider_entry = policy["providers"][provider]
        package = provider_entry["package"]
        provider_entry["package"] = "apache-airflow-providers-missing-fixture"
        manifest.write_text(json.dumps(policy))
        assert invoke("grant", contract) == "PENDING_PROVIDER"
        provider_entry["package"] = package
        manifest.write_text(json.dumps(policy))
        constraints = temp / "runtime/constraints-3.12.txt"
        pinned = constraints.read_text()
        constraints.write_text(
            pinned.replace(f"{package}=={version(package)}", f"{package}==0")
        )
        assert invoke("grant", contract) == "PENDING_PROVIDER"
        constraints.write_text(pinned)
        vault[ref]["conn_type"] = "smtp" if provider == "postgres" else "postgres"
        credentials.write_text(json.dumps(vault))
        assert invoke("grant", contract) == "PENDING_CREDENTIALS"
        vault[ref]["conn_type"] = provider
        vault[ref]["password"] = secrets.token_urlsafe(24)
        credentials.write_text(json.dumps(vault))
        assert invoke("grant", contract) == "PENDING_CONNECTIVITY"
        assert BACKEND.read_bytes() == original
        assert invoke("revoke", contract) == "REVOKED"
        assert invoke("verify", contract) == "PENDING_WORKER_BACKEND"
        print(
            provider,
            version("apache-airflow-providers-" + provider),
            "grant, readback, absent/incompatible provider, wrong type/password, preservation and revoke passed",
            flush=True,
        )
    assert smtp.noops == 2


if __name__ == "__main__":
    if (
        os.getenv("DISPOSABLE_PROVIDER_FIXTURE") != "true"
        or not __debug__
        or set(os.listdir("/sys/class/net")) != {"lo"}
        or BACKEND.exists()
        or BACKEND.is_symlink()
    ):
        raise SystemExit("Require empty disposable backend and loopback only")
    os.umask(0o077)
    with BACKEND.open("x") as stream:
        stream.write("{}")
    with tempfile.TemporaryDirectory() as work:
        temp = Path(work)
        with endpoints(temp) as smtp:
            cert = Path("/run/project-secrets/fixture.crt")
            with cert.open("xb") as f:
                f.write((temp / "tls.crt").read_bytes())
            exercise(temp, smtp)
