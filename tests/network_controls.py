"""Real kernel ACL test in a disposable, unprivileged container netns only."""
import json
import subprocess
import sys
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'scripts'))
from network_policy import apply, nft


def docker(*args):return subprocess.check_output(['docker',*args],text=True).strip()


def main():
    runtime=docker('image','inspect','airflow-management:contract-v1','--format','{{.Id}}')
    control=(ROOT/'.local/network-control.id').read_text().strip()
    name='airflow-governance-net-test'
    cid=docker('run','-d','--name',name,'--network','airflow-management_control',
        '--cap-drop','ALL','--security-opt','no-new-privileges','--read-only',
        '--tmpfs','/tmp:rw,size=32m','--memory','128m','--cpus','0.25','--entrypoint','python',
        runtime,'-c','import time; time.sleep(900)')
    try:
        api=json.loads(docker('inspect','airflow-management-api-1'))[0]['NetworkSettings']['Networks']['airflow-management_control']['IPAddress']
        redis=json.loads(docker('inspect','airflow-management-redis-1'))[0]['NetworkSettings']['Networks']['airflow-management_control']['IPAddress']
        def probe(host,port):
            code='import socket; s=socket.create_connection(('+repr(host)+','+str(port)+'),timeout=1); s.close()'
            return subprocess.run(['docker','exec',cid,'python','-c',code],capture_output=True,check=False).returncode==0
        assert probe(api,8080) and probe(redis,6379),'Fixture baseline connectivity unavailable'
        state=apply(cid,control,[(api,8080)])
        assert probe(api,8080),'Approved endpoint blocked'
        assert not probe(redis,6379),'Unauthorized endpoint not blocked by kernel ACL'
        assert not probe('1.1.1.1',443),'Internet endpoint was reachable'
        # An unprivileged workload cannot remove policy. Image has no admin tools;
        # cap_drop ALL and no socket/host mounts are independently asserted.
        info=json.loads(docker('inspect',cid))[0]
        assert not info['HostConfig']['Privileged'] and info['HostConfig']['CapDrop']==['ALL']
        assert not info['HostConfig'].get('CapAdd') and not info['Mounts']
        before=nft(cid,control,['--stateless','list','table','inet','data_platform'])
        apply(cid,control,[(api,8080)])
        after=nft(cid,control,['--stateless','list','table','inet','data_platform'])
        assert before==after,'Reconciliation was not idempotent'
        report={'status':'PASS','fixture':name,'scope':'disposable container network namespace only',
            'checks':['baseline endpoints reachable','approved API reachable','Redis endpoint denied',
                      'internet endpoint denied','no workload capabilities/host mounts','atomic idempotent reconciliation'],
            'native_policy':state}
        (ROOT/'docs/evidence/NETWORK-CONTROLS.json').write_text(json.dumps(report,indent=2)+'\n')
        print(json.dumps(report,indent=2))
    finally:
        # Only the named synthetic fixture created by this invocation is removed.
        subprocess.run(['docker','rm','-f',cid],check=True,capture_output=True)


if __name__=='__main__':main()
