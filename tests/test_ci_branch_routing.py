"""A data-only last push must not hide executable changes in the complete PR."""
import json
import os
import subprocess
import tempfile
import unittest
from pathlib import Path

SCRIPT=Path(__file__).resolve().parents[1]/'scripts/ci_route.py'


class BranchRoutingTests(unittest.TestCase):
    def test_branch_diff_keeps_full_validation_after_approval_only_push(self):
        with tempfile.TemporaryDirectory() as folder:
            root=Path(folder)
            def git(*args):
                return subprocess.check_output(['git','-c','commit.gpgsign=false',*args],cwd=root,text=True,stderr=subprocess.DEVNULL).strip()
            git('init');git('config','user.name','Disposable CI fixture');git('config','user.email','fixture@example.invalid')
            (root/'README').write_text('fixture');git('add','.');git('commit','-m','base')
            git('update-ref','refs/remotes/origin/main','HEAD')
            (root/'executable.py').write_text('print("fixture")');git('add','.');git('commit','-m','code')
            previous=git('rev-parse','HEAD')
            target=root/'policies/approvals/fixture.json';target.parent.mkdir(parents=True);target.write_text('{}')
            git('add','.');git('commit','-m','approval data')
            env={**os.environ,'GITHUB_EVENT_NAME':'push','GITHUB_REF':'refs/heads/fixture'}
            env.pop('GITHUB_OUTPUT',None)
            command=['python3',str(SCRIPT),'--base',previous,'--head','HEAD']
            branch=json.loads(subprocess.check_output(command,cwd=root,env=env,text=True))
            self.assertFalse(branch['approvals_only'])
            self.assertIn('executable.py',branch['paths'])
            env['GITHUB_REF']='refs/heads/main'
            main=json.loads(subprocess.check_output(command,cwd=root,env=env,text=True))
            self.assertTrue(main['approvals_only'])

            # Preserve the source path of a move into the registry.
            git("mv","executable.py","policies/approvals/moved.json")
            git("commit","-m","move")
            renamed=json.loads(subprocess.check_output(command,cwd=root,env=env,text=True))
            self.assertFalse(renamed["approvals_only"])
            self.assertIn("executable.py",renamed["paths"])
