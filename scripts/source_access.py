"""Read reviewed Git sources with credentials held by the manager only."""

import base64
import json
import os
import re
import stat
import subprocess
import time
from contextlib import contextmanager
from pathlib import Path
from urllib.request import HTTPRedirectHandler, Request, build_opener


def source_settings(binding):
    """Return the non-secret checkout settings from an administrative binding."""
    secret = binding['source_key_secret']
    if not re.fullmatch(r'[A-Z][A-Z0-9_]+', secret):
        raise ValueError('Invalid central source key reference')
    settings = {'source_key_secret': secret}
    if 'source_app' not in binding:
        return settings
    app = binding['source_app']
    if not isinstance(app, dict) or set(app) != {'app_id', 'installation_id'} or any(
        type(value) is not int or value <= 0 for value in app.values()
    ):
        raise ValueError('GitHub App source requires an approved application and installation')
    owner, name = binding['repository_slug'].split('/')
    if not re.fullmatch(r'[A-Za-z0-9-]+', owner) or not re.fullmatch(r'[A-Za-z0-9_.-]+', name):
        raise ValueError('Invalid GitHub App repository')
    return settings | {'source_app_id': str(app['app_id']), 'source_owner': owner, 'source_name': name}


def cache_directory(project, state):
    parent = Path(state) / 'resource-inputs' / project['id']
    return parent / 'github-app' if 'source_app' in project else parent


def publish_runtime_mirror(project, snapshot):
    """Advertise approved commits only; never mount the administrative fetch cache."""
    root = Path(snapshot).parent
    commit = project['commit']
    if not re.fullmatch(r'[0-9a-f]{40}', commit):
        raise ValueError('Immutable Git bundle revision required')
    mirror = root / 'runtime.git'
    if mirror.is_symlink():
        raise ValueError('Refuse linked runtime source')
    if not mirror.exists():
        subprocess.run(['git', 'init', '--bare', str(mirror)], check=True, capture_output=True)
    subprocess.run([
        'git', '-C', str(mirror), 'fetch', '--no-tags', '--no-write-fetch-head',
        str(root / 'repository.git'), f'{commit}:refs/heads/approved-{commit}',
    ], check=True, capture_output=True, timeout=90)


def app_key_path(state, project):
    # The control-plane containers mount state/secrets. Keep the shared private
    # key outside that tree and mount only the single-repository Git cache.
    return Path(state) / 'source-apps' / (str(project['source_app']['app_id']) + '.pem')


def bundle_url(project):
    if 'source_app' in project:
        return 'file:///run/airflow-sources/' + project['id'] + '.git'
    return project['repository']


def source_connection(project):
    connection = {'conn_type': 'git', 'host': bundle_url(project)}
    if 'source_app' not in project:
        connection['extra'] = {
            'key_file': '/run/airflow-secrets/' + project['id'] + '-git',
            'known_hosts_file': '/run/airflow-secrets/known_hosts',
            'strict_host_key_checking': 'yes',
        }
    return connection


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def github_request(path, bearer, method, data=None):
    request = Request(
        'https://api.github.com/' + path,
        method=method, data=json.dumps(data).encode() if data is not None else None,
        headers={'Authorization': 'Bearer ' + bearer, 'Accept': 'application/vnd.github+json',
                 'Content-Type': 'application/json', 'User-Agent': 'Airflow-Management'},
    )
    with build_opener(NoRedirect()).open(request, timeout=20) as response:
        raw = response.read(65537)
    if len(raw) > 65536:
        raise ValueError('GitHub App response exceeds its size limit')
    return json.loads(raw) if raw else None


def app_jwt(app_id, key):
    metadata = key.lstat()
    if not stat.S_ISREG(metadata.st_mode) or metadata.st_mode & 0o077:
        raise ValueError('GitHub App key must be a private regular file')
    now = int(time.time())
    def encode(data):
        return base64.urlsafe_b64encode(data).rstrip(b'=')
    value = b'.'.join(encode(json.dumps(obj, separators=(',', ':')).encode()) for obj in (
        {'alg': 'RS256', 'typ': 'JWT'}, {'iat': now - 30, 'exp': now + 480, 'iss': str(app_id)},
    ))
    signature = subprocess.run(['openssl', 'dgst', '-sha256', '-sign', str(key)], input=value,
                               capture_output=True, check=True, timeout=10).stdout
    return (value + b'.' + encode(signature)).decode('ascii')


def require_read_permissions(permissions):
    if permissions.get('contents') != 'read' or set(permissions.items()) - {('contents', 'read'), ('metadata', 'read')}:
        raise ValueError('Expected GitHub App Contents read and Metadata read only')


@contextmanager
def installation_token(project, key):
    """Issue and revoke a token scoped to read one registered repository."""
    options = source_settings(project)
    app = project['source_app']
    bearer = app_jwt(app['app_id'], key)
    result = github_request(f"app/installations/{app['installation_id']}/access_tokens", bearer, 'POST', {
        'repositories': [options['source_name']], 'permissions': {'contents': 'read'},
    })
    token = result['token']
    if not re.fullmatch(r'[A-Za-z0-9_\-.]{20,1024}', token):
        raise ValueError('Malformed GitHub installation token')
    try:
        require_read_permissions(result['permissions'])
        yield token
    finally:
        github_request('installation/token', token, 'DELETE')


def fetch_app_source(project, state, cache):
    """Fetch with a short-lived token scoped to one repository and read-only contents."""
    with installation_token(project, app_key_path(state, project)) as token:
        env = {name: value for name, value in os.environ.items()
               if not name.startswith(('GIT_CONFIG', 'GIT_TRACE')) and name != 'GIT_CURL_VERBOSE'}
        env.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_SYSTEM=os.devnull,
                   GIT_TERMINAL_PROMPT='0', AIRFLOW_SOURCE_ACCESS_TOKEN=token)
        helper = ('!f() { if test "$1" = get; then '
                  'printf "username=x-access-token\\npassword=%s\\n" "$AIRFLOW_SOURCE_ACCESS_TOKEN"; fi; }; f')
        branch = project['branch']
        subprocess.run([
            'git', '-c', 'credential.helper=', '-c', 'credential.useHttpPath=true',
            '-c', f"credential.{project['repository']}.helper={helper}",
            '-c', 'http.followRedirects=false', '-C', str(cache), 'fetch', 'origin',
            f'+refs/heads/{branch}:refs/remotes/origin/{branch}',
        ], check=True, capture_output=True, env=env, timeout=90)
