"""Permanent eight-field GitOps manifests; technical Airflow data is generated."""
import json
from pathlib import Path

from jsonschema import Draft202012Validator
from platform_environment import environment
from runtime_parameters import normalized_parameters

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


def validate_manifest(value):
    """Use the same eight-field contract for catalog and offline proposals."""
    validator=Draft202012Validator(_read_json(ROOT/'contracts/v1/deployment.schema.json'))
    errors=list(validator.iter_errors(value))
    if errors:raise ValueError('; '.join('Schema rule '+str(e.validator) for e in errors))
    return value


def load_manifests(folder=None,*,target_environment=None,production=False):
    if production:
        if target_environment not in (None,'prd'):raise ValueError('Conflicting environment selectors')
        target_environment='prd'
    selected=environment(target_environment)
    root=Path(folder or ROOT/'projects')
    if root.is_symlink() or not root.is_dir():raise ValueError('Expected regular manifest directory')
    # The legacy flat catalog is an alias for DEV only, never a production grant.
    is_catalog=root.name=='projects' or root==ROOT/'projects'
    folders=[root/selected['id']] if is_catalog else [root]
    if is_catalog and selected['id']=='dev':folders.append(root)
    if not is_catalog and root.name in {'dev','prd'} and root.name!=selected['id']:
        raise ValueError('Manifest directory differs from selected environment')
    found={}
    for directory in folders:
        if directory.is_symlink():raise ValueError('Manifest directories cannot be symlinks')
        for path in sorted(directory.glob('*.json')):
            value=_read_json(path)
            try:validate_manifest(value)
            except ValueError as exc:raise ValueError(path.name+': '+str(exc)) from exc
            if path.stem!=value['project_id']:raise ValueError('Manifest filename must match project_id')
            if value['environment'] not in selected['manifest_environments']:
                raise ValueError('Manifest environment differs from administrative target')
            previous=found.get(value['project_id'])
            if previous is not None and previous!=value:raise ValueError('Conflicting environment manifest aliases')
            found[value['project_id']]=value
    return [found[key] for key in sorted(found)]


def project_binding(manifest):
    registry=_read_json(ROOT/'policies/project-bindings.json')
    if not isinstance(registry,dict) or registry.get('schema')!=1 or not isinstance(registry.get('projects'),dict):
        raise ValueError('Invalid administrative project registry')
    bindings=registry['projects']
    if manifest['project_id'] not in bindings:
        raise ValueError('Project requires central ownership/runtime/security registration')
    binding=bindings[manifest['project_id']]
    if isinstance(binding,dict) and 'runtime_parameters' in binding:
        raise ValueError('Runtime parameters require an explicit dev/prd environment binding')
    # A deployment request selects a version, not its own source identity.
    # This check runs before source credentials or Git repositories are resolved.
    repository=binding.get('repository_slug') if isinstance(binding,dict) else None
    if not repository or manifest['repository']!=repository:
        raise ValueError('Manifest repository differs from authorized project source')
    if manifest['environment']!='conformance' and manifest['environment'] not in binding.get('deployment_environments',[]):
        raise ValueError('Project requires explicit environment registration')
    overrides=binding.get('environments',{}).get(environment(manifest['environment'])['id'],{})
    if not isinstance(overrides,dict) or set(overrides)&{'repository_slug','source_key_secret','source_app','deployment_environments','environments'}:
        raise ValueError('Environment cannot redirect source ownership')
    binding={**binding,**overrides}
    if 'runtime_parameters' in overrides:
        binding['runtime_parameters']=normalized_parameters(overrides['runtime_parameters'])
    if 'source_app' in binding:
        from source_access import source_settings
        source_settings(binding)
    remote = 'https://github.com/' if 'source_app' in binding else 'git@github.com:'
    return {**binding, 'id':manifest['project_id'],
        'repository_slug':repository,'repository':remote+repository+'.git',
        'branch':manifest['branch'],'commit':manifest['commit_sha'],'subdir':manifest['bundle_path'],
        'environment':manifest['environment'],'enabled':manifest['enabled']}


def get_project(project_id,*,target_environment=None):
    manifest=next((p for p in load_manifests(target_environment=target_environment) if p['project_id']==project_id),None)
    if manifest is None:raise ValueError('Project is not registered in the selected environment')
    return project_binding(manifest)


def changed_projects(before,after,run_git):
    paths=run_git(['diff','--name-only',before,after,'--','projects/']).splitlines()
    return sorted({Path(path).stem for path in paths if path.startswith('projects/') and path.count('/') in [1,2] and path.endswith('.json')})
