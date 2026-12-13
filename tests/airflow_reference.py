"""One opt-in synthetic reference execution through the native public API.

Run only after the reviewed GitOps deployment. This verifies the actual Celery
execution, task states and Asset publication; component fixtures are separate.
It never clears tasks, changes grants or touches operational consumer data.
"""
import argparse
import json
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import quote

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'scripts'))
from airflow_api import client
from deployments import get_project

DAG='casa-inteligente.energy.conformance'


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--batch',type=int,choices=[1,2,3],default=1)
    parser.add_argument('--scenario',choices=['normal','late','duplicate','extract_fail','quality_fail','quality_recover'],default='normal')
    parser.add_argument('--expected',choices=['success','failed'],default='success')
    parser.add_argument('--opt-out',action='store_true',help='Test native skipped states without data execution')
    args=parser.parse_args()
    project=get_project('casa-inteligente')
    if project['environment']!='conformance' or not project['enabled']:
        raise RuntimeError('Only the enabled synthetic conformance deployment is allowed')
    api=client();dag=api('/api/v2/dags/'+DAG)
    if dag['bundle_version']!=project['commit']:
        raise RuntimeError('Selected immutable code is not yet available')
    if any(t['name'].endswith(':pending') for t in dag['tags']):
        raise RuntimeError('Resource approval is pending')
    if any(api('/api/v2/dags/~/dagRuns?state='+s+'&limit=1')['total_entries'] for s in ['queued','running']):
        raise RuntimeError('Wait for active executions; never interrupt them')
    run_id='platform_conformance_'+datetime.now(UTC).strftime('%Y%m%dT%H%M%S%fZ')
    base='/api/v2/dags/'+DAG+'/dagRuns/'+run_id
    report={'dag_id':DAG,'run_id':run_id,'commit_sha':project['commit'],
        'batch':args.batch,'scenario':args.scenario,'expected':args.expected,'opt_out':args.opt_out,
        'started_at':datetime.now(UTC).isoformat(),'status':'RUNNING',
        'paused_intent':dag['is_paused']}
    path=ROOT/'.local/reference-runs'/(run_id+'.json')
    path.parent.mkdir(parents=True,exist_ok=True)
    def save():path.write_text(json.dumps(report,indent=2)+'\n')
    report['worker_image']=subprocess.check_output(['docker','inspect',
        'airflow-management-worker-1','--format','{{.Image}}'],text=True).strip()
    save();terminal=False
    try:
        api('/api/v2/dags/'+DAG,{'is_paused':False},'PATCH')
        api('/api/v2/dags/'+DAG+'/dagRuns',{'dag_run_id':run_id,'logical_date':None,
            'conf':{'execute_conformance':not args.opt_out,'batch':args.batch,'scenario':args.scenario}},'POST')
        deadline=time.monotonic()+960
        while time.monotonic()<deadline:
            api=client();run=api(base)
            if run['state'] in ['success','failed']:
                terminal=True;break
            time.sleep(5)
        if not terminal:raise TimeoutError('Execution still active; inspect native Airflow before intervening')
        tasks=api(base+'/taskInstances')['task_instances']
        report['observed_state']=run['state']
        report['observed_bundle']=run['bundle_version']
        report['tasks']=[{k:t.get(k) for k in ['task_id','state','try_number','duration']} for t in tasks]
        report['asset_events']=api('/api/v2/assets/events?source_dag_id='+DAG+
            '&source_run_id='+quote(run_id,safe='')+'&limit=100')['total_entries']
        report['checks']={'expected_state':run['state']==args.expected,
            'selected_bundle':run['bundle_version']==project['commit'],
            'publication_follows_success':report['asset_events']==(1 if args.expected=='success' and not args.opt_out else 0),
            'opt_out_skips_tasks':not args.opt_out or all(t['state']=='skipped' for t in tasks),
            'failed_tasks_not_masked':args.expected!='failed' or any(t['state']=='failed' for t in tasks)}
        report['status']='PASS' if all(report['checks'].values()) else 'FAIL'
    finally:
        if terminal:client()('/api/v2/dags/'+DAG,{'is_paused':dag['is_paused']},'PATCH')
        report['completed_at']=datetime.now(UTC).isoformat();save()
    print(json.dumps(report,indent=2))
    if report['status']!='PASS':raise SystemExit(1)


if __name__=='__main__':main()
