"""Read-only connection check using the official dbt PostgreSQL adapter."""
import json
from pathlib import Path
import subprocess
import tempfile
from airflow.dag_processing.bundles.manager import DagBundlesManager

manager = DagBundlesManager()
for project in json.loads(Path('/opt/airflow/catalog/projects.json').read_text())['projects']:
    bundle = manager.get_bundle(project['id'], version=project['commit'])
    bundle.initialize()
    with tempfile.TemporaryDirectory(prefix='dbt-connection-') as output:
        subprocess.run([project['runtime']+'/bin/dbt','debug',
                        '--project-dir',str(bundle.path/'dbt'),
                        '--profiles-dir','/opt/airflow/dbt-profiles',
                        '--target-path',output+'/target','--log-path',output+'/logs'],check=True)
