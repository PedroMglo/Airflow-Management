"""Regression: native pending results also reopen their original approved issue."""
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
from open_authorization_pr import retire_unapproved_history
from reconcile_resources import reconcile_issue, supersede_verified_requests
from resource_requests import body


class IssueRecoveryTests(unittest.TestCase):
    @patch('reconcile_resources.authority',return_value={'repository':'owner/manager'})
    @patch('reconcile_resources.gh')
    def test_unavailable_states_reopen_once_without_changing_approval(self,gh,_authority):
        for status in ['PENDING_CREDENTIALS','PENDING_CONNECTIVITY','PENDING_WORKER_BACKEND',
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

    @patch('reconcile_resources.authority',return_value={'repository':'owner/manager'})
    @patch('reconcile_resources.managed_issue',return_value=True)
    @patch('reconcile_resources.pages',return_value=[{'name':'request-lifecycle:superseded'}])
    @patch('reconcile_resources.source')
    @patch('reconcile_resources.gh')
    def test_supersession_requires_verified_replacement_and_same_scope_ancestry(self,gh,source,_pages,_managed,_authority):
        item={'display_version':4,'kind':'access','id':'sample_state','project_id':'sample',
              'repository':'owner/sample','branch':'air-dev','environment':'development',
              'commit':'b'*40,'request_sha256':'b'*64,'request':{'request':{'project_id':'sample'},'access':{}}}
        old=item|{'commit':'a'*40,'request_sha256':'a'*64}
        issue={'number':7,'state':'open','body':body(old)}
        state={'status':'PENDING_CREDENTIALS','issue':8}
        gh.return_value=issue
        supersede_verified_requests(item,state,[issue],{},'b'*40)
        gh.assert_not_called()
        supersede_verified_requests(item,state|{'status':'VERIFIED'},[issue|{'body':body(old|{'environment':'production'})}],{},'b'*40)
        gh.assert_not_called()
        source.side_effect=ValueError('missing ancestry')
        supersede_verified_requests(item,state|{'status':'VERIFIED'},[issue],{},'b'*40)
        gh.assert_not_called()
        source.side_effect=None
        supersede_verified_requests(item,state|{'status':'VERIFIED'},[issue],{},'b'*40)
        gh.assert_any_call('PATCH','repos/owner/manager/issues/7',{'state':'closed','state_reason':'not_planned'})

    @patch.dict('os.environ',{'GITHUB_ACTIONS':'true'})
    @patch('open_authorization_pr.require_current_main',return_value='c'*40)
    @patch('open_authorization_pr.authority',return_value={'repository':'owner/manager'})
    @patch('open_authorization_pr.managed_issue',return_value=True)
    @patch('open_authorization_pr.decode_issue')
    @patch('open_authorization_pr.subprocess.check_output')
    @patch('open_authorization_pr.source_request_hashes')
    @patch('open_authorization_pr.source',return_value='b'*40)
    @patch('open_authorization_pr.pages')
    @patch('open_authorization_pr.gh')
    def test_never_authorized_retirement_requires_source_and_manifest_evidence(self,gh,pages,_source,hashes,history,_decode,_managed,_authority,_main):
        p={'id':'sample','repository_slug':'owner/sample','branch':'air-dev','environment':'development','commit':'d'*40}
        item={'display_version':4,'kind':'access','id':'sample_state','project_id':'sample',
              'repository':'owner/sample','branch':'air-dev','environment':'development',
              'commit':'b'*40,'request_sha256':'b'*64,'request':{'request':{'project_id':'sample'},'access':{}}}
        old=item|{'commit':'a'*40,'request_sha256':'a'*64}
        issue={'number':7,'state':'open','body':body(old)}
        newer={'number':8,'state':'open','body':body(item)}
        key=('access','sample_state')
        def inventory(endpoint):
            if endpoint.endswith('/issues?state=all'):return [issue,newer]
            if endpoint.endswith('/labels'):return [{'name':'request-lifecycle:superseded'}]
            return []
        pages.side_effect=inventory
        gh.return_value=issue
        hashes.side_effect=[{key:'b'*64},{key:'a'*64}]
        self.assertEqual(retire_unapproved_history(p),[])
        gh.assert_not_called()
        hashes.side_effect=[{key:'b'*64},{}]
        history.return_value='historic-authorization'
        self.assertEqual(retire_unapproved_history(p),[])
        gh.assert_not_called()
        hashes.side_effect=[{key:'b'*64},{}]
        history.return_value=''
        self.assertEqual(retire_unapproved_history(p),[7])
        gh.assert_any_call('PATCH','repos/owner/manager/issues/7',{'state':'closed','state_reason':'not_planned'})

    @patch('reconcile_resources.authority',return_value={'repository':'owner/manager'})
    @patch('reconcile_resources.managed_issue',return_value=True)
    @patch('reconcile_resources.marker_item',return_value={'request_sha256':'a'*64})
    @patch('reconcile_resources.gh')
    def test_verified_rollback_restores_completion_receipt(self,gh,_marker,_managed,_authority):
        issue={'state':'closed','state_reason':'not_planned','body':'original',
               'labels':[{'name':'resource-state:verified'},{'name':'request-lifecycle:superseded'}]}
        gh.return_value=issue
        reconcile_issue({'request_sha256':'a'*64},{'status':'VERIFIED','issue':7,
            'approval':{'pull_request':24},'verified_at':'now'},known=issue)
        gh.assert_any_call('DELETE','repos/owner/manager/issues/7/labels/request-lifecycle:superseded')
        gh.assert_any_call('PATCH','repos/owner/manager/issues/7',{'state':'closed','state_reason':'completed'})
        self.assertTrue(any(c.args[0]=='POST' and 'Verificação nativa' in c.args[2].get('body','') for c in gh.call_args_list))
