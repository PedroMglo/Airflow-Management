"""Generic administrative source-boundary tests; no consumer repository needed."""
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from scripts import deployments

ROOT=Path(__file__).resolve().parents[1]


def manifest(project,repository):
    return {'contract_version':1,'project_id':project,'repository':repository,
            'branch':'airflow','commit_sha':'a'*40,'bundle_path':'airflow',
            'environment':'conformance','enabled':True}


class DeploymentIdentityTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root=Path(self.temp.name)
        (self.root/'policies').mkdir()
        (self.root/'contracts/v1').mkdir(parents=True)
        (self.root/'contracts/v1/deployment.schema.json').write_bytes(
            (ROOT/'contracts/v1/deployment.schema.json').read_bytes())
        (self.root/'projects').mkdir()
        self.policy=self.root/'policies/project-bindings.json'
        self.policy.write_text(json.dumps({'schema':1,'projects':{
            'alpha':{'repository_slug':'example/source-alpha','git_conn_id':'alpha_git'},
            'beta':{'repository_slug':'example/source-beta','git_conn_id':'beta_git'}}}))
        patcher=patch.object(deployments,'ROOT',self.root)
        patcher.start()
        self.addCleanup(patcher.stop)

    def write(self,project,value):
        (self.root/'projects'/f'{project}.json').write_text(json.dumps(value))

    def test_independent_registered_consumers(self):
        self.write('alpha',manifest('alpha','example/source-alpha'))
        self.write('beta',manifest('beta','example/source-beta'))
        values=[deployments.project_binding(m) for m in deployments.load_manifests()]
        self.assertEqual([(v['id'],v['git_conn_id'],v['repository_slug']) for v in values],
                         [('alpha','alpha_git','example/source-alpha'),
                          ('beta','beta_git','example/source-beta')])

    def test_manifest_cannot_select_another_registered_repository(self):
        self.write('alpha',manifest('alpha','example/source-beta'))
        with self.assertRaisesRegex(ValueError,'authorized project source'):
            deployments.get_project('alpha')

    def test_unregistered_project_and_missing_binding_fail_closed(self):
        with self.assertRaisesRegex(ValueError,'central ownership'):
            deployments.project_binding(manifest('gamma','example/source-gamma'))
        self.policy.write_text(json.dumps({'schema':1,'projects':{'alpha':{}}}))
        with self.assertRaisesRegex(ValueError,'authorized project source'):
            deployments.project_binding(manifest('alpha','example/source-alpha'))

    def test_duplicate_json_keys_are_rejected_before_schema_validation(self):
        value=json.dumps(manifest('alpha','example/source-alpha'))
        value=value[:-1]+', "repository": "example/source-beta"}'
        (self.root/'projects/alpha.json').write_text(value)
        with self.assertRaisesRegex(ValueError,'Duplicate JSON key'):
            deployments.load_manifests()

    def test_duplicate_authoritative_binding_is_rejected(self):
        self.policy.write_text('{"schema":1,"projects":{"alpha":{},"alpha":{}}}')
        with self.assertRaisesRegex(ValueError,'Duplicate JSON key'):
            deployments.project_binding(manifest('alpha','example/source-alpha'))

    def test_non_json_constants_and_symlink_are_rejected(self):
        path=self.root/'projects/alpha.json'
        path.write_text('{"contract_version":NaN}')
        with self.assertRaisesRegex(ValueError,'Non-standard JSON constant'):
            deployments.load_manifests()
        path.unlink()
        target=self.root/'outside.json'
        target.write_text(json.dumps(manifest('alpha','example/source-alpha')))
        path.symlink_to(target)
        with self.assertRaisesRegex(ValueError,'regular administrative JSON'):
            deployments.load_manifests()


if __name__=='__main__':unittest.main()
