"""Central native SMTP notifier configuration; no custom delivery engine."""
import json
import os
from pathlib import Path

import yaml

ALERTS=Path('/opt/airflow/policies/alerts.yml')
SMTP=Path('/run/airflow-secrets/platform-smtp.json')


def configure_smtp():
    # Called at control-process startup, never during DAG parsing.
    if not SMTP.is_file():return False
    value=json.loads(SMTP.read_text()).get('platform_smtp',{})
    if not value.get('password'):return False
    extra=value.get('extra',{})
    allowed={'from_email','disable_ssl','disable_tls','timeout','retry_limit'}
    if (value.get('conn_type')!='smtp' or value.get('host')!='smtp.gmail.com'
        or value.get('port')!=587 or extra.get('disable_ssl') is not True
        or extra.get('disable_tls') is not False or set(extra)-allowed):
        raise ValueError('SMTP must use the approved Gmail STARTTLS configuration')
    # Bound notification cost without retrying already completed data work.
    value['extra']={**extra,'timeout':10,'retry_limit':0}
    # Official EnvVarSecretsBackend; present only in control processes, never
    # configured in Docker environment metadata or passed to consumer workers.
    os.environ['AIRFLOW_CONN_PLATFORM_SMTP']=json.dumps(value)
    return True


def failure_notifier(project):
    if not ALERTS.is_file():return None
    policy=yaml.safe_load(ALERTS.read_text())
    profile=policy['profiles'][project.get('criticality','low')]
    channel=profile.get('channel')
    if not channel:return None
    from airflow.providers.smtp.notifications.smtp import SmtpNotifier
    return SmtpNotifier(smtp_conn_id=channel['connection_id'],to=channel['to'],
        subject='[Airflow]['+project.get('criticality','low')+'] DAG falhou: {{ dag.dag_id }}',
        html_content='<p>Projeto: '+project['id']+'</p><p>DAG: {{ dag.dag_id | e }}</p>'
            '<p>Run: {{ dag_run.run_id | e }}</p><p>Estado: failed.</p>'
            '<p>Consulta os logs oficiais do Airflow. O alerta não inclui payloads, SQL ou credenciais.</p>')


def apply_failure_notifier(dag,project):
    notifier=failure_notifier(project)
    if notifier is None:return
    callbacks=dag.on_failure_callback or []
    if not isinstance(callbacks,list):callbacks=[callbacks]
    if not any(getattr(c,'smtp_conn_id',None)=='platform_smtp' for c in callbacks):
        dag.on_failure_callback=[*callbacks,notifier]
    # SDK 3.4 computes this public field only at construction. Cluster Policies
    # run afterwards, so synchronise it with the public callback attribute.
    dag.has_on_failure_callback=bool(dag.on_failure_callback)
