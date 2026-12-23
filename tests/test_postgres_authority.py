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
            verification = bridge.postgres_connection_verification(self.item, self.policy, self.state)
        self.assertEqual(verification, bridge.ConnectionVerification('2026-01-01T10:30:00+00:00'))
        self.assertEqual(verifier.call_args.args[0][-2:], ['--environment', 'dev'])

    def test_wrong_role_environment_and_key_are_blocked_before_verifier(self):
        with patch.object(bridge.subprocess, 'run') as verifier:
            self.write_evidence(self.binding | {'resource': self.binding['resource'] | {'role': 'wrong'}})
            with self.assertRaisesRegex(ValueError, 'does not match'):
                bridge.postgres_connection_verification(self.item, self.policy, self.state)
            self.write_evidence(self.binding)
            with self.assertRaisesRegex(ValueError, 'does not match'):
                bridge.postgres_connection_verification(self.item | {'environment': 'production'}, self.policy, self.state)
            self.registration['issuer_key_sha256'] = 'b' * 64
            with self.assertRaisesRegex(ValueError, 'issuer key differs'):
                bridge.postgres_connection_verification(self.item, self.policy, self.state)
            verifier.assert_not_called()

    def test_existing_unregistered_connections_retain_their_native_verification(self):
        with patch.object(bridge.subprocess, 'run') as verifier:
            self.assertIsNone(bridge.postgres_connection_verification(self.item, {}, self.state))
            request = self.item['request'] | {'connection': {'conn_type': 'smtp'}}
            self.assertIsNone(bridge.postgres_connection_verification(self.item | {'request': request}, self.policy, self.state))
            verifier.assert_not_called()

    def test_public_report_keeps_the_recent_receipt_verifier(self):
        self.registration['receipt_source'] = 'github'
        result = subprocess.CompletedProcess([], 0, b'{"verified_at": "2026-01-01T10:00:00Z"}')
        with (patch.object(bridge.subprocess, 'check_output', side_effect=['a' * 40, b'']),
              patch.object(bridge, 'native_receipt', return_value=(self.binding, '{}')),
              patch.object(bridge.subprocess, 'run', return_value=result) as verifier):
            verification = bridge.postgres_connection_verification(self.item, self.policy, self.state)
        self.assertEqual(verification, bridge.ConnectionVerification('2026-01-01T12:00:00+00:00'))
        self.assertEqual(verifier.call_args.args[0][4], 'verify-receipt')

    def test_selected_verifier_can_be_staged_without_replacing_the_legacy_checkout(self):
        root = self.state / 'tools' / 'postgres-authority'
        candidate = root / 'checkouts' / self.registration['manager_commit']
        candidate.mkdir(parents=True)
        proof = subprocess.CompletedProcess([], 0, b'{"verified_at": "2026-01-01T10:00:00Z"}')
        with (patch.object(bridge.subprocess, 'check_output', side_effect=['a' * 40, b'']),
              patch.object(bridge.subprocess, 'run', return_value=proof) as verifier):
            bridge.postgres_connection_verification(self.item, self.policy, self.state)
            self.assertEqual(verifier.call_args.kwargs['cwd'], candidate)
        with (patch.object(bridge.subprocess, 'check_output', return_value='b' * 40),
              patch.object(bridge.subprocess, 'run') as verifier,
              self.assertRaisesRegex(ValueError, 'at the approved clean revision')):
            bridge.postgres_connection_verification(self.item, self.policy, self.state)
        verifier.assert_not_called()

    def test_connection_scoped_authorities_use_their_own_key_scope_and_revision(self):
        connections = {'fixture_db': self.registration.copy()}
        self.policy['postgres_authority']['fixture'] = {'connections': connections}
        first_key = self.folder / 'fixture_db.issuer.pem'
        first_key.write_bytes(b'public fixture')
        first_key.chmod(0o600)
        other_key = self.folder / 'fixture_other.issuer.pem'
        other_key.write_bytes(b'other public fixture')
        other_key.chmod(0o600)
        connections['fixture_other'] = self.registration | {
            'project': 'other', 'instance': 'other_dev', 'receipt_commit': 'b' * 40,
            'receipt_source': 'github', 'receipt_repository': 'PedroMglo/postgresql-dev-authority',
            'issuer_key_sha256': hashlib.sha256(other_key.read_bytes()).hexdigest(),
            'system_identifier_sha256': 'd' * 64,
        }
        other = self.item | {
            'id': 'fixture_other',
            'request': self.item['request'] | {
                'credentials': {'secret_ref': 'other_login'},
                'connection': {'conn_id': 'fixture_other', 'conn_type': 'postgres',
                               'schema': 'other_db', 'login': 'other_login'},
            },
        }
        other_binding = {
            'project': 'other', 'instance': 'other_dev',
            'scope': {'environment': 'dev', 'system_identifier_sha256': 'd' * 64},
            'resource': {'database': 'other_db', 'role': 'other_login', 'credential_ref': 'other_login'},
        }
        for suffix, value in (('binding', other_binding), ('receipt', {})):
            path = self.folder / f'fixture_other.{suffix}.json'
            path.write_text(json.dumps(value))
            path.chmod(0o600)
        proof = {'verified_at': '2026-01-01T10:00:00Z'}
        with (patch.object(bridge.subprocess, 'check_output', side_effect=['a' * 40, b''] * 2),
              patch.object(bridge, 'native_receipt', return_value=(other_binding, '{}')) as native,
              patch.object(bridge.subprocess, 'run',
                           return_value=subprocess.CompletedProcess([], 0, json.dumps(proof).encode())) as verifier):
            self.assertEqual(bridge.postgres_connection_verification(self.item, self.policy, self.state),
                             bridge.ConnectionVerification('2026-01-01T12:00:00+00:00'))
            self.assertEqual(bridge.postgres_connection_verification(other, self.policy, self.state),
                             bridge.ConnectionVerification(None))
        first, second = [call.args[0] for call in verifier.call_args_list]
        self.assertEqual(first[-4:], [str(first_key), 'a' * 40, '--environment', 'dev'])
        self.assertEqual(second[-4:], [str(other_key), 'b' * 40, '--environment', 'dev'])
        native.assert_called_once_with(self.folder, 'fixture_other', other_binding,
                                       'PedroMglo/postgresql-dev-authority', repository_id=None)

    def test_connection_scope_never_falls_back_to_project_or_another_connection(self):
        for registration in (
            None,
            [],
            True,
            {'connections': {}},
            {'connections': {'fixture_other': self.registration}},
            {'connections': {'fixture_db': None}},
            {'connections': {'fixture_db': {}}},
            {'connections': {'fixture_db': {'connections': {}}}},
            {'connections': {'fixture_db': self.registration}} | self.registration,
            {'connections': []},
        ):
            with (self.subTest(registration=registration),
                  patch.object(bridge.subprocess, 'run') as verifier,
                  self.assertRaises((ValueError, TypeError))):
                self.policy['postgres_authority']['fixture'] = registration
                bridge.postgres_connection_verification(self.item, self.policy, self.state)
            verifier.assert_not_called()

    def test_connection_scope_does_not_reuse_the_legacy_key_or_a_different_scope(self):
        self.policy['postgres_authority']['fixture'] = {'connections': {'fixture_db': self.registration}}
        with (patch.object(bridge.subprocess, 'run') as verifier,
              self.assertRaises(FileNotFoundError)):
            bridge.postgres_connection_verification(self.item, self.policy, self.state)
        verifier.assert_not_called()
        key = self.folder / 'fixture_db.issuer.pem'
        key.write_bytes(b'public fixture')
        key.chmod(0o600)
        mismatches = (
            self.binding | {'project': 'other'},
            self.binding | {'instance': 'other_dev'},
            self.binding | {'scope': self.binding['scope'] | {'environment': 'prd'}},
            self.binding | {'resource': self.binding['resource'] | {'role': 'other_login'}},
            self.binding | {'resource': self.binding['resource'] | {'credential_ref': 'other_credential'}},
        )
        for binding in mismatches:
            self.write_evidence(binding)
            with (self.subTest(binding=binding), patch.object(bridge.subprocess, 'run') as verifier,
                  self.assertRaisesRegex(ValueError, 'does not match')):
                bridge.postgres_connection_verification(self.item, self.policy, self.state)
            verifier.assert_not_called()

    def test_connection_scope_keeps_other_providers_outside_the_postgres_gate(self):
        self.policy['postgres_authority']['fixture'] = {'connections': {}}
        request = self.item['request'] | {'connection': {'conn_type': 'smtp'}}
        self.assertIsNone(bridge.postgres_connection_verification(
            self.item | {'request': request}, self.policy, self.state))

    def test_separate_authority_requires_explicit_connection_scope_and_private_identity(self):
        repository = 'example-org/ledger-authority'
        registration = self.registration | {
            'receipt_source': 'github', 'receipt_repository': repository, 'receipt_commit': 'b' * 40,
            'private_authority_repository_id': 123,
        }
        with patch.object(bridge, 'gh') as getter:
            for entry in (
                registration,
                {'connections': {'fixture_db': registration | {'receipt_source': 'file'}}},
                {'connections': {'fixture_db': registration | {'private_authority_repository_id': True}}},
                {'connections': {'fixture_db': registration | {'private_authority_repository_id': None}}},
                {'connections': {'fixture_db': registration | {'receipt_repository': 'example-org/..'}}},
                {'connections': {'fixture_db': registration | {
                    'receipt_repository': 'pedromglo/POSTGRESQL-prd-authority',
                }}},
            ):
                with (self.subTest(entry=entry),
                      self.assertRaisesRegex(ValueError, 'separate private PostgreSQL authority')):
                    self.policy['postgres_authority']['fixture'] = entry
                    bridge.postgres_connection_verification(self.item, self.policy, self.state)
            getter.assert_not_called()

        self.policy['postgres_authority']['fixture'] = {'connections': {'fixture_db': registration}}
        for path, value in ((self.folder / 'fixture_db.issue', '42'),
                            (self.folder / 'fixture_db.issuer.pem', 'public fixture'),
                            (self.folder.parent / 'repository-123.github-read-token', 'separate-reader')):
            path.write_text(value)
            path.chmod(0o600)
        digest = 'd' * 64
        self.write_evidence(self.binding | {'request_sha256': digest})
        metadata = {'id': 123, 'full_name': repository, 'visibility': 'private'}
        bot = {'login': 'github-actions[bot]'}
        ticket = {
            'body': f'<!-- postgres-request:v1 {digest} {"a" * 40} -->',
            'state': 'closed', 'state_reason': 'completed', 'user': bot,
            'labels': [{'name': 'pg-state:VERIFIED'}],
        }
        report = {'body': (f'<!-- postgres-status:v1 {digest} -->\n'
                           'Estado `VERIFIED` · PRE `PASS` · POST `PASS`.\n\n'
                           f'SHA-256 do recibo `{"e" * 64}`\n\n'
                           '```json\n{"payload": {"issue": 42}}\n```'), 'user': bot}
        proof = subprocess.CompletedProcess([], 0, b'{"verified_at": "2026-01-01T10:00:00Z"}')
        endpoint = f'repos/{repository}'
        with (patch.object(bridge.subprocess, 'check_output', side_effect=['a' * 40, b'']),
              patch.object(bridge.subprocess, 'run', return_value=proof) as verifier,
              patch.object(bridge, 'gh', side_effect=[metadata, ticket, [report]]) as getter):
            self.assertEqual(bridge.postgres_connection_verification(self.item, self.policy, self.state),
                             bridge.ConnectionVerification(None))
            self.assertEqual([call.args for call in getter.call_args_list],
                             [('GET', endpoint), ('GET', endpoint + '/issues/42'),
                              ('GET', endpoint + '/issues/42/comments?per_page=100&page=1')])
            self.assertTrue(all(call.kwargs == {'token': 'separate-reader'} for call in getter.call_args_list))
            self.assertEqual(verifier.call_args.args[0][-3:], ['b' * 40, '--environment', 'dev'])

        for delta in ({'id': 124}, {'visibility': 'public'}, {'full_name': 'other-org/ledger-authority'}):
            with (self.subTest(delta=delta),
                  patch.object(bridge.subprocess, 'check_output', side_effect=['a' * 40, b'']),
                  patch.object(bridge.subprocess, 'run') as verifier,
                  patch.object(bridge, 'gh', return_value=metadata | delta) as getter,
                  self.assertRaisesRegex(ValueError, 'authority identity or visibility differs')):
                bridge.postgres_connection_verification(self.item, self.policy, self.state)
            getter.assert_called_once_with('GET', endpoint, token='separate-reader')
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

    def test_private_receipt_uses_its_authority_and_a_distinct_receipt_revision(self):
        repository = 'PedroMglo/postgresql-dev-authority'
        self.registration.update(receipt_source='github', receipt_repository=repository, receipt_commit='b' * 40)
        for path, value in ((self.folder / 'fixture_db.issue', '42'),
                            (self.folder.parent / 'postgresql-dev-authority.github-read-token', 'private-reader')):
            path.write_text(value)
            path.chmod(0o600)
        digest = 'd' * 64
        self.write_evidence(self.binding | {'request_sha256': digest, 'receipt_sha256': 'e' * 64})
        marker = f'<!-- postgres-status:v1 {digest} -->'
        bot = {'login': 'github-actions[bot]'}
        ticket = {
            'body': f'<!-- postgres-request:v1 {digest} {"f" * 40} -->\nPedido.',
            'state': 'closed', 'state_reason': 'completed', 'user': bot,
            'labels': [{'name': 'pg-state:VERIFIED'}],
        }
        report = {'body': (f'{marker}\nEstado `VERIFIED` · PRE `PASS` · POST `PASS`.\n\n'
                           f'SHA-256 do recibo `{"e" * 64}`\n\n'
                           '```json\n{"payload": {"issue": 42}}\n```'), 'user': bot}
        proof = {'verified_at': '2026-01-01T10:00:00Z'}
        endpoint = f'repos/{repository}/issues/42'

        def verify(command, **_):
            self.assertEqual(command[-3:], ['b' * 40, '--environment', 'dev'])
            return subprocess.CompletedProcess(command, 0, json.dumps(proof).encode())

        with (patch.object(bridge.subprocess, 'check_output', side_effect=['a' * 40, b'']),
              patch.object(bridge.subprocess, 'run', side_effect=verify) as verifier,
              patch.object(bridge, 'gh', side_effect=lambda method, path, *, token: {
                  ('GET', endpoint, 'private-reader'): ticket,
                  ('GET', endpoint + '/comments?per_page=100&page=1', 'private-reader'): [report],
              }[(method, path, token)]) as getter):
            self.assertEqual(bridge.postgres_connection_verification(self.item, self.policy, self.state),
                             bridge.ConnectionVerification(None))
            self.assertEqual(getter.call_count, 2)
            verifier.assert_called_once()

        for expires_at, expected in ((None, None), ('2026-02-01T10:30:00Z', '2026-02-01T10:30:00+00:00')):
            payload = proof if expires_at is None else proof | {'expires_at': expires_at}
            result = subprocess.CompletedProcess([], 0, json.dumps(payload).encode())
            with (self.subTest(expires_at=expires_at),
                  patch.object(bridge.subprocess, 'check_output', side_effect=['a' * 40, b'']),
                  patch.object(bridge.subprocess, 'run', return_value=result) as verifier,
                  patch.object(bridge, 'gh', side_effect=[ticket, [report]])):
                self.assertEqual(bridge.postgres_connection_verification(self.item, self.policy, self.state),
                                 bridge.ConnectionVerification(expected))
                self.assertEqual(verifier.call_args.args[0][4], 'verify-connect-receipt')

        ticket['state'] = 'open'
        with (patch.object(bridge, 'gh', return_value=ticket),
              patch.object(bridge, 'pages') as pages,
              self.assertRaisesRegex(ValueError, 'canonical issue')):
            bridge.native_receipt(self.folder, 'fixture_db', self.binding | {'request_sha256': digest}, repository)
        pages.assert_not_called()

        ticket['state'] = 'closed'
        for label in ('REVOKED', 'DRIFT'):
            ticket['labels'] = [{'name': f'pg-state:{label}'}]
            with (self.subTest(label=label),
                  patch.object(bridge.subprocess, 'check_output', side_effect=['a' * 40, b'']),
                  patch.object(bridge.subprocess, 'run') as verifier,
                  patch.object(bridge, 'gh', return_value=ticket),
                  patch.object(bridge, 'pages') as pages,
                  self.assertRaisesRegex(ValueError, 'canonical issue')):
                bridge.postgres_connection_verification(self.item, self.policy, self.state)
            verifier.assert_not_called()
            pages.assert_not_called()

        ticket['labels'] = [{'name': 'pg-state:VERIFIED'}]
        drift = {'body': marker + '\nEstado `DRIFT` · PRE `CHECKED` · POST `MISMATCH`.', 'user': bot}
        with (patch.object(bridge.subprocess, 'check_output', side_effect=['a' * 40, b'']),
              patch.object(bridge.subprocess, 'run') as verifier,
              patch.object(bridge, 'gh', return_value=ticket),
              patch.object(bridge, 'pages', return_value=[drift]),
              self.assertRaisesRegex(ValueError, 'withdrawn or not yet verified')):
            bridge.postgres_connection_verification(self.item, self.policy, self.state)
        verifier.assert_not_called()

        self.registration['receipt_repository'] = 'PedroMglo/postgresql-prd-authority'
        with self.assertRaisesRegex(ValueError, 'Invalid PostgreSQL authority repository'):
            bridge.postgres_connection_verification(self.item, self.policy, self.state)

        self.registration['receipt_repository'] = repository
        self.registration.pop('receipt_commit')
        with self.assertRaisesRegex(ValueError, 'receipt revision'):
            bridge.postgres_connection_verification(self.item, self.policy, self.state)
