"""New deployment acceptance: active runs must cause zero platform mutations."""
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
from gitops_deploy import active_runs, apply


class GitOpsTests(unittest.TestCase):
    def test_queued_and_running_runs_are_both_active(self):
        for state in ['queued','running']:
            self.assertTrue(active_runs(lambda path,state=state:{'total_entries':int('state='+state+'&' in path)}))
        self.assertFalse(active_runs(lambda path:{'total_entries':0}))

    @patch('gitops_deploy.prepare')
    @patch('gitops_deploy.client')
    @patch('gitops_deploy.command',return_value='')
    @patch('gitops_deploy.reviewed_main',return_value='a'*40)
    def test_drain_refuses_before_build_source_or_service_mutation(self,reviewed,command,client,prepare):
        client.return_value=lambda path:{'total_entries':1}
        result=apply('/not-created')
        self.assertEqual(result['status'],'DEFERRED_DRAIN')
        self.assertFalse(result['services_changed'])
        prepare.assert_not_called()


if __name__=='__main__':unittest.main()
