"""CI admission never authorizes a resource or runs arbitrary PR code."""
import base64
import copy
import json
import sys
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

sys.path[:0]=[str(Path(__file__).resolve().parents[1]/'scripts')]
from authorization_ci import (
    deployment_data_only,
    eligible,
    pending_deployment_provenance,
    reconcile,
    report_dispatched_validation,
    successful_dispatched_validation,
)
from proposal_publisher import APP_BOT, APP_BOT_ID, APP_SLUG, publication_token


class AuthorizationCITests(unittest.TestCase):
    @patch('validation.approval.validate_record',return_value=[])
    def test_only_own_bot_data_only_pr_is_eligible(self,validate):
        repo='owner/manager'
        value={'project_id':'example','kind':'connection','id':'example_postgres',
               'request_sha256':'a'*64,'decision':'approve'}
        marker='<!-- resource-authorization '+':'.join(value.values())+' -->'
        pr={'state':'open','user':{'login':'github-actions[bot]'},'body':marker,
            'base':{'ref':'main','repo':{'full_name':repo}},
            'head':{'ref':'resource-authorization/example/connection/approve/hash','repo':{'full_name':repo}}}
        files=[{'filename':'policies/approvals/example/connection/example_postgres/'+'a'*64+'.json','status':'added'}]
        self.assertTrue(eligible(pr,files,value,repo))
        for mutate in [lambda p:p['user'].update(login='attacker'),
                       lambda p:p['head']['repo'].update(full_name='attacker/manager'),
                       lambda p:p['base'].update(ref='development'),
                       lambda p:p['head'].update(ref='feature/code'),
                       lambda p:p.update(body='forged'),lambda p:p.update(state='closed')]:
            changed=copy.deepcopy(pr);mutate(changed)
            self.assertFalse(eligible(changed,files,value,repo))
        self.assertFalse(eligible(pr,files*2,value,repo))
        self.assertFalse(eligible(pr,[files[0]|{'status':'removed'}],value,repo))
        validate.return_value=['invalid administrative record']
        self.assertFalse(eligible(pr,files,value,repo))


class DeploymentCITests(unittest.TestCase):
    def setUp(self):
        self.repo='owner/manager'
        self.value={'contract_version':1,'project_id':'example','repository':'owner/consumer',
            'branch':'air-dev','commit_sha':'b'*40,'bundle_path':'airflow',
            'environment':'development','enabled':True}
        self.pr={'number':12,'state':'open','user':{'login':'github-actions[bot]'},
            'body':'<!-- platform-deployment example development '+'a'*64+' -->\n\nRefs #7 · revisão',
            'base':{'ref':'main','repo':{'full_name':self.repo}},
            'head':{'ref':'deployment/development/example/'+'a'*64+'-12345678',
                'sha':'c'*40,'repo':{'full_name':self.repo}}}
        self.files=[{'filename':'projects/dev/example.json','status':'modified','sha':'d'*40,'changes':3}]
        self.calls=[]
        self.updated=False
        self.advance=True
        self.inject_code=False
        self.runs=True

    def api(self,method,path,payload=None):
        self.calls.append((method,path,payload))
        if '/git/blobs/' in path:
            text=json.dumps(self.value).encode()
            return {'size':len(text),'encoding':'base64','content':base64.b64encode(text).decode()}
        if '/branches/main' in path:return {'protected':True,'commit':{'sha':'e'*40}}
        if method=='PUT' and path.endswith('/update-branch'):
            self.updated=True
        if method=='GET' and path.endswith('/pulls/12'):
            return copy.deepcopy(self.pr)|{'head':self.pr['head']|{'sha':'9'*40 if self.advance else 'c'*40}}
        if '/compare/' in path:
            files=self.files+[{'filename':'scripts/injected.py'}] if self.updated and self.inject_code else self.files
            return {'files':files,'merge_base_commit':{'sha':'e'*40 if self.updated else self.merge_base}}
        if '/runs?' in path:return {'workflow_runs':[{'id':42,'head_sha':'c'*40,'event':'pull_request',
            'conclusion':'action_required','actor':{'login':'github-actions[bot]'},'path':'.github/workflows/validate.yml'}] if self.runs else []}
        return {}

    @patch('authorization_ci.project_binding')
    def test_registered_manifest_only_no_extra_code_or_scope(self,binding):
        self.assertTrue(deployment_data_only(self.pr,self.files,self.repo,self.api))
        app_pr=self.pr|{'user':{'login':APP_BOT,'type':'Bot','id':APP_BOT_ID}}
        self.assertTrue(deployment_data_only(app_pr,self.files,self.repo,self.api))
        self.assertFalse(deployment_data_only(app_pr|{'user':{'login':APP_BOT,'type':'User'}},
                                              self.files,self.repo,self.api))
        for mutate in [lambda p:p['user'].update(login='attacker'),
                       lambda p:p['head']['repo'].update(full_name='attacker/manager'),
                       lambda p:p['head'].update(repo=None),
                       lambda p:p.update(body='forged'),
                       lambda p:p['head'].update(ref='deployment/production/example/'+'a'*64+'-12345678')]:
            changed=copy.deepcopy(self.pr);mutate(changed)
            self.assertFalse(deployment_data_only(changed,self.files,self.repo,self.api))
        for files in [self.files+[{'filename':'scripts/run.py'}],
                      [self.files[0]|{'filename':'projects/dev/other.json'}],
                      [self.files[0]|{'status':'removed'}],
                      [self.files[0]|{'changes':101}]]:
            self.assertFalse(deployment_data_only(self.pr,files,self.repo,self.api))

        for key,value in [('extra','unsafe'),('branch','main'),('enabled',False),('commit_sha','mutable')]:
            old=copy.deepcopy(self.value);self.value[key]=value
            self.assertFalse(deployment_data_only(self.pr,self.files,self.repo,self.api))
            self.value=old
        binding.side_effect=ValueError('Unauthorized origin')
        self.assertFalse(deployment_data_only(self.pr,self.files,self.repo,self.api))

    def test_proposal_installation_scope_must_be_exact(self):
        with patch.dict('os.environ',{'PROPOSAL_APP_ENABLED':'true','PROPOSAL_APP_TOKEN':'fixture',
                                     'PROPOSAL_APP_SLUG':APP_SLUG}):
            for scope in ([], [self.repo,'owner/extra'], ['owner/extra']):
                api=Mock(return_value={'total_count':len(scope),
                                       'repositories':[{'full_name':repo} for repo in scope]})
                with self.assertRaisesRegex(ValueError,'only the manager'):
                    publication_token(self.repo,api)
                api.assert_called_once_with('GET','installation/repositories?per_page=2',token='fixture')

    @patch('deployment_requests.approval',return_value={'decision':'approve'})
    @patch('authorization_ci.project_binding')
    def test_deployment_current_parent_and_exact_manifest_are_required(self,_binding,approval):
        from deployment_requests import request_body
        previous='d'*40
        marker,digest,body=request_body(self.value,previous,[])
        pr=self.pr|{'body':marker+'\n\nRefs #7 · revisão',
                    'head':self.pr['head']|{'ref':'deployment/development/example/'+digest+'-12345678'}}
        issue={'number':7,'state':'open','user':{'login':'github-actions[bot]'},'body':body}
        current=previous
        def api(method,path):
            if '/issues/7' in path:return issue
            return self.api(method,path)
        with patch('authorization_ci.subprocess.check_output',side_effect=lambda *a,**kw:current):
            self.assertTrue(pending_deployment_provenance(pr,self.files,self.repo,'e'*40,api))
            current='f'*40
            self.assertFalse(pending_deployment_provenance(pr,self.files,self.repo,'e'*40,api))
            current=previous
            approval.return_value={'decision':'reject'}
            self.assertFalse(pending_deployment_provenance(pr,self.files,self.repo,'e'*40,api))
            approval.return_value={'decision':'approve'}
            self.value=self.value|{'commit_sha':'c'*40}
            self.assertFalse(pending_deployment_provenance(pr,self.files,self.repo,'e'*40,api))

    @patch('deployment_requests.approval')
    @patch('deployment_requests.candidate_key',return_value='f'*64)
    @patch('authorization_ci.project_binding')
    def test_merge_only_requires_ci_provenance_and_current_successful_proof(self,_binding,_key,approval):
        from deployment_requests import request_body
        previous='d'*40
        marker,digest,body=request_body(self.value,previous,[],merge_only=True)
        pr=self.pr|{'body':marker+'\n\nRefs #7 · merge-only/v1\n',
                    'head':self.pr['head']|{'ref':'deployment/development/example/'+digest+'-12345678'}}
        issue={'number':7,'state':'open','user':{'login':'github-actions[bot]'},'body':body}
        proof={'body':'<!-- deployment-candidate-pass '+'f'*64+' -->\n','user':issue['user']}
        closed=[];comments=[proof];signed=True
        def api(method,path):
            if '/events?' in path:return closed
            if '/comments?' in path:return comments
            if path.endswith('/issues/7'):return issue
            if '/git/commits/' in path:return {'verification':{'verified':signed}}
            return self.api(method,path)
        with patch('authorization_ci.subprocess.check_output',return_value=previous):
            self.assertTrue(pending_deployment_provenance(pr,self.files,self.repo,'e'*40,api))
            comments=[]
            self.assertFalse(pending_deployment_provenance(pr,self.files,self.repo,'e'*40,api))
            comments=[proof];closed=[{'event':'closed'}]
            self.assertFalse(pending_deployment_provenance(pr,self.files,self.repo,'e'*40,api))
            closed=[];signed=False
            self.assertFalse(pending_deployment_provenance(pr,self.files,self.repo,'e'*40,api))
            signed=True;issue['body']=body+' edited'
            self.assertFalse(pending_deployment_provenance(pr,self.files,self.repo,'e'*40,api))
        approval.assert_not_called()

    @patch('authorization_ci.project_binding')
    @patch('authorization_ci.authority',return_value={'repository':'owner/manager'})
    @patch('authorization_ci.pages')
    def test_only_stale_merge_only_pr_gets_closed_after_supersession(self,pages,_authority,_binding):
        from deployment_requests import SUPERSEDED_LABEL, request_body
        previous='d'*40
        marker,digest,body=request_body(self.value,previous,[],merge_only=True)
        pr=self.pr|{'body':marker+'\n\nRefs #7 · merge-only/v1\n',
                    'head':self.pr['head']|{'ref':'deployment/development/example/'+digest+'-12345678'}}
        issue={'number':7,'state':'closed','state_reason':'not_planned','user':{'login':'github-actions[bot]'},
               'labels':[{'name':SUPERSEDED_LABEL}],'body':body}
        pull_path='repos/owner/manager/pulls/12'
        pages.return_value=[pr]
        self.merge_base='f'*40
        def api(method,path,payload=None):
            if path.endswith('/issues/7'):
                return issue
            if method=='GET' and path==pull_path:
                return pr
            return self.api(method,path,payload)
        with patch('authorization_ci.gh',side_effect=api), patch('authorization_ci.current_manifest_parent',return_value='e'*40) as parent:
            self.assertEqual(reconcile(),[{'pull_request':12,'status':'SUPERSEDED_PROPOSAL_CLOSED'}])
            self.assertIn(('PATCH',pull_path,{'state':'closed'}),self.calls)
            self.calls.clear()
            parent.return_value=previous
            self.assertEqual(reconcile(),[])
            parent.return_value='e'*40
            issue['labels']=[]
            self.assertEqual(reconcile(),[])
            issue['labels']=[{'name':SUPERSEDED_LABEL}]
            self.files.append({'filename':'scripts/unrelated.py'})
            self.assertEqual(reconcile(),[])
            self.assertFalse(any(method!='GET' for method,_,_ in self.calls))

    @patch('authorization_ci.pending_deployment_provenance',side_effect=lambda p,f,r,m,api:deployment_data_only(p,f,r,api))
    @patch('authorization_ci.project_binding')
    @patch('authorization_ci.authority',return_value={'repository':'owner/manager'})
    @patch('authorization_ci.pages')
    def test_stale_branch_updated_then_ci_only_never_review_merge_or_provision(self,pages,authority,binding,_provenance):
        pages.return_value=[self.pr]
        with patch('authorization_ci.gh',side_effect=self.api):
            self.merge_base='f'*40
            self.assertEqual(reconcile(),[{'pull_request':12,'status':'BRANCH_UPDATE_REQUESTED'},
                {'pull_request':12,'head':'9'*40,'status':'DATA_ONLY_CI_DISPATCHED'}])
            self.assertIn(('PUT','repos/owner/manager/pulls/12/update-branch',{'expected_head_sha':'c'*40}),self.calls)
            self.assertFalse(any('/actions/runs/' in p for _,p,_ in self.calls))
            self.assertIn(('POST','repos/owner/manager/actions/workflows/validate.yml/dispatches',
                {'ref':self.pr['head']['ref'],'inputs':{'mode':'validate','base_sha':'e'*40}}),self.calls)
            self.calls=[];self.merge_base='e'*40
            self.assertEqual(reconcile(),[{'pull_request':12,'run_id':42,'status':'DATA_ONLY_CI_APPROVED'}])
            writes=[(m,p) for m,p,_ in self.calls if m!='GET']
            self.assertEqual(writes,[('POST','repos/owner/manager/actions/runs/42/approve')])

    @patch('authorization_ci.time.sleep')
    @patch('authorization_ci.pending_deployment_provenance',side_effect=lambda p,f,r,m,api:deployment_data_only(p,f,r,api))
    @patch('authorization_ci.project_binding')
    @patch('authorization_ci.authority',return_value={'repository':'owner/manager'})
    @patch('authorization_ci.pages')
    def test_async_update_never_dispatches_old_or_injected_head(self,pages,authority,binding,_provenance,sleep):
        pages.return_value=[self.pr];self.merge_base='f'*40
        for advance,injected in [(False,False),(True,True)]:
            self.advance=advance;self.inject_code=injected;self.updated=False;self.calls=[]
            with patch('authorization_ci.gh',side_effect=self.api):
                self.assertEqual(reconcile(),[{'pull_request':12,'status':'BRANCH_UPDATE_REQUESTED'}])
            self.assertFalse(any(p.endswith('/dispatches') or '/actions/runs/' in p for _,p,_ in self.calls))

    def dispatched_run(self):
        return {'id':42,'event':'workflow_dispatch','status':'completed','conclusion':'success',
            'path':'.github/workflows/validate.yml','head_sha':self.pr['head']['sha'],
            'head_branch':self.pr['head']['ref'],'head_repository':{'full_name':self.repo},
            'actor':{'login':'github-actions[bot]'},
            'html_url':'https://github.com/'+self.repo+'/actions/runs/42'}

    def test_only_exact_completed_native_validation_can_supply_evidence(self):
        run=self.dispatched_run()
        self.assertTrue(successful_dispatched_validation(run,self.pr,self.repo))
        for field,value in [('id',True),('event','push'),('status','in_progress'),
                            ('conclusion','failure'),('conclusion','cancelled'),
                            ('path','.github/workflows/untrusted.yml'),('head_sha','f'*40),
                            ('head_branch','feature/untrusted'),('head_repository',None),
                            ('actor',{'login':'attacker'}),('html_url','https://attacker.invalid/')]:
            with self.subTest(field=field,value=value):
                self.assertFalse(successful_dispatched_validation(run|{field:value},self.pr,self.repo))

    @patch('authorization_ci.admitted',return_value=True)
    def test_report_real_success_idempotently_without_approving_or_merging(self,admitted):
        run=self.dispatched_run();statuses=[];main='e'*40;fresh=copy.deepcopy(self.pr)
        def api(method,path,payload=None):
            self.calls.append((method,path,payload))
            if path.endswith('/statuses') and method=='GET':return statuses
            if path.endswith('/branches/main'):return {'protected':True,'commit':{'sha':main}}
            if path.endswith('/pulls/12'):return fresh
            return {}
        comparison={'files':self.files,'merge_base_commit':{'sha':main}}
        with patch('authorization_ci.gh',side_effect=api):
            result=report_dispatched_validation(self.pr,comparison,self.repo,main,[run])
            self.assertEqual(result['status'],'NATIVE_CI_STATUS_REPORTED')
            writes=[(m,p,v) for m,p,v in self.calls if m!='GET']
            self.assertEqual(len(writes),1)
            self.assertEqual(writes[0][1],'repos/owner/manager/statuses/'+'c'*40)
            self.assertEqual(writes[0][2]['target_url'],run['html_url'])
            statuses.append(writes[0][2]|{'creator':{'login':'github-actions[bot]'}})
            self.calls=[]
            self.assertIsNone(report_dispatched_validation(self.pr,comparison,self.repo,main,[run]))
            self.assertFalse(any(m!='GET' for m,_,_ in self.calls))
            statuses=[]
            for scope in ['rejected','changed_head','changed_main','existing_pr_run','failed_validation']:
                self.calls=[];admitted.return_value=scope!='rejected'
                fresh=copy.deepcopy(self.pr);main='e'*40
                if scope=='changed_head':fresh['head']['sha']='f'*40
                if scope=='changed_main':main='f'*40
                runs=([run,{'event':'pull_request'}] if scope=='existing_pr_run' else
                      [run|{'conclusion':'failure'}] if scope=='failed_validation' else [run])
                self.assertIsNone(report_dispatched_validation(self.pr,comparison,self.repo,'e'*40,runs))
                self.assertFalse(any(m!='GET' for m,_,_ in self.calls),scope)


if __name__=='__main__':unittest.main()
