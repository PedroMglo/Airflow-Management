"""Read actual DEV runs and native artifacts before promoting the same SHA.

No consumer attestation, ingestion, test runner or extra service. Administrative
Docker snapshots bind historical task hostnames to the observed runtime image.
"""
import argparse
import fcntl
import hashlib
import json
import os
import re
import subprocess
import time
import uuid
from hashlib import sha256
from itertools import pairwise
from pathlib import Path
from urllib.parse import quote

from airflow_api import client
from deployments import load_manifests
from platform_environment import compose_project, state_root
from reconcile_workflow import reviewed_main
from resource_requests import ROOT, authority

from validation.evidence import requirements

TASK_INSTANCE_RUN_KEY = 'sha256-task-instance'
TASK_ID = re.compile(r'[\w-]+(?:\.[\w-]+)*', re.ASCII)

ARTIFACTS = r'''
import json,sys
from pathlib import Path
value=json.load(sys.stdin);root=Path(value['artifacts'])

def native_artifact(component, filename):
    attempt = value.get('attempts', {}).get(component, ())
    path = root.joinpath(*attempt, component, filename)
    if path.resolve(strict=True) != path:
        raise ValueError('Linked native artifact')
    return path

result={}
if 'dbt' in value['components']:
    path=native_artifact('dbt', 'run_results.json')
    if path.stat().st_size>32*1024*1024:raise ValueError('Invalid native artifact')
    results=json.loads(path.read_text())
    manifest=json.loads(native_artifact('dbt', 'manifest.json').read_text())
    rows=results['results'];tests=[row for row in rows if row['unique_id'].startswith('test.')]
    if not tests or not all(row['status'] in ['success','pass'] for row in rows):raise ValueError('Native quality failed')
    if not all(row['unique_id'] in manifest['nodes'] for row in rows):raise ValueError('Artifact mismatch')
    result['dbt']={'invocation_id':results['metadata']['invocation_id'],'tests':len(tests)}
if 'dlt' in value['components']:
    load=json.loads(native_artifact('dlt', 'load_info.json').read_text())
    pipeline_name=load['pipeline']['pipeline_name']
    if not isinstance(pipeline_name,str) or not pipeline_name:raise ValueError('Native pipeline identity absent')
    packages=load['load_packages']
    if not isinstance(packages,list) or not packages or any(
        package['state']!='loaded' or package.get('has_pending_transitions')
        or not isinstance(package['jobs'],list) or not package['jobs']
        or any(job['state']!='completed_jobs' or job.get('failed_message') for job in package['jobs'])
        for package in packages):raise ValueError('Native load jobs incomplete or failed')
    result['load']=True
    mode=value.get('dlt_evidence','incremental')
    if mode not in ('load','incremental'):raise ValueError('Invalid dlt evidence mode')
    if mode=='incremental':
        states=[]
        state_dir = Path(value['state'])
        for path in state_dir.glob('*/state.json'):
            if path.resolve(strict=True) != path:raise ValueError('Linked pipeline state')
            state=json.loads(path.read_text())
            if path.parent.name!=state.get('pipeline_name') or state.get('pipeline_name')!=pipeline_name:continue
            progressed=any(cursor.get('last_value')!=cursor.get('initial_value')
                for source in state.get('sources',{}).values()
                for resource in source.get('resources',{}).values()
                for cursor in resource.get('incremental',{}).values())
            if progressed and state.get('_state_version',0)>=2:states.append(state['pipeline_name'])
        if not states:raise ValueError('Incremental evidence absent')
        result['incremental']=states
print('NATIVE_OBSERVATION '+json.dumps(result))
'''


def docker(*args):
    return subprocess.check_output(['docker',*args],text=True)


def validation_tree(revision):
    return subprocess.check_output(['git','-C',str(ROOT),'ls-tree','-r',revision,'--',
        'validation','contracts','infrastructure/airflow','runtime'],text=True)


def approved_historical_validation(project, runtime, old_tree, new_tree, old_user, new_user):
    """Apply a protected, exact equivalence to historical DEV workers only."""
    policy=ROOT / 'policies/historical-validation-approval.json'
    if not new_user or old_user != new_user or not policy.is_file() or policy.is_symlink():
        return False
    expected = {
        'project': project['id'],
        'source': project['commit'],
        'runtime': runtime,
        'previous_validation': sha256(old_tree.encode()).hexdigest(),
        'current_validation': sha256(new_tree.encode()).hexdigest(),
        'worker_user': new_user,
    }
    return json.loads(policy.read_text()) == {
        'schema': 1, 'approval': expected,
    }


def observe_dev_proofs(project, runtime, *, preparation_started_at=None):
    try:
        if os.environ.get('AIRFLOW_PROMOTION_PROJECT'):
            return transferred_dev_proofs(project, runtime, preparation_started_at=preparation_started_at)
        return dev_proofs(project, runtime)
    except (ValueError, OSError, KeyError, TypeError, StopIteration, subprocess.SubprocessError):
        return {}


def promotion_requirements(components):
    development = requirements('development', components)
    production = requirements('production', components)
    return {check: set(required) - set(development[check])
            for check, required in production.items() if check.startswith('PRE')}


def missing_dev_checks(components, proofs):
    """Find PRE requirements unique to promotion, using the active catalogue."""
    return [check for check, required in promotion_requirements(components).items() if required - proofs.keys()]


def promotion_run(job):
    repo = authority()['repository']
    expected = {
        'GITHUB_ACTIONS': 'true', 'GITHUB_EVENT_NAME': 'workflow_dispatch',
        'GITHUB_REF': 'refs/heads/main', 'GITHUB_REF_PROTECTED': 'true',
        'GITHUB_REPOSITORY': repo, 'GITHUB_JOB': job,
        'GITHUB_WORKFLOW_REF': f'{repo}/.github/workflows/deploy.yml@refs/heads/main',
    }
    if any(os.environ.get(key) != value for key, value in expected.items()):
        raise ValueError('Private DEV evidence must come from the protected promotion workflow')
    revision = os.environ.get('GITHUB_SHA', '')
    run = os.environ.get('GITHUB_RUN_ID', '')
    attempt = os.environ.get('GITHUB_RUN_ATTEMPT', '')
    if (not re.fullmatch('[0-9a-f]{40}', revision) or os.environ.get('GITHUB_WORKFLOW_SHA') != revision
            or not all(re.fullmatch('[1-9][0-9]*', value) for value in (run, attempt))):
        raise ValueError('Invalid native promotion workflow identity')
    return {'revision': revision, 'run': run, 'attempt': attempt}


def production_manifest(project_id):
    manifest = next((manifest for manifest in load_manifests(target_environment='prd')
                     if manifest['project_id'] == project_id and manifest['enabled']), None)
    if manifest is None:
        raise ValueError('Select a reviewed enabled PRD manifest')
    return manifest


def promotion_subject(manifest, project, runtime):
    if (project['id'], project['repository_slug'], project['commit']) != (
            manifest['project_id'], manifest['repository'], manifest['commit_sha']):
        raise ValueError('Promotion requires the exact source revision and registered repository in DEV')
    lock = project['requirements_lock_sha256']
    if not re.fullmatch('[0-9a-f]{64}', lock) or not re.fullmatch('sha256:[0-9a-f]{64}', runtime):
        raise ValueError('Promotion requires an immutable runtime and lock')
    subject = [manifest, runtime, lock, project['components'], project.get('promotion_artifact_tasks')]
    return hashlib.sha256(json.dumps(subject, sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def export_dev_proofs(project_id):
    run = promotion_run('promotion-dev-proof')
    if not re.fullmatch('[a-z][a-z0-9-]{2,47}', project_id):
        raise ValueError('Select one registered project')
    state = state_root('dev', root=ROOT)
    with (state / 'deploy.lock').open() as lock:
        fcntl.flock(lock, fcntl.LOCK_SH)
        if reviewed_main() != run['revision']:
            raise ValueError('Protected main changed before the DEV observation')
        manifest = production_manifest(project_id)
        receipt = json.loads((state / 'deployments/current.json').read_text())
        if receipt.get('status') != 'PASS' or receipt.get('publication_pending') is not None:
            raise ValueError('DEV rollout and publication must finish first')
        project = next((project for project in receipt['projects'] if project['id'] == project_id), None)
        if not project or not project['enabled']:
            raise ValueError('Project is not enabled in the effective DEV release')
        runtimes = [item for item in project['resource_envelopes'] if item['kind'] == 'runtime']
        if len(runtimes) != 1 or runtimes[0]['id'] != project['runtime_id']:
            raise ValueError('Expected one immutable runtime in the effective DEV release')
        runtime = runtimes[0]['request']['runtime']['image']
        subject = promotion_subject(manifest, project, runtime)
        proofs = dev_proofs(project, runtime)
        if missing_dev_checks(project['components'], proofs):
            raise ValueError('DEV observations do not cover the native promotion requirements')
        # Only check names leave DEV. References to Airflow runs and raw artifacts stay local.
        keys = set().union(*promotion_requirements(project['components']).values())
        return {**run, 'subject': subject, 'checks': sorted(keys), 'observed_at': int(time.time())}


def transferred_dev_proofs(project, runtime, *, preparation_started_at=None):
    if project['environment'] != 'production' or os.environ.get('AIRFLOW_PROMOTION_PROJECT') != project['id']:
        return {}
    run = promotion_run('deploy')
    raw = os.environ.get('AIRFLOW_DEV_PROMOTION_PROOF', '')
    if not raw or len(raw) > 4096:
        return {}
    evidence = json.loads(raw)
    if not isinstance(evidence, dict) or set(evidence) != {*run, 'subject', 'checks', 'observed_at'}:
        return {}
    manifest = production_manifest(project['id'])
    required = set().union(*promotion_requirements(project['components']).values())
    observed_at = evidence.get('observed_at')
    # The protected job receives this envelope before preparation. Rechecking
    # its identity during the same apply must not expire it while staging.
    now = time.time()
    reference_time = now if preparation_started_at is None else preparation_started_at
    if (any(evidence.get(key) != value for key, value in run.items())
            or evidence.get('subject') != promotion_subject(manifest, project, runtime)
            or evidence.get('checks') != sorted(required)
            or type(observed_at) is not int or not observed_at <= reference_time <= now
            or reference_time - observed_at > 900):
        return {}
    reference = f"Protected DEV job in GitHub Actions run {run['run']}, attempt {run['attempt']}"
    return dict.fromkeys(required, reference)


def promotion_tasks(project, dags):
    """Require a reviewed evidence binding for each effective DAG."""
    if 'promotion_artifact_tasks' not in project:
        return None
    tasks = project['promotion_artifact_tasks']
    if not isinstance(tasks, dict) or set(tasks) != set(dags):
        raise ValueError('Artifact producer bindings do not match the effective DEV DAGs')
    # The task artifact layout concatenates the DAG ID and run ID before hashing.
    legacy_dags = [dag for dag, binding in tasks.items()
                   if isinstance(binding, dict) and binding.get('run_key') in ('uuid', 'hex')]
    if any(following.startswith(previous) for previous, following in pairwise(sorted(legacy_dags))):
        raise ValueError('Artifact producer DAG IDs overlap')
    components = set(project['components']) & {'dbt', 'dlt'}
    covered = set()
    explicit_dlt_mode = False
    incremental_producer = False
    for binding in tasks.values():
        if isinstance(binding, dict) and 'verify_tasks' in binding:
            steps = binding['verify_tasks']
            if (binding.keys() != {'verify_tasks'} or not isinstance(steps, list) or not steps
                    or any(not isinstance(step, str) or not TASK_ID.fullmatch(step) for step in steps)
                    or len(set(steps)) != len(steps)):
                raise ValueError('Invalid verification task IDs in promotion bindings')
            continue
        if not isinstance(binding, dict) or binding.get('run_key') not in ('uuid', 'hex', TASK_INSTANCE_RUN_KEY):
            raise ValueError('Invalid native run key in artifact producer bindings')
        mapped = binding.get('run_key') == TASK_INSTANCE_RUN_KEY
        allowed = {'run_key', 'tasks', 'volume', 'checkpoint', 'allow_reuse'} if mapped else {
            'run_key', 'tasks', 'state_subdir', 'dlt_evidence',
        }
        if binding.keys() - allowed:
            raise ValueError('Invalid native run key in artifact producer bindings')
        producers = binding.get('tasks')
        if not isinstance(producers, dict) or not producers or not producers.keys() <= components:
            raise ValueError('Invalid component in artifact producer bindings')
        if any(not isinstance(task, str) or not TASK_ID.fullmatch(task)
               for task in producers.values()):
            raise ValueError('Invalid task ID in artifact producer bindings')
        if 'dlt_evidence' in binding:
            explicit_dlt_mode = True
            if 'dlt' not in producers or binding['dlt_evidence'] not in ('load', 'incremental'):
                raise ValueError('Invalid dlt evidence mode in artifact producer bindings')
        if mapped:
            volume = binding.get('volume')
            dlt_options = {key: binding[key] for key in ('checkpoint', 'allow_reuse') if key in binding}
            if (not isinstance(volume, str) or not re.fullmatch(r'[a-z][a-z0-9_-]*', volume)
                    or (dlt_options and 'dlt' not in producers)
                    or any(type(value) is not bool for value in dlt_options.values())
                    or (dlt_options.get('checkpoint') and dlt_options.get('allow_reuse'))):
                raise ValueError('Invalid task instance evidence binding')
        if 'dlt' in producers:
            incremental_producer |= binding.get('checkpoint', False) if mapped else (
                binding.get('dlt_evidence', 'incremental') == 'incremental'
            )
        if 'state_subdir' in binding:
            state_subdir = binding['state_subdir']
            if ('dlt' not in producers or not isinstance(state_subdir, str)
                    or not re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9_-]*', state_subdir)):
                raise ValueError('Invalid dlt state subdirectory in artifact producer bindings')
        covered.update(producers)
    if covered != components:
        raise ValueError('Artifact producer bindings omit a project component')
    if explicit_dlt_mode and not incremental_producer:
        raise ValueError('Artifact producer bindings require an incremental dlt producer')
    return tasks


def artifact_attempts(producers, tasks):
    attempts = {}
    for component, task_id in producers.items():
        instances = [task for task in tasks if task.get('task_id') == task_id]
        if len(instances) != 1:
            return None
        task = instances[0]
        number = task.get('try_number')
        if task['state'] != 'success' or task.get('map_index') != -1 or type(number) is not int or number < 1:
            return None
        attempts[component] = (task_id, str(number))
    return attempts


def task_instance_attempts(producers, tasks):
    attempts = {}
    for component, task_id in producers.items():
        instances = [task for task in tasks if task.get('task_id') == task_id]
        indices = set()
        attempts[component] = []
        for task in instances:
            index, number = task.get('map_index'), task.get('try_number')
            if (task['state'] != 'success' or type(index) is not int or index < -1 or index in indices
                    or type(number) is not int or number < 1):
                return None
            indices.add(index)
            attempts[component].append((task_id, index, number))
        if not indices or (-1 in indices and len(indices) != 1):
            return None
    return attempts


def evidence_mount(project, dag, volume, policy, worker):
    pid = project['id']
    registered = policy['volumes'][pid][volume]
    target = registered['mount_path']
    declarations = [item['request']['access'] for item in project['resource_envelopes']
                    if item['kind'] == 'access' and item['project_id'] == pid
                    and item['environment'] == 'development' and dag in item['request']['request']['required_by']
                    and item['request']['access'].get('volume') == volume]
    if (len(declarations) != 1 or declarations[0]['type'] != 'volume'
            or declarations[0]['mount_path'] != target or declarations[0]['mode'] != 'rw'
            or registered['mode'] != 'rw' or registered.get('directory_mode') != '0700'):
        raise ValueError('Missing approved private task evidence volume')
    mounts = worker['Mounts']
    matched = [mount for mount in mounts if mount['Destination'] == target]
    if (len(matched) != 1 or matched[0]['Type'] != 'volume' or not matched[0]['RW']
            or matched[0].get('Name') != registered['name']
            or any(mount['Destination'] == target + '/evidence'
                   or mount['Destination'].startswith(target + '/evidence/') for mount in mounts)):
        raise ValueError('Effective DEV worker evidence mount differs from its approval')
    return Path(target)


def inspect_artifacts(worker, script, payload):
    result = subprocess.run(['docker', 'exec', '-i', worker['Id'], 'python', '-c', script],
        input=json.dumps(payload), text=True, capture_output=True, timeout=30, check=True)
    lines = [line[19:] for line in result.stdout.splitlines() if line.startswith('NATIVE_OBSERVATION ')]
    if len(lines) != 1:
        raise ValueError('No native artifact observation')
    return json.loads(lines[0])


def task_instance_evidence(worker, mount, dag, run_id, binding, attempts):
    key = sha256(f'{dag}\0{run_id}'.encode()).hexdigest()
    payload = {'artifacts': str(mount / 'evidence' / key), 'attempts': attempts,
               'checkpoint': binding.get('checkpoint', False), 'allow_reuse': binding.get('allow_reuse', False)}
    observer = Path(__file__).with_name('task_artifact_evidence.py')
    return inspect_artifacts(worker, observer.read_text(), payload)


def dev_proofs(project,runtime):
    """Missing or incompatible observations remain NOT_VERIFIED in the matrix."""
    state=state_root('dev',root=ROOT)
    receipt=json.loads((state/'deployments/current.json').read_text())
    if receipt.get('status')!='PASS':raise ValueError('DEV rollout must finish first')
    current_dev = next(p for p in receipt['projects'] if p['id'] == project['id'])
    current_tree=validation_tree('HEAD')
    if (current_dev['environment']!='development' or not current_dev['enabled']
        or any(current_dev[k]!=project[k] for k in ['commit','repository_slug','requirements_lock_sha256','components'])
        or current_dev.get('promotion_artifact_tasks') != project.get('promotion_artifact_tasks')
        or validation_tree(receipt['manager_commit'])!=current_tree
        or receipt['deployment_checks'][project['id']]['status']!='PASS'):
        raise ValueError('DEV evidence does not match code, dependencies or validation policy')
    config=authority('dev');service=config['execution_profiles'][config['project_profiles'][project['id']]]['service']
    ids=docker('ps','--filter','label=com.docker.compose.project='+compose_project('dev'),
        '--filter','label=com.docker.compose.service='+service,'--format','{{.ID}}').splitlines()
    if len(ids)!=1:raise ValueError('Expected one DEV worker')
    worker=json.loads(docker('inspect',ids[0]))[0]
    hosts={worker['Config']['Hostname']:worker['Image']}
    history=receipt
    # Production grants are checked separately from DEV worker provenance.
    historical_fields = ('repository_slug', 'commit', 'requirements_lock_sha256', 'components', 'resource_requirements')
    for _ in range(32):
        location=history.get('previous_snapshot')
        if not location:break
        path=Path(location)
        if not path.is_absolute():path=ROOT/path
        if not path.exists():break  # Retention can remove historical evidence, never invent a binding.
        path=path.resolve(strict=True)
        if not path.is_relative_to((state/'deployments').resolve()):raise ValueError('Snapshot outside administrative state')
        prior_receipt=path.parent/'receipt.json'
        if not prior_receipt.is_file():break
        history=json.loads(prior_receipt.read_text())
        if history.get('status')!='PASS':break
        old=next((p for p in history['projects'] if p['id']==project['id']),None)
        if (not old or not old.get('enabled') or old.get('environment') != 'development'
            or any(old.get(k) != current_dev[k] for k in historical_fields)
            or old.get('promotion_artifact_tasks') != current_dev.get('promotion_artifact_tasks')):continue
        old_tree=validation_tree(history['manager_commit'])
        model=json.loads(path.read_text())['services'].get(service,{})
        if old_tree!=current_tree and (
            history.get('deployment_checks', {}).get(project['id'], {}).get('status') != 'PASS'
            or not approved_historical_validation(
                project, runtime, old_tree, current_tree, model.get('user'), worker['Config'].get('User')
            )
        ):continue
        if model.get('image')==history.get('worker_images',{}).get(service) and model.get('hostname'):
            hosts[model['hostname']]=model['image']
    base=json.loads(docker('image','inspect',runtime))[0]['RootFS']['Layers']
    compatible=set()
    for host,image in hosts.items():
        try:layers=json.loads(docker('image','inspect',image))[0]['RootFS']['Layers']
        except subprocess.CalledProcessError:continue
        if layers[:len(base)]==base:compatible.add(host)
    api=client(target_environment='dev');refs=[];observations=[]
    dags=[name for name,sha in receipt['observed_versions'].items() if name.startswith(project['id']+'.') and sha==project['commit']]
    if not dags:raise ValueError('No verified DEV DAG inventory')
    bindings = promotion_tasks(current_dev, dags)
    for dag in dags:
        binding = bindings[dag] if bindings is not None else None
        verification = {task: task for task in binding.get('verify_tasks', ())} if binding is not None else {}
        mapped = binding is not None and binding.get('run_key') == TASK_INSTANCE_RUN_KEY
        if mapped:
            mount = evidence_mount(current_dev, dag, binding['volume'], config, worker)
        runs=api('/api/v2/dags/'+dag+'/dagRuns?state=success&limit=100')['dag_runs']
        selected=None
        attempts = {}
        for run in sorted(runs,key=lambda r:r.get('end_date') or '',reverse=True):
            if run['bundle_version']!=project['commit'] or any(v['bundle_version']!=project['commit'] for v in run['dag_versions']):continue
            if verification and run.get('state') != 'success':
                continue
            endpoint='/api/v2/dags/'+dag+'/dagRuns/'+quote(run['dag_run_id'],safe='')
            page=api(endpoint+'/taskInstances?limit=1000');tasks=page['task_instances']
            executed=[task for task in tasks if task['state']=='success']
            if (len(tasks)!=page['total_entries'] or not executed
                or any(task['state'] not in ['success','skipped'] for task in tasks)
                or any(task['hostname'] not in compatible for task in executed)):continue
            if verification:
                if task_instance_attempts(verification, tasks) is None:
                    continue
            elif mapped:
                attempts = task_instance_attempts(binding['tasks'], tasks)
                if attempts is None:
                    continue
                observed = task_instance_evidence(worker, mount, dag, run['dag_run_id'], binding, attempts)
                if 'dlt' in binding['tasks'] and not observed['load']:
                    continue  # This candidate only reused previously committed work.
            elif binding is not None:
                attempts = artifact_attempts(binding['tasks'], tasks)
                if attempts is None:
                    continue
            selected=run;break
        if selected is None:raise ValueError('No successful run with a proved runtime')
        run_id = selected['dag_run_id']
        if verification or mapped:
            if mapped:
                observations.append({key: value for key, value in observed.items() if value})
            refs.append(f'{dag}/{run_id}')
            continue
        namespace_key = dag + run_id if binding is not None else run_id
        components = list(binding['tasks']) if binding is not None else current_dev['components']
        run_key = uuid.uuid5(uuid.NAMESPACE_URL, namespace_key)
        directory = run_key.hex if binding is not None and binding['run_key'] == 'hex' else str(run_key)
        root = str(Path(current_dev['artifact_dir']) / directory)
        state_dir = None
        if 'dlt' in components:
            state_subdir = binding.get('state_subdir', '') if binding is not None else ''
            state_dir = str(Path(current_dev['dlt_state_dir']) / 'development' / state_subdir)
        payload={'artifacts':root,'components':components,'attempts':attempts,'state':state_dir}
        dlt_mode = binding.get('dlt_evidence', 'incremental') if binding is not None else 'incremental'
        if 'dlt' in components:
            payload['dlt_evidence'] = dlt_mode
        observed = inspect_artifacts(worker, ARTIFACTS, payload)
        if ('dbt' in components and not observed.get('dbt', {}).get('tests', 0) > 0
            or 'dlt' in components and not observed.get('incremental' if dlt_mode == 'incremental' else 'load')):
            raise ValueError('Native observation does not cover the required components')
        observations.append(observed)
        refs.append(f'{dag}/{run_id}' if bindings is not None else run_id)
    source = 'DEV API + native artifacts' if observations else 'DEV API'
    ref = source + ': ' + ', '.join(refs)
    proofs={'integration':ref,'regression':'DEV unit validation + '+ref,'quality':ref}
    if 'dbt' in project['components'] and any('dbt' in observed for observed in observations):
        proofs['dbt_quality'] = ref
    if 'dlt' in project['components'] and any('incremental' in observed for observed in observations):
        proofs['incremental'] = ref
    return proofs


if __name__ == '__main__':
    args = argparse.ArgumentParser(description='Export native DEV observations for this protected promotion run')
    args.add_argument('--export-project', required=True)
    proof = export_dev_proofs(args.parse_args().export_project)
    with Path(os.environ['GITHUB_OUTPUT']).open('a') as output:
        output.write('proof=' + json.dumps(proof, separators=(',', ':')) + '\n')
