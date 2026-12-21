"""Scoped native runtime metadata; no Airflow, Docker, credentials or network."""

import copy
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import deployments
import gitops_deploy as deploy
from runtime_parameters import NATIVE_FIELDS, normalized_parameters
from workload import variables


class RuntimeParameterTests(unittest.TestCase):
    def setUp(self):
        self.manifest = {
            "contract_version": 1,
            "project_id": "example",
            "repository": "owner/example",
            "branch": "air-dev",
            "commit_sha": "a" * 40,
            "bundle_path": "airflow",
            "environment": "development",
            "enabled": True,
        }
        self.binding = {
            "repository_slug": "owner/example",
            "deployment_environments": ["development", "production"],
            "components": ["airflow"],
            "runtime_id": "approved",
            "git_conn_id": "example_git",
        }
        self.project = {
            "id": "example",
            "enabled": True,
            "components": ["airflow"],
            "runtime_id": "approved",
            "environment": "development",
            "git_conn_id": "example_git",
            "repository": "git@github.com:owner/example.git",
        }
        self.policy = {
            "project_profiles": {"example": "example"},
            "execution_profiles": {
                "example": {
                    "service": "worker-example",
                    "queue": "example",
                    "scope": "project",
                    "trusted_projects": ["example"],
                }
            },
        }

    def bound(self, environment="development"):
        registry = {"schema": 1, "projects": {"example": self.binding}}
        with patch.object(deployments, "_read_json", return_value=registry):
            return deployments.project_binding(
                self.manifest | {"environment": environment}
            )

    def test_explicit_environment_selection_never_inherits(self):
        self.binding["environments"] = {
            "dev": {"runtime_parameters": {"publication": {"enabled": False}}},
            "prd": {"runtime_parameters": {"publication": {"enabled": True}}},
        }
        dev, prd = self.bound(), self.bound("production")
        self.assertFalse(
            json.loads(variables([dev])["example_runtime"])["publication"]["enabled"]
        )
        self.assertTrue(
            json.loads(variables([prd])["example_runtime"])["publication"]["enabled"]
        )
        del self.binding["environments"]["prd"]["runtime_parameters"]
        self.assertNotIn("runtime_parameters", self.bound("production"))
        self.assertNotIn(
            "publication",
            json.loads(variables([self.bound("production")])["example_runtime"]),
        )
        self.binding["environments"]["prd"]["runtime_parameters"] = {"edition": "prd"}
        del self.binding["environments"]["dev"]["runtime_parameters"]
        self.assertNotIn("runtime_parameters", self.bound())
        self.binding["runtime_parameters"] = {"publication": {"enabled": True}}
        for selected in ("development", "production"):
            with (
                self.subTest(selected=selected),
                self.assertRaisesRegex(ValueError, "explicit dev/prd"),
            ):
                self.bound(selected)

    def test_default_bytes_and_normalized_namespace_are_preserved(self):
        legacy = '{"runtime_id": "approved", "environment": "development"}'
        self.assertEqual(variables([self.project]), {"example_runtime": legacy})
        self.assertEqual(
            variables([self.project | {"runtime_parameters": {}}]),
            {"example_runtime": legacy},
        )
        self.assertEqual(
            deploy.runtime_signature(self.project),
            deploy.runtime_signature(self.project | {"runtime_parameters": {}}),
        )
        self.assertNotIn("runtime_parameters", self.bound())
        with self.assertRaises(ValueError):
            deployments.validate_manifest(
                self.manifest | {"runtime_parameters": {"edition": "consumer"}}
            )
        with self.assertRaisesRegex(ValueError, "Duplicate runtime variable"):
            variables(
                [
                    self.project | {"id": "one-project"},
                    self.project | {"id": "one_project"},
                ]
            )
        self.assertEqual(variables([self.project | {"enabled": False}]), {})

    def test_native_and_authority_fields_are_rejected_at_every_depth(self):
        keys = NATIVE_FIELDS | {
            "credentials",
            "api_token",
            "sslkey",
            "connection_id",
            "allowed_pools",
            "lease",
            "approved",
            "grant",
            "network",
            "host",
            "command",
            "output_path",
        }
        for key in keys:
            for value in ({key: "injected"}, {"publication": {key: "injected"}}):
                with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                    normalized_parameters(value)
                with self.assertRaises(ValueError):
                    variables([self.project | {"runtime_parameters": value}])

    def test_non_json_unbounded_and_executable_values_fail_closed(self):
        invalid = [
            None,
            [],
            "text",
            {1: True},
            {"Upper": True},
            {"bad-name": True},
            {"v": float("nan")},
            {"v": float("inf")},
            {"v": 10**400},
            {"v": object()},
            {"v": (1, 2)},
            {"v": "x" * 257},
            {"v": [1] * 33},
            {"v": {"a": {"b": {"c": {"d": 1}}}}},
            {"v": {f"k{i}": 1 for i in range(33)}},
            {"v": "../other"},
            {"v": "/tmp/config"},
            {"v": "C:\\config"},
            {"v": "https://example.invalid"},
            {"v": "$(id)"},
            {"v": "python -c code"},
            {"v": "{{ expression }}"},
            {"v": "line\nbreak"},
            {f"k{i}": "x" * 256 for i in range(32)},
            {
                "a": {f"k{i}": 1 for i in range(32)},
                "b": {f"k{i}": 1 for i in range(32)},
            },
            {"a": [list(range(32)) for _ in range(8)]},
        ]
        for value in invalid:
            with self.subTest(value=type(value)), self.assertRaises(ValueError):
                normalized_parameters(value)
        self.binding["environments"] = {
            "dev": {"runtime_parameters": {"host": "other"}}
        }
        with self.assertRaises(ValueError):
            self.bound()

    def test_metadata_is_copied_deterministically_without_authorizing_resources(self):
        value = {
            "publication": {
                "max_rows": 20,
                "enabled": False,
                "labels": ["v1.0", None, 1.5],
                "stream_id": "00000000-0000-0000-0000-000000000001",
            }
        }
        original = copy.deepcopy(value)
        result = normalized_parameters(value)
        self.assertEqual(result, value)
        result["publication"]["labels"].append("new")
        self.assertEqual(value, original)
        runtime = json.loads(
            variables([self.project | {"runtime_parameters": value}])["example_runtime"]
        )
        self.assertEqual(
            runtime, {"runtime_id": "approved", "environment": "development"} | value
        )
        reordered = {"z": 1, "a": 2}
        self.assertEqual(
            variables([self.project | {"runtime_parameters": reordered}]),
            variables([self.project | {"runtime_parameters": {"a": 2, "z": 1}}]),
        )

    def test_parameter_change_drains_the_existing_worker_group(self):
        previous = self.project | {
            "runtime_parameters": {"publication": {"enabled": False}}
        }
        desired = self.project | {
            "runtime_parameters": {"publication": {"enabled": True}}
        }
        receipt = {"image": "same", "projects": [previous]}
        with patch.object(deploy, "authority", return_value=self.policy):
            scope = deploy.rollout_scope(
                {"index": {"projects": [desired]}}, receipt, "same"
            )
        self.assertFalse(scope["platform_change"])
        self.assertEqual(scope["drain_projects"], ["example"])
        self.assertEqual(scope["worker_services"], ["worker-example"])
        self.assertNotEqual(
            deploy.runtime_signature(previous), deploy.runtime_signature(desired)
        )
        self.assertEqual(
            deploy.runtime_signature(desired),
            deploy.runtime_signature(copy.deepcopy(desired)),
        )
        # Python considers True == 1: the signature must retain JSON type identity.
        numeric = self.project | {"runtime_parameters": {"publication": {"enabled": 1}}}
        self.assertNotEqual(
            deploy.runtime_signature(desired), deploy.runtime_signature(numeric)
        )

    def test_equal_python_values_still_change_and_drain_the_real_rollout(self):
        model = {"services": {"worker-example": {"image": "same"}}}
        with tempfile.TemporaryDirectory() as temp:
            Path(temp, "workloads.json").write_text(json.dumps(model))
            for before, after in ((False, 0), (True, 1), (1, 1.0)):
                previous = self.project | {"runtime_parameters": {"mode": before}}
                desired = self.project | {"runtime_parameters": {"mode": after}}
                self.assertEqual(
                    previous, desired
                )  # The old change detector missed this.
                plan = {
                    "index": {"projects": [desired]},
                    "output": temp,
                    "worker_images": {"worker-example": "same"},
                }
                receipt = {"image": "same", "projects": [previous]}
                with (
                    self.subTest(before=before, after=after),
                    patch.object(deploy, "authority", return_value=self.policy),
                ):
                    scope = deploy.rollout_scope(plan, receipt, "same", model)
                    self.assertEqual(scope["changed_projects"], ["example"])
                    self.assertEqual(scope["drain_projects"], ["example"])
                    self.assertEqual(scope["worker_services"], ["worker-example"])
                    self.assertFalse(scope["platform_change"])
                    self.assertFalse(scope["control_reload"])
                    deferred = deploy.rollout_scope(
                        plan
                        | {
                            "deferred_projects": {"example": {"status": "NOT_VERIFIED"}}
                        },
                        receipt,
                        "same",
                        model,
                    )
                    self.assertEqual(deferred["changed_projects"], [])
                    self.assertEqual(deferred["drain_projects"], [])
                    self.assertEqual(deferred["worker_services"], [])

    def test_existing_native_writer_and_snapshot_restore_parameters(self):
        desired = self.project | {
            "runtime_parameters": {"publication": {"enabled": True}}
        }
        with tempfile.TemporaryDirectory() as temp:
            state = Path(temp) / "state"
            backend = state / "secrets/worker-connections/worker-example"
            folders = [
                state / "secrets/api-connections",
                state / "secrets/native-connections",
                state / "secrets",
                backend,
            ]
            original = {
                "example_runtime": variables([self.project])["example_runtime"],
                "unrelated": "kept",
            }
            for folder in folders:
                folder.mkdir(parents=True, exist_ok=True)
                (folder / "variables.json").write_text(json.dumps(original))
            with (
                patch.object(deploy, "state_root", return_value=state),
                patch.object(deploy, "authority", return_value=self.policy),
                patch("platform_environment.worker_backend", return_value=backend),
            ):
                previous = Path(temp) / "previous"
                deploy.publish_runtime_configuration([desired], previous)
                for folder in folders:
                    actual = json.loads((folder / "variables.json").read_text())
                    self.assertTrue(
                        json.loads(actual["example_runtime"])["publication"]["enabled"]
                    )
                    if folder != folders[0]:
                        self.assertEqual(actual["unrelated"], "kept")
                    self.assertEqual(
                        (folder / "variables.json").stat().st_mode & 0o777, 0o600
                    )
                deploy.restore_runtime_configuration(previous)
                for folder in folders:
                    self.assertEqual(
                        json.loads((folder / "variables.json").read_text()), original
                    )


if __name__ == "__main__":
    unittest.main()
