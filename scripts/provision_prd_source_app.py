"""Install the approved shared read-only App key in administrative PRD state."""

import fcntl
import os
import stat
import subprocess
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory

from deployments import get_project
from platform_environment import ROOT, environment, state_root
from reconcile_workflow import reviewed_main
from source_access import (
    app_jwt,
    app_key_path,
    github_request,
    installation_token,
    require_read_permissions,
    source_settings,
)

OPERATION_ERRORS = (OSError, ValueError, RuntimeError, TypeError, KeyError, AttributeError, subprocess.SubprocessError)


class InstallationBlocked(ValueError):
    """The message contains only a fixed installation status code."""


@contextmanager
def gate(code):
    try:
        yield
    except InstallationBlocked:
        raise
    except OPERATION_ERRORS:
        raise InstallationBlocked(code) from None


def verify_source(project, key):
    with gate('SOURCE_BINDING_INVALID'):
        owner = source_settings(project)['source_owner']
        registration = project['source_app']
        app_id = registration['app_id']
        install_id = registration['installation_id']
    with gate('SOURCE_KEY_SIGNING_FAILED'):
        bearer = app_jwt(app_id, key)
    with gate('SOURCE_APP_METADATA_UNVERIFIED'):
        app = github_request('app', bearer, 'GET')
        require_read_permissions(app['permissions'])
        if app['id'] != app_id:
            raise ValueError('GitHub App differs from the production source binding')
        installation = github_request(f'app/installations/{install_id}', bearer, 'GET')
        require_read_permissions(installation['permissions'])
        if (installation['id'] != install_id or installation['app_id'] != app_id
                or installation['account']['login'].casefold() != owner.casefold()
                or installation['repository_selection'] != 'selected' or installation['suspended_at'] is not None):
            raise ValueError('GitHub App installation scope differs from the production source binding')

    repository = project['repository_slug']
    revision = project['commit']
    with gate('SOURCE_REPOSITORY_READ_UNVERIFIED'), installation_token(project, key) as token:
        result = github_request(f'repos/{repository}/git/commits/{revision}', token, 'GET')
        if result['sha'] != revision:
            raise ValueError('GitHub App source revision differs from the selected revision')


def check_private_path(path, file_type, *, allowed_mode, allow_root_owner=False):
    metadata = path.lstat()
    mode = stat.S_IMODE(metadata.st_mode)
    owner_ok = metadata.st_uid == os.getuid() or (allow_root_owner and metadata.st_uid == 0)
    if not file_type(metadata.st_mode) or not owner_ok or mode & ~allowed_mode:
        raise ValueError('Unexpected source identity state ownership, type or mode')
    return mode


def check_production_state(state):
    # The privileged VPS bootstrap may create the environments directory.
    check_private_path(state.parent, stat.S_ISDIR, allowed_mode=0o755, allow_root_owner=True)
    check_private_path(state, stat.S_ISDIR, allowed_mode=0o755)


def install(state, project, secret, check_revision):
    with gate('SOURCE_KEY_DIRECTORY_INVALID'):
        check_production_state(state)
        target = app_key_path(state, project)
        target.parent.mkdir(mode=0o700, exist_ok=True)
        check_private_path(target.parent, stat.S_ISDIR, allowed_mode=0o700)
    if os.path.lexists(target):
        with gate('EXISTING_SOURCE_KEY_STATE_INVALID'):
            if check_private_path(target, stat.S_ISREG, allowed_mode=0o600) != 0o600:
                raise ValueError('Existing source identity mode differs from the contract')
        verify_source(project, target)
        check_revision()
        return 'ALREADY_VERIFIED'

    if not secret or len(secret) > 16384:
        raise InstallationBlocked('SOURCE_KEY_INPUT_INVALID')
    with gate('SOURCE_KEY_STAGING_FAILED'), TemporaryDirectory(prefix='.install-', dir=target.parent) as directory:
        candidate = Path(directory) / 'candidate.pem'
        descriptor = os.open(candidate, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        with os.fdopen(descriptor, 'wb') as stream:
            os.fchmod(stream.fileno(), 0o600)
            stream.write(secret)
            if not secret.endswith(b'\n'):
                stream.write(b'\n')
            stream.flush()
            os.fsync(stream.fileno())
        verify_source(project, candidate)
        check_revision()
        with gate('SOURCE_KEY_PUBLICATION_FAILED'):
            directory_fd = os.open(target.parent, os.O_DIRECTORY | os.O_NOFOLLOW)
            try:
                os.link(candidate, target.name, dst_dir_fd=directory_fd, follow_symlinks=False)
                os.fsync(directory_fd)
            finally:
                os.close(directory_fd)
    return 'INSTALLED_VERIFIED'


def main(secret):
    with gate('PRODUCTION_STATE_INVALID'):
        if environment()['id'] != 'prd':
            raise ValueError('Expected production runner state')
        state = state_root(root=ROOT)
        check_production_state(state)
    with gate('DEPLOY_LOCK_INVALID'):
        lock_fd = os.open(state / 'deploy.lock', os.O_CREAT | os.O_NOFOLLOW | os.O_RDWR, 0o600)
    with os.fdopen(lock_fd, 'r+') as lock:
        with gate('DEPLOY_LOCK_INVALID'):
            metadata = os.fstat(lock.fileno())
            if not stat.S_ISREG(metadata.st_mode) or metadata.st_uid != os.getuid() or metadata.st_mode & 0o022:
                raise ValueError('Unexpected deployment lock ownership, type or mode')
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise InstallationBlocked('DEPLOY_LOCK_BUSY') from None

        def check_revision():
            with gate('REVIEWED_MAIN_NOT_READY'):
                if reviewed_main() != os.environ.get('GITHUB_SHA'):
                    raise ValueError('The selected protected main has changed')

        check_revision()
        with gate('SOURCE_BINDING_INVALID'):
            project = get_project('pdkp', target_environment='prd')
            if (not project['enabled'] or project['source_app']['app_id'] != 6251864
                    or project['source_key_secret'] != 'AIRFLOW_CONSUMER_READER_PRIVATE_KEY'):
                raise ValueError('Production source binding changed')
        return install(state, project, secret, check_revision)


if __name__ == '__main__':
    key = os.environ.pop('AIRFLOW_CONSUMER_READER_PRIVATE_KEY', '').encode()
    try:
        status = main(key)
    except InstallationBlocked as error:
        raise SystemExit(f'Source App installation blocked: {error}') from None
    except OPERATION_ERRORS:
        raise SystemExit('Source App installation blocked: INSTALLER_OPERATION_FAILED') from None
    print(status)
