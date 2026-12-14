"""Reconcile reviewed GitOps manifests using native Git, Docker and Airflow APIs.

One deployment command, not a scheduler or execution framework. All rollouts
drain first. Project dependencies are inherited from an audited immutable image.
"""
import argparse
import fcntl
import hashlib
import json
import os
import shutil
import subprocess
import time
from datetime import UTC, datetime
from pathlib import Path

from airflow_api import active_runs, client
from approval_registry import approved_decision
from deployment_snapshot import SERVICES, capture, live_services
from deployments import load_manifests, project_binding
from generate_release import generate
from platform_environment import compose_project, environment, state_root
from provision_connections import atomic_json
from reconcile_resources import current_states, reconcile
from reconcile_workflow import prepare_source, reviewed_main, scan_bundle
from resource_requests import (
    ROOT,
    authority,
    envelope,
    fetch_request,
    gh,
    git_file,
    source,
)
from runtime_policy import checked_runtime

from validation import evidence
from validation.dags.parse import parse
from validation.project import check_project
from validation.standard import check_repository


def command(*args):
    return subprocess.check_output(list(args),text=True,stderr=subprocess.PIPE).strip()


def inputs_digest(index):
    # Approval records affect grants, not executable image contents. Inserting a
    # data-only approval must not rebuild/restart the Airflow platform.
    files=command('git','-C',str(ROOT),'ls-tree','-r','HEAD','--','Dockerfile','.dockerignore','.gitleaks.toml',
        'scripts','compose.yaml','compose.airflow.yaml','infrastructure/airflow','infrastructure/lineage',
        'validation','contracts','templates/project','policies','config','runtime').splitlines()
    files=[f for f in files if '\tpolicies/approvals/' not in f]
    return hashlib.sha256(json.dumps({'files':files,'projects':index},sort_keys=True).encode()).hexdigest()


def prepare(output):
    output=Path(output);sources={};snapshots={}
    from deployment_requests import verify_promotion
    requests={}
    for manifest in load_manifests():
        number=verify_promotion(manifest)
        if number:requests[manifest['project_id']]={'manifest':manifest,'issue':number}
        p=project_binding(manifest)
        if not p['enabled']:continue
        snapshots[p['id']]=prepare_source(p)
        sources[p['id']]=str(snapshots[p['id']].parent/'repository.git')
    index=generate(sources,output)
    pending=[];images=set()
    legacy=json.loads((ROOT/'policies/legacy-approvals.json').read_text())['approvals']
    audits=json.loads((ROOT/'policies/runtime-images.json').read_text())['images']
    config=authority()
    for p in index['projects']:
        if not p['enabled']:continue
        images.add(checked_runtime(p,config,audits))
        os.environ['RESOURCE_SOURCE_REPOSITORY']=sources[p['id']]
        if p['environment']!='conformance':
            components=p['components']
            check_repository(lambda path,p=p:git_file(p,p['commit'],path.as_posix()),components)
        roots=source(p,['ls-tree','--name-only','-z',p['commit']]).split('\0')
        siblings={Path(name).stem for name in roots if name and name!='airflow'}
        results=check_project(snapshots[p['id']],p,siblings=siblings)
        failures=[r for r in results if r['status']=='FAIL']
        if p['environment']!='conformance':
            proofs,_=evidence.static_checks(results,repository=True)
            proofs.update(origin='registration + Git',manifest='deployment.schema.json',snapshot='Git blobs',
                          runtime='checked_runtime',approval='protected PR')
            requests[p['id']].update(components=components,proofs=proofs)
        if failures:raise ValueError('Project compliance failed: '+json.dumps(failures))
        for request in p['resource_envelopes']:
            kind=request['kind'];identity=request['id'];digest=request['request_sha256']
            path=request['path'];commit=request['commit']
            value=fetch_request(p,commit,path)
            item=envelope(p,commit,path,value)
            if item['request_sha256']!=digest:raise ValueError('Immutable resource binding changed')
            grant=approved_decision(item)
            if not grant and kind=='security_exception' and p['environment']=='conformance' and legacy.get(digest,{}).get('migration_only'):
                grant=legacy[digest]
            if not grant or grant['decision']!='approve':pending.append(p['id']+':'+kind+':'+identity)
    if not images:
        # Only a disabled group can retain its previous administrative base.
        images={config['execution_profiles'][config['project_profiles'][p['id']]]['runtime_image'] for p in index['projects']}
    if len(images)!=1:raise ValueError('This execution group requires one compatible audited dependency image')
    return {'index':index,'requests':requests,'snapshots':{k:str(v) for k,v in snapshots.items()},
        'runtime_image':images.pop(),'pending':pending,'fingerprint':inputs_digest(index)}


def build(plan,output):
    output=Path(output)
    base=plan['runtime_image']
    cached=state_root(root=ROOT)/'deployments/prepared'/(plan['fingerprint']+'.json')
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
        '--build-context','manager_configuration='+str(output),
        '--build-context','project_dependencies='+str(dependency_context),
        '--iidfile',str(output/'image.id'),str(ROOT)],check=True)
    image=(output/'image.id').read_text().strip()
    def layers(ref):return json.loads(command('docker','image','inspect',ref))[0]['RootFS']['Layers']
    expected=layers(base)
    if layers(image)[:len(expected)]!=expected:raise ValueError('Built image does not inherit the approved runtime')
    atomic_json(cached,{'image':image,'runtime_image':base,'fingerprint':plan['fingerprint']})
    return image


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
                revision=revision,run=os.environ.get('GITHUB_RUN_ID'),runtime=plan['runtime_image'],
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
    check=isolated(None,image,'python /opt/airflow/management/validate_bundle.py --preflight')
    receipts=[line for line in check.stdout.splitlines() if line.startswith('CANDIDATE_PREFLIGHT ')]
    if check.returncode or receipts!=['CANDIDATE_PREFLIGHT '+digest]:
        stages=[v for v in check.stdout.splitlines() if v.startswith('CANDIDATE_STAGE ')]
        if check.returncode and stages==['CANDIDATE_STAGE PRE-07']:
            reject('PRE-07','candidate Airflow policies unavailable')
        reject('PRE-05','candidate index or SDK provider check failed')
    ids=set();reports=[]
    for p in plan['index']['projects']:
        if not p['enabled']:continue
        snapshot=Path(plan['snapshots'][p['id']])
        if not scan_bundle(snapshot):
            reject('PRE-06','bundle secret scan failed',p)
        report=parse(snapshot,image)
        if report['status']!='PASS' or not report.get('dags'):
            reject('PRE-07','isolated DAG parsing failed',p)
        for dag in report['dags']:
            if dag['dag_id'] in ids:reject('PRE-07','duplicate DAG ID across bundles',p)
            if not dag['dag_id'].startswith(p['id']+'.'):
                reject('PRE-07','DAG belongs to another bundle',p)
            ids.add(dag['dag_id'])
        row={'project_id':p['id'],'preflight':digest,'dag_ids':[d['dag_id'] for d in report['dags']]}
        if p['environment']!='conformance' and any((snapshot/'airflow/tests/unit').rglob('test*.py')):
            if isolated(snapshot,image,UNIT).returncode:
                reject('PRE-10','consumer unit tests failed or no runnable tests found',p)
            row['unit']='isolated unittest'
        reports.append(row)
        if 'dbt' in p['components']:
            from validation.dbt_parse import parse as parse_dbt
            try:
                parse_dbt(snapshot,p,image)
            except (OSError,ValueError,subprocess.SubprocessError):
                reject('PRE-09','isolated dbt parse failed',p)
    result={'status':'PASS','preflight':digest,'projects':reports,'image':image,'fingerprint':plan['fingerprint']}
    atomic_json(Path(output)/'validation.json',result);atomic_json(cached,result)
    return reports


def compose(env,*args,model=None):
    options=['-f',str(model)] if model else ['-f',str(ROOT/environment()['compose_file']),'-f',str(env.parent/'workloads.json')]
    subprocess.run(['docker','compose','--project-directory',str(ROOT),'--env-file',str(env),
        *options,*args],check=True,env={**os.environ,'AIRFLOW_STATE_DIR':str(state_root(root=ROOT).resolve())})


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


def restore_pauses(values):
    api=client()
    for dag_id,paused in values.items():
        if not paused:
            api('/api/v2/dags/'+dag_id,{'is_paused':False},'PATCH')


def verify_resources(project, states, identity=None):
    for request in project['resource_requirements']:
        key = ':'.join((project['id'], request['kind'], request['id']))
        actual = states['resources'].get(key, {})
        if (actual.get('status') != 'VERIFIED' or actual.get('request_sha256') != request['request_sha256']
                or actual.get('project_id') != project['id']
                or actual.get('environment','conformance') != project['environment']):
            raise RuntimeError('Unverified deployment resource: '+key)
        for field in ('expires_at','verified_until'):
            expiry = actual.get(field)
            if expiry and datetime.fromisoformat(expiry) <= datetime.now(UTC):
                raise RuntimeError('Expired deployment resource: '+key)
        if identity and any(not identity[k] or actual.get(k) != identity[k]
                            for k in ('worker_boot_id','network_namespace')):
            raise RuntimeError('Stale worker authorization: '+key)


def verify_live(image, output, projects):
    from resource_provisioning import worker_identity
    services = live_services()
    if not image or any(obj['Image'] != image for obj in services.values()):
        raise RuntimeError('Airflow image drift')
    expected = hashlib.sha256((output/'airflow.cfg').read_bytes()).hexdigest()
    for obj in services.values():
        actual = command('docker','exec',obj['Id'],'sha256sum','/opt/airflow/airflow.cfg')
        if actual.split()[:1] != [expected]:
            raise RuntimeError('Effective Airflow configuration drift')
    worker = services['worker']['Id']
    identity = worker_identity(worker)
    states = current_states()
    for project in projects:
        if project['enabled']:
            verify_resources(project, states, identity)
    if worker_identity(worker) != identity:
        raise RuntimeError('Worker changed during verification')


def verify_inventory(api, expected, projects, *, paused=False):
    dags = list_dags(api)
    prefixes = tuple(p['id']+'.' for p in projects)
    actual = {k:v for k,v in dags.items() if k.startswith(prefixes)}
    if (set(actual) != set(expected) or api('/api/v2/importErrors?limit=1')['total_entries']
        or any(actual[k].get('bundle_version') != sha or actual[k].get('has_import_errors')
               or actual[k].get('is_stale') or (paused and actual[k].get('is_paused') is not True)
               for k, sha in expected.items())):
        raise RuntimeError('DAG inventory, admission or import drift')


def matches_receipt(receipt, plan, api, output):
    if receipt.get('status') != 'PASS' or receipt.get('fingerprint') != plan['fingerprint']:
        return False
    projects = plan['index']['projects']
    if receipt.get('runtime_image') != plan['runtime_image'] or receipt.get('projects') != projects:
        raise RuntimeError('Release receipt differs from the authorized plan')
    for name in plan.get('requests',{}):
        if receipt.get('deployment_checks',{}).get(name,{}).get('status')!='PASS':
            raise RuntimeError('Incomplete release evidence')
    expected = receipt['observed_versions']
    for project in projects:
        selected = [v for k,v in expected.items() if k.startswith(project['id']+'.')]
        if bool(selected) != project['enabled'] or any(v != project['commit'] for v in selected):
            raise RuntimeError('Inconsistent release inventory')
    verify_inventory(api, expected, projects)
    verify_live(receipt['image'], output, projects)
    return True


def rollout_checks(plan, validation, revision, output, *, observed=None, api=None, image=None):
    """No externally supplied attestation can complete a missing check."""
    from deployment_requests import publish_report, summary
    matrices = {}
    post = observed is not None
    digest=hashlib.sha256(json.dumps(plan['index'],sort_keys=True).encode()).hexdigest()
    for project in plan['index']['projects']:
        if not project['enabled'] or project['environment']=='conformance':
            continue
        name = project['id']
        request = plan['requests'][name]
        proofs = request['proofs'].copy()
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
            if 'dbt' in request['components']:
                proofs['dbt_parse']='dbt parse'
        else:
            failed.add('PRE-07')
        if not plan['pending']:
            proofs['grants']='approval registry'
        if (output/'previous/compose.json').is_file():
            proofs['rollback']='previous/compose.json'
        if api and not active_runs(api):
            proofs['drain']='Airflow API'
        if post:
            # Reached only after worker GitDagBundle readback and reconciliation.
            proofs.update(bundle='GitDagBundle',worker='validate_bundle',effective_resources='verify_resources',
                          health='compose --wait')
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
        matrix=evidence.report(request['manifest'],request['components'],proofs,revision=revision,
                      run=os.environ.get('GITHUB_RUN_ID'),runtime=plan['runtime_image'],
                      fingerprint=[plan['fingerprint'],image],failures=failed,post=post)
        summary(matrix)
        matrices[name]=matrix
    if matrices:
        path=output/'validation.json'
        prior=json.loads(path.read_text())
        atomic_json(path,prior|{'deployment_checks':matrices})
        if any(not m['pre_ready'] or (post and m['status']!='PASS') for m in matrices.values()):
            if os.environ.get('GITHUB_ACTIONS')=='true':
                for name,matrix in matrices.items():
                    if plan['requests'][name].get('issue'):
                        publish_report(authority()['repository'], plan['requests'][name]['issue'],matrix)
            raise RuntimeError('Incomplete mandatory deployment checks. See validation.json')
    return matrices


def finish_publication(current, receipt, plan):
    """Retry reporting separately from the already committed release."""
    if not receipt.get('publication_pending'):
        return
    from deployment_requests import publish_report
    repo=authority()['repository']
    checks=receipt['deployment_checks']
    requests=plan.get('requests',{})
    if set(checks)!=set(requests) or receipt['status']!='PASS':
        raise RuntimeError('Deployment evidence differs from the authorized requests')
    for name,matrix in checks.items():
        request=requests[name]
        manifest=request['manifest']
        expected={'project':name,'environment':manifest['environment'],'branch':manifest['branch'],
                  'sha':manifest['commit_sha'],'manager':receipt['manager_commit'],'status':'PASS'}
        if (receipt['publication_pending']['issues'].get(name)!=request['issue']
                or any(matrix.get(k)!=v for k,v in expected.items())):
            raise RuntimeError('Deployment report has a different scope')
    for name,matrix in checks.items():
        issue=requests[name]['issue']
        path=f'repos/{repo}/issues/{issue}'
        publish_report(repo,issue,matrix)
        if gh('GET',path)['state']!='closed':
            gh('PATCH',path,{'state':'closed','state_reason':'completed'})
    gh('POST',f"repos/{repo}/actions/workflows/issue-organization.yml/dispatches",{'ref':'main'})
    completed=receipt.copy()
    del completed['publication_pending']
    atomic_json(current,completed)


def apply(output):
    output=Path(output);revision=reviewed_main()
    if command('git','-C',str(ROOT),'status','--porcelain'):
        raise ValueError('Deployment requires an unmodified reviewed administrative tree')
    current=state_root(root=ROOT)/'deployments/current.json'
    receipt=json.loads(current.read_text()) if current.exists() else {}
    if receipt and receipt.get('status') != 'PASS':
        raise RuntimeError('Incomplete deployment. Review previous snapshot and pause intent before retrying')
    api=client()
    if not load_manifests() and not receipt.get('projects'):
        return {'status':'NO_DEPLOYMENTS','services_changed':False,'environment':environment()['id']}
    if active_runs(api):return {'status':'DEFERRED_DRAIN','manager_commit':revision,'services_changed':False}
    plan=prepare(output)
    if plan['pending']:
        for request in plan.get('requests',{}).values():
            from deployment_requests import summary
            summary(evidence.report(request['manifest'],request['components'],request['proofs'],revision=revision,
                           run=os.environ.get('GITHUB_RUN_ID'),runtime=plan['runtime_image'],
                           fingerprint=plan['fingerprint'],pending={'PRE-11','PRE-12'}))
        return {'status':'PENDING_APPROVAL','resources':plan['pending'],'services_changed':False}
    if receipt and matches_receipt(receipt,plan,api,output):
        if reviewed_main()!=revision:raise ValueError('Main changed before confirming receipt')
        finish_publication(current,receipt,plan)
        return {'status':'UNCHANGED','fingerprint':plan['fingerprint'],'services_changed':False}
    image=build(plan,output)
    validation=validate_candidate(plan,image,output,revision=revision)
    if reviewed_main()!=revision:raise ValueError('Main changed during preparation; retry a fresh snapshot')
    api=client()
    if active_runs(api):return {'status':'DEFERRED_DRAIN','manager_commit':revision,'services_changed':False}
    # Collect rollback state and evaluate v2 before mutating any DAG or service.
    snapshot=capture(output/'previous')
    rollout_checks(plan,validation,revision,output,api=api,image=image)
    if plan.get('requests') and reviewed_main()!=revision:
        raise ValueError('Main changed before drain')
    # Pause only after drain, so existing runs can finish. Recheck for a trigger
    # racing this transition before changing any service or resource.
    dags=list_dags(api)
    prefixes=tuple(p['id']+'.' for p in plan['index']['projects'])
    intended={key:d['is_paused'] for key,d in dags.items() if key.startswith(prefixes)}
    changed={}
    # Write intent before the first PATCH. An interrupted runner cannot claim
    # UNCHANGED or replace the only rollback snapshot on a scheduled retry.
    previous_receipt=output/'previous/receipt.json'
    atomic_json(previous_receipt,receipt)
    transition=receipt|{'status':'APPLYING','target_manager':revision,
                        'previous_snapshot':str(snapshot),'paused_intent':intended}
    atomic_json(current,transition)
    try:
        for dag_id,paused in intended.items():
            if not paused:
                changed[dag_id]=False
                api('/api/v2/dags/'+dag_id,{'is_paused':True},'PATCH')
        if active_runs(api):
            restore_pauses(changed)
            atomic_json(current,receipt)
            return {'status':'DEFERRED_DRAIN','services_changed':False}
        # This pinned ancillary image is unchanged by an Airflow deployment.
        redis=json.loads(command('docker','inspect',compose_project()+'-redis-1'))[0]['Config']['Image']
        if '@sha256:' not in redis:raise ValueError('Pinned Redis digest required')
        env=output/'release.env';env.write_text('AIRFLOW_RUNTIME_IMAGE='+image+'\nREDIS_IMAGE='+redis+'\n')
        compose(env,'config','--quiet')
        destination=state_root(root=ROOT)/'generated/airflow.cfg'
        staged=destination.with_suffix('.next')
        shutil.copy2(output/'airflow.cfg',staged)
        workload=destination.with_name('workloads.json')
        if workload.exists():shutil.copy2(workload,output/'previous/workloads.json')
        staged.replace(destination)
        if (output/'runtime-config').exists():
            shutil.copytree(output/'runtime-config',destination.parent/'runtime-config',dirs_exist_ok=True)
        if (output/'dbt-profiles').exists():
            shutil.copytree(output/'dbt-profiles',destination.parent/'dbt-profiles',dirs_exist_ok=True)
        shutil.copy2(output/'workloads.json',workload)
    except Exception:
        restore_pauses(changed)
        atomic_json(current,receipt)
        raise
    try:
        compose(env,'up','-d','--no-deps','--force-recreate','--wait','--wait-timeout','180',*SERVICES)
        # Inspect actual versioned exports on workers; dbt logic was validated
        # above in isolation, not repeated in each live component.
        compose(env,'exec','-T','worker','python','/opt/airflow/management/validate_bundle.py','--resources-only')
        expected={d:p['commit'] for p in plan['index']['projects'] for r in validation if r['project_id']==p['id'] for d in r['dag_ids']}
        api=client()
        deadline=time.monotonic()+120
        while time.monotonic()<deadline:
            observed={d['dag_id']:d.get('bundle_version') for d in list_dags(api).values()}
            if all(observed.get(k)==v for k,v in expected.items()):break
            time.sleep(3)
        else:raise RuntimeError('Native Airflow API did not expose the selected bundle versions')
        if active_runs(client()):raise RuntimeError('DagRun created during maintenance')
        for p in plan['index']['projects']:
            if p['enabled']:
                os.environ['RESOURCE_SOURCE_REPOSITORY']=str(Path(plan['snapshots'][p['id']]).parent/'repository.git')
                states=reconcile(p['id'],p['commit'],plan['snapshots'][p['id']])
                verify_resources(p,states)
        verify_inventory(api,expected,plan['index']['projects'],paused=True)
        verify_live(image,output,plan['index']['projects'])
        if active_runs(api):raise RuntimeError('DagRun appeared before release commit')
        if reviewed_main()!=revision:raise ValueError('Main changed before deployment commit')
        matrices=rollout_checks(plan,validation,revision,output,observed=observed,api=api,image=image)
        final_pauses={d:paused or any(not p['enabled'] and d.startswith(p['id']+'.') for p in plan['index']['projects']) for d,paused in intended.items()}
        receipt={'status':'PASS','deployment_checks':matrices,'fingerprint':plan['fingerprint'],'manager_commit':revision,
            'image':image,'runtime_image':plan['runtime_image'],'projects':plan['index']['projects'],
            'observed_versions':expected,'previous_snapshot':str(snapshot),'paused_intent':intended}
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
        if active_runs(client()):
            raise RuntimeError('Active DagRun during rollout. Keep paused for reviewed recovery')
        old_model=output/'previous/workloads.json'
        if old_model.exists():shutil.copy2(old_model,workload)
        elif workload.exists():workload.unlink()
        shutil.copy2(output/'previous/airflow.cfg',destination)
        compose(env,'up','-d','--no-deps','--force-recreate','--wait','--wait-timeout','180',*SERVICES,model=snapshot)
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
    return {k:receipt[k] for k in ['status','manager_commit','image','runtime_image','observed_versions']}


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('--plan',action='store_true')
    parser.add_argument('--build',action='store_true')
    parser.add_argument('--apply',action='store_true')
    parser.add_argument('--output',default=str(state_root(root=ROOT)/'generated/deployment-candidate'))
    args=parser.parse_args()
    if args.apply:
        with (state_root(root=ROOT)/'deploy.lock').open('a') as lock:
            fcntl.flock(lock,fcntl.LOCK_EX)
            result=apply(args.output)
            atomic_json(Path(args.output)/'result.json',result)
        print(json.dumps(result,indent=2));raise SystemExit(0)
    plan=prepare(args.output)
    if args.build:
        if plan['pending']:raise ValueError('Required administrative approvals pending')
        plan['image']=build(plan,args.output)
        plan['validation']=validate_candidate(plan,plan['image'],args.output)
    atomic_json(Path(args.output)/'plan.json',plan)
    print(json.dumps({k:v for k,v in plan.items() if k not in ['index','snapshots']},indent=2))
