"""One opt-in live synthetic credential lifecycle; always restore original bytes."""
import argparse
import fcntl
import hashlib
import json
import os
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

ROOT=Path.cwd()
sys.path.insert(0,str(ROOT/'scripts'))
from airflow_api import client
from deployments import get_project
from gitops_deploy import active_runs
from reconcile_workflow import run
from resource_requests import authority, gh

DAG='casa-inteligente.energy.conformance'
REF='casa_inteligente_conformance_raw'
KEY='casa-inteligente:connection:casa_inteligente_test_raw'
parser=argparse.ArgumentParser()
parser.add_argument('--case',choices=['missing','invalid'],required=True)
args=parser.parse_args()
FOLDER=ROOT/'.local'/('connection-recovery-'+args.case)
FOLDER.mkdir(mode=0o700,exist_ok=False)
path=ROOT/'.local/secrets/connection-credentials.json'
backend=ROOT/'.local/secrets/native-connections/connections.json'
original=path.read_bytes()
backup=FOLDER/'credentials.backup'
backup.touch(mode=0o600);backup.write_bytes(original)
report={'status':'RUNNING','started_at':datetime.now(UTC).isoformat(),'cases':[]}
probe=None
project=get_project('casa-inteligente')
if project['environment']!='conformance' or not project['enabled']:
    raise RuntimeError('Only the enabled synthetic conformance deployment may be tested')
api=client();before=api('/api/v2/dags/'+DAG)
repo=authority()['repository']

def save():
    (FOLDER/'report.json').write_text(json.dumps(report,indent=2)+'\n')

def state():
    return json.loads((ROOT/'.local/generated/authorization/resources.json').read_text())['resources'][KEY]

def snapshot(label):
    value=state();dag=client()('/api/v2/dags/'+DAG)
    issue=gh('GET',f'repos/{repo}/issues/7')
    item={'case':label,'status':value['status'],'request_sha256':value['request_sha256'],
        'issue':value['issue'],'issue_state':issue['state'],'issue_comments':issue['comments'],
        'bundle_version':dag['bundle_version'],'paused':dag['is_paused'],
        'tags':[t['name'] for t in dag['tags']],
        'backend_sha256':hashlib.sha256(backend.read_bytes()).hexdigest()}
    report['cases'].append(item);save();print(json.dumps(item),flush=True)
    return item

save()
with (ROOT/'.local/deploy.lock').open('a') as lock:
    fcntl.flock(lock,fcntl.LOCK_EX)
    if active_runs(client()):raise RuntimeError('No fault may overlap an active execution')
    initial=snapshot('before')
    if initial['status']!='VERIFIED':raise RuntimeError('Baseline must already be verified')
    try:
        values=json.loads(original)
        if REF not in values:raise RuntimeError('Synthetic credential identity is unavailable')
        missing=json.loads(original)
        if args.case=='missing':del missing[REF]
        else:missing[REF]['password']='synthetic-negative-test-not-a-secret'
        path.write_text(json.dumps(missing));os.chmod(path,0o600)
        run()
        absent=snapshot(args.case+'_credentials')
        assert absent['status']=={'missing':'PENDING_CREDENTIALS','invalid':'PENDING_CONNECTIVITY'}[args.case]
        assert absent['issue_state']=='open'
        assert absent['backend_sha256']==initial['backend_sha256']
        assert 'connections:pending' in absent['tags']
        assert absent['bundle_version']==before['bundle_version']
        api=client();api('/api/v2/dags/'+DAG,{'is_paused':False},'PATCH')
        probe='platform_pending_optout_'+datetime.now(UTC).strftime('%Y%m%dT%H%M%SZ')
        base='/api/v2/dags/'+DAG+'/dagRuns/'+probe
        api('/api/v2/dags/'+DAG+'/dagRuns',{'dag_run_id':probe,'logical_date':None,
            'conf':{'execute_conformance':False,'batch':2,'scenario':'normal'}},'POST')
        time.sleep(20)
        api=client();tasks=api(base+'/taskInstances')['task_instances']
        report['premature_trigger']={'run_id':probe,'run_state':api(base)['state'],
            'tasks':[{k:t.get(k) for k in ['task_id','state','try_number','pool','start_date','queued_when','hostname','pid']} for t in tasks],
            'asset_events':api('/api/v2/assets/events?source_dag_id='+DAG+'&source_run_id='+probe)['total_entries']}
        assert tasks and all(t['state'] in [None,'scheduled'] and not t.get('queued_when') and not t.get('hostname') and not t.get('pid') and not t.get('start_date') for t in tasks)
        assert report['premature_trigger']['asset_events']==0
        api(base,{'state':'failed'},'PATCH');probe=None
        api('/api/v2/dags/'+DAG,{'is_paused':before['is_paused']},'PATCH')
        report['negative_cases_passed']=True
    finally:
        if probe:
            client()('/api/v2/dags/'+DAG+'/dagRuns/'+probe,{'state':'failed'},'PATCH')
        path.write_bytes(original);os.chmod(path,0o600)
        client()('/api/v2/dags/'+DAG,{'is_paused':before['is_paused']},'PATCH')
        run()
        restored=snapshot('restored')
        report['original_credential_bytes_restored']=path.read_bytes()==original
        report['recovery_passed']=restored['status']=='VERIFIED' and restored['issue_state']=='closed' and 'connections:pending' not in restored['tags'] and restored['paused']==before['is_paused'] and restored['request_sha256']==initial['request_sha256'] and restored['issue']==initial['issue'] and restored['bundle_version']==before['bundle_version']
        report['status']='PASS' if report.get('negative_cases_passed') and report['recovery_passed'] else 'FAIL'
        report['completed_at']=datetime.now(UTC).isoformat();save()
print(json.dumps({'status':report['status'],'report':str(FOLDER/'report.json')}))
