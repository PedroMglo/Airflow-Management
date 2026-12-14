"""Issue administration must remain automatic and independent of authorization."""
import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'scripts'))
from organize_issues import (
    PARENT_MARKER,
    classify,
    classify_pr,
    deployment_lifecycle,
    engineering_parents,
    parent_state,
    project_label,
    request_lifecycle,
    status_for,
)
from resource_requests import body

CONFIG=json.loads((ROOT/'policies/issue-organization.json').read_text())


def issue(**values):
    return {'number':99,'body':'Trabalho novo','labels':[],'state':'open',**values}


class IssueOrganizationTests(unittest.TestCase):
    def test_authorization_pull_requests_route_to_same_consumer_and_category(self):
        marker='<!-- resource-authorization example:connection:example_raw:'+('a'*64)+':approve -->'
        value=classify_pr({'body':marker},CONFIG)
        self.assertEqual(value['project_id'],'example')
        self.assertEqual(value['category'],'connections')
        self.assertEqual(status_for({'state':'open'},value,[]),'Awaiting approval')
        self.assertEqual(status_for({'state':'closed'},value,[]),'Done')
        self.assertEqual(classify_pr({'body':'Novo PR de código'},CONFIG)['lane'],'engineering')

    def test_approval_batch_routes_to_operations(self):
        value=classify_pr({'body':'<!-- resource-authorization-batch example -->'},CONFIG)
        self.assertEqual(value['project_id'],'example')
        self.assertEqual(value['category'],'consumer')
        self.assertEqual(status_for({'state':'open'},value,[]),'Awaiting approval')

    def test_approval_is_distinct_from_provisioning_and_historical_review(self):
        current={'lane':'operations','request':True,'parent':False}
        self.assertEqual(status_for(issue(),current|{'approval':'approve'},[]),'Awaiting provisioning')
        self.assertEqual(status_for(issue(),current|{'approval':'reject'},[]),'Rejected')
        self.assertEqual(status_for(issue(),current|{'approval':'historical'},[]),'Historical review')
        self.assertEqual(status_for(issue(state='closed'),current|{'approval':'approve'},[]),'Done')
        self.assertEqual(status_for(issue(),current,[]),'Awaiting approval')

    @patch('organize_issues.approval_display',side_effect=lambda v:'approve' if v['request_sha256']=='b'*64 else None)
    def test_existing_approval_and_old_request_do_not_look_unapproved(self,approved):
        def request(number,digest):
            value={'display_version':4,'kind':'access','id':'example_state','project_id':'example',
                'request':{'request':{'project_id':'example'},'access':{}},'request_sha256':digest*64}
            return issue(number=number,body=body(value))
        values={1:request(1,'a'),2:request(2,'b'),3:issue(number=3)}
        classified={n:{'lane':'operations'} for n in values}
        result=request_lifecycle(values,classified)
        self.assertEqual(result[1]['approval'],'historical')
        self.assertEqual(result[2]['approval'],'approve')
        self.assertNotIn('approval',result[3])

    def test_pr_closed_without_merge_is_not_done(self):
        self.assertEqual(status_for({'state':'closed','merged_at':None},{'lane':'engineering'},[]),'Cancelled')
        self.assertEqual(status_for({'state':'closed','merged_at':'2026-01-01'},{'lane':'engineering'},[]),'Done')

    def test_resource_projection_and_historical_closure_are_distinct(self):
        classification={'lane':'operations','approval':'approve'}
        resource=issue(body='<!-- airflow-resource-v1 test -->',labels=[{'name':'resource-state:pending_credentials'}])
        self.assertEqual(status_for(resource,classification,[]),'Awaiting credentials')
        self.assertEqual(status_for(resource|{'state':'closed'},classification,[]),'Closed without verification')
        self.assertEqual(status_for(resource|{'state':'closed','labels':[{'name':'request-lifecycle:superseded'}]},classification,[]),'Superseded')
        self.assertEqual(status_for(resource|{'state':'closed','labels':[{'name':'resource-state:verified'}]},classification,[]),'Done')
        self.assertEqual(status_for(resource|{'state':'closed','state_reason':'not_planned','labels':[{'name':'resource-state:rejected'}]},classification,[]),'Rejected')

    def test_engineering_roots_are_not_nested_or_polluted_by_unassigned_work(self):
        classified={n:{'lane':'engineering'} for n in [1,2,70,73,999]}
        self.assertEqual(engineering_parents(classified,CONFIG),{2:1,73:70})

    def test_deployment_approval_merge_is_not_a_completed_rollout(self):
        value=issue(body='<!-- platform-deployment example development '+('a'*64)+' -->',
                    user={'login':'github-actions[bot]'})
        cls=classify(value,CONFIG,{})
        pr=value|{'state':'closed','merged_at':'2026-01-01'}
        lifecycle=deployment_lifecycle({99:value},{100:pr},{99:cls},{100:classify_pr(pr,CONFIG)})
        self.assertEqual(status_for(value,lifecycle[99],[]),'Awaiting rollout')

    def test_future_platform_work_is_classified_without_registration(self):
        self.assertEqual(classify(issue(),CONFIG,{}),{'lane':'engineering','area':'General'})

    def test_consumer_request_routes_before_onboarding_without_granting_resources(self):
        item={'display_version':4,'kind':'access','id':'example_state','project_id':'new-project',
              'request':{'request':{'project_id':'new-project'},'access':{}},'request_sha256':'a'*64}
        value=classify(issue(body=body(item)),CONFIG,{})
        self.assertEqual((value['lane'],value['project_id'],value['category']),('operations','new-project','access'))
        self.assertEqual(status_for(issue(),value,[]),'Awaiting approval')
        item['request']['request']['project_id']='other-project'
        with self.assertRaises(ValueError):classify(issue(body=body(item)),CONFIG,{})

    def test_general_consumer_operation_is_not_an_approval_request(self):
        value=classify(issue(labels=[{'name':'project:casa-inteligente'}]),CONFIG,{'casa-inteligente':{}})
        self.assertEqual(value['lane'],'operations')
        self.assertEqual(status_for(issue(),value,[]),'Todo')
        self.assertEqual(status_for(issue(),value,[1]),'Blocked')
        self.assertEqual(status_for(issue(state='closed'),value,[1]),'Done')

    def test_managed_parent_and_complete_child_lifecycle(self):
        marker=PARENT_MARKER+json.dumps({'project_id':'example'})+' -->'
        self.assertTrue(classify(issue(body=marker),CONFIG,{})['parent'])
        self.assertEqual(parent_state([]),'open')
        self.assertEqual(parent_state([issue(state='closed')]),'closed')
        self.assertEqual(parent_state([issue(state='closed'),issue()]),'open')

    def test_label_truncation_remains_deterministic_and_distinct(self):
        self.assertLessEqual(len(project_label('a'*70)),50)
        self.assertEqual(project_label('a'*70),project_label('a'*70))
        self.assertNotEqual(project_label('a'*70),project_label('a'*69+'b'))
