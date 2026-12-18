"""Avoid empty native dependency reads without losing historical blockers."""
import sys
import unittest
from io import BytesIO
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
import resource_requests as requests
from organize_issues import dependency_inventory


class OrganizationBudgetTests(unittest.TestCase):
    @patch('organize_issues.pages',return_value=[{'number':8,'state':'closed'}])
    def test_native_zero_summary_skips_read_but_closed_or_uncertain_dependencies_do_not(self,pages):
        issue={'number':7,'issue_dependencies_summary':{'blocked_by':0,'total_blocked_by':0}}
        self.assertEqual(dependency_inventory('owner/manager',issue),[])
        pages.assert_not_called()
        for summary in [None,{}, {'blocked_by':0,'total_blocked_by':1},
                        {'blocked_by':1,'total_blocked_by':0},
                        {'blocked_by':False,'total_blocked_by':0},
                        {'blocked_by':0,'total_blocked_by':'0'}]:
            self.assertEqual(dependency_inventory('owner/manager',issue|{'issue_dependencies_summary':summary}),[{'number':8,'state':'closed'}])
        self.assertEqual(pages.call_count,6)

    @patch('resource_requests.time.sleep')
    @patch('resource_requests.urlopen')
    def test_counts_include_retried_reads_and_one_ambiguous_mutation_without_payloads(self,open_url,_sleep):
        with patch.dict(requests._api_counts,{key:0 for key in requests._api_counts},clear=True):
            open_url.side_effect=[HTTPError('x',503,'Transient',{},None),BytesIO(b'[]')]
            self.assertEqual(requests.gh('GET','repos/owner/manager/issues',token='fixture private credential'),[])
            open_url.side_effect=HTTPError('x',503,'Transient',{},None)
            with self.assertRaises(HTTPError):requests.gh('POST','repos/owner/manager/issues',{'body':'private payload'},token='fixture private credential')
            metrics=requests.api_metrics()
            self.assertEqual(metrics['rest_reads'],2)
            self.assertEqual(metrics['rest_mutations'],1)
            self.assertEqual(metrics['retries'],1)
            self.assertEqual(open_url.call_count,3)
            self.assertNotIn('private',str(metrics))
