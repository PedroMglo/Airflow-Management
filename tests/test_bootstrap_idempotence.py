"""Bootstrap never rotates live credentials or overwrites an unrelated identity."""
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path[:0]=[str(Path(__file__).resolve().parents[1]/'scripts')]
import bootstrap_secrets as bootstrap


class BootstrapTests(unittest.TestCase):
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
