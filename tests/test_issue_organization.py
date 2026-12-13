"""Issue administration must remain automatic and independent of authorization."""
import json
import sys
import unittest
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]
sys.path.insert(0,str(ROOT/'scripts'))
from organize_issues import (
    PARENT_MARKER,
    classify,
    classify_pr,
    parent_state,
    project_label,
    status_for,
)
from resource_requests import body

CONFIG=json.loads((ROOT/'policies/issue-organization.json').read_text())


def issue(**values):
    return {'user':{'login':'github-actions[bot]'},'number':99,'body':'Trabalho novo','labels':[],'state':'open',**values}


class IssueOrganizationTests(unittest.TestCase):
    def test_authorization_pull_requests_route_to_same_consumer_and_category(self):
        marker='<!-- resource-authorization example:connection:example_raw:'+('a'*64)+':approve -->'
        value=classify_pr({'user':{'login':'github-actions[bot]'},'body':marker},CONFIG)
        self.assertEqual(value['project_id'],'example')
        self.assertEqual(value['category'],'connections')
        self.assertEqual(status_for({'state':'open'},value,[]),'Awaiting approval')
        self.assertEqual(status_for({'state':'closed'},value,[]),'Done')
        self.assertEqual(classify_pr({'body':'Novo PR de código'},CONFIG)['lane'],'engineering')

    def test_future_platform_work_is_classified_without_registration(self):
        self.assertEqual(classify(issue(),CONFIG,{}),{'lane':'engineering','area':'General'})

    def test_consumer_request_routes_before_onboarding_without_granting_resources(self):
        item={'display_version':4,'kind':'access','id':'example_state','project_id':'new-project',
              'request':{'request':{'project_id':'new-project'},'access':{}},'request_sha256':'a'*64}
        value=classify(issue(body=body(item)),CONFIG,{})
        self.assertEqual((value['lane'],value['project_id'],value['category']),('operations','new-project','access'))
        self.assertEqual(status_for(issue(),value,[]),'Awaiting approval')
        for labels,wanted in [(['pending_credentials'],'Awaiting credentials'),(['revoked'],'Revoked'),
                              (['verified'],'Provisioning'),(['verified','expired'],'Blocked'),(['invalid'],'Blocked')]:
            source=issue(body=body(item),labels=[{'name':'resource-state:'+label} for label in labels])
            self.assertEqual(status_for(source,classify(source,CONFIG,{}),[]),wanted)
        item['request']['request']['project_id']='other-project'
        with self.assertRaises(ValueError):classify(issue(body=body(item)),CONFIG,{})

    def test_general_consumer_operation_is_not_an_approval_request(self):
        value=classify(issue(labels=[{'name':'project:casa-inteligente'}]),CONFIG,{'casa-inteligente':{}})
        self.assertEqual(value['lane'],'operations')
        self.assertEqual(status_for(issue(),value,[]),'Todo')
        self.assertEqual(status_for(issue(),value,[1]),'Blocked')
        self.assertEqual(status_for(issue(state='closed'),value,[1]),'Done')

    def test_managed_parent_and_complete_child_lifecycle(self):
        marker=PARENT_MARKER+json.dumps({'project_id':'example'})+' -->'
        self.assertTrue(classify(issue(body=marker),CONFIG,{})['parent'])
        self.assertEqual(parent_state([]),'open')
        self.assertEqual(parent_state([issue(state='closed')]),'closed')
        self.assertEqual(parent_state([issue(state='closed'),issue()]),'open')

    def test_label_truncation_remains_deterministic_and_distinct(self):
        self.assertLessEqual(len(project_label('a'*70)),50)
        self.assertEqual(project_label('a'*70),project_label('a'*70))
        self.assertNotEqual(project_label('a'*70),project_label('a'*69+'b'))

    def test_reserved_markers_do_not_assign_external_authors_to_operations(self):
        value=issue(user={"login":"visitor"},body=PARENT_MARKER+"not metadata")
        self.assertEqual(classify(value,CONFIG,{})["lane"],"engineering")
        marker="<!-- resource-authorization dev/example:access:example_state:"+("b"*64)+":approve -->"
        self.assertEqual(classify_pr(value|{"body":marker},CONFIG)["lane"],"engineering")
        self.assertEqual(classify_pr(issue(body=marker),CONFIG)["environment"],"development")

    def test_automation_cannot_fall_back_to_keyring_or_ordinary_token(self):
        import os
        from unittest.mock import patch

        import github_projects
        import resource_requests
        with patch.dict(os.environ,{"GITHUB_ACTIONS":"true"},clear=True),patch("resource_requests.subprocess.run") as cli:
            with self.assertRaises(RuntimeError):
                resource_requests.gh("GET","user")
            os.environ["GH_TOKEN"]="fixture"
            with self.assertRaises(RuntimeError):
                github_projects.graphql("query{viewer{login}}")
            cli.assert_not_called()
        for name in ("resource-requests","issue-organization"):
            workflow=(ROOT/".github/workflows"/(name+".yml")).read_text()
            self.assertNotIn("airflow-production",workflow)
            self.assertNotIn("unset GH_TOKEN",workflow)
