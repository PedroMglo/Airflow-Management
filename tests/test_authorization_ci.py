"""CI admission never authorizes a resource or runs arbitrary PR code."""
import base64
import copy
import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path[:0]=[str(Path(__file__).resolve().parents[1]/'scripts')]
from authorization_ci import (
    deployment_data_only,
    eligible,
    pending_deployment_provenance,
    reconcile,
)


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


if __name__=='__main__':unittest.main()
