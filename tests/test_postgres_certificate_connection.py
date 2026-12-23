"""Certificate authentication must stay bound to the reviewed Connection and backend."""

import copy
import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import dbt_profiles
import native_connection
import postgres_authority
import provision_connections
import resource_connection
import workload
from platform_environment import scoped_policy

from validation.connections import POSTGRES_CLIENT_CERTIFICATE, certificate_only
from validation.governance import bindings, fingerprint


class CertificateConnectionTests(unittest.TestCase):
    def setUp(self):
        self.login = 'fixture_writer'
        self.ref = 'fixture_database'
        self.contract = {
            'request': {'project_id': 'fixture'},
            'credentials': {'secret_ref': self.ref},
            'connection': {
                'conn_id': self.ref, 'conn_type': 'postgres', 'host': 'postgres',
                'port': 5432, 'schema': 'fixture_prd', 'login': self.login, 'password': None,
                'extra': {
                    'sslmode': 'verify-full', 'sslrootcert': '/run/project-secrets/ca.crt',
                    'sslcert': '/run/project-secrets/writer.crt', 'sslkey': '/run/project-secrets/writer.key',
                },
            },
        }
        self.registration = {
            'project_id': 'fixture', 'conn_id': self.ref, 'login': self.login,
            'authentication': POSTGRES_CLIENT_CERTIFICATE,
        }
        self.policy = {'credential_refs': {self.ref: self.registration}}
        self.default = {'credential_refs': {self.ref: {key: value for key, value in self.registration.items()
                                                    if key != 'authentication'}}}
        self.item = {
            'kind': 'connection', 'id': self.ref, 'project_id': 'fixture', 'environment': 'production',
            'request': self.contract, 'bindings': {'authentication': POSTGRES_CLIENT_CERTIFICATE},
        }

    def test_opt_in_changes_only_the_approved_identity(self):
        old = bindings('connection', self.contract, None, administrative=self.default)
        new = bindings('connection', self.contract, None, administrative=self.policy)
        self.assertEqual(old, {})
        self.assertEqual(new, self.item['bindings'])
        self.assertNotEqual(fingerprint('connection', self.contract, old),
                            fingerprint('connection', self.contract, new))
        scoped = self.default | {'environment_overrides': {'prd': self.policy}}
        self.assertFalse(certificate_only(self.contract, scoped_policy(scoped, 'dev')))
        self.assertTrue(certificate_only(self.contract, scoped_policy(scoped, 'prd')))
        for change in ({'conn_id': 'other_db'}, {'project_id': 'other'}, {'login': 'other_writer'},
                       {'authentication': 'unknown'}):
            policy = {'credential_refs': {self.ref: self.registration | change}}
            with self.subTest(change=change), self.assertRaises(ValueError):
                certificate_only(self.contract, policy)
        for extra in ({}, {'sslmode': 'require'}, {'sslkey': '/etc/test.key'},
                      {'sslcert': '/run/project-secrets/ca.crt'}):
            changed = copy.deepcopy(self.contract)
            changed['connection']['extra'] = changed['connection']['extra'] | extra if extra else {}
            with self.subTest(extra=extra), self.assertRaises(ValueError):
                certificate_only(changed, self.policy)
        changed = copy.deepcopy(self.contract)
        changed['connection']['conn_type'] = 'http'
        with self.assertRaises(ValueError):
            certificate_only(changed, self.policy)

    def test_passwordless_input_requires_typed_identity_and_all_tls_files(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            secrets = root / 'secrets'
            secrets.mkdir()
            for name in ('ca.crt', f'{self.login}.crt', f'{self.login}.key'):
                (secrets / name).touch()
            store = secrets / 'connection-credentials.json'
            descriptor = {'conn_type': 'postgres', 'login': self.login, 'password': None}
            with patch.object(resource_connection, 'authority', return_value=self.policy), patch.object(
                resource_connection, 'state_root', return_value=root
            ):
                store.write_text(json.dumps({self.ref: descriptor}))
                self.assertTrue(resource_connection.credential_inputs_ready(self.item))
                self.assertFalse(resource_connection.credential_inputs_ready(self.item | {'bindings': {}}))
                for bad in (descriptor | {'password': ''}, descriptor | {'login': 'other_writer'}, 'postgres://fixture'):
                    store.write_text(json.dumps({self.ref: bad}))
                    self.assertFalse(resource_connection.credential_inputs_ready(self.item))
                store.write_text(json.dumps({self.ref: descriptor}))
                (secrets / f'{self.login}.key').unlink()
                self.assertFalse(resource_connection.credential_inputs_ready(self.item))

    def test_only_certificate_mode_can_publish_and_verify_null_password(self):
        backend = Mock()
        configuration = Mock()
        configuration.conf.get.side_effect = [
            'airflow.secrets.local_filesystem.LocalFilesystemBackend',
            '{"connections_file_path":"/run/airflow-connections/connections.json"}',
        ] * 4
        result = SimpleNamespace(**self.contract['connection'], extra_dejson=self.contract['connection']['extra'])
        backend.LocalFilesystemBackend.return_value.get_connection.return_value = result
        with (
            tempfile.TemporaryDirectory() as directory,
            patch.dict(sys.modules, {'airflow.secrets.local_filesystem': backend, 'airflow.configuration': configuration}),
            patch.object(provision_connections, 'authority', return_value=self.policy) as provision_policy,
            patch.object(native_connection, 'authority', return_value=self.policy) as worker_policy,
            patch.object(native_connection, 'connectivity', return_value={'status': 'VERIFIED'}) as connectivity,
        ):
            store = Path(directory) / 'credentials.json'
            store.touch()
            proposed = provision_connections.resolve(self.contract, store)
            self.assertIsNone(proposed['password'])
            self.assertEqual(native_connection.verify_worker(self.contract), {'status': 'VERIFIED'})
            connectivity.assert_called_once_with(self.ref, proposed)
            result.password = 'synthetic-password'
            self.assertIsNone(provision_connections.resolve(self.contract, store))
            self.assertEqual(native_connection.verify_worker(self.contract), {'status': 'PENDING_WORKER_BACKEND'})
            result.password = None
            result.login = 'other_writer'
            self.assertIsNone(provision_connections.resolve(self.contract, store))
            self.assertEqual(native_connection.verify_worker(self.contract), {'status': 'DRIFT'})
            result.login = self.login
            provision_policy.return_value = worker_policy.return_value = self.default
            self.assertIsNone(provision_connections.resolve(self.contract, store))
            self.assertEqual(native_connection.verify_worker(self.contract), {'status': 'PENDING_WORKER_BACKEND'})

    def test_certificate_mode_keeps_the_lease_and_backend_as_gates(self):
        with self.assertRaisesRegex(ValueError, 'requires an authority verification'):
            postgres_authority.postgres_connection_verification(self.item, self.policy, Path('/fixture'))
        self.assertIsNone(postgres_authority.postgres_connection_verification(
            self.item | {'bindings': {}}, self.default, Path('/fixture')
        ))
        project = {'id': 'fixture', 'environment': 'production', 'components': ['airflow'],
                   'enabled': True, 'resource_envelopes': [self.item]}
        self.assertIn('AIRFLOW_CONN_FIXTURE_DATABASE', workload.public_connections([project]))
        model = workload._group_overlay([project], self.policy, target_environment='prd')
        worker = model['services']['worker']
        self.assertNotIn('AIRFLOW_CONN_FIXTURE_DATABASE', worker['environment'])
        tls_mounts = [volume for volume in worker['volumes'] if volume['target'].startswith('/run/project-secrets/')]
        self.assertEqual({volume['target'] for volume in tls_mounts}, {
            self.contract['connection']['extra'][field] for field in ('sslrootcert', 'sslcert', 'sslkey')
        })
        self.assertTrue(all(volume['read_only'] and not volume['bind']['create_host_path'] for volume in tls_mounts))

    def test_dbt_profile_keeps_tls_and_does_not_read_a_password_for_certificates(self):
        project = {
            'environment': 'production', 'dbt_connection_id': self.ref,
            'dbt_schema': 'staging', 'resource_envelopes': [self.item],
        }
        yml = 'profile: fixture_profile\n'
        target = dbt_profiles.profile(project, yml, self.policy)['fixture_profile']['outputs']['production']
        self.assertEqual(target['password'], '')
        self.assertEqual(target['sslmode'], 'verify-full')
        for field in ('sslrootcert', 'sslcert', 'sslkey'):
            self.assertEqual(target[field], self.contract['connection']['extra'][field])
        default = dbt_profiles.profile(project, yml, self.default)['fixture_profile']['outputs']['production']
        self.assertEqual(default['password'], "{{ env_var('DBT_ENV_SECRET_PASSWORD') }}")
