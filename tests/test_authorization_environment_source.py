"""Read-only source identity is selected only after bounded immutable approval data."""
import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(ROOT/'scripts')]
import resource_workflow as workflow
from approval_registry import record_path


class AuthorizationSourceTests(unittest.TestCase):
    def test_namespace_regular_mode_size_and_scope_before_source_key(self):
        value={'project_id':'synthetic','environment':'production','kind':'connection','id':'synthetic_sql','request_sha256':'a'*64}
        path=record_path(value)
        variants=[
            ([path],['100644 blob oid 200\t'+path],[value],True),
            ([path],['120000 blob oid 200\t'+path],[value],False),
            ([path],['100755 blob oid 200\t'+path],[value],False),
            ([path],['100644 blob oid 32769\t'+path],[value],False),
            ([path],[''],[value],False),
            (['scripts/run.py'],[],[],False),
        ]
        for paths,rows,values,valid in variants:
            with self.subTest(paths=paths,rows=rows):
                responses=['\n'.join(paths)]
                for row,item in zip(rows,values):responses.extend([row,json.dumps(item)])
                with patch.object(workflow.subprocess,'check_output',side_effect=responses),patch.object(workflow,'source_config',return_value={'environment':'production'}) as source:
                    if valid:
                        self.assertEqual(workflow.authorization_source('b'*40,'c'*40),{'environment':'production'})
                        source.assert_called_once_with('synthetic','production')
                    else:
                        with self.assertRaises((ValueError,TypeError)):workflow.authorization_source('b'*40,'c'*40)
                        source.assert_not_called()

    def test_mixed_environments_never_reach_source(self):
        one={'project_id':'synthetic','environment':'production','kind':'connection','id':'synthetic_sql','request_sha256':'a'*64}
        two=one|{'environment':'development'}
        paths=[record_path(one),record_path(two)]
        responses=['\n'.join(paths)]
        for path,item in zip(paths,[one,two]):responses.extend(['100644 blob oid 100\t'+path,json.dumps(item)])
        with patch.object(workflow.subprocess,'check_output',side_effect=responses),patch.object(workflow,'source_config') as source:
            with self.assertRaisesRegex(ValueError,'one project and environment'):workflow.authorization_source('b'*40,'c'*40)
            source.assert_not_called()

    def test_periodic_discovery_includes_both_environment_namespaces(self):
        with patch.object(workflow,'load_manifests',side_effect=lambda target_environment:[{'project_id':'synthetic','environment':{'dev':'development','prd':'production'}[target_environment],'enabled':True}]),patch.object(workflow,'source_config',side_effect=lambda p,e:{'id':p,'environment':e}):
            self.assertEqual([v['environment'] for v in workflow.plan()['include']],['development','production'])


if __name__=='__main__':unittest.main()


class ScopedApprovalPathRegression(unittest.TestCase):
    def test_environment_is_part_of_authorization_path_and_request_identity(self):
        from approval_registry import proposal, record_path

        from validation.approval import validate_record
        for env in ['development','production','conformance']:
            item={'project_id':'example','kind':'access','id':'example_artifacts','request_sha256':'a'*64,
                  'repository':'owner/example','branch':'main' if env=='production' else 'air-dev',
                  'commit':'b'*40,'path':'airflow/contracts/access/example_artifacts.yml','environment':env}
            value=proposal(item,126,env)
            with patch('validation.approval.project',return_value={'environment':env}):
                self.assertEqual(validate_record(value,record_path(value),item),[])
                other='production' if env!='production' else 'development'
                self.assertTrue(validate_record(value,record_path(value|{'environment':other}),item))
                self.assertTrue(validate_record(value,record_path(value),item|{'environment':other}))
