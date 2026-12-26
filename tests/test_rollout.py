"""GitOps driver tests with simulated Airflow, Docker and GitHub."""

import json
import sys
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import call, patch

from jsonschema import Draft202012Validator

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import deployment_snapshot
import gitops_deploy as deploy
import resource_provisioning


class RolloutTests(unittest.TestCase):
    def test_dev_staging_fetches_one_issue_inventory_for_refreshed_projects(self):
        projects = [
            {"id": name, "enabled": True, "environment": "development", "commit": "a" * 40,
             "resource_requirements": [], "resource_envelopes": [{"id": "runtime"}],
             "deployment_resource_hashes": []}
            for name in ("alpha", "beta")
        ]
        worker = {
            "Id": "worker", "Image": "image", "Mounts": [],
            "HostConfig": {"NanoCpus": 10**9, "Memory": 512 * 1024**2},
        }
        profile = {"max_cpu": 1, "max_memory_mb": 512}
        issue_snapshot = [{"number": 5}]
        with tempfile.TemporaryDirectory() as directory, ExitStack() as stack:
            state = Path(directory)
            output = state / "candidate"
            generated = state / "generated"
            generated.mkdir()
            (output / "runtime-config").mkdir(parents=True)
            previous = output / "previous"
            previous.mkdir()
            (previous / "receipt.json").write_text(json.dumps({"projects": projects}))
            (output / "workloads.json").write_text('{}')
            (output / "openlineage.yml").write_text('{}')
            snapshots = {project["id"]: state / project["id"] / "snapshot" for project in projects}
            plan = {"index": {"projects": projects}, "snapshots": snapshots}
            scope = {"worker_services": [], "platform_change": True, "changed_projects": []}
            stack.enter_context(patch.dict(deploy.os.environ))
            stack.enter_context(patch.object(deploy, "state_root", return_value=state))
            stack.enter_context(patch("reconcile_resources.CATALOG", generated / "resources.json"))
            stack.enter_context(patch.object(deploy, "publish_runtime_configuration"))
            stack.enter_context(patch.object(deploy, "current_states", return_value={"resources": {}}))
            stack.enter_context(patch.object(deploy, "verify_resources", return_value=[]))
            stack.enter_context(patch.object(resource_provisioning, "inspect_worker", return_value=(profile, worker)))
            stack.enter_context(patch.object(resource_provisioning, "worker_identity", return_value={}))
            inventory = stack.enter_context(patch.object(deploy, "issue_inventory", return_value=issue_snapshot))
            reconcile = stack.enter_context(patch.object(deploy, "reconcile", return_value={"resources": {}}))
            deploy.stage_resources(plan, output, "dev", scope, "b" * 40)

        inventory.assert_called_once_with()
        self.assertEqual(reconcile.call_count, 2)
        for observed, project in zip(reconcile.call_args_list, projects, strict=True):
            self.assertIs(observed.kwargs["issue_snapshot"], issue_snapshot)
            self.assertIs(observed.kwargs["effective_project"], project)
            self.assertTrue(observed.kwargs["require_network"])

    def test_dev_readiness_withholds_approved_volume_until_registered(self):
        project = {"id": "alpha", "environment": "development"}
        volume = {
            "type": "volume",
            "volume": "alpha_state",
            "mount_path": "/opt/airflow/project-state/alpha",
            "mode": "rw",
        }
        grant_hash = "a" * 64
        declaration = {
            "kind": "access",
            "id": "alpha_state",
            "commit": "b" * 40,
            "path": "airflow/contracts/access/alpha_state.yml",
            "request_sha256": grant_hash,
            "request": {"access": volume},
        }
        project["resource_envelopes"] = [declaration]
        registered = {"mount_path": volume["mount_path"], "mode": volume["mode"]}
        for volumes, expected in (
            ({}, (["access:alpha_state"], [])),
            ({"alpha": {"alpha_state": registered | {"mode": "ro"}}}, (["access:alpha_state"], [])),
            ({"alpha": {"alpha_state": registered}}, ([], [grant_hash])),
        ):
            with (
                self.subTest(volumes=volumes),
                patch.object(deploy, "fetch_request", return_value=declaration["request"]),
                patch.object(deploy, "envelope", return_value=declaration),
                patch.object(deploy, "approved_decision", return_value={"decision": "approve"}),
            ):
                self.assertEqual(deploy.resource_readiness(project, {}, {"volumes": volumes}), expected)

    def test_workerless_snapshot_requires_healthy_bootstrap_control(self):
        project = "airflow-management-production"
        required = ("api", "scheduler", "dag-processor", "triggerer")
        lines = "\n".join(f"{n} {service}" for n, service in enumerate(required))
        inspect = [
            {"Config": {"Labels": {"com.docker.compose.project": project,
                                   "com.docker.compose.service": service}},
             "State": {"Running": True, "Health": {"Status": "healthy"}}}
            for service in required
        ]
        with patch.object(deployment_snapshot, "compose_project", return_value=project):
            with (
                patch.object(deployment_snapshot.subprocess, "check_output", side_effect=[lines, json.dumps(inspect)]),
                self.assertRaisesRegex(RuntimeError, "Unhealthy or ambiguous"),
            ):
                deployment_snapshot.live_services()
            with patch.object(deployment_snapshot.subprocess, "check_output",
                              side_effect=[lines, json.dumps(inspect)]):
                self.assertEqual(set(deployment_snapshot.live_services(require_worker=False)), set(required))
            inspect[0]["State"]["Health"]["Status"] = "unhealthy"
            with (
                patch.object(deployment_snapshot.subprocess, "check_output", side_effect=[lines, json.dumps(inspect)]),
                self.assertRaisesRegex(deployment_snapshot.UnhealthyServices, "Unhealthy Airflow services: api"),
            ):
                deployment_snapshot.live_services(require_worker=False)

    def test_snapshot_retries_transient_health_without_accepting_bad_topology(self):
        healthy = {"triggerer": {"State": {"Health": {"Status": "healthy"}}}}
        failure = deployment_snapshot.UnhealthyServices("Unhealthy Airflow services: triggerer")
        with (
            patch.object(deployment_snapshot, "live_services", side_effect=[failure, healthy]) as inspect,
            patch.object(deployment_snapshot.time, "monotonic", side_effect=[0, 40]),
            patch.object(deployment_snapshot.time, "sleep") as sleep,
        ):
            self.assertEqual(deployment_snapshot.snapshot_services(require_worker=False), healthy)
            self.assertEqual(inspect.call_args_list, [call(require_worker=False)] * 2)
            sleep.assert_called_once_with(5)
        with (
            patch.object(deployment_snapshot, "live_services", side_effect=failure),
            patch.object(deployment_snapshot.time, "monotonic", side_effect=[0, 60]),
            self.assertRaisesRegex(deployment_snapshot.UnhealthyServices, "triggerer"),
        ):
            deployment_snapshot.snapshot_services(require_worker=False)
        with (
            patch.object(deployment_snapshot, "live_services", side_effect=RuntimeError("ambiguous")) as inspect,
            self.assertRaisesRegex(RuntimeError, "ambiguous"),
        ):
            deployment_snapshot.snapshot_services(require_worker=True)
        inspect.assert_called_once_with(require_worker=True)

    def test_control_start_waits_for_api_and_uses_same_rollback_model(self):
        env = Path("release.env")
        model = Path("previous/compose.json")
        with (
            patch.object(deploy, "compose") as compose,
            patch.object(deploy, "wait_for_service_health") as wait,
            patch.object(deploy.time, "monotonic", return_value=100),
        ):
            compose.attach_mock(wait, "wait")
            deploy.start_healthy_services(env, deploy.CONTROL_SERVICES, model=model)
            self.assertEqual(compose.mock_calls, [
                call(env, "up", "-d", "--no-deps", "api", model=model),
                call.wait(("api",), 640),
                call(env, "up", "-d", "--no-deps", "scheduler", "dag-processor", "triggerer", model=model),
                call.wait(("scheduler", "dag-processor", "triggerer"), 640),
            ])

    def test_unhealthy_api_blocks_dependants_and_can_recover_within_startup_window(self):
        with (
            patch.object(deploy, "compose") as compose,
            patch.object(deploy, "live_services", side_effect=[RuntimeError("unhealthy"), None, None]) as health,
            patch.object(deploy.time, "monotonic", side_effect=[0, 181]),
            patch.object(deploy.time, "sleep") as sleep,
        ):
            deploy.start_healthy_services(Path("release.env"), deploy.CONTROL_SERVICES, restart=True)
            sleep.assert_called_once_with(5)
            self.assertEqual(health.call_args_list, [
                call(expected_services=("api",)),
                call(expected_services=("api",)),
                call(expected_services=("scheduler", "dag-processor", "triggerer")),
            ])
            self.assertEqual(compose.call_args_list[0], call(Path("release.env"), "restart", "api", model=None))
        with (
            patch.object(deploy, "compose") as compose,
            patch.object(deploy, "live_services", side_effect=RuntimeError("unhealthy")),
            patch.object(deploy.time, "monotonic", side_effect=[0, 540]),
            self.assertRaisesRegex(RuntimeError, "did not become healthy: api"),
        ):
            deploy.start_healthy_services(Path("release.env"), deploy.CONTROL_SERVICES)
        compose.assert_called_once_with(Path("release.env"), "up", "-d", "--no-deps", "api", model=None)

    def test_phase_health_examines_only_the_requested_services(self):
        project = "airflow-management-production"
        lines = "one api\ntwo dag-processor"
        api = {
            "Config": {"Labels": {"com.docker.compose.project": project, "com.docker.compose.service": "api"}},
            "State": {"Running": True, "Health": {"Status": "healthy"}},
        }
        with (
            patch.object(deployment_snapshot, "compose_project", return_value=project),
            patch.object(deployment_snapshot.subprocess, "check_output",
                         side_effect=[lines, json.dumps([api])]) as docker,
        ):
            self.assertEqual(deployment_snapshot.live_services(expected_services=("api",)), {"api": api})
            self.assertEqual(docker.call_args.args[0], ["docker", "inspect", "one"])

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
            "components": ["airflow"],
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
                "locks": {"/tmp/airflow.lock":"core"},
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

    def test_empty_environment_still_enters_the_validated_control_rollout(self):
        with tempfile.TemporaryDirectory() as temp, ExitStack() as stack:
            stack.enter_context(patch.object(deploy, 'state_root', return_value=Path(temp)))
            stack.enter_context(patch.object(deploy, 'reviewed_main', return_value='a'*40))
            stack.enter_context(patch.object(deploy, 'command', return_value=''))
            stack.enter_context(patch.object(deploy, 'client'))
            stack.enter_context(patch.object(deploy, 'load_manifests', return_value=[]))
            prepare=stack.enter_context(patch.object(deploy, 'prepare', side_effect=ValueError('candidate rejected')))
            build=stack.enter_context(patch.object(deploy, 'build_release'))
            with self.assertRaisesRegex(ValueError, 'candidate rejected'):
                deploy.apply(Path(temp)/'candidate')
            prepare.assert_called_once()
            build.assert_not_called()

    def test_empty_control_rollout_keeps_native_idle_worker(self):
        plan={'index':{'projects':[]},'worker_images':{'worker':'candidate'}}
        with tempfile.TemporaryDirectory() as temp, patch.object(deploy,'authority',return_value={}):
            Path(temp,'workloads.json').write_text(json.dumps({'services':{'worker':{}}}))
            scope=deploy.rollout_scope(plan|{'output':temp},{'image':'old'},'candidate')
            self.assertTrue(scope['platform_change'])
            self.assertIsNone(scope['drain_projects'])
            self.assertEqual(scope['worker_services'],['worker'])
            self.assertEqual(scope['retire_worker_services'],[])

    def test_worker_drain_skips_deferred_project_without_profile(self):
        config = self.config | {"execution_profiles": {"group": {"service": "worker-alpha"}}}
        plan = {
            "index": {"projects": [
                self.project | {"requirements_lock_sha256": "next-lock"},
                {"id": "pending", "enabled": False},
            ]},
            "deferred_projects": {"pending": {"status": "NOT_VERIFIED"}},
        }
        receipt = {"image": "same-image", "projects": [self.project]}
        with patch.object(deploy, "authority", return_value=config):
            scope = deploy.rollout_scope(plan, receipt, "same-image")
        self.assertEqual(scope["changed_projects"], ["alpha"])
        self.assertEqual(scope["worker_services"], ["worker-alpha"])
        self.assertEqual(scope["drain_projects"], ["alpha"])

    def test_worker_resolution_waits_for_missing_profile(self):
        with (
            patch.object(resource_provisioning, "authority", return_value=self.config),
            patch.object(resource_provisioning, "docker") as docker,
            self.assertRaises(resource_provisioning.WorkerNotProvisioned),
        ):
            resource_provisioning.inspect_worker("pending")
        docker.assert_not_called()

    def test_selected_tools_require_their_actual_audited_environments(self):
        for component in ['dbt','dlt']:
            project=self.project|{'components':['airflow',component]}
            with self.assertRaisesRegex(ValueError,'selected component'):
                deploy.checked_runtime(project,self.config,self.audit)
            self.audit['img']['locks']['/tmp/'+component+'.lock']='tool-lock'
            self.assertEqual(deploy.checked_runtime(project,self.config,self.audit),'img')
        del self.audit['img']['locks']['/tmp/airflow.lock']
        with self.assertRaisesRegex(ValueError,'selected component'):
            deploy.checked_runtime(self.project,self.config,self.audit)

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
        grant.update(request_sha256="abc", project_id="alpha")
        with self.assertRaises(RuntimeError):
            deploy.verify_resources(self.project, states)
        grant["environment"] = "production"
        with self.assertRaises(RuntimeError):
            deploy.verify_resources(self.project, states)
        grant["environment"] = "development"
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

        self.assertEqual(len(deploy.list_dags(api)), 101)
        self.assertEqual(len(calls), 2)
        with self.assertRaises(RuntimeError):
            deploy.list_dags(lambda path: {"total_entries": 2, "dags": []})

    def test_same_fingerprint_requires_live_proof(self):
        plan = {
            "index": {"projects": [self.project]},
            "fingerprint": "f",
            "runtime_image": "img",
        }
        receipt = {
            "status": "PASS",
            "image": "platform",
            "runtime_image": "img",
            "fingerprint": "f",
            "projects": [self.project],
            "observed_versions": {"alpha.job": self.project["commit"]},
        }
        dag = {
            "dag_id": "alpha.job",
            "bundle_version": self.project["commit"],
            "is_paused": False,
        }

        def api(path):
            if "importErrors" in path:
                return {"total_entries": 0}
            return {"total_entries": 1, "dags": [dag]}

        with patch.object(deploy, "verify_live") as live:
            self.assertTrue(deploy.matches_receipt(receipt, plan, api, ROOT))
            live.assert_called_once_with("platform", ROOT, [self.project], worker_images=None, selected=None)
            with self.assertRaises(RuntimeError):
                deploy.verify_inventory(
                    api, receipt["observed_versions"], [self.project], paused=True
                )
            for key, value in [
                ("bundle_version", "wrong"),
                ("has_import_errors", True),
                ("is_stale", True),
            ]:
                with patch.dict(dag, {key: value}), self.assertRaises(RuntimeError):
                    deploy.matches_receipt(receipt, plan, api, ROOT)
            live.side_effect = RuntimeError("drift")
            with self.assertRaisesRegex(RuntimeError, "drift"):
                deploy.matches_receipt(receipt, plan, api, ROOT)

    def test_retained_release_without_request_evidence_needs_full_validation(self):
        plan = {"index": {"projects": [self.project]}, "fingerprint": "f", "runtime_image": "img",
                "requests": {"alpha": {}}}
        receipt = {"status": "PASS", "fingerprint": "f", "image": "platform", "runtime_image": "img",
                   "projects": [self.project], "observed_versions": {"alpha.job": self.project["commit"]}}
        with (patch.object(deploy, "verify_inventory"), patch.object(deploy, "verify_live") as live):
            self.assertFalse(deploy.matches_receipt(receipt, plan, None, ROOT))
            live.assert_called_once_with("platform", ROOT, [self.project], worker_images=None, selected={"alpha"})
            receipt["deployment_checks"] = {"alpha": {"status": "PASS"}}
            self.assertTrue(deploy.matches_receipt(receipt, plan, None, ROOT))

    def test_live_configuration_image_and_resource_drift(self):
        import hashlib

        req = {"kind": "runtime", "id": "approved", "request_sha256": "a"}
        self.project["resource_requirements"] = [req]
        identity = {"worker_boot_id": "boot", "network_namespace": "ns"}
        grant = identity | {
            "project_id": "alpha",
            "environment": "development",
            "request_sha256": "a",
            "status": "VERIFIED",
        }
        with tempfile.TemporaryDirectory() as temp, ExitStack() as stack:
            output = Path(temp)
            (output / "airflow.cfg").write_bytes(b"fixture")
            services = {
                name: {"Id": name, "Image": "image"} for name in ["api","scheduler","dag-processor","triggerer","worker"]
            }
            stack.enter_context(
                patch.object(deploy, "live_services", return_value=services)
            )
            stack.enter_context(
                patch.object(
                    deploy,
                    "current_states",
                    return_value={"resources": {"alpha:runtime:approved": grant}},
                )
            )
            stack.enter_context(patch("resource_provisioning.inspect_worker", return_value=({}, {"Id":"worker"})))
            worker = stack.enter_context(
                patch("resource_provisioning.worker_identity", return_value=identity)
            )
            command = stack.enter_context(
                patch.object(
                    deploy,
                    "command",
                    return_value=hashlib.sha256(b"fixture").hexdigest(),
                )
            )

            def check():
                deploy.verify_live("image", output, [self.project])

            check()
            for data, change in [
                (services["scheduler"], {"Image": "wrong"}),
                (grant, {"worker_boot_id": "old"}),
                (grant, {"expires_at": "2000-01-01T00:00:00Z"}),
                (grant, {"status": "REVOKED"}),
            ]:
                with patch.dict(data, change), self.assertRaises(RuntimeError):
                    check()
            worker.side_effect = [identity, identity | {"network_namespace": "new"}]
            with self.assertRaisesRegex(RuntimeError, "Worker changed"):
                check()
            command.return_value = "different"
            with self.assertRaisesRegex(RuntimeError, "configuration"):
                check()

    def test_incomplete_receipt_stops_before_new_snapshot(self):
        with (
            tempfile.TemporaryDirectory() as temp,
            patch.object(deploy, "ROOT", Path(temp)),
            patch.object(deploy, "command", return_value=""),
            patch.object(deploy, "reviewed_main"),
            patch.object(deploy, "prepare") as prepare,
        ):
            folder = Path(temp) / ".local/deployments"
            folder.mkdir(parents=True)
            for status in ("APPLYING", "ROLLED_BACK_PAUSED", "RESUMING"):
                (folder / "current.json").write_text(json.dumps({"status": status}))
                with self.assertRaisesRegex(RuntimeError, "Incomplete deployment"):
                    deploy.apply(folder / "new")
            prepare.assert_not_called()

    def test_explicit_recovery_keeps_rollback_receipt_while_gates_are_pending(self):
        failed, recovered, reviewed = '1' * 40, '2' * 40, '3' * 40
        beta = self.project | {'id': 'beta'}
        observed = {'alpha.job.run': self.project['commit'], 'beta.job.run': beta['commit']}
        receipt = {'status': 'PASS', 'manager_commit': recovered, 'projects': [self.project, beta],
                   'observed_versions': observed, 'image': 'img'}
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            state = root / '.local/deployments'
            previous = state / failed / 'previous'
            previous.mkdir(parents=True)
            (previous / 'compose.json').write_text('{}')
            (previous / 'receipt.json').write_text(json.dumps(receipt))
            (previous.parent / 'failure.json').write_text(json.dumps({
                'status': 'ROLLED_BACK_PAUSED', 'manager_commit': failed}))
            transition = receipt | {'status': 'ROLLED_BACK_PAUSED', 'target_manager': failed,
                                    'previous_snapshot': str(previous / 'compose.json'),
                                    'paused_intent': dict.fromkeys(observed, True)}
            current = state / 'current.json'
            current.write_text(json.dumps(transition))
            dags = [{'dag_id': name, 'bundle_version': sha, 'is_paused': True, 'tags':
                     ['deployment:disabled'] if name.startswith('alpha.') else []}
                    for name, sha in observed.items()]

            def api(path):
                if 'dagRuns' in path or 'importErrors' in path:
                    return {'total_entries': 0}
                return {'dags': dags, 'total_entries': len(dags)}

            manifests = [{'project_id': 'alpha', 'enabled': False}, {'project_id': 'beta', 'enabled': True}]
            with (
                patch.object(deploy, 'ROOT', root),
                patch.object(deploy, 'reviewed_main', return_value=reviewed),
                patch.object(deploy, 'command', return_value=''),
                patch.object(deploy, 'load_manifests', return_value=manifests),
                patch.object(deploy, 'client', return_value=api),
                patch.object(deploy, 'current_states', return_value={'projects': {'alpha': {'enabled': False}}}) as states,
                patch.object(deploy, 'verify_live') as verify_live,
                patch.object(deploy, 'prepare', return_value={'pending': ['beta']}) as prepare,
                patch.object(deploy, 'capture') as capture,
            ):
                target = state / reviewed
                self.assertEqual(deploy.apply(target, recover_rolled_back=failed)['status'], 'PENDING_APPROVAL')
                prepare.assert_called_once_with(target, receipt=receipt)
                verify_live.assert_called_once_with('img', previous, receipt['projects'],
                                                    worker_images=None, selected={'beta'}, development_recovery=True)
                prepare.reset_mock()
                self.assertEqual(deploy.apply(target)['status'], 'PENDING_APPROVAL')
                prepare.assert_called_once_with(target, receipt=receipt)
                states.return_value['projects']['alpha']['enabled'] = True
                with self.assertRaisesRegex(RuntimeError, 'already be blocked'):
                    deploy.apply(target, recover_rolled_back=failed)
                states.return_value['projects']['alpha']['enabled'] = False
                dags[0]['is_paused'] = False
                with self.assertRaisesRegex(RuntimeError, 'must remain paused'):
                    deploy.apply(target, recover_rolled_back=failed)
                capture.assert_not_called()
                self.assertEqual(json.loads(current.read_text()), transition)

    def test_failed_rollout_vs_post_commit_failure(self):
        for failure, development in (
            ("worker", False), ("checks", False), ("resume", False),
            ("notification", False), ("notification", True),
        ):
            with (
                self.subTest(failure=failure, development=development),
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
                (output / "workloads.json").write_text("{}")
                (output / "project-index.json").write_text("{}")
                (output / "openlineage.yml").write_text("transport: {}")
                (output / "previous/compose.json").write_text('{"services":{"api":{},"scheduler":{},"dag-processor":{},"worker":{},"triggerer":{}}}')
                stack.enter_context(patch("reconcile_resources.CATALOG",local/"generated/authorization/resources.json"))
                current = local / "deployments/current.json"
                current.write_text('{"status":"PASS","fingerprint":"old"}')
                # Exercise rollback in conformance and post-start refresh in DEV.
                projects = [self.project | {"environment": "conformance"}]
                if development:
                    projects = [
                        self.project | {"id": name, "deployment_resource_hashes": []}
                        for name in ("alpha", "beta")
                    ]
                plan = {
                    "index": {"projects": projects},
                    "fingerprint": "new",
                    "runtime_image": "img",
                    "snapshots": {p["id"]: str(root / p["id"] / "source") for p in projects},
                    "pending": [],
                    "resource_observations": {
                        p["id"]: {"worker_identity": {}, "status": "VERIFIED"} for p in projects
                    },
                }
                issue_snapshot = []
                patches = {
                    "reviewed_main": "head",
                    "prepare": plan,
                    "build_release": "new",
                    "rollout_scope":{"changed_projects":["alpha"],"worker_services":["worker"],"drain_projects":None,"platform_change":True},
                    "current_states":{"resources":{}},
                    "publish_runtime_configuration":None,
                    "stage_resources":None,
                    "refresh_bundle_ui":None,
                    "authority": {"repository": "org/manager"},
                    "validate_candidate": [
                        {"project_id": "alpha", "dag_ids": ["alpha.job.run"]}
                    ],
                    "verify_live": None,
                    "capture": output / "previous/compose.json",
                    "reconcile": {"resources": {}},
                    "issue_inventory": issue_snapshot,
                    "command": "",
                    "client": None,
                    "compose": None,
                    "wait_for_service_health": None,
                }
                stack.enter_context(patch.object(deploy, "ROOT", root))
                stack.enter_context(patch.dict(deploy.os.environ))
                stack.enter_context(patch("resource_provisioning.inspect_worker",return_value=({}, {"Id":"worker"})))
                stack.enter_context(patch("resource_provisioning.worker_identity",return_value={"worker_boot_id":"boot","network_namespace":"ns"}))
                stack.enter_context(patch.object(deploy,"refresh_control_endpoints"))
                mocks = {
                    k: stack.enter_context(patch.object(deploy, k, return_value=v))
                    for k, v in patches.items()
                }
                mocks["command"].side_effect = [
                    "",
                    '[{"Config":{"Image":"redis@sha256:abc"}}]',
                ]

                def api(path, *args, mocks=mocks):
                    if "dagRuns" in path:
                        return {"total_entries": 0}
                    if "importErrors" in path:
                        return {"total_entries": 0}
                    return {
                        "total_entries": 1,
                        "dags": [
                            {
                                "dag_id": "alpha.job.run",
                                "is_paused": mocks["compose"].call_count > 1,
                                "bundle_version": "b" * 40,
                            }
                        ],
                    }

                mocks["client"].return_value = api
                if failure == "worker":
                    def fail_candidate_worker(env, *args, model=None):
                        if model is None and "worker" in args:
                            raise RuntimeError("worker")

                    mocks["compose"].side_effect = fail_candidate_worker
                elif failure == "checks":
                    mocks["rollout_scope"].return_value["worker_services"].append(
                        "worker-candidate"
                    )
                    stack.enter_context(
                        patch.object(
                            deploy, "rollout_checks", side_effect=RuntimeError("checks")
                        )
                    )
                elif failure == "resume":
                    stack.enter_context(
                        patch.object(
                            deploy, "restore_pauses", side_effect=RuntimeError("resume")
                        )
                    )
                else:
                    stack.enter_context(
                        patch.object(
                            deploy,
                            "finish_publication",
                            side_effect=RuntimeError("notification"),
                        )
                    )
                with self.assertRaisesRegex(RuntimeError, failure):
                    deploy.apply(output)
                if development:
                    mocks["issue_inventory"].assert_called_once_with()
                    for observed, project in zip(mocks["reconcile"].call_args_list, projects, strict=True):
                        self.assertIs(observed.kwargs["issue_snapshot"], issue_snapshot)
                        self.assertIs(observed.kwargs["effective_project"], project)
                        self.assertTrue(observed.kwargs["require_network"])
                else:
                    mocks["issue_inventory"].assert_not_called()
                rolled_back = failure in ("worker", "checks")
                if rolled_back:
                    self.assertEqual(
                        json.loads(current.read_text())["status"], "ROLLED_BACK_PAUSED"
                    )
                    self.assertEqual(
                        json.loads((output / "previous/receipt.json").read_text())[
                            "status"
                        ],
                        "PASS",
                    )
                if failure == "checks":
                    mocks["stage_resources"].assert_called_once()
                    stop_calls = [
                        call.args
                        for call in mocks["compose"].call_args_list
                        if call.args[1] == "stop"
                    ]
                    self.assertEqual(
                        stop_calls,
                        [(output / "release.env", "stop", "worker-candidate")],
                    )
                if failure == "resume":
                    self.assertEqual(
                        json.loads(current.read_text())["status"], "RESUMING"
                    )
                if failure == "notification":
                    self.assertIn("publication_pending", json.loads(current.read_text()))
                version = "old" if rolled_back else "new"
                self.assertEqual(
                    json.loads(current.read_text())["fingerprint"], version
                )
                self.assertEqual((local / "generated/airflow.cfg").read_text(), version)
                self.assertEqual(
                    (output / "failure.json").exists(), rolled_back
                )

    def test_publication_without_issues_finishes_without_github(self):
        receipt = {
            "status": "PASS",
            "deployment_checks": {},
            "publication_pending": {"issues": {}},
        }
        with tempfile.TemporaryDirectory() as temp, patch.object(deploy, "gh") as gh:
            current = Path(temp) / "current.json"
            current.write_text(json.dumps(receipt))
            with (
                patch.dict(receipt["publication_pending"]["issues"], alpha=10),
                self.assertRaises(RuntimeError),
            ):
                deploy.finish_publication(current, receipt, {"requests": {}})
            deploy.finish_publication(current, receipt, {"requests": {}})
            gh.assert_not_called()
            self.assertEqual(
                json.loads(current.read_text()),
                {"status": "PASS", "deployment_checks": {}},
            )

    def test_retry_publication_checks_identity_without_redeploying(self):
        manifest = {
            "branch": "air-dev",
            "environment": "development",
            "commit_sha": "a" * 40,
        }
        request = {"issue": 10, "manifest": manifest}
        plan = {"requests": {"alpha": request}}
        matrix = {
            "status": "PASS",
            "branch": "air-dev",
            "project": "alpha",
            "environment": "development",
            "sha": "a" * 40,
            "manager": "head",
        }
        receipt = {
            "status": "PASS",
            "manager_commit": "head",
            "publication_pending": {"issues": {"alpha": 10}},
            "deployment_checks": {"alpha": matrix},
        }
        with (
            tempfile.TemporaryDirectory() as temp,
            patch.object(deploy, "gh") as gh,
            patch("deployment_requests.pages", return_value=[]) as pulls,
            patch("deployment_requests.publish_report") as report,
            patch("deployment_requests.retire_applied_predecessors") as retire,
        ):
            current = Path(temp) / "current.json"
            current.write_text(json.dumps(receipt))
            with patch.dict(request, issue=11), self.assertRaises(RuntimeError):
                deploy.finish_publication(current, receipt, plan)
            with (
                patch.dict(matrix, environment="production"),
                self.assertRaises(RuntimeError),
            ):
                deploy.finish_publication(current, receipt, plan)
            report.assert_not_called()
            gh.side_effect = [
                {"state": "open"},
                RuntimeError("network"),
                {"state": "closed"},
                {},
            ]
            with self.assertRaisesRegex(RuntimeError, "network"):
                deploy.finish_publication(current, receipt, plan)
            self.assertEqual(json.loads(current.read_text()), receipt)
            for _ in range(2):
                deploy.finish_publication(
                    current, json.loads(current.read_text()), plan
                )
            self.assertNotIn("publication_pending", json.loads(current.read_text()))
            retire.assert_called_once_with(deploy.authority()['repository'],manifest,10,pulls=[])
            pulls.assert_called_once()
            self.assertEqual(
                [call.args[0] for call in gh.call_args_list],
                ["GET", "PATCH", "GET", "POST"],
            )

    def test_dev_publication_reads_open_and_historical_pull_requests_once(self):
        projects = {"alpha": 10, "beta": 11}
        manifests = {
            project: {"project_id": project, "environment": "development", "branch": "air-dev", "commit_sha": "a" * 40}
            for project in projects
        }
        receipt = {
            "status": "PASS", "manager_commit": "head", "publication_pending": {"issues": projects},
            "deployment_checks": {
                project: {"status": "PASS", "project": project, "environment": "development", "branch": "air-dev",
                          "sha": "a" * 40, "manager": "head"}
                for project in projects
            },
        }
        plan = {"requests": {project: {"issue": issue, "manifest": manifests[project]} for project, issue in projects.items()}}
        with (
            tempfile.TemporaryDirectory() as temp,
            patch.object(deploy, "gh", return_value={"state": "closed"}),
            patch("deployment_requests.pages", return_value=[]) as pulls,
            patch("deployment_requests.publish_report"),
            patch("deployment_requests.retire_applied_predecessors") as retire,
        ):
            current = Path(temp) / "current.json"
            deploy.finish_publication(current, receipt, plan)
        pulls.assert_called_once_with(f"repos/{deploy.authority()['repository']}/pulls?state=all&base=main")
        self.assertEqual(retire.call_count, 2)
        self.assertIs(retire.call_args_list[0].kwargs["pulls"], retire.call_args_list[1].kwargs["pulls"])

    def test_source_fetch_failure_has_a_fixed_reason_without_transport_details(self):
        import reconcile_workflow as workflow

        with tempfile.TemporaryDirectory() as temp:
            state = Path(temp)
            (state / "secrets").mkdir()
            (state / "secrets/pdkp-git").touch()
            (state / "secrets/known_hosts").touch()
            (state / "resource-inputs/pdkp/repository.git").mkdir(parents=True)
            project = {"id":"pdkp", "repository":"git@github.com:owner/pdkp.git", "branch":"air-dev"}
            error = workflow.subprocess.CalledProcessError(128,['git','fetch'],stderr='private transport detail')
            with (patch.object(workflow,'state_root',return_value=state),
                  patch.object(workflow,'command',return_value=project['repository']),
                  patch.object(workflow.subprocess,'run',side_effect=error),
                  self.assertRaisesRegex(workflow.SourcePreparationError,'^SOURCE_FETCH_FAILED$')):
                workflow.prepare_source(project)

    def test_idle_worker_preserves_operational_grants_before_rollout(self):
        import reconcile_workflow as workflow

        old = self.project | {
            "commit": "a" * 40,
            "resource_envelopes": [{"kind": "runtime"}],
        }
        with tempfile.TemporaryDirectory() as temp, ExitStack() as stack:
            state = Path(temp)
            (state / "deployments").mkdir()
            (state / "deployments/current.json").write_text(
                json.dumps({"status": "PASS", "projects": [old]})
            )
            stack.enter_context(patch.dict(deploy.os.environ))
            for fn, result in [
                ("state_root", state),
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
            stack.enter_context(patch("resource_provisioning.read_worker_index",return_value={"projects":[old]}))
            prepare = stack.enter_context(
                patch.object(workflow, "prepare_source", return_value="effective")
            )
            api = stack.enter_context(patch.object(workflow, "client"))
            reconcile = stack.enter_context(patch.object(workflow, "reconcile"))
            self.assertEqual(
                workflow.run()["projects"][0]["status"], "AWAITING_ROLLOUT"
            )
            prepare.assert_called_once_with(old)
            api.assert_not_called()
            reconcile.assert_called_once_with(
                "alpha", old["commit"], "effective", effective_project=old
            )

    def test_candidate_worker_does_not_authorize_an_unpublished_release(self):
        import reconcile_workflow as workflow

        with tempfile.TemporaryDirectory() as temp, ExitStack() as stack:
            state = Path(temp)
            (state / "deployments").mkdir()
            receipt = state / "deployments/current.json"
            for name, result in {
                "state_root": state,
                "reviewed_main": "head",
                "load_manifests": [{"environment": "development"}],
                "project_binding": self.project,
                "prepare_source": "candidate",
                "current_states": {"resources": {}},
            }.items():
                stack.enter_context(patch.object(workflow, name, return_value=result))
            stack.enter_context(patch("deployment_requests.verify_promotion",return_value=42))
            stack.enter_context(
                patch("resource_provisioning.inspect_worker", return_value=({}, {"Id": "worker"}))
            )
            stack.enter_context(
                patch("resource_provisioning.read_worker_index", return_value={"projects": [self.project]})
            )
            reconcile = stack.enter_context(
                patch.object(workflow, "reconcile", return_value={"resources": {}})
            )
            save = stack.enter_context(patch.object(workflow, "atomic_json"))
            for status, projects in (
                ("ROLLED_BACK_PAUSED", []),
                ("PASS", [self.project | {"commit": "a" * 40}]),
            ):
                receipt.write_text(json.dumps({"status": status, "projects": projects}))
                self.assertEqual(
                    workflow.run()["projects"][0].get("status"), "AWAITING_ROLLOUT"
                )
            reconcile.assert_not_called()
            save.assert_not_called()

            receipt.write_text(json.dumps({"status": "ROLLED_BACK_PAUSED", "projects": [self.project]}))
            self.assertEqual(workflow.run()["projects"][0]["status"], "AWAITING_ROLLOUT")
            reconcile.assert_called_once_with(
                "alpha", self.project["commit"], "candidate", effective_project=self.project
            )
            save.assert_not_called()
            reconcile.reset_mock()

            receipt.write_text(json.dumps({"status": "PASS", "projects": [self.project]}))
            workflow.run()
            reconcile.assert_called_once_with("alpha", self.project["commit"], "candidate",deployment_issue=42)
            save.assert_called_once()
