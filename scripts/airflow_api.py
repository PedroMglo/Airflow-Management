"""Small authenticated client for the official Airflow public REST API."""
import json
from pathlib import Path
from urllib.request import Request, urlopen

from platform_environment import environment, state_root

ROOT=Path(__file__).resolve().parents[1]


def client(base_url=None, *, target_environment=None):
    base_url=base_url or environment(target_environment)['api_url']
    password=(state_root(target_environment,root=ROOT)/'secrets/admin-password').read_text().strip()
    request=Request(base_url+'/auth/token',data=json.dumps({'username':'admin','password':password}).encode(),
                    headers={'Content-Type':'application/json'})
    with urlopen(request,timeout=10) as response:
        token=json.load(response)['access_token']
    def api(path,value=None,method='GET'):
        request=Request(base_url+path,data=json.dumps(value).encode() if value is not None else None,
                        method=method,headers={'Content-Type':'application/json','Authorization':'Bearer '+token})
        with urlopen(request,timeout=20) as response:
            raw=response.read()
        return json.loads(raw) if raw else None
    return api


def active_runs(api,project_ids=None):
    if project_ids is None:
        return any(api('/api/v2/dags/~/dagRuns?state='+s+'&limit=1')['total_entries'] for s in ['queued','running'])
    prefixes=tuple(p+'.' for p in project_ids)
    if not prefixes:return False
    for state in ('queued','running'):
        offset=0
        while True:
            page=api(f'/api/v2/dags/~/dagRuns?state={state}&limit=100&offset={offset}')
            rows=page['dag_runs']
            if any(row['dag_id'].startswith(prefixes) for row in rows):return True
            offset+=len(rows)
            if offset>=page['total_entries']:break
            if not rows:raise RuntimeError('Incomplete native active-run inventory')
    return False


def list_dags(api):
    dags = {}
    while True:
        page = api(f'/api/v2/dags?limit=100&offset={len(dags)}&order_by=dag_id')
        previous = len(dags)
        dags.update((dag['dag_id'], dag) for dag in page['dags'])
        if len(dags) != previous + len(page['dags']):
            raise RuntimeError('DAG inventory changed during pagination')
        if len(dags) == page['total_entries']:
            return dags
        if not page['dags'] or len(dags) > page['total_entries']:
            raise RuntimeError('Incomplete DAG inventory')
