"""Native PostgreSQL onboarding from reviewed administrative bindings only.

Creates only a new project's empty environment database and bounded layer roles.
No role/password resets, drops, migrations or interpretation of consumer SQL.
"""
import argparse
import fcntl
import json
import re
import subprocess
import sys
from pathlib import Path

ROOT=Path(__file__).resolve().parents[2]
sys.path.insert(0,str(ROOT/'scripts'))
from bootstrap_secrets import certificate, token, write_once
from platform_environment import environment, state_root
from provision_connections import atomic_json
from resource_requests import authority


def sql(container,text,database='postgres'):
    result=subprocess.run(['docker','exec','-i','-u','postgres',container,'psql','-X','-At','-v','ON_ERROR_STOP=1','-d',database],input=text,text=True,capture_output=True,check=False)
    if result.returncode:raise RuntimeError('Native project PostgreSQL provisioning failed; no credentials logged')
    return result.stdout.strip()


def provision(project_id,ca,*,container='pmglo-postgresql'):
    config=authority();selected=environment();state=state_root(root=ROOT)
    entries={ref:v for ref,v in config['credential_refs'].items() if v['project_id']==project_id}
    databases={v['schema'] for v in entries.values()}
    roles={v['login'] for v in entries.values()}
    if len(databases)!=1 or not roles or any(not re.fullmatch('[a-z][a-z0-9_]{2,62}',v) for v in roles|databases):
        raise ValueError('One centrally registered database and bounded roles required')
    database=databases.pop()
    if not database.endswith('_'+selected['id']):raise ValueError('Database must identify its administrative environment')
    identity=state/'postgres-projects'/project_id;identity.mkdir(mode=0o700,parents=True,exist_ok=True)
    marker=identity/'receipt.json'
    expected={'project_id':project_id,'environment':selected['id'],'database':database,'roles':sorted(roles)}
    if marker.exists() and any(json.loads(marker.read_text()).get(k)!=v for k,v in expected.items()):
        raise ValueError('Existing project identity differs; migration requires review')
    if not marker.exists() and (sql(container,f"SELECT 1 FROM pg_database WHERE datname='{database}'") or any(sql(container,f"SELECT 1 FROM pg_roles WHERE rolname='{r}'") for r in roles)):
        raise ValueError('Refuse adoption of unowned pre-existing database or role')
    atomic_json(marker,expected|{'status':'PROVISIONING'})
    credentials_file=state/'secrets/connection-credentials.json'
    credentials=json.loads(credentials_file.read_text()) if credentials_file.exists() else {}
    for ref,entry in entries.items():
        role=entry['login'];folder=identity/role;folder.mkdir(mode=0o700,exist_ok=True)
        password=token(folder,'password')
        if not sql(container,f"SELECT 1 FROM pg_roles WHERE rolname='{role}'"):
            sql(container,"SET log_statement='none'; CREATE ROLE "+role+" LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION PASSWORD '"+password+"';")
        if sql(container,f"SELECT rolsuper OR rolcreatedb OR rolcreaterole OR rolreplication FROM pg_roles WHERE rolname='{role}'")!='f':
            raise ValueError('Workload role unexpectedly privileged')
        certificate(folder,Path(ca),role)
        for suffix,source in [('crt','client.crt'),('key','client.key')]:
            write_once(state/'secrets'/(role+'.'+suffix),(folder/source).read_text())
        write_once(state/'secrets/ca.crt',(folder/'ca.crt').read_text())
        credential={'conn_type':'postgres','login':role,'password':password}
        if ref in credentials and credentials[ref]!=credential:raise ValueError('Existing credential differs; never reset silently')
        credentials[ref]=credential
    if not sql(container,f"SELECT 1 FROM pg_database WHERE datname='{database}'"):sql(container,f'CREATE DATABASE {database};')
    sql(container,f'REVOKE ALL ON DATABASE {database} FROM PUBLIC; GRANT CONNECT,TEMPORARY ON DATABASE {database} TO '+','.join(sorted(roles))+';')
    statements=['REVOKE ALL ON SCHEMA public FROM PUBLIC;']
    for schema in ['raw','raw_staging','staging','intermediate','marts']:
        statements.extend([f'CREATE SCHEMA IF NOT EXISTS {schema};',f'REVOKE ALL ON SCHEMA {schema} FROM PUBLIC;'])
    raw=next((v['login'] for v in entries.values() if v['conn_id'].endswith('_raw')),None)
    dbt=next((v['login'] for v in entries.values() if v['conn_id'].endswith('_dbt')),None)
    if raw:
        statements.append(f'GRANT USAGE,CREATE ON SCHEMA raw,raw_staging TO {raw};')
        if dbt:statements.append(f'ALTER DEFAULT PRIVILEGES FOR ROLE {raw} IN SCHEMA raw GRANT SELECT ON TABLES TO {dbt};')
    if dbt:
        schemas='staging,intermediate,marts'+(',raw' if not raw else '')
        statements.extend([f'GRANT USAGE,CREATE ON SCHEMA {schemas} TO {dbt};',f'GRANT USAGE ON SCHEMA raw TO {dbt};',f'GRANT SELECT ON ALL TABLES IN SCHEMA raw TO {dbt};'])
    sql(container,'\n'.join(statements),database)
    hba=sql(container,'SHOW hba_file;')
    if not re.fullmatch('/var/lib/postgresql/[A-Za-z0-9_./-]+',hba):raise ValueError('Unexpected HBA path')
    fragment=str(Path(hba).parent/('data-platform-'+selected['id']+'-'+project_id+'.conf'))
    content=f"hostssl {database} {','.join(sorted(roles))} all scram-sha-256 clientcert=verify-full\nhost all {','.join(sorted(roles))} all reject\n"
    def write(path,data):
        subprocess.run(['docker','exec','-i','-u','postgres',container,'sh','-ec','umask 077; cat > "$1"','sh',path],input=data,text=True,check=True,capture_output=True)
    write(fragment,content);write(fragment+'.include',"include_if_exists '"+fragment+"'\n")
    script='if ! grep -Fxq -f "$2" "$1"; then test -f "$1.before-project-""$3" || cp -p "$1" "$1.before-project-""$3"; cat "$2" "$1" > "$1.project-next"; chmod 600 "$1.project-next"; mv "$1.project-next" "$1"; fi'
    subprocess.run(['docker','exec','-u','postgres',container,'sh','-ec',script,'sh',hba,fragment+'.include',selected['id']+'-'+project_id],check=True,capture_output=True)
    if sql(container,'SELECT error FROM pg_hba_file_rules WHERE error IS NOT NULL'):raise ValueError('Invalid HBA; not reloaded')
    sql(container,'SELECT pg_reload_conf();')
    atomic_json(credentials_file,credentials)
    result=expected|{'status':'PROVISIONED','restart':False,'data_migrated':False}
    atomic_json(marker,result)
    return result


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--project-id',required=True);parser.add_argument('--ca-dir',required=True,type=Path);args=parser.parse_args()
    with (state_root(root=ROOT)/'deploy.lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX)
        print(json.dumps(provision(args.project_id,args.ca_dir)))
