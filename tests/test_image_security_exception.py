"""Exact image-risk acceptance never becomes a clean audit or another grant."""

import copy
import json
import shutil
import sys
import tempfile
import unittest
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(ROOT/'scripts'),str(ROOT/'infrastructure/airflow')]
from resource_gate import pending_resources
from resource_provisioning import provision_exception, provision_runtime
from runtime_policy import (
    checked_runtime,
    control_runtime,
    production_image_exception_matches,
)

from validation.governance import (
    bindings,
    discover_security,
    fingerprint,
    image_audit_binding,
    load,
)

IMAGE='sha256:e873bf1173b10742ac88dce714282566af49cc740daaad1b3e280661e7447965'
LOCK='c5c4b68adad785a33ef8dba06bdae081bea00c0666f87a4dc7498bbb74bfdb4c'
RUNTIME='casa-inteligente-py312-v2'
PID='casa-inteligente'
NOW=datetime(2026,12,14,tzinfo=UTC)


class ImageSecurityExceptionTests(unittest.TestCase):
    def setUp(self):
        clock=self.enterContext(patch('runtime_policy.datetime',wraps=datetime))
        clock.now.return_value=NOW
        discovery_clock=self.enterContext(patch('validation.governance.datetime',wraps=datetime))
        discovery_clock.now.return_value=NOW
        self.audits=json.loads((ROOT/'policies/runtime-images.json').read_text())['images']
        self.audit=self.audits[IMAGE]
        self.envelopes=[]
        # Reconstruct the historical policy in an isolated test root only.
        area=self.enterContext(tempfile.TemporaryDirectory())
        self.historical_root=root=Path(area)
        shutil.copytree(ROOT/'fixtures/legacy-conformance/security-exceptions',root/'policies/security-exceptions')
        for relative in ('contracts/v1/security_exception.schema.json','policies/runtime-images.json',self.audit['validation']):
            destination=root/relative
            destination.parent.mkdir(parents=True,exist_ok=True)
            shutil.copyfile(ROOT/relative,destination)
        with patch('validation.governance.ROOT',root):
            records=discover_security(PID,{RUNTIME:{'image':IMAGE,'dependencies_sha256':LOCK}},environment='production')
        for r in records:
            self.envelopes.append({'kind':'security_exception','id':r['id'],'environment':'production',
                'project_id':PID,'request':r['contract'],'bindings':r['bindings'],'request_sha256':r['request_sha256']})
        self.image=next(v for v in self.envelopes if v['request']['security_exception']['policy_id']=='IMAGE-SECURITY')
        self.project={'id':PID,'runtime_id':RUNTIME,'environment':'production',
            'components':['airflow','dlt','dbt'],'requirements_lock_sha256':LOCK,
            'resource_envelopes':[{'kind':'runtime','id':RUNTIME,'request':{'runtime':{'image':IMAGE}},
                                   'bindings':{'dependencies_sha256':LOCK}},*self.envelopes]}
        self.config={'project_profiles':{PID:'dedicated'},'execution_profiles':{
            'dedicated':{'trusted_projects':[PID],'production_enabled':True}}}

    def test_retired_exceptions_are_not_discovered_from_active_policy(self):
        self.assertEqual(discover_security(PID,{RUNTIME:{'image':IMAGE,'dependencies_sha256':LOCK}},
                                           environment='production'),[])
        self.assertEqual(provision_exception(self.image)[0],'PENDING_SECURITY')
        item={'kind':'runtime','id':RUNTIME,'project_id':PID,'environment':'production',
              'request':{'runtime':{'type':'docker','image':IMAGE}},'bindings':{'dependencies_sha256':LOCK}}
        self.assertEqual(provision_runtime(item)[0],'PENDING_SECURITY')

    def test_exact_published_image_and_dependency_exceptions_pass_without_cleaning_findings(self):
        self.assertEqual(self.image['request_sha256'],self.audit['production_image_exception_sha256'])
        self.assertEqual(self.image['bindings']['image_audit']['matches'],31)
        self.assertTrue(production_image_exception_matches(self.image,self.audit,IMAGE,LOCK))
        self.assertEqual(checked_runtime(self.project,self.config,self.audits),IMAGE)
        self.assertIs(self.audit['production_allowed'],False)
        self.assertEqual(self.audit['image_audit_matches'],31)
        self.assertEqual(len(self.audit['audit_findings']),1)

    def test_missing_image_or_dependency_exception_is_not_covered_by_the_other(self):
        for policy in ('IMAGE-SECURITY','DEPS-SECURITY'):
            project=copy.deepcopy(self.project)
            project['resource_envelopes']=[v for v in project['resource_envelopes'] if
                v['kind']!='security_exception' or v['request']['security_exception']['policy_id']!=policy]
            with self.subTest(policy=policy),self.assertRaises(ValueError):
                checked_runtime(project,self.config,self.audits)

    def test_scope_and_expiry_and_advisory_reduction_fail(self):
        for field,value in [('artifact','sha256:'+'1'*64),('runtime_id','other-runtime'),
                            ('environment','conformance'),('expires_at','2026-12-13T23:59:59Z'),
                            ('advisory_ids',['GO-2026-6888'])]:
            item=copy.deepcopy(self.image);item['request']['security_exception'][field]=value
            item['request_sha256']=fingerprint('security_exception',item['request'],item['bindings'])
            with self.subTest(field=field):
                self.assertFalse(production_image_exception_matches(item,self.audit,IMAGE,LOCK))
        for override in ({'project_id':'another-project'},{'environment':'development'},
                         {'request_sha256':'0'*64},{'bindings':{'runtime':{'image':IMAGE,'dependencies_sha256':'0'*64}}}):
            with self.subTest(override=override):
                self.assertFalse(production_image_exception_matches(self.image|override,self.audit,IMAGE,LOCK))

    def test_report_hash_complete_match_list_and_count_are_bound(self):
        evidence=json.loads((ROOT/self.audit['validation']).read_text())
        with tempfile.TemporaryDirectory() as area:
            root=Path(area);path=root/self.audit['validation'];path.parent.mkdir(parents=True)
            for change in ('report','location','extra','count'):
                value=copy.deepcopy(evidence);audit=copy.deepcopy(self.audit)
                report=value['image_audit']
                if change=='report':report['raw_report_sha256']='f'*64
                elif change=='location':report['matches'][0]['locations']=['different-physical-binary']
                elif change=='extra':
                    report['matches'].append(copy.deepcopy(report['matches'][0]));audit['image_audit_matches']=32
                else:audit['image_audit_matches']=30
                path.write_text(json.dumps(value))
                with self.subTest(change=change),patch('runtime_policy.ROOT',root):
                    self.assertFalse(production_image_exception_matches(self.image,audit,IMAGE,LOCK))
        with self.assertRaises(ValueError):
            image_audit_binding(self.audit|{'validation':'../private.json'},lambda p:b'{}')

    def test_finding_order_does_not_change_identity_or_drop_duplicate_matches(self):
        evidence=json.loads((ROOT/self.audit['validation']).read_text())
        original=image_audit_binding(self.audit,lambda p:json.dumps(evidence).encode())
        evidence['image_audit']['matches'].reverse()
        self.assertEqual(image_audit_binding(self.audit,lambda p:json.dumps(evidence).encode()),original)
        evidence['image_audit']['matches'].pop()
        with self.assertRaises(ValueError):image_audit_binding(self.audit,lambda p:json.dumps(evidence).encode())

    def test_control_plane_and_disabled_or_other_project_profiles_remain_blocked(self):
        with self.assertRaises(ValueError):control_runtime({'control_plane_runtime_image':IMAGE},{},self.audits,production=True)
        config=copy.deepcopy(self.config);config['execution_profiles']['dedicated']['production_enabled']=False
        with self.assertRaises(ValueError):checked_runtime(self.project,config,self.audits)
        config=copy.deepcopy(self.config);config['execution_profiles']['dedicated']['trusted_projects']=['other']
        with self.assertRaises(ValueError):checked_runtime(self.project,config,self.audits)

    def test_native_task_gate_requires_independent_merged_grants_and_valid_expiry(self):
        requirements=[{'kind':v['kind'],'id':v['id'],'request_sha256':v['request_sha256'],
                       'required_by':v['request']['request']['required_by']} for v in self.envelopes]
        project=self.project|{'resource_requirements':requirements};dag=PID+'.iot.archive_legacy'
        states={'resources':{}}
        self.assertEqual(len(pending_resources(dag,project,states,NOW)),2)
        for v in self.envelopes:
            states['resources'][PID+':security_exception:'+v['id']]={
                'project_id':PID,'environment':'production','request_sha256':v['request_sha256'],
                'status':'VERIFIED','expires_at':v['request']['security_exception']['expires_at']}
        self.assertEqual(pending_resources(dag,project,states,NOW),[])
        self.assertEqual(len(pending_resources(dag,project,states,datetime(2026,12,21,tzinfo=UTC))),2)
        states['resources'][PID+':security_exception:'+self.image['id']]['status']='PENDING_APPROVAL'
        self.assertEqual(len(pending_resources(dag,project,states,NOW)),1)

    def test_native_provisioners_use_the_same_scoped_policy(self):
        worker={'Config':{'Env':['DLT_USE_JSON=simplejson']}}
        with patch('validation.governance.ROOT',self.historical_root),\
                patch('resource_provisioning.inspect_worker',return_value=({'scope':'project'},worker)):
            for item in self.envelopes:
                self.assertEqual(provision_exception(item)[0],'VERIFIED')
        item=copy.deepcopy(self.image);item['environment']='conformance'
        item['request']['security_exception']['environment']='conformance'
        self.assertEqual(provision_exception(item)[0],'PENDING_CONTROL')

    def test_runtime_provisioning_keeps_image_layers_and_installed_lock_checks(self):
        item={'kind':'runtime','id':RUNTIME,'project_id':PID,'environment':'production',
              'request':{'runtime':{'type':'docker','image':IMAGE}},'bindings':{'dependencies_sha256':LOCK}}
        worker={'Id':'synthetic-worker','Image':'derived','Config':{'Hostname':'synthetic'}}
        def docker(*args):
            if args[:2]==('image','inspect'):
                return json.dumps([{'RootFS':{'Layers':['base'] if args[2]==IMAGE else ['base','management']}}])
            name=args[-1].rsplit('/',1)[1]
            return self.audit['locks']['/tmp/'+name]+'  '+args[-1]
        with patch('validation.governance.ROOT',self.historical_root),\
                patch('resource_provisioning.inspect_worker',return_value=({'scope':'project'},worker)),\
                patch('resource_provisioning.docker',side_effect=docker):
            self.assertEqual(provision_runtime(item)[0],'VERIFIED')
            # The dependency base still has to be the exact inherited layers.
            with patch('resource_provisioning.docker',side_effect=lambda *a: json.dumps([
                    {'RootFS':{'Layers':['base'] if a[2]==IMAGE else ['unrelated']}}])):
                self.assertEqual(provision_runtime(item)[0],'DRIFT')
            with patch('resource_provisioning.production_image_accepted',return_value=False):
                self.assertEqual(provision_runtime(item)[0],'PENDING_SECURITY')

    def test_isolated_mcp_runtime_lock_must_match_the_reviewed_digest(self):
        item={'kind':'runtime','id':RUNTIME,'project_id':PID,'environment':'development',
              'request':{'runtime':{'type':'docker','image':IMAGE}},'bindings':{'dependencies_sha256':LOCK}}
        worker={'Id':'synthetic-worker','Image':'derived','Config':{'Hostname':'synthetic'}}
        lock_hash='a'*64
        image_state=json.dumps([{'RootFS':{'Layers':['base']}}])
        with tempfile.TemporaryDirectory() as area:
            path=Path(area)/'policies/runtime-images.json'
            path.parent.mkdir()
            path.write_text(json.dumps({'images':{IMAGE:{'dependencies_sha256':LOCK,
                'locks':{'/tmp/mcp.lock':lock_hash}}}}))
            with patch('resource_provisioning.ROOT',Path(area)), \
                    patch('resource_provisioning.inspect_worker',return_value=({'scope':'project'},worker)), \
                    patch('resource_provisioning.docker',side_effect=[image_state,image_state,lock_hash]) as docker:
                self.assertEqual(provision_runtime(item)[0],'VERIFIED')
                docker.assert_called_with('exec',worker['Id'],'sha256sum','/opt/airflow/runtime-locks/mcp.lock')
                docker.side_effect=[image_state,image_state,'b'*64]
                self.assertEqual(provision_runtime(item)[0],'DRIFT')

    def test_catalog_runtime_lock_keys_are_supported_by_provisioning(self):
        worker = {'Id': 'worker', 'Image': 'derived', 'Config': {'Hostname': 'worker'}}
        image_state = json.dumps([{'RootFS': {'Layers': ['base']}}])
        for image, audit in self.audits.items():
            item = {
                'id': RUNTIME, 'project_id': PID, 'environment': 'development',
                'request': {'runtime': {'type': 'docker', 'image': image}},
                'bindings': {'dependencies_sha256': audit['dependencies_sha256']},
            }
            def docker(*args, locks=audit['locks']):
                if args[:2] == ('image', 'inspect'):
                    return image_state
                return locks['/tmp/' + Path(args[-1]).name]

            with (
                self.subTest(image=image),
                patch('resource_provisioning.inspect_worker', return_value=({'scope': 'project'}, worker)),
                patch('resource_provisioning.docker', side_effect=docker),
            ):
                self.assertEqual(provision_runtime(item)[0], 'VERIFIED')

    def test_image_binding_cannot_be_supplied_by_consumer_without_trusted_audit(self):
        request=load((ROOT/'fixtures/legacy-conformance/security-exceptions/casa_image_production_v2.yml').read_text())
        with self.assertRaises(ValueError):
            bindings('security_exception',request,None,{RUNTIME:{'image':IMAGE,'dependencies_sha256':LOCK}})
