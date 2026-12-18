"""Avoid empty native dependency reads without losing historical blockers."""
import json
import sys
import tempfile
import unittest
from io import BytesIO
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError

import yaml

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
import resource_requests as requests
from operation_lineage import publish
from organize_issues import (
    action_fields,
    approval_display,
    dependency_inventory,
    execution_digest,
    request_lifecycle,
)
from resource_requests import body


class OrganizationBudgetTests(unittest.TestCase):
    def test_artifact_is_one_report_without_credential_scope_and_retains_failed_readback(self):
        path=Path(__file__).resolve().parents[1]/'.github/workflows/issue-organization.yml'
        workflow=yaml.load(path.read_text(),Loader=yaml.BaseLoader)
        step=workflow['jobs']['organize']['steps'][-1]
        self.assertIn('!cancelled()',step['if'])
        self.assertEqual(step['with']['path'],'${{ runner.temp }}/issue-organization.json')
        self.assertNotIn('env',step)
        self.assertEqual(step['with']['retention-days'],'30')
        digest=execution_digest({'status':'NOT_VERIFIED','mutations':1,'errors':[{'status':'PROJECT_NOT_VERIFIED'}],
            'api':{'rest_reads':20},'changes':['lineage #7'],'lineage':{'private fixture':'not console'},
            'unrecognized':'not console'})
        self.assertEqual(digest['changes'],['lineage #7'])
        self.assertEqual(digest['status'],'NOT_VERIFIED')
        self.assertNotIn('not console',json.dumps(digest))

    def test_metadata_uses_existing_ci_fallback_without_relaxing_public_event_policy(self):
        path=Path(__file__).resolve().parents[1]/'.github/workflows/issue-organization.yml'
        workflow=yaml.load(path.read_text(),Loader=yaml.BaseLoader)
        self.assertNotIn('pull_request_target',workflow['on'])
        self.assertEqual(workflow['on']['workflow_run']['types'],['completed'])
        self.assertTrue(workflow['on']['schedule'])
        self.assertIn('workflow_dispatch',workflow['on'])
        self.assertEqual(workflow['concurrency']['cancel-in-progress'],'false')
        self.assertEqual(workflow['jobs']['organize']['timeout-minutes'],'30')

    @patch('organize_issues.approval_display',return_value='approve')
    def test_past_origin_keeps_its_recorded_decision_but_is_not_pending_provisioning(self,_approval):
        item={'display_version':4,'project_id':'sample','environment':'development','kind':'access','id':'sample_state',
            'repository':'owner/old','branch':'air-dev','request_sha256':'a'*64,
            'request':{'request':{'project_id':'sample'},'access':{}}}
        issue={'state':'open','labels':[],'body':body(item)}
        c={7:{'lane':'operations','resource_request':True,'project_id':'sample','environment':'development'}}
        sources={('sample','development'):{'repository':'owner/new','branch':'air-dev'}}
        request_lifecycle({7:issue},c,sources=sources)
        fields=action_fields(issue,c[7])
        self.assertEqual(fields['Administrative decision'],'Approved')
        self.assertEqual(fields['Operational state'],'Historical review')
        self.assertEqual(fields['Owner intervention'],'No')
        issue['labels']=[{'name':'resource-state:drift'}]
        fields=action_fields(issue,c[7])
        self.assertEqual(fields['Operational state'],'Failed')
        self.assertEqual(fields['Administrative decision'],'Approved')
        administrative=item|{'kind':'security_exception','repository':'owner/manager','branch':'main'}
        value={8:{'lane':'operations','resource_request':True,'project_id':'sample','environment':'development'}}
        request_lifecycle({8:issue|{'body':body(administrative)}},value,sources=sources)
        self.assertNotIn('historical_source',value[8])

    @patch('organize_issues.record_path',return_value='record.json')
    @patch('validation.approval.validate_record',return_value=[])
    def test_current_record_for_other_origin_is_historical_projection_without_revocation(self,_validate,_path):
        with tempfile.TemporaryDirectory() as folder,patch('organize_issues.ROOT',Path(folder)):
            record={'decision':'approve','source':{'repository':'owner/new','branch':'air-dev'}}
            path=Path(folder)/'record.json';path.write_text(json.dumps(record))
            item={'repository':'owner/old','branch':'air-dev'}
            self.assertEqual(approval_display(item),'historical')
            self.assertEqual(approval_display(item|{'repository':'owner/new'}),'approve')
            self.assertEqual(json.loads(path.read_text()),record)

    def index(self):
        return {'nodes':{'issue:7':{},'issue:8':{},'contract':{'kind':'contract','url':'https://example.test/contract'}},
                'adjacency':{'issue:7':[{'node':'contract','relation':'declares'}],
                             'issue:8':[{'node':'contract','relation':'declares'}]}}

    def test_partial_publication_reports_rate_failure_and_next_readback_skips_verified_comment(self):
        comments={};calls=[];errors=[]
        def api(method,path,payload):
            calls.append((method,path,payload))
            if '/8/' in path:
                raise HTTPError('x',403,'Forbidden',{},BytesIO(b'{"message":"You have exceeded a secondary rate limit. Please wait."}'))
            comments[7]=[{'id':99,'user':{'login':'github-actions[bot]'},'body':payload['body']}]
        result=publish('owner/manager',self.index(),{7:{},8:{}},comments,api=api,errors=errors,write_interval=0)
        self.assertEqual(result,['lineage #7'])
        self.assertEqual(errors,[{'stage':'lineage','issue':8,'status':'LINEAGE_NOT_VERIFIED','reason':'SECONDARY_RATE_LIMIT'}])
        self.assertEqual(len(calls),2)
        errors.clear();calls.clear()
        result=publish('owner/manager',self.index(),{7:{},8:{}},comments,api=api,errors=errors,write_interval=0)
        self.assertEqual(result,[])
        self.assertEqual(len(calls),1)
        self.assertIn('/8/',calls[0][1])

    def test_inaccessible_issue_does_not_stop_independent_publication_or_expose_error_body(self):
        calls=[];errors=[]
        def api(method,path,payload):
            calls.append(path)
            if '/7/' in path:raise HTTPError('x',403,'Forbidden',{},BytesIO(b'{"message":"private diagnostic"}'))
        result=publish('owner/manager',self.index(),{7:{},8:{}},{},api=api,errors=errors,write_interval=0)
        self.assertEqual(result,['lineage #8'])
        self.assertEqual(errors,[{'stage':'lineage','issue':7,'status':'LINEAGE_NOT_VERIFIED','reason':'FORBIDDEN'}])
        self.assertEqual(len(calls),2)
        self.assertNotIn('private diagnostic',str(errors))

    @patch('operation_lineage.time.sleep')
    @patch('operation_lineage.time.monotonic',return_value=10)
    def test_native_comment_writes_are_paced_and_bounded(self,_clock,sleep):
        api=unittest.mock.Mock();errors=[]
        result=publish('owner/manager',self.index(),{7:{},8:{}},{},api=api,errors=errors)
        self.assertEqual(result,['lineage #7','lineage #8'])
        self.assertEqual(api.call_count,2)
        sleep.assert_called_once_with(2)
        api.reset_mock();errors.clear();sleep.reset_mock()
        result=publish('owner/manager',self.index(),{7:{},8:{}},{},api=api,errors=errors,max_changes=1)
        self.assertEqual(result,['lineage #7'])
        self.assertEqual(api.call_count,1)
        self.assertEqual(errors[0]['status'],'DEFERRED_PUBLICATION_BUDGET')
        sleep.assert_not_called()

    @patch('organize_issues.pages',return_value=[{'number':8,'state':'closed'}])
    def test_native_zero_summary_skips_read_but_closed_or_uncertain_dependencies_do_not(self,pages):
        issue={'number':7,'issue_dependencies_summary':{'blocked_by':0,'total_blocked_by':0}}
        self.assertEqual(dependency_inventory('owner/manager',issue),[])
        pages.assert_not_called()
        for summary in [None,{}, {'blocked_by':0,'total_blocked_by':1},
                        {'blocked_by':1,'total_blocked_by':0},
                        {'blocked_by':False,'total_blocked_by':0},
                        {'blocked_by':0,'total_blocked_by':'0'}]:
            self.assertEqual(dependency_inventory('owner/manager',issue|{'issue_dependencies_summary':summary}),[{'number':8,'state':'closed'}])
        self.assertEqual(pages.call_count,6)

    @patch('resource_requests.time.sleep')
    @patch('resource_requests.urlopen')
    def test_counts_include_retried_reads_and_one_ambiguous_mutation_without_payloads(self,open_url,_sleep):
        with patch.dict(requests._api_counts,{key:0 for key in requests._api_counts},clear=True):
            open_url.side_effect=[HTTPError('x',503,'Transient',{},None),BytesIO(b'[]')]
            self.assertEqual(requests.gh('GET','repos/owner/manager/issues',token='fixture private credential'),[])
            open_url.side_effect=HTTPError('x',503,'Transient',{},None)
            with self.assertRaises(HTTPError):requests.gh('POST','repos/owner/manager/issues',{'body':'private payload'},token='fixture private credential')
            metrics=requests.api_metrics()
            self.assertEqual(metrics['rest_reads'],2)
            self.assertEqual(metrics['rest_mutations'],1)
            self.assertEqual(metrics['retries'],1)
            self.assertEqual(open_url.call_count,3)
            self.assertNotIn('private',str(metrics))
