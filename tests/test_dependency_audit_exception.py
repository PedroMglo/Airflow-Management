"""Synthetic evidence for exact dependency exceptions and independent admission."""

import copy
import json
import sys
import tempfile
import unittest
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / 'scripts'))
sys.path.insert(0, str(ROOT / 'infrastructure/airflow'))
import gitops_deploy as deploy
from resource_gate import pending_resources
from resource_provisioning import provision_exception
from runtime_policy import checked_runtime, control_runtime

from validation.governance import fingerprint, resolve_security_bindings, validate

IMAGE = 'sha256:' + '1' * 64
LOCK = '2' * 64
REPORT = '3' * 64
PROJECT = 'sample-project'
RUNTIME = 'sample-runtime'
DAG = PROJECT + '.sample.run'
PATH = 'docs/evidence/DEPENDENCY-AUDIT-SYNTHETIC.json'
EXPIRES = '2099-12-01T00:00:00Z'


class DependencyAuditExceptionTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.path = self.root / PATH
        self.path.parent.mkdir(parents=True)
        self.runtime = {'image': IMAGE, 'dependencies_sha256': LOCK}
        self.finding = {'name': 'demo-package', 'version': '2.0', 'advisory_ids': ['CVE-2099-1000', 'CVE-2099-1001']}
        self.audit = {
            'dependencies_sha256': LOCK,
            'dependency_audit_reports': {LOCK: REPORT},
            'validation': PATH,
            'audit_findings': [self.finding],
            'production_allowed': False,
            'locks': {'/tmp/airflow.lock': 'core'},
        }
        self.evidence = {'image': IMAGE, 'reports': [
            {'dependencies_sha256': LOCK, 'report_sha256': REPORT, 'findings': [copy.deepcopy(self.finding)]},
        ]}
        self.path.write_text(json.dumps(self.evidence))
        self.audits = {IMAGE: self.audit}
        self.config = {
            'project_profiles': {PROJECT: 'worker'},
            'execution_profiles': {'worker': {'trusted_projects': [PROJECT], 'production_enabled': True, 'service': 'worker'}},
            'control_plane_runtime_image': IMAGE,
        }
        self.enterContext(patch('runtime_policy.ROOT', self.root))
        self.enterContext(patch('resource_provisioning.ROOT', self.root))
        policies = self.root / 'policies'
        policies.mkdir()
        (policies / 'legacy-approvals.json').write_text('{"approvals": {}}')
        (policies / 'runtime-images.json').write_text(json.dumps({'images': self.audits}))

    def exception(self, environment='development'):
        value = {
            'contract_version': 1,
            'security_exception': {
                'id': 'demo-dependency-review', 'policy_id': 'DEPS-SECURITY',
                'artifact': 'pkg:pypi/demo-package@2.0', 'advisory_ids': self.finding['advisory_ids'][:],
                'runtime_id': RUNTIME, 'environment': environment, 'expires_at': EXPIRES,
            },
            'request': {'project_id': PROJECT, 'required_by': [DAG], 'justification': 'Synthetic exception for testing.'},
        }
        self.assertEqual(validate('security_exception', value, 'demo-dependency-review.yml', PROJECT, manager=True), [])
        resolved = resolve_security_bindings(value, {RUNTIME: self.runtime}, lambda path: (self.root / path).read_bytes(),
                                             audit=self.audit)
        return {'id': 'demo-dependency-review', 'kind': 'security_exception', 'project_id': PROJECT,
                'environment': environment, 'request': value, 'bindings': resolved, 'commit': 'b' * 40,
                'path': 'policies/security-exceptions/demo-dependency-review.yml',
                'request_sha256': fingerprint('security_exception', value, resolved)}

    def project(self, exception, environment='development'):
        runtime = {'id': RUNTIME, 'kind': 'runtime', 'project_id': PROJECT,
                   'request': {'runtime': {'image': IMAGE}}, 'bindings': {'dependencies_sha256': LOCK},
                   'commit': 'b' * 40, 'path': 'airflow/contracts/runtimes/sample-runtime.yml', 'request_sha256': '4' * 64}
        return {'id': PROJECT, 'environment': environment, 'commit': 'b' * 40, 'runtime_id': RUNTIME, 'components': ['airflow'],
                'requirements_lock_sha256': LOCK, 'resource_envelopes': [runtime, exception], 'enabled': True}

    def test_scoped_dev_contract_verifies_without_erasing_findings(self):
        item = self.exception()
        self.assertEqual(checked_runtime(self.project(item), self.config, self.audits), IMAGE)
        state, effective = provision_exception(item)
        self.assertEqual(state, 'VERIFIED')
        self.assertEqual(effective['dependency_audit']['report_sha256'], REPORT)
        self.assertEqual(self.audit['audit_findings'], [self.finding])

    def test_drift_fails_even_with_a_recomputed_request_digest(self):
        item = self.exception()
        for field, value in {
            'environment': 'production', 'runtime_id': 'another-runtime', 'artifact': 'pkg:pypi/demo-package@2.1',
            'advisory_ids': ['CVE-2099-1000'], 'expires_at': '2000-01-01T00:00:00Z',
        }.items():
            changed = copy.deepcopy(item)
            changed['request']['security_exception'][field] = value
            changed['request_sha256'] = fingerprint('security_exception', changed['request'], changed['bindings'])
            with self.subTest(field=field), self.assertRaises(ValueError):
                checked_runtime(self.project(changed), self.config, self.audits)

        for changed in (
            item | {'project_id': 'another-project'},
            item | {'request_sha256': '0' * 64},
            item | {'bindings': {'runtime': self.runtime}},
            item | {'bindings': item['bindings'] | {'runtime': self.runtime | {'image': 'sha256:' + '9' * 64}}},
            item | {'bindings': item['bindings'] | {'runtime': self.runtime | {'dependencies_sha256': '9' * 64}}},
        ):
            if changed['bindings'] != item['bindings']:
                changed['request_sha256'] = fingerprint('security_exception', changed['request'], changed['bindings'])
            with self.subTest(changed=changed), self.assertRaisesRegex(ValueError, 'Uncovered'):
                checked_runtime(self.project(changed), self.config, self.audits)

        self.path.write_text(json.dumps(self.evidence, indent=2))
        with self.assertRaisesRegex(ValueError, 'Uncovered'):
            checked_runtime(self.project(item), self.config, self.audits)
        self.assertEqual(provision_exception(item)[0], 'PENDING_SECURITY')

    def test_report_and_its_findings_must_match_the_catalogue(self):
        item = self.exception()
        self.evidence['reports'][0]['findings'][0]['advisory_ids'].append('CVE-2099-1002')
        self.path.write_text(json.dumps(self.evidence))
        with self.assertRaisesRegex(ValueError, 'report identity or findings'):
            resolve_security_bindings(item['request'], {RUNTIME: self.runtime},
                                      lambda path: (self.root / path).read_bytes(), audit=self.audit)
        with self.assertRaisesRegex(ValueError, 'Uncovered'):
            checked_runtime(self.project(item), self.config, self.audits)

    def test_exact_exception_cannot_cover_another_finding(self):
        self.audit['audit_findings'].append({'name': 'another-demo', 'version': '2.0', 'advisory_ids': ['CVE-2099-1000']})
        self.evidence['reports'][0]['findings'] = self.audit['audit_findings']
        self.path.write_text(json.dumps(self.evidence))
        with self.assertRaisesRegex(ValueError, 'Uncovered'):
            checked_runtime(self.project(self.exception()), self.config, self.audits)

    def test_production_and_control_plane_remain_independent(self):
        item = self.exception('production')
        prod = self.project(item, 'production')
        with self.assertRaisesRegex(ValueError, 'profile and runtime approval'):
            checked_runtime(prod, self.config, self.audits)
        self.audit['production_allowed'] = True
        with self.assertRaisesRegex(ValueError, 'control runtime'):
            control_runtime(self.config, {}, self.audits, production=True)
        self.audit['image_audit_matches'] = 1
        with self.assertRaisesRegex(ValueError, 'additional audit matches'):
            checked_runtime(prod, self.config, self.audits)
        self.audit['image_audit_matches'] = 0
        self.assertEqual(checked_runtime(prod, self.config, self.audits), IMAGE)
        with self.assertRaisesRegex(ValueError, 'outside assigned environment'):
            checked_runtime(self.project(self.exception(), 'production'), self.config, self.audits)

        old = item | {'bindings': {'runtime': self.runtime}}
        old['request_sha256'] = fingerprint('security_exception', old['request'], old['bindings'])
        self.audit['production_security_exception_sha256'] = old['request_sha256']
        with self.assertRaisesRegex(ValueError, 'Uncovered'):
            checked_runtime(self.project(old, 'production'), self.config, self.audits)

    def test_gitops_keeps_unapproved_exception_out_of_dev_resource_layout(self):
        item = self.exception()
        project = self.project(item)
        manifest = {'project_id': PROJECT, 'enabled': True}
        workflow = {
            'ROOT': self.root, 'authority': lambda: self.config, 'load_manifests': lambda: [manifest],
            'project_binding': lambda _: project, 'generate': lambda *a, **k: {'projects': [project]},
            'prepare_source': lambda _: self.root / 'snapshot', 'check_repository': lambda *a: None,
            'source': lambda *a: '', 'check_project': lambda *a, **k: [], 'fetch_request': lambda *a: None,
            'inputs_digest': lambda *a: 'fingerprint', 'write_artifacts': lambda projects, *a: {'projects': projects},
            'envelope': lambda p, commit, path, value: next(v for v in p['resource_envelopes'] if v['path'] == path),
            'approved_decision': lambda request: {'decision': 'approve'} if request['kind'] == 'runtime' else None,
        }
        with patch.multiple(deploy, **workflow), patch('deployment_requests.verify_promotion', return_value=None):
            result = deploy.prepare(self.root / 'preview', receipt={})
        selected=result['index']['projects'][0]
        self.assertTrue(selected['enabled'])
        self.assertNotIn(item['request_sha256'], selected['deployment_resource_hashes'])
        self.assertIn(item, selected['resource_envelopes'])
        self.assertEqual(result['deferred_projects'], {})

    def test_dev_tasks_require_exact_grant_expiry_and_dag_scope(self):
        item = self.exception()
        requirement = {'kind': item['kind'], 'id': item['id'], 'request_sha256': item['request_sha256'], 'required_by': [DAG]}
        project = self.project(item) | {'resource_requirements': [requirement]}
        grant = {'status': 'VERIFIED', 'project_id': PROJECT, 'environment': 'development',
                 'request_sha256': item['request_sha256'], 'expires_at': EXPIRES}
        key = f'{PROJECT}:security_exception:{item["id"]}'
        now = datetime(2026, 12, 16, tzinfo=UTC)
        self.assertEqual(pending_resources(DAG, project, {}, now), [requirement])
        self.assertEqual(pending_resources(DAG, project, {'resources': {key: grant}}, now), [])
        self.assertEqual(pending_resources(PROJECT + '.sample.outside', project, {'resources': {key: grant}}, now), [requirement])
        for mismatch in ({'expires_at': None}, {'expires_at': '2020-01-01T00:00:00Z'},
                         {'environment': 'production'}, {'request_sha256': '0' * 64}, {'status': 'REJECTED'}):
            with self.subTest(mismatch=mismatch):
                self.assertEqual(pending_resources(DAG, project, {'resources': {key: grant | mismatch}}, now), [requirement])
