import copy
import hashlib
import json
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from validation import evidence
from validation.consumer_standard import propose, render
from validation.governance import load
from validation.observability import (
    EVIDENCE,
    PROFILE,
    ObservationError,
    validate_observations,
)
from validation.project import check_project

ROOT = Path(__file__).resolve().parents[1]
EXAMPLES = ROOT / "templates/project/contract-examples/observability"
PROJECT = "mesh-fixture"
OPERATIONS = load((EXAMPLES / "observability.yml.example").read_text())["operations"]
TRACE = json.loads((EXAMPLES / "events.json.example").read_text())


class ObservationTests(unittest.TestCase):
    def test_reference_trace(self):
        validate_observations(TRACE, OPERATIONS, PROJECT)

    def test_rejects_nonconforming_trace(self):
        for index, field, invalid in (
            (0, "payload", {"private": "do-not-print-fixture"}),
            (0, "severity", "raw exception"),
            (0, "observed_at", "2026-02-31T10:00:01Z"),
        ):
            with self.subTest(field=field):
                rows = copy.deepcopy(TRACE)
                rows[index][field] = invalid
                with self.assertRaises(ObservationError) as context:
                    validate_observations(rows, OPERATIONS, PROJECT)
                self.assertNotIn("do-not-print", str(context.exception))

    def test_unknown_count_and_asset_no_op_have_explicit_contracts(self):
        rows = copy.deepcopy(TRACE)
        rows[1]["event"]["counts"]["inserted"] = 0
        with self.assertRaisesRegex(ObservationError, "consumer-observation"):
            validate_observations(rows, OPERATIONS, PROJECT)
        rows = copy.deepcopy(TRACE)
        rows[11]["event"]["asset_id"] = "mesh-fixture.inventory.ready"
        with self.assertRaisesRegex(ObservationError, "consumer-observation"):
            validate_observations(rows, OPERATIONS, PROJECT)
        rows = copy.deepcopy(TRACE)
        rows[7]["event"]["publication_id"] = rows[3]["event_id"]
        with self.assertRaisesRegex(ObservationError, "committed publication"):
            validate_observations(rows, OPERATIONS, PROJECT)

    def test_revision_and_quality_bindings(self):
        for key, value in (
            ("input_sha256", "d" * 64),
            ("validation_id", TRACE[2]["event_id"]),
        ):
            with self.subTest(key=key):
                rows = copy.deepcopy(TRACE)
                rows[5]["event"][key] = value
                with self.assertRaisesRegex(ObservationError, "prior PASS"):
                    validate_observations(rows, OPERATIONS, PROJECT)

    def test_retry_cannot_repeat_an_asset_or_committed_load(self):
        rows = copy.deepcopy(TRACE)
        rows[8]["event"]["state"] = "emitted"
        with self.assertRaisesRegex(ObservationError, "emitted twice"):
            validate_observations(rows, OPERATIONS, PROJECT)
        rows = copy.deepcopy(TRACE)
        rows[-1]["event"]["operation_id"] = rows[1]["event"]["operation_id"]
        with self.assertRaisesRegex(ObservationError, "committed write"):
            validate_observations(rows, OPERATIONS, PROJECT)


class ObservationGateTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.defaults = render(
            PROJECT, "example/mesh-fixture", "development", ["airflow"]
        )
        propose(self.root, self.defaults, apply=True)
        self.bundle = self.root / "airflow"

    def check(self, **kwargs):
        results = check_project(self.root, **kwargs)
        return next(row for row in results if row["requirement"] == "OBS-01")

    def install_examples(self):
        shutil.copyfile(EXAMPLES / "observability.yml.example", self.bundle / PROFILE)
        evidence_file = self.bundle / EVIDENCE
        evidence_file.parent.mkdir(parents=True)
        shutil.copyfile(EXAMPLES / "events.json.example", evidence_file)
        return evidence_file

    def test_new_and_existing_projects_follow_same_update(self):
        profile = self.bundle / PROFILE
        self.assertEqual(self.check()["status"], "N/A")
        profile.unlink()
        self.assertEqual(self.check()["status"], "FAIL")
        manifest = self.bundle / "project.yml"
        manifest.write_text(
            manifest.read_text().replace("observability_version: 1\n", "")
        )
        legacy = manifest.read_bytes()
        self.assertEqual(self.check()["status"], "N/A")
        self.assertEqual(self.check(observability_version=1)["status"], "FAIL")
        self.assertIn(
            str(Path("airflow") / PROFILE),
            propose(self.root, self.defaults, update=True),
        )
        self.assertFalse(profile.exists())
        propose(self.root, self.defaults, update=True, apply=True)
        self.assertEqual(manifest.read_bytes(), legacy)
        self.assertEqual(self.check(observability_version=1)["status"], "N/A")

    def test_manager_admission_fails_when_evidence_is_missing_or_invalid(self):
        trace = self.install_examples()
        proof, failures = evidence.static_checks(
            check_project(self.root, observability_version=1)
        )
        self.assertFalse(failures)
        self.assertIn("OBS-01", proof["contracts"])
        trace.write_text('{"private-fixture": "do-not-print", "private-fixture": 1}')
        result = self.check(observability_version=1)
        self.assertEqual(result["status"], "FAIL")
        self.assertNotIn("private-fixture", result["reason"])
        proof, failures = evidence.static_checks(
            check_project(self.root, observability_version=1)
        )
        self.assertIn("OBS-01", failures)
        self.assertNotIn("contracts", proof)
        trace.unlink()
        self.assertEqual(self.check(observability_version=1)["status"], "FAIL")

    def test_published_product_cannot_declare_an_empty_profile(self):
        products = self.bundle / "data-products"
        products.mkdir()
        (products / "inventory.yml").write_text(
            "id: mesh-fixture.home-inventory\nstatus: published\n"
        )
        self.assertEqual(self.check()["status"], "FAIL")
        self.install_examples()
        self.assertEqual(self.check()["status"], "PASS")

    def test_harness_update_requires_a_reviewed_predecessor(self):
        skill = Path(".agents/skills/lineage/SKILL.md")
        managed = render(
            PROJECT,
            "example/mesh-fixture",
            "development",
            ["airflow"],
            include_harness=True,
        )
        propose(self.root, managed, update=True, apply=True)
        original = (self.root / skill).read_bytes()
        predecessor = original + b"\nPrevious stock guidance.\n"
        (self.root / skill).write_bytes(predecessor)
        with patch.dict(
            "validation.consumer_standard.PREVIOUS_HARNESS",
            {skill.as_posix(): hashlib.sha256(predecessor).hexdigest()},
        ):
            self.assertEqual(
                propose(self.root, managed, update=True, apply=True), [skill.as_posix()]
            )
        (self.root / skill).write_bytes(original + b"\nProject customization.\n")
        with self.assertRaisesRegex(ValueError, "unknown origin"):
            propose(self.root, managed, update=True, apply=True)
