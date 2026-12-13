"""Catalogue and gating tests with explicit synthetic evidence, no live publication."""

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import deployment_requests as requests
import gitops_deploy as deploy

from validation.evidence import CHECKS, markdown, report, requirements, static_checks


class EvidenceTests(unittest.TestCase):
    def setUp(self):
        self.manifest = {
            "project_id": "wave",
            "environment": "development",
            "branch": "air-dev",
            "commit_sha": "a" * 40,
        }
        self.inputs = {
            "revision": "b" * 40,
            "run": "200",
            "runtime": "sha256:" + "c" * 64,
            "fingerprint": "plan",
        }
        self.components = ["airflow"]
        self.proofs = {
            k: "fixture-" + k
            for checks in requirements("production", ["airflow", "dbt", "dlt"]).values()
            for k in checks
        }

    def matrix(self, **kwargs):
        return report(
            self.manifest, self.components, self.proofs, **(self.inputs | kwargs)
        )

    def test_consumers_profiles_and_post(self):
        dev = self.matrix()
        self.assertTrue(dev["pre_ready"])
        self.assertEqual(dev["counts"], {"PENDING": 5, "PASS": 10, "NOT_APPLICABLE": 2})
        self.assertEqual(self.matrix(post=True)["status"], "PASS")
        self.manifest.update(
            project_id="storm", environment="production", branch="main"
        )
        self.components += ["dbt", "dlt"]
        prd = self.matrix(post=True)
        self.assertEqual(prd["counts"], {"PASS": 17})
        del self.proofs["integration"]
        self.assertFalse(self.matrix()["pre_ready"])
        for matrix in [dev, prd]:
            self.assertEqual(len(matrix["checks"]), 17)
            self.assertEqual([r["id"] for r in matrix["checks"]], list(CHECKS))
            self.assertEqual(
                markdown(matrix).count("| ID | Check | Estado | Evidência |"), 2
            )
            for row in matrix["checks"]:
                self.assertIn(row["id"], markdown(matrix))

    def test_omissions_scope_and_spoofing(self):
        for key in ["origin", "runtime", "unit", "approval", "providers", "resources"]:
            for bad in (
                None,
                "",
                "PASS",
                "APPROVED_EXCEPTION",
                "WARNING",
                "NOT_APPLICABLE",
                {"expires": "2000-01-01"},
            ):
                with patch.dict(self.proofs, {key: bad, "PRE-01": "PASS"}):
                    self.assertFalse(self.matrix()["pre_ready"])
        self.assertFalse(self.matrix(runtime=None)["pre_ready"])
        self.assertFalse(self.matrix(pending={"PRE-11"})["pre_ready"])
        self.assertEqual(self.matrix(failures=["EXEC-01"])["status"], "FAIL")
        with self.assertRaises(ValueError):
            self.matrix(failures=["OTHER"])
        for key in ["configuration", "admission", "effective_isolation", "continuity"]:
            with patch.dict(self.proofs, {key: None}):
                self.assertNotEqual(self.matrix(post=True)["status"], "PASS")
        self.assertFalse(
            static_checks([{"requirement": "CONTRACT-01", "status": "PASS"}])[0]
        )
        before = self.matrix()["input_sha256"]
        for changes in [
            {"revision": "f" * 40},
            {"fingerprint": "policy2"},
            {"runtime": "sha256:" + "1" * 64},
        ]:
            self.assertNotEqual(self.matrix(**changes)["input_sha256"], before)
        self.manifest["commit_sha"] = "e" * 40
        self.assertNotEqual(self.matrix()["input_sha256"], before)

    def test_summary_json_and_dedup(self):
        with (
            patch.object(requests, "gh") as gh,
            patch.object(requests, "pages", return_value=[]) as pages,
        ):
            requests.publish_report("team/manager", 42, self.matrix())
            body = gh.call_args.args[2]["body"]
            self.assertEqual(
                json.loads(body.split("```json\n")[1].split("\n```")[0]), self.matrix()
            )
            pages.return_value = [{"body": body, "user": {"login": requests.BOT}}]
            requests.publish_report("team/manager", 42, self.matrix(run="201"))
            gh.assert_called_once()

    def test_missing_evidence_stops_rollout_and_persists_result(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (folder / "validation.json").write_text('{"image":"id"}')
        request = {
            "manifest": self.manifest,
            "components": self.components,
            "proofs": {},
        }
        plan = {
            "requests": {"wave": request},
            "index": {
                "projects": [
                    {"id": "wave", "enabled": True, "environment": "development"}
                ]
            },
            "runtime_image": self.inputs["runtime"],
            "pending": [],
            "fingerprint": "plan",
        }
        with self.assertRaisesRegex(RuntimeError, "Incomplete mandatory"):
            deploy.rollout_checks(plan, [], self.inputs["revision"], folder)
        result = json.loads((folder / "validation.json").read_text())
        self.assertEqual(result["image"], "id")
        self.assertFalse(result["deployment_checks"]["wave"]["pre_ready"])

    def test_isolated_unit_command_no_empty_success(self):
        import subprocess

        from validation.dags.parse import UNIT, isolated

        temp = Path(self.enterContext(tempfile.TemporaryDirectory()))
        tests = temp / "tests/unit"
        tests.mkdir(parents=True)
        for text, expected in [
            (None, False),
            ("self.skipTest('later')", False),
            ("self.fail()", False),
            ("self.assertTrue(True)", True),
        ]:
            if text:
                (tests / "test_synthetic.py").write_text(
                    "import unittest\nclass Test(unittest.TestCase):\n    def test_one(self): "
                    + text
                    + "\n"
                )
            result = subprocess.run(
                ["bash", "-c", UNIT.replace("/candidate/airflow", str(temp))],
                capture_output=True,
                check=False,
                timeout=10,
            )
            self.assertEqual(result.returncode == 0, expected)
        with patch("validation.dags.parse.subprocess.run") as run:
            isolated(temp, "candidate", UNIT)
            args = run.call_args.args[0]
            self.assertEqual(args[args.index("--network") + 1], "none")
            self.assertIn("--read-only", args)
            self.assertNotIn("/var/run/docker.sock", " ".join(args))
            self.assertTrue(run.call_args.kwargs["capture_output"])
