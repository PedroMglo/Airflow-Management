"""Fixed native provisioners: Airflow API, Docker, filesystem backend and nftables.

Only trusted manager code calls these after immutable administrative approval.
No shell evaluation, plugins, consumer code, host mounts or privileged workloads.
"""
import hashlib
import ipaddress
import json
import logging
import re
import socket
import subprocess
from pathlib import Path

from airflow_api import client
from network_bootstrap import network_bootstrap_challenge, release_network_bootstrap
from network_policy import apply as apply_network
from platform_environment import compose_project, environment, runtime_uid, state_root
from resource_requests import ROOT, authority, gh
from runtime_policy import (
    dependency_exception_matches,
    production_image_accepted,
    production_image_exception_matches,
)

from validation.connections import public_connection
from validation.external_postgres import external_postgres_binding
from validation.https_egress import (
    https_proxy_binding,
    private_endpoint_binding,
    private_endpoint_name,
)


def github_git_endpoints():
    """Official Git SSH ranges tolerate DNS rotation; no arbitrary egress."""
    values=gh('GET','meta')['git']
    if not isinstance(values,list) or not values or len(values)>512:
        raise ValueError('Invalid official GitHub Git network inventory')
    networks=[ipaddress.ip_network(value,strict=True) for value in values]
    if any(not net.is_global or (net.version==4 and net.prefixlen<16) for net in networks):
        raise ValueError('Overbroad official GitHub Git network inventory')
    # IPv6 remains denied by the existing platform network policy.
    return {(str(net),22) for net in networks if net.version==4}


def public_https_endpoints(host,port,registration):
    """Resolve one centrally registered TCP destination, never arbitrary egress.

    This is an IP/port ACL, not HTTP hostname confinement. Trusted clients still
    validate the original TLS hostname; shared CDN addresses are a stated limit.
    """
    if (registration!={'dns_name':host,'ports':[443]} or port!=443
            or not re.fullmatch(r'[a-z0-9](?:[a-z0-9.-]*[a-z0-9])?',host)
            or '.' not in host):
        raise ValueError('Public HTTPS destination requires exact central registration')
    addresses={item[4][0] for item in socket.getaddrinfo(host,port,socket.AF_INET,socket.SOCK_STREAM)}
    if not addresses or len(addresses)>128 or any(
            not ipaddress.IPv4Address(ip).is_global or ipaddress.IPv4Address(ip).is_multicast
            for ip in addresses):
        raise ValueError('Public HTTPS destination returned unsafe or excessive addresses')
    return {(ip,port) for ip in addresses}


def docker(*arguments):
    return subprocess.check_output(['docker',*arguments],text=True).strip()


class WorkerNotProvisioned(RuntimeError):
    """A registered native worker has not been deployed yet."""


def inspect_worker(project_id):
    config=authority()
    name = config['project_profiles'].get(project_id)
    if name is None:
        raise WorkerNotProvisioned('Project awaits a reviewed execution profile')
    profile=config['execution_profiles'][name]
    if project_id not in profile['trusted_projects']:raise ValueError('Project is not assigned to execution trust group')
    ids=docker('ps','--filter','label=com.docker.compose.project='+compose_project(),
               '--filter','label=com.docker.compose.service='+profile['service'],'--format','{{.ID}}').splitlines()
    if not ids:raise WorkerNotProvisioned('Registered worker awaits its approved rollout')
    if len(ids)!=1:raise RuntimeError('Expected exactly one registered worker instance')
    info=json.loads(docker('inspect',ids[0]))[0]
    if info['HostConfig']['Privileged'] or info['HostConfig'].get('CapAdd'):
        raise ValueError('Workload cannot have privileged mode or added capabilities')
    if info['HostConfig'].get('CapDrop')!=['ALL']:raise ValueError('Worker must drop all Linux capabilities')
    if any(m['Destination'] in ['/','/var/run/docker.sock','/run/docker.sock'] for m in info['Mounts']):
        raise ValueError('Worker exposes forbidden host resources')
    return profile,info


def provision_runtime(item):
    value=item['request']['runtime']
    if value['type']!='docker':return 'PENDING_CONTROL',{'reason':'Python runtime requires a centrally reviewed immutable environment binding'}
    approved=ROOT/'policies/runtime-images.json'
    attestation=json.loads(approved.read_text()).get('images',{}).get(value['image']) if approved.exists() else None
    if not attestation or item['bindings'].get('dependencies_sha256') not in attestation.get('dependency_locks_sha256',[attestation['dependencies_sha256']]):
        return 'PENDING_AUDIT',{'reason':'Immutable image/lock audit attestation required'}
    if (item.get('environment')=='production'
            and (not attestation.get('production_allowed') or attestation.get('image_audit_matches',0)!=0)
            and not production_image_accepted(item['project_id'],item['id'],attestation,
                                              value['image'],item['bindings']['dependencies_sha256'])):
        return 'PENDING_SECURITY',{'reason':'Runtime audit findings are not approved for production'}
    profile,worker=inspect_worker(item['project_id'])
    base=json.loads(docker('image','inspect',value['image']))[0]
    actual=json.loads(docker('image','inspect',worker['Image']))[0]
    base_layers=base['RootFS']['Layers']
    if actual['RootFS']['Layers'][:len(base_layers)]!=base_layers:
        return 'DRIFT',{'reason':'Worker does not inherit the approved immutable dependency image'}
    for path,expected in attestation['locks'].items():
        if path not in ['/tmp/airflow.lock','/tmp/dbt.lock','/tmp/dlt.lock']:
            return 'PENDING_AUDIT',{'reason':'Unrecognized runtime lock attestation'}
        installed='/opt/airflow/runtime-locks/'+Path(path).name
        observed=docker('exec',worker['Id'],'sha256sum',installed).split()[0]
        if observed!=expected:return 'DRIFT',{'reason':'Installed dependency lock differs from attestation'}
    return 'VERIFIED',{'image':value['image'],'platform_image':worker['Image'],
        'worker_hostname':worker['Config']['Hostname'],'scope':profile['scope']}


def provision_resource(item):
    value=item['request']['resource'];profile,worker=inspect_worker(item['project_id'])
    if value['gpu_count'] not in [None,0]:return 'PENDING_CONTROL',{'reason':'No GPU assignment has been centrally enabled'}
    if value['max_concurrent_tasks']>profile['max_concurrent_tasks']:return 'PENDING_CONTROL',{'reason':'Concurrency exceeds approved execution profile'}
    if value['cpu'] is not None:
        if value['cpu']>profile['max_cpu'] or value['memory_mb']>profile['max_memory_mb']:
            return 'PENDING_CONTROL',{'reason':'Compute request exceeds central capacity policy'}
        if (worker['HostConfig']['NanoCpus']!=int(value['cpu']*1e9)
            or worker['HostConfig']['Memory']!=value['memory_mb']*1024**2
            or worker['HostConfig'].get('DeviceRequests') or worker['HostConfig'].get('Devices')):
            return 'PENDING_RESOURCE_DEPLOYMENT',{'reason':'Docker CPU/RAM/GPU controls differ; deploy reviewed Compose configuration after drain'}
        concurrency=docker('exec',worker['Id'],'airflow','config','get-value','celery','worker_concurrency')
        if int(concurrency)!=profile['max_concurrent_tasks']:return 'DRIFT',{'reason':'Worker concurrency differs from approved profile'}
    api=client();name=value['pool'];slots=value['pool_slots']*value['max_concurrent_tasks']
    existing={p['name']:p for p in api('/api/v2/pools?limit=100')['pools']}
    requested={'name':name,'slots':slots,'description':'Approved project resource '+item['request_sha256'],'include_deferred':True}
    if name not in existing:api('/api/v2/pools',requested,'POST')
    elif existing[name]['slots']!=slots or not existing[name]['include_deferred']:
        api('/api/v2/pools/'+name,{'pool':name,**{k:v for k,v in requested.items() if k!='name'}},'PATCH')
    observed=api('/api/v2/pools/'+name)
    if observed['slots']!=slots or not observed['include_deferred']:return 'DRIFT',{'reason':'Pool control not effective'}
    return 'VERIFIED',{'configuration':value,'scope':profile['scope'],'worker_hostname':worker['Config']['Hostname']}


def provision_access(item):
    value=item['request']['access'];profile,worker=inspect_worker(item['project_id'])
    if value['type']=='network':return 'PENDING_NETWORK_POLICY',{'reason':'Network access must be reconciled with all approved endpoint requests in the native kernel ACL'}
    allowed=authority()['volumes'].get(item['project_id'],{}).get(value['volume'])
    if not allowed or any(allowed[k]!=value[k] for k in ['mount_path','mode']):
        return 'PENDING_CONTROL',{'reason':'Named volume/path/mode not centrally enabled'}
    mounts=[m for m in worker['Mounts'] if m.get('Name')==allowed.get('name',value['volume']) and m['Destination']==value['mount_path']]
    if len(mounts)!=1 or mounts[0]['RW']!=(value['mode']=='rw'):
        return 'PENDING_ACCESS_DEPLOYMENT',{'reason':'Docker mount differs from approved request; apply reviewed Compose after drain'}
    if allowed.get('directory_mode'):
        mode=allowed['directory_mode']
        if mode not in {'0700','0770'}:raise ValueError('Unsupported private volume mode')
        observed=json.loads(docker('exec',worker['Id'],'python','-c',
            "import json,os,stat,sys; s=os.stat(sys.argv[1]); print(json.dumps([s.st_uid,stat.S_IMODE(s.st_mode)]))",value['mount_path']))
        if observed != [runtime_uid(),int(mode,8)]:
            return 'DRIFT',{'reason':'Volume ownership or private directory mode differs'}
    return 'VERIFIED',{'configuration':value,'scope':profile['scope'],'worker_hostname':worker['Config']['Hostname']}


def provision_exception(item):
    value=item['request']['security_exception']
    environment=item.get('environment')
    policy=value['policy_id']
    if (environment!=value['environment'] or environment not in {'conformance','development','production'}
            or policy not in {'DEPS-SECURITY','IMAGE-SECURITY'}):
        return 'PENDING_CONTROL',{'reason':'Security exception outside the authorized environment or policy'}
    if policy=='IMAGE-SECURITY' and environment!='production':
        return 'PENDING_CONTROL',{'reason':'Image acceptance is production-scoped only'}
    if environment=='conformance' and value['artifact']!='pkg:pypi/orjson@3.13.0':
        return 'PENDING_CONTROL',{'reason':'Artifact outside authorized exception scope'}
    resolved=item.get('bindings',{})
    runtime=resolved.get('runtime',{})
    if not isinstance(runtime,dict) or not runtime.get('image') or not runtime.get('dependencies_sha256'):
        return 'PENDING_SECURITY',{'reason':'Security exception lacks an immutable runtime binding'}
    legacy='dependency_audit' not in resolved
    if environment in {'development','production'}:
        image=runtime.get('image')
        digest=runtime.get('dependencies_sha256')
        attestation=json.loads((ROOT/'policies/runtime-images.json').read_text())['images'].get(image,{})
        matched=(production_image_exception_matches(item,attestation,image,digest) if policy=='IMAGE-SECURITY'
                 else dependency_exception_matches(item,attestation,image,digest,environment))
        if not matched:
            return 'PENDING_SECURITY',{'reason':'Security exception differs from the audited scope'}
    if environment=='production':
        if ((not attestation.get('production_allowed') or attestation.get('image_audit_matches',0)!=0)
                and not production_image_accepted(item['project_id'],value['runtime_id'],attestation,image,digest)):
            return 'PENDING_SECURITY',{'reason':'Independent production image audit gate is pending'}
        profile,worker=inspect_worker(item['project_id'])
        if profile['scope']!='project':
            return 'DRIFT',{'reason':'Production exception requires a dedicated project worker'}
        if (legacy or policy=='IMAGE-SECURITY') and 'DLT_USE_JSON=simplejson' not in worker['Config']['Env']:
            return 'DRIFT',{'reason':'Dedicated worker does not have the required official dlt JSON backend'}
    effective={'artifact':value['artifact'],'environment':environment,'runtime':runtime}
    if legacy:
        effective['mitigation']='DLT_USE_JSON=simplejson; orjson must not be imported by dlt workload'
    else:
        effective['dependency_audit']=resolved['dependency_audit']
    return 'VERIFIED',effective


def worker_identity(container_id):
    return json.loads(docker('exec',container_id,'python','-c',
        "import json,os; from resource_gate import worker_boot_id; print(json.dumps({'network_namespace':os.readlink('/proc/self/ns/net'),'worker_boot_id':worker_boot_id()}))"))


def verified_https_proxy(item, profile, worker, policy):
    expected = https_proxy_binding(item['request'], policy)
    if expected != item.get('bindings', {}).get('https_proxy'):
        raise ValueError('HTTPS proxy differs from the immutable approval')
    if expected is None:
        return None

    project = item['project_id']
    namespace = compose_project()
    front = f'{namespace}_{project}-https-proxy'
    outbound = f'{namespace}_{project}-https-outbound'
    if (profile['scope'] != 'project' or profile['trusted_projects'] != [project]
            or (expected['worker_network'], expected['outbound_network']) != (front, outbound)):
        raise ValueError('HTTPS proxy requires independent project networks')

    proxy, = json.loads(docker('inspect', expected['container']))
    config = proxy['HostConfig']
    networks = proxy['NetworkSettings']['Networks']
    safety = config.get('SecurityOpt') or []
    if (proxy['Name'] != '/' + expected['container'] or not proxy['State']['Running']
            or proxy['Image'] != expected['image'] or proxy['Config']['User'] != '1000:0'
            or config['Privileged'] or config.get('CapAdd') or config.get('CapDrop') != ['ALL']
            or not any(option in safety for option in ('no-new-privileges', 'no-new-privileges:true'))
            or not config['ReadonlyRootfs'] or config.get('PortBindings') or config.get('PublishAllPorts')
            or any(mount['Type'] != 'tmpfs' or mount['Destination'] != '/tmp' for mount in proxy.get('Mounts', []))
            or set(networks) != {front, outbound}
            or set(networks) & worker['NetworkSettings']['Networks'].keys() != {front}
            or expected['host'] not in (networks[front].get('Aliases') or [])):
        raise ValueError('Running HTTPS proxy differs from the approved topology')

    for name, internal, members in ((front, True, {worker['Id'], proxy['Id']}), (outbound, False, {proxy['Id']})):
        network, = json.loads(docker('network', 'inspect', name))
        if (network['Name'] != name or network['Driver'] != 'bridge' or network['Internal'] != internal
                or set(network['Containers']) != members):
            raise ValueError('HTTPS proxy network membership differs from the approved topology')

    observed = subprocess.check_output(
        ['docker', 'exec', proxy['Id'], '/usr/bin/cat', '/etc/squid/squid.conf'], timeout=15,
    )
    if hashlib.sha256(observed).hexdigest() != expected['config_sha256']:
        raise ValueError('Running HTTPS proxy configuration differs from the approval')
    return str(ipaddress.IPv4Address(networks[front]['IPAddress'])), expected['port']


def verified_private_endpoint(item, profile, worker, policy):
    request = item['request']
    is_connection = item['kind'] == 'connection'
    connection = public_connection(request, policy) if is_connection else None
    expected = private_endpoint_binding(request, policy, connection=connection)
    if expected != item.get('bindings', {}).get('private_endpoint'):
        raise ValueError('Private endpoint differs from the immutable approval')
    if expected is None:
        return None

    if is_connection and connection != item['bindings'].get('connection', request['connection']):
        raise ValueError('Private endpoint Connection differs from the immutable approval')
    target = connection if is_connection else request['access']
    host = target['host']
    project = item['project_id']
    network_name = f'{compose_project()}_{private_endpoint_name(project, host)}'
    if (profile['scope'] != 'project' or profile['trusted_projects'] != [project]
            or expected['worker_network'] != network_name
            or network_name not in worker['NetworkSettings']['Networks']):
        raise ValueError('Private endpoint requires a dedicated project network')

    peer, = json.loads(docker('inspect', expected['container']))
    network, = json.loads(docker('network', 'inspect', network_name))
    attachment = peer['NetworkSettings']['Networks'].get(network_name) or {}
    config = peer['HostConfig']
    if (peer['Name'] != '/' + expected['container'] or not peer['State']['Running']
            or peer['Image'] != expected['image']
            or config['Privileged'] or config.get('PortBindings') or config.get('PublishAllPorts')
            or host not in (attachment.get('Aliases') or []) or not attachment.get('IPAddress')
            or network['Name'] != network_name or network['Driver'] != 'bridge' or not network['Internal']
            or set(network['Containers'] or {}) != {worker['Id'], peer['Id']}):
        raise ValueError('Running private endpoint differs from the approved topology')
    return str(ipaddress.IPv4Address(attachment['IPAddress'])), target['port']


def verified_external_postgres(item, profile, worker, policy, *, allow_unattached=False):
    """Verify one explicit external PostgreSQL route without inspecting its server.

    The route adds only exact IPv4/port pairs to the existing deny-by-default ACL.
    Native provider/identity/CONNECT lease checks remain independent requirements.
    """
    approved = item.get('bindings', {}).get('external_postgres')
    if item['kind'] != 'connection':
        if approved is not None:
            raise ValueError('External PostgreSQL is only a Connection transport')
        return None
    if approved is None and not any(
        isinstance(destination, dict)
        and item['project_id'] in destination.get('external_postgres', {})
        for destination in policy.get('network_destinations', {}).values()
    ):
        return None
    request = item['request']
    connection = public_connection(request, policy)
    expected = external_postgres_binding(
        request, policy, connection=connection, environment=environment()['id'],
    )
    if expected != approved:
        raise ValueError('External PostgreSQL differs from the immutable approval')
    if expected is None:
        return None
    project = item['project_id']
    network_name = f'{compose_project()}_{project}-external-postgres'
    if (project != request['request']['project_id']
            or expected['environment'] != environment()['id']
            or expected['hostname'] != connection['host'] or expected['port'] != connection['port']
            or connection != item['bindings'].get('connection', request['connection'])
            or profile['scope'] != 'project' or profile['trusted_projects'] != [project]
            or expected['worker_network'] != network_name):
        raise ValueError('External PostgreSQL requires an exact dedicated project network')
    bootstrap_name = network_name + '-bootstrap'
    if bootstrap_name not in worker['NetworkSettings']['Networks']:
        raise ValueError('External PostgreSQL requires its internal bootstrap network')
    bootstrap, = json.loads(docker('network', 'inspect', bootstrap_name))
    if (bootstrap['Name'] != bootstrap_name or bootstrap['Driver'] != 'bridge'
            or bootstrap['Internal'] is not True
            or set(bootstrap.get('Containers') or {}) != {worker['Id']}):
        raise ValueError('External PostgreSQL bootstrap network differs from approval')
    attached = network_name in worker['NetworkSettings']['Networks']
    network, = json.loads(docker('network', 'inspect', network_name))
    if (network['Name'] != network_name or network['Driver'] != 'bridge'
            or network['Internal'] is not False
            or (not attached and not allow_unattached)
            or set(network.get('Containers') or {}) != ({worker['Id']} if attached else set())):
        raise ValueError('External PostgreSQL network membership differs from approval')
    ca_target = connection['extra']['sslrootcert']
    mounts = [mount for mount in worker.get('Mounts', [])
              if mount.get('Destination') == ca_target]
    if (len(mounts) != 1 or mounts[0].get('Type') != 'bind'
            or mounts[0].get('RW') is not False):
        raise ValueError('External PostgreSQL requires the approved public CA mounted read-only')
    ca = Path(mounts[0]['Source'])
    root = state_root().resolve()
    allowed = root / 'secrets' / 'ca.crt'
    if (ca != allowed or ca.parent.resolve() != root / 'secrets'
            or ca.is_symlink() or not ca.is_file()
            or not 0 < ca.stat().st_size <= 1024 * 1024
            or hashlib.sha256(ca.read_bytes()).hexdigest() != expected['server_ca_sha256']):
        raise ValueError('Mounted public PostgreSQL CA differs from approval')
    host, port = connection['host'], connection['port']
    try:
        literal = ipaddress.IPv4Address(host)
    except ipaddress.AddressValueError:
        addresses = {str(ipaddress.IPv4Address(row[4][0])) for row in socket.getaddrinfo(
            host, port, socket.AF_INET, socket.SOCK_STREAM,
        )}
    else:
        addresses = {str(literal)}
    if not addresses or addresses != {address['ipv4'] for address in expected['addresses']}:
        raise ValueError('External PostgreSQL DNS differs from the exact approved IPv4 set')
    return {(address, port) for address in addresses}


def reconcile_network(project_id,approved_items):
    profile,worker=inspect_worker(project_id)
    policy=authority()
    before=worker_identity(worker['Id'])
    endpoints=set();warnings=[];external_items=[]
    for service,port in [('api',8080),('redis',6379),('marquez',5000)]:
        owner=policy.get('platform_service_projects',{}).get(service,compose_project())
        ids=docker('ps','--filter','label=com.docker.compose.project='+owner,
            '--filter','label=com.docker.compose.service='+service,'--format','{{.ID}}').splitlines()
        if not ids and service=='marquez':
            warnings.append('Lineage backend unavailable; native persistent event transport remains enabled')
            continue
        if len(ids)!=1:raise RuntimeError('Required platform endpoint unavailable: '+service)
        target=json.loads(docker('inspect',ids[0]))[0]
        for network in target['NetworkSettings']['Networks'].values():
            if network['IPAddress']:endpoints.add((network['IPAddress'],port))
    # GitDagBundle read-only source access is a platform dependency, not arbitrary egress.
    endpoints.update(github_git_endpoints())
    for item in approved_items:
        kind=item['kind']
        if kind=='connection':value=item.get('bindings',{}).get('connection',item['request']['connection']);host=value['host'];port=value['port']
        elif kind=='access' and item['request']['access']['type']=='network':
            value=item['request']['access'];host=value['host'];port=value['port']
            if value['protocol']!='tcp':raise ValueError('UDP access has not been centrally enabled')
            proxy = verified_https_proxy(item, profile, worker, policy)
            if proxy is not None:
                endpoints.add(proxy)
                continue
        else:continue
        external = verified_external_postgres(item, profile, worker, policy, allow_unattached=True)
        if external is not None:
            endpoints.update(external)
            external_items.append(item)
            continue
        endpoint = verified_private_endpoint(item, profile, worker, policy)
        if endpoint is not None:
            endpoints.add(endpoint)
            continue
        target=policy.get('network_destinations',{}).get(host)
        if not target or port not in target['ports']:raise ValueError('Network endpoint is not centrally enabled')
        if 'dns_name' in target:
            endpoints.update(public_https_endpoints(host,port,target))
            continue
        if 'container' not in target:
            raise ValueError('Network endpoint is missing an approved route for this project')
        info=json.loads(docker('inspect',target['container']))[0]
        addresses={network['IPAddress'] for name,network in info['NetworkSettings']['Networks'].items()
                   if network['IPAddress'] and name in worker['NetworkSettings']['Networks']}
        if not addresses:raise ValueError('Approved destination unavailable on worker networks')
        endpoints.update((address,port) for address in addresses)
    control=policy['network_control_image']
    challenge = network_bootstrap_challenge(worker, project_id, policy) if external_items else None
    # Install and verify default drop before adding any outbound bridge. The trusted
    # entrypoint waits for a new challenge-bound proof after every container start.
    connected = []
    try:
        state=apply_network(worker['Id'],control,sorted(endpoints))
        if external_items:
            networks = {item['bindings']['external_postgres']['worker_network'] for item in external_items}
            for network in sorted(networks):
                if network not in worker['NetworkSettings']['Networks']:
                    docker('network', 'connect', network, worker['Id'])
                    connected.append(network)
            current, = json.loads(docker('inspect', worker['Id']))
            if current['Id'] != worker['Id']:
                raise RuntimeError('Worker changed during external PostgreSQL attachment')
            for item in external_items:
                verified_external_postgres(item, profile, current, policy)
            state=apply_network(worker['Id'],control,sorted(endpoints))
        after=worker_identity(worker['Id'])
        if before!=after:raise RuntimeError('Worker restarted during network reconciliation; retry without admitting tasks')
        if external_items:
            release_network_bootstrap(current, project_id, policy, expected_challenge=challenge)
    except Exception:
        # Compensate only attachments successfully added by this attempt. Preserve
        # the default-drop ACL and every pre-existing network; never remove a bridge.
        for network in reversed(connected):
            try:
                docker('network', 'disconnect', network, worker['Id'])
            except (OSError, subprocess.SubprocessError):
                logging.getLogger(__name__).warning(
                    'External PostgreSQL attachment cleanup failed; bootstrap proof remains closed'
                )
        raise
    return state|after|{'worker_hostname':worker['Config']['Hostname'],'scope':profile['scope'],'warnings':warnings}


def read_worker_index(container):
    """Read the mounted immutable administrative export, not an old image default."""
    return json.loads(docker('exec',container,'python','-c',
        "import os; from pathlib import Path; print(Path(os.environ.get('AIRFLOW_MANAGEMENT_PROJECT_INDEX','/opt/airflow/config/approved.json')).read_text())"))
