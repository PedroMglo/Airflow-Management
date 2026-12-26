"""Reconcile reviewed GitOps manifests using native Git, Docker and Airflow APIs.

One deployment command, not a scheduler or execution framework. Incompatible
execution profiles drain first; compatible code-only bundles retain active runs. Project dependencies are inherited from an audited immutable image.
"""
import argparse
import fcntl
import hashlib
import json
import os
import shutil
import subprocess
import tempfile
import time
from datetime import UTC, datetime
from functools import partial
from pathlib import Path

from airflow_api import active_runs, client, list_dags
from approval_registry import approved_decision
from dbt_profiles import DbtPostgresMetadataNotProvisioned
from deployment_snapshot import capture, live_services
from deployments import load_manifests, project_binding
from generate_release import ExecutionProfileNotProvisioned, generate, write_artifacts
from platform_environment import compose_project, environment, runtime_uid, state_root
from project_maintenance import maintenance_path
from provision_connections import atomic_json
from reconcile_resources import current_states, reconcile
from reconcile_workflow import (
    PendingAdministrativeCI,
    SourcePreparationError,
    StaleAdministrativeSnapshot,
    prepare_source,
    refresh_bundle_ui,
    reviewed_main,
    scan_bundle,
)
from resource_requests import (
    ROOT,
    authority,
    envelope,
    fetch_request,
    gh,
    git_file,
    issue_inventory,
    source,
)
from runtime_parameters import normalized_parameters
from runtime_policy import checked_runtime, control_runtime

from infrastructure.airflow.resource_gate import read_maintenance
from validation import evidence
from validation.dags.parse import parse
from validation.governance import volume_registration
from validation.project import check_project
from validation.standard import check_repository, git_repository_siblings


def command(*args):
    return subprocess.check_output(list(args),text=True,stderr=subprocess.PIPE).strip()


def inputs_digest(index):
    # Approval records affect grants, not executable image contents. Inserting a
    # data-only approval must not rebuild/restart the Airflow platform.
    files=command('git','-C',str(ROOT),'ls-tree','-r','HEAD','--','Dockerfile','.dockerignore','.gitleaks.toml',
        'scripts','compose.yaml','compose.airflow.yaml','compose.production.yaml','compose.production.base.yaml','infrastructure/airflow','infrastructure/lineage',
        'validation','contracts','templates/project','policies','config','runtime').splitlines()
    files=[f for f in files if '\tpolicies/approvals/' not in f]
    return hashlib.sha256(json.dumps({'files':files,'projects':index},sort_keys=True).encode()).hexdigest()


def deployment_run():
    return os.environ.get('GITHUB_RUN_ID') or os.environ.get('AIRFLOW_MANAGEMENT_EXECUTION_ID')


def previous_manifest(project):
    return {'contract_version':1,'project_id':project['id'],'repository':project['repository_slug'],
        'branch':project['branch'],'commit_sha':project['commit'],'bundle_path':project['subdir'],
        'environment':project['environment'],'enabled':project['enabled']}


def resource_readiness(project, legacy, policy):
    pending=[]
    available=[]
    development = project['environment'] == 'development'
    for declaration in project['resource_envelopes']:
        value=fetch_request(project,declaration['commit'],declaration['path'])
        item=envelope(project,declaration['commit'],declaration['path'],value)
        if item['request_sha256']!=declaration['request_sha256']:
            raise ValueError('Immutable resource binding changed')
        grant=approved_decision(item)
        if (not grant and item['kind']=='security_exception' and project['environment']=='conformance'
                and legacy.get(item['request_sha256'],{}).get('migration_only')):
            grant=legacy[item['request_sha256']]
        if not grant or grant['decision']!='approve':
            pending.append(item['kind']+':'+item['id'])
            continue
        if item['kind']=='connection':
            from resource_connection import credential_inputs_ready
            if not credential_inputs_ready(item):
                pending.append('credentials:'+item['id'])
                continue
        if development:
            if item['kind'] == 'access':
                access = item['request']['access']
                if access['type'] == 'volume' and not volume_registration(policy, project['id'], access):
                    pending.append('access:' + item['id'])
                    continue
            bindings=item.get('bindings',{})
            route=bindings.get('https_proxy') or bindings.get('private_endpoint')
            if route:
                name=route['worker_network']
                try:
                    attached=command('docker','network','inspect','--format','{{.Name}}',name)==name
                except subprocess.CalledProcessError:
                    attached=False
                if not attached:
                    pending.append(item['kind']+':'+item['id'])
                    continue
        available.append(item['request_sha256'])
    return pending, sorted(available)


def prepare(output, *, receipt=None):
    """Validate desired projects independently; retain an approved effective version on pending."""
    from deployment_requests import verify_promotion
    from promotion_checks import missing_dev_checks, observe_dev_proofs
    preparation_started_at=time.time()
    output=Path(output);sources={};snapshots={};requests={};effective=[];deferred={};images={}
    if receipt is None:
        current=state_root(root=ROOT)/'deployments/current.json'
        receipt=json.loads(current.read_text()) if current.exists() else {}
    if receipt and receipt.get('status')!='PASS':raise ValueError('Previous release requires recovery')
    previous={p['id']:p for p in receipt.get('projects',[])}
    legacy=json.loads((ROOT/'policies/legacy-approvals.json').read_text())['approvals']
    audits=json.loads((ROOT/'policies/runtime-images.json').read_text())['images']
    config=authority()
    manifests=load_manifests()
    if any(p['enabled'] and p['id'] not in {m['project_id'] for m in manifests} for p in previous.values()):
        raise ValueError('Disable a permanent manifest and drain before removing its registration')
    for manifest in manifests:
        pid=manifest['project_id'];p=project_binding(manifest);number=None;pending=[];request=None;runtime=None
        promotion_missing = []
        development = p['environment'] == 'development'
        if not p['enabled']:
            effective.append(p);continue
        stage='PRE-01'
        try:
            number=verify_promotion(manifest)
            if number:
                request={'manifest':manifest,'issue':number,'components':None,
                         'proofs':{'manifest':'deployment.schema.json','approval':'protected PR'}}
            snapshots[pid]=prepare_source(p)
            sources[pid]=str(snapshots[pid].parent/'repository.git')
            if request:
                request['proofs']['origin'] = 'registration + Git'
            stage='PRE-03'
            layout={'index_only':True} if development else {}
            p=generate({pid:sources[pid]},output/'candidates'/pid,manifests=[manifest],**layout)['projects'][0]
            os.environ['RESOURCE_SOURCE_REPOSITORY']=sources[pid]
            components=p['components']
            repository_ready=True
            if p['environment']!='conformance':
                try:
                    check_repository(lambda path,p=p:git_file(p,p['commit'],path.as_posix()),components)
                except (ValueError,OSError,TypeError,subprocess.CalledProcessError):
                    if not development:raise
                    repository_ready=False
            siblings=git_repository_siblings(partial(source,p),p['commit'])
            results=check_project(snapshots[pid],p,siblings=siblings)
            failures=[r for r in results if r['status']=='FAIL']
            if failures:raise ValueError('Project compliance failed')
            if number:
                proofs,_=evidence.static_checks(results,repository=repository_ready)
                proofs.update(origin='registration + Git',manifest='deployment.schema.json',snapshot='Git blobs',approval='protected PR')
                request={'manifest':manifest,'issue':number,'components':components,'proofs':proofs}
            stage='PRE-05'
            runtime=checked_runtime(p,config,audits)
            if request:request['proofs'].update(runtime='checked_runtime',audit='runtime-images.json')
            stage='PRE-11'
            pending,available=resource_readiness(p,legacy,config)
            if development:
                # The full set stays in the catalog for DAG admission. Only
                # approved and ready inputs can change a running worker.
                p['deployment_resource_hashes']=available
            if pending and not development:
                state='PENDING_CREDENTIALS' if all(v.startswith('credentials:') for v in pending) else 'PENDING_APPROVAL'
                deferred[pid]={'status':state,'check':stage,'resources':pending,'issue':number}
            elif request and p['environment'] == 'production':
                # Defer this candidate before worker staging. The PRE gate
                # will observe DEV again for the projects selected for rollout.
                observations = observe_dev_proofs(p, runtime)
                promotion_missing = missing_dev_checks(components, observations)
                if promotion_missing:
                    request['proofs'].update(observations)
                    deferred[pid] = {
                        'status': 'NOT_VERIFIED', 'check': promotion_missing[0],
                        'promotion_checks': promotion_missing, 'resources': [], 'issue': number,
                    }
            if pid not in deferred:
                effective.append(p);images[pid]=runtime
                if request:requests[pid]=request
                continue
        except StaleAdministrativeSnapshot:
            raise  # A newer administrative decision is not a rejected consumer.
        except (ValueError,OSError,KeyError,TypeError,subprocess.SubprocessError) as error:
            deferred[pid]={'status':'NOT_VERIFIED','check':stage,'resources':pending,'issue':number}
            if isinstance(error, DbtPostgresMetadataNotProvisioned):
                deferred[pid]['reason'] = error.code
            elif isinstance(error,(SourcePreparationError,ExecutionProfileNotProvisioned)):
                deferred[pid]['reason']=str(error)
        # Reuse the already observed code version; never install the rejected/pending one.
        if request:
            from deployment_requests import publish_report, summary
            observed=deferred[pid]
            matrix=evidence.report(manifest,request['components'],request['proofs'],
                revision=command('git','-C',str(ROOT),'rev-parse','HEAD'),run=deployment_run(),
                runtime=runtime,fingerprint=manifest,
                failures=() if pending or promotion_missing else {stage},pending={'PRE-11','PRE-12'} if pending else ())
            summary(matrix)
            if os.environ.get('GITHUB_ACTIONS')=='true':
                publish_report(authority()['repository'],number,matrix,rollout=observed)
        old=previous.get(pid)
        if old and old['enabled']:
            if old['repository_slug']!=p['repository_slug'] or old['environment']!=p['environment']:
                raise ValueError('Cannot redirect an effective source or environment')
            snapshots[pid]=prepare_source(old)
            sources[pid]=str(snapshots[pid].parent/'repository.git')
            options={'index_only':True} if development else {}
            prior=generate({pid:sources[pid]},output/'retained'/pid,manifests=[previous_manifest(old)],**options)['projects'][0]
            if development:
                os.environ['RESOURCE_SOURCE_REPOSITORY']=sources[pid]
                _,prior['deployment_resource_hashes']=resource_readiness(prior,legacy,config)
            images[pid]=checked_runtime(prior,config,audits)
            effective.append(prior)
        else:
            effective.append(p|{'enabled':False})
    index=write_artifacts(effective,sources,output)
    profiles={}
    for p in effective:
        if not p['enabled']:continue
        profile=config['execution_profiles'][config['project_profiles'][p['id']]]
        service=profile['service'];runtime=images[p['id']]
        if service in profiles and profiles[service]!=runtime:
            raise ValueError('Incompatible images require separate native worker profiles')
        profiles[service]=runtime
    # Worker upgrades do not choose a control runtime. An explicit central
    # upgrade must nevertheless supersede the previous receipt in GitOps.
    base,core=control_runtime(config,receipt,audits,production=environment()['id']=='prd')
    if any(audits[image]['locks'].get('/tmp/airflow.lock')!=core for image in profiles.values()):
        raise ValueError('Execution profiles require the same approved Airflow/provider lock')
    return {'index':index,'requests':requests,'snapshots':{k:str(v) for k,v in snapshots.items()},
        'runtime_image':base,'worker_runtimes':profiles,'pending':[], 'deferred_projects':deferred,
        'fingerprint':inputs_digest(index),'preparation_started_at':preparation_started_at}


def build(plan,output):
    output=Path(output)
    base=plan['runtime_image']
    uid = runtime_uid()
    image_key=hashlib.sha256(json.dumps([inputs_digest(None),base,uid],sort_keys=True).encode()).hexdigest()
    cached=state_root(root=ROOT)/'deployments/prepared'/(image_key+'.json')
    if cached.exists():
        value=json.loads(cached.read_text())
        if value['runtime_image']==base:
            found=subprocess.run(['docker','image','inspect',value['image']],capture_output=True,check=False)
            if found.returncode==0:return value['image']
    alias='airflow-management:approved-runtime-'+base.split(':')[1][:16]
    command('docker','image','tag',base,alias)
    if command('docker','image','inspect',alias,'--format','{{.Id}}')!=base:
        raise ValueError('Dependency image alias differs from the audited immutable image')
    dependency_context=Path(next(iter(plan['snapshots'].values())))/'airflow' if plan['snapshots'] else ROOT/'runtime'
    subprocess.run(['docker','build','--pull=false','--network=none','--target','platform',
        '--build-arg','PLATFORM_RUNTIME_IMAGE='+alias,
        '--build-arg',f'AIRFLOW_RUNTIME_UID={uid}',
        '--build-context','manager_configuration='+str(output),
        '--build-context','project_dependencies='+str(dependency_context),
        '--iidfile',str(output/'image.id'),str(ROOT)],check=True)
    image=command('docker','image','inspect',(output/'image.id').read_text().strip(),'--format','{{.Id}}')
    def layers(ref):return json.loads(command('docker','image','inspect',ref))[0]['RootFS']['Layers']
    expected=layers(base)
    if layers(image)[:len(expected)]!=expected:raise ValueError('Built image does not inherit the approved runtime')
    atomic_json(cached,{'image':image,'runtime_image':base,'image_fingerprint':image_key})
    return image


def runtime_signature(project):
    """Code promotion may overlap runs only when their actual resource/runtime inputs agree."""
    fields=('runtime_id','runtime','dlt_runtime','requirements_lock_sha256','allowed_connections','allowed_pools',
            'dlt_state_dir','artifact_dir','execution_queue','dbt_connection_id','dbt_schema','dbt_password_env')
    result={key:project.get(key) for key in fields}
    parameters=normalized_parameters(project.get('runtime_parameters',{}))
    if parameters:result['runtime_parameters']=json.dumps(parameters,sort_keys=True,separators=(',',':'))
    result['resources']=sorted((r['kind'],r['id'],r['request_sha256']) for r in project.get('resource_requirements',[]))
    return result


def rollout_scope(plan,receipt,image,previous_model=None):
    """A different dependency/mount/limit drains its native trust group, not every project."""
    previous={p['id']:p for p in receipt.get('projects',[])}
    config=authority();projects=plan['index']['projects']
    changed={p['id'] for p in projects if (p['id'] not in plan.get('deferred_projects',{}) or developer_rollout(p)) and (
        p!=previous.get(p['id']) or runtime_signature(p)!=runtime_signature(previous.get(p['id'],{})))}
    project_services = {
        p['id']: config['execution_profiles'][config['project_profiles'][p['id']]]['service']
        for p in projects
        if p['enabled'] or previous.get(p['id'], {}).get('enabled')
    }
    groups = {project_services[pid] for pid in changed & project_services.keys()}
    hard=set()
    model=json.loads((Path(plan['output'])/'workloads.json').read_text()) if plan.get('output') else None
    for p in projects:
        if p['id'] not in changed or p['id'] not in project_services:continue
        service = project_services[p['id']]
        if runtime_signature(p)!=runtime_signature(previous.get(p['id'],{})):
            hard.add(service)
        if model is not None and (previous_model or {}).get('services',{}).get(service)!=model['services'].get(service):
            hard.add(service)
    def bundles(values):
        return sorted((p['id'],p.get('repository'),p.get('subdir'),p.get('git_conn_id')) for p in values if p['enabled'])
    control_reload=bundles(projects)!=bundles(receipt.get('projects',[]))
    platform_change=receipt.get('image')!=image or control_reload
    if platform_change:
        groups = {project_services[p['id']] for p in projects if p['enabled']}
    drain = None if platform_change else [p['id'] for p in projects if project_services.get(p['id']) in hard]
    desired=set(plan.get('worker_images',groups))
    retired={name for name in (previous_model or {}).get('services',{}) if name.startswith('worker') and name not in desired}
    if model is not None:groups=desired & set(model.get('services',{})) if platform_change else groups & desired
    return {'changed_projects':sorted(changed),'worker_services':sorted(groups),'retire_worker_services':sorted(retired),
            'drain_projects':drain,'platform_change':platform_change,'control_reload':control_reload}

def build_release(plan,output):
    """One native image per approved dependency base, shared only when compatible."""
    output=Path(output)
    primary=build(plan,output)
    built={plan['runtime_image']:primary}
    workers={}
    for service,base in plan.get('worker_runtimes',{}).items():
        if base not in built:
            child=output/'images'/service
            child.mkdir(parents=True,exist_ok=True)
            shutil.copy2(output/'project-index.json',child/'project-index.json')
            built[base]=build(plan|{'runtime_image':base},child)
        workers[service]=built[base]
    if not workers:workers={'worker':primary}
    plan['worker_images']=workers
    model=json.loads((output/'workloads.json').read_text())
    for service,image in workers.items():model['services'][service]['image']=image
    atomic_json(output/'workloads.json',model)
    return primary


def project_image(plan,project,primary):
    if not plan.get('worker_images'):return primary
    config=authority();profile=config['execution_profiles'][config['project_profiles'][project['id']]]
    return plan['worker_images'][profile['service']]


def project_runtime(plan,project):
    if not plan.get('worker_runtimes'):return plan['runtime_image']
    config=authority();profile=config['execution_profiles'][config['project_profiles'][project['id']]]
    return plan['worker_runtimes'][profile['service']]


def validate_candidate(plan,image,output,*,revision=None):
    def reject(check,reason,project=None):
        # Record only fixed check IDs. Consumer logs, exceptions and paths
        # stay out of public comments, summaries and the validation cache.
        from deployment_requests import publish_report, summary
        matrices={}
        for name,request in plan.get('requests',{}).items():
            if not revision or (project is not None and project['id']!=name):
                continue
            matrix=evidence.report(request['manifest'],request['components'],request['proofs'],
                revision=revision,run=deployment_run(),runtime=project_runtime(plan,{'id':name}),
                fingerprint=[plan['fingerprint'],image],failures={check})
            matrices[name]=matrix
            summary(matrix)
        atomic_json(Path(output)/'validation.json',{'status':'FAIL','check':check,'image':image,
            'fingerprint':plan['fingerprint'],'deployment_checks':matrices})
        if os.environ.get('GITHUB_ACTIONS')=='true':
            for name,matrix in matrices.items():
                issue=plan['requests'][name].get('issue')
                if issue:
                    publish_report(authority()['repository'],issue,matrix)
        raise ValueError(check+' '+reason)


    cached=state_root(root=ROOT)/'deployments/validated'/(plan['fingerprint']+'.json')
    digest=hashlib.sha256(json.dumps(plan['index'],sort_keys=True).encode()).hexdigest()
    if cached.exists():
        value=json.loads(cached.read_text())
        expected={p['id'] for p in plan['index']['projects'] if p['enabled']}
        rows=value.get('projects',[])
        if (value.get('preflight')==digest and value.get('status')=='PASS' and value.get('image')==image
                and value.get('fingerprint')==plan['fingerprint'] and isinstance(rows,list)
                and len(rows)==len(expected) and all(isinstance(r,dict) for r in rows)
                and {r.get('project_id') for r in rows}==expected
                and all(r.get('preflight')==digest and r.get('dag_ids') for r in rows)):
            atomic_json(Path(output)/'validation.json',value)
            return value['projects']
    from validation.dags.parse import UNIT, isolated
    check=isolated(None,image,'python /opt/airflow/management/validate_bundle.py --preflight',approved=Path(output)/'project-index.json')
    receipts=[line for line in check.stdout.splitlines() if line.startswith('CANDIDATE_PREFLIGHT ')]
    if check.returncode or receipts!=['CANDIDATE_PREFLIGHT '+digest]:
        stages=[v for v in check.stdout.splitlines() if v.startswith('CANDIDATE_STAGE ')]
        if check.returncode and stages==['CANDIDATE_STAGE PRE-07']:
            reject('PRE-07','candidate Airflow policies unavailable')
        reject('PRE-05','candidate index or SDK provider check failed')
    ids=set();reports=[]
    validator_inputs=inputs_digest(None)
    for p in plan['index']['projects']:
        if not p['enabled']:continue
        snapshot=Path(plan['snapshots'][p['id']])
        execution_image=project_image(plan,p,image)
        validation_key=hashlib.sha256(json.dumps([p,execution_image,validator_inputs],sort_keys=True).encode()).hexdigest()
        project_cache=cached.parent/('project-'+validation_key+'.json')
        if project_cache.exists():
            row=json.loads(project_cache.read_text())
            if row.get('validation_key')==validation_key and row.get('project_id')==p['id'] and row.get('dag_ids'):
                if any(d in ids or not d.startswith(p['id']+'.') for d in row['dag_ids']):reject('PRE-07','duplicate DAG ID across bundles',p)
                ids.update(row['dag_ids']);reports.append(row|{'preflight':digest});continue
        if not scan_bundle(snapshot):
            reject('PRE-06','bundle secret scan failed',p)
        report=parse(snapshot,execution_image,approved=Path(output)/'project-index.json')
        if report['status']!='PASS' or not report.get('dags'):
            reject('PRE-07','isolated DAG parsing failed',p)
        if p['environment']=='production':
            dag_ids={dag['dag_id'] for dag in report['dags']}
            if any(
                not dag_ids<=set(item['request']['request']['required_by'])
                for item in p['resource_envelopes'] if item['kind']=='security_exception'
            ):
                reject('PRE-06','production exception does not cover every DAG in the bundle',p)
        for dag in report['dags']:
            if dag['dag_id'] in ids:reject('PRE-07','duplicate DAG ID across bundles',p)
            if not dag['dag_id'].startswith(p['id']+'.'):
                reject('PRE-07','DAG belongs to another bundle',p)
            ids.add(dag['dag_id'])
        row={'project_id':p['id'],'preflight':digest,'dag_ids':[d['dag_id'] for d in report['dags']]}
        if report.get('phase_seconds'):row['dag_parse_seconds']=report['phase_seconds']
        if p['environment']!='conformance' and any((snapshot/'airflow/tests/unit').rglob('test*.py')):
            try:
                unit_failed=isolated(snapshot,execution_image,UNIT,approved=Path(output)/'project-index.json').returncode
            except (OSError,subprocess.SubprocessError):
                if p['environment']!='development':raise
                unit_failed=True
            if unit_failed:
                if p['environment']!='development':
                    reject('PRE-10','consumer unit tests failed or no runnable tests found',p)
                row.setdefault('advisory_failures',[]).append('PRE-10')
            else:
                row['unit']='isolated unittest'
        reports.append(row)
        if 'dbt' in p['components']:
            from validation.dbt_parse import parse as parse_dbt
            try:
                parse_dbt(snapshot,p,execution_image)
            except (OSError,ValueError,subprocess.SubprocessError):
                if p['environment']!='development':
                    reject('PRE-09','isolated dbt parse failed',p)
                row.setdefault('advisory_failures',[]).append('PRE-09')
        atomic_json(project_cache,row|{'validation_key':validation_key})
    result={'status':'PASS','preflight':digest,'projects':reports,'image':image,'fingerprint':plan['fingerprint']}
    atomic_json(Path(output)/'validation.json',result);atomic_json(cached,result)
    return reports


def publish_runtime_configuration(projects,previous):
    """Publish only source descriptors and native runtime Variables, never passwords."""
    from platform_environment import worker_backend
    from source_access import source_connection
    from workload import groups, variables
    state=state_root(root=ROOT)
    sources={p['git_conn_id']:source_connection(p) for p in projects if p['enabled']}
    layouts=groups(projects,authority())
    destinations=[('api',state/'secrets/api-connections',sources,variables(projects)),
                  ('control',state/'secrets/native-connections',sources,variables(projects)),
                  ('source',state/'secrets',sources,variables(projects))]
    for service,group in layouts.items():
        if service=='worker':continue  # Existing shared backend is also used by the control plane.
        ids={p['git_conn_id'] for p in group['projects']}
        destinations.append((service,worker_backend(group['projects'][0]['id'],authority(),root=ROOT),
                            {k:v for k,v in sources.items() if k in ids},variables(group['projects'])))
    previous=Path(previous)/'native-configuration'
    for name,folder,connections,runtime_variables in destinations:
        folder.mkdir(mode=0o700,parents=True,exist_ok=True)
        for filename,updates in [('connections.json',connections),('variables.json',runtime_variables)]:
            target=folder/filename
            if target.is_symlink():raise ValueError('Refuse linked native backend file')
            original=json.loads(target.read_text()) if target.exists() else {}
            for identity,value in connections.items() if filename=='connections.json' else []:
                if identity in original and original[identity]!=value:
                    raise ValueError('Existing Git source identity differs from authorized registration')
            # API fallback may serve public metastore metadata, never a worker's
            # data credentials. Git descriptors contain paths, not key material.
            final=updates if name=='api' else original|updates
            if final==original and target.exists():continue
            backup=previous/name/filename
            if backup.exists():raise ValueError('Preserve the previous native configuration snapshot')
            atomic_json(backup,{'path':str(target),'present':target.exists(),'value':original})
            atomic_json(target,final)


def restore_runtime_configuration(previous):
    """Restore only existing source/runtime files; do not delete new resources."""
    folder=Path(previous)/'native-configuration'
    if not folder.exists():return
    base=(state_root(root=ROOT)/'secrets').resolve()
    for backup in folder.rglob('*.json'):
        value=json.loads(backup.read_text());target=Path(value['path'])
        if not target.resolve().is_relative_to(base) or target.name not in {'connections.json','variables.json'}:
            raise ValueError('Invalid native configuration rollback path')
        if value['present']:atomic_json(target,value['value'])


def publish_directory(source, destination):
    """Publish generated config atomically; active tasks never read a partial file."""
    source=Path(source);destination=Path(destination)
    for path in source.rglob('*'):
        target=destination/path.relative_to(source)
        if path.is_symlink() or target.is_symlink():raise ValueError('Linked generated configuration')
        if path.is_dir():target.mkdir(parents=True,exist_ok=True);continue
        target.parent.mkdir(parents=True,exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=target.parent,delete=False) as handle:
            temporary=Path(handle.name)
        shutil.copy2(path,temporary)
        temporary.replace(target)


def restore_admission(previous):
    from reconcile_resources import CATALOG
    path=Path(previous)/'admission.json'
    if not path.exists():return
    states=current_states()
    states['projects']=json.loads(path.read_text()).get('projects',{})
    atomic_json(CATALOG,states)


def restore_generated_configuration(previous):
    """Restore only generated configuration; never erase state, logs or bundle versions."""
    previous=Path(previous);destination=state_root(root=ROOT)/'generated'
    for name in ('airflow.cfg','project-index.json','workloads.json','openlineage.yml'):
        if (previous/name).exists():shutil.copy2(previous/name,destination/name)
    for name in ('runtime-config','dbt-profiles'):
        if (previous/name).exists():shutil.copytree(previous/name,destination/name,dirs_exist_ok=True)


def compose(env,*args,model=None):
    base='compose.production.base.yaml' if environment()['id']=='prd' else 'compose.airflow.yaml'
    options=['-f',str(model)] if model else ['-f',str(ROOT/base),'-f',str(env.parent/'workloads.json')]
    subprocess.run(['docker','compose','--project-directory',str(ROOT),'--env-file',str(env),
        *options,*args],check=True,env={
            **os.environ,
            'AIRFLOW_RUNTIME_UID': str(runtime_uid()),
            'AIRFLOW_STATE_DIR': str(state_root(root=ROOT).resolve()),
        })


CONTROL_SERVICES = ('api', 'scheduler', 'dag-processor', 'triggerer')
CONTROL_STARTUP_SECONDS = 540


def wait_for_service_health(services, deadline):
    while True:
        try:
            live_services(expected_services=services)
            return
        except RuntimeError as error:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise RuntimeError('Airflow services did not become healthy: '+', '.join(services)) from error
            time.sleep(min(5, remaining))


def start_healthy_services(env, services, *, model=None, restart=False):
    """Wait for the API before starting its dependants, including on rollback."""
    deadline = time.monotonic() + CONTROL_STARTUP_SECONDS
    groups = [('api',), tuple(name for name in services if name != 'api')] if 'api' in services else [services]
    for group in filter(None, groups):
        if restart:
            compose(env, 'restart', *group, model=model)
        else:
            compose(env, 'up', '-d', '--no-deps', *group, model=model)
        # Compose --wait may exit while an unhealthy check is still recovering.
        # Require the live containers to be healthy before proceeding.
        wait_for_service_health(group, deadline)


def restore_pauses(values):
    api=client()
    for dag_id,paused in values.items():
        if not paused:
            api('/api/v2/dags/'+dag_id,{'is_paused':False},'PATCH')


def verify_resources(project, states, identity=None, *, allow_pending=False):
    gaps=[]
    for request in project['resource_requirements']:
        key = ':'.join((project['id'], request['kind'], request['id']))
        actual = states['resources'].get(key, {})
        if (actual.get('status') != 'VERIFIED' or actual.get('request_sha256') != request['request_sha256']
                or actual.get('project_id') != project['id']
                or actual.get('environment','conformance') != project['environment']):
            problem='Unverified deployment resource'
        elif any(actual.get(field) and datetime.fromisoformat(actual[field]) <= datetime.now(UTC)
                 for field in ('expires_at','verified_until')):
            problem='Expired deployment resource'
        elif identity and any(not identity[k] or actual.get(k) != identity[k]
                              for k in ('worker_boot_id','network_namespace')):
            problem='Stale worker authorization'
        else:
            continue
        if not allow_pending:raise RuntimeError(problem+': '+key)
        gaps.append(key)
    return gaps


def developer_rollout(project):
    return project.get('environment')=='development' and 'deployment_resource_hashes' in project


def refresh_control_endpoints(plan):
    """Native container replacement can change an approved service's IP address."""
    from reconcile_resources import CATALOG
    from resource_provisioning import reconcile_network
    states=current_states()
    for project in plan['index']['projects']:
        if not project['enabled'] or developer_rollout(project):continue
        verify_resources(project,states)
        network=reconcile_network(project['id'],project['resource_envelopes'])
        # This updates an existing endpoint proof, never grants or resource status.
        verify_resources(project,states,network)
        for request in project['resource_requirements']:
            key=':'.join((project['id'],request['kind'],request['id']))
            if 'network' in states['resources'][key]:states['resources'][key]['network']=network
    atomic_json(CATALOG,states)


def verify_live(image,output,projects,*,worker_images=None,selected=None,development_recovery=False):
    from resource_provisioning import inspect_worker, worker_identity
    services=live_services();workers=worker_images or {'worker':image}
    for service,obj in services.items():
        expected_image=workers.get(service,image)
        if obj['Image']!=expected_image:raise RuntimeError('Airflow image drift')
        group=service if service.startswith('worker') else 'control'
        cfg=output/'runtime-config'/group/'airflow.cfg'
        if not cfg.is_file():cfg=output/'airflow.cfg'
        target='/opt/airflow/runtime-config/airflow.cfg' if (output/'runtime-config'/group/'airflow.cfg').is_file() else '/opt/airflow/airflow.cfg'
        actual=command('docker','exec',obj['Id'],'sha256sum',target).split()[0]
        if actual!=hashlib.sha256(cfg.read_bytes()).hexdigest():raise RuntimeError('Effective Airflow configuration drift')
    states=current_states()
    for project in projects:
        if not project['enabled'] or (selected is not None and project['id'] not in selected):continue
        _,worker=inspect_worker(project['id']);identity=worker_identity(worker['Id'])
        verify_resources(project,states,identity,allow_pending=developer_rollout(project) or (
            development_recovery and project['environment']=='development'))
        if worker_identity(worker['Id'])!=identity:raise RuntimeError('Worker changed during verification')


def verify_inventory(api, expected, projects, *, paused=False, paused_projects=None, ready_projects=None):
    dags = list_dags(api)
    prefixes = tuple(p['id']+'.' for p in projects)
    enabled=tuple(p['id']+'.' for p in projects if p['enabled'])
    actual = {k:v for k,v in dags.items() if k.startswith(enabled)}
    disabled={k:v for k,v in dags.items() if k.startswith(prefixes) and not k.startswith(enabled)}
    if any(v.get('is_paused') is not True for v in disabled.values()):
        raise RuntimeError('Disabled project retains an unpaused DAG')
    if ready_projects is not None:
        pending={'connections:pending','runtimes:pending','resources:pending','access:pending','security:pending','deployment:disabled'}
        for name,dag in actual.items():
            if any(name.startswith(pid+'.') for pid in ready_projects):
                tags={tag if isinstance(tag,str) else tag.get('name') for tag in dag.get('tags',[])}
                if tags & pending:raise RuntimeError('Approved DAG still exposes pending admission')
    if (set(actual) != set(expected) or api('/api/v2/importErrors?limit=1')['total_entries']
        or any(actual[k].get('bundle_version') != sha or actual[k].get('has_import_errors')
               or actual[k].get('is_stale') or (paused and (paused_projects is None or any(k.startswith(pid+'.') for pid in paused_projects)) and actual[k].get('is_paused') is not True)
               for k, sha in expected.items())):
        raise RuntimeError('DAG inventory, admission or import drift')
    return dags


def matches_receipt(receipt, plan, api, output):
    if receipt.get('status') != 'PASS' or receipt.get('fingerprint') != plan['fingerprint']:
        return False
    projects = plan['index']['projects']
    if receipt.get('runtime_image') != plan['runtime_image'] or receipt.get('projects') != projects:
        raise RuntimeError('Release receipt differs from the authorized plan')
    expected = receipt['observed_versions']
    for project in projects:
        selected = [v for k,v in expected.items() if k.startswith(project['id']+'.')]
        if bool(selected) != project['enabled'] or any(v != project['commit'] for v in selected):
            raise RuntimeError('Inconsistent release inventory')
    verify_inventory(api, expected, projects)
    verify_live(receipt['image'],output,projects,worker_images=receipt.get('worker_images'),selected=set(plan.get('requests',{})) or None)
    # A healthy retained bundle can regain an eligible request without changing
    # the release fingerprint. Obtain the missing PRE/POST evidence by applying
    # the reviewed plan again, with the live drift checks still enforced.
    checks = receipt.get('deployment_checks', {})
    states = current_states() if any(developer_rollout(p) for p in projects) else None
    for p in projects:
        if p['id'] not in plan.get('requests',{}):continue
        check=checks.get(p['id'],{})
        if check.get('status')=='PASS':continue
        if not developer_rollout(p) or not check:return False
        # A first admission with pending inputs lacks promotion evidence. If
        # reconciliation completed those inputs, run the checks on this SHA again.
        was_pending=any(row['id']=='PRE-11' and row['status']!='PASS' for row in check['checks'])
        if was_pending and not verify_resources(p,states,allow_pending=True):return False
    return True


def rollout_checks(plan, validation, revision, output, *, observed=None, api=None, image=None):
    """No externally supplied attestation can complete a missing check."""
    from deployment_requests import publish_report, summary
    matrices = {}
    post = observed is not None
    digest=hashlib.sha256(json.dumps(plan['index'],sort_keys=True).encode()).hexdigest()
    for project in plan['index']['projects']:
        if not project['enabled'] or project['environment']=='conformance' or project['id'] not in plan.get('requests',{}):
            continue
        name = project['id']
        request = plan['requests'][name]
        proofs = request['proofs'].copy()
        if project['environment']=='production':
            recorded=plan.setdefault('promotion_observations',{})
            if name not in recorded:
                from promotion_checks import observe_dev_proofs
                recorded[name] = observe_dev_proofs(
                    project, project_runtime(plan, project),
                    preparation_started_at=plan.get('preparation_started_at'),
                )
            proofs.update(recorded[name])
        failed = set()
        if not image:
            proofs.pop('approval',None)
        rows=[row for row in validation if row['project_id']==name]
        parsed = [row['dag_ids'] for row in rows]
        if len(parsed)==1 and parsed[0]:
            proofs.update(parse='validation.json',secrets='gitleaks',isolation='isolated parse')
            if image and rows[0].get('preflight')==digest:
                proofs.update(providers='SDK hooks '+digest,policy='Airflow policies '+digest)
            if rows[0].get('unit')=='isolated unittest':
                proofs['unit']='validation.json'
            failed.update(rows[0].get('advisory_failures',[]))
            if 'dbt' in request['components'] and 'PRE-09' not in failed:
                proofs['dbt_parse']='dbt parse'
        else:
            failed.add('PRE-07')
        if not plan['pending']:
            proofs['grants']='approval registry'
        observation=plan.get('resource_observations',{}).get(name,{})
        if observation.get('status')=='VERIFIED' and observation.get('environment')==project['environment']:
            proofs.update(resources='resources.json',environment='scoped native worker controls')
        if (output/'previous/compose.json').is_file():
            proofs['rollback']='previous/compose.json'
        if api and not active_runs(api,plan.get('rollout_scope',{}).get('drain_projects')):
            proofs['drain']='Airflow API; compatible native bundles or drained affected profiles'
        if post:
            # Reached only after worker GitDagBundle readback and reconciliation.
            proofs.update(bundle='GitDagBundle',worker='validate_bundle',
                          health='compose --wait',effective_isolation='resources.json')
            if observation.get('status')=='VERIFIED' or project['environment']=='production':
                proofs['effective_resources']='verify_resources'
            if parsed and parsed[0] and all(observed.get(k)==project['commit'] for k in parsed[0]):
                proofs.update(observed='bundle_version',inventory='Airflow API')
            else:
                failed.add('POST-01')
            if api('/api/v2/importErrors?limit=1')['total_entries']==0:
                proofs['imports']='importErrors'
            else:
                failed.add('POST-03')
            # apply() has checked all service images, mounted files and pause intent.
            proofs.update(image='docker inspect',configuration='airflow.cfg SHA-256',admission='paused inventory')
            prior=json.loads((output/'previous/receipt.json').read_text())
            old_project=next((v for v in prior.get('projects',[]) if v['id']==name),None)
            old_model=json.loads((output/'previous/compose.json').read_text())
            prior_volumes={}
            for service in old_model.get('services',{}).values():
                for mount in service.get('volumes',[]):
                    if isinstance(mount,str):
                        source,target,*_=mount.split(':')
                        if source in old_model.get('volumes',{}):prior_volumes[target]=old_model['volumes'][source]['name']
            retained=all(observation.get('volumes',{}).get(target)==volume for target,volume in prior_volumes.items() if target in {project.get('dlt_state_dir'),project.get('artifact_dir')})
            if (not prior or prior.get('status')=='PASS') and (old_project is None or retained) and api('/api/v2/monitor/health')['scheduler']['status']=='healthy':
                proofs['continuity']='prior receipt + preserved volumes + healthy scheduler'
                if project['environment']=='production':proofs['smoke']='native health and non-destructive provider connectivity'
        matrix=evidence.report(request['manifest'],request['components'],proofs,revision=revision,
                      run=deployment_run(),runtime=project_runtime(plan,project),
                      fingerprint=[plan['fingerprint'],image],failures=failed,post=post)
        summary(matrix)
        matrices[name]=matrix
    if matrices:
        path=output/'validation.json'
        prior=json.loads(path.read_text())
        atomic_json(path,prior|{'deployment_checks':matrices})
        if any(m['environment']=='production' and (not m['pre_ready'] or (post and m['status']!='PASS'))
               for m in matrices.values()):
            if os.environ.get('GITHUB_ACTIONS')=='true':
                for name,matrix in matrices.items():
                    if plan['requests'][name].get('issue'):
                        publish_report(authority()['repository'], plan['requests'][name]['issue'],matrix)
            raise RuntimeError('Incomplete mandatory deployment checks. See validation.json')
    return matrices


def finish_publication(current, receipt, plan):
    """Retry reporting separately from the already committed release."""
    pending=receipt.get('publication_pending')
    if not pending:
        return
    from deployment_requests import pages, publish_report, retire_applied_predecessors
    repo=authority()['repository']
    checks=receipt['deployment_checks']
    requests=plan.get('requests',{})
    issues=pending['issues']
    if checks.keys()!=requests.keys() or checks.keys()!=issues.keys() or receipt['status']!='PASS':
        raise RuntimeError('Deployment evidence differs from the authorized requests')
    for name,matrix in checks.items():
        request=requests[name]
        manifest=request['manifest']
        expected={'project':name,'environment':manifest['environment'],'branch':manifest['branch'],
                  'sha':manifest['commit_sha'],'manager':receipt['manager_commit']}
        if (issues[name]!=request['issue']
                or (manifest['environment']=='production' and matrix.get('status')!='PASS')
                or any(matrix.get(k)!=v for k,v in expected.items())):
            raise RuntimeError('Deployment report has a different scope')
    development_pulls = None
    for name,matrix in checks.items():
        issue=requests[name]['issue']
        path=f'repos/{repo}/issues/{issue}'
        if matrix['status']!='PASS':
            publish_report(repo,issue,matrix,rollout={'status':'DEPLOYED_WITH_PENDING_CHECKS'})
            continue
        publish_report(repo,issue,matrix)
        if gh('GET',path)['state']!='closed':
            gh('PATCH',path,{'state':'closed','state_reason':'completed'})
        manifest = requests[name]['manifest']
        if manifest['environment'] == 'development':
            if development_pulls is None:
                development_pulls = pages(f'repos/{repo}/pulls?state=all&base=main')
            retire_applied_predecessors(repo, manifest, issue, pulls=development_pulls)
        else:
            retire_applied_predecessors(repo, manifest, issue)
    if checks:
        gh('POST',f"repos/{repo}/actions/workflows/issue-organization.yml/dispatches",{'ref':'main'})
    completed=receipt.copy()
    del completed['publication_pending']
    atomic_json(current,completed)


def stage_resources(plan,output,env,scope,revision):
    """Provision approved native workers before publishing any new executable DAG.

    New queues have no published DagRun and explicit admission remains false.
    Existing incompatible trust groups have already drained. No consumer code runs.
    """
    from reconcile_resources import CATALOG
    from resource_provisioning import inspect_worker, worker_identity
    from source_access import publish_runtime_mirror
    state=state_root(root=ROOT);generated=state/'generated'
    previous=output/'previous'
    for project in plan['index']['projects']:
        if project['enabled'] and 'source_app' in project:
            publish_runtime_mirror(project, plan['snapshots'][project['id']])
    for name in ('runtime-config','dbt-profiles'):
        folder=generated/name
        if folder.exists() and not (previous/name).exists():shutil.copytree(folder,previous/name)
    for name in ('project-index.json','openlineage.yml','workloads.json'):
        path=generated/name
        if path.exists() and not (previous/name).exists():shutil.copy2(path,previous/name)
    # Only worker files are staged. The running DAG processor keeps its prior
    # control configuration until every PRE gate has passed.
    for folder in (output/'runtime-config').iterdir():
        if folder.is_dir() and folder.name!='control':
                publish_directory(folder,generated/'runtime-config'/folder.name)
    if (output/'dbt-profiles').exists():publish_directory(output/'dbt-profiles',generated/'dbt-profiles')
    shutil.copy2(output/'openlineage.yml',generated/'openlineage.yml')
    publish_runtime_configuration(plan['index']['projects'],previous)
    states=current_states()
    old={p['id']:p for p in json.loads((previous/'receipt.json').read_text()).get('projects',[])}
    for p in plan['index']['projects']:
        if p['id'] not in old or not p['enabled']:
            states.setdefault('projects',{})[p['id']]={'enabled':False,'manager_commit':revision}
    atomic_json(CATALOG,states)
    model=json.loads((output/'workloads.json').read_text())
    if scope['worker_services']:
        if 'volume-init' in model.get('services',{}):
            compose(env,'run','--rm','--no-deps','volume-init')
        compose(env,'up','-d','--no-deps','--wait','--wait-timeout','180',*scope['worker_services'])
    observations={}
    issue_snapshot = None
    for p in plan['index']['projects']:
        if not p['enabled']:continue
        os.environ['RESOURCE_SOURCE_REPOSITORY']=str(Path(plan['snapshots'][p['id']]).parent/'repository.git')
        profile,worker=inspect_worker(p['id']);identity=worker_identity(worker['Id'])
        states=current_states()
        refresh=scope['platform_change'] or p['id'] in scope['changed_projects']
        if not refresh:
            try:verify_resources(p,states,identity)
            except (RuntimeError,ValueError,TypeError):
                # A host/worker restart can invalidate an otherwise unchanged
                # grant. Reconcile its existing approval before readback; never
                # infer that a retained project still has effective controls.
                refresh=True
        development=developer_rollout(p)
        if refresh:
            options={'require_network':True} if development else {}
            if development and p.get('resource_envelopes'):
                # Issue metadata can be shared within a rollout. Each grant
                # still requires its own live protected-main approval checks.
                if issue_snapshot is None:
                    issue_snapshot = issue_inventory()
                options['issue_snapshot'] = issue_snapshot
            states=reconcile(p['id'],p['commit'],plan['snapshots'][p['id']],effective_project=p,**options)
        gaps=verify_resources(p,states,identity,allow_pending=development)
        if (worker['HostConfig']['NanoCpus']!=int(profile['max_cpu']*1e9)
            or worker['HostConfig']['Memory']!=profile['max_memory_mb']*1024**2
            or any(m['Destination'] in ['/','/var/run/docker.sock','/run/docker.sock','/run/airflow-secrets/database-uri'] for m in worker['Mounts'])):
            raise RuntimeError('Effective worker isolation differs from authorized profile')
        observations[p['id']]={'status':'PENDING_RESOURCES' if gaps else 'VERIFIED','environment':p['environment'],
            'worker_image':worker['Image'],'worker_identity':identity,
            'resource_hashes':sorted(r['request_sha256'] for r in p['resource_requirements']),
            'volumes':{m['Destination']:m['Name'] for m in worker['Mounts'] if m['Type']=='volume'}}
        if gaps:observations[p['id']]['pending_resources']=gaps
    atomic_json(output/'resources.json',{'schema':1,'projects':observations})
    plan['resource_observations']=observations


def verify_rolled_back_release(output, transition, failed, revision, api):
    if (transition.get('status') != 'ROLLED_BACK_PAUSED'
        or transition.get('target_manager') != failed or len(failed) != 40
        or any(c not in '0123456789abcdef' for c in failed)):
        raise RuntimeError('Expected the specified completed rollback')
    deployments = (state_root(root=ROOT) / 'deployments').resolve()
    snapshot = (ROOT / transition['previous_snapshot']).resolve()
    previous = snapshot.parent
    failed_output = previous.parent
    recovery_output = output.resolve()
    if (snapshot.name != 'compose.json' or previous.name != 'previous'
        or failed_output == deployments or not failed_output.is_relative_to(deployments)
        or recovery_output == deployments or not recovery_output.is_relative_to(deployments)
        or recovery_output.is_relative_to(failed_output) or failed_output.is_relative_to(recovery_output)):
        raise RuntimeError('Retain the rollback snapshot and use a separate deployment output')
    failure = json.loads((failed_output / 'failure.json').read_text())
    receipt = json.loads((previous / 'receipt.json').read_text())
    pause_intent = transition['paused_intent']
    transition_fields = ('status', 'target_manager', 'previous_snapshot', 'paused_intent')
    expected_transition = receipt | {key: transition[key] for key in transition_fields}
    if (failure['status'] != 'ROLLED_BACK_PAUSED' or failure['manager_commit'] != failed
        or receipt['status'] != 'PASS'
        or transition != expected_transition
        or not set(pause_intent) <= receipt['observed_versions'].keys()
        or any(type(paused) is not bool for paused in pause_intent.values())):
        raise RuntimeError('Rollback evidence differs from the retained release')
    for ancestor in (receipt['manager_commit'], failed):
        command('git', '-C', str(ROOT), 'merge-base', '--is-ancestor', ancestor, revision)
    if active_runs(api):
        raise RuntimeError('Wait for active DagRuns before reviewed recovery')
    desired = {m['project_id']: m['enabled'] for m in load_manifests()}
    retained = {p['id'] for p in receipt['projects'] if p['enabled']}
    retired = {pid for pid in retained if desired.get(pid) is False}
    ready = retained - retired
    admission = current_states().get('projects', {})
    if any(admission.get(pid, {}).get('enabled') is not False for pid in retired):
        raise RuntimeError('The reviewed disabled projects must already be blocked for recovery')
    development=environment()['id']=='dev'
    fully_ready = ready - {p['id'] for p in receipt['projects'] if development and p['environment']=='development'}
    dags = verify_inventory(api, receipt['observed_versions'], receipt['projects'], ready_projects=fully_ready)
    if any(dag['is_paused'] is not True for name, dag in dags.items()
           if name in pause_intent or name.split('.', 1)[0] in retired):
        raise RuntimeError('Affected DAGs must remain paused for recovery')
    verify_live(receipt['image'], previous, receipt['projects'],
                worker_images=receipt.get('worker_images'), selected=ready,development_recovery=development)
    return receipt


def apply(output, *, recover_rolled_back=None):
    state = state_root(root=ROOT)
    holds = sorted(pid for pid, row in read_maintenance(maintenance_path(state)).items()
                   if row['phase'] != 'released')
    if holds:
        return {'status': 'DEFERRED_MAINTENANCE', 'projects': holds, 'services_changed': False}
    output=Path(output);revision=reviewed_main()
    if command('git','-C',str(ROOT),'status','--porcelain'):
        raise ValueError('Deployment requires an unmodified reviewed administrative tree')
    current=state/'deployments/current.json'
    initial=json.loads(current.read_text()) if current.exists() else {}
    if (recover_rolled_back is None and environment()['id']=='dev'
            and initial.get('status')=='ROLLED_BACK_PAUSED'
            and initial.get('target_manager') and initial['target_manager']!=revision):
        recover_rolled_back=initial['target_manager']
    if initial and initial.get('status') != 'PASS' and recover_rolled_back is None:
        raise RuntimeError('Incomplete deployment. Review previous snapshot and pause intent before retrying')
    os.environ.setdefault('AIRFLOW_MANAGEMENT_EXECUTION_ID','local-'+revision)
    api=client()
    # An empty consumer catalog still has a control plane to reconcile. The
    # native idle worker follows the same audited build/validation/rollback path.
    receipt = (initial if recover_rolled_back is None else
               verify_rolled_back_release(output, initial, recover_rolled_back, revision, api))
    plan=prepare(output, receipt=receipt)
    if plan.get('deferred_projects') and not any(p['enabled'] for p in plan['index']['projects']):
        deferred = plan['deferred_projects']
        statuses = {p['status'] for p in deferred.values()}
        status = 'DEFERRED_VALIDATION'
        if statuses == {'PENDING_CREDENTIALS'}:
            status = 'PENDING_CREDENTIALS'
        elif statuses <= {'PENDING_APPROVAL','PENDING_CREDENTIALS'}:
            status = 'PENDING_APPROVAL'
        return {'status': status, 'projects': deferred, 'services_changed': False}
    if plan['pending']:
        for request in plan.get('requests',{}).values():
            from deployment_requests import summary
            summary(evidence.report(request['manifest'],request['components'],request['proofs'],revision=revision,
                           run=deployment_run(),runtime=plan['runtime_image'],
                           fingerprint=plan['fingerprint'],pending={'PRE-11','PRE-12'}))
        return {'status':'PENDING_APPROVAL','resources':plan['pending'],'services_changed':False}
    if recover_rolled_back is None and receipt and matches_receipt(receipt,plan,api,output):
        if reviewed_main()!=revision:raise ValueError('Main changed before confirming receipt')
        finish_publication(current,receipt,plan)
        return {'status':'UNCHANGED','fingerprint':plan['fingerprint'],'services_changed':False,
                'deferred_projects':plan.get('deferred_projects',{})}
    image=build_release(plan,output)
    validation=validate_candidate(plan,image,output,revision=revision)
    if reviewed_main()!=revision:raise StaleAdministrativeSnapshot('Main changed during preparation; retry a fresh snapshot')
    api=client()
    prior_model=state_root(root=ROOT)/'generated/workloads.json'
    previous_model=json.loads(prior_model.read_text()) if prior_model.exists() else {}
    scope=rollout_scope(plan|{'output':str(output)},receipt,image,previous_model)
    drain=scope['drain_projects']
    if active_runs(api,drain):return {'status':'DEFERRED_DRAIN','manager_commit':revision,'services_changed':False,'scope':scope}
    plan['rollout_scope']=scope
    # Collect rollback state and evaluate v2 before mutating any DAG or service.
    # A first admission has no effective worker to restore. Capture the
    # healthy control plane so rollback can stop candidate-only workers.
    cold_prd=environment()['id']=='prd' and not current.exists() and not current.is_symlink()
    snapshot=capture(output/'previous',require_worker=not cold_prd)
    if plan.get('requests') and reviewed_main()!=revision:
        raise ValueError('Main changed before drain')
    # Pause only after drain, so existing runs can finish. Recheck for a trigger
    # racing this transition before changing any service or resource.
    dags=list_dags(api)
    affected=scope['changed_projects'] if drain is not None else [p['id'] for p in plan['index']['projects']]
    prefixes=tuple(pid+'.' for pid in set(affected)|set(drain or []))
    intended={key:d['is_paused'] for key,d in dags.items() if key.startswith(prefixes)}
    resume_intent = intended if recover_rolled_back is None else intended | initial['paused_intent']
    changed={}
    # Write intent before the first PATCH. An interrupted runner cannot claim
    # UNCHANGED or replace the only rollback snapshot on a scheduled retry.
    previous_receipt=output/'previous/receipt.json'
    atomic_json(previous_receipt,receipt)
    atomic_json(output/'previous/admission.json',current_states())
    transition=receipt|{'status':'APPLYING','target_manager':revision,
                        'previous_snapshot':str(snapshot),'paused_intent':resume_intent}
    atomic_json(current,transition)
    env=output/'release.env'
    staging_started=False
    try:
        for dag_id,paused in intended.items():
            if not paused:
                changed[dag_id]=False
                api('/api/v2/dags/'+dag_id,{'is_paused':True},'PATCH')
        if active_runs(api,drain):
            restore_pauses(changed)
            atomic_json(current,initial)
            return {'status':'DEFERRED_DRAIN','services_changed':False}
        # This pinned ancillary image is unchanged by an Airflow deployment.
        redis=json.loads(command('docker','inspect',compose_project()+'-redis-1'))[0]['Config']['Image']
        if '@sha256:' not in redis:raise ValueError('Pinned Redis digest required')
        env=output/'release.env';env.write_text('AIRFLOW_RUNTIME_IMAGE='+image+'\nREDIS_IMAGE='+redis+'\n')
        compose(env,'config','--quiet')
        staging_started=True
        stage_resources(plan,output,env,scope,revision)
        rollout_checks(plan,validation,revision,output,api=api,image=image)
        if scope.get('retire_worker_services'):
            compose(env,'stop',*scope['retire_worker_services'],model=snapshot)
        destination=state_root(root=ROOT)/'generated/airflow.cfg'
        staged=destination.with_suffix('.next')
        shutil.copy2(output/'airflow.cfg',staged)
        workload=destination.with_name('workloads.json')
        if workload.exists() and not (output/'previous/workloads.json').exists():shutil.copy2(workload,output/'previous/workloads.json')
        for name in ('runtime-config','dbt-profiles'):
            existing=destination.parent/name
            if existing.exists() and not (output/'previous'/name).exists():shutil.copytree(existing,output/'previous'/name)
        for name in ('project-index.json','openlineage.yml'):
            existing=destination.parent/name
            if existing.exists() and not (output/'previous'/name).exists():shutil.copy2(existing,output/'previous'/name)
        staged.replace(destination)
        if (output/'runtime-config').exists():
            publish_directory(output/'runtime-config',destination.parent/'runtime-config')
        if (output/'dbt-profiles').exists():
            publish_directory(output/'dbt-profiles',destination.parent/'dbt-profiles')
        shutil.copy2(output/'workloads.json',workload)
        shutil.copy2(output/'project-index.json',destination.parent/'project-index.json')
        shutil.copy2(output/'openlineage.yml',destination.parent/'openlineage.yml')
        from reconcile_resources import CATALOG
        states=current_states()
        old_ids={p['id'] for p in receipt.get('projects',[]) if p['enabled']}
        for p in plan['index']['projects']:
            if not p['enabled'] or p['id'] not in old_ids:
                states.setdefault('projects',{})[p['id']]={'enabled':False,'manager_commit':revision}
        atomic_json(CATALOG,states)
        start_healthy_services(env, (*CONTROL_SERVICES, *scope['worker_services']))
        if scope.get('control_reload'):
            start_healthy_services(env, CONTROL_SERVICES, restart=True)
        elif not scope['platform_change']:
            start_healthy_services(env, ('dag-processor',), restart=True)
        if scope['platform_change']:refresh_control_endpoints(plan)
        # Inspect actual versioned exports on workers; dbt logic was validated
        # above in isolation, not repeated in each live component.
        for service in plan.get('worker_images',{'worker':image}):
            compose(env,'exec','-T',service,'python','/opt/airflow/management/validate_bundle.py','--resources-only')
        expected={d:p['commit'] for p in plan['index']['projects'] for r in validation if r['project_id']==p['id'] for d in r['dag_ids']}
        api=client()
        deadline=time.monotonic()+120
        while time.monotonic()<deadline:
            observed={d['dag_id']:d.get('bundle_version') for d in list_dags(api).values()}
            if all(observed.get(k)==v for k,v in expected.items()):break
            time.sleep(3)
        else:raise RuntimeError('Native Airflow API did not expose the selected bundle versions')
        if active_runs(client(),drain):raise RuntimeError('Affected DagRun created during maintenance')
        issue_snapshot = None
        for p in plan['index']['projects']:
            if p['enabled'] and p['id'] not in plan.get('deferred_projects',{}):
                os.environ['RESOURCE_SOURCE_REPOSITORY']=str(Path(plan['snapshots'][p['id']]).parent/'repository.git')
                from resource_provisioning import inspect_worker, worker_identity
                _,worker=inspect_worker(p['id']);identity=worker_identity(worker['Id'])
                states=current_states()
                if developer_rollout(p):
                    observations=plan['resource_observations']
                    observation=observations[p['id']]
                    if observation['worker_identity']!=identity or scope['platform_change']:
                        # Refresh issue metadata after startup and share it across DEV projects.
                        if issue_snapshot is None and p.get('resource_envelopes'):
                            issue_snapshot = issue_inventory()
                        states=reconcile(p['id'],p['commit'],plan['snapshots'][p['id']],
                                         effective_project=p,require_network=True,issue_snapshot=issue_snapshot)
                    gaps=verify_resources(p,states,identity,allow_pending=True)
                    observation.update(worker_identity=identity,status='PENDING_RESOURCES' if gaps else 'VERIFIED')
                    if gaps:observation['pending_resources']=gaps
                    else:observation.pop('pending_resources',None)
                else:
                    try:verify_resources(p,states,identity)
                    except RuntimeError:
                        # Only re-provision if native up replaced the staged worker
                        # or its actual grant changed. Successful staging is not repeated.
                        states=reconcile(p['id'],p['commit'],plan['snapshots'][p['id']],effective_project=p)
                        verify_resources(p,states,identity)
        states=current_states()
        from reconcile_resources import CATALOG
        for p in plan['index']['projects']:
            if p['enabled'] and p['id'] not in plan.get('deferred_projects',{}):
                states.setdefault('projects',{})[p['id']]={'enabled':True,'manager_commit':revision}
        atomic_json(CATALOG,states)
        ready={p['id'] for p in plan['index']['projects'] if p['enabled'] and p['id'] not in plan.get('deferred_projects',{})}
        for pid in sorted(ready & set(scope['changed_projects'])):refresh_bundle_ui(pid)
        observations=plan.get('resource_observations',{})
        if any(developer_rollout(p) for p in plan['index']['projects']):
            atomic_json(output/'resources.json',{'schema':1,'projects':observations})
        fully_ready={pid for pid in ready if observations.get(pid,{}).get('status')!='PENDING_RESOURCES'}
        verify_inventory(api,expected,plan['index']['projects'],paused=True,paused_projects=affected,ready_projects=fully_ready)
        verify_live(image,output,plan['index']['projects'],worker_images=plan.get('worker_images'),selected=set(scope['changed_projects']))
        if active_runs(api,drain):raise RuntimeError('Affected DagRun appeared before release commit')
        if reviewed_main()!=revision:raise ValueError('Main changed before deployment commit')
        matrices=rollout_checks(plan,validation,revision,output,observed=observed,api=api,image=image)
        final_pauses={d:paused or any(not p['enabled'] and d.startswith(p['id']+'.') for p in plan['index']['projects']) for d,paused in resume_intent.items()}
        receipt={'status':'PASS','deployment_checks':matrices,'fingerprint':plan['fingerprint'],'manager_commit':revision,
            'image':image,'runtime_image':plan['runtime_image'],'worker_images':plan.get('worker_images',{}),'deferred_projects':plan.get('deferred_projects',{}),'projects':plan['index']['projects'],
            'observed_versions':expected,'previous_snapshot':str(snapshot),'paused_intent':resume_intent}
        release=state_root(root=ROOT)/'release.env'
        staged=release.with_suffix('.next')
        shutil.copy2(env,staged)
        if release.exists():shutil.copy2(release,output/'previous/release.env')
        private_model=workload.with_suffix('.next')
        shutil.copy2(output/'workloads.json',private_model)
        private_model.replace(workload)
        staged.replace(release)
        try:
            atomic_json(current,receipt|{'status':'RESUMING'})
        except Exception:
            previous=output/'previous/release.env'
            if previous.exists():previous.replace(release)
            else:release.unlink(missing_ok=True)
            raise
    except Exception:
        # Never replace a worker under a newly admitted run. If the API is
        # unavailable, retain APPLYING for reviewed recovery as well.
        if active_runs(client(),drain):
            raise RuntimeError('Active DagRun during rollout. Keep paused for reviewed recovery')
        restore_runtime_configuration(output/'previous')
        restore_admission(output/'previous')
        restore_generated_configuration(output/'previous')
        old_services=json.loads(snapshot.read_text())['services']
        new_workers=sorted(set(scope['worker_services'])-old_services.keys())
        if staging_started and new_workers:
            # The prior model cannot stop workers that only exist in the candidate.
            compose(env,'stop',*new_workers)
        rollback_services=tuple(name for name in dict.fromkeys((
            *CONTROL_SERVICES, *scope['worker_services'], *scope.get('retire_worker_services',[])
        )) if name in old_services)
        rollback_env=env if env.exists() else state_root(root=ROOT)/'release.env'
        start_healthy_services(rollback_env, rollback_services, model=snapshot)
        start_healthy_services(rollback_env, ('dag-processor',), model=snapshot, restart=True)
        # Retain paused state on a failed rollout. Restoring infrastructure is
        # distinct from authorizing different code/resources or undoing data.
        atomic_json(current,transition|{'status':'ROLLED_BACK_PAUSED'})
        atomic_json(output/'failure.json',{'status':'ROLLED_BACK_PAUSED','manager_commit':revision,'fingerprint':plan['fingerprint']})
        raise

    # Commit the verified infrastructure while paused. A failure to resume or
    # notify must never roll back a release that may already have active runs.
    restore_pauses({k:v for k,v in final_pauses.items() if k in expected})
    pending={'issues':{name:req['issue'] for name,req in plan.get('requests',{}).items()}}
    atomic_json(current,receipt|{'publication_pending':pending})
    atomic_json(output/'receipt.json',receipt)
    receipt['publication_pending']=pending
    finish_publication(current,receipt,plan)
    return {k:receipt[k] for k in ['status','manager_commit','image','runtime_image','observed_versions','deferred_projects']}


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--plan',action='store_true')
    parser.add_argument('--build',action='store_true')
    parser.add_argument('--apply',action='store_true')
    parser.add_argument('--recover-rolled-back', metavar='FAILED_MANAGER_SHA',
                        help='Verify a completed rollback before applying reviewed main to a separate output')
    parser.add_argument('--output',default=str(state_root(root=ROOT)/'generated/deployment-candidate'))
    args=parser.parse_args()
    if args.recover_rolled_back and not args.apply:
        parser.error('--recover-rolled-back requires --apply')
    if args.apply:
        with (state_root(root=ROOT)/'deploy.lock').open('a') as lock:
            fcntl.flock(lock,fcntl.LOCK_EX)
            try:result=apply(args.output,recover_rolled_back=args.recover_rolled_back)
            except (StaleAdministrativeSnapshot,PendingAdministrativeCI) as exc:
                current=state_root(root=ROOT)/'deployments/current.json'
                if current.exists() and json.loads(current.read_text()).get('status')!='PASS':raise
                result={'status':'DEFERRED_CI' if isinstance(exc,PendingAdministrativeCI) else 'DEFERRED_REVISION','services_changed':False}
            from administrative_recovery import recover_revision
            result=recover_revision(result,'deploy.yml')
            atomic_json(Path(args.output)/'result.json',result)
        print(json.dumps(result,indent=2));raise SystemExit(0)
    plan=prepare(args.output)
    if args.build:
        if plan['pending']:raise ValueError('Required administrative approvals pending')
        plan['image']=build_release(plan,args.output)
        plan['validation']=validate_candidate(plan,plan['image'],args.output)
    atomic_json(Path(args.output)/'plan.json',plan)
    print(json.dumps({k:v for k,v in plan.items() if k not in ['index','snapshots']},indent=2))
