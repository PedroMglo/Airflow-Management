"""Native metastore visibility must not supply backend credentials."""
import json
import subprocess
import sys
from pathlib import Path

r=Path(__file__).resolve().parents[1];sys.path.insert(0,str(r/'scripts'))
from airflow_api import client


def main():
    api=client();rows=api('/api/v2/connections?limit=100')['connections'];image=json.loads((r/'.local/deployments/current.json').read_text())['image']
    code="""import json,sys
    from airflow.sdk import Connection
    from airflow.providers.postgres.hooks.postgres import PostgresHook
    v=json.load(sys.stdin)
    c=Connection(conn_id=v['connection_id'],**{k:v.get(k) for k in ['conn_type','host','port','schema','login','password','extra']})
    ok,message=PostgresHook(connection=c).test_connection()
    print(json.dumps({'connected':ok,'no_password_supplied':'no password supplied' in str(message).lower()}))
    """
    cmd=['docker','run','--rm','--network','ai-local-postgres-external','--user','1000:0','--cap-drop','ALL','--security-opt','no-new-privileges','--read-only','--memory','384m','--cpus','1','--tmpfs','/tmp:rw,size=32m,uid=1000,gid=0','--env','AIRFLOW_HOME=/tmp/airflow','--entrypoint','python','-i']
    for src,dst in [('ca.crt','ca.crt'),('casa_inteligente_test_raw.crt','raw.crt'),('casa_inteligente_test_raw.key','raw.key'),('casa_inteligente_test_dbt.crt','dbt.crt'),('casa_inteligente_test_dbt.key','dbt.key')]:cmd+=['-v',str(r/'.local/secrets'/src)+':/run/project-secrets/'+dst+':ro,z']
    checks=[]
    for row in rows:
     if row['connection_id'] not in ['casa_inteligente_test_raw','casa_inteligente_test_dbt']:continue
     if row.get('password'):raise RuntimeError('UI record contains a password')
     result=subprocess.run(cmd+[image,'-c',code],input=json.dumps(row),text=True,capture_output=True,check=True,timeout=30)
     found=json.loads(result.stdout.splitlines()[-1]);checks.append({'connection_id':row['connection_id'],**found})
     if found['connected'] or not found['no_password_supplied']:raise AssertionError('Expected native SCRAM missing-password denial')
    report={'status':'PASS','checks':checks,'scope':'New UI records alone cannot authenticate, even with client TLS files; official PostgresHook rejected missing SCRAM password. No backend credentials supplied or changed.'}
    (r/'.local/connection-visibility-negative.json').write_text(json.dumps(report,indent=2)+'\n');print(json.dumps(report,indent=2))


if __name__=='__main__':main()
