"""A stale Git snapshot cannot turn existing grants into pending requests."""
import subprocess
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'scripts'))
from approval_registry import StaleAdministrativeSnapshot, approved_decision


class ApprovalSnapshotTests(unittest.TestCase):
    @patch('resource_requests.authority',return_value={'repository':'owner/manager'})
    @patch('resource_requests.gh')
    @patch('approval_registry.subprocess.run')
    def test_stale_or_missing_git_snapshot_aborts_without_resource_decision(self,run,api,authority):
        api.return_value={'protected':True,'commit':{'sha':'a'*40}}
        for code,stdout in [(0,'b'*40+'\n'),(1,'')]:
            run.reset_mock();run.return_value=subprocess.CompletedProcess([],code,stdout=stdout)
            with self.assertRaises(StaleAdministrativeSnapshot):approved_decision({})
            self.assertEqual(run.call_count,1)
            self.assertEqual(run.call_args.args[0][-2:],['rev-parse','origin/main'])

    @patch('resource_requests.authority',return_value={'repository':'owner/manager'})
    @patch('resource_requests.gh',return_value={'protected':False})
    @patch('approval_registry.subprocess.run')
    def test_unprotected_source_still_grants_nothing(self,run,api,authority):
        self.assertIsNone(approved_decision({}))
        run.assert_not_called()


if __name__=='__main__':unittest.main()
