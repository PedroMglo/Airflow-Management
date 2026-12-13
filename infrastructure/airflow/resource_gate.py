"""Native Pool routing and pre_execute guard for trusted platform projects.

Neither this hook, Pools nor Cluster Policies sandbox arbitrary DAG authors.
The worker reads manager-owned state on a read-only mount, including expiry.
"""
import json
import socket
from datetime import UTC, datetime
from pathlib import Path

STATUS=Path('/opt/airflow/authorization/resources.json')
TAG_TYPES={'connection':'connections','runtime':'runtimes','resource':'resources','access':'access','security_exception':'security'}


def pending_resources(dag_id,project,states,now=None,*,worker=False):
    now=now or datetime.now(UTC)
    pending=[]
    for request in project.get('resource_requirements',[]):
        if dag_id not in request['required_by']:continue
        key=project['id']+':'+request['kind']+':'+request['id']
        state=states.get('resources',{}).get(key,{})
        valid=(state.get('status')=='VERIFIED' and state.get('request_sha256')==request['request_sha256']
            and state.get('project_id')==project['id'])
        for field in ['expires_at','verified_until']:
            if state.get(field):
                try:valid=valid and datetime.fromisoformat(state[field])>now
                except (ValueError,TypeError):valid=False
        if worker and state.get('worker_hostname') and state['worker_hostname']!=socket.gethostname():
            valid=False
        if not valid:pending.append(request)
    return pending


def read_states():
    try:return json.loads(STATUS.read_text())
    except (OSError,ValueError):return {}


def gate_pool(project_id):
    return project_id.replace('-','_')+'_resources_pending'


def apply_gate(dag,project,states):
    pending=pending_resources(dag.dag_id,project,states)
    tags=set(dag.tags or [])-{kind+':pending' for kind in TAG_TYPES.values()}
    tags.discard('deployment:disabled')
    tags.update(TAG_TYPES[item['kind']]+':pending' for item in pending)
    if not project.get('enabled',True):tags.add('deployment:disabled')
    if pending or not project.get('enabled',True):
        for task in dag.tasks:
            task.pool=gate_pool(project['id'])
            task.pool_slots=1
    dag.tags=sorted(tags)
    return pending


def project_for(dag_id):
    from platform_policy import APPROVALS
    projects=json.loads(APPROVALS.read_text())['projects']
    return next((p for p in projects if dag_id.startswith(p['id']+'.')),None)


def task_instance_mutation_hook(task_instance):
    project=project_for(task_instance.dag_id)
    if project and (not project.get('enabled',True) or pending_resources(task_instance.dag_id,project,read_states())):
        task_instance.pool=gate_pool(project['id'])
        task_instance.pool_slots=1


def assert_resources_ready(context):
    """Official BaseOperator pre_execute hook. Exceptions stop actual task execution.

Callbacks on_execute swallow errors in Airflow3.4.1 and are NOT used as a gate.
This check also covers previously queued tasks and expiry between parse/execution.
"""
    from airflow.sdk.exceptions import AirflowFailException
    dag_id=context['dag'].dag_id
    project=project_for(dag_id)
    if project is None:
        raise AirflowFailException('Project is not registered by the manager')
    if not project.get('enabled',True):
        raise AirflowFailException('Project deployment is administratively disabled')
    pending=pending_resources(dag_id,project,read_states(),worker=True)
    if pending:
        raise AirflowFailException('Required resources pending/revoked/expired: '+', '.join(item['kind']+':'+item['id'] for item in pending))
