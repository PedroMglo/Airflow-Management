"""Connection requests are data, never executable code or authorization grants."""
import hashlib
import json
from pathlib import Path

from jsonschema import Draft202012Validator

ROOT = Path(__file__).resolve().parents[1]


def canonical(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=True)


def request_hash(value):
    return hashlib.sha256(canonical(value).encode()).hexdigest()


def validate_request(value, filename, project_id):
    errors = []
    schemas = [ROOT/'contracts/v1/connection.schema.json']
    provider = value.get('connection', {}).get('conn_type') if isinstance(value, dict) else None
    provider_schema = ROOT/'contracts/v1/providers'/f'{provider}.schema.json'
    # Only centrally reviewed installed official providers are enabled. No dynamic imports from requests.
    if provider != 'postgres':
        errors.append('Provider is not centrally enabled: '+str(provider))
    else:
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
    from validation.governance import discover as discover_all
    return [record['contract'] for record in discover_all(root, project_id) if record['kind']=='connection']
