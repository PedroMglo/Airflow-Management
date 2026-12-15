"""Bootstrap never rotates live credentials or overwrites an unrelated identity."""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path[:0]=[str(Path(__file__).resolve().parents[1]/'scripts')]
import bootstrap_secrets as bootstrap


class BootstrapTests(unittest.TestCase):
    def test_consumes_delivered_postgres_identity_without_issuer_key(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            ca = root / 'issuer'
            ca.mkdir(mode=0o700)
            identity = root / 'identity'
            identity.mkdir(mode=0o700)
            subprocess.run(['openssl', 'req', '-x509', '-newkey', 'rsa:2048', '-nodes',
                            '-keyout', str(ca/'ca.key'), '-out', str(ca/'ca.crt'),
                            '-days', '1', '-subj', '/CN=disposable-test-ca'], check=True,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            bootstrap.certificate(identity, ca, 'test_role')
            bootstrap.write_once(identity/'database-password', 'test-only-password')
            bootstrap.write_once(identity/'identity.json', json.dumps({
                'environment': 'dev', 'database': 'test_database', 'role': 'test_role'}))
            known_hosts = root / 'known_hosts'
            known_hosts.write_text('fixture only')
            config = {'id': 'dev', 'metadata_database': 'test_database', 'metadata_role': 'test_role'}
            with (patch.object(bootstrap, 'environment', return_value=config),
                  patch.object(bootstrap, 'load_manifests', return_value=[]),
                  patch.object(bootstrap, 'certificate', side_effect=AssertionError('unexpected signing'))):
                target = root/'state'
                bootstrap.bootstrap(None, known_hosts, state_directory=target, postgres_identity_dir=identity)
                bootstrap.bootstrap(None, known_hosts, state_directory=target, postgres_identity_dir=identity)
                for name in ('client.crt', 'client.key', 'ca.crt', 'database-password'):
                    self.assertEqual((target/'secrets'/name).read_bytes(), (identity/name).read_bytes())
                config['id'] = 'prd'
                with self.assertRaisesRegex(ValueError,'differs from the environment'):
                    bootstrap.bootstrap(None, known_hosts, state_directory=root/'prd', postgres_identity_dir=identity)
                self.assertFalse((root/'prd').exists())

    def test_existing_file_requires_same_content_and_private_mode(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)/'token'
            bootstrap.write_once(path,'unchanged')
            bootstrap.write_once(path,'unchanged')
            self.assertEqual(path.stat().st_mode&0o777,0o600)
            with self.assertRaisesRegex(ValueError,'migration required'):bootstrap.write_once(path,'new')
            self.assertEqual(bootstrap.token(path.parent,path.name),'unchanged')
            link=path.parent/'link';link.symlink_to(path)
            with self.assertRaisesRegex(ValueError,'linked'):bootstrap.write_once(link,'unchanged')
            path.chmod(0o644)
            with self.assertRaisesRegex(ValueError,'0600'):bootstrap.token(path.parent,path.name)

    def test_wrong_environment_does_not_create_new_secret(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);folder=root/'secrets';folder.mkdir()
            (folder/'database-uri').write_text('postgresql://dev@postgres/dev')
            with patch.object(bootstrap,'state_root',return_value=root),patch.object(bootstrap,'environment',return_value={'id':'prd','metadata_database':'prd','metadata_role':'prd'}),self.assertRaisesRegex(ValueError,'migration required'):
                bootstrap.bootstrap(root,root/'known_hosts')
            self.assertEqual([p.name for p in folder.iterdir()],['database-uri'])


if __name__=='__main__':unittest.main()
