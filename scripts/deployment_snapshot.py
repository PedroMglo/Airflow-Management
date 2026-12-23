"""Private native Compose rollback snapshot of the five live Airflow services.

Inspected environment/mount details stay local (0600), never in Git or logs.
All existing networks and durable volumes remain external; nothing is deleted.
"""
import json
import shutil
import subprocess
import time
from pathlib import Path

from platform_environment import compose_project, state_root
from resource_requests import ROOT

SERVICES=['api','scheduler','dag-processor','worker','triggerer']


class UnhealthyServices(RuntimeError):
    pass


def live_services(*, require_worker=True, expected_services=None):
    project = compose_project()
    ids = subprocess.check_output([
        'docker', 'ps', '--filter', 'label=com.docker.compose.project='+project,
        '--format', '{{.ID}} {{.Label "com.docker.compose.service"}}',
    ], text=True).splitlines()
    import re
    required = {'api','scheduler','dag-processor','triggerer'}
    if expected_services is None:
        selected = [ident for ident, service in (line.split() for line in ids if len(line.split()) == 2)
                    if service in SERVICES or re.fullmatch(r'worker-[a-z0-9][a-z0-9-]*',service)]
    else:
        required = set(expected_services)
        selected = [ident for ident, service in (line.split() for line in ids if len(line.split()) == 2)
                    if service in required]
    if not selected:
        raise RuntimeError('Unhealthy or ambiguous Airflow installation')
    inspected = json.loads(subprocess.check_output(['docker','inspect',*selected],text=True))
    services = {obj['Config']['Labels']['com.docker.compose.service']:obj for obj in inspected}
    missing_worker = expected_services is None and require_worker and not any(k.startswith('worker') for k in services)
    if not required<=services.keys() or missing_worker or len(services)!=len(selected) or any(
        obj['Config']['Labels']['com.docker.compose.project'] != project
        or not obj['State']['Running'] or obj['State'].get('Paused')
        for obj in inspected
    ):
        raise RuntimeError('Unhealthy or ambiguous Airflow installation')
    unhealthy = sorted(name for name, obj in services.items()
                       if obj['State'].get('Health', {}).get('Status') != 'healthy')
    if unhealthy:
        raise UnhealthyServices('Unhealthy Airflow services: ' + ', '.join(unhealthy))
    return services


def snapshot_services(*, require_worker):
    deadline = time.monotonic() + 60
    while True:
        try:
            return live_services(require_worker=require_worker)
        except UnhealthyServices:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise
            time.sleep(min(5, remaining))


def capture(folder, *, require_worker=True):
    live = snapshot_services(require_worker=require_worker)
    folder=Path(folder);folder.mkdir(parents=True,mode=0o700,exist_ok=True)
    services={};networks={};volumes={}
    for service,info in live.items():
        cfg=info['Config'];host=info['HostConfig']
        value={'image':info['Image'],'entrypoint':cfg['Entrypoint'],'command':cfg['Cmd'],'user':cfg['User'],
            'working_dir':cfg['WorkingDir'],'hostname':cfg['Hostname'],'environment':cfg['Env'],
            'restart':'unless-stopped','cap_drop':host.get('CapDrop') or [],'security_opt':host.get('SecurityOpt') or [],
            'read_only':host.get('ReadonlyRootfs',False),'init':bool(host.get('Init')),
            'mem_limit':host['Memory'],'cpus':host['NanoCpus']/1e9,'pids_limit':host['PidsLimit'],
            'logging':{'driver':host['LogConfig']['Type'],'options':host['LogConfig']['Config']},
            'volumes':[],'networks':{}}
        if host.get('Tmpfs'):value['tmpfs']=[k+':'+v for k,v in host['Tmpfs'].items()]
        if host.get('DnsOptions'):value['dns_opt']=host['DnsOptions']
        if host.get('CapAdd'):value['cap_add']=host['CapAdd']
        if cfg.get('Healthcheck'):
            check=cfg['Healthcheck']
            value['healthcheck']={'test':check['Test'],'interval':str(check.get('Interval',0))+'ns',
                'timeout':str(check.get('Timeout',0))+'ns','retries':check.get('Retries',0),
                'start_period':str(check.get('StartPeriod',0))+'ns'}
        for mount in info['Mounts']:
            if mount['Type']=='tmpfs':continue
            if mount['Type']=='volume':
                name=next((k for k,v in volumes.items() if v['name']==mount['Name']),None) or 'volume'+str(len(volumes)+1)
                volumes[name]={'external':True,'name':mount['Name']};source=name
                # Docker may report only SELinux flags in Mode even for read-only volumes.
                modifiers=[flag for flag in (mount['Mode'] or '').split(',') if flag and flag not in {'ro','rw'}]
                mode=','.join(['rw' if mount['RW'] else 'ro',*modifiers])
            elif mount['Type']=='bind':
                original=Path(mount['Source'])
                if original.exists():source=str(original.resolve(strict=True))
                else:
                    # A former runner checkout may already have disappeared while
                    # the live container still retains the mounted file inode.
                    result=subprocess.run(['docker','exec',info['Id'],'test','-f',mount['Destination']],capture_output=True,check=False)
                    if result.returncode:raise RuntimeError('Missing live bind directory; recover canonical state before rollout')
                    stable=folder/'stable-inputs'/('bind'+str(len(services))+'-'+str(len(value['volumes'])))
                    stable.parent.mkdir(mode=0o700,parents=True,exist_ok=True)
                    subprocess.run(['docker','cp',info['Id']+':'+mount['Destination'],str(stable)],check=True,capture_output=True)
                    stable.chmod(0o600);source=str(stable.resolve(strict=True))
                value['volumes'].append({'type':'bind','source':source,'target':mount['Destination'],
                    'read_only':not mount['RW'],'bind':{'create_host_path':False,'selinux':'z'}})
                continue
            else:raise RuntimeError('Unsupported live mount type')
            value['volumes'].append(source+':'+mount['Destination']+':'+mode)
        for actual,details in info['NetworkSettings']['Networks'].items():
            name=next((k for k,v in networks.items() if v['name']==actual),None) or 'network'+str(len(networks)+1)
            networks[name]={'external':True,'name':actual}
            value['networks'][name]={'aliases':details.get('Aliases') or []}
        bindings=host.get('PortBindings') or {}
        if bindings:
            value['ports']=[{'target':int(port.split('/')[0]),'published':binding['HostPort'],
                'host_ip':binding['HostIp'],'protocol':port.split('/')[1]} for port,items in bindings.items() for binding in items]
        services[service]=value
    def escape(value):
        if isinstance(value,str):return value.replace('$','$$')
        if isinstance(value,list):return [escape(v) for v in value]
        if isinstance(value,dict):return {k:escape(v) for k,v in value.items()}
        return value
    model=escape({'name':compose_project(),'services':services,'networks':networks,'volumes':volumes})
    path=folder/'compose.json';path.write_text(json.dumps(model,indent=2)+'\n');path.chmod(0o600)
    shutil.copy2(state_root(root=ROOT)/'generated/airflow.cfg',folder/'airflow.cfg')
    subprocess.run(['docker','compose','-f',str(path),'config','--quiet'],check=True)
    return path
