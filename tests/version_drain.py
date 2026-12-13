"""Bounded conformance-only A/B drain test using a native zero-slot Pool.

hold starts an opt-out run and temporarily holds its Pool. After
the B manifest merges and exact-main CI passes, observe invokes the deployment
entry point under this test's deployment lock. release restores the original
capacity; no tasks are cleared and no data/checkpoints are rolled back.
"""
import argparse
import fcntl
import json
import os
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'scripts'))
from airflow_api import client
from deployments import get_project
from gitops_deploy import active_runs, apply

FOLDER=ROOT/'.local'/os.environ.get('VERSION_DRAIN_CASE','version-drain')
if FOLDER.parent!=ROOT/'.local':raise ValueError('Test evidence must stay inside the project')
POOL='/api/v2/pools/casa_inteligente_tasks'


def worker():
    return subprocess.check_output(['docker','inspect','airflow-management-worker-1',
        '--format','{{.Id}} {{.Image}}'],text=True).strip()


def hold():
    if get_project('casa-inteligente')['environment']!='conformance':
        raise RuntimeError('Only the synthetic conformance project is permitted')
    dag=client()('/api/v2/dags/casa-inteligente.energy.conformance')
    if any(t['name'].endswith(':pending') for t in dag['tags']):
        raise RuntimeError('Reconcile resources before starting the bounded drain test')
    FOLDER.mkdir(mode=0o700,parents=True,exist_ok=True)
    if any(FOLDER.iterdir()):raise RuntimeError('Preserve the previous drain evidence; do not repeat it')
    with (ROOT/'.local/deploy.lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX)
        api=client()
        if active_runs(api):raise RuntimeError('Wait for all active executions')
        pool=api(POOL);previous={'pool':pool['name'],**{k:pool[k] for k in ['slots','description','include_deferred']}}
        before=set((ROOT/'.local/reference-runs').glob('*.json'))
        report={'started_at':datetime.now(UTC).isoformat(),'worker_before':worker(),
            'effective_commit':get_project('casa-inteligente')['commit'],'pool_restored':False}
        (FOLDER/'hold.json').write_text(json.dumps(report,indent=2)+'\n')
        try:
            api(POOL,previous|{'slots':0},'PATCH')
            with (FOLDER/'run.log').open('w') as log:
                child=subprocess.Popen([sys.executable,str(ROOT/'tests/airflow_reference.py'),
                    '--batch','2','--opt-out'],stdout=log,stderr=subprocess.STDOUT)
            deadline=time.monotonic()+600
            while time.monotonic()<deadline and not (FOLDER/'release').exists():
                files=set((ROOT/'.local/reference-runs').glob('*.json'))-before
                if files and active_runs(client()):
                    report['run_id']=json.loads(next(iter(files)).read_text())['run_id']
                    (FOLDER/'hold.json').write_text(json.dumps(report,indent=2)+'\n')
                if child.poll() is not None:raise RuntimeError('A test ended before the drain observation')
                time.sleep(2)
            if not (FOLDER/'release').exists():raise TimeoutError('Bounded drain hold timed out; restoring Pool')
        finally:
            client()(POOL,previous,'PATCH')
            report['pool_restored']=True
            (FOLDER/'hold.json').write_text(json.dumps(report,indent=2)+'\n')
        if child.wait(timeout=180):raise RuntimeError('Held execution did not meet its expected skipped-state checks')
        report['worker_after_a']=worker();report['completed_at']=datetime.now(UTC).isoformat()
        (FOLDER/'hold.json').write_text(json.dumps(report,indent=2)+'\n')
    print(json.dumps(report,indent=2))


def observe():
    held=json.loads((FOLDER/'hold.json').read_text())
    if held['pool_restored'] or not (FOLDER/'hold.json').exists():raise RuntimeError('No active test lock')
    api=client();base='/api/v2/dags/casa-inteligente.energy.conformance/dagRuns/'+held['run_id']
    run=api(base)
    if run['state'] not in ['queued','running']:raise RuntimeError('A must still be active')
    result=apply(FOLDER/'unused-deployment-output')
    proof={'status':'PASS','deployment_result':result,'run_id':held['run_id'],
        'effective_commit':run['bundle_version'],'desired_commit':get_project('casa-inteligente')['commit'],
        'worker_preserved':worker()==held['worker_before']}
    if result['status']!='DEFERRED_DRAIN' or result['services_changed'] or not proof['worker_preserved']:
        raise RuntimeError('Drain did not preserve the active worker')
    if proof['effective_commit']==proof['desired_commit']:raise RuntimeError('B must differ from active A')
    (FOLDER/'observation.json').write_text(json.dumps(proof,indent=2)+'\n')
    print(json.dumps(proof,indent=2))


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('action',choices=['hold','observe','release']);args=parser.parse_args()
    if args.action=='hold':hold()
    elif args.action=='observe':observe()
    else:(FOLDER/'release').touch(exist_ok=False)
