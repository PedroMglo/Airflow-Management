"""No duplicate authorization PRs from stale administrative snapshots."""
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
from open_authorization_pr import close_redundant_prs, require_current_main


class ConcurrencyTests(unittest.TestCase):
    @patch('open_authorization_pr.subprocess.run')
    @patch('open_authorization_pr.gh')
    def test_stale_snapshot_aborts_without_mutation(self,gh,command):
        gh.return_value={'object':{'sha':'a'*40}}
        command.return_value=SimpleNamespace(returncode=0,stdout='b'*40+'\n')
        with self.assertRaisesRegex(RuntimeError,'snapshot changed'):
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

    def test_approval_scope_preserves_old_records_without_lending_grants(self):
        from approval_registry import marker, proposal, record_path
        from resource_requests import body, find_issue

        from validation.approval import validate_record

        item={"kind":"access","id":"alpha_state","project_id":"alpha","request_sha256":"a"*64,
              "repository":"group/alpha","branch":"air-dev","commit":"c"*40,
              "path":"airflow/contracts/access/alpha_state.yml",
              "request":{"access":{},"request":{"project_id":"alpha"}},"display_version":5}
        dev=item|{"environment":"development"}
        prod=item|{"environment":"production","branch":"main"}
        self.assertEqual(len({record_path(i) for i in [item,dev,prod]}),3)
        self.assertIn("approvals/alpha/",record_path(item))
        self.assertIn("approvals/dev/alpha/",record_path(dev))
        self.assertNotEqual(marker(dev,"approve"),marker(prod,"approve"))
        with self.assertRaises(ValueError):
            proposal(dev,1,"production")
        record=proposal(dev,1,"development")
        with patch("validation.approval.project",return_value={"environment":"development"}):
            self.assertEqual(validate_record(record,record_path(dev),dev),[])
            self.assertTrue(validate_record(record,record_path(prod),dev))
            self.assertTrue(validate_record(record,record_path(dev),prod))
        issue={"number":1,"user":{"login":"github-actions[bot]"},"body":body(dev)}
        self.assertEqual(find_issue(dev,[issue]),issue)
        self.assertIsNone(find_issue(dev,[issue|{"user":{"login":"visitor"}}]))
        self.assertIsNone(find_issue(dev,[issue|{"body":body(item)}]))
