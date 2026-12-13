"""Conformance-only native concurrency observation. No data operations."""
import fcntl
import json
import sys
import time
from datetime import UTC, datetime
from pathlib import Path

r=Path(__file__).resolve().parents[1];sys.path.insert(0,str(r/'scripts'))
from airflow_api import client

D='casa-inteligente.energy.conformance';P='/api/v2/pools/casa_inteligente_tasks'


def main():
    folder=r/'.local/pipeline-concurrency';folder.mkdir(mode=0o700,exist_ok=False)
    v={'status':'RUNNING','started_at':datetime.now(UTC).isoformat(),'data_operations':False,'runs':[]}
    def save():(folder/'report.json').write_text(json.dumps(v,indent=2)+'\n')
    def wait_state(path,states,seconds=90):
     until=time.monotonic()+seconds
     while time.monotonic()<until:
      x=client()(path)
      if x['state'] in states:return x
      time.sleep(2)
     raise TimeoutError('Native state did not converge; no forced data-state changes')
    with (r/'.local/deploy.lock').open('a') as lock:
     fcntl.flock(lock,fcntl.LOCK_EX)
     api=client();dag=api('/api/v2/dags/'+D)
     if any(api('/api/v2/dags/~/dagRuns?state='+s+'&limit=1')['total_entries'] for s in ['queued','running']):raise RuntimeError('Wait for active runs')
     if dag['max_active_runs']!=1 or api('/api/v2/pools/casa_inteligente_dlt')['slots']!=1:raise RuntimeError('Expected native identity concurrency controls')
     pool=api(P);old={'pool':pool['name'],**{k:pool[k] for k in ['slots','description','include_deferred']}}
     try:
      api(P,old|{'slots':0},'PATCH');api('/api/v2/dags/'+D,{'is_paused':False},'PATCH')
      for n in [1,2]:
       rid='platform_concurrency_'+datetime.now(UTC).strftime('%Y%m%dT%H%M%S%fZ')+'_'+str(n)
       base='/api/v2/dags/'+D+'/dagRuns/'+rid
       api('/api/v2/dags/'+D+'/dagRuns',{'dag_run_id':rid,'logical_date':None,'conf':{'execute_conformance':False}},'POST')
       v['runs'].append({'run_id':rid,'path':base});save()
       if n==1:v['first_active']=wait_state(base,['running'])['state']
      time.sleep(8)
      first=api(v['runs'][0]['path']);second=api(v['runs'][1]['path'])
      tasks=api(v['runs'][1]['path']+'/taskInstances')['task_instances']
      v['observation']={'first':first['state'],'second':second['state'],'second_task_states':[t['state'] for t in tasks],'second_start_date':second.get('start_date')}
      if first['state']!='running' or second['state']!='queued' or second.get('start_date') or any(t['state'] for t in tasks):raise AssertionError('The second run was not serialized')
     finally:
      client()(P,old,'PATCH');v['pool_restored']=True
      try:
       for entry in v['runs']:
        run=wait_state(entry['path'],['success','failed'],180)
        entry.update({k:run.get(k) for k in ['state','start_date','end_date','bundle_version']})
        entry['asset_events']=client()('/api/v2/assets/events?source_dag_id='+D+'&source_run_id='+entry['run_id']+'&limit=100')['total_entries']
      finally:
       client()('/api/v2/dags/'+D,{'is_paused':dag['is_paused']},'PATCH');v['pause_restored']=True;save()
     a,b=v['runs'];v['non_overlapping']=b['start_date']>=a['end_date']
     if not v['non_overlapping'] or any(x['state']!='success' or x['asset_events'] for x in v['runs']):raise AssertionError('Unexpected conformance execution result')
     v['status']='PASS';v['completed_at']=datetime.now(UTC).isoformat();v['scope']='Native Airflow max_active_runs=1 serializes two opt-out runs for the sole DAG owning this pipeline; dlt Pool is one slot. No library-level lock or untrusted-author sandbox claimed.';save()
    print(json.dumps(v,indent=2))


if __name__=='__main__':main()
