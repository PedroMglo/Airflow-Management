"""Run inside an immutable image, without network, secrets or consumer resources.

Produces installed-version/embedded-lock evidence; all temporary data is synthetic.
Usage: python /check/runtime_identity.py (TMPDIR must be a writable scratch dir).
"""
import hashlib
import json
import re
import subprocess
import sys
import tempfile
from pathlib import Path

ENVS={
    'airflow':sys.executable,
    'dbt':'/opt/airflow/runtimes/casa-inteligente/bin/python',
    'dlt':'/opt/airflow/runtimes/casa-inteligente-dlt/bin/python',
}
INVENTORY='import importlib.metadata as m,json; print(json.dumps({d.metadata["Name"].lower().replace("_","-"):d.version for d in m.distributions()}))'
DLT=r'''
import json,sys
from pathlib import Path
import dlt
from dlt.common import json as dlt_json
assert dlt_json._impl_name == 'simplejson', dlt_json._impl_name
root=Path(sys.argv[1])
@dlt.resource(name='synthetic_probe',primary_key='id',write_disposition='append')
def rows(values,cursor=dlt.sources.incremental('updated_at',initial_value=0)):
    yield from values
pipeline=dlt.pipeline(pipeline_name='platform_runtime_probe',pipelines_dir=str(root/'state'),destination='filesystem',dataset_name='synthetic_runtime_probe')
values=[{'id':1,'updated_at':1},{'id':2,'updated_at':2}]
first=pipeline.run(rows(values),loader_file_format='jsonl')
first.raise_on_failed_jobs()
second=pipeline.run(rows(values+[{'id':3,'updated_at':3}]),loader_file_format='jsonl')
second.raise_on_failed_jobs()
# The official incremental state must advance; a repeated window must be empty.
third=pipeline.run(rows(values+[{'id':3,'updated_at':3}]),loader_file_format='jsonl')
third.raise_on_failed_jobs()
assert not third.loads_ids, third.loads_ids
assert first.loads_ids and second.loads_ids
print(json.dumps({'backend':dlt_json._impl_name,'initial_load':True,'incremental_load':True,'same_window_no_load':True}))
'''


def main():
    report={'python':sys.version,'environments':{}}
    for scope,python in ENVS.items():
        check=subprocess.run([python,'-m','pip','check'],capture_output=True,text=True,check=True)
        inventory=json.loads(subprocess.check_output([python,'-c',INVENTORY],text=True))
        path=Path('/tmp')/(scope+'.lock');content=path.read_bytes()
        pins=dict(re.findall(r'^([A-Za-z0-9._-]+)==([^\s]+)',content.decode(),re.MULTILINE))
        mismatches={name:{'expected':version,'installed':inventory.get(name.lower().replace('_','-'))}
                    for name,version in pins.items() if inventory.get(name.lower().replace('_','-'))!=version}
        if mismatches:raise RuntimeError('Embedded lock mismatch: '+json.dumps(mismatches))
        report['environments'][scope]={'lock_sha256':hashlib.sha256(content).hexdigest(),
            'locked_packages':len(pins),'pip_check':check.stdout.strip(),'installed':inventory}
    with tempfile.TemporaryDirectory(prefix='runtime-probe-') as tmp:
        import os
        env={**os.environ,'DLT_USE_JSON':'simplejson','RUNTIME__DLTHUB_TELEMETRY':'false',
             'DESTINATION__FILESYSTEM__BUCKET_URL':str(Path(tmp)/'destination')}
        result=subprocess.run([ENVS['dlt'],'-c',DLT,tmp],env=env,capture_output=True,text=True,check=True)
        report['dlt_synthetic']=json.loads(result.stdout.splitlines()[-1])
        dbt=Path(tmp)/'dbt';dbt.mkdir()
        (dbt/'models').mkdir()
        (dbt/'models/probe.sql').write_text('select 1 as synthetic_id\n')
        (dbt/'dbt_project.yml').write_text('name: platform_runtime_probe\nversion: "1.0"\nconfig-version: 2\nprofile: platform_runtime_probe\n')
        (dbt/'profiles.yml').write_text('platform_runtime_probe:\n  target: isolated\n  outputs:\n    isolated:\n      type: postgres\n      host: localhost\n      port: 1\n      user: synthetic\n      password: synthetic\n      dbname: synthetic\n      schema: synthetic\n      threads: 1\n')
        subprocess.run([str(Path(ENVS['dbt']).with_name('dbt')),'parse','--no-partial-parse',
                        '--no-use-colors','--project-dir',str(dbt),'--profiles-dir',str(dbt)],
                       env={**os.environ,'DBT_SEND_ANONYMOUS_USAGE_STATS':'false'},capture_output=True,text=True,check=True)
        manifest=json.loads((dbt/'target/manifest.json').read_text())
        assert 'model.platform_runtime_probe.probe' in manifest['nodes']
        report['dbt_synthetic']={'parse':'PASS','database_contacted':False,'models':1}
    print(json.dumps(report,indent=2))


if __name__=='__main__':main()
