"""Batch native evidence without truncation, stale caches or hidden read failures."""
import copy
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
from organize_issues import comment_inventory


class CommentInventoryTests(unittest.TestCase):
    def node(self,number,*,more=False):
        return {'id':'I_'+str(number),'comments':{'nodes':[{
            'databaseId':1000+number,'body':'native evidence','createdAt':'created','updatedAt':'updated',
            'url':'https://github.com/owner/manager/issues/1#issuecomment-'+str(number),
            'author':{'login':'github-actions','__typename':'Bot'}}],
            'pageInfo':{'hasNextPage':more}}}

    def test_many_histories_use_live_batches_and_keep_receipt_identity(self):
        issues={n:{'node_id':'I_'+str(n),'comments':1} for n in range(1,42)}
        def api(method,path,payload):
            self.assertEqual((method,path),('POST','graphql'))
            ids=payload['variables']['ids'];self.assertLessEqual(len(ids),20)
            return {'data':{'nodes':[self.node(int(v[2:])) for v in ids]}}
        with patch('organize_issues.gh',side_effect=api) as api,patch('organize_issues.pages',side_effect=AssertionError('No REST per issue')):
            first,failed=comment_inventory('owner/manager',issues)
            second,failed_again=comment_inventory('owner/manager',issues)
        self.assertEqual(api.call_count,6)  # Three fresh batches per round, no persisted evidence.
        self.assertEqual(first,second);self.assertEqual(failed|failed_again,set())
        self.assertEqual(first[1][0]['id'],1001)
        self.assertEqual(first[1][0]['user'],{'login':'github-actions[bot]','type':'Bot'})
        self.assertEqual(first[1][0]['updated_at'],'updated')

    def test_long_history_falls_back_to_complete_native_pagination(self):
        history=[{'id':n,'body':'receipt'} for n in range(201)]
        issues={1:{'node_id':'I_1','comments':201},2:{'comments':1},3:{'node_id':'I_3','comments':0}}
        with patch('organize_issues.gh',return_value={'data':{'nodes':[self.node(1,more=True)]}}),\
             patch('organize_issues.pages',side_effect=lambda path:history if '/1/' in path else [{'id':999}]) as pages:
            result,failed=comment_inventory('owner/manager',issues)
        self.assertEqual(result,{1:history,2:[{'id':999}],3:[]})
        self.assertEqual(failed,set());self.assertEqual(pages.call_count,2)

    def test_native_actor_type_never_turns_a_human_or_deleted_author_into_bot(self):
        node=self.node(1);actor=node['comments']['nodes'][0]
        for author,expected in [(None,None),({'login':'github-actions','__typename':'User'},'github-actions'),
                                ({'login':'github-actions[bot]','__typename':'Bot'},'github-actions[bot]')]:
            actor['author']=author
            with patch('organize_issues.gh',return_value={'data':{'nodes':[node]}}):
                result,failed=comment_inventory('owner/manager',{1:{'node_id':'I_1','comments':1}})
            self.assertEqual(failed,set());self.assertEqual(result[1][0]['user']['login'],expected)
        actor['databaseId']=None
        with patch('organize_issues.gh',return_value={'data':{'nodes':[node]}}):
            result,failed=comment_inventory('owner/manager',{1:{'node_id':'I_1','comments':1}})
        self.assertEqual(failed,{1});self.assertNotIn(1,result)

    def test_unavailable_batches_are_explicit_and_never_look_like_empty_history(self):
        issues={n:{'node_id':'I_'+str(n),'comments':1} for n in range(1,22)}
        good={'data':{'nodes':[self.node(21)]}}
        for error in [RuntimeError('quota'),{'errors':[{'message':'unavailable'}]}, {'data':{'nodes':[None]}}]:
            with self.subTest(error=type(error).__name__),patch('organize_issues.gh',side_effect=[error,copy.deepcopy(good)]),\
                 patch('organize_issues.pages',side_effect=AssertionError('Do not spend exhausted REST quota')):
                result,failed=comment_inventory('owner/manager',issues)
            self.assertEqual(failed,set(range(1,21)))
            self.assertEqual(set(result),{21})
