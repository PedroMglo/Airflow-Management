"""Permanent eight-field GitOps manifests; technical Airflow data is generated."""
import json
from pathlib import Path

from jsonschema import Draft202012Validator

ROOT=Path(__file__).resolve().parents[1]


def _unique_mapping(pairs):
    value={}
    for key,item in pairs:
        if key in value:
            raise ValueError('Duplicate JSON key: '+key)
        value[key]=item
    return value


def _invalid_constant(value):
    raise ValueError('Non-standard JSON constant: '+value)


def _read_json(path):
    if path.is_symlink() or not path.is_file():
        raise ValueError('Expected regular administrative JSON file: '+path.name)
    return json.loads(path.read_text(encoding='utf-8'),object_pairs_hook=_unique_mapping,
                      parse_constant=_invalid_constant)


def load_manifests(folder=None):
    folder=Path(folder or ROOT/'projects')
    schema=json.loads((ROOT/'contracts/v1/deployment.schema.json').read_text())
    validator=Draft202012Validator(schema)
    found=[]
    for path in sorted(folder.glob('*.json')):
        value=_read_json(path)
        errors=list(validator.iter_errors(value))
        if errors:raise ValueError(path.name+': '+'; '.join(e.message for e in errors))
        if path.stem!=value['project_id']:raise ValueError('Manifest filename must match project_id')
        if any(p['project_id']==value['project_id'] for p in found):raise ValueError('Duplicate project ID')
        found.append(value)
    return found


def project_binding(manifest):
    registry=_read_json(ROOT/'policies/project-bindings.json')
    if not isinstance(registry,dict) or registry.get('schema')!=1 or not isinstance(registry.get('projects'),dict):
        raise ValueError('Invalid administrative project registry')
    bindings=registry['projects']
    if manifest['project_id'] not in bindings:
        raise ValueError('Project requires central ownership/runtime/security registration')
    binding=bindings[manifest['project_id']]
    # A deployment request selects a version, not its own source identity.
    # This check runs before source credentials or Git repositories are resolved.
    repository=binding.get('repository_slug') if isinstance(binding,dict) else None
    if not repository or manifest['repository']!=repository:
        raise ValueError('Manifest repository differs from authorized project source')
    return {**binding, 'id':manifest['project_id'],
        'repository_slug':repository,'repository':'git@github.com:'+repository+'.git',
        'branch':manifest['branch'],'commit':manifest['commit_sha'],'subdir':manifest['bundle_path'],
        'environment':manifest['environment'],'enabled':manifest['enabled']}


def get_project(project_id):
    return project_binding(next(p for p in load_manifests() if p['project_id']==project_id))


def changed_projects(before,after,run_git):
    paths=run_git(['diff','--name-only',before,after,'--','projects/']).splitlines()
    return sorted({Path(path).stem for path in paths if path.startswith('projects/') and path.count('/')==1 and path.endswith('.json')})
