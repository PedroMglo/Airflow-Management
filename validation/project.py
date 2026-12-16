"""Administrative Project Contract v1 validation using JSON Schema and AST checks.

Static checks are compliance checks for trusted authors, never a sandbox.
Official Airflow parsing/Cluster Policies are a separate required gate.
"""
import argparse
import ast
import hashlib
import json
from pathlib import Path

import yaml
from jsonschema import Draft202012Validator

from .governance import load as load_contract
from .observability import RULE as OBSERVABILITY_RULE
from .observability import ObservationError
from .observability import check as check_observability
from .standard import check_dependencies, check_references, check_structure

ROOT = Path(__file__).resolve().parents[1]
FORBIDDEN_IMPORTS = ('airflow.models', 'airflow.settings', 'airflow.utils.session',
                     'airflow.decorators', 'airflow.operators')


def check_project(path, approval=None, *, siblings=None, local=False, observability_version=None):
    project = Path(path)
    root = project/'airflow' if (project/'airflow').is_dir() else project
    results = []
    def record(rule, ok, reason):
        results.append({'requirement':rule, 'status':'PASS' if ok else 'FAIL', 'reason':reason})
    try:
        if root != project and (root/'airflow').exists():
            raise ValueError('Ambiguous nested bundle root')
        if project.is_symlink() or root.is_symlink() or any(
                p.is_symlink() or p.name == '.git' or not (p.is_file() or p.is_dir()) for p in root.rglob('*')):
            raise ValueError('Bundle must contain only regular files and directories')
        manifest = load_contract((root/'project.yml').read_text(encoding='utf-8'))
        schema = json.loads((ROOT/'contracts/v1/project.schema.json').read_text())
        if local and approval is None:
            # Offline scaffold only. Deployment always uses the unmodified schema.
            for field in schema['properties']['ownership']['properties'].values():
                field['type'] = ['string', 'null']
        Draft202012Validator.check_schema(schema)
        errors = sorted(Draft202012Validator(schema).iter_errors(manifest), key=lambda x:str(x.path))
        record('CONTRACT-01', not errors, '; '.join('Schema rule '+str(x.validator) for x in errors) or 'JSON Schema2020-12 valid')
        if errors:return results
    except (OSError, ValueError, yaml.YAMLError) as exc:
        record('CONTRACT-01', False, 'Invalid project file, unique keys and regular files required: '+type(exc).__name__)
        return results
    try:
        check_structure(root,manifest['components'],record)
    except (OSError,ValueError,TypeError,AttributeError,yaml.YAMLError):
        record('STRUCT-02',False,'Missing or invalid component configuration')
    if any(r['status']=='FAIL' for r in results):
        return results
    try:
        version = approval.get('observability_version', observability_version) if approval else observability_version
        status, reason = check_observability(root, manifest, required=version)
        results.append({'requirement': OBSERVABILITY_RULE, 'status': status, 'reason': reason})
    except ObservationError as exc:
        record(OBSERVABILITY_RULE, False, str(exc))
    except (OSError, ValueError, TypeError, RecursionError, yaml.YAMLError):
        record(OBSERVABILITY_RULE, False, 'Invalid observability declaration or evidence')
    for secret in root.rglob('secrets.toml'):
        record('SEC-01', False, 'secrets.toml cannot be a deployment source: '+str(secret.relative_to(root)))
    lock = root/'requirements.lock'
    record('DEPS-01', check_dependencies(root), 'every dependency pinned with SHA-256 or empty runtime')
    digest = hashlib.sha256(lock.read_bytes()).hexdigest()
    if approval:
        record('AUTH-01', manifest['project_id'] == approval['id'], 'authorized project identity')
        record('AUTH-01', manifest['ownership']['repository'] == approval['repository_slug'], 'authorized repository')
        record('AUTH-01', set(manifest['components']) <= set(approval['components']), 'authorized components')
        record('AUTH-01', manifest['environment'] in (None,approval['environment']), 'authorized environment')
        resources = manifest['resources']
        for kind in ['connections','pools']:
            record('AUTH-01', set(resources[kind]) <= set(approval['allowed_'+kind]), 'authorized '+kind)
        record('AUTH-01', resources['runtime'] == approval['runtime_id'], 'approved runtime binding')
        record('AUTH-01', resources['state_mib'] <= approval['max_state_mib'], 'state budget')
        record('AUTH-01', resources['artifact_retention_days'] <= approval['max_artifact_retention_days'], 'retention budget')
        record('DEPS-01', digest == approval['requirements_lock_sha256'], 'approved dependency lock hash')
    if siblings is None:
        siblings = {p.stem for p in project.iterdir() if p != root} if root != project else set()
    for source in sorted(root.rglob('*.py')):
        try: tree = ast.parse(source.read_text(), filename=str(source))
        except (ValueError,SyntaxError):
            record('DAG-01', False, 'Invalid Python source');continue
        try:check_references(tree,source.relative_to(root),siblings)
        except ValueError as exc:record('EXEC-01',False,str(exc))
        if source.relative_to(root).parts[0]!='dags':continue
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
    from .connections import discover
    try:
        requests = discover(root, manifest['project_id'])
        ids = {x['connection']['conn_id'] for x in requests}
        record('CONN-01', ids == set(manifest['resources']['connections']),
               'Every requested Connection has exactly one valid individual contract')
    except (ValueError, OSError, yaml.YAMLError) as exc:
        record('CONN-01', False, 'Invalid administrative contract: '+type(exc).__name__)
    return results


if __name__ == '__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('project')
    parser.add_argument('--approval')
    parser.add_argument('--report')
    parser.add_argument('--mode',choices=['bootstrap','update','check'])
    parser.add_argument("--project-id")
    parser.add_argument("--repository")
    parser.add_argument(
        "--environment", choices=["development", "production"], default="development"
    )
    parser.add_argument(
        "--component", action="append", choices=["dlt", "dbt"], default=[]
    )
    parser.add_argument("--previous-manager-sha")
    parser.add_argument("--apply", action="store_true")
    args=parser.parse_args()
    if args.mode:
        from .consumer_standard import manage
        manage(args,parser)
        raise SystemExit(0)
    approval=json.loads(Path(args.approval).read_text()) if args.approval else None
    report=check_project(args.project,approval)
    result={'status':'FAIL' if any(x['status']=='FAIL' for x in report) else 'PASS','checks':report}
    output=json.dumps(result,indent=2)+'\n'
    if args.report:Path(args.report).write_text(output)
    print(output)
    raise SystemExit(result['status']=='FAIL')
