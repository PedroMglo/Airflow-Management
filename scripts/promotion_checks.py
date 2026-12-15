"""Read actual DEV runs and native artifacts before promoting the same SHA.

No consumer attestation, ingestion, test runner or extra service. Administrative
Docker snapshots bind historical task hostnames to the observed runtime image.
"""
import json
import subprocess
import uuid
from pathlib import Path
from urllib.parse import quote

from airflow_api import client
from platform_environment import compose_project, state_root
from resource_requests import ROOT, authority

from validation.evidence import requirements

ARTIFACTS = r'''
import json,sys
from pathlib import Path
value=json.load(sys.stdin);root=Path(value['artifacts'])
result={}
if 'dbt' in value['components']:
    path=root/'dbt/run_results.json'
    if path.is_symlink() or path.stat().st_size>32*1024*1024:raise ValueError('Invalid native artifact')
    results=json.loads(path.read_text());manifest=json.loads((root/'dbt/manifest.json').read_text())
    rows=results['results'];tests=[row for row in rows if row['unique_id'].startswith('test.')]
    if not tests or not all(row['status'] in ['success','pass'] for row in rows):raise ValueError('Native quality failed')
    if not all(row['unique_id'] in manifest['nodes'] for row in rows):raise ValueError('Artifact mismatch')
    result['dbt']={'invocation_id':results['metadata']['invocation_id'],'tests':len(tests)}
if 'dlt' in value['components']:
    load=json.loads((root/'dlt/load_info.json').read_text())
    if any(package['state']!='loaded' or package.get('has_pending_transitions')
        or any(job['state']!='completed_jobs' or job.get('failed_message') for job in package['jobs'])
        for package in load['load_packages']):raise ValueError('Native load jobs incomplete or failed')
    pipeline_name=load['pipeline']['pipeline_name']
    states=[]
    for path in Path(value['state']).glob('*/state.json'):
        if path.is_symlink():raise ValueError('Linked pipeline state')
        state=json.loads(path.read_text())
        if path.parent.name!=state.get('pipeline_name') or state.get('pipeline_name')!=pipeline_name:continue
        progressed=any(cursor.get('last_value')!=cursor.get('initial_value')
            for source in state.get('sources',{}).values()
            for resource in source.get('resources',{}).values()
            for cursor in resource.get('incremental',{}).values())
        if progressed and state.get('_state_version',0)>=2:states.append(state['pipeline_name'])
    if not states or not (root/'dlt/load_info.json').is_file():raise ValueError('Incremental evidence absent')
    result['incremental']=states
print('NATIVE_OBSERVATION '+json.dumps(result))
'''


def docker(*args):
    return subprocess.check_output(['docker',*args],text=True)


def validation_tree(revision):
    return subprocess.check_output(['git','-C',str(ROOT),'ls-tree','-r',revision,'--',
        'validation','contracts','infrastructure/airflow','runtime'],text=True)


def observe_dev_proofs(project, runtime):
    try:
        return dev_proofs(project, runtime)
    except (ValueError, OSError, KeyError, TypeError, StopIteration, subprocess.SubprocessError):
        return {}


def missing_dev_checks(components, proofs):
    """Find PRE requirements unique to promotion, using the active catalogue."""
    development = requirements('development', components)
    production = requirements('production', components)
    return [
        check for check, required in production.items()
        if check.startswith('PRE') and (set(required) - set(development[check])) - proofs.keys()
    ]


def dev_proofs(project,runtime):
    """Missing or incompatible observations remain NOT_VERIFIED in the matrix."""
    state=state_root('dev',root=ROOT)
    receipt=json.loads((state/'deployments/current.json').read_text())
    if receipt.get('status')!='PASS':raise ValueError('DEV rollout must finish first')
    current_dev = next(p for p in receipt['projects'] if p['id'] == project['id'])
    if (current_dev['environment']!='development' or not current_dev['enabled']
        or any(current_dev[k]!=project[k] for k in ['commit','repository_slug','requirements_lock_sha256','components'])
        or validation_tree(receipt['manager_commit'])!=validation_tree('HEAD')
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
            or validation_tree(history['manager_commit'])!=validation_tree('HEAD')):continue
        model=json.loads(path.read_text())['services'].get(service,{})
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
    for dag in dags:
        runs=api('/api/v2/dags/'+dag+'/dagRuns?state=success&limit=100')['dag_runs']
        selected=None
        for run in sorted(runs,key=lambda r:r.get('end_date') or '',reverse=True):
            if run['bundle_version']!=project['commit'] or any(v['bundle_version']!=project['commit'] for v in run['dag_versions']):continue
            endpoint='/api/v2/dags/'+dag+'/dagRuns/'+quote(run['dag_run_id'],safe='')
            page=api(endpoint+'/taskInstances?limit=1000');tasks=page['task_instances']
            executed=[task for task in tasks if task['state']=='success']
            if (len(tasks)!=page['total_entries'] or not executed
                or any(task['state'] not in ['success','skipped'] for task in tasks)
                or any(task['hostname'] not in compatible for task in executed)):continue
            selected=run;break
        if selected is None:raise ValueError('No successful run with a proved runtime')
        root=str(Path(current_dev['artifact_dir'])/str(uuid.uuid5(uuid.NAMESPACE_URL,selected['dag_run_id'])))
        payload={'artifacts':root,'components':current_dev['components'],
            'state':str(Path(current_dev['dlt_state_dir'])/'development') if 'dlt' in current_dev['components'] else None}
        result=subprocess.run(['docker','exec','-i',worker['Id'],'python','-c',ARTIFACTS],
            input=json.dumps(payload),text=True,capture_output=True,timeout=30,check=True)
        lines=[line[19:] for line in result.stdout.splitlines() if line.startswith('NATIVE_OBSERVATION ')]
        if len(lines)!=1:raise ValueError('No native artifact observation')
        observations.append(json.loads(lines[0]));refs.append(selected['dag_run_id'])
    ref='DEV API + native artifacts: '+', '.join(refs)
    proofs={'integration':ref,'regression':'DEV unit validation + '+ref,'quality':ref}
    if 'dbt' in project['components'] and all(o.get('dbt',{}).get('tests',0)>0 for o in observations):proofs['dbt_quality']=ref
    if 'dlt' in project['components'] and all(o.get('incremental') for o in observations):proofs['incremental']=ref
    return proofs
