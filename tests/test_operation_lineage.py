"""Lineage is bidirectional evidence, never authority from prose or labels."""
import copy
import json
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
import github_projects as projects
import operation_lineage as lineage
from resource_requests import body


class LineageTests(unittest.TestCase):
    def test_equal_hash_from_distinct_repositories_never_shares_contract_or_current_approval(self):
        from approval_registry import record_path
        item={'display_version':4,'kind':'access','id':'sample_state','project_id':'sample','branch':'air-dev',
            'environment':'development','repository':'owner/old','commit':'b'*40,
            'path':'airflow/contracts/access/sample_state.yml','request_sha256':'c'*64,
            'request':{'request':{'project_id':'sample'},'access':{}}}
        new=item|{'repository':'owner/new'}
        issues={7:{'body':body(item)},8:{'body':body(new)}}
        c={n:{'lane':'operations','project_id':'sample','environment':'development','resource_request':True} for n in issues}
        record={'decision':'approve','request_sha256':'c'*64,'environment':'development','source':{'repository':'owner/new','branch':'air-dev'}}
        graph=lineage.graph('owner/manager',issues,{},c,{}, {},revision='a'*40,registry_records={record_path(item):record})
        contracts={k:v for k,v in graph['nodes'].items() if v['kind']=='contract'}
        self.assertEqual(len(contracts),2)
        for key in contracts:
            decision_edges=[v for v in graph['adjacency'][key] if v['relation']=='administrative record']
            self.assertEqual(len(decision_edges),1 if 'owner/new' in key else 0)

    def test_exact_scope_receipt_proposal_and_workflow_have_reverse_edges(self):
        item={'display_version':4,'kind':'access','id':'sample_state','project_id':'sample',
            'environment':'development','repository':'owner/consumer','commit':'b'*40,
            'path':'airflow/contracts/access/sample_state.yml','request_sha256':'c'*64,
            'request':{'request':{'project_id':'sample'},'access':{}}}
        issue={'number':7,'body':body(item)}
        c={7:{'lane':'operations','project_id':'sample','environment':'development','resource_request':True}}
        proposal={'number':8,'user':{'login':'github-actions[bot]'},'merged_at':'now','merge_commit_sha':'a'*40,
            'body':'<!-- resource-authorization-batch dev/sample -->\n\n| #7 | access | sample_state | approve | `'+('c'*64)+'` |\n'}
        receipt={'status':'VERIFIED','request_sha256':'c'*64,'authorization_pr':8,'scope':{k:item[k] for k in ('project_id','environment','kind','id','repository','commit','path')},
                 'workflow_run':'https://github.com/owner/manager/actions/runs/42'}
        def comment(value,actor='github-actions[bot]'):
            return {'id':9,'html_url':'https://github.com/owner/manager/issues/7#issuecomment-9','user':{'login':actor},
                    'body':'Verificação nativa do recurso: PASS\n```json\n'+json.dumps(value)+'\n```'}
        graph=lineage.graph('owner/manager',{7:issue},{8:proposal},c,{7:[comment(receipt)]},{},revision='a'*40)
        self.assertIn('receipt:9',graph['nodes'])
        self.assertIn('workflow:https://github.com/owner/manager/actions/runs/42',graph['nodes'])
        for left,right,relation in graph['edges']:
            self.assertIn({'node':right,'relation':relation,'direction':'out'},graph['adjacency'][left])
            self.assertIn({'node':left,'relation':relation,'direction':'in'},graph['adjacency'][right])
        wrong=copy.deepcopy(receipt);wrong['scope']['environment']='production'
        for value,actor in [(wrong,'github-actions[bot]'),(receipt,'outsider')]:
            graph=lineage.graph('owner/manager',{7:issue},{8:proposal},c,{7:[comment(value,actor)]},{},revision='a'*40)
            self.assertNotIn('receipt:9',graph['nodes'])
        self.assertNotIn('recorded approve',[n['kind'] for n in graph['nodes'].values()])

    def test_unchanged_project_fields_require_no_detail_reads_and_one_write_per_card(self):
        project={'id':'P','fields':{'nodes':[{'id':'F1','name':'Status','options':[{'id':'O1','name':'Ready'}]},
            {'id':'F2','name':'Action owner','options':[{'id':'O2','name':'Owner'}]}]}}
        item={'id':'CARD','content':{'id':'ISSUE'},'fieldValues':{'nodes':[]}}
        issue={'node_id':'ISSUE','number':7};changes=[]
        with patch.object(projects,'graphql',return_value={}) as api:
            self.assertIs(projects.ensure_select(project,'Status',['Ready'],changes),project)
            api.assert_not_called()
            projects.set_issue_fields(project,issue,{'Status':'Ready','Action owner':'Owner'},[item],changes)
            self.assertEqual(api.call_count,1)
            self.assertIn('f0:updateProjectV2ItemFieldValue',api.call_args.args[0])
            self.assertIn('f1:updateProjectV2ItemFieldValue',api.call_args.args[0])
            api.reset_mock()
            projects.set_issue_fields(project,issue,{'Status':'Ready','Action owner':'Owner'},[item],changes)
            api.assert_not_called()
