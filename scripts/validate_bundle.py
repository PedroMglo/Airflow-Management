"""Validate complete immutable GitDagBundle resources in processor/worker runtime."""
import argparse
import hashlib
import json
import os
import subprocess
import tempfile
from pathlib import Path

from airflow.providers.git.bundles.git import GitDagBundle

from validation.project import check_project

parser=argparse.ArgumentParser()
parser.add_argument('--resources-only',action='store_true',help='Reuse candidate dbt validation; check native bundle resources only')
args=parser.parse_args()
catalog = json.loads(Path('/opt/airflow/config/approved.json').read_text())
for project in catalog['projects']:
    if not project.get('enabled',True):continue
    bundle = GitDagBundle(name=project['id'],version=project['commit'],
        repo_url=project['repository'],git_conn_id=project['git_conn_id'],
        tracking_ref=project['commit'],subdir='airflow',sparse_dirs=['airflow'])
    bundle.initialize()
    root = bundle.path
    failures = [x for x in check_project(root, project) if x['status'] == 'FAIL']
    if failures:raise ValueError(failures)
    # Versioned GitDagBundle exports omit .git. Use its official BundleVersion.
    observed = bundle.get_current_version().version
    if observed != project['commit'] or bundle.version != project['commit']:
        raise ValueError('Bundle version differs from the approved immutable commit')
    digest = hashlib.sha256((root/'requirements.lock').read_bytes()).hexdigest()
    if digest != project['requirements_lock_sha256']:raise ValueError('Dependency lock differs from approved runtime')
    print(json.dumps({'bundle':bundle.name,'version':observed,'requirements_lock_sha256':digest,
                      'scripts_accessible':(root/'scripts').is_dir(),
                      'dlt_accessible':(root/'dlt').is_dir(),'dbt_accessible':(root/'dbt').is_dir()}))
    if 'dbt' in project['components'] and not args.resources_only:
        # Parsing needs a profile but no actual secret or database connection.
        environment=dict(os.environ,DBT_ENV_SECRET_CASA_PASSWORD='validation-only-not-a-credential')
        with tempfile.TemporaryDirectory(prefix='airflow-dbt-validate-') as output:
            subprocess.run([project['runtime']+'/bin/dbt','parse','--project-dir',str(root/'dbt'),
                '--profiles-dir','/opt/airflow/dbt-profiles','--target-path',output+'/target',
                '--log-path',output+'/logs'],check=True,env=environment)
print('Official immutable bundle resources and native dbt parse validated')
