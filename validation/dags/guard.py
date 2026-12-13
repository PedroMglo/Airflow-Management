"""Exercise the official DAG execution path with pending/expired/revoked resources.

Disposable SQLite and native CLI only, no production secrets, network or socket.
The successful case skips the opt-in synthetic pipeline and publishes no Asset.
"""
import argparse
import json
import subprocess
from pathlib import Path

ROOT=Path(__file__).resolve().parents[2]
SCRIPT=r'''
import json,os,sqlite3,subprocess
from datetime import UTC,datetime,timedelta
from pathlib import Path

root=Path('/opt/airflow/authorization');root.mkdir(exist_ok=True)
metadata=json.loads(Path('/opt/airflow/config/approved.json').read_text())['projects'][0]
assert metadata['resource_requirements']
subprocess.run(['airflow','db','migrate'],check=True,capture_output=True)
reports=[]
for scenario in ['pending','expired','revoked','changed_hash','worker_restarted','approved']:
    values={}
    for request in metadata['resource_requirements']:
        record={'status':'VERIFIED','project_id':metadata['id'],'request_sha256':request['request_sha256']}
        if scenario=='pending':record['status']='PENDING_APPROVAL'
        if scenario=='expired':record['expires_at']=(datetime.now(UTC)-timedelta(seconds=1)).isoformat()
        if scenario=='revoked':record['status']='REVOKED'
        if scenario=='changed_hash':record['request_sha256']='0'*64
        if scenario=='worker_restarted':record['worker_hostname']='different-worker-instance'
        values[metadata['id']+':'+request['kind']+':'+request['id']]=record
    (root/'resources.json').write_text(json.dumps({'schema':1,'resources':values}))
    result=subprocess.run(['airflow','dags','test','-B','candidate','--conf',json.dumps({'execute_conformance':scenario!='approved'}),'casa-inteligente.energy.conformance'],capture_output=True,text=True)
    log=result.stdout+result.stderr
    connection=sqlite3.connect('/tmp/guard.db')
    dagrun=connection.execute('select run_id,state from dag_run order by id desc limit 1').fetchone()
    tasks=connection.execute('select task_id,state from task_instance where run_id=?',(dagrun[0],)).fetchall()
    if scenario=='approved':
        assert result.returncode==0 and dagrun[1]=='success',(scenario,log[-4000:])
        assert all(state=='skipped' for task,state in tasks),(scenario,tasks)
    else:
        assert result.returncode!=0 and dagrun[1]=='failed',(scenario,log[-4000:])
        assert 'Required resources pending/revoked/expired' in log,(scenario,log[-4000:])
        assert any(task=='prepare.authorize_run' and state=='failed' for task,state in tasks),(scenario,tasks)
    assert connection.execute('select count(*) from asset_event').fetchone()[0]==0
    reports.append({'scenario':scenario,'status':'PASS','dag_state':dagrun[1],'asset_publications':0,'tasks':[{'task_id':task,'state':state} for task,state in tasks]})
    connection.close()
print(json.dumps({'status':'PASS','method':'official airflow dags test','checks':reports}))
'''


def run(project,image):
    environment={'AIRFLOW_HOME':'/tmp/airflow','AIRFLOW__DATABASE__SQL_ALCHEMY_CONN':'sqlite:////tmp/guard.db',
        'AIRFLOW__CORE__EXECUTOR':'LocalExecutor','AIRFLOW__CORE__LOAD_EXAMPLES':'false',
        'AIRFLOW__CORE__DAG_IGNORE_FILE_SYNTAX':'glob','AIRFLOW__OPENLINEAGE__DISABLED':'true',
        'AIRFLOW__DAG_PROCESSOR__DAG_BUNDLE_CONFIG_LIST':json.dumps([{'name':'candidate','classpath':'airflow.dag_processing.bundles.local.LocalDagBundle','kwargs':{'path':'/candidate/airflow'}}])}
    command=['docker','run','--rm','--network','none','--read-only','--tmpfs','/tmp:rw,size=512m',
        '--tmpfs','/opt/airflow/authorization:rw,size=32m,uid=50000,gid=0,mode=0700',
        '--cap-drop','ALL','--security-opt','no-new-privileges','--memory','1g','--cpus','2','--pids-limit','128',
        '--user','50000:0','--entrypoint','python','-i','-v',str(Path(project).resolve())+':/candidate:ro,z',
        '-v',str(ROOT/'infrastructure/airflow/resource_gate.py')+':/opt/airflow/config/resource_gate.py:ro,z']
    for key,value in environment.items():command+=['-e',key+'='+value]
    result=subprocess.run(command+[image,'-'],input=SCRIPT,text=True,capture_output=True,check=False,timeout=240)
    report=next((json.loads(line) for line in reversed(result.stdout.splitlines()) if line.startswith('{"status"')),None)
    if result.returncode or report is None:raise RuntimeError('Native guard test failed: '+(result.stdout+result.stderr)[-6000:])
    return report


if __name__=='__main__':
    parser=argparse.ArgumentParser();parser.add_argument('project');parser.add_argument('--image',required=True);parser.add_argument('--report')
    args=parser.parse_args();report=run(args.project,args.image);text=json.dumps(report,indent=2)+'\n'
    if args.report:Path(args.report).write_text(text)
    print(text)
