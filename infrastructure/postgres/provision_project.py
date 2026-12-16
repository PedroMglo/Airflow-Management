"""Native PostgreSQL onboarding from reviewed administrative bindings only.

Creates only a new project's empty environment databases and bounded roles.
No role/password resets, drops, migrations or interpretation of consumer SQL.
"""
import argparse
import fcntl
import json
import re
import subprocess
import sys
from contextlib import ExitStack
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


def project_databases(entries, environment_id):
    databases = {}
    assignments = {}
    for entry in entries.values():
        database, role = entry['schema'], entry['login']
        if not all(re.fullmatch('[a-z][a-z0-9_]{2,62}', value) for value in (database, role)):
            raise ValueError('Centrally registered database and bounded role names required')
        if not database.endswith('_' + environment_id):
            raise ValueError('Database must identify its administrative environment')
        if assignments.setdefault(role, database) != database:
            raise ValueError('A workload role may only connect to one project database')
        databases.setdefault(database, set()).add(role)
    if not databases:
        raise ValueError('At least one centrally registered database and role required')
    if len(databases) > 1 and any(not role.endswith('_' + environment_id) for role in assignments):
        raise ValueError('Multi-database workload roles must identify their administrative environment')
    return {database: sorted(roles) for database, roles in sorted(databases.items())}


def hba_rules(databases):
    roles = ','.join(sorted({role for group in databases.values() for role in group}))
    lines = [
        f"hostssl {database} {','.join(group)} all scram-sha-256 clientcert=verify-full"
        for database, group in databases.items()
    ]
    if len(databases) > 1:
        lines.append(f'local all {roles} reject')
    lines.append(f'host all {roles} all reject')
    return '\n'.join(lines) + '\n'


def prepare_database(container, database, roles, entries, *, tabular):
    if not sql(container,f"SELECT 1 FROM pg_database WHERE datname='{database}'"):
        options = '' if tabular else ' ALLOW_CONNECTIONS false'
        sql(container,f'CREATE DATABASE {database}{options};')
    privileges = 'CONNECT,TEMPORARY' if tabular else 'CONNECT'
    enable = '' if tabular else f'ALTER DATABASE {database} ALLOW_CONNECTIONS true; '
    sql(container, f'BEGIN; REVOKE ALL ON DATABASE {database} FROM PUBLIC; '
        f'GRANT {privileges} ON DATABASE {database} TO '+','.join(roles)+'; '+enable+'COMMIT;')
    statements=['REVOKE ALL ON SCHEMA public FROM PUBLIC;']
    if tabular:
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
    sql(container,'\n'.join(['BEGIN;', *statements, 'COMMIT;']),database)


def install_project_hba(container, hba, suffix, databases):
    fragment = str(Path(hba).parent / ('data-platform-' + suffix + '.conf'))
    include = f'include {fragment}'
    rules = hba_rules(databases)
    # Keep one fragment per project, with per-database rules and a final reject
    # before broader rules. An existing fragment must still match the receipt.
    command = '''
        umask 077
        cat > "$2.next"
        if test -f "$2"; then
            if ! cmp -s "$2.next" "$2"; then rm "$2.next"; exit 1; fi
            rm "$2.next"
        else
            mv "$2.next" "$2"
        fi
        if ! grep -Fxq "$3" "$1"; then
            test -f "$1.before-project-$4" || cp -p "$1" "$1.before-project-$4"
            { printf '%s\\n' "$3"; cat "$1"; } > "$1.project-next"
            mv "$1.project-next" "$1"
            printf 'installed'
        fi
    '''
    changed = subprocess.run(
        ['docker','exec','-i','-u','postgres',container,'sh','-ec',command,'sh',hba,fragment,include,suffix],
        input=rules,text=True,check=True,capture_output=True,
    ).stdout == 'installed'
    try:
        if sql(container,'SELECT error FROM pg_hba_file_rules WHERE error IS NOT NULL'):
            raise ValueError('Invalid project HBA; not reloaded')
        if sql(container,f"SELECT count(*) FROM pg_hba_file_rules WHERE file_name='{fragment}'") != str(len(rules.splitlines())):
            raise ValueError('Project HBA rules are missing from the effective configuration file')
        if sql(container,'SELECT pg_reload_conf();') != 't':
            raise RuntimeError('PostgreSQL rejected the project HBA reload')
    except (RuntimeError, ValueError):
        if changed:
            # Remove only this include from the current file, retaining any
            # other lines and the pre-change backup for recovery.
            undo = 'umask 077; awk -v line="$2" \'$0 != line\' "$1" > "$1.project-next"; mv "$1.project-next" "$1"'
            subprocess.run(['docker','exec','-u','postgres',container,'sh','-ec',undo,'sh',hba,include],
                           check=True,capture_output=True)
            sql(container,'SELECT pg_reload_conf();')
        raise


def provision(project_id,ca,*,container='pmglo-postgresql'):
    config=authority();selected=environment();state=state_root(root=ROOT)
    entries={ref:v for ref,v in config['credential_refs'].items() if v['project_id']==project_id}
    if not re.fullmatch(r'[a-z0-9][a-z0-9-]{1,63}', project_id):
        raise ValueError('Invalid administrative project identity')
    databases=project_databases(entries, selected['id'])
    roles=sorted({role for group in databases.values() for role in group})
    tabular=len(databases)==1
    identity=state/'postgres-projects'/project_id;identity.mkdir(mode=0o700,parents=True,exist_ok=True)
    marker=identity/'receipt.json'
    expected={'project_id':project_id,'environment':selected['id'],'roles':roles}
    if tabular:
        expected['database'] = next(iter(databases))
    else:
        expected['databases'] = databases
    if marker.exists():
        existing = json.loads(marker.read_text())
        if any(existing.get(key) != value for key, value in expected.items()):
            raise ValueError('Existing project identity differs; migration requires review')
    if not marker.exists() and (any(sql(container,f"SELECT 1 FROM pg_database WHERE datname='{database}'") for database in databases)
            or any(sql(container,f"SELECT 1 FROM pg_roles WHERE rolname='{role}'") for role in roles)):
        raise ValueError('Refuse adoption of unowned pre-existing database or role')
    hba=sql(container,'SHOW hba_file;')
    if not re.fullmatch('/var/lib/postgresql/[A-Za-z0-9_./-]+',hba):raise ValueError('Unexpected HBA path')
    if sql(container,'SELECT error FROM pg_hba_file_rules WHERE error IS NOT NULL'):
        raise ValueError('Invalid existing HBA; provisioning has not started')
    atomic_json(marker,expected|{'status':'PROVISIONING'})
    install_project_hba(container, hba, selected['id'] + '-' + project_id, databases)
    credentials_file=state/'secrets/connection-credentials.json'
    credentials=json.loads(credentials_file.read_text()) if credentials_file.exists() else {}
    for ref,entry in entries.items():
        role=entry['login'];folder=identity/role;folder.mkdir(mode=0o700,exist_ok=True)
        password=token(folder,'password')
        if not sql(container,f"SELECT 1 FROM pg_roles WHERE rolname='{role}'"):
            sql(container,"SET log_statement='none'; CREATE ROLE "+role+" LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION PASSWORD '"+password+"';")
        if sql(container,f"SELECT NOT rolcanlogin OR rolsuper OR rolcreatedb OR rolcreaterole OR rolreplication OR rolbypassrls "
               f"OR EXISTS (SELECT FROM pg_auth_members WHERE member=r.oid) FROM pg_roles r WHERE rolname='{role}'")!='f':
            raise ValueError('Workload role unexpectedly privileged')
        certificate(folder,Path(ca),role)
        for suffix,source in [('crt','client.crt'),('key','client.key')]:
            write_once(state/'secrets'/(role+'.'+suffix),(folder/source).read_text())
        write_once(state/'secrets/ca.crt',(folder/'ca.crt').read_text())
        credential={'conn_type':'postgres','login':role,'password':password}
        if ref in credentials and credentials[ref]!=credential:raise ValueError('Existing credential differs; never reset silently')
        credentials[ref]=credential
    for database, group in databases.items():
        prepare_database(container, database, group, entries, tabular=tabular)
    atomic_json(credentials_file,credentials)
    result=expected|{'status':'PROVISIONED','restart':False,'data_migrated':False}
    atomic_json(marker,result)
    return result


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('--project-id',required=True);parser.add_argument('--ca-dir',required=True,type=Path);args=parser.parse_args()
    with ExitStack() as locks:
        for target in ('dev', 'prd'):
            folder = state_root(target, root=ROOT)
            if target != environment()['id'] and not folder.is_dir():
                continue
            lock = locks.enter_context((folder/'deploy.lock').open('a'))
            fcntl.flock(lock,fcntl.LOCK_EX)
        print(json.dumps(provision(args.project_id,args.ca_dir)))
