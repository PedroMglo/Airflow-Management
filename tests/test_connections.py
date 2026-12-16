"""Approval/content boundaries and scheduler routing, independent of production secrets."""
import copy
import sys
import unittest
from http.client import RemoteDisconnected
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from urllib.error import HTTPError

import yaml

ROOT=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(ROOT),str(ROOT/'scripts'),str(ROOT/'infrastructure/airflow')]
from connection_gate import apply_gate, pending_connections
from resource_requests import (
    approved_comment,
    body,
    decode_issue,
    envelope,
    find_issue,
    find_pending_issue,
    gh,
)

from validation.connections import request_hash, validate_request


class GitHubApprovalTransportTests(unittest.TestCase):
    @patch.dict('resource_requests._conditional_admin_responses', clear=True)
    @patch('resource_requests.urlopen')
    def test_conditional_branch_read_revalidates_and_observes_changed_protection(self, urlopen):
        endpoint = 'repos/team/repo/branches/main'
        original = BytesIO(b'{"protected": true}')
        original.headers = {'ETag': '"original"'}
        changed = BytesIO(b'{"protected": false}')
        changed.headers = {'ETag': '"changed"'}
        urlopen.side_effect = [original, HTTPError('', 304, 'Not Modified', {}, None), changed]

        first = gh('GET', endpoint, token='fixture')
        first['protected'] = False
        self.assertTrue(gh('GET', endpoint, token='fixture')['protected'])
        self.assertFalse(gh('GET', endpoint, token='fixture')['protected'])
        requests = [call.args[0] for call in urlopen.call_args_list]
        self.assertEqual([request.get_header('If-none-match') for request in requests],
                         [None, '"original"', '"original"'])

    @patch.dict('resource_requests._conditional_admin_responses', clear=True)
    @patch('resource_requests.urlopen')
    def test_conditional_permission_read_never_reuses_denied_or_other_credentials(self, urlopen):
        endpoint = 'repos/team/repo/collaborators/owner/permission'
        original = BytesIO(b'{"permission": "admin"}')
        original.headers = {'ETag': '"admin"'}
        other = BytesIO(b'{"permission": "read"}')
        other.headers = {'ETag': '"reader"'}
        urlopen.side_effect = [original, HTTPError('', 403, 'Forbidden', {}, None), other]

        self.assertEqual(gh('GET', endpoint, token='admin')['permission'], 'admin')
        with self.assertRaises(HTTPError):
            gh('GET', endpoint, token='admin')
        self.assertEqual(gh('GET', endpoint, token='reader')['permission'], 'read')
        requests = [call.args[0] for call in urlopen.call_args_list]
        self.assertEqual([request.get_header('If-none-match') for request in requests],
                         [None, '"admin"', None])

    @patch('resource_requests.time.sleep')
    @patch('resource_requests.urlopen')
    def test_disconnect_retries_the_same_approval_read(self, urlopen, sleep):
        urlopen.side_effect = [RemoteDisconnected(), BytesIO(b'[{"number":42}]')]
        self.assertEqual(gh('GET', 'repos/team/repo/commits/abc/pulls', token='fixture'), [{'number': 42}])
        first, second = [call.args[0] for call in urlopen.call_args_list]
        self.assertIs(first, second)
        sleep.assert_called_once_with(1)

    @patch('resource_requests.time.sleep')
    @patch('resource_requests.urlopen')
    def test_failed_approval_read_stays_failed_and_mutation_is_not_retried(self, urlopen, sleep):
        for method, error, attempts in (
            ('GET', RemoteDisconnected(), 3),
            ('POST', RemoteDisconnected(), 1),
            ('GET', HTTPError('', 403, 'Forbidden', None, None), 1),
        ):
            with self.subTest(method=method, error=type(error)):
                urlopen.reset_mock()
                sleep.reset_mock()
                urlopen.side_effect = error
                with self.assertRaises(type(error)):
                    gh(method, 'repos/team/repo/issues', token='fixture')
                self.assertEqual(urlopen.call_count, attempts)
                self.assertEqual(sleep.call_count, attempts - 1)

    @patch('resource_requests.urlopen')
    def test_rate_limit_failure_includes_only_numeric_rate_headers(self, urlopen):
        urlopen.side_effect = HTTPError('', 403, 'Forbidden', {
            'x-ratelimit-remaining': '0', 'x-ratelimit-reset': '1767225600',
            'retry-after': 'unsafe value', 'set-cookie': 'private fixture',
        }, None)
        with self.assertRaises(HTTPError) as failed:
            gh('GET', 'repos/team/repo/issues', token='fixture')
        self.assertEqual(failed.exception.__notes__, [
            'GitHub API response headers: x-ratelimit-remaining=0, x-ratelimit-reset=1767225600',
        ])


def request():
    return {'contract_version':1,'connection':{'conn_id':'example_postgres_raw','conn_type':'postgres',
        'description':'Synthetic contract fixture','host':'postgres','port':5432,'schema':'fixture',
        'login':'fixture','password':None,'extra':{'sslmode':'verify-full','connect_timeout':2}},
        'credentials':{'secret_ref':None},'request':{'project_id':'example',
        'required_by':['example.energy.test'],'justification':'Validação sintética do contrato, sem dados reais'}}


class ConnectionContractTests(unittest.TestCase):
    @patch('approval_registry.approved_decision',return_value=None)
    @patch('resource_requests.pages')
    def test_pending_issue_reuse_only_for_same_technical_scope(self, pages, approved):
        project={'id':'example','repository_slug':'owner/example','branch':'airflow'}
        old=envelope(project,'a'*40,'airflow/contracts/connections/example_postgres_raw.yml',request())
        issue={'user':{'login':'github-actions[bot]','type':'Bot'},'number':42,'state':'open','body':body(old)}
        changed=request();changed['request']['justification']='Justificação administrativa revista em português'
        localized=envelope(project,'b'*40,'airflow/contracts/connections/example_postgres_raw.yml',changed)
        pages.return_value=iter([issue])
        self.assertEqual(find_pending_issue(localized),issue)
        changed['connection']['host']='other'
        different=envelope(project,'b'*40,'airflow/contracts/connections/example_postgres_raw.yml',changed)
        pages.return_value=iter([issue])
        self.assertIsNone(find_pending_issue(different))
        approved.return_value={'decision':'approve'}
        pages.return_value=iter([issue])
        self.assertIsNone(find_pending_issue(localized))

    def test_rejection_never_echoes_a_credential_in_public_ci_logs(self):
        value=request();value['connection']['password']='synthetic-value-that-must-not-be-echoed'
        errors=validate_request(value,'example_postgres_raw.yml','example')
        self.assertTrue(errors)
        self.assertNotIn(value['connection']['password'],str(errors))

    def test_valid_and_all_fields_required(self):
        value=request()
        self.assertEqual(validate_request(value,'example_postgres_raw.yml','example'),[])
        for section in ['connection','credentials','request']:
            for key in value[section]:
                changed=copy.deepcopy(value);del changed[section][key]
                self.assertTrue(validate_request(changed,'example_postgres_raw.yml','example'),(section,key))

    def test_unknowns_password_and_insecure_extras_rejected(self):
        for key,value in [('password','synthetic-password'),('extra',{'sslmode':'disable'}),
                          ('extra',{'sslmode':'verify-full','options':'-c role=postgres'}),
                          ('extra',{'sslmode':'verify-full','password':'synthetic'})]:
            changed=request();changed['connection'][key]=value
            self.assertTrue(validate_request(changed,'example_postgres_raw.yml','example'))
        for section in ['connection','credentials','request']:
            changed=request();changed[section]['grants']=[]
            self.assertTrue(validate_request(changed,'example_postgres_raw.yml','example'))

    def test_provider_filename_namespace_and_dag_scope(self):
        for section,key,value in [('connection','conn_type','unreviewed'),('request','project_id','other'),
                                  ('request','required_by',['other.energy.test'])]:
            changed=request();changed[section][key]=value
            self.assertTrue(validate_request(changed,'example_postgres_raw.yml','example'))
        self.assertTrue(validate_request(request(),'wrong.yml','example'))

    def test_canonical_hash_changes_only_with_content(self):
        value=request()
        self.assertEqual(request_hash(value),request_hash(yaml.safe_load(yaml.safe_dump(value))))
        value['connection']['host']='other'
        self.assertNotEqual(request_hash(value),request_hash(request()))

    def comment(self, item, login='PedroMglo', kind='User', edited=False, digest=None):
        return {'body':'/approve '+(digest or item['request_sha256']), 'user':{'login':login,'type':kind},
                'id':10,'created_at':'2026-12-13T00:00:00Z',
                'updated_at':'2026-12-13T00:01:00Z' if edited else '2026-12-13T00:00:00Z'}

    def test_approval_requires_allowlist_live_admin_human_unedited_hash(self):
        item={'request_sha256':request_hash(request())}
        good=self.comment(item)
        self.assertIsNotNone(approved_comment({},item,[good],lambda _: 'admin'))
        for comment,permission in [(self.comment(item,login='attacker'),'admin'),
            (self.comment(item,kind='Bot'),'admin'),(self.comment(item,edited=True),'admin'),
            (self.comment(item,digest='0'*64),'admin'),(good,'write')]:
            self.assertIsNone(approved_comment({},item,[comment],lambda _, permission=permission: permission))

    def test_changed_request_invalidates_old_approval(self):
        old={'request_sha256':request_hash(request())}
        value=request();value['connection']['host']='changed'
        self.assertIsNone(approved_comment({}, {'request_sha256':request_hash(value)},
                         [self.comment(old)],lambda _: 'admin'))

    @patch('resource_requests.pages')
    def test_duplicate_reuses_issue_even_after_close(self, pages):
        project={'id':'example','repository_slug':'owner/example','branch':'airflow'}
        item=envelope(project,'a'*40,'airflow/connections/example_postgres_raw.yml',request())
        issue={'user':{'login':'github-actions[bot]','type':'Bot'},'number':42,'state':'closed','body':body(item)}
        pages.return_value=iter([issue])
        changed_commit=item|{'commit':'b'*40}
        self.assertEqual(find_issue(changed_commit),issue)
        pages.return_value=iter([issue|{'body':issue['body']+'tampered'}])
        with self.assertRaises(ValueError):find_issue(item)

    @patch('resource_requests.fetch_request')
    @patch('resource_requests.project')
    def test_issue_edit_and_source_edit_rejected(self, project, fetch):
        p={'id':'example','repository_slug':'owner/example','branch':'airflow'}
        project.return_value=p
        item=envelope(p,'a'*40,'airflow/connections/example_postgres_raw.yml',request())
        issue={'body':body(item)}
        fetch.return_value=request()
        self.assertEqual(decode_issue(issue),item)
        with self.assertRaises(ValueError):decode_issue({'body':issue['body']+'changed'})
        fetch.return_value=request()|{'contract_version':2}
        with self.assertRaises(ValueError):decode_issue(issue)

    def test_pending_blocks_every_task_without_changing_pause(self):
        p={'id':'example','connection_requirements':{'example_postgres_raw':{
            'request_sha256':'a'*64,'required_by':['example.energy.test']}}}
        for state in [{},{'connections':{'example_postgres_raw':{'status':'VERIFIED','request_sha256':'b'*64,'project_id':'example'}}}]:
            dag=SimpleNamespace(dag_id='example.energy.test',tags=['project:example'],
                                tasks=[SimpleNamespace(pool='requested_pool',pool_slots=2)],is_paused=False)
            self.assertEqual(apply_gate(dag,p,state),['example_postgres_raw'])
            self.assertIn('connections:pending',dag.tags)
            self.assertEqual(dag.tasks[0].pool,'example_resources_pending')
            self.assertEqual(dag.tasks[0].pool_slots,1)
            self.assertFalse(dag.is_paused)
        state={'projects':{'example':{'enabled':True}},'connections':{'example_postgres_raw':{'status':'VERIFIED','request_sha256':'a'*64,'project_id':'example'}}}
        dag=SimpleNamespace(dag_id='example.energy.test',tags=['connections:pending'],
                            tasks=[SimpleNamespace(pool='requested_pool')])
        self.assertEqual(apply_gate(dag,p,state),[])
        self.assertNotIn('connections:pending',dag.tags)
        self.assertEqual(dag.tasks[0].pool,'requested_pool')
        self.assertEqual(pending_connections('example.other.test',p,{}),[])


if __name__=='__main__':unittest.main()
