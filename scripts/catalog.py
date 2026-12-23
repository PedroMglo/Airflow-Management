"""Generate native GitDagBundle configuration from eight-field deployment manifests."""
import argparse
import configparser
import json
from pathlib import Path

from source_access import bundle_url

ROOT = Path(__file__).resolve().parents[1]

def load(path=None):
    from deployments import load_manifests, project_binding
    return {'schema':1,'projects':[project_binding(p) for p in load_manifests(path)]}


def render(data, output, *, production=False):
    environments={p['environment'] for p in data['projects'] if p.get('enabled',True)}
    if production:environments.add('production')
    if 'production' in environments and len(environments)>1:
        raise ValueError('Cannot render PRD and other environments together')
    production='production' in environments
    concurrency='4' if production else '2'
    namespace='data-platform-'+('production' if production else 'development')
    bundles = [{'name': p['id'], 'classpath': 'airflow.providers.git.bundles.git.GitDagBundle',
                'kwargs': {'repo_url': bundle_url(p), 'git_conn_id': p['git_conn_id'],
                           'tracking_ref': p['commit'], 'subdir': p['subdir'],
                           'sparse_dirs': ['airflow']}}
               for p in data['projects'] if p.get('enabled',True)]
    cfg = configparser.ConfigParser(interpolation=None)
    cfg.read_dict({
        'core': {'executor':'CeleryExecutor', 'fernet_key_cmd':'cat /run/airflow-secrets/fernet-key', 'load_examples':'False',
                 'dag_ignore_file_syntax':'glob', 'dags_are_paused_at_creation':'True', 'parallelism':concurrency,
                 'max_active_tasks_per_dag':'2',
                 'auth_manager':'airflow.providers.fab.auth_manager.fab_auth_manager.FabAuthManager',
                 'execution_api_server_url':'http://api:8080/execution/'},
        'database': {'sql_alchemy_conn_cmd':'cat /run/airflow-secrets/database-uri', 'sql_alchemy_pool_size':'3', 'sql_alchemy_max_overflow':'2'},
        'dag_processor': {'dag_bundle_config_list': json.dumps(bundles),
                          'dag_bundle_storage_path':'/opt/airflow/dag_bundles',
                          'parsing_processes':'1', 'refresh_interval':'60'},
        'celery': {'worker_concurrency':concurrency, 'broker_url_cmd':'cat /run/airflow-secrets/broker-url',
                   'result_backend_cmd':'cat /run/airflow-secrets/worker-result-backend'},
        'scheduler': {'enable_health_check':'True'},
        'secrets': {'backend':'airflow.secrets.local_filesystem.LocalFilesystemBackend',
                    'backend_kwargs':json.dumps({'connections_file_path':'/run/airflow-connections/connections.json', 'variables_file_path':'/run/airflow-connections/variables.json'})},
        'workers': {'secrets_backend':'airflow.secrets.local_filesystem.LocalFilesystemBackend',
                    'secrets_backend_kwargs':json.dumps({'connections_file_path':'/run/airflow-connections/connections.json','variables_file_path':'/run/airflow-connections/variables.json'})},
        'api_auth': {'jwt_secret_cmd':'cat /run/airflow-secrets/jwt-secret'},
        # A relative URL keeps PRD browser redirects on the HTTPS ingress origin.
        'api': {'secret_key_cmd':'cat /run/airflow-secrets/api-secret', 'base_url':'/' if production else 'http://localhost:18880', 'workers':'1'},
        'logging': {'logging_level':'INFO'},
        'openlineage': {'config_path':'/run/openlineage/config.yml',
                        'namespace':namespace,
                        'execute_in_thread':'True', 'execution_timeout':'5',
                        'disable_source_code':'True', 'include_full_task_info':'False'},
    })
    Path(output).parent.mkdir(parents=True, exist_ok=True)
    with open(output, 'w') as stream:
        cfg.write(stream)

if __name__ == '__main__':
    parser = argparse.ArgumentParser()
    parser.add_argument('--catalog', default=str(ROOT/'projects'))
    parser.add_argument('--render')
    parser.add_argument('--render-production',help='Render the separate PRD candidate only, without deployment')
    args = parser.parse_args()
    data = load(args.catalog)
    # Check promotion candidates in CI without including them in the DEV renderer.
    from deployments import load_manifests, project_binding
    candidates=[project_binding(m) for m in load_manifests(args.catalog,production=True)]
    if args.render_production:
        if args.render and Path(args.render).resolve()==Path(args.render_production).resolve():
            parser.error('Separate DEV and PRD output files required')
        render({'projects':candidates},args.render_production,production=True)
    if args.render:
        render(data, args.render)
    print('Catalogue valid: ' + ', '.join(p['id'] for p in data['projects']))
