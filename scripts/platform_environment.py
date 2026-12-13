"""Fixed administrative environment identities, not consumer-granted capabilities."""
import json
import os
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]
VARIABLE='AIRFLOW_MANAGEMENT_ENVIRONMENT'


def environment(name=None):
    name=os.environ.get(VARIABLE,'dev') if name is None else name
    if name not in {'dev','prd'}:raise ValueError('Unknown administrative environment; no fallback')
    config=json.loads((ROOT/'policies/environments.json').read_text())
    if config.get('schema')!=1:raise ValueError('Unknown environment policy version')
    return {'id':name,**config['environments'][name]}


def state_root(name=None):
    selected=environment(name)['id']
    # Preserve every existing DEV volume, receipt, secret and historic approval.
    return ROOT/'.local' if selected=='dev' else ROOT/'.local/environments/prd'


def compose_project(name=None):return environment(name)['compose_project']
