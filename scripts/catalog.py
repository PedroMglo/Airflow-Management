"""Validate and render the small central release catalogue (stdlib only)."""
import argparse
import configparser
import json
from pathlib import Path
import re

ROOT = Path(__file__).resolve().parents[1]

def load(path):
    data = json.loads(Path(path).read_text())
    assert data['schema'] == 1, 'Unknown catalogue schema'
    seen = set()
    for p in data['projects']:
        assert re.fullmatch(r'[a-z][a-z0-9-]*', p['id']), 'Invalid project id'
        assert p['id'] not in seen, 'Duplicate project'
        seen.add(p['id'])
        assert re.fullmatch(r'git@github.com:PedroMglo/[A-Za-z0-9_.-]+[.]git', p['repository'])
        assert p['branch'] == 'airflow', 'Only dedicated airflow branches are admitted'
        assert re.fullmatch('[0-9a-f]{40}', p['commit']) and p['commit'] != '0'*40
        assert p['subdir'] == 'airflow', 'Bundle must include scripts and dbt'
        assert re.fullmatch(r'[a-z][a-z0-9_]*', p['git_conn_id'])
        assert p['requirements_sha256'] and re.fullmatch('[0-9a-f]{64}', p['requirements_sha256'])
        assert p['runtime'] == '/opt/airflow/runtimes/' + p['id']
        assert p['dlt_runtime'] == p['runtime'] + '-dlt'
        assert p['dlt_state_dir'] == '/opt/airflow/project-state/' + p['id']
        assert re.fullmatch(r'[a-z][a-z0-9_]*', p['dlt_pool'])
    assert data['projects'], 'Empty catalogue'
    return data

def render(data, output):
    bundles = [{'name': p['id'], 'classpath': 'airflow.providers.git.bundles.git.GitDagBundle',
                'kwargs': {'repo_url': p['repository'], 'git_conn_id': p['git_conn_id'],
                           'tracking_ref': p['commit'], 'subdir': p['subdir'],
                           'sparse_dirs': ['airflow']}}
               for p in data['projects']]
    cfg = configparser.ConfigParser(interpolation=None)
    cfg.read_dict({
        'core': {'executor':'CeleryExecutor', 'fernet_key_cmd':'cat /run/airflow-secrets/fernet-key', 'load_examples':'False',
                 'dags_are_paused_at_creation':'True', 'parallelism':'2',
                 'max_active_tasks_per_dag':'2',
                 'auth_manager':'airflow.providers.fab.auth_manager.fab_auth_manager.FabAuthManager',
                 'execution_api_server_url':'http://api:8080/execution/'},
        'database': {'sql_alchemy_conn_cmd':'cat /run/airflow-secrets/database-uri', 'sql_alchemy_pool_size':'3', 'sql_alchemy_max_overflow':'2'},
        'dag_processor': {'dag_bundle_config_list': json.dumps(bundles),
                          'dag_bundle_storage_path':'/opt/airflow/dag_bundles',
                          'parsing_processes':'1', 'refresh_interval':'60'},
        'celery': {'worker_concurrency':'2', 'broker_url_cmd':'cat /run/airflow-secrets/broker-url',
                   'result_backend_cmd':'cat /run/airflow-secrets/result-backend'},
        'scheduler': {'enable_health_check':'True'},
        'secrets': {'backend':'airflow.secrets.local_filesystem.LocalFilesystemBackend',
                    'backend_kwargs':json.dumps({'connections_file_path':'/run/airflow-secrets/connections.json'})},
        'api_auth': {'jwt_secret_cmd':'cat /run/airflow-secrets/jwt-secret'},
        'api': {'secret_key_cmd':'cat /run/airflow-secrets/api-secret', 'base_url':'http://localhost:18880', 'workers':'1'},
        'logging': {'logging_level':'INFO'},
    })
    Path(output).parent.mkdir(parents=True, exist_ok=True)
    with open(output, 'w') as stream:
        cfg.write(stream)

if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--catalog', default=str(ROOT/'catalog/projects.json'))
    parser.add_argument('--render')
    args = parser.parse_args()
    data = load(args.catalog)
    if args.render:
        render(data, args.render)
    print('Catalogue valid: ' + ', '.join(p['id'] for p in data['projects']))
