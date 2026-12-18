"""Dependency recovery must not depend on a working consumer or provisioner."""
import copy
import sys
import unittest
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
import resource_requests as requests
from deployment_requests import request_body


class DiscoveryDependencyTests(unittest.TestCase):
    def setUp(self):
        self.project={'id':'sample','environment':'production','repository_slug':'owner/consumer',
                      'branch':'main','commit':'a'*40}
        self.manifest={'contract_version':1,'project_id':'sample','environment':'production',
                       'repository':'owner/consumer','branch':'main','commit_sha':'a'*40,
                       'enabled':True,'bundle_path':'airflow'}
        self.item={'display_version':requests.DISPLAY_VERSION,'kind':'access','id':'sample_state',
                   'project_id':'sample','environment':'production','repository':'owner/consumer',
                   'branch':'main','commit':'b'*40,'path':'airflow/contracts/access/sample_state.yml',
                   'request_sha256':'c'*64,'bindings':{},
                   'request':{'request':{'project_id':'sample'},'access':{'type':'volume'}}}
        self.resource={'number':8,'id':108,'user':{'login':'github-actions[bot]'},'state':'open',
                       'html_url':'https://github.com/owner/manager/issues/8',
                       'body':requests.body(self.item),'labels':[{'name':'resource-state:pending_provisioning'}]}
        self.deployment=self.deployment_for(self.manifest)
        self.edges={999}  # A manually maintained dependency must survive.
        self.writes=[]

    def deployment_for(self,manifest):
        _,_,body=request_body(manifest,'initial',['PRE-03'],merge_only=True)
        return {'number':7,'id':107,'body':body,'user':{'login':'github-actions[bot]'},'state':'open'}

    def api(self,method,path,payload=None):
        if method=='GET':return copy.deepcopy(self.deployment)
        self.assertEqual((method,path),('POST','repos/owner/manager/issues/7/dependencies/blocked_by'))
        self.edges.add(payload['issue_id']);self.writes.append(payload['issue_id'])
        return {}

    def pages(self,path):
        self.assertEqual(path,'repos/owner/manager/issues/7/dependencies/blocked_by')
        return [{'id':value} for value in self.edges]

    def context(self):
        stack=ExitStack()
        stack.enter_context(patch.object(requests,'authority',return_value={'repository':'owner/manager','administrators':['owner']}))
        stack.enter_context(patch.object(requests,'gh',side_effect=self.api))
        stack.enter_context(patch.object(requests,'pages',side_effect=self.pages))
        return stack

    def test_periodic_discovery_links_blocked_rollout_and_repeats_without_writes(self):
        original=copy.deepcopy(self.resource)
        with self.context(),ExitStack() as stack:
            stack.enter_context(patch.object(requests,'source',side_effect=lambda p,args:'a'*40 if args[0]=='rev-list' else self.item['path']))
            stack.enter_context(patch.object(requests.subprocess,'check_output',side_effect=lambda args,**kw:'d'*40 if 'rev-parse' in args else ''))
            stack.enter_context(patch.object(requests.subprocess,'run',return_value=SimpleNamespace(returncode=0)))
            stack.enter_context(patch.object(requests,'fetch_request',return_value=self.item['request']))
            stack.enter_context(patch.object(requests,'envelope',return_value=self.item|{'commit':'a'*40}))
            stack.enter_context(patch.object(requests,'issue_inventory',side_effect=lambda:copy.deepcopy([self.deployment,self.resource])))
            stack.enter_context(patch('resource_provisioning.provision_access',side_effect=AssertionError('Discovery must not provision')))
            for _ in range(2):
                result=requests.publish(self.project,self.project['commit'])
                self.assertEqual(result[0]['issue'],8)
        self.assertEqual(self.writes,[108])
        self.assertEqual(self.edges,{999,108})
        self.assertEqual(self.resource,original)

    def test_other_scope_stale_version_and_edited_requests_create_no_dependencies(self):
        inventory=[self.resource]
        variants=[self.manifest|{key:value} for key,value in [
            ('project_id','another'),('environment','development'),('repository','another/consumer'),
            ('branch','air-dev'),('commit_sha','e'*40)]]
        inventory += [self.deployment_for(value) for value in variants]
        inventory += [self.deployment|{'body':self.deployment['body']+'edited'},
                      self.deployment|{'user':{'login':'outsider'}}]
        with self.context():
            requests.link_discovered_resources(self.project,'a'*40,[self.item],inventory)
            requests.link_discovered_resources(self.project,'e'*40,[self.item],[self.resource,self.deployment])
            for key,value in [('request_sha256','e'*64),('repository','another/consumer'),
                              ('branch','air-dev'),('environment','development')]:
                requests.link_discovered_resources(self.project,'a'*40,[self.item|{key:value}],
                                                    [self.resource,self.deployment])
        self.assertEqual(self.writes,[])

    def test_ambiguous_write_recovers_by_native_readback_without_replay(self):
        def interrupted(method,path,payload=None):
            result=self.api(method,path,payload)
            if method=='POST':raise TimeoutError('Reply lost after native write')
            return result
        inventory=[self.resource,self.deployment]
        with self.context(),patch.object(requests,'gh',side_effect=interrupted),self.assertRaises(TimeoutError):
            requests.link_discovered_resources(self.project,'a'*40,[self.item],inventory)
        with self.context():
            requests.link_discovered_resources(self.project,'a'*40,[self.item],inventory)
        self.assertEqual(self.writes,[108])
        self.assertEqual(self.edges,{999,108})

    def test_fresh_deployment_change_blocks_mutations(self):
        inventory=[self.resource,copy.deepcopy(self.deployment)]
        self.deployment['body']+='edited'
        with self.context(),self.assertRaises(ValueError):
            requests.link_discovered_resources(self.project,'a'*40,[self.item],inventory)
        self.assertEqual(self.writes,[])
