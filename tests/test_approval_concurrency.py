"""No duplicate authorization PRs from stale administrative snapshots."""
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
from approval_registry import StaleAdministrativeSnapshot
from open_authorization_pr import close_redundant_prs, require_current_main


class ConcurrencyTests(unittest.TestCase):
    @patch('open_authorization_pr.subprocess.run')
    @patch('open_authorization_pr.gh')
    def test_stale_snapshot_aborts_without_mutation(self,gh,command):
        gh.return_value={'object':{'sha':'a'*40}}
        command.return_value=SimpleNamespace(returncode=0,stdout='b'*40+'\n')
        with self.assertRaisesRegex(StaleAdministrativeSnapshot,'snapshot changed'):
            require_current_main('owner/manager')
        self.assertEqual([c.args[0] for c in gh.call_args_list],['GET'])

    @patch('open_authorization_pr.subprocess.run')
    @patch('open_authorization_pr.gh')
    def test_fresh_snapshot_is_accepted(self,gh,command):
        gh.return_value={'object':{'sha':'a'*40}}
        command.return_value=SimpleNamespace(returncode=0,stdout='a'*40+'\n')
        self.assertEqual(require_current_main('owner/manager'),'a'*40)

    @patch('open_authorization_pr.pages')
    @patch('open_authorization_pr.gh')
    def test_only_matching_empty_pr_is_closed(self,gh,pages):
        pages.return_value=[{'number':1,'body':'marker'},{'number':2,'body':'marker'},{'number':3,'body':'another request'}]
        def api(method,path,*args):
            if method=='GET':return [] if '/1/' in path else [{'filename':'pending-change.json'}]
            return {}
        gh.side_effect=api
        self.assertEqual(close_redundant_prs('owner/manager','marker'),[1])
        patches=[c for c in gh.call_args_list if c.args[0]=='PATCH']
        self.assertEqual([c.args[1] for c in patches],['repos/owner/manager/pulls/1'])
