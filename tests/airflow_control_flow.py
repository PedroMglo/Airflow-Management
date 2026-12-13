"""Isolated native test: branch, timeout and cleanup must not mask failure.

Run only in the network-none validation fixture with its disposable metadata DB.
This is conformance infrastructure, not a deployed consumer DAG.
"""
import json
import os
import subprocess
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path

from airflow.sdk import DAG, TriggerRule, task
from airflow.sdk.exceptions import AirflowFailException

with DAG('validation.control_flow.adversarial',schedule=None,
        start_date=datetime(2026,1,1,tzinfo=UTC),catchup=False,
        default_args={'owner':'platform-validation','retries':0}) as dag:
    @task.branch
    def choose_route():
        return 'take_path'

    @task
    def take_path():
        return 'selected'

    @task
    def skip_path():
        raise AssertionError('The unselected branch must not execute')

    @task(trigger_rule=TriggerRule.NONE_FAILED_MIN_ONE_SUCCESS)
    def join_paths():
        return 'joined'

    @task(execution_timeout=timedelta(seconds=1))
    def exceed_timeout():
        time.sleep(4)

    @task(trigger_rule=TriggerRule.ALL_DONE)
    def clean_fixture():
        return 'cleanup completed without data operations'

    @task(trigger_rule=TriggerRule.ONE_FAILED)
    def detect_failure():
        raise AirflowFailException('A failed upstream task must fail the DagRun')

    chosen=take_path();skipped=skip_path()
    choose_route() >> [chosen,skipped]
    [chosen,skipped] >> join_paths() >> exceed_timeout() >> clean_fixture()
    list(dag.tasks) >> detect_failure()

if __name__=='__main__':
    if os.environ.get('AIRFLOW_HOME')!='/tmp/airflow-control-flow':
        raise RuntimeError('Refuse to run against any non-fixture metadata database')
    run=dag.test()
    output=subprocess.check_output(['airflow','tasks','states-for-dag-run',
        dag.dag_id,run.run_id,'--output','json'],text=True)
    states=None
    decoder=json.JSONDecoder()
    for offset,char in enumerate(output):
        if char!='[':continue
        try:value,_=decoder.raw_decode(output[offset:])
        except ValueError:continue
        if isinstance(value,list) and value and isinstance(value[0],dict) and 'task_id' in value[0]:
            states={v['task_id']:v['state'] for v in value};break
    expected={'choose_route':'success','take_path':'success','skip_path':'skipped',
        'join_paths':'success','exceed_timeout':'failed','clean_fixture':'success','detect_failure':'failed'}
    report={'status':'PASS' if run.state=='failed' and states==expected else 'FAIL',
        'method':'official airflow.sdk DAG.test + native tasks states-for-dag-run',
        'dag_state':run.state,'run_id':run.run_id,'expected':expected,'observed':states}
    Path('/evidence/report.json').write_text(json.dumps(report,indent=2)+'\n')
    print(json.dumps(report))
    if report['status']!='PASS':raise SystemExit(1)
