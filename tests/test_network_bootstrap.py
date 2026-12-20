"""Trusted bootstrap blocks every new boot before Airflow or credential reads."""

import copy
import hashlib
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
import deployment_snapshot
import network_bootstrap as bootstrap


class NetworkBootstrapTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.challenge_path = self.folder / 'challenge.json'
        self.proof_path = self.folder / 'proof.json'
        self.challenge = {'schema': 1, 'nonce': 'a' * 64, 'network_namespace': 'net:[1234]',
                          'code_sha256': bootstrap.code_fingerprints()}
        self.worker = {'Id': 'c' * 64, 'Config': {
            'Env': [bootstrap.VARIABLE + '=required'], 'Entrypoint': bootstrap.ENTRYPOINT,
            'Healthcheck': {'Test': ['NONE']}}, 'Mounts': []}

    def wait(self, **kwargs):
        with (patch.object(bootstrap.os, 'readlink', return_value='net:[1234]'),
              patch.object(bootstrap.secrets, 'token_hex', return_value='a' * 64)):
            bootstrap.wait_for_network_policy(environ={bootstrap.VARIABLE: 'required'},
                challenge_path=self.challenge_path, proof_path=self.proof_path, timeout=0, **kwargs)

    def test_existing_workers_without_opt_in_do_not_read_or_write_metadata(self):
        with patch.object(bootstrap, 'atomic') as write, patch.object(bootstrap, 'read_metadata') as read:
            bootstrap.wait_for_network_policy(environ={})
        write.assert_not_called()
        read.assert_not_called()
        with self.assertRaises(ValueError):
            bootstrap.wait_for_network_policy(environ={bootstrap.VARIABLE: 'optional'})

    def test_missing_stale_and_wrong_namespace_proofs_never_release(self):
        variants = [None, self.challenge | {'nonce': 'b' * 64},
                    self.challenge | {'network_namespace': 'net:[5678]'}, {}]
        for value in variants:
            with self.subTest(value=value):
                if value is not None:
                    bootstrap.atomic(self.proof_path, value)
                with self.assertRaises(TimeoutError):
                    self.wait()
                self.assertEqual(bootstrap.read_metadata(self.challenge_path), self.challenge)

    def test_current_proof_releases_but_next_restart_requires_fresh_challenge(self):
        bootstrap.atomic(self.proof_path, self.challenge)
        self.wait()
        with (patch.object(bootstrap.os, 'readlink', return_value='net:[1234]'),
              patch.object(bootstrap.secrets, 'token_hex', return_value='b' * 64),
              self.assertRaises(TimeoutError)):
            bootstrap.wait_for_network_policy(environ={bootstrap.VARIABLE: 'required'},
                challenge_path=self.challenge_path, proof_path=self.proof_path, timeout=0)
        self.assertEqual(bootstrap.read_metadata(self.challenge_path)['nonce'], 'b' * 64)

    def test_proof_cannot_be_a_symlink_or_group_writable(self):
        bootstrap.atomic(self.proof_path, self.challenge)
        self.proof_path.chmod(0o660)
        with self.assertRaises(TimeoutError):
            self.wait()
        self.proof_path.chmod(0o600)
        link = self.folder / 'link'
        link.symlink_to(self.proof_path)
        with self.assertRaises(ValueError):
            bootstrap.read_metadata(link)

    def execute(self, worker, *args):
        if args[0] == 'sha256sum':
            name = Path(args[1]).name
            digest = hashlib.sha256((ROOT / 'scripts' / name).read_bytes()).hexdigest()
            return (digest + '  ' + args[1] + '\n').encode()
        if args[:3] == ('python', '-I', '-c'):
            return json.dumps(self.challenge).encode()
        if args[0] == 'readlink':
            return b'net:[1234]\n'
        raise AssertionError('Unexpected command')

    def test_control_checks_code_mode_namespace_and_backend_before_release(self):
        with (patch.object(bootstrap, '_backend', return_value=self.folder),
              patch.object(bootstrap, '_exec', side_effect=self.execute)):
            self.assertEqual(bootstrap.network_bootstrap_challenge(self.worker, 'fixture', {}), self.challenge)
            bootstrap.release_network_bootstrap(self.worker, 'fixture', {}, expected_challenge=self.challenge)
        self.assertEqual(bootstrap.read_metadata(self.folder / bootstrap.PROOF.name), self.challenge)
        for mutation in ('Env', 'Entrypoint', 'Healthcheck'):
            worker = copy.deepcopy(self.worker)
            worker['Config'][mutation] = {
                'Env': [], 'Entrypoint': ['/entrypoint'], 'Healthcheck': {'Test': ['CMD', 'airflow']},
            }[mutation]
            with self.subTest(mutation=mutation), self.assertRaises(ValueError):
                bootstrap.network_bootstrap_challenge(worker, 'fixture', {})

    def test_old_code_or_changed_namespace_blocks_control(self):
        for kind in ('code', 'namespace'):
            def execute(worker, *args, kind=kind):
                if kind == 'code' and args[0] == 'sha256sum':
                    return b'0000  entrypoint.py\n'
                if kind == 'namespace' and args[0] == 'readlink':
                    return b'net:[5678]\n'
                return self.execute(worker, *args)
            with (self.subTest(kind=kind), patch.object(bootstrap, '_backend', return_value=self.folder),
                  patch.object(bootstrap, '_exec', side_effect=execute), self.assertRaises(ValueError)):
                bootstrap.network_bootstrap_challenge(self.worker, 'fixture', {})

    def test_restart_between_acl_and_release_cannot_authorize_new_boot(self):
        changed = self.challenge | {'nonce': 'b' * 64}
        with (patch.object(bootstrap, 'network_bootstrap_challenge', return_value=changed),
              patch.object(bootstrap, 'atomic') as write, self.assertRaises(ValueError)):
            bootstrap.release_network_bootstrap(self.worker, 'fixture', {}, expected_challenge=self.challenge)
        write.assert_not_called()

    def test_snapshot_health_needs_current_proof_before_native_celery_probe(self):
        policy = {'project_profiles': {'fixture': 'dedicated'}, 'execution_profiles': {
            'dedicated': {'service': 'worker-fixture', 'scope': 'project', 'trusted_projects': ['fixture']}}}
        worker = self.worker | {'State': {'Running': True}}
        worker['Config'] = worker['Config'] | {
            'Labels': {'com.docker.compose.service': 'worker-fixture'}, 'Hostname': 'fixture-worker'}
        with (patch.object(deployment_snapshot, 'authority', return_value=policy),
              patch.object(deployment_snapshot, 'network_bootstrap_ready', side_effect=ValueError),
              patch.object(deployment_snapshot.subprocess, 'run') as probe):
            self.assertFalse(deployment_snapshot.healthy(worker))
            probe.assert_not_called()
        with (patch.object(deployment_snapshot, 'authority', return_value=policy),
              patch.object(deployment_snapshot, 'network_bootstrap_ready'),
              patch.object(deployment_snapshot.subprocess, 'run') as probe):
            self.assertTrue(deployment_snapshot.healthy(worker))
            self.assertEqual(probe.call_args.args[0][-2:], ['-d', 'celery@fixture-worker'])

    def test_snapshot_default_health_is_unchanged(self):
        self.assertTrue(deployment_snapshot.healthy({
            'Config': {}, 'State': {'Health': {'Status': 'healthy'}}}))
        self.assertFalse(deployment_snapshot.healthy({'Config': {}, 'State': {}}))

    def test_ready_readback_rejects_stale_proof(self):
        with (patch.object(bootstrap, '_backend', return_value=self.folder),
              patch.object(bootstrap, 'network_bootstrap_challenge', return_value=self.challenge)):
            bootstrap.atomic(self.folder / bootstrap.PROOF.name, self.challenge | {'nonce': 'b' * 64})
            with self.assertRaises(ValueError):
                bootstrap.network_bootstrap_ready(self.worker, 'fixture', {})
            bootstrap.atomic(self.folder / bootstrap.PROOF.name, self.challenge)
            bootstrap.network_bootstrap_ready(self.worker, 'fixture', {})

    def test_control_writer_requires_private_exact_read_only_backend(self):
        worker = self.worker | {'Mounts': [{'Destination': '/run/airflow-connections',
            'Source': str(self.folder), 'Type': 'bind', 'RW': False}]}
        with patch('platform_environment.worker_backend', return_value=self.folder):
            self.assertEqual(bootstrap._backend(worker, 'fixture', {}), self.folder)
            self.folder.chmod(0o755)
            with self.assertRaises(ValueError):
                bootstrap._backend(worker, 'fixture', {})
            self.folder.chmod(0o700)
            worker['Mounts'][0]['RW'] = True
            with self.assertRaises(ValueError):
                bootstrap._backend(worker, 'fixture', {})

    def test_challenge_reader_rejects_symlink_and_oversize_before_output(self):
        script = bootstrap.READ_CHALLENGE.replace(str(bootstrap.CHALLENGE), str(self.challenge_path))
        target = self.folder / 'fixture-private-file'
        target.write_bytes(b'private fixture bytes')
        self.challenge_path.symlink_to(target)
        result = subprocess.run([sys.executable, '-I', '-c', script], check=False, capture_output=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(result.stdout, b'')
        self.challenge_path.unlink()
        self.challenge_path.write_bytes(b'x' * 1025)
        self.challenge_path.chmod(0o600)
        result = subprocess.run([sys.executable, '-I', '-c', script], check=False, capture_output=True)
        self.assertNotEqual(result.returncode, 0)
        self.assertEqual(result.stdout, b'')

    def test_upgrade_snapshot_accepts_pinned_old_code_without_releasing_a_new_boot(self):
        self.challenge['code_sha256'] = dict.fromkeys(bootstrap.CODE_FILES, 'b' * 64)
        bootstrap.atomic(self.folder / bootstrap.PROOF.name, self.challenge)

        def execute(worker, *args):
            if args[0] == 'sha256sum':
                return ('b' * 64 + '  ' + args[1] + '\n').encode()
            return self.execute(worker, *args)

        with (patch.object(bootstrap, '_backend', return_value=self.folder),
              patch.object(bootstrap, '_exec', side_effect=execute)):
            with self.assertRaises(ValueError):
                bootstrap.network_bootstrap_challenge(self.worker, 'fixture', {})
            bootstrap.network_bootstrap_ready(self.worker, 'fixture', {})

    def test_entrypoint_guard_precedes_secret_reads_and_official_entrypoint(self):
        source = (ROOT / 'scripts/entrypoint.py').read_text()
        guard = source.index('wait_for_network_policy()')
        self.assertLess(guard, source.index("root = Path('/run/airflow-secrets')"))
        self.assertLess(guard, source.index('os.execv('))


if __name__ == '__main__':
    unittest.main()
