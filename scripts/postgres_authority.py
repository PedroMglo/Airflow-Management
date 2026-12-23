"""Verify native PostgreSQL CONNECT receipts before admitting an adopted Connection."""

import hashlib
import json
import re
import stat
import subprocess
from dataclasses import dataclass
from datetime import datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory

from resource_requests import gh, pages

from validation.connections import POSTGRES_CLIENT_CERTIFICATE, public_connection

PUBLIC_MANAGER = 'PedroMglo/PostgresSQL-Manager'
PRIVATE_AUTHORITIES = {
    'dev': 'PedroMglo/postgresql-dev-authority',
    'prd': 'PedroMglo/postgresql-prd-authority',
}
STANDARD_AUTHORITIES = {name.lower() for name in (PUBLIC_MANAGER, *PRIVATE_AUTHORITIES.values())}
REPOSITORY_NAME = re.compile(r'[A-Za-z0-9](?:[A-Za-z0-9-]{0,37}[A-Za-z0-9])?/[A-Za-z0-9_.-]{1,100}')


@dataclass(frozen=True)
class ConnectionVerification:
    verified_until: str | None


def private_evidence(folder, name, limit):
    path = folder / name
    metadata = path.lstat()
    if not stat.S_ISREG(metadata.st_mode) or metadata.st_mode & 0o077 or metadata.st_size > limit:
        raise ValueError('PostgreSQL evidence must be a bounded private regular file')
    return path


def native_receipt(folder, connection_id, binding, repository=PUBLIC_MANAGER, *, repository_id=None):
    """Use the authority's current machine report, including withdrawals and drift."""
    issue = private_evidence(folder, connection_id + '.issue', 24).read_text().strip()
    if repository_id is not None:
        token_name = f'repository-{repository_id}.github-read-token'
    else:
        token_name = ('github-read-token' if repository == PUBLIC_MANAGER
                      else repository.split('/')[1] + '.github-read-token')
    token = private_evidence(folder.parent, token_name, 4096).read_text().strip()
    digest = binding['request_sha256']
    if not re.fullmatch(r'[1-9][0-9]{0,14}', issue) or not re.fullmatch(r'[0-9a-f]{64}', digest) or not token:
        raise ValueError('Invalid PostgreSQL issue or reader registration')
    marker = f'<!-- postgres-status:v1 {digest} -->'

    def api(method, endpoint):
        return gh(method, endpoint, token=token)

    if repository_id is not None:
        metadata = api('GET', f'repos/{repository}')
        if (not isinstance(metadata, dict) or metadata.get('id') != repository_id
                or metadata.get('visibility') != 'private'
                or str(metadata.get('full_name', '')).lower() != repository.lower()):
            raise ValueError('The registered PostgreSQL authority identity or visibility differs')

    issue_path = f'repos/{repository}/issues/{issue}'
    if repository != PUBLIC_MANAGER:
        ticket = api('GET', issue_path)
        first_line = (ticket.get('body') or '').partition('\n')[0]
        labels = {label['name'] for label in ticket['labels']}
        canonical = rf'<!-- postgres-request:v1 {digest} [0-9a-f]{{40}} -->'
        if (ticket.get('state') != 'closed' or ticket.get('state_reason') != 'completed'
                or ticket['user']['login'] != 'github-actions[bot]' or 'pg-state:VERIFIED' not in labels
                or 'pull_request' in ticket or not re.fullmatch(canonical, first_line)):
            raise ValueError('The private PostgreSQL authority has no verified canonical issue')

    reports = [comment['body'] for comment in pages(
        issue_path + '/comments', api=api
    ) if comment['user']['login'] == 'github-actions[bot]' and comment['body'].splitlines()[:1] == [marker]]
    if len(reports) != 1 or len(reports[0].encode()) > 65536:
        raise ValueError('The PostgreSQL authority has no unique current receipt')
    match = re.fullmatch(
        re.escape(marker) + r'\nEstado `VERIFIED` · PRE `PASS` · POST `PASS`\.\n\n'
        r'SHA-256 do recibo `([a-f0-9]{64})`\n\n```json\n(.*?)\n```', reports[0], re.DOTALL
    )
    if not match:
        raise ValueError('The PostgreSQL authority has withdrawn or not yet verified the receipt')
    envelope = json.loads(match[2])
    if envelope.get('payload', {}).get('issue') != int(issue):
        raise ValueError('PostgreSQL receipt belongs to a different canonical issue')
    # The upstream verifier checks this fingerprint against the signed envelope.
    return binding | {'receipt_sha256': match[1]}, match[2]


def postgres_connection_verification(item, policy, state):
    """The registry opts in per project or exact Connection, within one environment."""
    requests = policy.get('postgres_authority', {})
    if item['project_id'] not in requests or item['kind'] != 'connection':
        if item.get('bindings', {}).get('authentication') == POSTGRES_CLIENT_CERTIFICATE:
            raise ValueError('PostgreSQL certificate authentication requires an authority verification')
        return None
    contract = item['request']
    if contract['connection']['conn_type'] != 'postgres':
        return None
    registration = requests[item['project_id']]
    environment = {'development': 'dev', 'production': 'prd'}.get(item['environment'])
    if not environment or not re.fullmatch(r'[a-z][a-z0-9_]{2,79}', item['id']):
        raise ValueError('Invalid PostgreSQL Connection scope')
    key_name = 'issuer.pem'
    if not isinstance(registration, dict):
        raise TypeError('Invalid PostgreSQL authority registration')
    connection_scoped = 'connections' in registration
    if connection_scoped:
        if set(registration) != {'connections'} or not isinstance(registration['connections'], dict):
            raise ValueError('Invalid connection-scoped PostgreSQL authority registration')
        registration = registration['connections'].get(item['id'])
        if not isinstance(registration, dict) or not registration or 'connections' in registration:
            raise ValueError('PostgreSQL Connection requires its own authority registration')
        key_name = item['id'] + '.issuer.pem'
    for key in ('issuer_key_sha256', 'system_identifier_sha256'):
        if not re.fullmatch(r'[0-9a-f]{64}', registration[key]):
            raise ValueError('Invalid PostgreSQL certificate or instance fingerprint')
    source = registration.get('receipt_source', 'file')
    repository = registration.get('receipt_repository', PUBLIC_MANAGER)
    repository_id = registration.get('private_authority_repository_id')
    if 'private_authority_repository_id' in registration:
        if (not connection_scoped or source != 'github' or type(repository_id) is not int or repository_id <= 0
                or not isinstance(repository, str) or not REPOSITORY_NAME.fullmatch(repository)
                or repository.rsplit('/', 1)[1] in ('.', '..') or repository.lower() in STANDARD_AUTHORITIES):
            raise ValueError('Invalid Connection registration for a separate private PostgreSQL authority')
    elif repository != PUBLIC_MANAGER and (repository != PRIVATE_AUTHORITIES[environment] or source != 'github'):
        raise ValueError('Invalid PostgreSQL authority repository for this environment')
    receipt_mode = registration.get('receipt_mode', 'recent')
    if receipt_mode == 'current_authority':
        if source != 'github' or repository == PUBLIC_MANAGER:
            raise ValueError('Durable PostgreSQL verification requires a current private authority report')
        verification_command = 'verify-connect-receipt'
    elif receipt_mode == 'recent':
        verification_command = 'verify-receipt'
    else:
        raise ValueError('Invalid PostgreSQL receipt mode')
    verifier_commit = registration.get('manager_commit', '')
    receipt_commit = registration.get('receipt_commit', verifier_commit if repository == PUBLIC_MANAGER else '')
    if any(not isinstance(sha, str) or not re.fullmatch(r'[0-9a-f]{40}', sha)
           for sha in (verifier_commit, receipt_commit)):
        raise ValueError('Invalid approved PostgreSQL verifier or receipt revision')

    authority_path = state / 'secrets' / 'postgres-authority'
    folder = authority_path / item['project_id']
    if any(path.is_symlink() or path.stat().st_mode & 0o077 for path in (authority_path, folder)):
        raise ValueError('PostgreSQL authority directories must be private')
    key_path = private_evidence(folder, key_name, 8192)
    if hashlib.sha256(key_path.read_bytes()).hexdigest() != registration['issuer_key_sha256']:
        raise ValueError('PostgreSQL issuer key differs from the approved fingerprint')
    binding_path = private_evidence(folder, item['id'] + '.binding.json', 65536)
    binding = json.loads(binding_path.read_bytes())
    connection = public_connection(contract, policy)
    expected_scope = {'environment': environment, 'system_identifier_sha256': registration['system_identifier_sha256']}
    expected_resource = {'database': connection['schema'], 'role': connection['login'],
                         'credential_ref': contract['credentials']['secret_ref']}
    if (binding.get('project') != registration['project'] or binding.get('instance') != registration['instance']
            or binding.get('scope') != expected_scope or binding.get('resource') != expected_resource):
        raise ValueError('PostgreSQL evidence does not match the authorized Airflow Connection')

    tools = state / 'tools' / 'postgres-authority'
    # Stage a reviewed verifier alongside the active one before changing the
    # policy. Rollback can select its previous pin without changing the host.
    pinned_checkout = tools / 'checkouts' / verifier_commit
    if pinned_checkout.parent.is_symlink() or pinned_checkout.is_symlink():
        raise ValueError('PostgreSQL verifier checkout must not be a symbolic link')
    checkout = pinned_checkout if pinned_checkout.exists() else tools / 'checkout'
    git = ['git', '-C', str(checkout)]
    status = ['status', '--porcelain', '--untracked-files=all']
    if repository != PUBLIC_MANAGER:
        status.append('--ignored')
    if (subprocess.check_output([*git, 'rev-parse', 'HEAD'], text=True, timeout=10).strip() != verifier_commit
            or subprocess.check_output([*git, *status], timeout=10)):
        raise ValueError('PostgreSQL verifier must be at the approved clean revision')

    def verify(receipt_path, binding_path):
        command = [str(tools / 'bin' / 'python'), '-IB', str(checkout / 'postgresctl'), 'admin', verification_command,
                   str(receipt_path), str(binding_path), str(key_path), receipt_commit, '--environment', environment]
        return subprocess.run(command, cwd=checkout, capture_output=True, check=True, timeout=25)

    if source == 'github':
        effective_binding, receipt = native_receipt(
            folder, item['id'], binding, repository, repository_id=repository_id
        )
        with TemporaryDirectory(prefix='airflow-postgres-receipt-') as name:
            pair = Path(name)
            (pair / 'binding.json').write_text(json.dumps(effective_binding))
            (pair / 'receipt.json').write_text(receipt)
            result = verify(pair / 'receipt.json', pair / 'binding.json')
    elif source == 'file':
        result = verify(private_evidence(folder, item['id'] + '.receipt.json', 65536), binding_path)
    else:
        raise ValueError('Unknown PostgreSQL receipt source')
    proof = json.loads(result.stdout)
    expires_at = datetime.fromisoformat(proof['expires_at']) if proof.get('expires_at') else None
    if receipt_mode == 'current_authority':
        return ConnectionVerification(expires_at.isoformat() if expires_at is not None else None)

    # The legacy verifier requires a recent observation as well as respecting
    # any explicit expiry. Retain the same limit at task admission in this mode.
    deadline = datetime.fromisoformat(proof['verified_at']) + timedelta(hours=2)
    if expires_at is not None:
        deadline = min(deadline, expires_at)
    return ConnectionVerification(deadline.isoformat())
