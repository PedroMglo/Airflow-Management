"""Issue administration must remain automatic and independent of authorization."""
import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'scripts'))
from deployment_requests import request_body
from organize_issues import (
    PARENT_MARKER,
    await_projection,
    classify,
    classify_pr,
    deployment_evidence,
    deployment_lifecycle,
    engineering_parents,
    next_action,
    operations_environment,
    parent_state,
    project_label,
    pull_status,
    request_lifecycle,
    status_for,
    verify_projection,
)
from resource_requests import body

from validation.evidence import report, requirements

CONFIG=json.loads((ROOT/'policies/issue-organization.json').read_text())


def issue(**values):
    return {'number':99,'body':'Trabalho novo','labels':[],'state':'open','user':{'login':CONFIG['owner']},**values}


class IssueOrganizationTests(unittest.TestCase):
    def test_authorization_pull_requests_route_to_same_consumer_and_category(self):
        marker='<!-- resource-authorization example:connection:example_raw:'+('a'*64)+':approve -->'
        value=classify_pr({'body':marker,'user':{'login':CONFIG['owner']}},CONFIG)
        self.assertEqual(value['project_id'],'example')
        self.assertEqual(value['category'],'connections')
        self.assertEqual(status_for({'state':'open'},value,[]),'Awaiting approval')
        self.assertEqual(status_for({'state':'closed'},value,[]),'Done')
        self.assertEqual(classify_pr({'body':'Novo PR de código'},CONFIG)['lane'],'engineering')

    def test_approval_batch_routes_to_operations(self):
        value=classify_pr({'body':'<!-- resource-authorization-batch example -->','user':{'login':'github-actions[bot]'}},CONFIG)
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
        classified={n:{'lane':'operations','resource_request':n in (1,2)} for n in values}
        result=request_lifecycle(values,classified)
        self.assertEqual(result[1]['approval'],'historical')
        self.assertEqual(result[2]['approval'],'approve')
        self.assertNotIn('approval',result[3])

    def test_pr_closed_without_merge_is_not_done(self):
        self.assertEqual(status_for({'state':'closed','merged_at':None},{'lane':'engineering'},[]),'Cancelled')
        self.assertEqual(status_for({'state':'closed','merged_at':'2026-01-01'},{'lane':'engineering'},[]),'Done')

    def test_resource_projection_and_historical_closure_are_distinct(self):
        classification={'lane':'operations','approval':'approve','resource_request':True}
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
        pr=value|{'body':value['body']+'\n\nRefs #99 · deployment','state':'closed','merged_at':'2026-01-01'}
        lifecycle=deployment_lifecycle({99:value},{100:pr},{99:cls},{100:classify_pr(pr,CONFIG)})
        self.assertEqual(status_for(value,lifecycle[99],[]),'Awaiting rollout')

    @patch('organize_issues.pages')
    def test_completed_legacy_local_receipt_is_preserved_in_exact_scope(self, pages):
        manifest={'project_id':'example','contract_version':1,'repository':'owner/project',
                  'commit_sha':'a'*40,'environment':'development','branch':'air-dev',
                  'bundle_path':'airflow','enabled':True}
        _,_,legacy=request_body(manifest,'initial',[])
        _,_,modern=request_body(manifest,'initial',[],merge_only=True)
        proofs={key:'observed' for group in requirements('development',['airflow']).values() for key in group}
        receipt=report(manifest,['airflow'],proofs,revision='b'*40,run='local-'+'b'*40,
                       fingerprint=manifest,runtime='sha256:'+'c'*64,post=True)
        def evidence(value, actor):
            return {'user':{'login':actor},'body':'<!-- deployment-matrix sample -->\n```json\n'+json.dumps(value)+'\n```'}
        local=issue(body=legacy,state='closed',state_reason='completed',user={'login':'github-actions[bot]'})
        pages.return_value=[evidence(receipt,CONFIG['owner'])]
        self.assertEqual(deployment_evidence('owner/repo',local),'Done')
        self.assertIsNone(deployment_evidence('owner/repo',local|{'body':modern}))
        pages.return_value=[evidence(receipt|{'environment':'production'},CONFIG['owner'])]
        self.assertIsNone(deployment_evidence('owner/repo',local))
        pages.return_value=[evidence(receipt,'unrelated-author')]
        self.assertIsNone(deployment_evidence('owner/repo',local))

    @patch('organize_issues.pages')
    def test_deferred_rollout_projects_resource_or_credential_action(self,pages):
        manifest={'project_id':'example','contract_version':1,'repository':'owner/project',
                  'commit_sha':'a'*40,'environment':'development','branch':'air-dev',
                  'bundle_path':'airflow','enabled':True}
        _,_,body=request_body(manifest,'initial',[],merge_only=True)
        request=issue(body=body,user={'login':'github-actions[bot]'})
        pending=report(manifest,['airflow'],{},revision='b'*40,run='100',pending={'PRE-11'})
        for status,expected in [('PENDING_APPROVAL','Awaiting approval'),('PENDING_CREDENTIALS','Awaiting credentials')]:
            comment=(f'<!-- deployment-matrix sample -->\n<!-- deployment-rollout {status} -->\n'
                     f'```json\n{json.dumps(pending)}\n```')
            pages.return_value=[{'user':{'login':'github-actions[bot]'},'body':comment}]
            self.assertEqual(deployment_evidence('owner/repo',request),expected)
            pages.return_value=[{'user':{'login':'external'},'body':comment}]
            self.assertIsNone(deployment_evidence('owner/repo',request))

    @patch('organize_issues.gh')
    def test_ci_on_exact_head_and_mergeable_state_drive_next_action(self, api):
        sha='a'*40
        pr={'number':100,'state':'open','head':{'sha':sha},'mergeable':True,'mergeable_state':'clean'}
        check={'app':{'id':15368},'head_sha':sha,'status':'completed','conclusion':'success'}
        for changes,checks,expected,action in [
            ({},[check],'Ready for merge','Administrator · merge'),
            ({'mergeable_state':'behind'},[check],'Awaiting CI','Automation'),
            ({'mergeable_state':'blocked'},[check],'Review blocked','Operator · dependency'),
            ({},[check|{'conclusion':'failure'}],'CI failed','Operator · failure'),
            ({},[check|{'head_sha':'b'*40}],'Awaiting CI','Automation'),
        ]:
            api.side_effect=[pr|changes,{'check_runs':checks},[],{'workflow_runs':[]}]
            self.assertEqual(pull_status('owner/repo',pr),expected)
            self.assertEqual(next_action(expected),action)

    def test_superseded_proposal_keeps_its_history_during_and_after_pr_closure(self):
        marker='<!-- platform-deployment example development '+('a'*64)+' -->'
        request=issue(body=marker,state='closed',user={'login':'github-actions[bot]'},
                      labels=[{'name':'request-lifecycle:superseded'}])
        for state in ('open','closed'):
            pr=request|{'number':100,'body':marker+'\n\nRefs #99 · merge-only/v1\n',
                        'state':state,'merged_at':None,'labels':[]}
            project={99:classify(request,CONFIG,{})}
            pulls={100:classify_pr(pr,CONFIG)}
            deployment_lifecycle({99:request},{100:pr},project,pulls)
            self.assertEqual(status_for(request,project[99],[]),'Superseded')
            self.assertEqual(status_for(pr,pulls[100],[]),'Superseded')

    def test_unrelated_engineering_reference_cannot_affect_deployment(self):
        marker='<!-- platform-deployment example development '+('a'*64)+' -->'
        request=issue(body=marker,state='closed',user={'login':'github-actions[bot]'})
        unrelated=issue(number=320,body='Refs #99 '+marker,milestone={'number':2})
        fake_pr=unrelated|{'merged_at':'2026-01-01'}
        projection={n:classify(i,CONFIG,{}) for n,i in [(99,request),(320,unrelated)]}
        deployment_lifecycle({99:request,320:unrelated},{100:fake_pr},projection,{100:classify_pr(fake_pr,CONFIG)})
        self.assertEqual(status_for(request,projection[99],[]),'Closed without verification')
        self.assertEqual(engineering_parents(projection,CONFIG,{320:unrelated}),{320:70})
        self.assertEqual(parent_state([request]),'closed')

    def test_untrusted_markers_are_never_parsed_or_classified_as_requests(self):
        external={'login':'external-user'}
        forged=issue(body='<!-- airflow-resource-v1 invalid',user=external)
        self.assertEqual(classify(forged,CONFIG,{})['lane'],'engineering')
        self.assertEqual(request_lifecycle({99:forged},{99:{'lane':'engineering'}}),{99:{'lane':'engineering'}})
        self.assertEqual(classify_pr({'body':'<!-- resource-authorization-batch example -->','user':external},CONFIG)['lane'],'engineering')

    def test_environment_and_review_status_are_separate(self):
        marker='<!-- resource-authorization prd/example:connection:example_raw:'+('a'*64)+':approve -->'
        pr=issue(body=marker)
        c=classify_pr(pr,CONFIG)
        self.assertEqual(c['environment'],'production')
        self.assertEqual(status_for(pr|{'draft':True},c,[]),'Draft')
        root={'lane':'operations','parent':True,'project_id':'example'}
        self.assertEqual(operations_environment(root,{1:c,2:c|{'environment':'development'}}),'Multiple')
        self.assertEqual(operations_environment(root,{1:c}),'production')
        self.assertEqual(operations_environment(root,{}),'Unspecified')

    def test_readback_rejects_wrong_environment_and_missing_card(self):
        c={'lane':'operations','project_id':'example','category':'connections','environment':'production'}
        observed=[{'content':{'id':'node'},'fieldValues':{'nodes':[
            {'field':{'name':k},'name':v} for k,v in {'Status':'Awaiting approval','Consumer':'example','Category':'connections','Environment':'production'}.items()]}}]
        self.assertEqual(verify_projection(observed,{1:{'node_id':'node'}},{1:c},'operations',{1:c}),{'1':'Awaiting approval'})
        with self.assertRaises(RuntimeError):verify_projection(observed,{1:{'node_id':'node'}},{1:c|{'environment':'development'}},'operations',{1:c})
        with self.assertRaises(RuntimeError):verify_projection([],{1:{'node_id':'node'}},{1:c},'operations',{1:c})

    @patch('organize_issues.time.sleep')
    @patch('organize_issues.project_items')
    def test_readback_retries_index_lag_without_replaying_writes(self, read, sleep):
        c={'lane':'engineering','area':'General'}
        card={'content':{'id':'node'},'fieldValues':{'nodes':[
            {'field':{'name':'Status'},'name':'In Progress'},
            {'field':{'name':'Area'},'name':'General'}]}}
        args=('project',{1:{'node_id':'node'}},{1:c},'engineering',{1:c},{1:'In Progress'})
        read.side_effect=[[],[card]]
        self.assertEqual(await_projection(*args),{'1':'In Progress'})
        sleep.assert_called_once_with(1)
        read.side_effect=None
        read.return_value=[]
        with self.assertRaisesRegex(RuntimeError,'Missing active Project card'):
            await_projection(*args)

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
