"""Connection requests are data, never executable code or authorization grants."""
import hashlib
import json
import re
from pathlib import Path

from jsonschema import Draft202012Validator

ROOT = Path(__file__).resolve().parents[1]
POSTGRES_CLIENT_CERTIFICATE = "postgres_client_certificate"
POSTGRES_CERTIFICATE_FIELDS = ("sslrootcert", "sslcert", "sslkey")


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=True)


def request_hash(value):
    return hashlib.sha256(canonical(value).encode()).hexdigest()


def public_connection(value,policy):
    """Resolve only non-secret native metadata from administrative registration."""
    connection=value['connection'].copy()
    ref=value.get('credentials',{}).get('secret_ref')
    registered=policy.get('credential_refs',{}).get(ref)
    if not registered or registered.get('project_id')!=value['request']['project_id'] or registered.get('conn_id')!=connection['conn_id']:
        return connection
    for field in ('conn_type','host','port','schema','login','extra'):
        if connection.get(field) is None and field in registered:
            connection[field]=registered[field]
    return connection


def certificate_only(value, policy):
    """Resolve an explicit administrative authentication mode, never a request option."""
    ref = value.get('credentials', {}).get('secret_ref')
    registered = policy.get('credential_refs', {}).get(ref, {})
    if 'authentication' not in registered:
        return False
    connection = public_connection(value, policy)
    extra = connection.get('extra') or {}
    paths = [extra.get(field) for field in POSTGRES_CERTIFICATE_FIELDS]
    port = connection.get('port')
    if (
        registered['authentication'] != POSTGRES_CLIENT_CERTIFICATE
        or registered.get('project_id') != value['request']['project_id']
        or registered.get('conn_id') != connection['conn_id']
        or connection['conn_type'] != 'postgres'
        or not isinstance(connection.get('host'), str) or not connection['host']
        or type(port) is not int or not 1 <= port <= 65535
        or not isinstance(connection.get('schema'), str) or not connection['schema']
        or not isinstance(registered.get('login'), str)
        or not re.fullmatch(r'[a-z][a-z0-9_]{0,62}', registered['login'])
        or registered['login'] != connection.get('login')
        or extra.get('sslmode') != 'verify-full'
        or any(not isinstance(path, str) or not re.fullmatch(
            rf'/run/project-secrets/[A-Za-z0-9_-]+\.{suffix}', path
        ) for path, suffix in zip(paths, ('crt', 'crt', 'key'), strict=True))
        or len(set(paths)) != len(POSTGRES_CERTIFICATE_FIELDS)
    ):
        raise ValueError('Certificate authentication requires an approved PostgreSQL identity and TLS files')
    return True


def validate_request(value, filename, project_id):
    errors = []
    schemas = [ROOT/'contracts/v1/connection.schema.json']
    connection = value.get('connection') if isinstance(value,dict) else None
    provider = connection.get('conn_type') if isinstance(connection,dict) else None
    providers = json.loads((ROOT/'policies/resource-authority.json').read_text())['providers']
    if not isinstance(provider,str) or not re.fullmatch('[a-z][a-z0-9_-]+',provider) or provider not in providers:
        return ['Provider is not centrally enabled']
    provider_schema = ROOT/'contracts/v1/providers'/f'{provider}.schema.json'
    # Only centrally reviewed installed official providers are enabled. No dynamic imports from requests.
    if not provider_schema.is_file() or provider_schema.is_symlink():
        return ['Reviewed provider schema required']
    schemas.append(provider_schema)
    for path in schemas:
        validator = Draft202012Validator(json.loads(path.read_text()))
        errors.extend('/'.join(map(str, e.path))+': schema rule '+str(e.validator) for e in validator.iter_errors(value))
    if errors:
        return errors
    conn = value['connection']
    request = value['request']
    if filename != conn['conn_id']+'.yml':
        errors.append('Filename must be <conn_id>.yml')
    prefix = project_id.replace('-', '_')+'_'
    if request['project_id'] != project_id or not conn['conn_id'].startswith(prefix):
        errors.append('Connection must belong to this project namespace')
    if any(not dag.startswith(project_id+'.') for dag in request['required_by']):
        errors.append('required_by must contain only this project DAG IDs')
    # Extra is a strict, provider-specific safe subset. URI/auth/SQL/options are not accepted.
    return errors


def discover(root, project_id):
    # Legacy API, shared discovery accepts both locations and deduplicates aliases.
    from .governance import discover as discover_all
    return [record['contract'] for record in discover_all(root, project_id) if record['kind']=='connection']
