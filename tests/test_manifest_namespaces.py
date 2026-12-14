"""Eight-field manifests are permanent and cannot redirect environments or origins."""
import json
import sys
import tempfile
import unittest
from pathlib import Path

sys.path[:0]=[str(Path(__file__).resolve().parents[1]/'scripts')]
from deployments import load_manifests


class ManifestNamespaceTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory();self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name)/'projects'
        for env in ('dev','prd'):(self.root/env).mkdir(parents=True)
        self.value={'contract_version':1,'project_id':'synthetic','repository':'team/synthetic','branch':'air-dev','commit_sha':'a'*40,'bundle_path':'airflow','environment':'development','enabled':True}

    def write(self,env,value):
        path=self.root/env/'synthetic.json';path.write_text(json.dumps(value));return path

    def test_same_id_and_commit_are_independent_across_two_environments(self):
        self.write('dev',self.value)
        self.write('prd',self.value|{'environment':'production','branch':'main'})
        for selected,branch in [('dev','air-dev'),('prd','main')]:
            values=load_manifests(self.root,target_environment=selected)
            self.assertEqual(len(values),1)
            self.assertEqual(values[0]['branch'],branch)
            self.assertEqual(len(values[0]),8)

    def test_wrong_namespace_branch_duplicate_key_and_link_are_rejected(self):
        path=self.write('prd',self.value)
        with self.assertRaises(ValueError):load_manifests(self.root,target_environment='prd')
        path.write_text(json.dumps(self.value|{'environment':'production'}))
        with self.assertRaises(ValueError):load_manifests(self.root,target_environment='prd')
        path.write_text('{"project_id":"one","project_id":"two"}')
        with self.assertRaisesRegex(ValueError,'Duplicate JSON key'):load_manifests(self.root,target_environment='prd')
        path.unlink();path.symlink_to(self.write('dev',self.value))
        with self.assertRaisesRegex(ValueError,'regular'):load_manifests(self.root,target_environment='prd')

    def test_flat_legacy_never_registers_production(self):
        self.write('',self.value|{'environment':'conformance','branch':'airflow'})
        self.assertEqual(load_manifests(self.root,target_environment='prd'),[])
        self.assertEqual(load_manifests(self.root,target_environment='dev')[0]['environment'],'conformance')
        self.write('dev',self.value)
        with self.assertRaisesRegex(ValueError,'Conflicting'):load_manifests(self.root,target_environment='dev')


if __name__=='__main__':unittest.main()
