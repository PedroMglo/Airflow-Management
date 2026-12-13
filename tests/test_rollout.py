"""GitOps driver tests with simulated Airflow, Docker and GitHub."""

import json
import sys
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

from jsonschema import Draft202012Validator

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import gitops_deploy as deploy


class RolloutTests(unittest.TestCase):
    def setUp(self):
        self.runtime = {
            "kind": "runtime",
            "id": "approved",
            "bindings": {"dependencies_sha256": "lock"},
            "request": {"runtime": {"image": "img"}},
        }
        self.project = {
            "id": "alpha",
            "enabled": True,
            "environment": "development",
            "commit": "b" * 40,
            "runtime_id": "approved",
            "resource_envelopes": [self.runtime],
            "requirements_lock_sha256": "lock",
            "resource_requirements": [],
        }
        self.config = {
            "project_profiles": {"alpha": "group"},
            "execution_profiles": {
                "group": {
                    "trusted_projects": ["alpha"],
                    "runtime_image": "img",
                    "production_enabled": False,
                }
            },
        }
        self.audit = {
            "img": {
                "dependencies_sha256": "lock",
                "audit_findings": [],
                "production_allowed": False,
            }
        }

    def test_runtime_cannot_be_omitted_substituted_or_promoted(self):
        check = deploy.checked_runtime
        self.assertEqual(check(self.project, self.config, self.audit), "img")
        for change in [
            {"resource_envelopes": []},
            {"environment": "production"},
            {"runtime_id": "other"},
            {"requirements_lock_sha256": "unreviewed"},
        ]:
            with self.assertRaises(ValueError):
                check(self.project | change, self.config, self.audit)
        self.audit["img"]["audit_findings"] = [
            {"name": "example", "version": "1", "advisory_ids": ["A"]}
        ]
        with self.assertRaises(ValueError):
            check(self.project, self.config, self.audit)
        exception = {
            "environment": "conformance",
            "runtime_id": "approved",
            "artifact": "pkg:pypi/example@1",
            "expires_at": "2099-12-01T00:00:00Z",
            "advisory_ids": ["A"],
            "policy_id": "DEPS-SECURITY",
        }
        self.project["resource_envelopes"].append(
            {"kind": "security_exception", "request": {"security_exception": exception}}
        )
        with self.assertRaises(ValueError):
            check(self.project, self.config, self.audit)
        self.project["environment"] = "conformance"
        self.assertEqual(check(self.project, self.config, self.audit), "img")

        for invalid in ("2000-01-01T00:00:00Z", "2099-12-01T00:00:00", None):
            exception["expires_at"] = invalid
            with self.assertRaises(ValueError):
                check(self.project, self.config, self.audit)

    def test_branch_matrix(self):
        schema = Draft202012Validator(
            json.loads((ROOT / "contracts/v1/deployment.schema.json").read_text())
        )
        base = {
            "contract_version": 1,
            "repository": "owner/alpha",
            "project_id": "alpha",
            "commit_sha": "b" * 40,
            "bundle_path": "airflow",
            "enabled": True,
        }
        for env, branch in [
            ("development", "air-dev"),
            ("production", "main"),
            ("conformance", "airflow"),
        ]:
            for candidate in ("air-dev", "main", "airflow"):
                self.assertEqual(
                    schema.is_valid(base | {"environment": env, "branch": candidate}),
                    candidate == branch,
                )

    def test_resource_scope_and_missing_grant(self):
        self.project["resource_requirements"] = [
            {"kind": "runtime", "id": "approved", "request_sha256": "abc"}
        ]
        states = {"resources": {"other:runtime:old": {"status": "REVOKED"}}}
        with self.assertRaises(RuntimeError):
            deploy.verify_resources(self.project, states)
        grant = {"status": "VERIFIED", "request_sha256": "other"}
        states["resources"]["alpha:runtime:approved"] = grant
        with self.assertRaises(RuntimeError):
            deploy.verify_resources(self.project, states)
        grant["request_sha256"] = "abc"
        deploy.verify_resources(self.project, states)

    def test_pagination_and_drift(self):
        calls = []

        def api(path):
            calls.append(path)
            offset = int(path.split("offset=")[1].split("&")[0])
            return {
                "total_entries": 101,
                "dags": [
                    {"dag_id": str(i), "bundle_version": "B"}
                    for i in range(offset, min(offset + 100, 101))
                ],
            }

        receipt = {
            "status": "PASS",
            "runtime_image": "img",
            "fingerprint": "f",
            "observed_versions": {"100": "B"},
        }
        self.assertTrue(deploy.matches_receipt(receipt, receipt, api))
        self.assertEqual(len(calls), 2)
        receipt["observed_versions"]["100"] = "A"
        self.assertFalse(deploy.matches_receipt(receipt, receipt, api))
        with self.assertRaises(RuntimeError):
            deploy.list_dags(lambda path: {"total_entries": 2, "dags": []})

    def test_failed_rollout_vs_post_commit_failure(self):
        for failure in ("worker", "resume", "notification"):
            with (
                self.subTest(failure=failure),
                tempfile.TemporaryDirectory() as temp,
                ExitStack() as stack,
            ):
                root = Path(temp)
                local = root / ".local"
                output = local / "deployments/new"
                (output / "previous").mkdir(parents=True)
                (local / "generated").mkdir()
                (local / "generated/airflow.cfg").write_text("old")
                (output / "previous/airflow.cfg").write_text("old")
                (output / "airflow.cfg").write_text("new")
                current = local / "deployments/current.json"
                current.write_text('{"status":"PASS","fingerprint":"old"}')
                plan = {
                    # Existing conformance lane exercises rollback independently of the v2 gate.
                    "index": {"projects": [self.project | {"environment": "conformance"}]},
                    "fingerprint": "new",
                    "runtime_image": "img",
                    "snapshots": {"alpha": str(root / "source")},
                    "pending": [],
                }
                patches = {
                    "reviewed_main": "head",
                    "prepare": plan,
                    "build": "new",
                    "authority": {"repository": "org/manager"},
                    "validate_candidate": [
                        {"project_id": "alpha", "dag_ids": ["alpha.job.run"]}
                    ],
                    "capture": output / "previous/compose.json",
                    "reconcile": {"resources": {}},
                    "command": "",
                    "client": None,
                    "compose": None,
                    "gh": None,
                }
                stack.enter_context(patch.object(deploy, "ROOT", root))
                stack.enter_context(patch.dict(deploy.os.environ))
                mocks = {
                    k: stack.enter_context(patch.object(deploy, k, return_value=v))
                    for k, v in patches.items()
                }
                mocks["command"].side_effect = [
                    "",
                    '[{"Config":{"Image":"redis@sha256:abc"}}]',
                ]

                def api(path, *args):
                    if "dagRuns" in path:
                        return {"total_entries": 0}
                    return {
                        "total_entries": 1,
                        "dags": [
                            {
                                "dag_id": "alpha.job.run",
                                "is_paused": False,
                                "bundle_version": "b" * 40,
                            }
                        ],
                    }

                mocks["client"].return_value = api
                if failure == "worker":
                    mocks["compose"].side_effect = [
                        None,
                        None,
                        RuntimeError("worker"),
                        None,
                    ]
                elif failure == "resume":
                    stack.enter_context(
                        patch.object(
                            deploy, "restore_pauses", side_effect=RuntimeError("resume")
                        )
                    )
                else:
                    mocks["gh"].side_effect = RuntimeError("notification")
                with self.assertRaisesRegex(RuntimeError, failure):
                    deploy.apply(output)
                if failure == "resume":
                    self.assertEqual(
                        json.loads(current.read_text())["status"], "RESUMING"
                    )
                version = "old" if failure == "worker" else "new"
                self.assertEqual(
                    json.loads(current.read_text())["fingerprint"], version
                )
                self.assertEqual((local / "generated/airflow.cfg").read_text(), version)
                self.assertEqual(
                    (output / "failure.json").exists(), failure == "worker"
                )

    def test_idle_worker_preserves_operational_grants_before_rollout(self):
        import reconcile_workflow as workflow

        old = self.project | {
            "commit": "a" * 40,
            "resource_envelopes": [{"kind": "runtime"}],
        }
        with ExitStack() as stack:
            stack.enter_context(patch.dict(deploy.os.environ))
            for fn, result in [
                ("reviewed_main", "head"),
                ("load_manifests", [{"environment": "conformance"}]),
                ("project_binding", self.project),
                ("client", lambda path: {"total_entries": 0}),
                ("command", json.dumps({"projects": [old]})),
            ]:
                stack.enter_context(patch.object(workflow, fn, return_value=result))
            stack.enter_context(
                patch(
                    "resource_provisioning.inspect_worker",
                    return_value=({}, {"Id": "worker"}),
                )
            )
            stack.enter_context(
                patch.object(
                    workflow, "prepare_source", side_effect=["candidate", "effective"]
                )
            )
            reconcile = stack.enter_context(patch.object(workflow, "reconcile"))
            self.assertEqual(
                workflow.run()["projects"][0]["status"], "AWAITING_ROLLOUT"
            )
            reconcile.assert_called_once_with(
                "alpha", old["commit"], "effective", effective_project=old
            )
