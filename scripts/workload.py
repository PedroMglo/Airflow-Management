"""Translate reviewed release data to native Compose mounts. No host operations."""

import copy
import json
import re
from pathlib import Path

from validation.connections import (
    POSTGRES_CLIENT_CERTIFICATE,
    certificate_only,
    public_connection,
)
from validation.external_postgres import external_postgres_binding
from validation.https_egress import private_endpoint_name

if __package__:
    from .platform_environment import (
        environment,
        runtime_uid,
        state_root,
        worker_backend,
    )
    from .runtime_parameters import normalized_parameters
else:
    from platform_environment import (
        environment,
        runtime_uid,
        state_root,
        worker_backend,
    )
    from runtime_parameters import normalized_parameters


def public_connections(projects,*,compose=False,include_certificate_only=True):
    """Native AIRFLOW_CONN JSON for pure metadata parsing; never include credentials.

    The approved LocalFilesystemBackend remains first for actual secret lookup.
    Docker Compose data escapes prevent consumer text expanding host variables.
    """
    result={}
    for project in projects:
        if not project['enabled']:continue
        for item in project.get('resource_envelopes',[]):
            if item['kind']!='connection':continue
            bindings = item.get('bindings', {})
            if not include_certificate_only and bindings.get('authentication') == POSTGRES_CLIENT_CERTIFICATE:
                continue  # The worker must use its verified filesystem backend for this identity.
            source=bindings.get('connection',item['request']['connection'])
            fields={key:source.get(key) for key in ('conn_type','host','port','schema','login','extra')}
            key='AIRFLOW_CONN_'+item['id'].upper()
            value=json.dumps(fields,sort_keys=True,separators=(',',':'))
            if compose:value=value.replace('$','$$')
            if key in result and result[key]!=value:raise ValueError('Ambiguous native Connection metadata')
            result[key]=value
    if sum(len(k)+len(v) for k,v in result.items())>128*1024:
        raise ValueError('Public Connection environment exceeds the reviewed 128KiB bound')
    return result


def variables(projects):
    result = {}
    for p in projects:
        if not p["enabled"]:
            continue
        key = p["id"].replace("-", "_") + "_runtime"
        if key in result:
            raise ValueError("Duplicate runtime variable")
        runtime = {"runtime_id": p["runtime_id"], "environment": p["environment"]}
        if "dlt" in p["components"]:
            runtime.update(
                dlt_python=p["dlt_runtime"] + "/bin/python",
                state_dir=p["dlt_state_dir"] + "/" + p["environment"],
            )
        if "dbt" in p["components"]:
            runtime.update(
                dbt_binary=p["runtime"] + "/bin/dbt",
                dbt_profiles="/opt/airflow/dbt-profiles/"+p["id"],
            )
        if p.get("artifact_dir"):
            runtime["artifact_root"] = p["artifact_dir"]
        if "runtime_parameters" in p:
            runtime.update(normalized_parameters(p["runtime_parameters"]))
        result[key] = json.dumps(runtime)
    return result


def source_mount(project, state):
    pid = project['id']
    if not re.fullmatch(r'[a-z0-9][a-z0-9-]{2,47}', pid):
        raise ValueError('Invalid consumer source identity')
    return {'type': 'bind', 'source': state + f'/resource-inputs/{pid}/github-app/runtime.git',
            'target': f'/run/airflow-sources/{pid}.git', 'read_only': True,
            'bind': {'create_host_path': False, 'selinux': 'z'}}


def _group_overlay(projects, policy, *, target_environment=None):
    """Render only centrally registered paths; grants are checked separately."""
    selected=environment(target_environment)
    prefix=selected["compose_project"]+"_"
    state="${AIRFLOW_STATE_DIR:-./"+state_root(selected["id"]).relative_to(Path(__file__).resolve().parents[1]).as_posix()+"}"
    volumes, files, worker, init = {}, {}, [], []
    private_targets = []
    environments = set()
    reserved = {"logs", "bundles", "redis", "lineage-events"}
    root = "/run/project-secrets/"

    def bind(name, target):
        if target in files:
            if name == files[target] == "ca.crt":
                return
            raise ValueError("Ambiguous worker secret target")
        files[target] = name
        worker.append(
            {
                "type": "bind",
                "source": state+"/secrets/" + name,
                "target": target,
                "read_only": True,
                "bind": {"create_host_path": False, "selinux": "z"},
            }
        )

    for project in projects:
        if not project["enabled"]:
            continue
        pid = project["id"]
        env = project["environment"]
        environments.add(env)
        if not re.fullmatch("[a-z][a-z0-9-]{2,47}", pid) or env not in selected["manifest_environments"]:
            raise ValueError("Unexpected deployment environment or project identity")
        if 'dbt' in project['components']:
            worker.append({'type':'bind','source':state+'/generated/dbt-profiles/'+pid,
                           'target':'/opt/airflow/dbt-profiles/'+pid,'read_only':True,
                           'bind':{'create_host_path':False,'selinux':'z'}})
        if 'source_app' in project:
            worker.append(source_mount(project, state))
        else:
            key = pid + "-git"
            bind(key, "/run/airflow-secrets/" + key)
        for item in project["resource_envelopes"]:
            if (
                item["project_id"] != pid
                or item.get("environment", "conformance") != env
            ):
                raise ValueError("Resource outside deployment scope")
            req = item["request"]
            if item["kind"] == "access" and req["access"]["type"] == "volume":
                value = req["access"]
                name, target, mode = (
                    value[k] for k in ("volume", "mount_path", "mode")
                )
                allowed = policy["volumes"].get(pid, {}).get(name)
                physical=(allowed or {}).get("name",name)
                local=physical.removeprefix(prefix)
                if (
                    not allowed
                    or allowed["mount_path"] != target
                    or allowed["mode"] != mode
                    # Explicitly approved nested named volumes may shadow a
                    # directory in the same project's state (e.g. OAuth state).
                    # No path is inferred from a consumer or outside these roots.
                    or not re.fullmatch(
                        rf"/opt/airflow/(?:project-state|artifacts)/{pid}(?:/[a-z0-9][a-z0-9_-]*)*",
                        target,
                    )
                    or allowed.get("directory_mode","0770") not in {"0700","0770"}
                    or not re.fullmatch("[a-z0-9][a-z0-9_-]*", local)
                    or local == physical
                    or local in reserved
                    or local in volumes
                    or mode not in {"ro", "rw"}
                    or any(m["target"] == target for m in worker)
                ):
                    raise ValueError("Invalid or conflicting administrative volume")
                volumes[local] = {"name": physical}
                mount = {
                    "type": "volume",
                    "source": local,
                    "target": target,
                    "read_only": mode == "ro",
                    "volume":{"nocopy":True},
                }
                worker.append(mount)
                if mode == "rw":
                    init.append(mount)
                    if allowed.get("directory_mode")=="0700":private_targets.append(target)
            if item["kind"] != "connection":
                continue
            conn = item.get("bindings",{}).get("connection",req["connection"])
            extra = conn.get("extra") or {}
            paths = {
                k: v
                for k, v in extra.items()
                if isinstance(v, str) and v.startswith(root)
            }
            if not paths:
                continue
            ref = req["credentials"]["secret_ref"]
            registered = policy["credential_refs"].get(ref)
            certificate_only(req, policy)  # Reject an invalid mode before binding private files.
            if (
                not registered
                or registered.get("conn_id") != item["id"]
                or registered["project_id"] != pid
                or any(
                    conn.get(k) != v for k, v in registered.items() if k not in {"project_id", "authentication"}
                )
                or not re.fullmatch("[a-z][a-z0-9_]{0,62}", registered.get("login", ""))
                or registered["login"] in {"client", "marquez_metadata", "ca"}
            ):
                raise ValueError("Unregistered certificate identity")
            for field, target in sorted(paths.items()):
                if field not in {
                    "sslcert",
                    "sslkey",
                    "sslrootcert",
                } or not re.fullmatch(
                    r"/run/project-secrets/[A-Za-z0-9_-]+\.(?:crt|key)", target
                ):
                    raise ValueError("Unsupported credential path")
                name = {
                    "sslcert": registered["login"] + ".crt",
                    "sslkey": registered["login"] + ".key",
                    "sslrootcert": "ca.crt",
                }[field]
                bind(name, target)
    env = selected["github_environment"]
    services = {
        "worker": {
            "volumes": worker,
            "environment": {**public_connections(projects,compose=True,include_certificate_only=False),"OPENLINEAGE_NAMESPACE": "data-platform-" + env,"AIRFLOW_MANAGEMENT_ENVIRONMENT":selected["id"]},
        }
    }
    if init:
        # Fixed commands and validated paths only. Never chown existing data recursively.
        dirs = [m["target"] for m in init]
        state_dirs=[path+"/"+env for path in dirs if path.rsplit("/",1)[0]=="/opt/airflow/project-state"]
        tasks = ["mkdir -p " + path for path in state_dirs]
        targets = " ".join(
            [
                "/data",
                "/logs",
                "/bundles",
                "/lineage-events",
                *dirs,
                *state_dirs,
            ]
        )
        tasks.extend([f"chown {runtime_uid()}:0 {targets}", "chmod 0770 " + targets])
        if private_targets:tasks.append("chmod 0700 "+" ".join(private_targets))
        services["volume-init"] = {"volumes": init, "command": [" && ".join(tasks)]}
    return {"services": services, "volumes": volumes}


def groups(projects,policy):
    """Native Celery trust groups, never consumer-selected service/queue names."""
    result={}
    for project in projects:
        if not project['enabled']:continue
        pid=project['id']
        name=policy['project_profiles'].get(pid)
        profile=policy['execution_profiles'].get(name)
        if not profile or pid not in profile['trusted_projects']:
            raise ValueError('Project requires an authorized execution profile')
        service=profile['service'];queue=profile['queue']
        if not re.fullmatch(r'worker(?:-[a-z0-9][a-z0-9-]{0,47})?',service) or not re.fullmatch(r'[a-z][a-z0-9_-]{0,63}',queue):
            raise ValueError('Invalid native service or queue')
        if profile['scope']=='project' and profile['trusted_projects']!=[pid]:
            raise ValueError('Dedicated worker requires exactly one trusted project')
        if service in result and result[service]['profile']!=profile:
            raise ValueError('Two execution profiles cannot own the same worker service')
        result.setdefault(service,{'profile':profile,'projects':[]})['projects'].append(project)
    queues=[v['profile']['queue'] for v in result.values()]
    if len(queues)!=len(set(queues)):raise ValueError('A native queue must have one authorized trust group')
    return result


def _external_postgres_networks(projects, profile, policy, selected):
    networks = {}
    for project in projects:
        if not project['enabled']:
            continue
        pid = project['id']
        for item in project['resource_envelopes']:
            approved = item.get('bindings', {}).get('external_postgres')
            if item['kind'] != 'connection':
                if approved is not None:
                    raise ValueError('External PostgreSQL requires a Connection')
                continue
            if approved is None and not any(
                isinstance(destination, dict)
                and pid in destination.get('external_postgres', {})
                for destination in policy.get('network_destinations', {}).values()
            ):
                # Preserve the pure renderer's legacy metadata fixtures. An opt-in
                # or previously bound route always takes the strict full path.
                continue
            request = item['request']
            connection = public_connection(request, policy)
            expected = external_postgres_binding(
                request, policy, connection=connection, environment=selected['id'],
            )
            if expected != approved:
                raise ValueError('External PostgreSQL differs from immutable workload approval')
            if expected is None:
                continue
            name = pid + '-external-postgres'
            network = selected['compose_project'] + '_' + name
            if (profile['scope'] != 'project' or profile['trusted_projects'] != [pid]
                    or item['project_id'] != pid or request['request']['project_id'] != pid
                    or connection != item['bindings'].get('connection', request['connection'])
                    or expected['worker_network'] != network):
                raise ValueError('External PostgreSQL network belongs to another trust scope')
            networks[name] = {'name': network, 'external': True}
    return networks


def overlay(projects,policy,*,target_environment=None):
    if not policy.get('execution_profiles'):
        # Pure rendering fixtures contain no execution grants.
        return _group_overlay(projects,policy,target_environment=target_environment)
    selected=environment(target_environment)
    state='${AIRFLOW_STATE_DIR:-./'+state_root(selected['id']).relative_to(Path(__file__).resolve().parents[1]).as_posix()+'}'
    model={'services':{'dag-processor':{'environment':public_connections(projects,compose=True)},
        'api':{'volumes':[{'type':'bind','source':state+'/secrets/api-connections',
            'target':'/run/airflow-connections','read_only':True,'bind':{'create_host_path':False,'selinux':'z'}}]}},'volumes':{}}
    sources = [source_mount(p, state) for p in projects if p['enabled'] and 'source_app' in p]
    if sources:
        model['services']['dag-processor']['volumes'] = sources
    volume_init=[];group_init_commands=[]
    if not any(p['enabled'] for p in projects):
        model['services']['worker']={'volumes':[
            {'type':'bind','source':state+'/secrets/native-connections','target':'/run/airflow-connections','read_only':True,'bind':{'create_host_path':False,'selinux':'z'}},
            {'type':'bind','source':state+'/generated/runtime-config/worker','target':'/opt/airflow/runtime-config','read_only':True,'bind':{'create_host_path':False,'selinux':'z'}},
        ]}
        return model
    for service,group in groups(projects,policy).items():
        part=_group_overlay(group['projects'],policy,target_environment=target_environment)
        profile=group['profile']
        worker=part['services'].pop('worker')
        backend=state+'/'+worker_backend(group['projects'][0]['id'],policy).relative_to(state_root(selected['id'])).as_posix()
        routes = [item['bindings']['https_proxy'] for project in group['projects']
                  for item in project['resource_envelopes'] if 'https_proxy' in item.get('bindings', {})]
        endpoints = [item for project in group['projects'] for item in project['resource_envelopes']
                     if 'private_endpoint' in item.get('bindings', {})]
        external_networks = _external_postgres_networks(group['projects'], profile, policy, selected)
        if routes or endpoints or external_networks:
            if profile['scope'] != 'project':
                raise ValueError('Private network routes require a dedicated project worker')
            pid = group['projects'][0]['id']
            worker_networks = {}
            if external_networks:
                bootstrap = pid + '-external-postgres-bootstrap'
                worker_networks[bootstrap] = {
                    'name': selected['compose_project'] + '_' + bootstrap,
                    'driver': 'bridge', 'internal': True,
                }
                worker['environment']['AIRFLOW_MANAGEMENT_NETWORK_BOOTSTRAP'] = 'required'
                worker['healthcheck'] = {'disable': True}
            if routes:
                name = pid + '-https-proxy'
                network = selected['compose_project'] + '_' + name
                if any(route['worker_network'] != network for route in routes):
                    raise ValueError('HTTPS proxy network belongs to another project or environment')
                worker_networks[name] = {'name': network, 'external': True}
            for item in endpoints:
                request = item['request']
                target = (item['bindings'].get('connection', request['connection'])
                          if item['kind'] == 'connection' else request['access'])
                name = private_endpoint_name(pid, target['host'])
                network = selected['compose_project'] + '_' + name
                if item['project_id'] != pid or item['bindings']['private_endpoint']['worker_network'] != network:
                    raise ValueError('Private endpoint network belongs to another project or environment')
                worker_networks[name] = {'name': network, 'external': True}
            worker['networks'] = list(worker_networks)
            model.setdefault('networks', {}).update(worker_networks)
            # Registered outbound bridges are never attached at Compose boot.
            # Native reconciliation attaches them only after default-drop ACLs.
            model['networks'].update(external_networks)
        worker['volumes'].extend([
            {'type':'bind','source':backend,'target':'/run/airflow-connections','read_only':True,'bind':{'create_host_path':False,'selinux':'z'}},
            {'type':'bind','source':state+'/generated/runtime-config/'+service,'target':'/opt/airflow/runtime-config','read_only':True,'bind':{'create_host_path':False,'selinux':'z'}},
        ])
        worker['command']=['celery','worker','--queues',profile['queue']]
        worker['mem_limit']=profile['max_memory_mb']*1024**2
        worker['cpus']=profile['max_cpu']
        worker['environment'].update(AIRFLOW__CELERY__WORKER_CONCURRENCY=str(profile['max_concurrent_tasks']))
        if selected['id']=='prd' and any(
            item['kind']=='security_exception'
            and item['request']['security_exception']['policy_id']=='DEPS-SECURITY'
            and 'dependency_audit' not in item.get('bindings',{})
            for project in group['projects'] for item in project['resource_envelopes']
        ):
            if profile['scope']!='project':
                raise ValueError('Production JSON mitigation requires a dedicated project worker')
            worker['environment']['DLT_USE_JSON']='simplejson'
        if service!='worker':
            worker['extends']={'file':'compose.production.base.yaml' if selected['id']=='prd' else 'compose.airflow.yaml','service':'worker'}
            for kind,path in [('bundles','dag_bundles'),('logs','logs'),('lineage-events','lineage-events')]:
                name=kind+'-'+service
                if name in model['volumes']:raise ValueError('Conflicting worker storage')
                part['volumes'][name]={}
                worker['volumes'].append({'type':'volume','source':name,'target':'/opt/airflow/'+path,'volume':{'nocopy':True}})
                volume_init.append({'type':'volume','source':name,'target':'/'+name,'volume':{'nocopy':True}})
        model['services'][service]=worker
        for key,value in part['volumes'].items():
            if key in model['volumes']:raise ValueError('Worker groups cannot share data volumes')
            model['volumes'][key]=value
        if 'volume-init' in part['services']:
            volume_init.extend(part['services']['volume-init']['volumes'])
            group_init_commands.extend(part['services']['volume-init']['command'])
    if volume_init:
        targets=[v['target'] for v in volume_init]
        # Paths originate from fixed validated roots or generated service names.
        unique={m['target']:m for m in volume_init}
        commands=['mkdir -p '+p for p in targets if p.startswith('/opt/airflow/')]
        commands.extend([f'chown {runtime_uid()}:0 /data /logs /bundles /lineage-events '+' '.join(unique),
                         'chmod 0770 /data /logs /bundles /lineage-events '+' '.join(unique)])
        # Retain validated per-group initialization after the common defaults:
        # private directories must finish at 0700, not be widened back to 0770.
        commands.extend(group_init_commands)
        model['services']['volume-init']={'volumes':list(unique.values()),'command':[' && '.join(commands)]}
    return copy.deepcopy(model)
