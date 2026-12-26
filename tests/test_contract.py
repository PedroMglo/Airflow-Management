"""Adversarial administrative-boundary checks, not a sandbox claim."""
import shutil
import tempfile
import unittest
from pathlib import Path

import yaml

from validation.project import check_project

ROOT=Path(__file__).resolve().parents[1]


class ContractTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory(prefix='platform-contract-')
        self.path=Path(self.temp.name)
        # Contract validation must not require a live or retired consumer.
        shutil.copytree(ROOT/'templates/project/airflow',self.path/'airflow')
        self.approval={
            'id':'contract-fixture','repository_slug':'fixture/contract-fixture',
            'environment':'conformance','components':['airflow','dlt','dbt','openlineage'],
            'runtime_id':'fixture-py312-v1','allowed_connections':['contract_fixture_test_raw','contract_fixture_test_dbt'],
            'allowed_pools':['fixture_dlt','fixture_tasks'],'max_state_mib':512,
            'max_artifact_retention_days':30,
        }
        manifest=yaml.safe_load((self.path/'airflow/project.yml').read_text())
        manifest.update(project_id=self.approval['id'],environment=self.approval['environment'],components=self.approval['components'])
        manifest['ownership']={'owner':'fixture','repository':self.approval['repository_slug']}
        manifest['resources'].update(runtime=self.approval['runtime_id'],connections=self.approval['allowed_connections'],pools=self.approval['allowed_pools'])
        (self.path/'airflow/project.yml').write_text(yaml.safe_dump(manifest))
        folder=self.path/'airflow/contracts/connections';folder.mkdir(parents=True,exist_ok=True)
        for conn_id in self.approval['allowed_connections']:
            value={'contract_version':1,'connection':{'conn_id':conn_id,'conn_type':'postgres','description':'Synthetic unit-test metadata fixture','host':'postgres','port':5432,'schema':'fixture','login':None,'password':None,'extra':{'sslmode':'verify-full'}},'credentials':{'secret_ref':None},'request':{'project_id':self.approval['id'],'required_by':[self.approval['id']+'.domain.fixture'],'justification':'Teste sintético da fronteira administrativa do contrato'}}
            (folder/(conn_id+'.yml')).write_text(yaml.safe_dump(value))

        import hashlib
        self.approval['requirements_lock_sha256']=hashlib.sha256((self.path/'airflow/requirements.lock').read_bytes()).hexdigest()
    def tearDown(self):
        if hasattr(self,'temp'):self.temp.cleanup()
    def statuses(self):return check_project(self.path,self.approval)
    def manifest(self,change):
        file=self.path/'airflow/project.yml'
        value=yaml.safe_load(file.read_text());change(value);file.write_text(yaml.safe_dump(value))
    def assert_rejected(self,rule):
        self.assertTrue(any(x['status']=='FAIL' and x['requirement']==rule for x in self.statuses()))
    def test_reference_contract_is_accepted(self):
        self.assertEqual([x for x in self.statuses() if x['status']=='FAIL'],[])
    def test_structure_is_blocking(self):
        shutil.rmtree(self.path/'airflow/dlt/pipelines');self.assert_rejected('STRUCT-02')
    def test_manifest_cannot_embed_schedule_or_grants(self):
        for key in ['schedule','grants']:
            with self.subTest(key=key):
                self.manifest(lambda m,key=key:m.update({key:'unauthorized'}));self.assert_rejected('CONTRACT-01')
                self.manifest(lambda m,key=key:m.pop(key))
    def test_connection_cannot_be_self_granted(self):
        self.manifest(lambda m:m['resources']['connections'].append('airflow_metadata'))
        self.assert_rejected('AUTH-01')
    def test_pool_cannot_be_self_granted(self):
        self.manifest(lambda m:m['resources']['pools'].append('default_pool'))
        self.assert_rejected('AUTH-01')
    def test_runtime_cannot_be_self_selected(self):
        self.manifest(lambda m:m['resources'].update(runtime='privileged-runtime'))
        self.assert_rejected('AUTH-01')
    def test_dependency_changes_require_a_new_authorization(self):
        with (self.path/'airflow/requirements.lock').open('a') as f:f.write('\nnonexistent-library==99.0\n')
        self.assert_rejected('DEPS-01')
    def test_invalid_dag_is_rejected(self):
        (self.path/'airflow/dags/ingestion/invalid.py').write_text('def broken(:\n')
        self.assert_rejected('DAG-01')
    def test_internal_airflow_orm_is_rejected(self):
        (self.path/'airflow/dags/ingestion/forbidden.py').write_text('from airflow.models import DagRun\n')
        self.assert_rejected('DAG-01')
    def test_secrets_file_is_rejected(self):
        (self.path/'airflow/dlt/.dlt/secrets.toml').write_text('# synthetic forbidden fixture\n')
        self.assert_rejected('SEC-01')
    def test_unrelated_components_are_optional(self):
        self.manifest(lambda m:m.update(components=['airflow']))
        shutil.rmtree(self.path/'airflow/dlt');shutil.rmtree(self.path/'airflow/dbt')
        self.assertFalse(any(x['requirement']=='STRUCT-02' and x['status']=='FAIL' for x in self.statuses()))


if __name__=='__main__':unittest.main()
