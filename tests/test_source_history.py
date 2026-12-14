"""Exercise the stock scan command on real disposable Git histories."""

import re
import shlex
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

import yaml

from validation.consumer_standard import WORKFLOW, propose, render, verify
from validation.standard import TEMPLATE, previous_workflow

ROOT = Path(__file__).resolve().parents[1]
OLD = ROOT / 'tests/fixtures/consumer-workflow-1.1.0.yml'


class WorkflowTransitionTests(unittest.TestCase):
    def test_exact_previous_stock_is_accepted_and_upgraded_without_overwriting_business(self):
        with tempfile.TemporaryDirectory() as area:
            repo = Path(area) / 'consumer'
            defaults = render('synthetic', 'team/synthetic', 'production', [])
            propose(repo, defaults, apply=True)
            workflow = repo / WORKFLOW
            old = OLD.read_bytes()
            self.assertTrue(previous_workflow(old))
            workflow.write_bytes(old)
            business = repo / 'airflow/scripts/business.py'
            business.write_text('reviewed_business = True\n')
            verify(repo)
            self.assertEqual(propose(repo, defaults, update=True, apply=True), [str(WORKFLOW)])
            self.assertEqual(workflow.read_bytes(), defaults[WORKFLOW])
            self.assertEqual(business.read_text(), 'reviewed_business = True\n')
            workflow.write_bytes(old.replace(b'compileall -q airflow', b'compileall -q other'))
            with self.assertRaises(ValueError):
                verify(repo)
            with self.assertRaises(ValueError):
                propose(repo, defaults, update=True, apply=True)

    def test_template_full_history_and_verified_download(self):
        workflow = yaml.safe_load((TEMPLATE / WORKFLOW).read_text())
        self.assertEqual(workflow['permissions'], {'contents': 'read'})
        steps = workflow['jobs']['source']['steps']
        self.assertEqual(steps[0]['with']['fetch-depth'], 0)
        self.assertFalse(steps[0]['with']['persist-credentials'])
        scan = steps[-1]['run']
        self.assertIn('set -euo pipefail', scan)
        self.assertIn('sha256sum --check --status', scan)
        self.assertIn('git fsck --connectivity-only --no-reflogs --no-dangling HEAD', scan)
        self.assertIn('git --log-opts=HEAD --redact --no-banner', scan)
        self.assertNotIn('--first-parent', scan)
        installer = (ROOT / 'validation/security/install-gitleaks.sh').read_text()
        for pattern in (r'\b[a-f0-9]{64}\b', r'https://github.com/gitleaks/\S+\.tar\.gz'):
            self.assertEqual(re.search(pattern, scan).group(), re.search(pattern, installer).group())
        self.assertFalse(any(step.get('continue-on-error', False) for step in steps))


@unittest.skipUnless(shutil.which('gitleaks'), 'Real scan requires the pinned CI Gitleaks binary')
class RealHistoryScanTests(unittest.TestCase):
    def setUp(self):
        area = tempfile.TemporaryDirectory()
        self.addCleanup(area.cleanup)
        self.repo = Path(area.name)
        self.git('init', '-q', '-b', 'main')
        (self.repo / '.gitleaks.toml').write_text(
            "[[rules]]\nid='synthetic-history'\ndescription='Synthetic history regression'\n"
            "regex='''SYNTHETIC_HISTORY_[A-Z]{12}'''\n"
        )

    def git(self, *args):
        return subprocess.check_output(
            ['git', '-c', 'commit.gpgsign=false', '-c', 'user.name=History Fixture',
             '-c', 'user.email=fixture@example.invalid', *args], cwd=self.repo,
            stderr=subprocess.PIPE,
        )

    def commit(self, text):
        (self.repo / 'data.txt').write_text(text)
        self.git('add', '.')
        self.git('commit', '-qm', 'Synthetic history fixture')

    def scan(self):
        workflow = yaml.safe_load((TEMPLATE / WORKFLOW).read_text())
        script = workflow['jobs']['source']['steps'][-1]['run']
        script = script[script.index('git fsck '):]
        script = script.replace('"$RUNNER_TEMP/gitleaks-bin/gitleaks"', shlex.quote(shutil.which('gitleaks')))
        return subprocess.run(['bash', '-euo', 'pipefail', '-c', script],
                              cwd=self.repo, capture_output=True, check=False).returncode

    def test_first_orphan_commit_and_normal_push(self):
        self.commit('clean root\n')
        self.assertEqual(self.scan(), 0)
        self.commit('clean follow-up\n')
        self.assertEqual(self.scan(), 0)

    def test_merged_orphan_histories_clean(self):
        self.commit('clean main\n')
        self.git('checkout', '--orphan', 'second-root')
        self.commit('clean other root\n')
        self.git('checkout', 'main')
        self.git('merge', '--allow-unrelated-histories', '-s', 'ours', '-m', 'Join clean roots', 'second-root')
        self.assertEqual(self.scan(), 0)

    def test_historical_marker_on_second_parent_is_detected_after_removal(self):
        self.commit('clean main\n')
        self.git('checkout', '--orphan', 'second-root')
        self.commit('SYNTHETIC_HISTORY_' + 'ABCDEFGHIJKL' + '\n')
        self.commit('marker removed\n')
        self.git('checkout', 'main')
        self.git('merge', '--allow-unrelated-histories', '-s', 'ours', '-m', 'Join roots', 'second-root')
        self.assertEqual(self.scan(), 1)

    def test_scan_error_is_failure(self):
        self.commit('clean root\n')
        # Corrupt only this disposable fixture's ref to force a real git-log error.
        (self.repo / '.git/refs/heads/main').write_text('f' * 40 + '\n')
        self.assertNotEqual(self.scan(), 0)

    def test_scanner_configuration_error_is_failure(self):
        self.commit('clean root\n')
        (self.repo / '.gitleaks.toml').write_text('[[invalid')
        self.assertNotEqual(self.scan(), 0)
