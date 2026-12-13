"""Regression: native pending results also reopen their original approved issue."""
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
from reconcile_resources import reconcile_issue


class IssueRecoveryTests(unittest.TestCase):
    @patch('reconcile_resources.authority',return_value={'repository':'owner/manager'})
    @patch('reconcile_resources.gh')
    def test_unavailable_states_reopen_once_without_changing_approval(self,gh,_authority):
        for status in ['PENDING_CREDENTIALS','PENDING_PROVIDER','PENDING_CONNECTIVITY','PENDING_WORKER_BACKEND',
                'PENDING_NETWORK_POLICY','PROVISION_FAILED','DRIFT','EXPIRED','REVOKED']:
            gh.reset_mock();gh.return_value={'state':'closed'}
            reconcile_issue({'request_sha256':'a'*64},{'status':status,'issue':7})
            gh.assert_any_call('PATCH','repos/owner/manager/issues/7',{'state':'open'})
            self.assertEqual(len([c for c in gh.call_args_list if c.args[0]=='POST']),1)
            gh.reset_mock();gh.return_value={'state':'open'}
            reconcile_issue({'request_sha256':'a'*64},{'status':status,'issue':7})
            self.assertEqual(gh.call_count,1)

    @patch('reconcile_resources.authority',return_value={'repository':'owner/manager'})
    @patch('reconcile_resources.gh')
    def test_recovery_closes_same_issue_with_same_authorization(self,gh,_authority):
        gh.return_value={'state':'open'}
        reconcile_issue({'request_sha256':'a'*64},{'status':'VERIFIED','issue':7,
            'approval':{'pull_request':24},'effective':{'connectivity':'PASS'},'verified_at':'now'})
        gh.assert_any_call('PATCH','repos/owner/manager/issues/7',
            {'state':'closed','state_reason':'completed'})
        body=next(c.args[2]['body'] for c in gh.call_args_list if c.args[0]=='POST')
        self.assertIn('"authorization_pr": 24',body)
        self.assertIn('a'*64,body)
