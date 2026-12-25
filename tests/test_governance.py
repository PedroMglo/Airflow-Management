"""Lifecycle boundaries shared by all five fixed contracts, not a sandbox claim."""
import copy
import shutil
import sys
import tempfile
import unittest
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import yaml

ROOT=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(ROOT),str(ROOT/'scripts'),str(ROOT/'infrastructure/airflow')]
from resource_gate import apply_gate, pending_resources
from resource_requests import decision_comment, fetch_request, publish

from validation.governance import bindings, discover, fingerprint, load, validate


def sample(kind):
    fields={
        'connection':{'conn_id':'example_postgres_raw','conn_type':'postgres','description':'Synthetic fixture',
            'host':'postgres','port':5432,'schema':'fixture','login':'fixture','password':None,'extra':{'sslmode':'verify-full'}},
        'runtime':{'id':'example_runtime','type':'docker','image':'sha256:'+'1'*64,'dependencies_file':'airflow/requirements.lock'},
        'resource':{'id':'example_worker','cpu':2,'memory_mb':2048,'gpu_count':0,'pool':'example_tasks','pool_slots':1,'max_concurrent_tasks':2},
        'access':{'id':'example_state','type':'volume','host':None,'port':None,'protocol':None,'volume':'example_state','mount_path':'/opt/airflow/project-state/example','mode':'rw'},
        'security_exception':{'id':'example_exception','policy_id':'DEPS-SECURITY','artifact':'pkg:pypi/example@1.0',
            'advisory_ids':['GHSA-abcd-efgh-ijkl'],'runtime_id':'example_runtime','environment':'conformance','expires_at':'2027-01-01T00:00:00Z'}}
    value={'contract_version':1,kind:fields[kind],'request':{'project_id':'example','required_by':['example.domain.test'],'justification':'Validação sintética do ciclo de vida administrativo'}}
    if kind=='connection':value['credentials']={'secret_ref':None}
    return value


class GovernanceTests(unittest.TestCase):
    @patch('resource_provisioning.inspect_worker')
    @patch('resource_provisioning.client')
    def test_existing_pool_is_updated_in_place_and_reconciliation_is_idempotent(self,client,inspect):
        from resource_provisioning import provision_resource
        inspect.return_value=({'max_concurrent_tasks':2,'scope':'fixture'}, {'Config':{'Hostname':'fixture'}})
        value=sample('resource')
        value['resource'].update(cpu=None,memory_mb=None,gpu_count=None,max_concurrent_tasks=1)
        pool={'name':'example_tasks','slots':1,'include_deferred':False};mutations=[]
        def api(path,body=None,method='GET'):
            if method=='PATCH':
                # Actual Airflow 3.4.1 validation requires this native field,
                # even though its OpenAPI schema advertises it as nullable.
                self.assertEqual(body['pool'],pool['name'])
                mutations.append(body)
                pool.update({k:v for k,v in body.items() if k!='pool'})
            self.assertNotEqual(method,'POST','Existing pools must not be recreated')
            return {'pools':[pool]} if '?' in path else pool
        client.return_value=api
        item={'project_id':'example','request':value,'request_sha256':'a'*64}
        self.assertEqual(provision_resource(item)[0],'VERIFIED')
        self.assertTrue(pool['include_deferred'])
        self.assertEqual(provision_resource(item)[0],'VERIFIED')
        self.assertEqual(len(mutations),1)

    def test_disabled_project_remains_blocked_even_with_no_missing_resources(self):
        project={'id':'example','enabled':False,'resource_requirements':[]}
        dag=SimpleNamespace(dag_id='example.domain.test',tags=[],tasks=[SimpleNamespace(pool='default')])
        apply_gate(dag,project,{'resources':{}})
        self.assertIn('deployment:disabled',dag.tags)
        self.assertEqual(dag.tasks[0].pool,'example_resources_pending')

    def test_all_fields_required_unknowns_rejected_for_all_types(self):
        for kind in ['connection','runtime','resource','access','security_exception']:
            value=sample(kind);filename=value[kind].get('id',value[kind].get('conn_id'))+'.yml'
            self.assertEqual(validate(kind,value,filename,'example',manager=True),[])
            for key in value[kind]:
                changed=copy.deepcopy(value);del changed[kind][key]
                self.assertTrue(validate(kind,changed,filename,'example',manager=True),(kind,key))
            changed=copy.deepcopy(value);changed[kind]['permissions']=['superuser']
            self.assertTrue(validate(kind,changed,filename,'example',manager=True))

    def test_incompatible_combinations_and_expiry_rejected(self):
        for kind,key,value in [('runtime','image','latest'),('resource','memory_mb',None),
            ('access','host','postgres'),('security_exception','expires_at','2020-01-01T00:00:00Z')]:
            contract=sample(kind);contract[kind][key]=value
            self.assertTrue(validate(kind,contract,'fixture.yml','example',manager=True))
        self.assertTrue(validate('security_exception',sample('security_exception'),'example_exception.yml','example'))

    def test_discovery_ignores_only_valid_expired_manager_exceptions(self):
        value=sample('security_exception')
        value['security_exception']['expires_at']='2020-01-01T00:00:00Z'
        path='policies/security-exceptions/example_exception.yml'
        commit='a'*40
        project={'id':'example','branch':'main','commit':commit,'environment':'conformance'}
        runtime=b'resources: {runtime: example_runtime}'
        with patch('resource_requests.manager_file',side_effect=lambda *_: yaml.safe_dump(value).encode()), \
             patch('resource_requests.git_file',return_value=runtime), \
             patch('resource_requests.source',side_effect=[commit,'']), \
             patch('resource_requests.subprocess.check_output',side_effect=[commit,path]), \
             patch('resource_requests.envelope') as envelope, \
             patch('resource_requests.link_discovered_resources'):
            self.assertEqual(publish(project,commit),[])
            envelope.assert_not_called()
            with self.assertRaisesRegex(ValueError,'Security exception has expired'):
                fetch_request(project,commit,path)
            value['request']['required_by']=['different.domain.test']
            with self.assertRaisesRegex(ValueError,'required_by must contain only this project DAG IDs'):
                fetch_request(project,commit,path,skip_expired=True)

    def test_duplicate_yaml_keys_rejected(self):
        with self.assertRaises(ValueError):load('contract_version: 1\ncontract_version: 2\n')

    def test_commits_excluded_dependency_image_and_exception_bindings_included(self):
        value=sample('runtime')
        first=bindings('runtime',value,lambda _:b'package==1')
        second=bindings('runtime',value,lambda _:b'package==2')
        self.assertNotEqual(fingerprint('runtime',value,first),fingerprint('runtime',value,second))
        changed=copy.deepcopy(value);changed['runtime']['image']='sha256:'+'2'*64
        self.assertNotEqual(fingerprint('runtime',value,first),fingerprint('runtime',changed,first))
        exception=sample('security_exception')
        a=bindings('security_exception',exception,None,{'example_runtime':{'image':'sha256:'+'1'*64}})
        b=bindings('security_exception',exception,None,{'example_runtime':{'image':'sha256:'+'2'*64}})
        self.assertNotEqual(fingerprint('security_exception',exception,a),fingerprint('security_exception',exception,b))

    def test_latest_authorized_reject_revokes_for_every_type(self):
        for kind in ['connection','runtime','resource','access','security_exception']:
            item={'request_sha256':fingerprint(kind,sample(kind))}
            def comment(command,id,item=item):return {'id':id,'user':{'login':'PedroMglo','type':'User'},
                'body':'/'+command+' '+item['request_sha256'],'created_at':'2026-12-13T00:00:00Z','updated_at':'2026-12-13T00:00:00Z'}
            records=[comment('approve',1),comment('reject',2)]
            self.assertEqual(decision_comment({},item,records,lambda _: 'admin')['decision'],'reject')
            records.append(comment('approve',3))
            self.assertEqual(decision_comment({},item,records,lambda _: 'admin')['decision'],'approve')
            records[-1]['user']['login']='attacker'
            self.assertEqual(decision_comment({},item,records,lambda _: 'admin')['decision'],'reject')

    def test_pending_revoked_drift_and_expiry_block_all_types(self):
        now=datetime(2026,12,13,tzinfo=UTC)
        requests=[{'kind':kind,'id':kind,'request_sha256':'a'*64,'required_by':['example.domain.test']}
                  for kind in ['connection','runtime','resource','access','security_exception']]
        project={'id':'example','resource_requirements':requests}
        states={'projects':{'example':{'enabled':True}},'resources':{'example:'+r['kind']+':'+r['id']:{'project_id':'example','status':'VERIFIED','request_sha256':'a'*64} for r in requests}}
        self.assertEqual(pending_resources('example.domain.test',project,states,now),[])
        for status in ['PENDING_APPROVAL','PENDING_PROVISIONING','REJECTED','DRIFT','REVOKED']:
            changed=copy.deepcopy(states)
            for record in changed['resources'].values():record['status']=status
            self.assertEqual(len(pending_resources('example.domain.test',project,changed,now)),5)
        for record in states['resources'].values():record['expires_at']=(now-timedelta(seconds=1)).isoformat()
        dag=SimpleNamespace(dag_id='example.domain.test',tags=[],tasks=[SimpleNamespace(pool='default')])
        pending=apply_gate(dag,project,states)
        self.assertEqual(len(pending),5)
        self.assertEqual(set(dag.tags),{'connections:pending','runtimes:pending','resources:pending','access:pending','security:pending'})
        self.assertEqual(dag.tasks[0].pool,'example_resources_pending')

    def test_connection_migration_preserves_hash_and_rejects_conflicting_alias(self):
        with tempfile.TemporaryDirectory() as temp:
            root=Path(temp)/'airflow';legacy=root/'connections';modern=root/'contracts/connections'
            legacy.mkdir(parents=True);modern.mkdir(parents=True)
            value=sample('connection');name='example_postgres_raw.yml'
            (legacy/name).write_text(yaml.safe_dump(value));shutil.copy2(legacy/name,modern/name)
            result=discover(temp,'example');self.assertEqual(len(result),1)
            self.assertEqual(result[0]['request_sha256'],fingerprint('connection',value))
            value['connection']['host']='changed';(legacy/name).write_text(yaml.safe_dump(value))
            with self.assertRaises(ValueError):discover(temp,'example')


if __name__=='__main__':unittest.main()
