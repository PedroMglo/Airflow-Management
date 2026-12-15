"""Exercise the manager's maintenance journal and official Airflow API calls."""

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.parse import unquote

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
from gitops_deploy import apply
from project_maintenance import maintenance_path, operate

from infrastructure.airflow import resource_gate

PROJECT = 'synthetic'
SHA = 'a' * 40
OPERATION = 'b' * 32
DAG = PROJECT + '.documents.ingest'
PAUSED = PROJECT + '.documents.reconcile'
OTHER = 'synthetic-other.documents.ingest'


class FixtureAPI:
    def __init__(self):
        self.dags = {name: {'dag_id': name, 'bundle_version': SHA, 'is_paused': name == PAUSED}
                     for name in (DAG, PAUSED, OTHER)}
        self.runs = []
        self.patches = []
        self.error_after_patch = False

    def call(self, endpoint, payload=None, method='GET'):
        if endpoint.startswith('/api/v2/dags/~/dagRuns?'):
            runs = [row for row in self.runs if 'state=' + row['state'] in endpoint]
            return {'dag_runs': runs, 'total_entries': len(runs)}
        if endpoint.startswith('/api/v2/dags?'):
            return {'dags': self.dags.values(), 'total_entries': len(self.dags)}
        assert method == 'PATCH' and endpoint.startswith('/api/v2/dags/')
        name = unquote(endpoint.split('/')[-1])
        self.patches.append((name, payload['is_paused']))
        self.dags[name].update(payload)
        if self.error_after_patch:
            raise OSError('synthetic response lost after change')


class ProjectMaintenanceTests(unittest.TestCase):
    def setUp(self):
        self.state = Path(self.enterContext(tempfile.TemporaryDirectory()))
        receipt = self.state / 'deployments/current.json'
        receipt.parent.mkdir()
        receipt.write_text(json.dumps({
            'status': 'PASS',
            'projects': [{'id': PROJECT, 'enabled': True, 'commit': SHA, 'environment': 'production'}],
            'observed_versions': {DAG: SHA, PAUSED: SHA, OTHER: SHA},
        }))
        self.api = FixtureAPI()
        self.path = maintenance_path(self.state)

    def run_action(self, action, operation=OPERATION, release=SHA):
        return operate(self.state, self.api.call, ['production'], action, PROJECT, release, operation)

    def test_isolated_window_and_retry(self):
        held = self.run_action('enter')
        self.assertEqual(self.run_action('check'), held)
        self.assertEqual(self.run_action('enter'), held)
        self.assertEqual(held['phase'], 'held')
        self.assertEqual(self.api.patches, [(DAG, True)])
        self.assertFalse(self.api.dags[OTHER]['is_paused'])
        with patch.object(resource_gate, 'STATUS', self.path.with_name('resources.json')):
            self.assertTrue(resource_gate.maintenance_blocks(PROJECT))
            self.assertFalse(resource_gate.maintenance_blocks('synthetic-other'))
        with self.assertRaisesRegex(ValueError, 'different operation'):
            self.run_action('leave', operation='c' * 32)
        released = self.run_action('leave')
        self.assertEqual(released['phase'], 'released')
        self.assertEqual(self.run_action('leave'), released)
        self.assertEqual(self.run_action('enter'), released)
        self.assertEqual(self.api.patches, [(DAG, True), (DAG, False)])
        self.assertTrue(self.api.dags[PAUSED]['is_paused'])
        self.run_action('enter', operation='c' * 32)
        self.run_action('leave', operation='c' * 32)
        self.assertNotEqual(self.run_action('enter')['window_id'], held['window_id'])

    def test_new_window_requires_current_release_and_drained_runs(self):
        with self.assertRaisesRegex(ValueError, 'successfully deployed'):
            self.run_action('enter', release='0' * 40)
        self.api.runs.append({'dag_id': DAG, 'state': 'running'})
        with self.assertRaisesRegex(RuntimeError, 'queued or running'):
            self.run_action('enter')
        self.assertEqual(self.api.patches, [])
        self.assertFalse(self.path.exists())

    def test_leaving_an_unstarted_operation_does_not_change_previous_pauses(self):
        absent = {'phase': 'absent', 'release': SHA, 'operation_id': 'c' * 32}
        self.assertEqual(self.run_action('leave', operation='c' * 32), absent)
        self.assertFalse(self.path.exists())
        self.run_action('enter')
        self.run_action('leave')
        released = self.path.read_bytes()
        self.api.patches.clear()
        self.assertEqual(self.run_action('leave', operation='c' * 32), absent)
        self.assertEqual(self.path.read_bytes(), released)
        self.assertEqual(self.api.patches, [])

    def test_capturing_requires_confirmed_pauses_and_no_late_run(self):
        self.run_action('enter')
        self.api.runs.append({'dag_id': DAG, 'state': 'queued'})
        with self.assertRaisesRegex(RuntimeError, 'no queued or running'):
            self.run_action('check')
        self.api.runs.clear()
        self.api.dags[DAG]['is_paused'] = False
        with self.assertRaisesRegex(RuntimeError, 'paused DAGs'):
            self.run_action('check')
        self.api.dags[DAG]['bundle_version'] = '0' * 40
        with self.assertRaisesRegex(RuntimeError, 'versions differ'):
            self.run_action('check')

    def test_project_dag_absent_from_receipt_blocks_maintenance(self):
        unrecorded = PROJECT + '.documents.unrecorded'
        self.api.dags[unrecorded] = {'dag_id': unrecorded, 'bundle_version': SHA, 'is_paused': False}
        with self.assertRaisesRegex(RuntimeError, 'versions differ'):
            self.run_action('enter')
        self.assertEqual(self.api.patches, [])
        self.assertFalse(self.path.exists())

    def test_interrupted_api_transition_keeps_original_pause_intent(self):
        self.api.error_after_patch = True
        with self.assertRaises(OSError):
            self.run_action('enter')
        self.assertEqual(resource_gate.read_maintenance(self.path)[PROJECT]['previous_pauses'],
                         {DAG: False, PAUSED: True})
        self.api.error_after_patch = False
        self.assertEqual(self.run_action('enter')['phase'], 'held')
        self.api.error_after_patch = True
        with self.assertRaises(OSError):
            self.run_action('leave')
        self.assertEqual(resource_gate.read_maintenance(self.path)[PROJECT]['phase'], 'opening')
        self.api.error_after_patch = False
        self.assertEqual(self.run_action('leave')['phase'], 'released')

    def test_deployment_defers_before_touching_airflow(self):
        self.run_action('enter')
        with (patch('gitops_deploy.state_root', return_value=self.state),
              patch('gitops_deploy.reviewed_main') as review):
            self.assertEqual(apply(self.state / 'candidate'),
                             {'status': 'DEFERRED_MAINTENANCE', 'projects': [PROJECT], 'services_changed': False})
        review.assert_not_called()
        self.assertFalse((self.state / 'candidate').exists())
