import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts import source_access


class SourceAccessTests(unittest.TestCase):
    def setUp(self):
        self.project = {'id': 'example', 'repository_slug': 'owner/example',
                        'repository': 'https://github.com/owner/example.git',
                        'source_key_secret': 'CONSUMER_READER_PRIVATE_KEY',
                        'source_app': {'app_id': 123, 'installation_id': 456}, 'branch': 'air-dev'}

    def test_strict_admin_registration_and_runtime_descriptor(self):
        settings = source_access.source_settings(self.project)
        self.assertEqual(settings['source_name'], 'example')
        self.assertEqual(settings['source_owner'], 'owner')
        self.assertEqual(source_access.source_connection(self.project), {
            'conn_type': 'git', 'host': 'file:///run/airflow-sources/example.git',
        })
        bad = self.project | {'source_app': {'app_id': True, 'installation_id': 456}}
        with self.assertRaises(ValueError):
            source_access.source_settings(bad)

    def test_app_fetch_uses_one_read_only_repository_and_revokes_token(self):
        token = 'synthetic-test-token-only'
        with (
            patch.object(source_access, 'app_jwt', return_value='fixture-jwt'),
            patch.object(source_access, 'github_request', side_effect=[{
                'token': token, 'permissions': {'contents': 'read', 'metadata': 'read'},
            }, None]) as request,
            patch.object(source_access.subprocess, 'run',
                         side_effect=subprocess.CalledProcessError(1, ['git'])) as git,
            self.assertRaises(subprocess.CalledProcessError),
        ):
            source_access.fetch_app_source(self.project, '/private', '/private/cache.git')
        self.assertEqual(request.call_args_list[0].args, (
            'app/installations/456/access_tokens', 'fixture-jwt', 'POST',
            {'repositories': ['example'], 'permissions': {'contents': 'read'}},
        ))
        self.assertEqual(request.call_args_list[1].args, ('installation/token', token, 'DELETE'))
        self.assertNotIn(token, ' '.join(git.call_args.args[0]))
        self.assertEqual(git.call_args.kwargs['env']['AIRFLOW_SOURCE_ACCESS_TOKEN'], token)

    def test_runtime_mirror_advertises_only_the_approved_commit(self):
        with tempfile.TemporaryDirectory() as temp:
            parent = Path(temp)
            repository = parent / 'repository.git'

            def git(*args, input=None, cwd=parent):
                return subprocess.run(['git', *args], cwd=cwd, input=input, text=True,
                                      check=True, capture_output=True).stdout.strip()

            git('init', '--bare', str(repository))
            tree = git('mktree', input='', cwd=repository)
            author = ['-c', 'user.name=Synthetic', '-c', 'user.email=test@example.invalid']
            reviewed = git(*author, 'commit-tree', tree, '-m', 'Reviewed', cwd=repository)
            newer = git(*author, 'commit-tree', tree, '-p', reviewed, '-m', 'Unreviewed', cwd=repository)
            git('update-ref', 'refs/remotes/origin/air-dev', newer, cwd=repository)
            source_access.publish_runtime_mirror(self.project | {'commit': reviewed}, parent / reviewed)
            mirror = parent / 'runtime.git'
            self.assertEqual(git('for-each-ref', '--format=%(refname) %(objectname)', cwd=mirror),
                             f'refs/heads/approved-{reviewed} {reviewed}')
            with self.assertRaises(subprocess.CalledProcessError):
                git('cat-file', '-e', newer + '^{commit}', cwd=mirror)


if __name__ == '__main__':
    unittest.main()
