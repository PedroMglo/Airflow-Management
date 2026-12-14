"""Generate real Compose models using fictitious registrations. No Docker daemon."""

import copy
import json
import shutil
import tempfile
import unittest
from pathlib import Path

from scripts import platform_release as release
from scripts.workload import overlay, variables

ROOT = Path(__file__).resolve().parents[1]
IMAGE = "sha256:" + "b" * 64


class WorkloadTests(unittest.TestCase):
    def setUp(self):
        self.policy = {"volumes": {}, "credential_refs": {}}
        self.alpha = self.project("alpha")
        self.beta = self.project("beta")
        self.beta["components"] = ["airflow"]
        self.beta["resource_envelopes"] = []

    def mount(self, project, name, target, mode, *, physical=None):
        project["resource_envelopes"].append({
            "kind": "access",
            "project_id": project["id"],
            "environment": project["environment"],
            "request": {"access": {"type": "volume", "volume": name, "mount_path": target, "mode": mode}},
        })
        self.policy["volumes"][project["id"]][name] = {
            "name": physical or name, "mount_path": target, "mode": mode,
        }

    def project(self, pid):
        volume = "airflow-management_" + pid + "-state"
        target = "/opt/airflow/project-state/" + pid
        self.policy["volumes"][pid] = {volume: {"mount_path": target, "mode": "rw"}}
        account = {
            "login": pid + "_role",
            "conn_id": pid + "_raw",
            "host": "postgres",
            "schema": pid,
        }
        self.policy["credential_refs"][pid] = {"project_id": pid, **account}
        extra = {
            "sslkey": "/run/project-secrets/" + pid + ".key",
            "sslcert": "/run/project-secrets/" + pid + ".crt",
            "sslrootcert": "/run/project-secrets/ca.crt",
        }
        scope = {"project_id": pid, "environment": "development"}
        return {
            "id": pid,
            "enabled": True,
            "environment": "development",
            "runtime_id": "shared",
            "components": ["airflow", "dlt", "dbt"],
            "runtime": "/opt/airflow/runtimes/dbt",
            "dlt_runtime": "/opt/airflow/runtimes/dlt",
            "dlt_state_dir": target,
            "resource_envelopes": [
                scope
                | {
                    "kind": "access",
                    "request": {
                        "access": {
                            "type": "volume",
                            "volume": volume,
                            "mount_path": target,
                            "mode": "rw",
                        }
                    },
                },
                scope
                | {
                    "kind": "connection",
                    "id": pid + "_raw",
                    "request": {
                        "connection": account | {"extra": extra},
                        "credentials": {"secret_ref": pid},
                    },
                },
            ],
        }

    def test_components_and_disabled_fixture(self):
        both = [self.alpha, self.beta]
        data = variables(both)
        self.assertIn("dlt_python", json.loads(data["alpha_runtime"]))
        self.assertNotIn("dbt_binary", json.loads(data["beta_runtime"]))
        model = overlay(both, self.policy)
        self.assertEqual(len(model["volumes"]), 1)
        self.assertIn("beta-git", json.dumps(model))
        self.alpha["enabled"] = False
        self.assertEqual(overlay(both, self.policy), overlay([self.beta], self.policy))
        self.assertEqual(variables(both), variables([self.beta]))
        self.assertNotIn("alpha", json.dumps(overlay(both, self.policy)))

    def test_cross_project_paths_and_scope_are_rejected(self):
        for label in (
            "scope",
            "volume",
            "path",
            "duplicate",
            "login",
            "traversal",
            "mode",
            "environment",
        ):
            candidate = copy.deepcopy(self.alpha)
            access, credential = candidate["resource_envelopes"]
            data = access["request"]["access"]
            match label:
                case "scope":
                    credential["project_id"] = "beta"
                case "volume":
                    data["volume"] = "airflow-management_beta-state"
                case "path":
                    data["mount_path"] = "/run/docker.sock"
                case "duplicate":
                    candidate["resource_envelopes"].append(credential)
                case "login":
                    credential["request"]["connection"]["login"] = "beta_role"
                case "traversal":
                    credential["request"]["connection"]["extra"]["sslkey"] = (
                        "/run/project-secrets/../admin.key"
                    )
                case "mode":
                    data["mode"] = "ro"
                case "environment":
                    candidate["environment"] = "production"
            with self.subTest(label=label), self.assertRaises(ValueError):
                overlay([candidate], self.policy)

    def test_registered_nested_paths_cannot_alias_or_shadow(self):
        root = "/opt/airflow/project-state/alpha"
        for first, second in (
            (root, root + "/private"),
            (root + "/private", root),
            (root + "/state", root + "/state"),
            (root + "/state", root + "/state/private"),
            (root + "/state/private", root + "/state"),
        ):
            with self.subTest(first=first, second=second), self.assertRaisesRegex(ValueError, "conflicting"):
                candidate = copy.deepcopy(self.alpha)
                candidate["resource_envelopes"] = []
                self.mount(candidate, "airflow-management_alpha-state", first, "rw")
                self.mount(candidate, "airflow-management_alpha-private", second, "ro")
                overlay([candidate], self.policy)

    def test_registered_nested_paths_still_require_canonical_project_scope(self):
        for target in (
            "/opt/airflow/project-state/alpha/",
            "/opt/airflow/project-state/alpha//private",
            "/opt/airflow/project-state/alpha/../beta/private",
            "/opt/airflow/project-state/alpha-other/private",
            "/opt/airflow/project-state/beta/private",
            "/opt/airflow/project-state/alpha/private\n",
        ):
            with self.subTest(target=target), self.assertRaisesRegex(ValueError, "conflicting"):
                candidate = copy.deepcopy(self.alpha)
                candidate["resource_envelopes"] = []
                self.mount(candidate, "airflow-management_alpha-private", target, "ro")
                overlay([candidate], self.policy)

    def test_nested_volume_uses_the_physical_name_of_its_environment(self):
        project = copy.deepcopy(self.alpha)
        project["environment"] = "production"
        project["resource_envelopes"] = []
        target = "/opt/airflow/project-state/alpha/relay"
        name = "alpha_relay"
        self.mount(project, name, target, "ro", physical="airflow-management_alpha-relay")
        with self.assertRaisesRegex(ValueError, "conflicting"):
            overlay([project], self.policy, target_environment="prd")
        self.policy["volumes"]["alpha"][name]["name"] = "airflow-management-production_alpha-relay"
        model = overlay([project], self.policy, target_environment="prd")
        self.assertEqual(model["volumes"], {"alpha-relay": {"name": "airflow-management-production_alpha-relay"}})
        mounts = model["services"]["worker"]["volumes"]
        self.assertEqual(next(m for m in mounts if m["target"] == target)["source"], "alpha-relay")
        self.assertNotIn("volume-init", model["services"])

    def test_native_compose_cold_override_and_workload_paths(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        for name in ("compose.yaml", "compose.airflow.yaml"):
            shutil.copyfile(ROOT / name, root / name)
        shutil.copytree(
            ROOT / "infrastructure/lineage", root / "infrastructure/lineage"
        )
        state = root / ".local"
        (state / "generated").mkdir(parents=True)
        (state / "runtime.env").write_text("FIXTURE=dev\n")
        (state / "release.env").write_text(
            f"AIRFLOW_RUNTIME_IMAGE={IMAGE}\nREDIS_IMAGE=redis@{IMAGE}\n"
        )

        def model(override=None, *, maintenance=False):
            return json.loads(
                release.compose(
                    root,
                    "dev",
                    *(("--profile", "maintenance") if maintenance else ()),
                    "config",
                    "--format",
                    "json",
                    "--no-path-resolution",
                    override=override,
                )
            )

        with self.assertRaises(ValueError):
            model()
        overlay_file = state / "generated/workloads.json"
        beta = self.project("beta")
        beta["resource_envelopes"].pop(0)
        beta_root = "/opt/airflow/project-state/beta/conformance"
        self.mount(beta, "airflow-management_beta-state", beta_root + "/state", "rw")
        self.mount(beta, "airflow-management_beta-private", beta_root + "/state_private", "ro")
        overlay_file.write_text(
            json.dumps(overlay([self.alpha, beta], self.policy))
        )
        config = model()
        mounts = {m["target"]: m for m in config["services"]["worker"]["volumes"]}
        for key in ("alpha", "beta"):
            self.assertTrue(mounts["/run/project-secrets/" + key + ".crt"]["read_only"])
            self.assertTrue(mounts["/run/airflow-secrets/" + key + "-git"]["read_only"])
        self.assertEqual(mounts["/opt/airflow/project-state/alpha"]["source"], "alpha-state")
        self.assertEqual(mounts[beta_root + "/state"]["source"], "beta-state")
        self.assertFalse(mounts[beta_root + "/state"].get("read_only", False))
        self.assertEqual(mounts[beta_root + "/state_private"]["source"], "beta-private")
        self.assertTrue(mounts[beta_root + "/state_private"]["read_only"])
        init = model(maintenance=True)["services"]["volume-init"]
        self.assertNotIn(beta_root + "/state_private", {m["target"] for m in init["volumes"]})
        self.assertNotIn(beta_root + "/state/development", " ".join(init["command"]))
        self.assertNotIn("casa", json.dumps(config))
        overrides = release.override(
            {"services": dict.fromkeys(config["services"], IMAGE)}, "d" * 64, config
        )
        cold = model(overrides)
        for service in cold["services"].values():
            self.assertEqual(service["restart"], "no")
            self.assertEqual(service["image"], IMAGE)
