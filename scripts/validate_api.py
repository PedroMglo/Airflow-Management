"""Exercise the native authenticated Airflow API without exposing credentials."""
import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
from urllib.request import Request, urlopen
from urllib.error import HTTPError

parser = argparse.ArgumentParser()
parser.add_argument('action', choices=['start', 'status'])
parser.add_argument('--base-url', default='http://127.0.0.1:18880')
args = parser.parse_args()
state = Path(__file__).resolve().parents[1]/'.local'
password = (state/'secrets/admin-password').read_text().strip()
request = Request(args.base_url+'/auth/token', data=json.dumps({'username':'admin','password':password}).encode(), headers={'Content-Type':'application/json'})
with urlopen(request, timeout=30) as response:
    token = json.load(response)['access_token']


def api(path, data=None, method=None):
    body = json.dumps(data).encode() if data is not None else None
    request = Request(args.base_url+path, data=body, method=method,
                      headers={'Authorization':'Bearer '+token,'Content-Type':'application/json'})
    with urlopen(request,timeout=30) as response:
        return json.load(response)


dag_id = 'casa_inteligente_deployment_smoke'
errors = api('/api/v2/importErrors')
assert errors['total_entries'] == 0, 'DAG import errors present'
if args.action == 'start':
    dag = api('/api/v2/dags/'+dag_id)
    api('/api/v2/dags/'+dag_id, {'is_paused':False}, 'PATCH')
    run_id = 'infrastructure_validation_'+datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')
    result = api('/api/v2/dags/'+dag_id+'/dagRuns', {'dag_run_id':run_id,'logical_date':None,'conf':{}}, 'POST')
    (state/'smoke-run-id').write_text(run_id)
else:
    run_id = (state/'smoke-run-id').read_text().strip()
    result = api('/api/v2/dags/'+dag_id+'/dagRuns/'+run_id)
print(json.dumps({key:result.get(key) for key in ['dag_id','dag_run_id','state','bundle_version','start_date','end_date']}))
if args.action == 'status':
    tasks = api('/api/v2/dags/'+dag_id+'/dagRuns/'+run_id+'/taskInstances')
    print(json.dumps([{'task_id':t['task_id'],'state':t['state'],'try_number':t['try_number']} for t in tasks['task_instances']]))
