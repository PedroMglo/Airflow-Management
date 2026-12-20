"""Metadata-only health/cold-pack guards for opt-in external workers."""

import json
import sys
import unittest
from copy import deepcopy
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import deployment_snapshot
import platform_observability as monitor
import platform_release as release
from network_bootstrap import VARIABLE


def worker():
    return {
        'Name': '/stack-worker-fixture-1', 'Id': 'a' * 64, 'Image': 'sha256:' + 'b' * 64,
        'State': {'Running': True, 'Paused': False},
        'Config': {'Env': [VARIABLE + '=required'],
                   'Labels': {'com.docker.compose.service': 'worker-fixture',
                              'com.docker.compose.config-hash': 'fixture-hash'}},
        'NetworkSettings': {'Networks': {'internal-net': {}}},
    }


class ExternalPostgresHealthTests(unittest.TestCase):
    def faults(self, info, native=True):
        batch = SimpleNamespace(returncode=0, stdout='/stack-worker-fixture-1 true unknown\n')
        detail = SimpleNamespace(returncode=0, stdout=json.dumps([info]))
        with (patch.object(monitor.subprocess, 'run', side_effect=[batch, detail]),
              patch.object(deployment_snapshot, 'healthy', return_value=native) as ready):
            faults = monitor.container_faults(['stack-worker-fixture-1'])
        return faults, ready.call_count

    def test_only_exact_bootstrap_worker_delegates_to_native_readiness(self):
        self.assertEqual(self.faults(worker()), ([], 1))
        self.assertEqual(self.faults(worker(), False), (['stack-worker-fixture-1: unknown'], 1))

    def test_unknown_health_without_optin_or_wrong_identity_never_passes(self):
        variants = []
        for env in ([], [VARIABLE + '=wrong'], [VARIABLE + '=required'] * 2):
            info = worker()
            info['Config']['Env'] = env
            variants.append(info)
        info = worker()
        info['Name'] = '/other'
        variants.append(info)
        info = worker()
        info['Config']['Labels']['com.docker.compose.service'] = 'scheduler'
        variants.append(info)
        info = worker()
        info['State']['Paused'] = True
        variants.append(info)
        for info in variants:
            with self.subTest(info=info):
                faults, called = self.faults(info)
                self.assertEqual(faults, ['stack-worker-fixture-1: unknown'])
                self.assertEqual(called, 0)

    def test_missing_nonce_or_invalid_native_proof_stays_pending(self):
        batch = SimpleNamespace(returncode=0, stdout='/stack-worker-fixture-1 true unknown\n')
        detail = SimpleNamespace(returncode=0, stdout=json.dumps([worker()]))
        with (patch.object(monitor.subprocess, 'run', side_effect=[batch, detail]),
              patch.object(deployment_snapshot, 'healthy', side_effect=ValueError('bad proof'))):
            self.assertEqual(monitor.container_faults(['stack-worker-fixture-1']), ['stack-worker-fixture-1: unknown'])

    def pack(self, info, *, native=True):
        image = info['Image']
        models = {'dev': {'name': 'stack', 'services': {'worker-fixture': {'image': image, 'networks': {'internal': {}}}}, 'networks': {'internal': {'name': 'internal-net'}}}}
        records = {'dev': {'active_services': ['worker-fixture'], 'runtimes': [], 'network_control': image}}
        with (patch.object(release, 'containers', return_value={'worker-fixture': info}),
              patch.object(release, 'hashes', return_value={'worker-fixture': 'fixture-hash'}),
              patch.object(release, 'image_id', return_value=image),
              patch.object(release, 'healthy', return_value=native),
              patch.object(release, 'check_limits'), patch.object(release, 'command', return_value='1')):
            return release.pack(None, models, records, 'a' * 40, 'linux/amd64', True, Path('/fixture'))

    def test_optin_cold_pack_has_explicit_pending_capability(self):
        for attached in ({'internal-net': {}}, {'internal-net': {}, 'external-net': {}}):
            info = worker()
            info['NetworkSettings']['Networks'] = attached
            with self.subTest(attached=attached), self.assertRaisesRegex(ValueError, 'EXTERNAL_POSTGRES_COLD_PACK_PENDING'):
                self.pack(info)

    def test_nonoptin_cold_pack_retains_health_and_network_restrictions(self):
        info = worker()
        info['Config']['Env'] = []
        self.assertEqual(self.pack(info)['status'], 'PLAN')
        with self.assertRaisesRegex(ValueError, 'unavailable'):
            self.pack(info, native=False)
        extra = deepcopy(info)
        extra['NetworkSettings']['Networks']['unapproved'] = {}
        with self.assertRaisesRegex(ValueError, 'attachment drift'):
            self.pack(extra)
