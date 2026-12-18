"""Rolling PR safety: multi-record scope, evolving requests and no silent grants."""
import base64
import copy
import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path[:0]=[str(Path(__file__).resolve().parents[1]/'scripts')]
from authorization_batch import data_only, marker, read_records
from open_authorization_pr import batch_body, pending_requests, preserve_decisions
from proposal_publisher import APP_BOT, APP_BOT_ID, APP_SLUG, NATIVE_BOT


def record(identity='example_raw',digest='a'):
    return {'project_id':'example','kind':'connection','id':identity,'request_sha256':digest*64,'decision':'approve'}


def pr():
    return {'state':'open','user':{'login':'github-actions[bot]'},'body':marker('example'),
        'base':{'ref':'main','repo':{'full_name':'owner/manager'}},
        'head':{'ref':'resource-authorization/example/pending','repo':{'full_name':'owner/manager'}}}


def files(values):
    return [{'filename':f"policies/approvals/{v['project_id']}/{v['kind']}/{v['id']}/{v['request_sha256']}.json",'status':'added'} for v in values]


class BatchTests(unittest.TestCase):
    @patch('validation.approval.validate_record',return_value=[])
    def test_many_records_one_project_and_bot_only(self,validate):
        values=[record(),record('example_dbt','b')]
        self.assertTrue(data_only(pr(),files(values),values,'owner/manager'))
        mixed=copy.deepcopy(values);mixed[1]['project_id']='other'
        self.assertFalse(data_only(pr(),files(mixed),mixed,'owner/manager'))
        changed=pr();changed['head']['ref']='feature/arbitrary'
        self.assertFalse(data_only(changed,files(values),values,'owner/manager'))
        self.assertFalse(data_only(pr(),files(values)+[{'filename':'scripts/run.py'}],values,'owner/manager'))
        validate.return_value=['invalid']
        self.assertFalse(data_only(pr(),files(values),values,'owner/manager'))

    def test_oversized_or_executable_diff_is_never_read(self):
        for f in [[{'filename':'scripts/run.py','status':'added'}],files([record()])*201]:
            calls=[]
            with self.assertRaises(ValueError):read_records('owner/manager',f,lambda *a,calls=calls:calls.append(a))
            self.assertFalse(calls)

    def test_blob_identity_checked(self):
        value=record();f=files([value]);f[0]['sha']='f'*40
        api=lambda *args:{'size':200,'content':base64.b64encode(json.dumps(value).encode()).decode()}
        self.assertEqual(read_records('owner/manager',f,api),[value])
        f[0]['filename']=f[0]['filename'].replace('example_raw','other')
        with self.assertRaisesRegex(ValueError,'path mismatch'):read_records('owner/manager',f,api)

    def test_periodic_discovery_preserves_explicit_rejection(self):
        entries=[{'item':record(),'decision':'approve'}]
        self.assertEqual(preserve_decisions(entries,[record()|{'decision':'reject'}])[0]['decision'],'reject')
        self.assertEqual(preserve_decisions([{'item':record(digest='b'),'decision':'approve'}],
            [record()|{'decision':'reject'}])[0]['decision'],'approve')

    @patch('open_authorization_pr.approval_revisions',return_value=('a'*40,'b'*40))
    @patch('open_authorization_pr.project',return_value={'id':'example','environment':'conformance','repository_slug':'owner/source','branch':'airflow'})
    @patch('open_authorization_pr.authority',return_value={'repository':'owner/manager','administrators':['operator']})
    @patch('open_authorization_pr.pages')
    @patch('open_authorization_pr.marker_item',side_effect=lambda i:i['item'])
    @patch('open_authorization_pr.managed_issue',side_effect=lambda i:i.get('user',{}).get('login')=='github-actions[bot]')
    @patch('open_authorization_pr.decode_issue',side_effect=lambda i:i['item'])
    @patch('open_authorization_pr.request_priority',side_effect=lambda i,p,revisions:None if i['id']=='superseded' else 0)
    @patch('open_authorization_pr.approved_decision',side_effect=lambda i:{'decision':'approve'} if i['id']=='approved' else None)
    def test_current_pending_only_and_duplicates_coalesced(self,approved,current,decode,managed,read,pages,authority,project,_revisions):
        def issue(number,identity,digest='a'):
            return {'number':number,'state':'closed','body':'<!-- airflow-resource-v1 anything','user':{'login':'github-actions[bot]'},'item':record(identity,digest)|{'repository':'owner/source','branch':'airflow'}}
        pages.return_value=[issue(4,'new'),issue(5,'new'),issue(6,'approved'),issue(7,'superseded'),
                            issue(8,'forged')|{'user':{'login':'external'}}]
        self.assertEqual([e['issue'] for e in pending_requests('example')],[4])
        pages.return_value=[issue(4,'new'),issue(5,'new','b')]
        with self.assertRaisesRegex(ValueError,'Conflicting'):pending_requests('example')

    @patch('open_authorization_pr.approval_revisions',return_value=('a'*40,'b'*40))
    @patch('open_authorization_pr.project',return_value={'id':'example','environment':'conformance','repository_slug':'owner/source','branch':'airflow'})
    @patch('open_authorization_pr.authority',return_value={'repository':'owner/manager','administrators':['operator']})
    @patch('open_authorization_pr.pages')
    @patch('open_authorization_pr.marker_item',side_effect=lambda i:i['item'])
    @patch('open_authorization_pr.managed_issue',side_effect=lambda i:i.get('user',{}).get('login')=='github-actions[bot]')
    @patch('open_authorization_pr.decode_issue',side_effect=lambda i:i['item'])
    @patch('open_authorization_pr.request_priority',side_effect=lambda i,p,revisions:None if i['id']=='old_exception' else 0)
    @patch('open_authorization_pr.approved_decision',return_value=None)
    def test_historical_exception_does_not_block_current_approval_batch(self,_approved,_current,decode,_managed,_read,pages,_authority,_project,_revisions):
        old=record('old_exception')|{'kind':'security_exception'}
        current=record('new_connection','b')|{'repository':'owner/source','branch':'airflow'}
        pages.return_value=[{'number':n,'state':'closed','body':'<!-- airflow-resource-v1 anything','user':{'login':'github-actions[bot]'},'item':item}
                            for n,item in [(4,old),(5,current)]]
        self.assertEqual([e['issue'] for e in pending_requests('example')],[5])
        self.assertEqual([call.args[0]['number'] for call in decode.call_args_list],[5])

    @patch('open_authorization_pr.approval_revisions',return_value=('d'*40,'f'*40))
    @patch('open_authorization_pr.project',return_value={'id':'example','environment':'development','repository_slug':'owner/source','branch':'air-dev'})
    @patch('open_authorization_pr.authority',return_value={'repository':'owner/manager'})
    @patch('open_authorization_pr.request_at')
    @patch('open_authorization_pr.approved_decision',return_value=None)
    def test_pinned_rollout_approval_survives_candidate_changes(self,_approved,at,_authority,_project,_revisions):
        def issue(number,name,digest):
            value=record(name,digest)|{'environment':'development','repository':'owner/source','branch':'air-dev'}
            return {'number':number,'state':'open','body':'<!-- airflow-resource-v1 fixture','item':value}
        desired=issue(7,'same_resource','a')
        current=issue(8,'same_resource','b')
        addition=issue(9,'candidate_only','c')
        obsolete=issue(10,'same_resource','e')
        at.side_effect=lambda item,p,sha: item['request_sha256'][0] in ({'a'} if sha=='d'*40 else {'b','c'})
        with (patch('open_authorization_pr.pages',return_value=[current,desired,addition,obsolete]),
              patch('open_authorization_pr.managed_issue',return_value=True),
              patch('open_authorization_pr.marker_item',side_effect=lambda issue:issue['item']),
              patch('open_authorization_pr.decode_issue',side_effect=lambda issue:issue['item']),
              patch('open_authorization_pr.gh',return_value=current)):
            self.assertEqual({e['issue'] for e in pending_requests('example')},{7,9})
            self.assertEqual({e['issue'] for e in pending_requests('example',8)},{7,8,9})
            entries={e['issue']:e['decision'] for e in pending_requests('example',8,'reject')}
            self.assertEqual(entries,{7:'approve',8:'reject',9:'approve'})

    def test_summary_links_do_not_close_resource_issues_on_merge(self):
        item=record()|{'repository':'owner/consumer','branch':'airflow','commit':'b'*40,
            'path':'airflow/contracts/connections/example_raw.yml','bindings':{},
            'request':{'connection':{'password':None},'request':{'required_by':['example.monitoring.health']}}}
        body=batch_body('example',[{'issue':12,'item':item,'decision':'approve'}],'conformance')
        self.assertIn('| #12 |',body)
        self.assertNotIn('Closes #',body)
        self.assertIn('password: null',body)
        self.assertIn('example.monitoring.health',body)


if __name__=='__main__':unittest.main()

class PublishBatchTests(unittest.TestCase):
    def setUp(self):
        self.item=record()|{'repository':'owner/consumer','branch':'airflow','commit':'b'*40,
            'path':'airflow/contracts/connections/example_raw.yml','bindings':{},
            'request':{'connection':{'password':None},'request':{'required_by':['example.monitoring.health']}}}
        self.entries=[{'item':self.item,'issue':12,'decision':'approve'}]
        self.calls=[];self.old=pr()|{'number':22,'html_url':'https://example/22'}
        self.old['head']['sha']='c'*40
        self.same_tree=False;self.verified=True;self.fresh=True;self.base_advanced=False
        self.patches=[patch('open_authorization_pr.pending_requests',side_effect=lambda *a:copy.deepcopy(self.entries)),
            patch('open_authorization_pr.authority',return_value={'repository':'owner/manager'}),
            patch('open_authorization_pr.project',return_value={'environment':'conformance'}),
            patch('open_authorization_pr.require_current_main',return_value='a'*40),
            patch('open_authorization_pr.gh',side_effect=self.api),
            patch.dict('os.environ',{'GITHUB_ACTIONS':'true'})]
        for p in self.patches:p.start();self.addCleanup(p.stop)

    def api(self,method,path,payload=None,*,token=None):
        if token:
            if path=='installation/repositories?per_page=2':
                return {'total_count':1,'repositories':[{'full_name':'owner/manager'}]}
            self.assertEqual((method,path),('POST','repos/owner/manager/pulls'))
            return {'number':22,'html_url':'https://example/22','user':{'login':APP_BOT,'type':'Bot','id':APP_BOT_ID}}
        self.calls.append((method,path,payload))
        if method=='GET':
            if '/compare/' in path:return {'files':files([record()]),'merge_base_commit':{'sha':'b'*40 if self.base_advanced else 'a'*40}}
            if path.endswith('/git/commits/'+'c'*40):return {'tree':{'sha':'new-tree' if self.same_tree else 'old-tree'}}
            if '/git/commits/' in path:return {'tree':{'sha':'base-tree'}}
            if '/git/matching-refs/' in path:return []
            if '/pulls/22' in path:return copy.deepcopy(self.old)|{'head':self.old['head']|{'sha':'c'*40 if self.fresh else 'd'*40}}
        if path.endswith('/git/blobs'):return {'sha':'blob'}
        if path.endswith('/git/trees'):return {'sha':'new-tree'}
        if path.endswith('/git/commits'):return {'sha':'e'*40,'verification':{'verified':self.verified}}
        if path.endswith(('/pulls','/pulls/22')):return {'number':22,'html_url':'https://example/22'}
        return {}

    def run_batch(self,existing=False):
        from open_authorization_pr import open_batch_pr
        with patch('open_authorization_pr.pages',return_value=[self.old] if existing else []),\
            patch('open_authorization_pr.read_records',return_value=[record()]),\
            patch('open_authorization_pr.data_only',return_value=True):
            return open_batch_pr('example')

    def test_create_once_dispatch_once_no_merge_or_provision(self):
        self.entries.append({'item':self.item|{'id':'example_dbt','request_sha256':'b'*64},'issue':13,'decision':'approve'})
        result=self.run_batch()
        self.assertEqual(result['pending_issues'],[12,13])
        self.assertEqual(sum(m=='POST' and p.endswith('/pulls') for m,p,_ in self.calls),1)
        self.assertEqual(sum('/dispatches' in p for _,p,_ in self.calls),1)
        self.assertFalse(any('/merge' in p or '/actions/runs/' in p for _,p,_ in self.calls))

    def test_app_token_only_opens_pr_native_token_retains_commit_and_ci(self):
        with patch.dict('os.environ',{'PROPOSAL_APP_ENABLED':'true','PROPOSAL_APP_TOKEN':'fixture',
                                    'PROPOSAL_APP_SLUG':APP_SLUG}):
            self.assertEqual(self.run_batch()['status'],'OPENED_PR')
            self.assertTrue(any(p.endswith('/git/commits') and m=='POST' for m,p,_ in self.calls))
            self.assertTrue(any('/dispatches' in p for _,p,_ in self.calls))
            self.assertFalse(any(p.endswith('/pulls') and m=='POST' for m,p,_ in self.calls))

    def test_enabled_app_without_token_never_falls_back_or_writes_a_ref(self):
        with (patch.dict('os.environ',{'PROPOSAL_APP_ENABLED':'true','PROPOSAL_APP_TOKEN':''}),
              self.assertRaisesRegex(ValueError,'dedicated proposal')):
            self.run_batch()
        self.assertTrue(all(m=='GET' for m,_,_ in self.calls))

    def test_identical_discovery_does_not_dispatch_or_commit(self):
        self.same_tree=True
        self.assertEqual(self.run_batch(existing=True)['status'],'UNCHANGED_PR')
        self.assertFalse(any(m=='PATCH' or p.endswith('/git/commits') or '/dispatches' in p for m,p,_ in self.calls))

    def test_update_preserves_history_no_force_push(self):
        self.assertEqual(self.run_batch(existing=True)['status'],'UPDATED_PR')
        commit=next(b for m,p,b in self.calls if m=='POST' and p.endswith('/git/commits'))
        self.assertEqual(commit['parents'],['c'*40])
        update=next(b for m,p,b in self.calls if m=='PATCH' and '/git/refs/' in p)
        self.assertIs(update['force'],False)

    def test_unverified_commit_or_concurrent_head_never_updates_branch(self):
        for verified,fresh in [(False,True),(True,False)]:
            self.verified=verified;self.fresh=fresh;self.calls=[]
            with self.assertRaises(RuntimeError):self.run_batch(existing=True)
            self.assertFalse(any(m=='PATCH' for m,_,_ in self.calls))

    def test_hundred_requests_fit_with_all_hashes_and_issue_links(self):
        entries=[{'item':self.item|{'id':'example_'+str(n),'request_sha256':format(n,'064x'),
            'request':self.item['request']|{'description':'x'*1500}},'issue':n,'decision':'approve'} for n in range(1,101)]
        body=batch_body('example',entries,'conformance')
        self.assertLess(len(body.encode()),60000)
        for e in entries:
            self.assertIn(f"| #{e['issue']} |",body)
            self.assertIn(e['item']['request_sha256'],body)

    def test_base_update_inherits_main_and_keeps_old_head(self):
        self.base_advanced=True
        self.run_batch(existing=True)
        commit=next(b for m,p,b in self.calls if m=='POST' and p.endswith('/git/commits'))
        self.assertEqual(commit['parents'],['c'*40,'a'*40])

    def test_pending_revocation_survives_discovery_after_original_approval(self):
        from approval_registry import proposal
        from open_authorization_pr import retain_revocations
        previous=proposal(self.item,12,'conformance','reject')
        with patch('open_authorization_pr.decode_issue',return_value=self.item),\
            patch('open_authorization_pr.approved_decision',return_value={'decision':'approve'}):
            kept=retain_revocations([],[previous])
        self.assertEqual(kept[0]['decision'],'reject')
        self.assertEqual(kept[0]['issue'],12)

    def test_closed_unapproved_issue_is_reopened_only_after_pr_is_published(self):
        self.entries[0]['state']='closed'
        self.run_batch()
        writes=[(m,p) for m,p,_ in self.calls]
        self.assertGreater(writes.index(('PATCH','repos/owner/manager/issues/12')),
            writes.index(('POST','repos/owner/manager/pulls')))

    def test_squashed_batch_can_reuse_branch_but_unreviewed_orphan_cannot(self):
        from open_authorization_pr import closed_batch_parents
        prior=self.old|{'state':'closed','merged_at':'2026-01-01'}
        self.base_advanced=True
        with (patch('open_authorization_pr.pages',return_value=[prior]),
              patch('open_authorization_pr.read_records',return_value=[record()]),
              patch('open_authorization_pr.data_only',return_value=True)):
            self.assertEqual(closed_batch_parents('owner/manager','a'*40,prior['head']['ref'],'c'*40,'conformance','example'),['c'*40,'a'*40])
        with (patch('open_authorization_pr.pages',return_value=[prior|{'merged_at':None}]), self.assertRaisesRegex(ValueError,'Unresolved')):
            closed_batch_parents('owner/manager','a'*40,prior['head']['ref'],'c'*40,'conformance','example')
        with (patch('open_authorization_pr.pages',return_value=[]), self.assertRaisesRegex(ValueError,'orphan')):
            closed_batch_parents('owner/manager','a'*40,prior['head']['ref'],'c'*40,'conformance','example')

    def test_failed_pr_creation_can_recover_only_the_signed_native_ref(self):
        from open_authorization_pr import batch_commit_message, closed_batch_parents

        branch=self.old['head']['ref']
        commit={'author':{'login':NATIVE_BOT},'committer':{'login':'web-flow'},
                'commit':{'message':batch_commit_message('example',branch),'verification':{'verified':True}}}
        with (patch('open_authorization_pr.pages',return_value=[]),
              patch('open_authorization_pr.gh',side_effect=[
                  {'merge_base_commit':{'sha':'b'*40}},commit,
              ])):
            self.assertEqual(closed_batch_parents('owner/manager','a'*40,branch,'c'*40,'conformance','example'),
                             ['c'*40,'a'*40])
        commit['author']['login']='engineering-app[bot]'
        with (patch('open_authorization_pr.pages',return_value=[]),
              patch('open_authorization_pr.gh',side_effect=[
                  {'merge_base_commit':{'sha':'b'*40}},commit,
              ]), self.assertRaisesRegex(ValueError,'orphan')):
            closed_batch_parents('owner/manager','a'*40,branch,'c'*40,'conformance','example')

    def test_empty_batch_is_closed_only_with_exact_native_identity(self):
        from open_authorization_pr import open_batch_pr
        self.entries=[]
        previous=self.api
        def api(method,path,payload=None):
            if '/compare/' in path:return {'files':[],'merge_base_commit':{'sha':'a'*40}}
            return previous(method,path,payload)
        with (patch('open_authorization_pr.gh',side_effect=api),
              patch('open_authorization_pr.pages',return_value=[self.old])):
            self.assertEqual(open_batch_pr('example')['status'],'SUPERSEDED_PR')
            self.assertTrue(any(m=='PATCH' and p.endswith('/pulls/22') and value=={'state':'closed'} for m,p,value in self.calls))
            self.old['head']['repo']['full_name']='external/manager'
            with self.assertRaisesRegex(ValueError,'Untrusted'):
                open_batch_pr('example')
