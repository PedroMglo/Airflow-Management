"""Native callback outage fixture, network-none and no real credentials."""
import json
import os
import subprocess
from datetime import UTC, datetime
from pathlib import Path

from airflow.providers.smtp.notifications.smtp import SmtpNotifier
from airflow.sdk import DAG, task
from airflow.sdk.exceptions import AirflowFailException

# Closed loopback port, disposable credential-free native Connection.
os.environ['AIRFLOW_CONN_VALIDATION_SMTP']=json.dumps({'conn_type':'smtp',
    'host':'127.0.0.1','port':9,'extra':{'disable_ssl':True,'disable_tls':True,
    'timeout':1,'retry_limit':0,'from_email':'fixture@example.invalid'}})
notifier=SmtpNotifier(smtp_conn_id='validation_smtp',to='fixture@example.invalid',
    subject='Isolated failed callback fixture',html_content='No data or credentials')
with DAG('validation.alerts.channel_failure',schedule=None,
    start_date=datetime(2026,1,1,tzinfo=UTC),catchup=False,
    default_args={'owner':'platform-validation','retries':0},
    on_failure_callback=notifier) as dag:
    @task
    def fail_probe():
        raise AirflowFailException('Synthetic terminal failure; no data operations')
    fail_probe()

if __name__=='__main__':
    if os.environ.get('AIRFLOW_HOME')!='/tmp/airflow-alert-fixture':
        raise RuntimeError('Only disposable fixture metadata is allowed')
    run=dag.test()
    output=subprocess.check_output(['airflow','tasks','states-for-dag-run',dag.dag_id,run.run_id,'--output','json'],text=True)
    observed=None;decoder=json.JSONDecoder()
    for i,c in enumerate(output):
        if c!='[':continue
        try:value,_=decoder.raw_decode(output[i:])
        except ValueError:continue
        if isinstance(value,list) and value and isinstance(value[0],dict) and 'task_id' in value[0]:
            observed=value;break
    report={'status':'PASS' if run.state=='failed' and observed and len(observed)==1 and observed[0]['state']=='failed' else 'FAIL',
        'dag_state':run.state,'run_id':run.run_id,'tasks':observed,
        'scope':'Official SMTP notifier fails on closed loopback port; native DAG remains failed. No data tasks or real credentials.'}
    Path('/evidence/report.json').write_text(json.dumps(report,indent=2)+'\n')
    if report['status']!='PASS':raise SystemExit(1)
