"""Fixed administrative environment identities, not consumer-granted capabilities."""
import json
import os
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]
VARIABLE='AIRFLOW_MANAGEMENT_ENVIRONMENT'


def environment(name=None):
    name=os.environ.get(VARIABLE,'dev') if name is None else name
    name={'development':'dev','production':'prd','conformance':'dev'}.get(name,name)
    if name not in {'dev','prd'}:raise ValueError('Unknown administrative environment; no fallback')
    config=json.loads((ROOT/'policies/environments.json').read_text())
    if config.get('schema')!=1:raise ValueError('Unknown environment policy version')
    return {'id':name,**config['environments'][name]}


def state_root(name=None,*,root=None):
    selected=environment(name)['id']
    # Preserve every existing DEV volume, receipt, secret and historic approval.
    base=Path(root) if root is not None else ROOT
    return base/'.local' if selected=='dev' else base/'.local/environments/prd'


def compose_project(name=None):return environment(name)['compose_project']


def runtime_uid():
    value = os.environ.get('AIRFLOW_RUNTIME_UID', '1000')
    if not value.isascii() or not value.isdecimal() or len(value) > 10:
        raise ValueError('AIRFLOW_RUNTIME_UID must be a non-root Linux user ID')
    uid = int(value)
    if not 0 < uid < 4294967295:
        raise ValueError('AIRFLOW_RUNTIME_UID must be a non-root Linux user ID')
    return uid


def scoped_policy(value,name=None):
    """Select fixed administrative policy; PRD never inherits DEV capabilities."""
    selected=environment(name)['id']
    sections=('credential_refs','project_profiles','volumes','network_destinations')
    overrides=value.get('environment_overrides',{})
    if not isinstance(overrides,dict) or set(overrides)-{'dev','prd'}:
        raise ValueError('Invalid administrative environment policy')
    chosen=overrides.get(selected,{})
    if not isinstance(chosen,dict) or set(chosen)-(set(sections)|{'postgres_authority'}):
        raise ValueError('Unknown scoped authorization section')
    result=dict(value)
    result.pop('postgres_authority', None)
    if 'postgres_authority' in chosen:
        if not isinstance(chosen['postgres_authority'], dict):
            raise TypeError('Invalid PostgreSQL authority registration')
        result['postgres_authority'] = chosen['postgres_authority']
    for key in sections:
        if key in chosen:result[key]=({**value.get(key,{}),**chosen[key]} if selected=='dev' else chosen[key])
        elif selected=='prd':result[key]={}
    return result


def worker_backend(project_id,policy,*,root=None):
    """One official filesystem backend per approved Celery trust group."""
    profile=policy['execution_profiles'][policy['project_profiles'][project_id]]
    service=profile['service']
    import re
    if not re.fullmatch(r'worker(?:-[a-z0-9][a-z0-9-]{0,47})?',service):
        raise ValueError('Invalid native Celery service identity')
    if project_id not in profile['trusted_projects']:
        raise ValueError('Project outside worker trust group')
    base=state_root(root=root)/'secrets'
    return base/'native-connections' if service=='worker' else base/'worker-connections'/service
