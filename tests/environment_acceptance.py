"""Opt-in real empty-environment checks; no consumer execution or database writes.

Reads only platform-owned metadata/health. Tokens/passwords never leave memory
or the private mounted credential files. This is not a full #75 attestation.
"""
import argparse
import json
import os
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path
from urllib.error import HTTPError
from urllib.request import Request, urlopen

ROOT=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(ROOT/'scripts')]
from platform_environment import environment


def docker(*args):return subprocess.check_output(['docker',*args],text=True)


def run(state):
    report={'scope':'empty-instance infrastructure only','checked_at':datetime.now(UTC).isoformat(),'checks':[],'environments':{}}
    def check(name,condition,observed):
        report['checks'].append({'name':name,'status':'PASS' if condition else 'FAIL','observed':observed})
    tokens={};services={};mounts={};layers={}
    for key in ('dev','prd'):
        policy=environment(key)
        folder=state if key=='dev' else state/'environments/prd'
        password=(folder/'secrets/admin-password').read_text().strip()
        base=policy['api_url']
        request=Request(base+'/auth/token',data=json.dumps({'username':'admin','password':password}).encode(),headers={'Content-Type':'application/json'})
        with urlopen(request,timeout=10) as response:tokens[key]=json.load(response)['access_token']
        def api(path,base=base,key=key):
            with urlopen(Request(base+path,headers={'Authorization':'Bearer '+tokens[key]}),timeout=10) as response:return json.load(response)
        inventory=api('/api/v2/dags?limit=100')
        with urlopen(base+'/api/v2/monitor/health',timeout=10) as response:health=json.load(response)
        check(key+' PostgreSQL health',health['metadatabase']['status']=='healthy','official monitor endpoint')
        if key=='prd':check('PRD starts empty',inventory['total_entries']==0,inventory['total_entries'])
        names=[policy['compose_project']+'-'+service+'-1' for service in ('api','scheduler','dag-processor','worker','triggerer','redis')]
        objects=json.loads(docker('inspect',*names))
        services[key]=objects;mounts[key]=[m for obj in objects for m in obj['Mounts']]
        check(key+' container health',all(obj['State']['Running'] and obj['State'].get('Health',{}).get('Status')=='healthy' for obj in objects),'six native health checks')
        worker=next(v for v in objects if v['Config']['Labels']['com.docker.compose.service']=='worker')
        api_object=next(v for v in objects if v['Config']['Labels']['com.docker.compose.service']=='api')
        check(key+' private UI',all(p['HostIp']=='127.0.0.1' for values in (api_object['HostConfig']['PortBindings'] or {}).values() for p in values),'loopback binding only')
        worker_files=[m['Destination'] for m in worker['Mounts']]
        check(key+' worker has no metadata credential',not any(p in worker_files for p in ('/run/airflow-secrets','/run/airflow-secrets/database-uri','/run/airflow-secrets/client.key','/run/docker.sock','/var/run/docker.sock')),'individual platform files only')
        report['environments'][key]={'api_url':base,'dag_count':inventory['total_entries'],'worker_image':worker['Image'],
            'worker_memory_mb':worker['HostConfig']['Memory']//1024**2,'worker_cpu':worker['HostConfig']['NanoCpus']/1e9,
            'services':{o['Config']['Labels']['com.docker.compose.service']:{'id':o['Id'],'started_at':o['State']['StartedAt']} for o in objects}}
        layers[key]=json.loads(docker('image','inspect',worker['Image']))[0]['RootFS']['Layers']
    for source,target in [('dev','prd'),('prd','dev')]:
        code=None
        try:
            with urlopen(Request(environment(target)['api_url']+'/api/v2/dags?limit=1',headers={'Authorization':'Bearer '+tokens[source]}),timeout=10) as response:code=response.status
        except HTTPError as exc:code=exc.code
        check(source+' token rejected by '+target,code in (401,403),code)
    volumes={k:{m['Name'] for m in values if m['Type']=='volume'} for k,values in mounts.items()}
    check('no shared durable volume',not(volumes['dev']&volumes['prd']),sorted(volumes['dev']&volumes['prd']))
    secret_paths={k:{str(Path(m['Source']).resolve()) for m in values if m['Type']=='bind' and '/secrets' in m['Source']} for k,values in mounts.items()}
    check('no shared credential mount',not(secret_paths['dev']&secret_paths['prd']),len(secret_paths['dev']&secret_paths['prd']))
    check('DEV worker has less allocated CPU and RAM',all(report['environments']['dev'][v]<report['environments']['prd'][v] for v in ('worker_memory_mb','worker_cpu')),'Docker effective limits')
    base=json.loads((ROOT/'policies/runtime-images.json').read_text())['images']
    common=[]
    for image in base:
        expected=json.loads(docker('image','inspect',image))[0]['RootFS']['Layers']
        if all(v[:len(expected)]==expected for v in layers.values()):common.append(image)
    check('same immutable dependency base',len(common)==1,common)
    # Native PostgreSQL authentication checks in a disposable, unprivileged probe.
    code='''import json,sys
from pathlib import Path
import psycopg
from psycopg.conninfo import conninfo_to_dict
params=conninfo_to_dict(Path('/run/airflow-secrets/database-uri').read_text().replace('postgresql+psycopg://','postgresql://',1))
params['connect_timeout']=5
own=params['dbname'];other=sys.argv[1]
with psycopg.connect(**params) as conn:
    with conn.cursor() as cur:
        cur.execute('SELECT current_database(),current_user')
        observed=cur.fetchone()
try:
    with psycopg.connect(**(params|{'dbname':other})):pass
except psycopg.OperationalError:
    denied=True
else:denied=False
print(json.dumps({'own_database':observed[0],'own_role':observed[1],'cross_database_denied':denied}))'''
    for key,other in [('dev','prd'),('prd','dev')]:
        config=environment(key);folder=state if key=='dev' else state/'environments/prd'
        worker=report['environments'][key]['worker_image']
        network='ai-local-postgres-external' if key=='dev' else 'airflow-management-production-postgres'
        command=['docker','run','--rm','--network',network,'--read-only','--cap-drop','ALL','--security-opt','no-new-privileges','--user','1000:0','--memory','128m','--cpus','0.5','--pids-limit','32','--entrypoint','python']
        for name in ('database-uri','client.key','client.crt','ca.crt'):
            command+=['--volume',str(folder/'secrets'/name)+':/run/airflow-secrets/'+name+':ro,z']
        result=subprocess.run(command+[worker,'-c',code,environment(other)['metadata_database']],capture_output=True,text=True,check=False,timeout=30)
        if result.returncode:
            check(key+' database isolation',False,'native probe failed; private diagnostics not published')
        else:
            observed=json.loads(result.stdout.splitlines()[-1])
            check(key+' database isolation',observed['cross_database_denied'] and observed['own_database']==config['metadata_database'] and observed['own_role']==config['metadata_role'],observed)
    report['status']='PASS' if all(c['status']=='PASS' for c in report['checks']) else 'FAIL'
    report['limitations']=['Not a full deployment acceptance test','Two-consumer execution/promotion/rollback not established','Platform code images may differ until the consolidated release is installed in DEV','No production exception or consumer permissions granted']
    return report


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--state',type=Path,required=True)
    parser.add_argument('--output',type=Path,required=True)
    args=parser.parse_args()
    os.umask(0o077)
    result=run(args.state.resolve(strict=True))
    args.output.parent.mkdir(parents=True,exist_ok=True)
    args.output.write_text(json.dumps(result,indent=2)+'\n')
    print(json.dumps({'status':result['status'],'checks':len(result['checks']),'failed':[c['name'] for c in result['checks'] if c['status']!='PASS']}))
    raise SystemExit(result['status']!='PASS')
