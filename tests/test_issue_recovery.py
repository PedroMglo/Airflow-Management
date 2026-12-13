"""Regression: native pending results also reopen their original approved issue."""
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
from reconcile_resources import reconcile_issue
from resource_requests import body as issue_body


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
        self.assertNotIn('connectivity',body)

    @patch('reconcile_resources.authority',return_value={'repository':'owner/manager','administrators':[]})
    @patch('reconcile_resources.pages',return_value=[])
    @patch('reconcile_resources.gh')
    def test_change_only_managed_labels_after_readback(self,gh,pages,_authority):
        item={'display_version':4,'kind':'access','id':'example_state','project_id':'new-project',
              'request':{'request':{'project_id':'new-project'},'access':{}},'request_sha256':'a'*64}
        issue={'state':'open','user':{'login':'github-actions[bot]'},
               'body':issue_body(item),
               'labels':[{'name':'project:example'},{'name':'resource-state:pending_approval'}]}
        state={'status':'PENDING_CREDENTIALS','issue':7}
        gh.return_value=issue|{'body':'changed'}
        with self.assertRaises(ValueError):
            reconcile_issue(item,state,issue)
        self.assertEqual(gh.call_count,1)
        gh.return_value=issue
        reconcile_issue(item,state,issue)
        path='repos/owner/manager/issues/7/labels'
        gh.assert_any_call('POST',path,{'labels':['resource-state:pending_credentials']})
        gh.assert_any_call('DELETE',path+'/resource-state:pending_approval')
        self.assertEqual(len([c for c in gh.call_args_list if c.args[0]=='DELETE']),1)
        gh.reset_mock()
        reconcile_issue(item,state,issue|{'labels':[{'name':'resource-state:pending_credentials'}]})
        gh.assert_not_called()
        pages.assert_called_once()
