"""Validate complete immutable GitDagBundle resources in processor/worker runtime."""
import argparse
import hashlib
import json
import subprocess
import tempfile
from pathlib import Path

import yaml
from airflow.providers.git.bundles.git import GitDagBundle
from platform_policy import APPROVALS
from source_access import bundle_url

from validation.dbt_parse import validation_profile
from validation.project import check_project


def preflight(catalog):
    """Probe the candidate itself, before mounting any consumer checkout."""
    from types import SimpleNamespace

    from airflow import settings
    from airflow.exceptions import AirflowClusterPolicyViolation
    from provision_connections import checked_connection
    from resource_gate import task_policy

    print("CANDIDATE_STAGE PRE-07",flush=True)
    # Exercise Airflow's registered callbacks. Importing the module alone
    # does not demonstrate that Airflow installed either policy.
    try:
        settings.dag_policy(SimpleNamespace(dag_id="!unregistered"))
    except AirflowClusterPolicyViolation as exc:
        if "authorized project ID" not in str(exc):
            raise
    else:
        raise RuntimeError("DAG policy unavailable")
    probe = SimpleNamespace(pre_execute=lambda context: None)
    settings.task_policy(probe)
    if getattr(probe.pre_execute, "_platform_checked", None) is not task_policy:
        raise RuntimeError("Task policy unavailable")

    print("CANDIDATE_STAGE PRE-05",flush=True)
    for project in catalog["projects"]:
        if not project["enabled"]:
            continue
        seen = set()
        for item in project["resource_envelopes"]:
            if item["kind"] != "connection":
                continue
            fields = item.get("bindings",{}).get("connection",item["request"]["connection"]).copy()
            conn_id = fields.pop("conn_id")
            if fields["password"] is not None or conn_id != item["id"] or conn_id in seen:
                raise ValueError("Invalid candidate Connection")
            # SDK discovery only. No secret resolution or connectivity probe.
            checked_connection(conn_id, fields)
            seen.add(conn_id)
        if seen != set(project["allowed_connections"]):
            raise ValueError("Incomplete provider inventory")
    digest = hashlib.sha256(json.dumps(catalog, sort_keys=True).encode()).hexdigest()
    print("CANDIDATE_PREFLIGHT " + digest)


parser=argparse.ArgumentParser()
mode=parser.add_mutually_exclusive_group()
mode.add_argument('--preflight',action='store_true',help='Check manager policies and SDK hooks without source or credentials')
mode.add_argument('--resources-only',action='store_true',help='Reuse candidate dbt validation; check native bundle resources only')
args=parser.parse_args()
catalog = json.loads(APPROVALS.read_text())
if args.preflight:
    preflight(catalog)
    raise SystemExit(0)
for project in catalog['projects']:
    if not project.get('enabled',True):continue
    bundle = GitDagBundle(name=project['id'],version=project['commit'],
        repo_url=bundle_url(project),git_conn_id=project['git_conn_id'],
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
        with tempfile.TemporaryDirectory(prefix='airflow-dbt-validate-') as output:
            profile=Path(output)/'profiles.yml'
            profile.write_text(yaml.safe_dump(validation_profile(root/'dbt',project['environment'])))
            subprocess.run([project['runtime']+'/bin/dbt','parse','--project-dir',str(root/'dbt'),
                '--profiles-dir',output,'--target-path',output+'/target',
                '--log-path',output+'/logs'],check=True)
print('Official immutable bundle resources and native dbt parse validated')
