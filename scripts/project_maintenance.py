"""Fence a deployed project's Airflow runs for a caller-managed maintenance window."""

import argparse
import fcntl
import json
import os
import re
import secrets
import sys
from urllib.parse import quote

from airflow_api import active_runs, client, list_dags
from platform_environment import environment, state_root
from provision_connections import atomic_json
from resource_requests import ROOT

from infrastructure.airflow.resource_gate import MAINTENANCE_FILENAME, read_maintenance


def maintenance_path(state):
    return state / 'generated/authorization' / MAINTENANCE_FILENAME


def save_phase(path, projects, project, record, phase):
    result = record | {'phase': phase}
    atomic_json(path, {'schema': 1, 'projects': projects | {project: result}})
    directory = os.open(path.parent, os.O_DIRECTORY)
    try:
        os.fsync(directory)
    finally:
        os.close(directory)
    return result


def deployed_versions(state, project, release, manifest_environments):
    receipt = json.loads((state / 'deployments/current.json').read_text())
    registered = [p for p in receipt['projects'] if p['id'] == project]
    if (
        receipt['status'] != 'PASS' or len(registered) != 1
        or registered[0]['enabled'] is not True or registered[0]['commit'] != release
        or registered[0]['environment'] not in manifest_environments
    ):
        raise ValueError('Maintenance requires the successfully deployed project revision in this environment')
    versions = {dag: version for dag, version in receipt['observed_versions'].items()
                if dag.startswith(project + '.')}
    if not versions or any(version != release for version in versions.values()):
        raise ValueError('Maintenance requires the verified DAG inventory for the deployed revision')
    return versions


def dag_pauses(api, project, versions):
    live = {dag: item for dag, item in list_dags(api).items() if dag.startswith(project + '.')}
    if set(live) != set(versions) or any(
        live[dag].get('bundle_version') != version or live[dag].get('is_stale')
        or live[dag].get('has_import_errors') or type(live[dag].get('is_paused')) is not bool
        for dag, version in versions.items()
    ):
        raise RuntimeError('Live DAG versions differ from the deployment receipt')
    return {dag: live[dag]['is_paused'] for dag in versions}


def set_pauses(api, current, desired):
    for dag, paused in desired.items():
        if current[dag] != paused:
            api('/api/v2/dags/' + quote(dag, safe=''), {'is_paused': paused}, 'PATCH')


def operate(state, api, manifest_environments, action, project, release, operation_id):
    if (action not in ('enter', 'check', 'leave') or not re.fullmatch(r'[a-z][a-z0-9-]{2,47}', project)
            or not re.fullmatch(r'[0-9a-f]{40}', release) or not re.fullmatch(r'[0-9a-f]{32}', operation_id)):
        raise ValueError('Invalid maintenance action, project, revision or operation identity')
    path = maintenance_path(state)
    projects = read_maintenance(path)
    record = projects.get(project)
    if action == 'leave' and (record is None or (
        record['phase'] == 'released' and (record['operation_id'], record['release']) != (operation_id, release)
    )):
        return {'phase': 'absent', 'release': release, 'operation_id': operation_id}
    if (record and record['phase'] == 'released' and action == 'enter'
            and record['operation_id'] != operation_id):
        record = None
    if record and (record['operation_id'], record['release']) != (operation_id, release):
        raise ValueError('Maintenance is owned by a different operation or revision')
    if not record and action != 'enter':
        raise ValueError('The project does not have a maintenance window for this operation')
    if record and record['phase'] == 'released':
        if action == 'check':
            raise RuntimeError('This maintenance window has already been released')
        return record

    versions = deployed_versions(state, project, release, manifest_environments)
    current = dag_pauses(api, project, versions)
    if record and set(record['previous_pauses']) != set(versions):
        raise ValueError('The recorded maintenance DAG inventory has changed')

    if action == 'leave':
        record = save_phase(path, projects, project, record, 'opening')
        set_pauses(api, current, record['previous_pauses'])
        if dag_pauses(api, project, versions) != record['previous_pauses']:
            raise RuntimeError('Could not restore the recorded DAG pauses')
        return save_phase(path, projects, project, record, 'released')

    if record is None:
        if active_runs(api, [project]):
            raise RuntimeError('The project still has queued or running DAG runs')
        record = {'release': release, 'operation_id': operation_id, 'window_id': secrets.token_hex(16),
                  'previous_pauses': current}
        record = save_phase(path, projects, project, record, 'closing')
    if action == 'enter' and record['phase'] == 'closing':
        set_pauses(api, current, dict.fromkeys(versions, True))
        current = dag_pauses(api, project, versions)
    elif record['phase'] != 'held':
        raise RuntimeError('The maintenance window is not held')
    if not all(current.values()) or active_runs(api, [project]):
        raise RuntimeError('Project maintenance requires paused DAGs and no queued or running DAG runs')
    if record['phase'] == 'closing':
        return save_phase(path, projects, project, record, 'held')
    return record


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('action', choices=('enter', 'check', 'leave'))
    parser.add_argument('project')
    parser.add_argument('--environment', choices=('dev', 'prd'), required=True)
    parser.add_argument('--release', required=True)
    parser.add_argument('--operation-id', required=True)
    args = parser.parse_args()
    selected = environment(args.environment)
    state = state_root(args.environment, root=ROOT)
    try:
        with (state / 'deploy.lock').open('a') as lock:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            result = operate(state, client(target_environment=args.environment), selected['manifest_environments'],
                             args.action, args.project, args.release, args.operation_id)
    except BlockingIOError:
        parser.exit(1, 'The Airflow environment has a deployment or maintenance transition in progress\n')
    except (OSError, RuntimeError, ValueError) as error:
        parser.exit(1, f'{error}\n')
    json.dump({'project_id': args.project, 'environment': args.environment, **result}, sys.stdout)
    print()


if __name__ == '__main__':
    main()
