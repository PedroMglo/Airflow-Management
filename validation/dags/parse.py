"""Run official Airflow CLI parsing inside a bounded, credential-free container."""
import argparse
import json
import re
import subprocess
from itertools import pairwise
from pathlib import Path
from uuid import uuid4

DAG_PARSE_TIMEOUT_SECONDS = 240

CHECK = r'''
set -e
phase() { printf 'DAG_PARSE_PHASE %s %s\n' "$1" "$SECONDS" >&2; }
phase migrate
if ! airflow db migrate >/tmp/migration.log 2>&1; then cat /tmp/migration.log >&2; exit 1; fi
set +e
phase list-dags
airflow dags list --local -B candidate --output json > /tmp/dags.json
first=$?
phase list-import-errors
airflow dags list-import-errors --local -B candidate --output json > /tmp/import-errors.json
second=$?
phase complete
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


def phase_marks(stderr):
    if isinstance(stderr, bytes):
        stderr = stderr.decode("utf-8", "replace")
    return [
        (phase, int(elapsed))
        for phase, elapsed in re.findall(
            r"^DAG_PARSE_PHASE (migrate|list-dags|list-import-errors|complete) ([0-9]+)$",
            stderr or "", re.MULTILINE,
        )
    ]


def isolated(project,image,script,*,approved=None,timeout=90):
    from scripts.platform_environment import runtime_uid

    container = 'airflow-validation-' + uuid4().hex
    command=['docker','run','--rm','--name',container,'--network','none','--read-only',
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
    try:
        return subprocess.run(command+[image,'-c',script],capture_output=True,text=True,timeout=timeout,check=False)
    except subprocess.TimeoutExpired as error:
        # Killing the Docker client does not guarantee its container exited.
        try:
            cleanup = subprocess.run(
                ['docker', 'rm', '--force', container], capture_output=True, text=True, timeout=15, check=False,
            )
            clean = cleanup.returncode == 0 or f'No such container: {container}' in cleanup.stderr
        except (OSError, subprocess.TimeoutExpired):
            clean = False
        marks = phase_marks(error.stderr)
        phase, elapsed = marks[-1] if marks else ('startup', 0)
        state = 'confirmed' if clean else 'unconfirmed'
        raise TimeoutError(
            f'Isolated validation exceeded {timeout}s during {phase} (phase started at {elapsed}s). '
            f'Cleanup {state} for {container}.'
        ) from None


def parse(project,image,*,approved=None):
    result=isolated(project,image,CHECK,approved=approved,timeout=DAG_PARSE_TIMEOUT_SECONDS)
    lines=result.stdout.splitlines()
    report=next((json.loads(x) for x in reversed(lines) if x.startswith('{"status"')),None)
    if report is None:report={'status':'FAIL','reason':'No official parser report','stderr':result.stderr[-3000:]}
    if result.returncode:report['status']='FAIL'
    marks = phase_marks(result.stderr)
    report['phase_seconds'] = {name: end - start for (name, start), (_, end) in pairwise(marks)}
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
