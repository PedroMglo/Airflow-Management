"""Validate the real pinned GitDagBundle from processor or worker."""
import hashlib
import json
from pathlib import Path
import subprocess
import tempfile

from airflow.dag_processing.bundles.manager import DagBundlesManager
from airflow.dag_processing.bundles.base import unpack_bundle_version

catalog = json.loads(Path('/opt/airflow/catalog/projects.json').read_text())
manager = DagBundlesManager()
assert set(manager.get_all_bundle_names()) == {p['id'] for p in catalog['projects']}
for project in catalog['projects']:
    bundle = manager.get_bundle(project['id'], version=project['commit'])
    bundle.initialize()
    root = bundle.path
    for name in ['dags', 'scripts', 'dbt/models/staging', 'dbt/models/intermediate',
                 'dbt/models/marts', 'dbt/macros', 'dbt/snapshots', 'dbt/seeds', 'dbt/tests',
                 'dlt/.dlt', 'dlt/sources', 'dlt/pipelines']:
        assert (root / name).is_dir(), name
    assert (root / 'dbt/dbt_project.yml').is_file()
    assert (root / 'dlt/.dlt/config.toml').is_file()
    digest = hashlib.sha256((root/'requirements.txt').read_bytes()).hexdigest()
    assert digest == project['requirements_sha256'], 'Project dependencies changed; rebuild/review runtime'
    version, _ = unpack_bundle_version(bundle.get_current_version(), bundle)
    assert version == project['commit'], (version, project['commit'])
    print(json.dumps({'bundle':bundle.name, 'version':version,
                      'requirements_sha256':digest,
                      'scripts_accessible':True,'dbt_accessible':True}))
    with tempfile.TemporaryDirectory(prefix='airflow-dbt-validate-') as output:
        subprocess.run([project['runtime']+'/bin/dbt', 'parse',
                        '--project-dir', str(root/'dbt'),
                        '--profiles-dir', '/opt/airflow/dbt-profiles',
                        '--target-path', output+'/target', '--log-path', output+'/logs'], check=True)
print('Official bundle and empty dbt project validated')
