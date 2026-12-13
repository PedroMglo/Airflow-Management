"""Execute the consumer's synthetic dlt/dbt code against a disposable PostgreSQL.

This test is not a production deployment or an Airflow execution. It requires
fixture-only roles, no host socket/secrets, a read-only source and disposable /test.
"""
import argparse
import json
import os
import shutil
import subprocess
import uuid
from datetime import UTC, datetime
from pathlib import Path

import psycopg2

parser=argparse.ArgumentParser()
parser.add_argument('--source',type=Path,required=True)
parser.add_argument('--output',type=Path,required=True)
args=parser.parse_args()
source=args.source.resolve();output=args.output.resolve();output.mkdir(parents=True,exist_ok=True)
if not Path('/test/DISPOSABLE-REFERENCE-FIXTURE').is_file():
    raise SystemExit('Only the explicitly disposable isolated fixture is permitted')
DLT='/opt/airflow/runtimes/casa-inteligente-dlt/bin/python'
DBT='/opt/airflow/runtimes/casa-inteligente/bin/dbt'
DSN='postgresql://fixture_raw:fixture@postgres:5432/casa_inteligente_conformance?sslmode=disable'
checks=[]
env=os.environ.copy()
env.update(DESTINATION__POSTGRES__CREDENTIALS=DSN,DLT_PROJECT_DIR=str(source/'dlt'),
           DLT_CONFIG_FOLDER='.dlt',DLT_DATA_DIR='/test/dlt-state',DLT_USE_JSON='simplejson',
           RUNTIME__DLTHUB_TELEMETRY='false',OPENLINEAGE_CONFIG='/test/openlineage.yml',
           OPENLINEAGE_NAMESPACE='isolated-reference-conformance',
           OPENLINEAGE_CONTEXT=json.dumps({'parent':{'run':{'runId':str(uuid.uuid4())},'job':{'namespace':'isolated-reference-conformance','name':'fixture-parent'}}}))
Path('/test/openlineage.yml').write_text('transport:\n  type: file\n  log_file_path: '+str(output/'lineage.jsonl')+'\n  append: true\n')
profiles=Path('/test/profiles');profiles.mkdir(exist_ok=True)
(profiles/'profiles.yml').write_text('''casa_inteligente:
  target: conformance
  outputs:
    conformance:
      type: postgres
      host: postgres
      port: 5432
      user: fixture_dbt
      password: fixture
      dbname: casa_inteligente_conformance
      schema: staging
      threads: 1
      sslmode: disable
''')
env.update(DBT_LOG_PATH=str(output/'dbt-logs'),DBT_PROFILES_DIR=str(profiles),CASA_MIGRATION_RAW_SCHEMA='unavailable_migration_fixture')


def record(name,expected,observed):
    status='PASS' if expected==observed else 'FAIL'
    checks.append({'test':name,'expected':expected,'observed':observed,'status':status})
    if status!='PASS':raise AssertionError(name+': '+repr(observed))


def sql(statement,role='raw'):
    connection=DSN if role=='raw' else DSN.replace('fixture_raw','fixture_dbt')
    with psycopg2.connect(connection) as conn,conn.cursor() as cur:
        cur.execute(statement)
        return cur.fetchall() if cur.description else []


def command(name,argv,*,fails=False,cwd=None):
    result=subprocess.run(argv,env=env,cwd=cwd or source,text=True,stdout=subprocess.PIPE,stderr=subprocess.STDOUT,check=False,timeout=180)
    (output/(name+'.log')).write_text(result.stdout)
    record(name+' exit',not fails,result.returncode==0)
    return result


def load(name,batch=2,scenario='normal',fails=False):
    return command(name,[DLT,str(source/'dlt/pipelines/synthetic_energy.py'),'--batch',str(batch),
                         '--scenario',scenario,'--artifacts',str(output/name)],fails=fails,cwd=source/'dlt')


def raw_count(name,expected):
    observed=sql('select count(*),count(distinct reading_id) from raw.energy_readings')[0]
    record(name,[expected,expected],list(observed))


def dbt(name,operation,*extra,fails=False):
    target=output/name
    command(name,[DBT,*operation.split(),'--project-dir',str(source/'dbt'),'--profiles-dir',str(profiles),
                  '--target-path',str(target),'--no-use-colors','--select','tag:conformance',*extra],fails=fails)
    return target


def pipeline_api(name,body):
    code="import dlt,json; p=dlt.pipeline(pipeline_name='casa_inteligente_synthetic_energy',destination='postgres',dataset_name='raw'); "+body
    return command(name,[DLT,'-c',code],cwd=source/'dlt')


try:
    load('full-load',1);raw_count('initial primary keys',6)
    load('incremental',2);raw_count('incremental primary keys',10)
    load('same-window-replay',2);raw_count('replay no duplication',10)
    load('late-data',2,'late');raw_count('late event accepted using revision cursor',11)
    load('duplicate-records',2,'duplicate');raw_count('source duplicates deduplicated',11)
    first=dbt('dbt-initial','build')
    record('physical schemas',True,all(sql("select to_regclass('"+name+"') is not null",role='dbt')[0][0] for name in ['staging.stg_energy_readings','intermediate.int_energy_intervals','marts.energy_daily']))
    record('mart reconciliation',11,sql('select sum(reading_count)::int from marts.energy_daily',role='dbt')[0][0])
    load('historical-revisions',3);raw_count('revision updates do not duplicate historical readings',11)
    target=dbt('dbt-incremental','build')
    record('incremental model rows',11,sql('select count(*) from intermediate.int_energy_intervals',role='dbt')[0][0])
    dbt('dbt-historical-rebuild','build','--full-refresh')
    record('historical rebuild reconciliation',11,sql('select sum(reading_count)::int from marts.energy_daily',role='dbt')[0][0])
    load('extraction-failure',3,'extract_fail',True);raw_count('failed extraction commits no new rows',11)
    load('extraction-retry',3);raw_count('recovered extraction preserves keys',11)
    inspected=pipeline_api('checkpoint-path','print(json.dumps({"working_dir":p.working_dir}))')
    metadata=next(json.loads(line) for line in inspected.stdout.splitlines() if line.startswith('{"working_dir"'))
    working=Path(metadata['working_dir']).resolve()
    if not working.is_relative_to('/test/dlt-state') or working.name!='casa_inteligente_synthetic_energy':
        raise ValueError('Refuse to remove any non-fixture working directory')
    shutil.rmtree(working)  # Only this explicitly disposable test pipeline directory.
    load('destination-checkpoint-recovery',3)
    raw_count('state restored from destination without duplication',11)
    recovered=json.loads((output/'destination-checkpoint-recovery/load_info.json').read_text())
    record('restored cursor filters already committed source revisions',0,recovered['rows'].get('energy_readings',0))
    load('schema-freeze-rejection',3,'schema_freeze',True)
    raw_count('frozen schema rejected before destination change',11)
    pipeline_api('abort-frozen-test-packages','p.abort_packages()')
    sql('alter table raw.energy_readings add constraint fixture_reject_reading check (reading_id<>12)')
    load('load-job-failure',3,'schema_evolve',True)
    raw_count('failed merge leaves raw data unchanged',11)
    sql('alter table raw.energy_readings drop constraint fixture_reject_reading')
    # Retry the original persisted native load package after repairing the
    # fixture constraint. No re-extraction or replacement checkpoint store.
    pipeline_api('retry-pending-test-load','info=p.load(); info.raise_on_failed_jobs()')
    load('schema-evolution-and-recovery',3,'schema_evolve')
    raw_count('load recovery and evolved schema',12)
    record('new column present',True,sql("select exists(select 1 from information_schema.columns where table_schema='raw' and table_name='energy_readings' and column_name='quality_flag')")[0][0])
    dbt('dbt-after-recovery','build')
    load('bad-quality-fixture',3,'quality_fail')
    dbt('dbt-run-bad-quality','run')
    failed=dbt('dbt-rejects-bad-quality','test',fails=True)
    results=json.loads((failed/'run_results.json').read_text())
    record('native dbt failure result',True,any(item['status']=='fail' for item in results['results']))
    record('official artifacts preserved',True,all((first/name).exists() for name in ['manifest.json','run_results.json']))
    dbt('dbt-freshness','source freshness')
    dbt('dbt-documentation','docs generate')
    lines=(output/'lineage.jsonl').read_text().splitlines()
    events=[json.loads(line) for line in lines]
    record('dlt lineage actual START COMPLETE FAIL',True,{'START','COMPLETE','FAIL'}<={v['eventType'] for v in events})
    env['PATH']=str(Path(DBT).parent)+os.pathsep+env.get('PATH',os.defpath)
    command('dbt-official-lineage',[str(Path(DBT).with_name('python')),str(source/'scripts/dbt_lineage.py'),'--project-dir',str(source/'dbt'),'--profiles-dir',str(profiles),'--target-path',str(first)])
    all_events=[json.loads(line) for line in (output/'lineage.jsonl').read_text().splitlines()]
    record('official dbt model lineage emitted',True,any('energy_daily' in event['job']['name'] for event in all_events))
    completed=[e for e in all_events if e['eventType']=='COMPLETE']
    ingestion=next(e for e in completed if e['job']['name']=='casa_inteligente_synthetic_energy' and e['outputs'])
    staging=next(e for e in completed if 'stg_energy_readings.build.run' in e['job']['name'])
    physical=lambda dataset:(dataset['namespace'],dataset['name'])
    record('dlt/dbt identical physical PostgreSQL dataset',physical(ingestion['outputs'][0]),physical(staging['inputs'][0]))
    models=[e for e in completed if '.build.run' in e['job']['name']]
    seen={physical(d) for d in ingestion['outputs']}
    for event in models:
        record('connected dbt inputs: '+event['job']['name'],True,all(physical(d) in seen for d in event['inputs']))
        seen.update(physical(d) for d in event['outputs'])
    record('lineage reaches physical marts table',True,('postgres://postgres:5432','casa_inteligente_conformance.marts.energy_daily') in seen)
    record('dbt parent context retained',True,all(e['run'].get('facets',{}).get('parent') for e in models))
    status='PASS'
except Exception as exc:  # noqa: BLE001 - record fixture failure, then exit nonzero
    status='FAIL'
    checks.append({'test':'fixture execution','status':'FAIL','error_type':type(exc).__name__,'message':str(exc)[:500]})
finally:
    report={'status':status,'executed_at':datetime.now(UTC).isoformat(),'scope':'isolated synthetic consumer dlt/dbt; not live Airflow/Marquez deployment',
            'checks':checks,'limitations':['Fixture uses local trust/SSL disabled; live TLS/role evidence is separate.','Airflow scheduling, callbacks, Assets and connected Marquez graph are not tested by this fixture.']}
    (output/'report.json').write_text(json.dumps(report,indent=2)+'\n')
    print(json.dumps(report,indent=2))
if status!='PASS':raise SystemExit(1)
