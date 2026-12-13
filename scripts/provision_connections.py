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
sys.path.insert(0, str(ROOT/'scripts'))
from resource_requests import authority


def atomic_json(path, value):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    with tempfile.NamedTemporaryFile(mode='w', dir=path.parent, delete=False) as stream:
        temporary = Path(stream.name)
        os.chmod(temporary, 0o600)
        json.dump(value, stream)
        stream.flush()
        os.fsync(stream.fileno())
    temporary.replace(path)


def resolve(value, credentials_file):
    """References are allowlisted centrally, never converted into arbitrary file paths."""
    from airflow.secrets.local_filesystem import LocalFilesystemBackend
    conn = value['connection'].copy()
    ref = value['credentials']['secret_ref']
    allowed = authority()['credential_refs'].get(ref)
    if not allowed or allowed['project_id'] != value['request']['project_id']:
        return None
    if any(conn.get(key) != expected for key, expected in allowed.items() if key != 'project_id'):
        return None
    if not Path(credentials_file).is_file():
        return None
    credential = LocalFilesystemBackend(connections_file_path=str(credentials_file)).get_connection(ref)
    if credential is None or not credential.password:
        return None
    if credential.login and credential.login != conn['login']:
        return None
    conn['password'] = credential.password
    conn.pop('conn_id')
    return conn


def test_connection(conn_id, value):
    from importlib.metadata import version

    from airflow.sdk import Connection

    provider = authority()['providers'].get(value['conn_type'])
    if not provider or not provider['package'].startswith('apache-airflow-providers-'):
        return False
    # Provider lookup comes from the installed SDK registry. Never import a
    # dotted name or execute connection test SQL supplied by a consumer.
    version(provider['package'])
    extra=value.get('extra')
    connection=Connection(conn_id=conn_id,**{**value,'extra':json.dumps(extra) if extra is not None else None})
    hook=type(connection.get_hook())
    if hook.__module__+'.'+hook.__qualname__!=provider['hook']:
        return False
    success,_=connection.test_connection()
    return success is True
