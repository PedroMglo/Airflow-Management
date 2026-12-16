"""Environment identities are administrative; portable code cannot grant access."""
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(ROOT/'scripts')]
from approval_registry import record_path
from authorization_batch import batch_scope, marker
from platform_environment import environment, runtime_uid, scoped_policy, state_root

from validation.connections import public_connection
from validation.governance import bindings, fingerprint


class EnvironmentGovernanceTests(unittest.TestCase):
    def test_runtime_uid_accepts_only_non_root_linux_uid(self):
        with patch.dict('os.environ', {}, clear=True):
            self.assertEqual(runtime_uid(), 1000)
        with patch.dict('os.environ', {'AIRFLOW_RUNTIME_UID': '999'}):
            self.assertEqual(runtime_uid(), 999)
        for invalid in ('0', '-1', '999:0', '4294967295', ''):
            with (
                self.subTest(value=invalid),
                patch.dict('os.environ', {'AIRFLOW_RUNTIME_UID': invalid}),
                self.assertRaises(ValueError),
            ):
                runtime_uid()

    def test_scoped_record_and_batch_identity(self):
        item={'project_id':'synthetic','kind':'connection','id':'synthetic_sql','request_sha256':'a'*64}
        legacy=record_path(item)
        self.assertNotIn('/dev/',legacy)
        dev=record_path(item|{'environment':'development'})
        prd=record_path(item|{'environment':'production'})
        self.assertNotEqual(dev,prd)
        self.assertIn('/dev/',dev);self.assertIn('/prd/',prd)
        self.assertEqual(batch_scope(marker('synthetic','development')),('development','synthetic'))
        self.assertEqual(batch_scope(marker('synthetic','production')),('production','synthetic'))
        self.assertEqual(batch_scope(marker('synthetic')),('conformance','synthetic'))

    def test_unknown_environment_never_falls_back(self):
        with self.assertRaises(ValueError):environment('typo-production')
        self.assertNotEqual(state_root('dev'),state_root('prd'))
        self.assertEqual(environment('production')['id'],'prd')

    def test_no_production_inheritance(self):
        policy={'credential_refs':{'dev_secret':{}},'project_profiles':{'one':'dev-only'},'volumes':{'private':{}},'network_destinations':{'dev':{}},'providers':{'postgres':{}}}
        effective=scoped_policy(policy,'prd')
        for field in ['credential_refs','project_profiles','volumes','network_destinations']:self.assertEqual(effective[field],{})
        self.assertEqual(effective['providers'],policy['providers'])
        self.assertEqual(scoped_policy(policy,'dev'),policy)
        policy['environment_overrides']={'prd':{'administrators':['attacker']}}
        with self.assertRaises(ValueError):scoped_policy(policy,'prd')

    def test_portable_connection_has_distinct_effective_hashes_without_secrets(self):
        value={'connection':{'conn_id':'synthetic_sql','conn_type':'postgres','host':'postgres','port':5432,'schema':None,'login':None,'password':None,'extra':{'sslmode':'verify-full'}},'credentials':{'secret_ref':'synthetic_sql'},'request':{'project_id':'synthetic'}}
        def policy(env):return {'credential_refs':{'synthetic_sql':{'project_id':'synthetic','conn_id':'synthetic_sql','schema':'synthetic_'+env,'login':'synthetic_'+env+'_writer'}}}
        dev=bindings('connection',value,None,administrative=policy('dev'))
        prd=bindings('connection',value,None,administrative=policy('prd'))
        self.assertNotEqual(fingerprint('connection',value,dev),fingerprint('connection',value,prd))
        self.assertIsNone(dev['connection']['password'])
        self.assertEqual(public_connection(value,policy('dev'))['schema'],'synthetic_dev')
        self.assertIsNone(public_connection(value,{'credential_refs':{}})['schema'])
        unrelated=policy('dev');unrelated['credential_refs']['synthetic_sql']['project_id']='other'
        self.assertIsNone(public_connection(value,unrelated)['schema'])

    def test_literal_connection_hash_is_unchanged(self):
        from validation.connections import request_hash
        value={'connection':{'conn_id':'synthetic_sql','host':'postgres','schema':'literal','login':'role'},'credentials':{'secret_ref':'synthetic_sql'},'request':{'project_id':'synthetic'}}
        policy={'credential_refs':{'synthetic_sql':{'project_id':'synthetic','conn_id':'synthetic_sql','schema':'another','login':'another'}}}
        self.assertEqual(bindings('connection',value,None,administrative=policy),{})
        self.assertEqual(fingerprint('connection',value,{}),request_hash(value))
        self.assertEqual(public_connection(value,policy)['schema'],'literal')

    def test_same_commit_portable_project_cannot_self_register_environment(self):
        import deployments
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp);(root/'policies').mkdir()
            registry={'schema':1,'projects':{'synthetic':{'repository_slug':'team/synthetic','deployment_environments':['development'],'environments':{'prd':{'runtime_id':'a'}}}}}
            (root/'policies/project-bindings.json').write_text(json.dumps(registry))
            manifest={'project_id':'synthetic','repository':'team/synthetic','branch':'main','commit_sha':'a'*40,'bundle_path':'airflow','enabled':True,'environment':'production'}
            with patch.object(deployments,'ROOT',root):
                with self.assertRaisesRegex(ValueError,'environment registration'):deployments.project_binding(manifest)
                registry['projects']['synthetic']['deployment_environments'].append('production')
                registry['projects']['synthetic']['environments']['prd']['repository_slug']='attacker/redirect'
                (root/'policies/project-bindings.json').write_text(json.dumps(registry))
                with self.assertRaisesRegex(ValueError,'redirect'):deployments.project_binding(manifest)


if __name__=='__main__':unittest.main()

class WorkerScopeTests(unittest.TestCase):
    def test_native_groups_cannot_share_secret_backend_or_queue(self):
        from platform_environment import worker_backend
        from workload import groups
        profiles={p:{'service':'worker-'+p,'queue':p,'scope':'project','trusted_projects':[p]} for p in ('alpha','beta')}
        policy={'project_profiles':{'alpha':'alpha','beta':'beta'},'execution_profiles':profiles}
        projects=[{'id':p,'enabled':True} for p in ('alpha','beta')]
        self.assertEqual(set(groups(projects,policy)),{'worker-alpha','worker-beta'})
        self.assertNotEqual(worker_backend('alpha',policy),worker_backend('beta',policy))
        profiles['beta']['queue']='alpha'
        with self.assertRaisesRegex(ValueError,'queue'):groups(projects,policy)
        profiles['beta']['queue']='beta';profiles['beta']['trusted_projects'].append('alpha')
        with self.assertRaisesRegex(ValueError,'exactly one'):groups(projects,policy)
