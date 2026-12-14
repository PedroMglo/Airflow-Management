"""One compliance rule implementation for official Cluster Policies and isolated CI.

Applies to trusted authors; neither static validation nor policies are a sandbox.
"""
import json
import os
import re
from pathlib import Path

APPROVALS = Path(os.environ.get('AIRFLOW_MANAGEMENT_PROJECT_INDEX',str(Path(__file__).with_name('approved.json'))))


def dag_violations(dag, approvals):
    errors = []
    match = next((p for p in approvals['projects'] if dag.dag_id.startswith(p['id']+'.')), None)
    if match is None:
        return ['DAG ID must start with an authorized project ID and domain']
    if not match.get('enabled',True):return ['Project deployment is administratively disabled']
    parts = dag.dag_id.split('.')
    if len(parts) != 3 or not all(re.fullmatch('[a-z][a-z0-9_-]*', p) for p in parts):
        errors.append('DAG ID must be project.domain.operation')
    tags = set(dag.tags or [])
    for tag in [f"project:{match['id']}", f"domain:{parts[1]}", 'criticality:'+match.get('criticality','low')]:
        if tag not in tags:
            errors.append('Missing tag '+tag)
    if not any('type:'+kind in tags for kind in match.get('dag_types',['ingestion','transformation','maintenance','monitoring','conformance'])):
        errors.append('Missing authorized type tag')
    if not dag.description or not dag.doc_md:
        errors.append('Description and doc_md required')
    if dag.start_date is None or dag.start_date.tzinfo is None:
        errors.append('Timezone-aware deterministic start_date required')
    if dag.catchup:
        errors.append('catchup requires an approved backfill exception')
    if dag.max_active_runs > match.get('max_active_runs',1):
        errors.append('max_active_runs exceeds authorization')
    if dag.dagrun_timeout is None:
        errors.append('dagrun_timeout required')
    for task in dag.tasks:
        if not task.owner or task.owner == 'airflow':
            errors.append(task.task_id+': explicit owner required')
        if task.pool not in match['allowed_pools']:
            errors.append(task.task_id+': unauthorized Pool '+str(task.pool))
        if task.execution_timeout is None or task.execution_timeout.total_seconds() > match.get('max_task_seconds',600):
            errors.append(task.task_id+': execution_timeout missing or exceeds authorization')
        if task.retries is None or task.retries < 0 or task.retries > 3:
            errors.append(task.task_id+': retries must be 0..3')
        if task.retry_delay.total_seconds() < 1:
            errors.append(task.task_id+': retry_delay must be positive')
        for name in ['conn_id','postgres_conn_id','http_conn_id']:
            value = getattr(task,name,None)
            if value and value not in match['allowed_connections']:
                errors.append(task.task_id+': unauthorized Connection '+str(value))
        # Enforce declared public APIs only. User code is not made safe by this check.
        if task.trigger_rule in ['all_done','always'] and task.outlets:
            errors.append(task.task_id+': success Assets cannot be published with all_done/always')
    return errors


def dag_policy(dag):
    from airflow.exceptions import AirflowClusterPolicyViolation
    approvals = json.loads(APPROVALS.read_text())
    errors = dag_violations(dag,approvals)
    if errors:
        raise AirflowClusterPolicyViolation('; '.join(errors))
    project = next(p for p in approvals['projects'] if dag.dag_id.startswith(p['id']+'.'))
    from airflow.sdk import get_parsing_context
    from resource_gate import apply_gate, assert_resources_ready, read_states
    # Airflow 3.4.1 loads the bundle again with the target task context on
    # Python workers. Cover mapped tasks and consumer-supplied pre_execute.
    target = get_parsing_context()
    if target.task_id is not None and target.dag_id == dag.dag_id:
        assert_resources_ready({"dag": dag})
    for task in dag.tasks:
        if project.get('execution_queue'):task.queue=project['execution_queue']
    apply_gate(dag, project, read_states())
    from platform_alerts import apply_failure_notifier
    apply_failure_notifier(dag,project)
