"""Production scope of the immutable Casa exception and independent audit gates."""
import copy
import json
import sys
import unittest
from datetime import UTC, datetime
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
sys.path.insert(0, str(ROOT / "infrastructure/airflow"))
from resource_gate import pending_resources
from runtime_policy import checked_runtime

from validation.governance import bindings, fingerprint, load, validate

IMAGE = "sha256:e873bf1173b10742ac88dce714282566af49cc740daaad1b3e280661e7447965"
LOCK = "c5c4b68adad785a33ef8dba06bdae081bea00c0666f87a4dc7498bbb74bfdb4c"
REQUEST = "a54a88b6c48f84873da0c59eded8d67c51eeea719a76821ab74f26340bd2fab9"
CONTRACT = ROOT / "fixtures/legacy-conformance/security-exceptions/casa_orjson_production_v2.yml"
REVIEW_TIME = datetime(2026, 12, 14, tzinfo=UTC)


class ProductionSecurityExceptionTests(unittest.TestCase):
    def setUp(self):
        time = self.enterContext(patch("runtime_policy.datetime", wraps=datetime))
        time.now.return_value = REVIEW_TIME
        request = load(CONTRACT.read_text())
        self.runtime = request["security_exception"]["runtime_id"]
        self.project_id = request["request"]["project_id"]
        resolution = bindings(
            "security_exception", request, None,
            {self.runtime: {"image": IMAGE, "dependencies_sha256": LOCK}},
        )
        self.assertEqual(validate("security_exception", request, CONTRACT.name, self.project_id,
                                  manager=True, now=REVIEW_TIME), [])
        self.assertEqual(fingerprint("security_exception", request, resolution), REQUEST)
        self.waiver = {
            "kind": "security_exception",
            "environment": "production",
            "project_id": self.project_id,
            "request": request,
            "request_sha256": REQUEST,
            "bindings": resolution,
        }
        self.project = {
            "id": self.project_id, "runtime_id": self.runtime, "environment": "production",
            "components": ["airflow", "dlt", "dbt"], "requirements_lock_sha256": LOCK,
            "resource_envelopes": [{
                "kind": "runtime", "id": self.runtime,
                "request": {"runtime": {"image": IMAGE}},
                "bindings": {"dependencies_sha256": LOCK},
            }, self.waiver],
        }
        self.config = {
            "project_profiles": {self.project_id: "dedicated"},
            "execution_profiles": {
                "dedicated": {"trusted_projects": [self.project_id], "production_enabled": True},
            },
        }
        self.audit = json.loads((ROOT / "policies/runtime-images.json").read_text())["images"]

    def test_published_audit_still_blocks_until_independent_findings_are_dispositioned(self):
        with self.assertRaisesRegex(ValueError, "profile and runtime approval"):
            checked_runtime(self.project, self.config, self.audit)
        self.audit[IMAGE]["production_allowed"] = True
        with self.assertRaisesRegex(ValueError, "additional audit matches"):
            checked_runtime(self.project, self.config, self.audit)

    def test_exact_contract_does_not_cover_scope_drift_missing_exception_or_other_findings(self):
        # Exercise only exception matching, with independent gates satisfied in this fixture.
        self.audit[IMAGE].update(production_allowed=True, image_audit_matches=0)
        self.assertEqual(checked_runtime(self.project, self.config, self.audit), IMAGE)
        for override in (
            {"request_sha256": "0" * 64},
            {"project_id": "unregistered"},
            {"environment": "conformance"},
            {"bindings": {"runtime": {"image": IMAGE, "dependencies_sha256": "0" * 64}}},
        ):
            project = self.project | {
                "resource_envelopes": [self.project["resource_envelopes"][0], self.waiver | override],
            }
            with self.subTest(override=override), self.assertRaisesRegex(ValueError, "Uncovered"):
                checked_runtime(project, self.config, self.audit)
        project = self.project | {"resource_envelopes": self.project["resource_envelopes"][:1]}
        with self.assertRaisesRegex(ValueError, "Uncovered"):
            checked_runtime(project, self.config, self.audit)
        self.audit[IMAGE]["audit_findings"].append(
            {"name": "another-package", "version": "1", "advisory_ids": ["review-required"]},
        )
        with self.assertRaisesRegex(ValueError, "Uncovered"):
            checked_runtime(self.project, self.config, self.audit)

    def test_expired_contract_remains_blocked_after_independent_audit_clearance(self):
        self.audit[IMAGE].update(production_allowed=True, image_audit_matches=0)
        waiver = copy.deepcopy(self.waiver)
        waiver["request"]["security_exception"]["expires_at"] = "2026-12-13T23:59:59Z"
        self.project["resource_envelopes"][-1] = waiver
        with self.assertRaisesRegex(ValueError, "Expired"):
            checked_runtime(self.project, self.config, self.audit)

    def test_native_task_gate_requires_the_named_dag_and_a_still_valid_grant(self):
        value = self.waiver["request"]["security_exception"]
        required_by = self.waiver["request"]["request"]["required_by"]
        resource = {
            "id": value["id"], "kind": "security_exception",
            "required_by": required_by, "request_sha256": REQUEST,
        }
        project = self.project | {"resource_requirements": [resource]}
        key = f"{self.project_id}:security_exception:{value['id']}"
        grant = {
            "status": "VERIFIED", "request_sha256": REQUEST,
            "project_id": self.project_id, "environment": "production",
            "expires_at": value["expires_at"],
        }
        self.assertEqual(pending_resources(required_by[0], project, {}, REVIEW_TIME), [resource])
        self.assertEqual(pending_resources(required_by[0], project, {"resources": {key: grant}},
                                           REVIEW_TIME), [])
        self.assertEqual(pending_resources(f"{self.project_id}.unreviewed", project,
                                           {"resources": {key: grant}}, REVIEW_TIME), [resource])
        self.assertEqual(pending_resources(required_by[0], project, {"resources": {key: grant}},
                                           datetime(2026, 12, 21, tzinfo=UTC)), [resource])
