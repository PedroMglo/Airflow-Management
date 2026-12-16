"""Native Pool routing and pre_execute guard for trusted platform projects.

Neither this hook, Pools nor Cluster Policies sandbox arbitrary DAG authors.
The worker reads manager-owned state on a read-only mount, including expiry.
"""
import json
import os
import socket
from datetime import UTC, datetime
from pathlib import Path

STATUS=Path('/opt/airflow/authorization/resources.json')
MAINTENANCE_FILENAME = 'project-maintenance.json'
TAG_TYPES={'connection':'connections','runtime':'runtimes','resource':'resources','access':'access','security_exception':'security'}


def read_maintenance(path):
    try:
        value = json.loads(path.read_text())
    except FileNotFoundError:
        return {}
    if not isinstance(value, dict) or value.get('schema') != 1 or not isinstance(value.get('projects'), dict):
        raise ValueError('Malformed project maintenance journal')
    projects = value['projects']
    if any(not isinstance(item, dict) or item.get('phase') not in ('closing', 'held', 'opening', 'released')
           for item in projects.values()):
        raise ValueError('Malformed project maintenance phase')
    return projects


def maintenance_blocks(project_id):
    try:
        project = read_maintenance(STATUS.with_name(MAINTENANCE_FILENAME)).get(project_id)
    except (OSError, ValueError):
        return True
    return project is not None and project['phase'] in ('closing', 'held')


def project_enabled(project,states):
    return project.get('enabled',True) is True and states.get('projects',{}).get(project['id'],{}).get('enabled',False) is True


def worker_boot_id():
    return Path('/proc/sys/kernel/random/boot_id').read_text().strip()+':'+Path('/proc/1/stat').read_text().rsplit(')',1)[1].split()[19]


def pending_resources(dag_id,project,states,now=None,*,worker=False):
    now=now or datetime.now(UTC)
    pending=[]
    for request in project.get('resource_requirements',[]):
        scoped_exception=(project.get('environment') in {'development','production'}
                          and request['kind']=='security_exception')
        if dag_id not in request['required_by']:
            if scoped_exception:
                pending.append(request)
            continue
        key=project['id']+':'+request['kind']+':'+request['id']
        state=states.get('resources',{}).get(key,{})
        valid=(state.get('status')=='VERIFIED' and state.get('request_sha256')==request['request_sha256']
            and state.get('project_id')==project['id']
            and state.get('environment','conformance')==project.get('environment','conformance'))
        if scoped_exception and not state.get('expires_at'):
            valid=False
        for field in ['expires_at','verified_until']:
            if state.get(field):
                try:valid=valid and datetime.fromisoformat(state[field])>now
                except (ValueError,TypeError):valid=False
        if worker and state.get('worker_hostname') and state['worker_hostname']!=socket.gethostname():
            valid=False
        if worker and state.get('network_namespace')!=os.readlink('/proc/self/ns/net'):
            valid=False  # Docker restart may keep its hostname but replace its netns/ACL.
        if worker and state.get('worker_boot_id')!=worker_boot_id():
            valid=False  # Reverify controls even if Docker preserves its network sandbox.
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
    if not project_enabled(project,states):tags.add('deployment:disabled')
    if pending or not project_enabled(project,states):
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
    states=read_states()
    if project and (not project_enabled(project,states) or pending_resources(task_instance.dag_id,project,states)):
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
    if maintenance_blocks(project['id']):
        raise AirflowFailException('Project is in administrative maintenance')
    states=read_states()
    if not project_enabled(project,states):
        raise AirflowFailException('Project deployment is administratively disabled')
    pending=pending_resources(dag_id,project,states,worker=True)
    if pending:
        raise AirflowFailException('Required resources pending/revoked/expired: '+', '.join(item['kind']+':'+item['id'] for item in pending))


def task_policy(task):
    """Check again at execution without replacing operator-specific behavior."""
    original = getattr(task, "pre_execute", None)
    if original is None:
        # Mapped operators become concrete after policy application. Worker
        # parsing checks these with the task's own DAG identity (see dag_policy).
        return
    if getattr(original, "_platform_checked", None) is task_policy:
        return

    def checked(context):
        assert_resources_ready(context)
        # The SDK may shallow-copy an operator before rendering templates.
        # Invoke its original method on that execution copy.
        if getattr(original, "__self__", None) is task and hasattr(original, "__func__"):
            return original.__func__(context["task"], context)
        return original(context)

    checked._platform_checked = task_policy
    task.pre_execute = checked
