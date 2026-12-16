"""Concurrent approvals cannot grant new resources or invalidate an old release."""
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'scripts'))
import approval_registry as registry
from approval_registry import StaleAdministrativeSnapshot, approved_decision


class ApprovalSnapshotTests(unittest.TestCase):
    @patch('resource_requests.authority',return_value={'repository':'owner/manager'})
    @patch('resource_requests.gh')
    @patch('approval_registry.subprocess.run')
    @patch('approval_registry.require_approval_snapshot',side_effect=StaleAdministrativeSnapshot('changed'))
    def test_incompatible_or_missing_snapshot_aborts_without_resource_decision(self,check,run,api,authority):
        api.return_value={'protected':True,'commit':{'sha':'a'*40}}
        for code,stdout in [(0,'b'*40+'\n'),(1,'')]:
            run.reset_mock();run.return_value=subprocess.CompletedProcess([],code,stdout=stdout)
            with self.assertRaises(StaleAdministrativeSnapshot):approved_decision({})
            self.assertEqual(run.call_count,1)
            self.assertEqual(run.call_args.args[0][-2:],['rev-parse','HEAD'])

    @patch('resource_requests.authority',return_value={'repository':'owner/manager'})
    @patch('resource_requests.gh',return_value={'protected':False})
    @patch('approval_registry.subprocess.run')
    def test_unprotected_source_still_grants_nothing(self,run,api,authority):
        self.assertIsNone(approved_decision({}))
        run.assert_not_called()

    @patch('resource_requests.authority',return_value={'repository':'owner/manager'})
    @patch('resource_requests.gh',return_value={'protected':True,'commit':{'sha':'c'*40}})
    @patch('approval_registry.require_approval_snapshot')
    @patch('approval_registry.subprocess.run')
    def test_new_additive_approval_is_not_a_grant_in_pinned_transaction(self,run,check,api,authority):
        run.side_effect=[subprocess.CompletedProcess([],0,stdout='a'*40+'\n'),
                         subprocess.CompletedProcess([],1,stdout='')]
        item={'project_id':'example','kind':'runtime','id':'example_runtime','request_sha256':'b'*64}
        self.assertIsNone(approved_decision(item))
        check.assert_called_once_with('a'*40,'c'*40)
        self.assertIn('a'*40+':'+registry.record_path(item),run.call_args.args[0])

    @patch.dict('os.environ',{'GH_TOKEN':'fixture credential'})
    @patch('resource_requests.authority',return_value={'repository':'owner/manager'})
    @patch('approval_registry.subprocess.run')
    def test_missing_remote_objects_fail_closed_without_token_in_arguments(self,run,authority):
        registry.require_approval_snapshot.cache_clear()
        run.side_effect=[subprocess.CompletedProcess([],1),subprocess.TimeoutExpired(['git','fetch'],60)]
        with self.assertRaisesRegex(StaleAdministrativeSnapshot,'verify newer'):
            registry.require_approval_snapshot('a'*40,'b'*40)
        call=run.call_args
        self.assertNotIn('fixture credential',' '.join(call.args[0]))
        self.assertEqual(call.kwargs['env']['GIT_CONFIG_KEY_0'],'http.https://github.com/.extraheader')
        self.assertEqual(call.kwargs['timeout'],60)

    def test_merge_metadata_is_reused_and_live_authority_is_rechecked(self):
        commit = 'a' * 40
        source_commit = 'b' * 40
        repo = 'owner/manager'
        item = {'project_id': 'example', 'kind': 'runtime', 'id': 'example_runtime',
                'request_sha256': 'c' * 64, 'environment': 'development',
                'repository': 'owner/example', 'branch': 'air-dev', 'commit': source_commit,
                'path': 'airflow/contracts/runtimes/example_runtime.yml'}
        record = registry.proposal(item, 42, 'development')
        project = {'repository_slug': item['repository'], 'branch': item['branch'],
                   'environment': item['environment']}
        metadata = {'number': 43, 'merged': True, 'merge_commit_sha': commit,
                    'base': {'ref': 'main'}, 'merged_by': {'login': 'operator'},
                    'merged_at': '2026-01-01T00:00:00Z'}
        registry.merged_pull_requests.cache_clear()
        self.addCleanup(registry.merged_pull_requests.cache_clear)
        with patch('resource_requests.authority', return_value={'repository': repo, 'administrators': ['operator']}), \
             patch('resource_requests.gh', side_effect=[
                 {'protected': True, 'commit': {'sha': commit}}, [{'number': 43}], metadata,
                 {'permission': 'admin'}, {'protected': True, 'commit': {'sha': commit}},
                 {'permission': 'write'}, {'protected': False},
             ]) as api, \
             patch('resource_requests.project', return_value=project), \
             patch('resource_requests.fetch_request'), \
             patch('resource_requests.envelope', return_value=item), \
             patch('approval_registry.subprocess.run', side_effect=[
                 subprocess.CompletedProcess([], 0, stdout=commit),
                 subprocess.CompletedProcess([], 0, stdout=json.dumps(record)),
             ] * 2), \
             patch('approval_registry.subprocess.check_output', return_value=commit):
            self.assertEqual(approved_decision(item)['pull_request'], 43)
            self.assertIsNone(approved_decision(item))
            self.assertIsNone(approved_decision(item))
        endpoints = [entry.args[1] for entry in api.call_args_list]
        self.assertEqual(endpoints.count(f'repos/{repo}/commits/{commit}/pulls'), 1)
        self.assertEqual(endpoints.count(f'repos/{repo}/pulls/43'), 1)
        self.assertEqual(endpoints.count(f'repos/{repo}/branches/main'), 3)
        self.assertEqual(endpoints.count(f'repos/{repo}/collaborators/operator/permission'), 2)


class ImmutableApprovalDiffTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name)
        self.git('init','--quiet')
        folder=self.root/'contracts/v1';folder.mkdir(parents=True)
        shutil.copy2(ROOT/'contracts/v1/approval.schema.json',folder/'approval.schema.json')
        self.record={'contract_version':1,'project_id':'example','kind':'runtime','id':'example_runtime',
            'request_sha256':'a'*64,'environment':'development','issue_number':1,'decision':'approve',
            'source':{'repository':'owner/example','branch':'air-dev','commit_sha':'b'*40,
                      'path':'airflow/contracts/runtimes/example_runtime.yml'}}
        self.write('README.md','Initial administrative code')
        self.base=self.commit()
        self.patch=patch.object(registry,'ROOT',self.root);self.patch.start();self.addCleanup(self.patch.stop)
        registry.require_approval_snapshot.cache_clear()
        self.addCleanup(registry.require_approval_snapshot.cache_clear)

    def git(self,*args):
        return subprocess.check_output(['git','-C',str(self.root),*args],text=True,stderr=subprocess.PIPE).strip()

    def write(self,path,content):
        file=self.root/path;file.parent.mkdir(parents=True,exist_ok=True);file.write_text(content)

    def commit(self):
        self.git('add','.')
        self.git('-c','commit.gpgsign=false','-c','user.name=Snapshot fixture',
                 '-c','user.email=snapshot@example.invalid','commit','--quiet','-m','Fixture state')
        return self.git('rev-parse','HEAD')

    def add_record(self,value=None,path=None):
        value=self.record if value is None else value
        self.write(path or registry.record_path(value),json.dumps(value))
        return self.commit()

    def test_only_new_valid_approvals_are_tolerated(self):
        latest=self.add_record()
        registry.require_approval_snapshot(self.base,latest)
        registry.require_approval_snapshot(self.base,latest)  # Immutable-pair cache.
        with self.assertRaises(StaleAdministrativeSnapshot):
            registry.require_approval_snapshot(latest,self.base)  # Rewind.

    def test_code_or_policy_change_is_not_an_additive_approval(self):
        self.write('README.md','Different administrative code')
        with self.assertRaises(StaleAdministrativeSnapshot):
            registry.require_approval_snapshot(self.base,self.add_record())

    def test_new_rejection_cannot_be_ignored(self):
        with self.assertRaises(StaleAdministrativeSnapshot):
            registry.require_approval_snapshot(self.base,self.add_record(self.record|{'decision':'reject'}))

    def test_existing_grant_change_cannot_be_ignored(self):
        previous=self.add_record()
        latest=self.add_record(self.record|{'decision':'reject'})
        with self.assertRaises(StaleAdministrativeSnapshot):registry.require_approval_snapshot(previous,latest)

    def test_existing_grant_deletion_cannot_be_ignored(self):
        previous=self.add_record()
        self.git('rm',registry.record_path(self.record))
        with self.assertRaises(StaleAdministrativeSnapshot):registry.require_approval_snapshot(previous,self.commit())

    def test_unknown_fields_or_wrong_path_cannot_be_ignored(self):
        latest=self.add_record(self.record|{'arbitrary_privilege':True})
        with self.assertRaises(StaleAdministrativeSnapshot):registry.require_approval_snapshot(self.base,latest)
        latest=self.add_record(path='policies/approvals/not-the-contract.json')
        with self.assertRaises(StaleAdministrativeSnapshot):registry.require_approval_snapshot(self.base,latest)

    def test_executable_record_cannot_be_ignored(self):
        self.add_record()
        (self.root/registry.record_path(self.record)).chmod(0o755)
        with self.assertRaises(StaleAdministrativeSnapshot):registry.require_approval_snapshot(self.base,self.commit())

    def test_symbolic_link_cannot_be_ignored(self):
        path=self.root/registry.record_path(self.record)
        path.parent.mkdir(parents=True,exist_ok=True)
        path.symlink_to(self.root/'README.md')
        with self.assertRaises(StaleAdministrativeSnapshot):registry.require_approval_snapshot(self.base,self.commit())


if __name__=='__main__':unittest.main()
