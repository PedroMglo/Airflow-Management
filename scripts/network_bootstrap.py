"""Hold the trusted worker entrypoint until this boot has a native network ACL.

No consumer imports, credential reads or network calls run in the waiting path.
Only the administrative host writes the proof through the read-only backend.
"""

import hashlib
import json
import os
import re
import secrets
import stat
import subprocess
import tempfile
import time
from pathlib import Path

VARIABLE = 'AIRFLOW_MANAGEMENT_NETWORK_BOOTSTRAP'
CHALLENGE = Path('/tmp/airflow-network-bootstrap.json')
PROOF = Path('/run/airflow-connections/network-bootstrap.json')
ENTRYPOINT = ['python', '/opt/airflow/management/entrypoint.py']
KEYS = {'schema', 'nonce', 'network_namespace', 'code_sha256'}
CODE_FILES = ('entrypoint.py', 'network_bootstrap.py')
READ_CHALLENGE = """import os,stat,sys
fd=os.open('/tmp/airflow-network-bootstrap.json',os.O_RDONLY|os.O_NOFOLLOW|os.O_NONBLOCK)
try:
 s=os.fstat(fd)
 if not stat.S_ISREG(s.st_mode) or s.st_mode & 0o077 or s.st_size>1024:
  raise ValueError('Invalid native network bootstrap metadata')
 value=os.read(fd,1025)
 if len(value)>1024: raise ValueError('Excessive native network bootstrap metadata')
 sys.stdout.buffer.write(value)
finally: os.close(fd)
"""


def code_fingerprints():
    return {name: hashlib.sha256(Path(__file__).with_name(name).read_bytes()).hexdigest()
            for name in CODE_FILES}


def atomic(path, value):
    """Publish one bounded metadata object without following the target."""
    if path.is_symlink():
        raise ValueError('Network bootstrap metadata cannot be a symbolic link')
    descriptor, temporary = tempfile.mkstemp(prefix='.network-bootstrap-', dir=path.parent)
    try:
        with os.fdopen(descriptor, 'w') as stream:
            json.dump(value, stream, sort_keys=True)
            stream.write('\n')
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def read_metadata(path):
    metadata = path.lstat()
    if (not stat.S_ISREG(metadata.st_mode) or metadata.st_mode & 0o022
            or metadata.st_size > 1024):
        raise ValueError('Invalid native network bootstrap metadata')
    return json.loads(path.read_bytes())


def validate_challenge(value):
    if (not isinstance(value, dict) or set(value) != KEYS or type(value['schema']) is not int
            or value['schema'] != 1 or not isinstance(value['nonce'], str)
            or not re.fullmatch('[a-f0-9]{64}', value['nonce'])
            or not isinstance(value['network_namespace'], str)
            or not re.fullmatch(r'net:\[[0-9]+\]', value['network_namespace'])
            or not isinstance(value['code_sha256'], dict)
            or set(value['code_sha256']) != set(CODE_FILES)
            or any(not isinstance(sha, str) or not re.fullmatch('[a-f0-9]{64}', sha)
                   for sha in value['code_sha256'].values())):
        raise ValueError('Invalid native network bootstrap challenge')
    return value


def wait_for_network_policy(*, environ=None, challenge_path=CHALLENGE, proof_path=PROOF,
                            timeout=300):
    """Run before the official entrypoint; every restart invalidates old proofs."""
    mode = (os.environ if environ is None else environ).get(VARIABLE)
    if mode is None:
        return
    if mode != 'required':
        raise ValueError('Unknown native network bootstrap mode')
    challenge = {'schema': 1, 'nonce': secrets.token_hex(32),
                 'network_namespace': os.readlink('/proc/self/ns/net'),
                 'code_sha256': code_fingerprints()}
    validate_challenge(challenge)
    atomic(challenge_path, challenge)
    deadline = time.monotonic() + timeout
    while True:
        try:
            if read_metadata(proof_path) == challenge:
                return
        except (OSError, ValueError, TypeError):
            pass  # Missing, partial, stale or corrupt proofs never release the worker.
        if time.monotonic() >= deadline:
            raise TimeoutError('Worker awaits its native network policy for this boot')
        time.sleep(0.2)


def _exec(worker, *arguments):
    return subprocess.check_output(['docker', 'exec', worker['Id'], *arguments], timeout=15)


def _backend(worker, project_id, policy):
    from platform_environment import worker_backend

    folder = worker_backend(project_id, policy)
    matches = [mount for mount in worker['Mounts']
               if mount['Destination'] == '/run/airflow-connections']
    if (len(matches) != 1 or matches[0]['Type'] != 'bind' or matches[0]['RW']
            or folder.is_symlink() or not folder.is_dir() or folder != folder.resolve()
            or folder.stat().st_mode & 0o077
            or Path(matches[0]['Source']) != folder.resolve()):
        raise ValueError('Network bootstrap requires its approved read-only project backend')
    return folder


def network_bootstrap_challenge(worker, project_id, policy, *, verify_current_code=True):
    """Check the actual trusted entrypoint before attaching any external network."""
    flags = [value for value in worker['Config'].get('Env', []) if value.startswith(VARIABLE + '=')]
    healthcheck = worker['Config'].get('Healthcheck') or {}
    if (flags != [VARIABLE + '=required'] or worker['Config'].get('Entrypoint') != ENTRYPOINT
            or not re.fullmatch('[a-f0-9]{64}', worker['Id'])
            or healthcheck.get('Test', ['NONE']) != ['NONE']):
        raise ValueError('External PostgreSQL requires the trusted network bootstrap entrypoint')
    _backend(worker, project_id, policy)
    raw = _exec(worker, 'python', '-I', '-c', READ_CHALLENGE)
    if len(raw) > 1024:
        raise ValueError('Native network bootstrap challenge is excessive')
    value = validate_challenge(json.loads(raw))
    if verify_current_code and value['code_sha256'] != code_fingerprints():
        raise ValueError('Running network bootstrap requires the reviewed manager code')
    for name in CODE_FILES:
        expected = value['code_sha256'][name]
        observed = _exec(worker, 'sha256sum', '/opt/airflow/management/' + name).decode().split()
        if len(observed) != 2 or observed[0] != expected:
            raise ValueError('Running worker network bootstrap differs from reviewed manager code')
    namespace = _exec(worker, 'readlink', '/proc/self/ns/net').decode().strip()
    if namespace != value['network_namespace']:
        raise ValueError('Worker restarted before network bootstrap validation')
    return value


def release_network_bootstrap(worker, project_id, policy, *, expected_challenge):
    """Call only after verified default-drop and the final topology/identity check."""
    value = network_bootstrap_challenge(worker, project_id, policy)
    if value != validate_challenge(expected_challenge):
        raise ValueError('Worker restarted during network policy installation')
    atomic(_backend(worker, project_id, policy) / PROOF.name, expected_challenge)


def network_bootstrap_ready(worker, project_id, policy):
    """Read-only health evidence; an entrypoint still waiting is never ready."""
    # A snapshot of an already admitted older image remains readable during an
    # upgrade. Its private proof pins the code checked at that boot; a new release
    # still requires exact current manager code in network_bootstrap_challenge.
    challenge = network_bootstrap_challenge(worker, project_id, policy, verify_current_code=False)
    if read_metadata(_backend(worker, project_id, policy) / PROOF.name) != challenge:
        raise ValueError('Worker has no current native network bootstrap proof')
