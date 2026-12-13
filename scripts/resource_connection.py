"""Run native provider checks in the approved platform image, without consumer code."""
import json
import shutil
import subprocess

from resource_provisioning import inspect_worker
from resource_requests import ROOT


def provision_connection(item,action='grant'):
    _,worker=inspect_worker(item['project_id'])
    if action=='grant' and not (ROOT/'.local/secrets/connection-credentials.json').is_file():
        return 'PENDING_CREDENTIALS',{'backend':'airflow.secrets.local_filesystem.LocalFilesystemBackend'}
    out=ROOT/'.local/secrets/native-connections';out.mkdir(mode=0o700,parents=True,exist_ok=True)
    if not (out/'connections.json').exists():
        # Preserve platform Git source connection, never import old unapproved data credentials.
        original=json.loads((ROOT/'.local/secrets/connections.json').read_text())
        source={key:value for key,value in original.items() if key.endswith('_git')}
        (out/'connections.json').write_text(json.dumps(source));(out/'connections.json').chmod(0o600)
    if not (out/'variables.json').exists():shutil.copy2(ROOT/'.local/secrets/variables.json',out/'variables.json')
    command=['docker','run','--rm','--network','ai-local-postgres-external','--user','1000:0',
        '--cap-drop','ALL','--security-opt','no-new-privileges','--read-only',
        '--tmpfs','/tmp:rw,size=64m','--memory','512m','--cpus','1',
        '--entrypoint','python','-i','-v',str(out)+':/out:rw,z',
        '-v',str(ROOT/'.local/secrets/connection-credentials.json')+':/credentials.json:ro,z']
    for name,target in [('ca.crt','ca.crt'),('casa_inteligente_test_raw.crt','raw.crt'),
        ('casa_inteligente_test_raw.key','raw.key'),('casa_inteligente_test_dbt.crt','dbt.crt'),('casa_inteligente_test_dbt.key','dbt.key')]:
        command+=['-v',str(ROOT/'.local/secrets'/name)+':/run/project-secrets/'+target+':ro,z']
    command+=[worker['Image'],'/opt/airflow/management/native_connection.py']
    result=subprocess.run(command,input=json.dumps({'action':action,'contract':item['request']}),
        text=True,capture_output=True,check=False,timeout=60)
    record=next((json.loads(line) for line in reversed(result.stdout.splitlines()) if line.startswith('{"status"')),None)
    if result.returncode or record is None:raise RuntimeError('Native provider provisioning did not return a valid result')
    if action=='grant' and record['status']=='VERIFIED':
        checked=subprocess.run(['docker','exec','-i',worker['Id'],'python','/opt/airflow/management/native_connection.py'],
            input=json.dumps({'action':'verify','contract':item['request']}),text=True,capture_output=True,check=False,timeout=60)
        record=next((json.loads(line) for line in reversed(checked.stdout.splitlines()) if line.startswith('{"status"')),None)
        if checked.returncode or record is None:raise RuntimeError('Effective worker Connection verification failed')
    return record['status'],{'backend':'airflow.secrets.local_filesystem.LocalFilesystemBackend',
        'connectivity':record.get('connectivity'),'worker_hostname':worker['Config']['Hostname']}
