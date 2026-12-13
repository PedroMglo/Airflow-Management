"""Read-only connection check using the official dbt PostgreSQL adapter."""
import json
import subprocess
import tempfile
from pathlib import Path

from airflow.dag_processing.bundles.manager import DagBundlesManager

manager = DagBundlesManager()
for project in json.loads(Path('/opt/airflow/config/approved.json').read_text())['projects']:
    if not project['enabled'] or 'dbt' not in project['components']:continue
    bundle = manager.get_bundle(project['id'], version=project['commit'])
    bundle.initialize()
    with tempfile.TemporaryDirectory(prefix='dbt-connection-') as output:
        subprocess.run([project['runtime']+'/bin/dbt','debug',
                        '--project-dir',str(bundle.path/'dbt'),
                        '--profiles-dir','/opt/airflow/dbt-profiles',
                        '--log-path',output+'/logs'],check=True)
