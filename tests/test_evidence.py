"""Catalogue and gating tests with explicit synthetic evidence, no live publication."""

import hashlib
import json
import subprocess
import sys
import tempfile
import unittest
import uuid
from itertools import cycle
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import deployment_requests as requests
import gitops_deploy as deploy
import promotion_checks as promotion

from validation.evidence import CHECKS, markdown, report, requirements, static_checks


class CrossHostPromotionTests(unittest.TestCase):
    def test_historical_validation_equivalence_requires_exact_source_runtime_trees_and_uid(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(promotion, "ROOT", root))
        (root / "policies").mkdir()
        path = root / "policies/historical-validation-approval.json"
        project = {"id": "pdkp", "commit": "a" * 40}
        runtime = "sha256:" + "b" * 64
        args = (project, runtime, "prior validation", "current validation", "1000:0", "1000:0")
        verify = promotion.approved_historical_validation
        self.assertFalse(verify(*args))
        path.write_text(json.dumps({"schema": 1, "approval": {
            "project": "pdkp",
            "source": project["commit"],
            "runtime": runtime,
            "previous_validation": hashlib.sha256(args[2].encode()).hexdigest(),
            "current_validation": hashlib.sha256(args[3].encode()).hexdigest(),
            "worker_user": "1000:0",
        }}))
        self.assertTrue(verify(*args))
        substitutions = (
            (0, {"id": "another", "commit": project["commit"]}),
            (0, project | {"commit": "c" * 40}),
            (1, "sha256:" + "c" * 64),
            (2, "different old validation"),
            (3, "different current validation"),
            (4, "999:0"),
            (5, "999:0"),
        )
        for index, value in substitutions:
            with self.subTest(index=index, substitute=value):
                self.assertFalse(verify(*args[:index], value, *args[index + 1:]))

    def setUp(self):
        self.repo = "team/manager"
        self.revision = "b" * 40
        self.image = "sha256:" + "c" * 64
        self.manifest = {"project_id": "wave", "repository": "owner/wave", "branch": "main",
                         "environment": "production", "commit_sha": "a" * 40, "enabled": True,
                         "bundle_path": "airflow", "contract_version": 1}
        self.dev = {"id": "wave", "repository_slug": "owner/wave", "commit": "a" * 40,
                    "environment": "development", "enabled": True, "components": ["airflow", "dbt", "dlt"],
                    "requirements_lock_sha256": "d" * 64, "runtime_id": "worker-runtime",
                    "resource_envelopes": [{"kind": "runtime", "id": "worker-runtime",
                                            "request": {"runtime": {"image": self.image}}}]}
        self.candidate = self.dev | {"environment": "production"}
        state = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (state / "deployments").mkdir()
        (state / "deploy.lock").touch()
        self.receipt = state / "deployments/current.json"
        self.receipt.write_text(json.dumps({"status": "PASS", "projects": [self.dev]}))
        self.enterContext(patch.object(promotion, "state_root", return_value=state))
        self.enterContext(patch.object(promotion, "authority", return_value={"repository": self.repo}))
        self.enterContext(patch.object(promotion, "reviewed_main", return_value=self.revision))
        self.enterContext(patch.object(promotion, "production_manifest", return_value=self.manifest))
        self.enterContext(patch.object(promotion.time, "time", return_value=1000))
        required = set().union(*promotion.promotion_requirements(self.dev["components"]).values())
        self.observe = self.enterContext(patch.object(promotion, "dev_proofs", return_value={
            key: "private-native-reference" for key in required
        }))
        self.env = self.enterContext(patch.dict(promotion.os.environ, {
            "GITHUB_ACTIONS": "true", "GITHUB_EVENT_NAME": "workflow_dispatch",
            "GITHUB_REF": "refs/heads/main", "GITHUB_REF_PROTECTED": "true",
            "GITHUB_REPOSITORY": self.repo, "GITHUB_JOB": "promotion-dev-proof",
            "GITHUB_WORKFLOW_REF": f"{self.repo}/.github/workflows/deploy.yml@refs/heads/main",
            "GITHUB_SHA": self.revision, "GITHUB_WORKFLOW_SHA": self.revision,
            "GITHUB_RUN_ID": "200", "GITHUB_RUN_ATTEMPT": "2", "AIRFLOW_PROMOTION_PROJECT": "wave",
        }, clear=True))

    def test_scoped_evidence_is_consumed_without_private_artifact_references(self):
        proof = promotion.export_dev_proofs("wave")
        self.observe.assert_called_once_with(self.dev, self.image)
        raw = json.dumps(proof)
        self.assertNotIn("private-native-reference", raw)
        self.env.update(GITHUB_JOB="deploy", AIRFLOW_DEV_PROMOTION_PROOF=raw)
        self.assertEqual(promotion.observe_dev_proofs(self.candidate, self.image),
                         dict.fromkeys(proof["checks"], "Protected DEV job in GitHub Actions run 200, attempt 2"))
        self.assertEqual(promotion.observe_dev_proofs(self.dev, self.image), {})

    def test_previous_attempt_stale_proof_and_other_candidate_fail_closed(self):
        proof = promotion.export_dev_proofs("wave")
        self.observe.reset_mock()
        self.env["GITHUB_JOB"] = "deploy"
        for altered in (proof | {"attempt": "1"}, proof | {"observed_at": 99}, proof | {"run": "199"},
                        proof | {"checks": proof["checks"][:-1]}, [], None):
            with self.subTest(altered=altered):
                self.env["AIRFLOW_DEV_PROMOTION_PROOF"] = json.dumps(altered)
                self.assertEqual(promotion.observe_dev_proofs(self.candidate, self.image), {})
        self.env["AIRFLOW_DEV_PROMOTION_PROOF"] = json.dumps(proof)
        for changed in (self.candidate | {"commit": "e" * 40},
                        self.candidate | {"requirements_lock_sha256": "f" * 64},
                        self.candidate | {"promotion_artifact_tasks": {"wave.run": {}}}):
            self.assertEqual(promotion.observe_dev_proofs(changed, self.image), {})
        self.assertEqual(promotion.observe_dev_proofs(self.candidate, "sha256:" + "f" * 64), {})
        self.env["GITHUB_REF_PROTECTED"] = "false"
        self.assertEqual(promotion.observe_dev_proofs(self.candidate, self.image), {})
        self.observe.assert_not_called()

    def test_preparation_does_not_expire_protected_proof_in_the_same_rollout(self):
        proof = promotion.export_dev_proofs("wave")
        self.env.update(GITHUB_JOB="deploy", AIRFLOW_DEV_PROMOTION_PROOF=json.dumps(proof))
        started_at = 1017
        with patch.object(promotion.time, "time", return_value=1904):
            self.assertEqual(promotion.observe_dev_proofs(self.candidate, self.image), {})
            self.assertEqual(
                promotion.observe_dev_proofs(self.candidate, self.image, preparation_started_at=started_at),
                dict.fromkeys(proof["checks"], "Protected DEV job in GitHub Actions run 200, attempt 2"),
            )
            self.assertEqual(
                promotion.observe_dev_proofs(self.candidate, self.image, preparation_started_at=1901), {},
            )
            self.env["GITHUB_RUN_ATTEMPT"] = "3"
            self.assertEqual(
                promotion.observe_dev_proofs(self.candidate, self.image, preparation_started_at=started_at), {},
            )

    def test_pending_dev_publication_and_missing_observations_do_not_export(self):
        self.receipt.write_text(json.dumps({"status": "PASS", "projects": [self.dev], "publication_pending": {}}))
        with self.assertRaisesRegex(ValueError, "publication must finish"):
            promotion.export_dev_proofs("wave")
        self.observe.assert_not_called()
        self.receipt.write_text(json.dumps({"status": "PASS", "projects": [self.dev]}))
        self.observe.return_value = {"integration": "native"}
        with self.assertRaisesRegex(ValueError, "native promotion requirements"):
            promotion.export_dev_proofs("wave")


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

    def test_retained_worker_evidence_uses_the_effective_dev_scope(self):
        state = Path(self.enterContext(tempfile.TemporaryDirectory()))
        deployments = state / "deployments"
        snapshot = deployments / "previous"
        snapshot.mkdir(parents=True)
        dev = {
            "id": "wave", "environment": "development", "enabled": True,
            "commit": self.manifest["commit_sha"], "repository_slug": "owner/wave",
            "requirements_lock_sha256": "lock", "components": ["airflow", "dbt"],
            "resource_requirements": ["dev-grant"], "artifact_dir": "/dev-artifacts",
        }
        candidate = dev | {
            "environment": "production", "resource_requirements": ["prd-grant"],
            "artifact_dir": "/prd-artifacts",
        }
        receipt = {
            "status": "PASS", "projects": [dev], "manager_commit": "current",
            "previous_snapshot": str(snapshot / "compose.json"),
            "deployment_checks": {"wave": {"status": "PASS"}},
            "observed_versions": {"wave.run": dev["commit"]},
        }
        history = receipt | {"manager_commit": "retained", "previous_snapshot": None,
                             "worker_images": {"worker": "retained-image"}}
        (deployments / "current.json").write_text(json.dumps(receipt))
        (snapshot / "compose.json").write_text(json.dumps({
            "services": {"worker": {"image": "retained-image", "hostname": "retained-host"}},
        }))

        def docker(operation, *_arguments):
            if operation == "ps":
                return "current-worker"
            if operation == "inspect":
                return json.dumps([{"Id": "current-worker", "Config": {"Hostname": "current-host"}, "Image": "current-image"}])
            self.assertEqual(operation, "image")
            return json.dumps([{"RootFS": {"Layers": ["approved-layer"]}}])

        def api(path):
            if "?state=success" in path:
                return {"dag_runs": [{"dag_run_id": "past", "bundle_version": dev["commit"], "dag_versions": []}]}
            return {"task_instances": [{"state": "success", "hostname": "retained-host"}], "total_entries": 1}

        config = {"project_profiles": {"wave": "group"}, "execution_profiles": {"group": {"service": "worker"}}}
        artifact = SimpleNamespace(stdout='NATIVE_OBSERVATION {"dbt":{"tests":1}}\n')
        with (
            patch.object(promotion, "state_root", return_value=state),
            patch.object(promotion, "validation_tree", return_value="same-tree"),
            patch.object(promotion, "authority", return_value=config),
            patch.object(promotion, "docker", side_effect=docker),
            patch.object(promotion, "client", return_value=api),
            patch.object(promotion.subprocess, "run", return_value=artifact) as read_artifact,
        ):
            (snapshot / "receipt.json").write_text(json.dumps(history))
            self.assertIn("dbt_quality", promotion.dev_proofs(candidate, self.inputs["runtime"]))
            self.assertTrue(json.loads(read_artifact.call_args.kwargs["input"])["artifacts"].startswith("/dev-artifacts/"))
            different = dev | {"resource_requirements": candidate["resource_requirements"]}
            (snapshot / "receipt.json").write_text(json.dumps(history | {"projects": [different]}))
            with self.assertRaisesRegex(ValueError, "No successful run with a proved runtime"):
                promotion.dev_proofs(candidate, self.inputs["runtime"])

    def test_split_dags_read_artifacts_from_the_proved_task_attempt(self):
        state = Path(self.enterContext(tempfile.TemporaryDirectory()))
        deployments = state / "deployments"
        deployments.mkdir()
        verification_dag = "wave.marts.verify"
        bindings = {
            "wave.raw.ingest": {
                "run_key": "uuid", "tasks": {"dlt": "ingestion.load"}, "state_subdir": "recorder",
            },
            "wave.raw.snapshot": {
                "run_key": "uuid", "tasks": {"dlt": "ingestion.snapshot"}, "dlt_evidence": "load",
            },
            "wave.marts.build": {"run_key": "hex", "tasks": {"dbt": "transformation.build_models"}},
            verification_dag: {"verify_tasks": ["qualify", "check.replay"]},
        }
        dev = {
            "id": "wave", "environment": "development", "enabled": True,
            "commit": self.manifest["commit_sha"], "repository_slug": "owner/wave",
            "requirements_lock_sha256": "lock", "components": ["airflow", "dbt", "dlt"],
            "artifact_dir": str(state / "artifacts"), "dlt_state_dir": str(state / "dlt-state"),
            "promotion_artifact_tasks": bindings,
        }
        candidate = dev | {"environment": "production"}
        receipt = {
            "status": "PASS", "projects": [dev], "manager_commit": "current",
            "deployment_checks": {"wave": {"status": "PASS"}},
            "observed_versions": dict.fromkeys(bindings, dev["commit"]),
        }
        (deployments / "current.json").write_text(json.dumps(receipt))

        def place_artifact(dag, component, attempt, filename, content):
            run_key = uuid.uuid5(uuid.NAMESPACE_URL, dag + "shared-run-id")
            directory = run_key.hex if bindings[dag]["run_key"] == "hex" else str(run_key)
            task = bindings[dag]["tasks"][component]
            folder = Path(dev["artifact_dir"]) / directory / task / str(attempt) / component
            folder.mkdir(parents=True, exist_ok=True)
            target = folder / filename
            target.write_text(json.dumps(content))
            return target

        place_artifact("wave.raw.ingest", "dlt", 1, "load_info.json", {
            "pipeline": {"pipeline_name": "wave"},
            "load_packages": [{"state": "loaded", "jobs": [{"state": "completed_jobs"}]}],
        })
        snapshot_load = place_artifact("wave.raw.snapshot", "dlt", 1, "load_info.json", {
            "pipeline": {"pipeline_name": "snapshot_without_cursor"},
            "load_packages": [{"state": "loaded", "jobs": [{"state": "completed_jobs"}]}],
        })
        checkpoint = Path(dev["dlt_state_dir"]) / "development/recorder/wave/state.json"
        checkpoint.parent.mkdir(parents=True)
        checkpoint.write_text(json.dumps({
            "pipeline_name": "wave", "_state_version": 2,
            "sources": {"source": {"resources": {"stream": {
                "incremental": {"cursor": {"initial_value": 0, "last_value": 1}},
            }}}},
        }))
        for attempt in (1, 2):
            place_artifact("wave.marts.build", "dbt", attempt, "manifest.json", {"nodes": {"test.wave.rows": {}}})
            results = place_artifact("wave.marts.build", "dbt", attempt, "run_results.json", {
                "metadata": {"invocation_id": "proof"},
                "results": [{"unique_id": "test.wave.rows", "status": "pass"}],
            })

        success = {"state": "success", "hostname": "dev-worker", "map_index": -1, "try_number": 1}
        verification_run = {
            "dag_run_id": "shared-run-id", "bundle_version": dev["commit"], "dag_versions": [], "state": "success",
        }
        verification_tasks = [success | {"task_id": task} for task in bindings[verification_dag]["verify_tasks"]]
        verification_page = {"task_instances": verification_tasks, "total_entries": len(verification_tasks)}

        def api(path):
            dag = path.split("/")[4]
            if "?state=success" in path:
                run = verification_run if dag == verification_dag else {
                    "dag_run_id": "shared-run-id", "bundle_version": dev["commit"], "dag_versions": [],
                }
                return {"dag_runs": [run]}
            if dag == verification_dag:
                return verification_page
            number = 2 if dag == "wave.marts.build" else 1
            return {"task_instances": [{
                "state": "success", "hostname": "dev-worker", "map_index": -1,
                "task_id": next(iter(bindings[dag]["tasks"].values())), "try_number": number,
            }], "total_entries": 1}

        native_run = subprocess.run

        def read_artifact(command, **kwargs):
            return native_run([sys.executable, "-B", "-c", command[-1]], **kwargs)

        config = {"project_profiles": {"wave": "group"}, "execution_profiles": {"group": {"service": "worker"}}}
        responses = ["worker", json.dumps([{"Id": "worker", "Config": {"Hostname": "dev-worker"}, "Image": "image"}])]
        layers = json.dumps([{"RootFS": {"Layers": ["approved-layer"]}}])
        with (
            patch.object(promotion, "state_root", return_value=state),
            patch.object(promotion, "validation_tree", return_value="same-tree"),
            patch.object(promotion, "authority", return_value=config),
            patch.object(promotion, "docker", side_effect=cycle(responses + [layers, layers])),
            patch.object(promotion, "client", return_value=api),
            patch.object(promotion.subprocess, "run", side_effect=read_artifact) as native,
        ):
            proofs = promotion.dev_proofs(candidate, self.inputs["runtime"])
            self.assertEqual(promotion.missing_dev_checks(dev["components"], proofs), [])
            self.assertIn(f"{verification_dag}/shared-run-id", proofs["integration"])
            self.assertEqual(native.call_count, 3)  # Only the three producer DAGs contribute artifacts.
            for change in (
                {"state": "skipped"}, {"state": "failed"}, {"task_id": "unrelated"}, {"hostname": "foreign-worker"},
            ):
                with self.subTest(change=change), patch.dict(verification_page, {
                    "task_instances": [verification_tasks[0], verification_tasks[1] | change],
                }):
                    self.assertEqual(promotion.observe_dev_proofs(candidate, self.inputs["runtime"]), {})
            for change in ({"bundle_version": "f" * 40}, {"state": "failed"}):
                with self.subTest(change=change), patch.dict(verification_run, change):
                    self.assertEqual(promotion.observe_dev_proofs(candidate, self.inputs["runtime"]), {})
            snapshot_load.unlink()
            self.assertEqual(promotion.observe_dev_proofs(candidate, self.inputs["runtime"]), {})
            snapshot_load.write_text(json.dumps({
                "pipeline": {"pipeline_name": "snapshot_without_cursor"},
                "load_packages": [{"state": "loaded", "jobs": [{"state": "completed_jobs"}]}],
            }))
            checkpoint.unlink()
            self.assertEqual(promotion.observe_dev_proofs(candidate, self.inputs["runtime"]), {})
            checkpoint.write_text(json.dumps({
                "pipeline_name": "wave", "_state_version": 2,
                "sources": {"source": {"resources": {"stream": {
                    "incremental": {"cursor": {"initial_value": 0, "last_value": 1}},
                }}}},
            }))
            results.unlink()
            self.assertEqual(promotion.observe_dev_proofs(candidate, self.inputs["runtime"]), {})

    def test_verification_bindings_require_explicit_tasks_without_replacing_producers(self):
        dag = "wave.marts.verify"
        bindings = {dag: {"verify_tasks": ["qualify", "check.replay"]}}
        project = {"components": ["airflow"], "promotion_artifact_tasks": bindings}
        self.assertIs(promotion.promotion_tasks(project, [dag]), bindings)
        for invalid in ([], "qualify", ["invalid/id"], ["qualify", "qualify"], [{"task": "qualify"}]):
            with (
                self.subTest(invalid=invalid),
                patch.dict(bindings, {dag: {"verify_tasks": invalid}}),
                self.assertRaisesRegex(ValueError, "Invalid verification"),
            ):
                promotion.promotion_tasks(project, [dag])
        with patch.dict(bindings[dag], {"run_key": "uuid"}), self.assertRaisesRegex(ValueError, "Invalid verification"):
            promotion.promotion_tasks(project, [dag])
        with self.assertRaisesRegex(ValueError, "omit a project component"):
            promotion.promotion_tasks(project | {"components": ["airflow", "dbt", "dlt"]}, [dag])

    def test_dlt_evidence_modes_are_explicit_and_keep_legacy_bindings_unchanged(self):
        bindings = {
            "wave.raw.ingest": {"run_key": "uuid", "tasks": {"dlt": "ingestion.load"}},
            "wave.marts.build": {"run_key": "uuid", "tasks": {"dbt": "transformation.build_models"}},
        }
        project = {"components": ["airflow", "dbt", "dlt"], "promotion_artifact_tasks": bindings}
        serialized = json.dumps(bindings)
        self.assertIs(promotion.promotion_tasks(project, bindings), bindings)
        self.assertEqual(json.dumps(bindings), serialized)
        self.assertNotIn("dlt_evidence", bindings["wave.raw.ingest"])
        explicit = bindings | {
            "wave.raw.ingest": bindings["wave.raw.ingest"] | {"dlt_evidence": "incremental"},
        }
        self.assertIs(promotion.promotion_tasks(project | {"promotion_artifact_tasks": explicit}, bindings), explicit)
        for mode in ("load", "invalid", None, False, [], {}):
            with self.subTest(mode=mode), self.assertRaises(ValueError):
                promotion.promotion_tasks(project | {"promotion_artifact_tasks": bindings | {
                    "wave.raw.ingest": bindings["wave.raw.ingest"] | {"dlt_evidence": mode},
                }}, bindings)
        with self.assertRaisesRegex(ValueError, "Invalid dlt evidence mode"):
            promotion.promotion_tasks(project | {"promotion_artifact_tasks": bindings | {
                "wave.marts.build": bindings["wave.marts.build"] | {"dlt_evidence": "load"},
            }}, bindings)
        with self.assertRaisesRegex(ValueError, "do not match"):
            promotion.promotion_tasks(project, [*bindings, "wave.raw.snapshot"])

        with self.assertRaisesRegex(ValueError, "omit a project component"):
            promotion.promotion_tasks(project | {"promotion_artifact_tasks": {
                dag: {"run_key": "uuid", "tasks": {"dbt": "transformation.build_models"}} for dag in bindings
            }}, bindings)
        with self.assertRaisesRegex(ValueError, "Invalid native run key"):
            promotion.promotion_tasks(project | {"promotion_artifact_tasks": {
                dag: binding | {"run_key": "auto"} for dag, binding in bindings.items()
            }}, bindings)
        with self.assertRaisesRegex(ValueError, "Invalid dlt state subdirectory"):
            promotion.promotion_tasks(project | {"promotion_artifact_tasks": bindings | {
                "wave.marts.build": bindings["wave.marts.build"] | {"state_subdir": "recorder"},
            }}, bindings)
        self.assertIsNone(promotion.artifact_attempts({"dbt": "build"}, [{
            "task_id": "build", "state": "skipped", "map_index": -1, "try_number": 1,
        }]))

    def test_native_snapshot_load_never_claims_incremental_progress(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        folder = root / "ingestion.snapshot/2/dlt"
        folder.mkdir(parents=True)
        path = folder / "load_info.json"
        load = {"pipeline": {"pipeline_name": "snapshot"}, "load_packages": [{
            "state": "loaded", "jobs": [{"state": "completed_jobs"}],
        }]}
        payload = {"artifacts": str(root), "components": ["dlt"], "state": str(root / "state"),
                   "attempts": {"dlt": ["ingestion.snapshot", "2"]}, "dlt_evidence": "load"}

        def observe(value):
            return subprocess.run([sys.executable, "-B", "-c", promotion.ARTIFACTS],
                                  input=json.dumps(value), text=True, capture_output=True, check=False)

        path.write_text(json.dumps(load))
        result = observe(payload)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout.removeprefix("NATIVE_OBSERVATION ")), {"load": True})
        # Omitting the opt-in still requires a genuine checkpoint, even for a loaded package.
        self.assertNotEqual(observe({k: v for k, v in payload.items() if k != "dlt_evidence"}).returncode, 0)
        state = root / "state/snapshot/state.json"
        state.parent.mkdir(parents=True)
        state.write_text(json.dumps({
            "pipeline_name": "snapshot", "_state_version": 2,
            "sources": {"source": {"resources": {"stream": {
                "incremental": {"cursor": {"initial_value": 0, "last_value": 1}},
            }}}},
        }))
        self.assertEqual(observe(payload | {"dlt_evidence": "incremental"}).returncode, 0)
        self.assertEqual(json.loads(observe(payload).stdout.removeprefix("NATIVE_OBSERVATION ")), {"load": True})
        for change in ({"load_packages": []}, {"pipeline": {"pipeline_name": ""}},
                       {"load_packages": [{"state": "loaded", "jobs": []}]},
                       {"load_packages": [{"state": "loaded", "has_pending_transitions": True,
                                           "jobs": [{"state": "completed_jobs"}]}]},
                       {"load_packages": [{"state": "aborted", "jobs": [{"state": "completed_jobs"}]}]},
                       {"load_packages": [{"state": "loaded", "jobs": [{"state": "failed_jobs"}]}]},
                       {"load_packages": [{"state": "loaded", "jobs": [{"state": "completed_jobs", "failed_message": "failure"}]}]}):
            with self.subTest(change=change):
                path.write_text(json.dumps(load | change))
                self.assertNotEqual(observe(payload).returncode, 0)
        path.write_text(json.dumps(load))
        self.assertNotEqual(observe(payload | {"attempts": {"dlt": ["ingestion.snapshot", "1"]}}).returncode, 0)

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

    def test_rollout_report_publishes_only_recognized_reasons(self):
        rollout = {"status": "NOT_VERIFIED"}
        with patch.object(requests, "gh") as gh, patch.object(requests, "pages", return_value=[]):
            for reason in ("EXECUTION_PROFILE_NOT_PROVISIONED", "DBT_POSTGRES_METADATA_NOT_PROVISIONED"):
                requests.publish_report("team/manager", 42, self.matrix(failures=["PRE-03"]),
                                        rollout=rollout | {"reason": reason})
                self.assertIn(f"Rollout · Blocked · `{reason}`", gh.call_args.args[2]["body"])
            with self.assertRaisesRegex(ValueError, "Unknown deployment rollout reason"):
                requests.publish_report("team/manager", 42, self.matrix(), rollout=rollout | {"reason": "arbitrary text"})
            self.assertEqual(gh.call_count, 2)

    def test_missing_evidence_is_advisory_in_dev_but_blocks_production(self):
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
        matrix = deploy.rollout_checks(plan, [], self.inputs["revision"], folder)["wave"]
        self.assertEqual(matrix["status"], "FAIL")
        request["manifest"] = self.manifest | {"environment": "production", "branch": "main"}
        plan["index"]["projects"][0]["environment"] = "production"
        with (
            patch("promotion_checks.observe_dev_proofs", return_value={}),
            self.assertRaisesRegex(RuntimeError, "Incomplete mandatory"),
        ):
            deploy.rollout_checks(plan, [], self.inputs["revision"], folder)
        result = json.loads((folder / "validation.json").read_text())
        self.assertEqual(result["image"], "id")
        self.assertFalse(result["deployment_checks"]["wave"]["pre_ready"])

    def test_prepare_defers_only_the_candidate_without_dev_evidence(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        output = root / "release"
        output.mkdir()
        (root / "policies").mkdir()
        (root / "policies/legacy-approvals.json").write_text('{"approvals":{}}')
        runtime = self.inputs["runtime"]
        (root / "policies/runtime-images.json").write_text(json.dumps({
            "images": {runtime: {"locks": {"/tmp/airflow.lock": "core"}}},
        }))

        wave = self.manifest | {
            "environment": "production", "branch": "main", "enabled": True,
            "contract_version": 1, "repository": "owner/wave", "bundle_path": "airflow",
        }
        storm = wave | {"project_id": "storm", "repository": "owner/storm"}
        old = wave | {"commit_sha": "d" * 40}

        def bind(manifest):
            return {
                "id": manifest["project_id"],
                "environment": manifest["environment"],
                "branch": manifest["branch"],
                "commit": manifest["commit_sha"],
                "enabled": manifest["enabled"],
                "repository_slug": manifest["repository"],
                "subdir": manifest["bundle_path"],
                "resource_envelopes": [],
                "components": ["airflow", "dlt", "dbt"] if manifest["project_id"] == "wave" else ["airflow"],
            }

        config = {
            "repository": "owner/manager",
            "project_profiles": {"wave": "wave", "storm": "storm"},
            "execution_profiles": {"wave": {"service": "worker-wave"}, "storm": {"service": "worker-storm"}},
        }

        def dev_proofs(project, _runtime):
            if project["id"] == "wave":
                raise ValueError("DEV rollout must finish first")
            return {"integration": "DEV API", "regression": "DEV API", "quality": "DEV artifacts"}

        self.enterContext(patch.dict(deploy.os.environ, {"GITHUB_ACTIONS": "false"}))
        for name, result in {
            "authority": config,
            "load_manifests": [wave, storm],
            "prepare_source": root / "source",
            "check_repository": None,
            "source": "airflow\0",
            "check_project": [],
            "checked_runtime": runtime,
            "control_runtime": (runtime, "core"),
            "inputs_digest": "plan",
            "command": self.inputs["revision"],
            "deployment_run": self.inputs["run"],
        }.items():
            self.enterContext(patch.object(deploy, name, return_value=result))
        self.enterContext(patch.object(deploy, "ROOT", root))
        self.enterContext(patch.object(deploy, "project_binding", side_effect=bind))
        self.enterContext(patch.object(
            deploy, "generate", side_effect=lambda *a, manifests: {"projects": [bind(manifests[0])]}
        ))
        self.enterContext(patch.object(
            deploy, "write_artifacts", side_effect=lambda projects, *a: {"projects": projects}
        ))
        self.enterContext(patch.object(requests, "verify_promotion", side_effect=[10, 11]))
        summary = self.enterContext(patch.object(requests, "summary"))
        read_dev = self.enterContext(patch("promotion_checks.dev_proofs", side_effect=dev_proofs))

        plan = deploy.prepare(output, receipt={"status": "PASS", "projects": [bind(old)]})
        self.assertEqual(plan["index"]["projects"], [bind(old), bind(storm)])
        self.assertEqual(set(plan["requests"]), {"storm"})
        self.assertNotIn("integration", plan["requests"]["storm"]["proofs"])
        self.assertEqual(plan["deferred_projects"]["wave"]["status"], "NOT_VERIFIED")
        self.assertEqual(plan["deferred_projects"]["wave"]["promotion_checks"], ["PRE-08", "PRE-09", "PRE-10"])
        matrix = summary.call_args.args[0]
        self.assertEqual(matrix["status"], "BLOCKED")
        missing = [row["status"] for row in matrix["checks"] if row["id"] in {"PRE-08", "PRE-09", "PRE-10"}]
        self.assertEqual(missing, ["NOT_VERIFIED"] * 3)

        def source_failure(project):
            if project['id']=='wave' and project['commit']==wave['commit_sha']:
                raise deploy.SourcePreparationError('SOURCE_IDENTITY_NOT_PROVISIONED')
            return root / 'source'

        with (patch.object(requests,'verify_promotion',side_effect=[10,11]),
              patch.object(deploy,'prepare_source',side_effect=source_failure),
              patch.object(requests,'publish_report') as publish,
              patch('promotion_checks.dev_proofs',side_effect=dev_proofs),
              patch.dict(deploy.os.environ,{'GITHUB_ACTIONS':'true'})):
            failed_plan = deploy.prepare(output, receipt={'status':'PASS','projects':[bind(old)]})
        self.assertEqual(failed_plan['deferred_projects']['wave']['reason'],'SOURCE_IDENTITY_NOT_PROVISIONED')
        self.assertEqual(failed_plan['index']['projects'],[bind(old),bind(storm)])
        self.assertEqual(publish.call_args.args[1],10)
        self.assertEqual(publish.call_args.args[2]['checks'][0]['status'],'FAIL')
        self.assertEqual(publish.call_args.kwargs['rollout']['check'],'PRE-01')

        generate = deploy.generate.side_effect

        for error, reason in (
            (deploy.ExecutionProfileNotProvisioned('EXECUTION_PROFILE_NOT_PROVISIONED'),
             'EXECUTION_PROFILE_NOT_PROVISIONED'),
            (deploy.DbtPostgresMetadataNotProvisioned('Incomplete approved PostgreSQL metadata for dbt'),
             'DBT_POSTGRES_METADATA_NOT_PROVISIONED'),
        ):
            def missing_profile(*args, manifests, cause=error):
                if manifests[0] == wave:
                    raise cause
                return generate(*args, manifests=manifests)

            with (self.subTest(reason=reason),
                  patch.object(requests,'verify_promotion',side_effect=[10,11]),
                  patch.object(deploy,'generate',side_effect=missing_profile),
                  patch.object(requests,'publish_report') as publish,
                  patch('promotion_checks.dev_proofs',side_effect=dev_proofs),
                  patch.dict(deploy.os.environ,{'GITHUB_ACTIONS':'true'})):
                failed_plan = deploy.prepare(output, receipt={'status':'PASS','projects':[bind(old)]})
                self.assertEqual(failed_plan['index']['projects'], [bind(old), bind(storm)])
                self.assertEqual(failed_plan['deferred_projects']['wave']['reason'], reason)
                checks = {row['id']: row['status'] for row in publish.call_args.args[2]['checks']}
                self.assertEqual(checks['PRE-01'],'PASS')
                self.assertEqual(checks['PRE-03'],'FAIL')
                self.assertEqual(checks['POST-01'],'PENDING')

        # A successful planning readback cannot stand in for the final PRE gate.
        read_dev.side_effect = ValueError("DEV evidence changed")
        (output / "validation.json").write_text("{}")
        with self.assertRaisesRegex(RuntimeError, "Incomplete mandatory"):
            deploy.rollout_checks(plan, [], self.inputs["revision"], output)
        self.assertEqual(read_dev.call_count, 3)
        final = json.loads((output / "validation.json").read_text())["deployment_checks"]["storm"]
        self.assertFalse(final["pre_ready"])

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
            self.assertIn("LOGNAME=airflow-validation", args)
            self.assertIn("HOME=/tmp", args)
            self.assertNotIn("/var/run/docker.sock", " ".join(args))
            self.assertTrue(run.call_args.kwargs["capture_output"])

    def test_isolated_timeout_cleans_up_only_its_named_validation_container(self):
        import subprocess

        from validation.dags.parse import isolated

        timeout = subprocess.TimeoutExpired(['docker', 'run'], 240, stderr=b'DAG_PARSE_PHASE list-dags 80\n')
        gone = subprocess.CompletedProcess(['docker', 'rm'], 0, stdout='', stderr='')
        with (
            patch("validation.dags.parse.subprocess.run", side_effect=[timeout, gone]) as run,
            self.assertRaisesRegex(TimeoutError, r"240s during list-dags .*Cleanup confirmed"),
        ):
            isolated(None, "img", "probe", timeout=240)
        command = run.call_args_list[0].args[0]
        name = command[command.index("--name") + 1]
        self.assertTrue(name.startswith("airflow-validation-"))
        self.assertEqual(run.call_args_list[0].kwargs["timeout"], 240)
        self.assertEqual(run.call_args_list[1].args[0], ["docker", "rm", "--force", name])
        self.assertEqual(run.call_args_list[1].kwargs["timeout"], 15)

    def test_parser_keeps_native_dag_results_and_records_phase_durations(self):
        import subprocess

        from validation.dags.parse import CHECK, DAG_PARSE_TIMEOUT_SECONDS, parse

        result = subprocess.CompletedProcess(
            [], 0, stdout='{"status":"PASS","dags":[{"dag_id":"a.b.c"}]}',
            stderr='DAG_PARSE_PHASE migrate 0\nDAG_PARSE_PHASE list-dags 73\n'
                   'DAG_PARSE_PHASE list-import-errors 110\nDAG_PARSE_PHASE complete 171\n',
        )
        with patch("validation.dags.parse.isolated", return_value=result) as isolated:
            report = parse(Path("/candidate"), "img")
        isolated.assert_called_once_with(Path("/candidate"), "img", CHECK, approved=None,
                                        timeout=DAG_PARSE_TIMEOUT_SECONDS)
        self.assertEqual(report["status"], "PASS")
        self.assertEqual(report["dags"], [{"dag_id": "a.b.c"}])
        self.assertEqual(report["phase_seconds"], {"migrate": 73, "list-dags": 37, "list-import-errors": 61})

    def test_preflight_has_no_mounts_and_scanner_uses_manager_policy(self):
        from reconcile_workflow import scan_bundle

        from validation.dags.parse import isolated

        with patch("subprocess.run") as run, patch.dict(
            "os.environ", {"AIRFLOW_RUNTIME_UID": "999"}
        ):
            isolated(None, "img", "probe")
            cmd = run.call_args.args[0]
            self.assertNotIn("-v", cmd)
            self.assertNotIn("--mount", cmd)
            self.assertEqual(cmd[cmd.index("--network") + 1], "none")
            self.assertEqual(cmd[cmd.index("--user") + 1], "999:0")
            for code in (0, 1, 2):
                run.return_value.returncode = code
                self.assertEqual(scan_bundle(ROOT / "candidate"), code == 0)
                cmd = run.call_args.args[0]
                self.assertIn("--ignore-gitleaks-allow", cmd)
                self.assertEqual(
                    cmd[cmd.index("--config") + 1], str(ROOT / ".gitleaks.toml")
                )
                self.assertEqual(run.call_args.kwargs["cwd"], ROOT)
                self.assertTrue(run.call_args.kwargs["capture_output"])

    def test_candidate_checks_precede_source_and_require_exact_index_and_image(self):
        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(deploy, "ROOT", directory))
        self.enterContext(patch.object(deploy, 'inputs_digest', return_value='validator-inputs'))
        probe = self.enterContext(patch("validation.dags.parse.isolated"))
        parse = self.enterContext(patch.object(deploy, "parse"))
        scan = self.enterContext(patch.object(deploy, "scan_bundle", return_value=True))
        project = {
            "id": "wave",
            "enabled": True,
            "environment": "development",
            "components": ["airflow"],
        }
        index = {"schema": 1, "projects": [project]}
        plan = {
            "index": index,
            "snapshots": {"wave": str(directory)},
            "fingerprint": "plan",
        }
        digest = hashlib.sha256(json.dumps(index, sort_keys=True).encode()).hexdigest()
        receipt = "CANDIDATE_PREFLIGHT " + digest + "\n"
        for code, output in (
            (1, receipt),
            (0, ""),
            (0, receipt * 2),
            (0, receipt.replace(digest, "other")),
        ):
            probe.return_value = SimpleNamespace(returncode=code, stdout=output)
            with self.assertRaisesRegex(ValueError, "PRE-05"):
                deploy.validate_candidate(plan, "image", directory)
        parse.assert_not_called()
        scan.assert_not_called()
        probe.return_value = SimpleNamespace(returncode=0, stdout=receipt)
        scan.return_value = False
        with self.assertRaisesRegex(ValueError, "PRE-06"):
            deploy.validate_candidate(plan, "image", directory)
        parse.assert_not_called()
        scan.return_value = True
        parse.return_value = {"status": "FAIL", "stderr": "private"}
        with self.assertRaisesRegex(ValueError, "PRE-07") as ctx:
            deploy.validate_candidate(plan, "image", directory)
        self.assertNotIn("private", str(ctx.exception))
        parse.return_value = {"status": "PASS", "dags": [{"dag_id": "wave.test.run"}]}
        probe.reset_mock()
        rows = deploy.validate_candidate(plan, "image", directory)
        self.assertEqual(rows[0]["preflight"], digest)
        self.assertEqual(deploy.validate_candidate(plan, "image", directory), rows)
        probe.assert_called_once()
        deploy.validate_candidate(plan, "other-image", directory)
        self.assertEqual(probe.call_count, 2)
        project["environment"] = "production"
        with self.assertRaisesRegex(ValueError, "PRE-05"):
            deploy.validate_candidate(plan, "other-image", directory)

    def test_unit_and_dbt_failures_are_advisory_only_for_dev(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(deploy, "ROOT", folder))
        self.enterContext(patch.object(deploy, "inputs_digest", return_value="inputs"))
        self.enterContext(patch.object(deploy, "scan_bundle", return_value=True))
        self.enterContext(patch.object(deploy, "parse", return_value={
            "status": "PASS", "dags": [{"dag_id": "wave.test.run"}]
        }))
        check = self.enterContext(patch("validation.dags.parse.isolated"))
        parse_dbt = self.enterContext(patch("validation.dbt_parse.parse", side_effect=ValueError("private")))
        units = folder / "airflow/tests/unit"
        units.mkdir(parents=True)
        (units / "test_wave.py").touch()
        project = {
            "id": "wave", "enabled": True, "environment": "development",
            "components": ["airflow", "dbt"], "resource_envelopes": [],
        }
        index = {"schema": 1, "projects": [project]}
        plan = {"index": index, "snapshots": {"wave": str(folder)}, "fingerprint": "plan"}

        def probe(_, image, command, **kwargs):
            digest = hashlib.sha256(json.dumps(index, sort_keys=True).encode()).hexdigest()
            if command.endswith(" --preflight"):
                return SimpleNamespace(returncode=0, stdout="CANDIDATE_PREFLIGHT " + digest)
            return SimpleNamespace(returncode=int(unit_fails))

        check.side_effect = probe
        unit_fails = True
        rows = deploy.validate_candidate(plan, "image", folder)
        self.assertEqual(rows[0]["advisory_failures"], ["PRE-10", "PRE-09"])
        parse_dbt.assert_called_once()
        project["environment"] = "production"
        with self.assertRaisesRegex(ValueError, "PRE-10"):
            deploy.validate_candidate(plan, "image", folder)
        unit_fails = False
        with self.assertRaisesRegex(ValueError, "PRE-09"):
            deploy.validate_candidate(plan, "image", folder)

    def test_only_matching_candidate_proves_provider_and_policy(self):
        folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (folder / "validation.json").write_text("{}")
        project = {"id": "wave", "enabled": True, "environment": "development"}
        index = {"projects": [project]}
        proofs = {"lock": "DEPS-01", "runtime": "checked_runtime", "syntax": "AST"}
        request = {
            "manifest": self.manifest,
            "components": self.components,
            "proofs": proofs,
        }
        plan = {
            "requests": {"wave": request},
            "index": index,
            "pending": [],
            "fingerprint": "plan",
            "runtime_image": self.inputs["runtime"],
        }
        digest = hashlib.sha256(json.dumps(index, sort_keys=True).encode()).hexdigest()
        for value, wanted in (
            (None, "NOT_VERIFIED"),
            ("different", "NOT_VERIFIED"),
            (digest, "PASS"),
        ):
            rows = [
                {"project_id": "wave", "dag_ids": ["wave.test.run"], "preflight": value}
            ]
            deploy.rollout_checks(plan, rows, self.inputs["revision"], folder, image="candidate")
            matrix = json.loads((folder / "validation.json").read_text())[
                "deployment_checks"
            ]["wave"]
            checks = {row["id"]: row["status"] for row in matrix["checks"]}
            self.assertEqual(checks["PRE-05"], wanted)
            self.assertEqual(checks["PRE-07"], wanted)
            self.assertNotEqual(checks["PRE-06"], "PASS")
            self.assertFalse(matrix["pre_ready"])

    def test_failed_probe_publishes_only_scoped_sanitized_evidence(self):
        directory = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(deploy, "ROOT", directory))
        probe = self.enterContext(patch("validation.dags.parse.isolated"))
        post = self.enterContext(patch.object(requests, "publish_report"))
        self.enterContext(
            patch.object(
                deploy, "authority", return_value={"repository": "team/manager"}
            )
        )
        self.enterContext(
            patch.dict(
                deploy.os.environ, {"GITHUB_ACTIONS": "true", "GITHUB_RUN_ID": "12"}
            )
        )
        self.enterContext(patch.object(requests, "summary"))
        plan = {
            "index": {"projects": []},
            "fingerprint": "plan",
            "runtime_image": self.inputs["runtime"],
            "requests": {
                "wave": {
                    "manifest": self.manifest,
                    "components": self.components,
                    "proofs": {},
                    "issue": 12,
                }
            },
        }
        probe.return_value = SimpleNamespace(
            returncode=1, stdout="CANDIDATE_STAGE PRE-07\nprivate", stderr="private"
        )
        with self.assertRaisesRegex(ValueError, "PRE-07"):
            deploy.validate_candidate(
                plan, "image", directory, revision=self.inputs["revision"]
            )
        data = (directory / "validation.json").read_text()
        self.assertNotIn("private", data)
        matrix = json.loads(data)["deployment_checks"]["wave"]
        self.assertEqual(matrix["status"], "FAIL")
        self.assertEqual(
            [x["id"] for x in matrix["checks"] if x["status"] == "FAIL"], ["PRE-07"]
        )
        post.assert_called_once_with("team/manager", 12, matrix)
        self.assertFalse((directory / ".local/deployments/validated").exists())
