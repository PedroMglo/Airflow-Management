"""Run official Airflow CLI parsing inside a bounded, credential-free container."""
import argparse
import json
import subprocess
from pathlib import Path

CHECK = r'''
set -e
if ! airflow db migrate >/tmp/migration.log 2>&1; then cat /tmp/migration.log >&2; exit 1; fi
set +e
airflow dags list --local -B candidate --output json > /tmp/dags.json
first=$?
airflow dags list-import-errors --local -B candidate --output json > /tmp/import-errors.json
second=$?
set -e
python - "$first" "$second" <<'PYCODE'
import json,sys
from pathlib import Path
try:
    dags=json.loads(Path('/tmp/dags.json').read_text())
    errors=json.loads(Path('/tmp/import-errors.json').read_text())
except (ValueError,OSError) as exc:
    print(json.dumps({'status':'FAIL','reason':str(exc),
        'listing':Path('/tmp/dags.json').read_text()[-2000:],
        'errors':Path('/tmp/import-errors.json').read_text()[-2000:]}));raise SystemExit(1)
status='PASS' if dags and not errors and sys.argv[1:] == ['0','0'] else 'FAIL'
print(json.dumps({'status':status,'dags':dags,'import_errors':errors}))
raise SystemExit(status=='FAIL')
PYCODE
'''


# Each invocation has a fresh filesystem. Never run these tests in the manager.
UNIT = r'''
cd /candidate/airflow || exit 1
python -B - <<'PYCODE'
import unittest
suite = unittest.defaultTestLoader.discover("tests/unit")
result = unittest.TextTestRunner().run(suite)
raise SystemExit(0 if result.wasSuccessful() and result.testsRun > len(result.skipped) else 1)
PYCODE
'''


def isolated(project,image,script,*,approved=None):
    from scripts.platform_environment import runtime_uid

    command=['docker','run','--rm','--network','none','--read-only',
             '--tmpfs','/tmp:rw,size=512m','--cap-drop','ALL','--security-opt','no-new-privileges',
             '--memory','1g','--cpus','2','--pids-limit','128','--user',f'{runtime_uid()}:0','--entrypoint','bash']
    if approved is not None:
        path=Path(approved)
        if path.is_symlink() or not path.is_file():raise ValueError('Regular manager-owned candidate index required')
        command+=['-v',str(path.resolve())+':/opt/airflow/runtime-config/approved.json:ro,z']
    if project is not None:
        command+=['-v',str(Path(project).resolve())+':/candidate:ro,z']
    # The entrypoint is intentionally bypassed in this sandbox. Provide a
    # non-sensitive identity for the arbitrary UID (getpass.getuser in CLI).
    settings={'HOME':'/tmp','USER':'airflow-validation','LOGNAME':'airflow-validation',
              'AIRFLOW_HOME':'/tmp/airflow','AIRFLOW__DATABASE__SQL_ALCHEMY_CONN':'sqlite:////tmp/validate.db',
              'AIRFLOW__CORE__LOAD_EXAMPLES':'false','AIRFLOW__CORE__DAG_IGNORE_FILE_SYNTAX':'glob',
              'AIRFLOW__OPENLINEAGE__DISABLED':'true'}
    if approved is not None:
        from workload import public_connections
        index=json.loads(Path(approved).read_text())
        settings.update(public_connections(index['projects']))
        settings['AIRFLOW_MANAGEMENT_PROJECT_INDEX']='/opt/airflow/runtime-config/approved.json'
    if project is not None:
        settings['AIRFLOW__DAG_PROCESSOR__DAG_BUNDLE_CONFIG_LIST']=json.dumps([{'name':'candidate','classpath':'airflow.dag_processing.bundles.local.LocalDagBundle','kwargs':{'path':'/candidate/airflow'}}])
    for key,value in settings.items():command+=['-e',key+'='+value]
    return subprocess.run(command+[image,'-c',script],capture_output=True,text=True,timeout=90,check=False)


def parse(project,image,*,approved=None):
    result=isolated(project,image,CHECK,approved=approved)
    lines=result.stdout.splitlines()
    report=next((json.loads(x) for x in reversed(lines) if x.startswith('{"status"')),None)
    if report is None:report={'status':'FAIL','reason':'No official parser report','stderr':result.stderr[-3000:]}
    if result.returncode:report['status']='FAIL'
    return report


if __name__=='__main__':
    import sys

    sys.path.insert(0,str(Path(__file__).resolve().parents[2]))
    parser=argparse.ArgumentParser()
    parser.add_argument('project')
    parser.add_argument('--image',required=True)
    parser.add_argument('--report')
    args=parser.parse_args()
    report=parse(args.project,args.image)
    text=json.dumps(report,indent=2)+'\n'
    if args.report:Path(args.report).write_text(text)
    print(text)
    raise SystemExit(report['status']=='FAIL')
