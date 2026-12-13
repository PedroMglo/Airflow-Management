"""Approved GitHub request -> native LocalFilesystemBackend credential provisioning.

Runs only trusted manager code. A changed request is pending even if an old
Connection exists. Connectivity uses the official PostgresHook SELECT 1 check.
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
    from airflow.providers.postgres.hooks.postgres import PostgresHook
    from airflow.sdk import Connection
    # Public Hook constructor accepts a native Connection; no mutation of globals,
    # test_connection REST toggle, temporary metadata row or arbitrary test SQL.
    connection = Connection(conn_id=conn_id, **{**value, 'extra':json.dumps(value['extra'])})
    success, _message = PostgresHook(connection=connection).test_connection()
    # Provider exception text may reflect DSNs: report state only, never raw messages.
    return success


