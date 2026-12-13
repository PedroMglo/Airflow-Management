"""Permanent eight-field GitOps manifests; technical Airflow data is generated."""
import json
from pathlib import Path

from jsonschema import Draft202012Validator

ROOT=Path(__file__).resolve().parents[1]


def load_manifests(folder=None, *, production=False):
    folder=Path(folder or ROOT/'projects')
    schema=json.loads((ROOT/'contracts/v1/deployment.schema.json').read_text())
    validator=Draft202012Validator(schema)
    found=[]
    folders=[folder/'prd'] if production else [folder,folder/'dev']
    for path in sorted(path for directory in folders for path in directory.glob('*.json')):
        if path.is_symlink() or path.parent.is_symlink():
            raise ValueError('Manifest must be a regular administrative file')
        value=json.loads(path.read_text())
        errors=list(validator.iter_errors(value))
        if errors:raise ValueError(path.name+': '+'; '.join('Schema rule '+str(e.validator) for e in errors))
        # This entry point controls the existing DEV/conformance instance.
        # A valid promotion manifest is insufficient to select PRD infrastructure.
        if path.parent!=folder and value['environment']!=('production' if production else 'development'):
            raise ValueError('Manifest in wrong environment directory')
        if not production and value['environment']=='production':
            raise ValueError('Production requires a separate approved instance and manifest directory')
        if path.stem!=value['project_id']:raise ValueError('Manifest filename must match project_id')
        if any(p['project_id']==value['project_id'] for p in found):raise ValueError('Duplicate project ID')
        found.append(value)
    return found


def project_binding(manifest):
    bindings=json.loads((ROOT/'policies/project-bindings.json').read_text())['projects']
    if manifest['project_id'] not in bindings:
        raise ValueError('Project requires central ownership/runtime/security registration')
    binding=bindings[manifest['project_id']]
    if manifest['environment']!='conformance' and (binding.get('repository_slug')!=manifest['repository']
            or manifest['environment'] not in binding.get('deployment_environments',[])):
        raise ValueError('Register the read-only origin and target environment before deployment')
    return {**bindings[manifest['project_id']], 'id':manifest['project_id'],
        'repository_slug':manifest['repository'],'repository':'git@github.com:'+manifest['repository']+'.git',
        'branch':manifest['branch'],'commit':manifest['commit_sha'],'subdir':manifest['bundle_path'],
        'environment':manifest['environment'],'enabled':manifest['enabled']}


def get_project(project_id):
    return project_binding(next(p for p in load_manifests() if p['project_id']==project_id))


def changed_projects(before,after,run_git):
    paths=run_git(['diff','--name-only',before,after,'--','projects/']).splitlines()
    return sorted({Path(path).stem for path in paths if path.startswith('projects/') and Path(path).parent.as_posix() in ('projects','projects/dev','projects/prd') and path.endswith('.json')})
