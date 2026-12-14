"""Create an empty, separately authenticated Airflow metadata database.

Never reset existing roles/passwords, drop data or alter another environment.
Only fixed central environment policy selects database/role; HBA is a narrow
role-specific include. PostgreSQL reload does not interrupt existing sessions.
"""
import argparse
import json
import re
import subprocess
import sys
from pathlib import Path

ROOT=Path(__file__).resolve().parents[2]
sys.path[:0]=[str(ROOT/'scripts')]
from platform_environment import environment, state_root


def sql(container,text):
    result=subprocess.run(['docker','exec','-i','-u','postgres',container,'psql','-X','-At','-v','ON_ERROR_STOP=1','-d','postgres'],input=text,text=True,capture_output=True,check=False)
    if result.returncode:raise RuntimeError('Native PostgreSQL administrative operation failed; inspect private server logs')
    return result.stdout.strip()


def provision(target_environment,*,container='pmglo-postgresql',state_directory=None):
    config=environment(target_environment)
    role=config['metadata_role'];database=config['metadata_database']
    if not all(re.fullmatch(r'[a-z][a-z0-9_]{0,62}',v) for v in (role,database)):
        raise ValueError('Invalid central metadata identity')
    state=Path(state_directory) if state_directory is not None else state_root(target_environment)
    password_file=state/'secrets/database-password'
    if not password_file.is_file() or password_file.is_symlink() or password_file.stat().st_mode&0o077:
        raise ValueError('Private environment bootstrap required')
    password=password_file.read_text().strip()
    if not re.fullmatch('[A-Za-z0-9_-]{32,128}',password):raise ValueError('Unexpected password encoding')
    exists=sql(container,f"SELECT 1 FROM pg_roles WHERE rolname='{role}'")
    marker=state/'postgres-environment.json'
    if exists and not marker.exists():
        raise ValueError('Existing metadata role without this environment receipt; manual adoption required')
    if not exists:
        sql(container,"SET log_statement='none'; CREATE ROLE "+role+" LOGIN NOSUPERUSER NOCREATEDB NOCREATEROLE NOREPLICATION CONNECTION LIMIT 40 PASSWORD '"+password+"';")
        # Private recovery marker permits idempotent retry after a partial provisioning.
        marker.write_text(json.dumps({'environment':config['id'],'database':database,'role':role,'status':'ROLE_CREATED'}))
        marker.chmod(0o600)
    identity=json.loads(marker.read_text())
    if any(identity[k]!=v for k,v in [('environment',config['id']),('database',database),('role',role)]):
        raise ValueError('Environment receipt identity mismatch')
    if sql(container,f"SELECT rolsuper OR rolcreatedb OR rolcreaterole OR rolreplication FROM pg_roles WHERE rolname='{role}'")!='f':
        raise ValueError('Metadata role unexpectedly privileged')
    owner=sql(container,f"SELECT pg_get_userbyid(datdba) FROM pg_database WHERE datname='{database}'")
    if owner and owner!=role:raise ValueError('Database belongs to another identity')
    if not owner:sql(container,f'CREATE DATABASE {database} OWNER {role};')
    sql(container,f'REVOKE ALL ON DATABASE {database} FROM PUBLIC; GRANT CONNECT,TEMPORARY ON DATABASE {database} TO {role};')
    hba=sql(container,'SHOW hba_file;')
    if not hba.startswith('/var/lib/postgresql/') or not re.fullmatch(r'/[A-Za-z0-9_./-]+',hba):
        raise ValueError('Unexpected PostgreSQL HBA location')
    fragment=str(Path(hba).parent/f"data-platform-{config['id']}-metadata.conf")
    content=f'hostssl {database} {role} all scram-sha-256 clientcert=verify-full\nhost all {role} all reject\n'
    def write(path,data):
        subprocess.run(['docker','exec','-i','-u','postgres',container,'sh','-ec','umask 077; cat > "$1"','sh',path],input=data,text=True,check=True,capture_output=True)
    write(fragment,content)
    include=fragment+'.include';write(include,"include_if_exists '"+fragment+"'\n")
    # Compare exact include lines, retain prior content and a before-first-change copy.
    script='''if ! grep -Fxq -f "$2" "$1"; then
      test -f "$1.before-env-""$3" || cp -p "$1" "$1.before-env-""$3"
      cat "$2" "$1" > "$1.env-next"
      chmod 600 "$1.env-next"
      mv "$1.env-next" "$1"
    fi'''
    subprocess.run(['docker','exec','-u','postgres',container,'sh','-ec',script,'sh',hba,include,config['id']],check=True,capture_output=True)
    if sql(container,"SELECT error FROM pg_hba_file_rules WHERE error IS NOT NULL"):
        raise RuntimeError('HBA parse failed; server not reloaded')
    sql(container,'SELECT pg_reload_conf();')
    result=identity|{'status':'PROVISIONED','hba':'narrow metadata-role include','restart':False}
    marker.write_text(json.dumps(result));marker.chmod(0o600)
    return result


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--environment',choices=['dev','prd'],required=True)
    parser.add_argument('--container',default='pmglo-postgresql')
    parser.add_argument('--state-directory',type=Path)
    args=parser.parse_args()
    print(json.dumps(provision(args.environment,container=args.container,state_directory=args.state_directory)))
