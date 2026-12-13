"""Administrative Project Contract v1 validation using JSON Schema and AST checks.

Static checks are compliance checks for trusted authors, never a sandbox.
Official Airflow parsing/Cluster Policies are a separate required gate.
"""
import argparse
import ast
import hashlib
import json
import re
from pathlib import Path

import yaml
from jsonschema import Draft202012Validator

from validation.governance import load as load_contract

ROOT = Path(__file__).resolve().parents[1]
BASE_DIRS = ['dags/ingestion', 'dags/transformation', 'dags/maintenance',
             'dags/monitoring', 'scripts', 'tests/unit', 'tests/integration', 'tests/dags', 'docs']
BASE_FILES = ['project.yml', 'README.md', '.airflowignore', 'requirements.txt',
              'requirements.lock', 'docs/architecture.md', 'docs/data_dictionary.md', 'docs/runbook.md']
COMPONENT_DIRS = {
    'dlt': ['dlt/.dlt', 'dlt/sources', 'dlt/pipelines'],
    'dbt': ['dbt/models/staging', 'dbt/models/intermediate', 'dbt/models/marts',
            'dbt/macros', 'dbt/snapshots', 'dbt/seeds', 'dbt/tests', 'dbt/analyses'],
}
COMPONENT_FILES = {'dlt': ['dlt/.dlt/config.toml', 'dlt/README.md'], 'dbt': ['dbt/dbt_project.yml']}
FORBIDDEN_IMPORTS = ('airflow.models', 'airflow.settings', 'airflow.utils.session',
                     'airflow.decorators', 'airflow.operators')


def check_project(path, approval=None):
    project = Path(path).resolve()
    root = project/'airflow' if (project/'airflow').is_dir() else project
    results = []
    def record(rule, ok, reason):
        results.append({'requirement':rule, 'status':'PASS' if ok else 'FAIL', 'reason':reason})
    try:
        manifest = load_contract((root/'project.yml').read_text(encoding='utf-8'))
        schema = json.loads((ROOT/'contracts/v1/project.schema.json').read_text())
        Draft202012Validator.check_schema(schema)
        errors = sorted(Draft202012Validator(schema).iter_errors(manifest), key=lambda x:str(x.path))
        record('CONTRACT-01', not errors, '; '.join(x.message for x in errors) or 'JSON Schema2020-12 valid')
        if errors:return results
    except (OSError, ValueError, yaml.YAMLError) as exc:
        record('CONTRACT-01', False, str(exc))
        return results
    for name in BASE_DIRS:
        record('STRUCT-01', (root/name).is_dir(), 'directory '+name)
    for name in BASE_FILES:
        record('STRUCT-01', (root/name).is_file(), 'file '+name)
    for component in ['dlt','dbt']:
        if component not in manifest['components']:
            results.append({'requirement':'STRUCT-02','status':'NOT APPLICABLE','reason':component+' inactive'})
            continue
        for name in COMPONENT_DIRS[component]:
            record('STRUCT-02', (root/name).is_dir(), 'directory '+name)
        for name in COMPONENT_FILES[component]:
            record('STRUCT-02', (root/name).is_file(), 'file '+name)
    ignore = (root/'.airflowignore').read_text() if (root/'.airflowignore').exists() else ''
    record('STRUCT-01', all(x in ignore for x in ['dlt/**','dbt/**','scripts/**','tests/**']), 'glob ignore excludes non-DAG code')
    for secret in root.rglob('secrets.toml'):
        record('SEC-01', False, 'secrets.toml cannot be a deployment source: '+str(secret.relative_to(root)))
    lock = root/'requirements.lock'
    if lock.exists():
        text = lock.read_text()
        pins = re.findall(r'^([A-Za-z0-9_.-]+)==([^\s\\]+)', text, re.MULTILINE)
        declared = [line for line in (root/'requirements.txt').read_text().splitlines() if line.strip() and not line.lstrip().startswith('#')]
        record('DEPS-01', (bool(pins) and '--hash=sha256:' in text) or (not declared and not pins), 'hashed pinned runtime lock, or no project dependencies')
        record('DEPS-01', not any(name.lower() in ['duckdb','airbyte','meltano'] for name,_ in pins), 'no redundant engines')
        digest = hashlib.sha256(lock.read_bytes()).hexdigest()
    else:
        digest = None
    if approval:
        record('AUTH-01', manifest['project_id'] == approval['id'], 'authorized project identity')
        record('AUTH-01', manifest['ownership']['repository'] == approval['repository_slug'], 'authorized repository')
        record('AUTH-01', set(manifest['components']) <= set(approval['components']), 'authorized components')
        record('AUTH-01', manifest['environment'] == approval['environment'], 'authorized environment')
        resources = manifest['resources']
        for kind in ['connections','pools']:
            record('AUTH-01', set(resources[kind]) <= set(approval['allowed_'+kind]), 'authorized '+kind)
        record('AUTH-01', resources['runtime'] == approval['runtime_id'], 'approved runtime binding')
        record('AUTH-01', resources['state_mib'] <= approval['max_state_mib'], 'state budget')
        record('AUTH-01', resources['artifact_retention_days'] <= approval['max_artifact_retention_days'], 'retention budget')
        record('DEPS-01', digest == approval['requirements_lock_sha256'], 'approved dependency lock hash')
    for source in sorted((root/'dags').rglob('*.py')):
        try: tree = ast.parse(source.read_text(), filename=str(source))
        except SyntaxError as exc:
            record('DAG-01', False, str(exc));continue
        record('EXEC-01', '/home/' not in source.read_text() and '/opt/airflow/' not in source.read_text(), 'portable runtime references: '+str(source.relative_to(root)))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module and node.module.startswith(FORBIDDEN_IMPORTS):
                record('DAG-01', False, 'unsupported/internal Airflow import '+node.module)
            if isinstance(node, ast.Call):
                fn = node.func
                name = fn.attr if isinstance(fn, ast.Attribute) else fn.id if isinstance(fn,ast.Name) else ''
                if name in ['get_connection','get'] and node.args and isinstance(node.args[0],ast.Constant) and isinstance(node.args[0].value,str):
                    value=node.args[0].value
                    if approval and name=='get_connection':record('AUTH-01',value in approval['allowed_connections'],'declared Connection '+value)
        # Import-time executable calls: allow definitions/decorators/DAG factories only.
        for statement in tree.body:
            if isinstance(statement,ast.Expr) and isinstance(statement.value,ast.Call):
                name=statement.value.func
                if isinstance(name,ast.Attribute) and name.attr in ['run','connect','get','get_connection','check_call','system','urlopen']:
                    record('DAG-02',False,'import-time I/O call '+name.attr)
    from validation.connections import discover
    try:
        requests = discover(root, manifest['project_id'])
        ids = {x['connection']['conn_id'] for x in requests}
        record('CONN-01', ids == set(manifest['resources']['connections']),
               'Every requested Connection has exactly one valid individual contract')
    except (ValueError, OSError, yaml.YAMLError) as exc:
        record('CONN-01', False, str(exc))
    return results


if __name__ == '__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('project')
    parser.add_argument('--approval')
    parser.add_argument('--report')
    args=parser.parse_args()
    approval=json.loads(Path(args.approval).read_text()) if args.approval else None
    report=check_project(args.project,approval)
    result={'status':'FAIL' if any(x['status']=='FAIL' for x in report) else 'PASS','checks':report}
    output=json.dumps(result,indent=2)+'\n'
    if args.report:Path(args.report).write_text(output)
    print(output)
    raise SystemExit(result['status']=='FAIL')
