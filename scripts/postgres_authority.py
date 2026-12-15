"""Verify native PostgreSQL CONNECT receipts before admitting an adopted Connection."""

import hashlib
import json
import re
import stat
import subprocess
from datetime import datetime, timedelta

from validation.connections import public_connection


def private_evidence(folder, name, limit):
    path = folder / name
    metadata = path.lstat()
    if not stat.S_ISREG(metadata.st_mode) or metadata.st_mode & 0o077 or metadata.st_size > limit:
        raise ValueError('PostgreSQL evidence must be a bounded private regular file')
    return path


def postgres_connection_lease(item, policy, state):
    """The signed administrative registry opts in per project and environment."""
    requests = policy.get('postgres_authority', {})
    if item['project_id'] not in requests or item['kind'] != 'connection':
        return None
    contract = item['request']
    if contract['connection']['conn_type'] != 'postgres':
        return None
    registration = requests[item['project_id']]
    environment = {'development': 'dev', 'production': 'prd'}.get(item['environment'])
    if not environment or not re.fullmatch(r'[a-z][a-z0-9_]{2,79}', item['id']):
        raise ValueError('Invalid PostgreSQL Connection scope')
    for key in ('issuer_key_sha256', 'system_identifier_sha256'):
        if not re.fullmatch(r'[0-9a-f]{64}', registration[key]):
            raise ValueError('Invalid PostgreSQL certificate or instance fingerprint')
    revision = registration['manager_commit']
    if not re.fullmatch(r'[0-9a-f]{40}', revision):
        raise ValueError('Invalid approved PostgreSQL Manager revision')

    authority_path = state / 'secrets' / 'postgres-authority'
    folder = authority_path / item['project_id']
    if any(path.is_symlink() or path.stat().st_mode & 0o077 for path in (authority_path, folder)):
        raise ValueError('PostgreSQL authority directories must be private')
    key_path = private_evidence(folder, 'issuer.pem', 8192)
    if hashlib.sha256(key_path.read_bytes()).hexdigest() != registration['issuer_key_sha256']:
        raise ValueError('PostgreSQL issuer key differs from the approved fingerprint')
    binding_path = private_evidence(folder, item['id'] + '.binding.json', 65536)
    receipt_path = private_evidence(folder, item['id'] + '.receipt.json', 65536)
    binding = json.loads(binding_path.read_bytes())
    connection = public_connection(contract, policy)
    expected_scope = {'environment': environment, 'system_identifier_sha256': registration['system_identifier_sha256']}
    expected_resource = {'database': connection['schema'], 'role': connection['login'],
                         'credential_ref': contract['credentials']['secret_ref']}
    if (binding.get('project') != registration['project'] or binding.get('instance') != registration['instance']
            or binding.get('scope') != expected_scope or binding.get('resource') != expected_resource):
        raise ValueError('PostgreSQL evidence does not match the authorized Airflow Connection')

    tools = state / 'tools' / 'postgres-authority'
    checkout = tools / 'checkout'
    git = ['git', '-C', str(checkout)]
    if (subprocess.check_output([*git, 'rev-parse', 'HEAD'], text=True, timeout=10).strip() != revision
            or subprocess.check_output([*git, 'status', '--porcelain', '--untracked-files=all'], timeout=10)):
        raise ValueError('PostgreSQL verifier must be at the approved clean revision')
    command = [str(tools / 'bin' / 'python'), str(checkout / 'postgresctl'), 'admin', 'verify-receipt',
               str(receipt_path), str(binding_path), str(key_path), revision, '--environment', environment]
    result = subprocess.run(command, cwd=checkout, capture_output=True, check=True, timeout=25)
    proof = json.loads(result.stdout)
    # The verifier rejects receipts older than two hours. Keep the same upper
    # bound at task admission and preserve any earlier expiry in the receipt.
    deadline = datetime.fromisoformat(proof['verified_at']) + timedelta(hours=2)
    if proof.get('expires_at'):
        deadline = min(deadline, datetime.fromisoformat(proof['expires_at']))
    return deadline.isoformat()
