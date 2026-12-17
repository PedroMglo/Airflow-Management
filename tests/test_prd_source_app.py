import stat
import sys
import tempfile
import unittest
from contextlib import nullcontext
from pathlib import Path
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
import provision_prd_source_app as provision


class ProductionSourceAppTests(unittest.TestCase):
    def setUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.state = Path(directory) / 'environments' / 'prd'
        self.state.mkdir(mode=0o700, parents=True)
        self.project = {'source_app': {'app_id': 6251864}}
        self.target = provision.app_key_path(self.state, self.project)
        self.check_revision = Mock()
        self.verify = self.enterContext(patch.object(provision, 'verify_source'))

    def install(self, secret=b'synthetic-test-value'):
        return provision.install(self.state, self.project, secret, self.check_revision)

    def test_verified_input_is_installed_once_with_private_mode(self):
        def verify_candidate(project, path):
            self.assertFalse(self.target.exists())
            self.assertEqual(path.read_bytes(), b'synthetic-test-value\n')
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)

        self.verify.side_effect = verify_candidate
        self.assertEqual(self.install(), 'INSTALLED_VERIFIED')
        self.assertEqual(self.target.read_bytes(), b'synthetic-test-value\n')
        self.check_revision.assert_called_once_with()
        self.verify.side_effect = None
        self.assertEqual(self.install(b'different-value'), 'ALREADY_VERIFIED')
        self.verify.assert_called_with(self.project, self.target)
        self.assertEqual(self.target.read_bytes(), b'synthetic-test-value\n')
        self.assertEqual(list(self.target.parent.iterdir()), [self.target])

    def test_unverified_git_or_changed_main_produces_no_key(self):
        for failure in (self.verify, self.check_revision):
            with self.subTest(failure=failure):
                failure.side_effect = ValueError('synthetic refusal')
                with self.assertRaises(ValueError):
                    self.install()
                self.assertEqual(list(self.target.parent.iterdir()), [])
                failure.side_effect = None

    def test_symlink_and_insecure_existing_file_are_refused(self):
        self.target.parent.mkdir(mode=0o700)
        self.target.symlink_to(self.state / 'absent')
        with self.assertRaises(ValueError):
            self.install()
        self.target.unlink()
        self.target.write_bytes(b'old-test-value')
        self.target.chmod(0o644)
        with self.assertRaises(ValueError):
            self.install()
        self.verify.assert_not_called()
        self.assertEqual(self.target.read_bytes(), b'old-test-value')

    def test_symlinked_source_directory_is_refused(self):
        other = self.state / 'other'
        other.mkdir(mode=0o700)
        self.target.parent.symlink_to(other, target_is_directory=True)
        with self.assertRaises(ValueError):
            self.install()
        self.assertEqual(list(other.iterdir()), [])

    def test_insecure_deploy_lock_is_refused_before_github_calls(self):
        lock = self.state / 'deploy.lock'
        lock.touch(mode=0o600)
        lock.chmod(0o666)
        with (
            patch.object(provision, 'environment', return_value={'id': 'prd'}),
            patch.object(provision, 'state_root', return_value=self.state),
            patch.object(provision, 'reviewed_main') as review,
            self.assertRaisesRegex(ValueError, 'deployment lock'),
        ):
            provision.main(b'synthetic-test-value')
        review.assert_not_called()


class SourceRegistrationTests(unittest.TestCase):
    def setUp(self):
        self.project = {
            'source_app': {'app_id': 6251864, 'installation_id': 101},
            'source_key_secret': 'FIXTURE_READER',
            'repository_slug': 'Owner/example',
            'commit': 'a' * 40,
        }
        self.app = {'id': 6251864, 'permissions': {'contents': 'read', 'metadata': 'read'}}
        self.installation = {
            'id': 101, 'app_id': 6251864, 'account': {'login': 'owner'},
            'repository_selection': 'selected', 'suspended_at': None,
            'permissions': {'contents': 'read', 'metadata': 'read'},
        }

    def test_checks_native_app_scope_before_proving_commit_access(self):
        with (
            patch.object(provision, 'app_jwt', return_value='fixture-jwt'),
            patch.object(provision, 'installation_token', return_value=nullcontext('scoped-token')),
            patch.object(provision, 'github_request', side_effect=[
                self.app, self.installation, {'sha': self.project['commit']},
            ]) as api,
        ):
            provision.verify_source(self.project, Path('/fixture/app.pem'))
        self.assertEqual([call.args for call in api.call_args_list], [
            ('app', 'fixture-jwt', 'GET'),
            ('app/installations/101', 'fixture-jwt', 'GET'),
            ('repos/Owner/example/git/commits/' + 'a' * 40, 'scoped-token', 'GET'),
        ])

    def test_broader_or_wrong_installation_scope_is_refused_before_minting(self):
        for app_delta, installation_delta in [
            ({'id': 102}, {}),
            ({'permissions': {'contents': 'write'}}, {}),
            ({}, {'id': 102}),
            ({}, {'app_id': 102}),
            ({}, {'permissions': {'contents': 'read', 'issues': 'write'}}),
            ({}, {'repository_selection': 'all'}),
            ({}, {'suspended_at': '2026-01-01T00:00:00Z'}),
            ({}, {'account': {'login': 'different-owner'}}),
        ]:
            with (
                self.subTest(app=app_delta, installation=installation_delta),
                patch.object(provision, 'app_jwt', return_value='fixture-jwt'),
                patch.object(provision, 'github_request', side_effect=[
                    self.app | app_delta, self.installation | installation_delta,
                ]),
                patch.object(provision, 'installation_token') as token,
                self.assertRaises(ValueError),
            ):
                provision.verify_source(self.project, Path('/fixture/app.pem'))
            token.assert_not_called()
