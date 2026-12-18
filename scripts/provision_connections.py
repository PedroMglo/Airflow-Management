"""Approved GitHub request -> native LocalFilesystemBackend credential provisioning.

Runs only trusted manager code. A changed request is pending even if an old
Connection exists. Connectivity uses the approved provider through the official SDK.
"""

import json
import os
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "scripts"))
from resource_requests import authority

from validation.connections import certificate_only, public_connection


def atomic_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with tempfile.NamedTemporaryFile(mode="w", dir=path.parent, delete=False) as stream:
        temporary = Path(stream.name)
        os.chmod(temporary, 0o600)
        json.dump(value, stream)
        stream.flush()
        os.fsync(stream.fileno())
    temporary.replace(path)


def revoke_backend(contract, output):
    """Withdraw exactly one managed entry. Never change the credential store."""
    connection=public_connection(contract,authority())
    conn_id=connection.pop("conn_id")
    project=contract["request"]["project_id"]
    if not conn_id.startswith(project.replace("-","_")+"_") or conn_id.endswith("_git"):
        raise ValueError("Reserved or unrelated identity")
    output=Path(output)
    if output.is_symlink() or output.parent.is_symlink() or not output.is_file():
        raise ValueError("Invalid native backend")
    values=json.loads(output.read_text())
    if conn_id not in values:
        return
    current=values[conn_id]
    if not isinstance(current,dict) or current|{"password":None} != connection:
        raise ValueError("Backend no longer matches rejected contract")
    del values[conn_id]
    atomic_json(output,values)
    if conn_id in json.loads(output.read_text()):
        raise RuntimeError("Backend withdrawal not confirmed")


def resolve(value, credentials_file):
    """References are allowlisted centrally, never converted into arbitrary file paths."""
    from airflow.secrets.local_filesystem import LocalFilesystemBackend

    policy = authority()
    conn = public_connection(value, policy)
    ref = value["credentials"]["secret_ref"]
    allowed = policy["credential_refs"].get(ref)
    if not allowed or allowed["project_id"] != value["request"]["project_id"]:
        return None
    cert = certificate_only(value, policy)
    if any(
        conn.get(key) != expected
        for key, expected in allowed.items()
        if key not in {"project_id", "authentication"}
    ):
        return None
    if not Path(credentials_file).is_file():
        return None
    credential = LocalFilesystemBackend(
        connections_file_path=str(credentials_file)
    ).get_connection(ref)
    if credential is None or credential.conn_type != conn["conn_type"]:
        return None
    if cert:
        if credential.login != conn["login"] or credential.password is not None:
            return None
    elif not credential.password or (credential.login and credential.login != conn["login"]):
        return None
    conn["password"] = credential.password
    conn.pop("conn_id")
    return conn


class UnsupportedProvider(ValueError):
    """No usable native connection test for this approved runtime."""


def checked_connection(conn_id, value):
    import inspect
    from importlib.metadata import PackageNotFoundError, distribution

    from airflow.sdk import Connection
    from packaging.utils import canonicalize_name

    provider = authority()["providers"].get(value["conn_type"])
    if not provider or not provider["package"].startswith("apache-airflow-providers-"):
        raise UnsupportedProvider("Provider not enabled")
    package = provider["package"]
    try:
        installed = distribution(package)
    except PackageNotFoundError as exc:
        raise UnsupportedProvider("Missing provider") from exc
    # Match the actual SDK hook to its owning distribution and the reviewed
    # Airflow constraints. Never import an object named by a request.
    constraints = (ROOT / "runtime/constraints-3.12.txt").read_text().splitlines()
    if f"{canonicalize_name(package)}=={installed.version}" not in constraints:
        raise UnsupportedProvider("Incompatible provider")
    extra = value.get("extra")
    connection = Connection(
        conn_id=conn_id,
        **{**value, "extra": json.dumps(extra) if extra is not None else None},
    )
    try:
        hook = connection.get_hook()
    except Exception as exc:
        raise UnsupportedProvider("SDK hook unavailable") from exc
    cls = type(hook)
    if cls.__module__ + "." + cls.__qualname__ != provider["hook"]:
        raise UnsupportedProvider("Unexpected hook")
    origin = Path(inspect.getfile(cls)).resolve()
    if not any(
        Path(f.locate()).resolve() == origin
        for f in installed.files or []
        if f.name == origin.name
    ):
        raise UnsupportedProvider("Hook outside approved package")
    if not callable(getattr(hook, "test_connection", None)):
        raise UnsupportedProvider("Hook has no native test")
    return connection


def test_connection(conn_id, value):
    try:
        connection = checked_connection(conn_id, value)
    except UnsupportedProvider:
        return False
    success, _ = connection.test_connection()
    return success is True
