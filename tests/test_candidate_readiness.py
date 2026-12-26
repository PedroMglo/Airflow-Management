"""Preparing an immutable candidate never grants resources or replaces a release."""
import copy
import hashlib
import json
import sys
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import yaml

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'scripts'))
import generate_release as release
import resource_requests
from deployments import validate_manifest
from test_governance import sample

from validation import governance


class CandidateReadinessTests(unittest.TestCase):
    def setUp(self):
        self.manifest={'contract_version':1,'project_id':'example','repository':'team/example',
            'branch':'airflow','commit_sha':'a'*40,'bundle_path':'airflow','environment':'conformance','enabled':True}
        self.project={'id':'example','branch':'airflow','commit':'a'*40,'environment':'conformance',
            'enabled':True,'runtime_id':'old','components':['airflow'],'allowed_pools':['example_tasks']}
        self.runtime={'kind':'runtime','id':'new','request_sha256':'b'*64,'bindings':{'dependencies_sha256':'lock'},
            'request':{'runtime':{'image':'sha256:'+'1'*64},'request':{'required_by':['example.domain.test']}}}

    def generate(self,declared='new',items=None):
        selected=items if items is not None else [self.runtime]
        def blob(p,sha,path):
            if path=='airflow/project.yml':return yaml.safe_dump({'resources':{'runtime':declared}}).encode()
            return b''
        def git(p,args):
            return 'a'*40 if args[0]=='rev-list' else '\n'.join('airflow/contracts/runtimes/'+i['id']+'.yml' for i in selected)
        with ExitStack() as stack:
            for name,value in [('project_binding',self.project),('authority',{'project_profiles':{'example':'worker'},'execution_profiles':{'worker':{'queue':'example'}}}),
                               ('git_file',None),('source',None),('fetch_request',{}),('envelope',None),('discover_security',[])]:
                mocked=stack.enter_context(patch.object(release,name,return_value=copy.deepcopy(value)))
                if name=='git_file':mocked.side_effect=blob
                if name=='source':mocked.side_effect=git
                if name=='envelope':mocked.side_effect=copy.deepcopy(selected)
            write=stack.enter_context(patch.object(release,'write_artifacts',side_effect=lambda p,*a,**k:p))
            result=release.generate({'example':'.'},'unused',manifests=[self.manifest],index_only=True)
            self.assertTrue(write.call_args.kwargs['index_only'])
            return result[0]

    def test_candidate_uses_declared_runtime_without_provisioning_or_grants(self):
        p=self.generate()
        self.assertEqual(p['runtime_id'],'new')
        self.assertEqual(p['commit'],self.manifest['commit_sha'])
        self.assertEqual(p['resource_requirements'][0]['request_sha256'],'b'*64)
        self.assertNotIn('status',p['resource_requirements'][0])
        self.assertEqual(p['requirements_lock_sha256'],hashlib.sha256(b'').hexdigest())
        self.assertEqual(self.project['runtime_id'],'old')

    def test_missing_extra_or_inconsistent_runtime_rejected(self):
        for declared,items in [('other',None),('new',[]),('new',[self.runtime,self.runtime|{'id':'other'}])]:
            with self.subTest(declared=declared,items=items),self.assertRaisesRegex(ValueError,'matching Runtime Contract'):
                self.generate(declared,items)

    def test_native_manifest_unknown_properties_and_wrong_branch_blocked(self):
        self.assertEqual(validate_manifest(self.manifest),self.manifest)
        for change in [{'approved':True},{'branch':'airflow','environment':'production'},{'commit_sha':'main'}]:
            with self.subTest(change=change),self.assertRaises(ValueError):
                validate_manifest(self.manifest|change)

    def test_index_only_never_materializes_operational_resources(self):
        with (tempfile.TemporaryDirectory() as tmp,patch.object(release,'overlay',side_effect=AssertionError('No mounts')),
              patch.object(release,'write_dbt_profile',side_effect=AssertionError('No operational profiles'))):
            release.write_artifacts([],{},tmp,index_only=True)
            self.assertEqual({p.name for p in Path(tmp).iterdir()},{'airflow.cfg','project-index.json'})

    def test_old_exception_never_transfers_to_new_runtime_or_environment(self):
        value=yaml.safe_load((ROOT/'fixtures/legacy-conformance/security-exceptions/dlt_orjson_conformance_001.yml').read_text())
        pid=value['request']['project_id'];rid=value['security_exception']['runtime_id']
        with tempfile.TemporaryDirectory() as tmp:
            folder=Path(tmp)/'policies/security-exceptions';folder.mkdir(parents=True)
            schemas=Path(tmp)/'contracts/v1';schemas.mkdir(parents=True)
            (schemas/'security_exception.schema.json').write_bytes((ROOT/'contracts/v1/security_exception.schema.json').read_bytes())
            file=folder/(value['security_exception']['id']+'.yml')
            file.write_text(yaml.safe_dump(value))
            with patch.object(governance,'ROOT',Path(tmp)):
                self.assertEqual(governance.discover_security(pid,{'new':{}},environment='conformance'),[])
                self.assertEqual(governance.discover_security(pid,{rid:{}},environment='production'),[])
                value['security_exception']['expires_at']='2000-01-01T00:00:00Z';file.write_text(yaml.safe_dump(value))
                with self.assertRaisesRegex(ValueError,'expired'):
                    governance.discover_security(pid,{rid:{}},environment='conformance')

    def test_exception_binds_selected_image_and_lock_not_profile_default(self):
        value={'security_exception':{'runtime_id':'new'}}
        runtime={'runtime':{'image':'selected','dependencies_file':'airflow/requirements.lock'}}
        project=self.project  # Legacy registration default must not rebind the exception.
        digest=hashlib.sha256(b'lock').hexdigest()
        def blob(p,sha,path):
            return b'resources: {runtime: new}' if path.endswith('project.yml') else b'lock'
        audits={'images':{'selected':{'dependencies_sha256':digest}}}
        with patch.object(resource_requests,'git_file',side_effect=blob),patch.object(resource_requests,'fetch_request',return_value=runtime),patch.object(resource_requests,'manager_file',return_value=json.dumps(audits).encode()):
            result=resource_requests.security_bindings(project,'c'*40,value)
            self.assertEqual(result,{'runtime':{'image':'selected','dependencies_sha256':digest}})
            audits['images']['selected']['dependencies_sha256']='different'
            with patch.object(resource_requests,'manager_file',return_value=json.dumps(audits).encode()),self.assertRaisesRegex(ValueError,'exact audited'):
                resource_requests.security_bindings(project,'c'*40,value)

    def test_request_discovery_preserves_historical_exception_without_rebinding(self):
        old={'request':{'project_id':'example'},'security_exception':{'runtime_id':'old','environment':'conformance'}}
        def git(_p,args):
            return self.project['commit'] if args[0]=='rev-list' else ''
        def manager_output(args,**kwargs):
            return 'c'*40 if 'rev-parse' in args else 'policies/security-exceptions/old.yml'
        with (patch.object(resource_requests,'source',side_effect=git),
              patch.object(resource_requests.subprocess,'check_output',side_effect=manager_output),
              patch.object(resource_requests,'manager_file',return_value=yaml.safe_dump(old).encode()),
              patch.object(resource_requests,'git_file',return_value=b'resources: {runtime: new}'),
              patch.object(resource_requests,'envelope',side_effect=AssertionError('Historical exception must not be rebound')),
              patch.object(resource_requests,'gh',side_effect=AssertionError('No issue mutation'))):
            self.assertEqual(resource_requests.publish(self.project,self.project['commit']),[])
            with self.assertRaisesRegex(ValueError,'Exception runtime differs'):
                resource_requests.security_bindings(self.project,'c'*40,old)

    def test_retained_exception_is_verified_against_effective_code_without_redirecting_source(self):
        current=self.project|{'runtime_id':'new','repository_slug':'team/example'}
        old=current|{'runtime_id':'old','commit':'b'*40}
        value={'security_exception':{'runtime_id':'old'}}
        item={'kind':'security_exception','project_id':'example','repository':'team/manager','branch':'main',
              'commit':'c'*40,'path':'policies/security-exceptions/old.yml','request':value,
              'bindings':{'runtime':{'image':'old-image'}},'request_sha256':'d'*64}
        with (patch.object(resource_requests,'marker_item',return_value=item),
              patch.object(resource_requests,'project',return_value=current),
              patch.object(resource_requests,'authority',return_value={'repository':'team/manager'}),
              patch.object(resource_requests,'fetch_request',return_value=value) as fetch,
              patch.object(resource_requests,'security_bindings',return_value=item['bindings']) as bind,
              patch.object(resource_requests,'fingerprint',return_value=item['request_sha256'])):
            self.assertEqual(resource_requests.decode_issue({},effective_project=old),item)
            bind.assert_called_once_with(old,'c'*40,value)
            fetch.assert_called_once_with(old,'c'*40,item['path'])
            for key,other in [('id','other'),('repository_slug','other/repo'),('branch','main'),('environment','production')]:
                with self.subTest(key=key),self.assertRaisesRegex(ValueError,'registered project'):
                    resource_requests.decode_issue({},effective_project=old|{key:other})


class PublishedExceptionTests(unittest.TestCase):
    def publish(self, *, reject_current=False):
        current=sample('security_exception')
        old=copy.deepcopy(current)
        old['security_exception'].update(id='example_old',runtime_id='example_old_runtime',
                                         expires_at='2000-01-01T00:00:00Z')
        project={'id':'example','repository_slug':'team/example','branch':'airflow',
                 'environment':'conformance','runtime_id':'example_old_runtime','commit':'b'*40}
        paths={'policies/security-exceptions/example_old.yml':old,
               'policies/security-exceptions/example_exception.yml':current}
        requested=[]
        def fetch(p,commit,path):
            requested.append(path)
            if path.endswith('example_old.yml'):raise AssertionError('Old exception must not be rebound')
            if reject_current:raise ValueError('Selected exception has expired')
            return copy.deepcopy(current)
        runtime={'example_runtime':{'image':'sha256:'+'1'*64,'dependencies_sha256':'a'*64}}
        with ExitStack() as stack:
            stack.enter_context(patch.object(resource_requests,'source',side_effect=lambda p,args:'b'*40 if args[0]=='rev-list' else ''))
            stack.enter_context(patch.object(resource_requests.subprocess,'check_output',side_effect=lambda args,**kw:'c'*40 if 'rev-parse' in args else '\n'.join(paths)))
            stack.enter_context(patch.object(resource_requests,'manager_file',side_effect=lambda c,path:yaml.safe_dump(paths[path]).encode()))
            stack.enter_context(patch.object(resource_requests,'git_file',return_value=b'resources: {runtime: example_runtime}'))
            stack.enter_context(patch.object(resource_requests,'fetch_request',side_effect=fetch))
            stack.enter_context(patch.object(resource_requests,'security_bindings',side_effect=lambda p,c,v:governance.bindings('security_exception',v,None,runtime)))
            stack.enter_context(patch.object(resource_requests.subprocess,'run',return_value=SimpleNamespace(returncode=0)))
            stack.enter_context(patch.object(resource_requests,'issue_inventory',return_value=[]))
            stack.enter_context(patch.object(resource_requests,'find_issue',return_value=None))
            stack.enter_context(patch.object(resource_requests,'find_pending_issue',return_value=None))
            api=stack.enter_context(patch.object(resource_requests,'gh',return_value={'number':7,'html_url':'https://example.invalid/7'}))
            result=resource_requests.publish(project,'b'*40)
            return result,requested,api.call_count

    def test_publisher_selects_source_runtime_and_preserves_old_exception_history(self):
        result,requested,writes=self.publish()
        self.assertEqual([x['id'] for x in result],['example_exception'])
        self.assertEqual(requested,['policies/security-exceptions/example_exception.yml'])
        self.assertEqual(writes,1)

    def test_invalid_selected_exception_still_blocks_publication(self):
        with self.assertRaisesRegex(ValueError,'Selected exception has expired'):
            self.publish(reject_current=True)
