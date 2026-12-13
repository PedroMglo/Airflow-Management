"""One real restart of the idle conformance worker; no consumer task/data execution.

Invoke once after all resources are verified. Recovery uses the reviewed main
reconciler through native Actions; this test never writes authorization state.
"""
import fcntl
import json
import subprocess
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'scripts'))
from airflow_api import client
from resource_provisioning import inspect_worker
from resource_requests import authority, gh

PROBE="""
import json
from types import SimpleNamespace
from resource_gate import assert_resources_ready,worker_boot_id
from airflow.sdk.exceptions import AirflowFailException
result={'worker_boot_id':worker_boot_id()}
try:
 assert_resources_ready({'dag':SimpleNamespace(dag_id='casa-inteligente.energy.conformance')})
 result['admitted']=True
except AirflowFailException:
 result['admitted']=False
print(json.dumps(result))
"""


def probe(cid):
    raw=subprocess.check_output(['docker','exec','-i',cid,'python'],input=PROBE,text=True)
    return next(json.loads(line) for line in raw.splitlines() if line.startswith('{"worker_boot_id"'))


def mounts(worker):
    return sorted((m['Name'],m['Destination'],m['RW']) for m in worker['Mounts'] if m['Type']=='volume')


def main():
    report={'started_at':datetime.now(UTC).isoformat(),'status':'PENDING_RECOVERY',
        'method':'real Docker worker restart and direct invocation of official pre_execute guard',
        'consumer_tasks_executed':False}
    path=ROOT/'docs/evidence/WORKER-RESTART.json'
    with (ROOT/'.local/deploy.lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX)
        api=client()
        for state in ['queued','running']:
            if api('/api/v2/dags/~/dagRuns?state='+state+'&limit=1')['total_entries']:
                raise RuntimeError('Restart refused: active DagRuns')
        states=json.loads((ROOT/'.local/generated/authorization/resources.json').read_text())
        if any(s['status']!='VERIFIED' for s in states['resources'].values() if s['project_id']=='casa-inteligente'):
            raise RuntimeError('All reference resources must be verified before this unique test')
        _,before=inspect_worker('casa-inteligente');first=probe(before['Id'])
        if not first['admitted']:raise RuntimeError('Baseline admission not ready')
        subprocess.run(['docker','restart',before['Id']],check=True,capture_output=True,timeout=60)
        _,after=inspect_worker('casa-inteligente');second=probe(after['Id'])
        report['checks']={'baseline_admitted':first['admitted'],
            'same_container':before['Id']==after['Id'],'same_image':before['Image']==after['Image'],
            'durable_mounts_preserved':mounts(before)==mounts(after),
            'boot_identity_changed':first['worker_boot_id']!=second['worker_boot_id'],
            'stale_authorization_blocked':not second['admitted']}
        if not all(report['checks'].values()):raise RuntimeError('Restart admission invariant failed')
        path.write_text(json.dumps(report,indent=2)+'\n')
    # No resource approval is added. Only the standard reviewed-main verifier
    # can restore admission for this new worker boot/network namespace.
    gh('POST',f"repos/{authority()['repository']}/actions/workflows/reconcile-resources.yml/dispatches",{'ref':'main'})
    print('Restart blocked stale authorizations; awaiting native recovery',flush=True)
    deadline=time.monotonic()+600
    while time.monotonic()<deadline:
        time.sleep(5)
        _,worker=inspect_worker('casa-inteligente')
        if worker['State'].get('Health',{}).get('Status')=='healthy' and probe(worker['Id'])['admitted']:
            report['checks']['native_reconciliation_restored_admission']=True
            report['checks']['worker_healthy_after_recovery']=True
            report['status']='PASS';report['completed_at']=datetime.now(UTC).isoformat()
            path.write_text(json.dumps(report,indent=2)+'\n')
            print(json.dumps(report,indent=2));return
    raise RuntimeError('Native recovery did not finish in ten minutes; worker remains fail-closed')


if __name__=='__main__':main()
