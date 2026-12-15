"""PostgreSQL receipt gates preserve the existing Airflow Connection contract."""

import hashlib
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import postgres_authority as bridge


class PostgresAuthorityTests(unittest.TestCase):
    def setUp(self):
        self.state = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.folder = self.state / 'secrets' / 'postgres-authority' / 'fixture'
        self.folder.parent.mkdir(mode=0o700, parents=True)
        self.folder.mkdir(mode=0o700)
        key = self.folder / 'issuer.pem'
        key.write_bytes(b'public fixture')
        key.chmod(0o600)
        self.registration = {
            'project': 'fixture', 'instance': 'db_dev', 'manager_commit': 'a' * 40,
            'issuer_key_sha256': hashlib.sha256(key.read_bytes()).hexdigest(),
            'system_identifier_sha256': 'c' * 64,
        }
        self.policy = {'postgres_authority': {'fixture': self.registration}}
        self.item = {
            'kind': 'connection', 'id': 'fixture_db', 'project_id': 'fixture', 'environment': 'development',
            'request': {'request': {'project_id': 'fixture'}, 'credentials': {'secret_ref': 'fixture_login'},
                        'connection': {'conn_id': 'fixture_db', 'conn_type': 'postgres',
                                       'schema': 'fixture_db', 'login': 'fixture_login'}},
        }
        self.binding = {
            'project': 'fixture', 'instance': 'db_dev',
            'scope': {'environment': 'dev', 'system_identifier_sha256': 'c' * 64},
            'resource': {'database': 'fixture_db', 'role': 'fixture_login', 'credential_ref': 'fixture_login'},
        }
        self.write_evidence(self.binding)

    def write_evidence(self, binding):
        for kind, value in (('binding', binding), ('receipt', {})):
            path = self.folder / f'fixture_db.{kind}.json'
            path.write_text(json.dumps(value))
            path.chmod(0o600)

    def test_native_verifier_and_original_earlier_expiry_are_used(self):
        proof = {'verified_at': '2026-01-01T10:00:00Z', 'expires_at': '2026-01-01T10:30:00Z'}
        with (patch.object(bridge.subprocess, 'check_output', side_effect=['a' * 40, b'']),
              patch.object(bridge.subprocess, 'run',
                           return_value=subprocess.CompletedProcess([], 0, json.dumps(proof).encode())) as verifier):
            lease = bridge.postgres_connection_lease(self.item, self.policy, self.state)
        self.assertEqual(lease, '2026-01-01T10:30:00+00:00')
        self.assertEqual(verifier.call_args.args[0][-2:], ['--environment', 'dev'])

    def test_wrong_role_environment_and_key_are_blocked_before_verifier(self):
        with patch.object(bridge.subprocess, 'run') as verifier:
            self.write_evidence(self.binding | {'resource': self.binding['resource'] | {'role': 'wrong'}})
            with self.assertRaisesRegex(ValueError, 'does not match'):
                bridge.postgres_connection_lease(self.item, self.policy, self.state)
            self.write_evidence(self.binding)
            with self.assertRaisesRegex(ValueError, 'does not match'):
                bridge.postgres_connection_lease(self.item | {'environment': 'production'}, self.policy, self.state)
            self.registration['issuer_key_sha256'] = 'b' * 64
            with self.assertRaisesRegex(ValueError, 'issuer key differs'):
                bridge.postgres_connection_lease(self.item, self.policy, self.state)
            verifier.assert_not_called()

    def test_existing_unregistered_connections_retain_their_native_verification(self):
        with patch.object(bridge.subprocess, 'run') as verifier:
            self.assertIsNone(bridge.postgres_connection_lease(self.item, {}, self.state))
            request = self.item['request'] | {'connection': {'conn_type': 'smtp'}}
            self.assertIsNone(bridge.postgres_connection_lease(self.item | {'request': request}, self.policy, self.state))
            verifier.assert_not_called()

    def test_native_report_renews_a_receipt_and_drift_stops_it(self):
        for path, value in ((self.folder / 'fixture_db.issue', '42'),
                            (self.folder.parent / 'github-read-token', 'test-reader')):
            path.write_text(value)
            path.chmod(0o600)
        binding = self.binding | {'request_sha256': 'd' * 64, 'receipt_sha256': 'f' * 64}
        marker = '<!-- postgres-status:v1 ' + 'd' * 64 + ' -->'
        body = (marker + '\nEstado `VERIFIED` · PRE `PASS` · POST `PASS`.\n\n'
                'SHA-256 do recibo `' + 'e' * 64 + '`\n\n'
                '```json\n{"payload": {"issue": 42}}\n```')
        report = {'body': body, 'user': {'login': 'github-actions[bot]'}}
        with patch.object(bridge, 'pages', return_value=[report]) as pages:
            effective, _ = bridge.native_receipt(self.folder, 'fixture_db', binding)
            self.assertEqual(effective['receipt_sha256'], 'e' * 64)
            self.assertEqual(pages.call_args.args[0], 'repos/PedroMglo/PostgresSQL-Manager/issues/42/comments')
            report['body'] = marker + '\nEstado `DRIFT` · PRE `PASS` · POST `FAIL`.'
            with self.assertRaisesRegex(ValueError, 'withdrawn'):
                bridge.native_receipt(self.folder, 'fixture_db', binding)
