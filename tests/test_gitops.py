"""New deployment acceptance: active runs must cause zero platform mutations."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
from gitops_deploy import active_runs


class GitOpsTests(unittest.TestCase):
    def test_queued_and_running_runs_are_both_active(self):
        for state in ['queued','running']:
            self.assertTrue(active_runs(lambda path,state=state:{'total_entries':int('state='+state+'&' in path)}))
        self.assertFalse(active_runs(lambda path:{'total_entries':0}))

    def test_scoped_drain_does_not_block_an_unrelated_project(self):
        def api(path):
            rows=[{'dag_id':'bravo.domain.load'}] if 'state=running' in path else []
            return {'total_entries':len(rows),'dag_runs':rows}
        self.assertFalse(active_runs(api,['alpha']))
        self.assertTrue(active_runs(api,['bravo']))
        self.assertFalse(active_runs(api,[]))


if __name__=='__main__':unittest.main()
