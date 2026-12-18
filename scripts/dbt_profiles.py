"""Render native dbt profiles from approved public Connection metadata.

Passwords are supplied by the task from Airflow's official Secrets Backend;
this module never reads credentials or executes dbt/SQL.
"""
import re
import sys
from pathlib import Path

import yaml

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT))

from validation.connections import certificate_only, public_connection
from validation.governance import load


class DbtPostgresMetadataNotProvisioned(ValueError):
    code = 'DBT_POSTGRES_METADATA_NOT_PROVISIONED'


def profile(project,project_yml,policy):
    value=load(project_yml)
    name=value.get('profile') if isinstance(value,dict) else None
    if not isinstance(name,str) or not re.fullmatch(r'[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}',name):
        raise ValueError('Literal native dbt profile required')
    conn_id=project.get('dbt_connection_id')
    schema=project.get('dbt_schema')
    if not conn_id or not isinstance(schema,str) or not re.fullmatch(r'[a-z][a-z0-9_]{0,62}',schema):
        raise ValueError('Explicit administrative dbt Connection and target schema required')
    contracts=[v['request'] for v in project['resource_envelopes'] if v['kind']=='connection' and v['id']==conn_id]
    if len(contracts)!=1:raise ValueError('dbt Connection must be declared once by this project')
    connection=public_connection(contracts[0],policy)
    if connection['conn_type'] != 'postgres':
        raise ValueError('dbt requires a PostgreSQL Connection')
    if any(connection[k] is None for k in ('host','port','schema','login')):
        raise DbtPostgresMetadataNotProvisioned('Incomplete approved PostgreSQL metadata for dbt')
    extra=connection.get('extra') or {}
    if extra.get('sslmode')!='verify-full':raise ValueError('dbt requires authenticated TLS')
    password_env=project.get('dbt_password_env','DBT_ENV_SECRET_PASSWORD')
    if not re.fullmatch(r'DBT_ENV_SECRET_[A-Z][A-Z0-9_]*',password_env):raise ValueError('Invalid secret environment reference')
    password = '' if certificate_only(contracts[0], policy) else "{{ env_var('" + password_env + "') }}"
    output={'type':'postgres','host':connection['host'],'port':connection['port'],
            'dbname':connection['schema'],'user':connection['login'],'schema':schema,'threads':1,
            'password':password,**{k:v for k,v in extra.items() if k in ('sslmode','sslrootcert','sslcert','sslkey','connect_timeout')}}
    return {name:{'target':project['environment'],'outputs':{project['environment']:output}}}


def write(project,project_yml,policy,directory):
    data=profile(project,project_yml,policy)
    folder=Path(directory)/project['id']
    folder.mkdir(parents=True,exist_ok=True)
    (folder/'profiles.yml').write_text(yaml.safe_dump(data,sort_keys=True),encoding='utf-8')
