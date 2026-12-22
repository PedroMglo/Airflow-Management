"""Two generic dbt profiles and the credential-free native CLI boundary."""
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import yaml

from validation.dbt_parse import parse, validation_profile


class DbtParseTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name)
        self.project_dir=self.root/'airflow/dbt'
        self.project_dir.mkdir(parents=True)
        self.config=self.project_dir/'dbt_project.yml'
        self.config.write_text('name: alpha\nprofile: alpha_profile\n')

    def test_two_distinct_profiles_use_same_generic_validation(self):
        for name,environment in [('alpha_profile','development'),('beta-profile','production')]:
            self.config.write_text(yaml.safe_dump({'name':'example','profile':name}))
            profile=validation_profile(self.project_dir,environment)
            self.assertEqual(list(profile),[name])
            self.assertEqual(profile[name]['target'],environment)
            output=profile[name]['outputs'][environment]
            self.assertEqual(output['host'],'127.0.0.1')
            self.assertEqual(output['dbname'],'validation')
            self.assertEqual(output['password'],'validation-only-not-a-credential')

    def test_missing_ambiguous_or_dynamic_profile_rejected(self):
        for value in ['name: alpha\n','profile: null\n',
                      'profile: first\nprofile: second\n',
                      'profile: "{{ env_var(\'PROFILE\') }}"\n',
                      'profile: ../outside\n']:
            with self.subTest(value=value):
                self.config.write_text(value)
                with self.assertRaises(ValueError):
                    validation_profile(self.project_dir,'development')

    @patch('validation.dbt_parse.subprocess.run')
    def test_native_parse_uses_only_disposable_profile(self,run):
        def inspect(command,**kwargs):
            self.assertIn('--network',command)
            self.assertEqual(command[command.index('--network')+1],'none')
            self.assertEqual(command[command.index('--user')+1],'999:0')
            self.assertIn('--read-only',command)
            self.assertIn('parse',command)
            self.assertNotIn('--env',command)
            mounts=[command[i+1] for i,x in enumerate(command) if x=='--volume']
            self.assertEqual(len(mounts),2)
            profile=Path(mounts[1].split(':/profiles/profiles.yml:',1)[0])
            self.assertTrue(profile.is_file())
            self.assertEqual(yaml.safe_load(profile.read_text()),
                             validation_profile(self.project_dir,'conformance'))
            self.assertEqual(kwargs,{'check':True,'timeout':120})
        run.side_effect=inspect
        with patch.dict('os.environ',{'AIRFLOW_RUNTIME_UID':'999'}):
            parse(self.root,{'environment':'conformance','runtime':'/opt/airflow/runtimes/example'},'sha256:test')
        run.assert_called_once()
        mount=next(x for x in run.call_args.args[0] if ':/profiles/profiles.yml:' in x)
        self.assertFalse(Path(mount.split(':/profiles/profiles.yml:',1)[0]).exists())

    @patch('validation.dbt_parse.subprocess.run',side_effect=subprocess.CalledProcessError(1,['docker']))
    def test_parse_failure_is_not_swallowed(self,run):
        with self.assertRaises(subprocess.CalledProcessError):
            parse(self.root,{'environment':'conformance','runtime':'/opt/airflow/runtimes/example'},'sha256:test')
        run.assert_called_once()


if __name__=='__main__':unittest.main()
