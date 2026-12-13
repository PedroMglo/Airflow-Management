"""Real positive/negative grants using only new conformance fixtures and roles."""
import json
import os
import subprocess
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]
SECRET=ROOT/'.local/secrets'
results=[]


def query(role,database,statement,success=True,cert_role=None):
    cert_role=cert_role or role
    original=role=='airflow_metadata'
    password=SECRET/('database-password' if original else role+'.password')
    cert=SECRET/('client.crt' if cert_role=='airflow_metadata' else cert_role+'.crt')
    key=SECRET/('client.key' if cert_role=='airflow_metadata' else cert_role+'.key')
    env=os.environ.copy()
    env.update(PGPASSWORD=password.read_text().strip(),PGHOST='localhost',PGPORT='5432',
               PGUSER=role,PGDATABASE=database,PGSSLMODE='verify-full',
               PGSSLROOTCERT=str(SECRET/'ca.crt'),PGSSLCERT=str(cert),PGSSLKEY=str(key),PGCONNECT_TIMEOUT='5')
    p=subprocess.run(['psql','-X','-v','ON_ERROR_STOP=1','-At','-c',statement],env=env,capture_output=True,text=True,check=False)
    observed=p.returncode==0
    record={'role':role,'database':database,'query':statement,'expected':'ALLOW' if success else 'DENY',
            'observed':'ALLOW' if observed else 'DENY','status':'PASS' if observed==success else 'FAIL'}
    results.append(record)
    if observed!=success:
        print(json.dumps(record))
        raise AssertionError('Permission test did not match authorization')
    return p.stdout.strip()


query('casa_inteligente_test_raw','casa_inteligente_conformance','CREATE TABLE IF NOT EXISTS raw.platform_permission_probe(id integer primary key); INSERT INTO raw.platform_permission_probe VALUES(1) ON CONFLICT DO NOTHING;')
query('casa_inteligente_test_raw','casa_inteligente_conformance','SELECT count(*) FROM raw.platform_permission_probe;')
query('casa_inteligente_test_raw','casa_inteligente_conformance','CREATE TABLE staging.forbidden_raw_write(id integer);',False)
query('casa_inteligente_test_raw','casa_inteligente_conformance','CREATE SCHEMA forbidden_new_schema;',False)
query('casa_inteligente_test_dbt','casa_inteligente_conformance','SELECT count(*) FROM raw.platform_permission_probe;')
query('casa_inteligente_test_dbt','casa_inteligente_conformance','INSERT INTO raw.platform_permission_probe VALUES(2);',False)
query('casa_inteligente_test_dbt','casa_inteligente_conformance','CREATE TEMPORARY TABLE platform_temporary_probe(id integer);')
query('casa_inteligente_test_raw','casa_inteligente_conformance','CREATE TEMPORARY TABLE platform_temporary_probe(id integer);',False)
for schema in ['staging','intermediate','marts']:
    query('casa_inteligente_test_dbt','casa_inteligente_conformance','CREATE TABLE IF NOT EXISTS '+schema+'.platform_permission_probe(id integer);')
for role in ['casa_inteligente_test_raw','casa_inteligente_test_dbt','marquez_metadata']:
    own='marquez_metadata' if role=='marquez_metadata' else 'casa_inteligente_conformance'
    value=query(role,own,'SELECT rolsuper,rolcreatedb,rolcreaterole FROM pg_roles WHERE rolname=current_user;')
    assert value=='f|f|f',value
    for other in ['airflow_metadata','marquez_metadata','casa_inteligente_conformance','postgres']:
        if other!=own:query(role,other,'SELECT 1;',False)
query('airflow_metadata','casa_inteligente_conformance','SELECT 1;',False)
query('casa_inteligente_test_dbt','casa_inteligente_conformance','SELECT 1;',False,cert_role='casa_inteligente_test_raw')
report={'status':'PASS','checks':results}
(ROOT/'docs/evidence/POSTGRES-PERMISSIONS.json').write_text(json.dumps(report,indent=2)+'\n')
print('PASS: '+str(len(results))+' real PostgreSQL grants, negative writes, cross-database and certificate identity checks')
