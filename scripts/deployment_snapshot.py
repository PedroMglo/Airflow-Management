"""Private native Compose rollback snapshot of the five live Airflow services.

Inspected environment/mount details stay local (0600), never in Git or logs.
All existing networks and durable volumes remain external; nothing is deleted.
"""
import json
import shutil
import subprocess
from pathlib import Path

from network_bootstrap import VARIABLE, network_bootstrap_ready
from platform_environment import compose_project, state_root
from resource_requests import ROOT, authority

SERVICES=['api','scheduler','dag-processor','worker','triggerer']


def healthy(info):
    """External workers wait before Airflow; health starts after their ACL proof."""
    flags = [value for value in info['Config'].get('Env', []) if value.startswith(VARIABLE + '=')]
    if not flags:
        return info['State'].get('Health', {}).get('Status') == 'healthy'
    service = info['Config']['Labels']['com.docker.compose.service']
    policy = authority()
    projects = [project for project, name in policy.get('project_profiles', {}).items()
                if policy['execution_profiles'][name]['service'] == service]
    if len(projects) != 1:
        return False
    project = projects[0]
    profile = policy['execution_profiles'][policy['project_profiles'][project]]
    if profile['scope'] != 'project' or profile['trusted_projects'] != [project]:
        return False
    try:
        network_bootstrap_ready(info, project, policy)
        subprocess.run(['docker', 'exec', info['Id'], 'celery', '--app',
                        'airflow.providers.celery.executors.celery_executor.app', 'inspect', 'ping',
                        '-d', 'celery@' + info['Config']['Hostname']],
                       check=True, capture_output=True, timeout=15)
    except (OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError):
        return False
    return True


def live_services():
    ids = subprocess.check_output([
        'docker', 'ps', '--filter', 'label=com.docker.compose.project='+compose_project(),
        '--format', '{{.ID}} {{.Label "com.docker.compose.service"}}',
    ], text=True).splitlines()
    import re
    selected = [line.split()[0] for line in ids if len(line.split()) == 2 and
                (line.split()[1] in SERVICES or re.fullmatch(r'worker-[a-z0-9][a-z0-9-]*',line.split()[1]))]
    inspected = json.loads(subprocess.check_output(['docker','inspect',*selected],text=True))
    services = {obj['Config']['Labels']['com.docker.compose.service']:obj for obj in inspected}
    required={'api','scheduler','dag-processor','triggerer'}
    if (not required<=set(services) or not any(k.startswith('worker') for k in services)
        or len(services)!=len(selected)) or any(
        obj['Config']['Labels']['com.docker.compose.project'] != compose_project()
        or not obj['State']['Running'] or obj['State'].get('Paused')
        or not healthy(obj)
        for obj in inspected
    ):
        raise RuntimeError('Unhealthy or ambiguous Airflow installation')
    return services


def capture(folder):
    folder=Path(folder);folder.mkdir(parents=True,mode=0o700,exist_ok=True)
    services={};networks={};volumes={}
    for service,info in live_services().items():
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
