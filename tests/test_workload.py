"""Generate real Compose models using fictitious registrations. No Docker daemon."""

import copy
import json
import shutil
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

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

    def test_development_layout_withholds_unapproved_volumes_and_credentials(self):
        access, connection = self.alpha["resource_envelopes"]
        access["request_sha256"] = "a" * 64
        connection["request_sha256"] = "b" * 64
        self.alpha["deployment_resource_hashes"] = [access["request_sha256"]]
        self.alpha["dbt_profile_ready"] = False
        worker = overlay([self.alpha], self.policy)["services"]["worker"]
        mounts = {mount["target"] for mount in worker["volumes"]}
        self.assertIn(self.alpha["dlt_state_dir"], mounts)
        self.assertFalse(any(path.startswith("/run/project-secrets/") for path in mounts))
        self.assertNotIn("/opt/airflow/dbt-profiles/alpha", mounts)
        self.assertNotIn("AIRFLOW_CONN_ALPHA_RAW", worker["environment"])
        self.assertEqual(self.alpha["resource_envelopes"], [access, connection])
        self.alpha["environment"] = "production"
        with self.assertRaisesRegex(ValueError, "only allowed in development"):
            overlay([self.alpha], self.policy, target_environment="prd")

    def test_volume_initialization_uses_runtime_uid(self):
        with patch.dict("os.environ", {"AIRFLOW_RUNTIME_UID": "999"}):
            init = overlay([self.alpha], self.policy)["services"]["volume-init"]
        self.assertIn("chown 999:0 /data /logs /bundles /lineage-events", init["command"][0])

    def test_multi_worker_initialization_retains_private_directory_mode(self):
        target="/opt/airflow/project-state/alpha/auth"
        volume="airflow-management_alpha-auth"
        self.policy['volumes']['alpha'][volume]={'mount_path':target,'mode':'rw','directory_mode':'0700'}
        self.alpha['resource_envelopes'].append({'project_id':'alpha','environment':'development',
            'kind':'access','request':{'access':{'type':'volume','volume':volume,'mount_path':target,'mode':'rw'}}})
        self.policy['project_profiles']={pid:pid for pid in ['alpha','beta']}
        self.policy['execution_profiles']={pid:{'service':'worker-'+pid,'queue':pid,
            'scope':'project','trusted_projects':[pid],'max_cpu':1,'max_memory_mb':512,
            'max_concurrent_tasks':1} for pid in ['alpha','beta']}
        model=overlay([self.alpha,self.beta],self.policy)
        command=model['services']['volume-init']['command'][0]
        operations=[part.strip().split() for part in command.split('&&')]
        modes=[args[1] for args in operations if args[0]=='chmod' and target in args[2:]]
        self.assertTrue(modes)
        self.assertEqual(modes[-1],'0700')
        self.assertIn('mkdir -p /opt/airflow/project-state/alpha/development',command)
        self.assertNotIn('chown -R',command)

    def test_https_proxy_network_is_scoped_to_its_worker_and_environment(self):
        self.policy['project_profiles'] = {pid: pid for pid in ('alpha', 'beta')}
        self.policy['execution_profiles'] = {
            pid: {'service': 'worker-' + pid, 'queue': pid, 'scope': 'project', 'trusted_projects': [pid],
                  'max_cpu': 1, 'max_memory_mb': 512, 'max_concurrent_tasks': 1}
            for pid in ('alpha', 'beta')
        }
        route = {'worker_network': 'airflow-management_alpha-https-proxy'}
        self.alpha['resource_envelopes'].append({
            'project_id': 'alpha', 'environment': 'development', 'kind': 'access',
            'request': {'access': {'type': 'network'}}, 'bindings': {'https_proxy': route},
        })
        model = overlay([self.alpha, self.beta], self.policy)
        self.assertEqual(model['networks'], {'alpha-https-proxy': {
            'name': 'airflow-management_alpha-https-proxy', 'external': True,
        }})
        self.assertEqual(model['services']['worker-alpha']['networks'], ['alpha-https-proxy'])
        self.assertNotIn('networks', model['services']['worker-beta'])
        endpoint = {'worker_network': 'airflow-management_alpha-private-alpha-paperless'}
        self.alpha['resource_envelopes'].append({
            'project_id': 'alpha', 'environment': 'development', 'kind': 'access',
            'request': {'access': {'type': 'network', 'host': 'alpha-paperless'}},
            'bindings': {'private_endpoint': endpoint},
        })
        model = overlay([self.alpha, self.beta], self.policy)
        self.assertEqual(model['services']['worker-alpha']['networks'],
                         ['alpha-https-proxy', 'alpha-private-alpha-paperless'])
        self.assertNotIn('networks', model['services']['worker-beta'])
        endpoint['worker_network'] = 'airflow-management-production_alpha-private-alpha-paperless'
        with self.assertRaisesRegex(ValueError, 'another project or environment'):
            overlay([self.alpha, self.beta], self.policy)
        endpoint['worker_network'] = 'airflow-management_alpha-private-alpha-paperless'
        route['worker_network'] = 'airflow-management-production_alpha-https-proxy'
        with self.assertRaisesRegex(ValueError, 'another project or environment'):
            overlay([self.alpha, self.beta], self.policy)
        route['worker_network'] = 'airflow-management_alpha-https-proxy'
        self.policy['execution_profiles']['alpha']['scope'] = 'shared'
        with self.assertRaisesRegex(ValueError, 'dedicated project worker'):
            overlay([self.alpha, self.beta], self.policy)

    def test_postgres_private_endpoint_is_routed_using_effective_host(self):
        self.policy['project_profiles'] = {pid: pid for pid in ('alpha', 'beta')}
        self.policy['execution_profiles'] = {
            pid: {'service': 'worker-' + pid, 'queue': pid, 'scope': 'project', 'trusted_projects': [pid],
                  'max_cpu': 1, 'max_memory_mb': 512, 'max_concurrent_tasks': 1}
            for pid in ('alpha', 'beta')
        }
        host = 'alpha-mesh-dev'
        name = f'alpha-private-{host}'
        network = f'airflow-management_{name}'
        connection = self.alpha['resource_envelopes'][1]
        self.policy['credential_refs']['alpha']['host'] = host
        connection['request']['connection']['host'] = None
        connection['bindings'] = {'connection': connection['request']['connection'] | {'host': host},
                                  'private_endpoint': {'worker_network': network}}

        model = overlay([self.alpha, self.beta], self.policy)
        self.assertEqual(model['networks'], {name: {'name': network, 'external': True}})
        self.assertEqual(model['services']['worker-alpha']['networks'], [name])
        self.assertNotIn('networks', model['services']['worker-beta'])
        connection['bindings']['private_endpoint']['worker_network'] = f'airflow-management-production_{name}'
        with self.assertRaisesRegex(ValueError, 'another project or environment'):
            overlay([self.alpha, self.beta], self.policy)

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

        def model(override=None):
            return json.loads(
                release.compose(
                    root,
                    "dev",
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
        overlay_file.write_text(
            json.dumps(overlay([self.alpha, self.project("beta")], self.policy))
        )
        config = model()
        mounts = {m["target"]: m for m in config["services"]["worker"]["volumes"]}
        for key in ("alpha", "beta"):
            self.assertTrue(mounts["/run/project-secrets/" + key + ".crt"]["read_only"])
            self.assertTrue(mounts["/run/airflow-secrets/" + key + "-git"]["read_only"])
            self.assertEqual(
                mounts["/opt/airflow/project-state/" + key]["source"], key + "-state"
            )
        self.assertNotIn("casa", json.dumps(config))
        overrides = release.override(
            {"services": dict.fromkeys(config["services"], IMAGE)}, "d" * 64, config
        )
        cold = model(overrides)
        for service in cold["services"].values():
            self.assertEqual(service["restart"], "no")
            self.assertEqual(service["image"], IMAGE)

    def test_combined_bootstrap_creates_dev_lineage_before_preparing_prd(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        revision = "a" * 40
        architecture = "linux/amd64"
        lineage = "fixture_lineage"
        models = {
            "dev": {"name": "fixture", "services": {"api": {}},
                    "networks": {"lineage": {"name": lineage, "internal": True}}},
            "prd": {"name": "fixture-production", "services": {"api": {}},
                    "networks": {"lineage": {"name": lineage, "external": True}}},
        }
        records = {env: {"runtimes": [], "network_control": IMAGE} for env in models}
        manifest = root / "manifest.json"
        manifest.write_text(json.dumps({
            "format": 2, "platform": architecture, "manager_commit": revision,
            "images_sha256": "a" * 64,
            "environments": {env: record | {"services": {"api": IMAGE}} for env, record in records.items()},
        }))
        digest = release.sha(manifest)
        args = SimpleNamespace(kit=root, sha256=digest, environment="all", images_only=False,
                               dry_run=False, operation="bootstrap")
        created = []
        networks = {}
        lineage_isolated = True
        prd_interrupted = False

        def docker(*command):
            if command[:3] == ("docker", "network", "ls"):
                return "\n".join(networks)
            if command[:3] == ("docker", "network", "inspect"):
                return json.dumps([{
                    "Internal": lineage_isolated,
                    "Labels": {release.LABEL: networks[command[3]]},
                }])
            self.assertEqual(command[:3], ("docker", "volume", "ls"))
            return ""

        def create(checkout, env, operation, *flags, override):
            self.assertEqual(operation, "create")
            if env == "dev":
                networks[lineage] = override["networks"]["lineage"]["labels"][release.LABEL]
            else:
                self.assertEqual(networks[lineage], digest)
                if prd_interrupted:
                    raise RuntimeError("Interrupted PRD create")
            created.append(models[env]["name"])

        def containers(project):
            if project not in created:
                return {}
            return {"api": {"Config": {"Labels": {release.LABEL: digest, "com.docker.compose.config-hash": "cfg"}},
                            "Image": IMAGE, "State": {"Status": "created"},
                            "HostConfig": {"RestartPolicy": {"Name": "no"}}}}

        def recover():
            return release.recover(args, root, models, records, revision, architecture)

        with (
            patch.object(release, "command", side_effect=docker),
            patch.object(release, "containers", side_effect=containers),
            patch.object(release, "hashes", return_value={"api": "cfg"}),
            patch.object(release, "compose", side_effect=create),
            patch.object(release, "image_transfer", return_value=[]),
        ):
            models["dev"]["networks"]["control"] = {"name": "fixture-postgres", "internal": True}
            models["prd"]["networks"]["postgres"] = {"name": "fixture-postgres", "external": True}
            with self.assertRaisesRegex(ValueError, "Required external network missing"):
                recover()
            self.assertEqual(created, [])
            del models["dev"]["networks"]["control"]
            del models["prd"]["networks"]["postgres"]

            networks[lineage] = "foreign"
            with self.assertRaisesRegex(ValueError, "Foreign network requires review"):
                recover()
            self.assertEqual(created, [])
            del networks[lineage]

            args.dry_run = True
            self.assertEqual(recover()["missing_services"], {"dev": ["api"], "prd": ["api"]})
            self.assertEqual(created, [])
            args.dry_run = False
            prd_interrupted = True
            with self.assertRaisesRegex(RuntimeError, "Interrupted PRD create"):
                recover()
            self.assertEqual(created, ["fixture"])

            prd_interrupted = False
            lineage_isolated = False
            with self.assertRaisesRegex(ValueError, "Shared lineage network differs"):
                recover()
            self.assertEqual(created, ["fixture"])
            lineage_isolated = True
            self.assertEqual(recover()["status"], "CREATED_STOPPED")
            self.assertEqual(created, ["fixture", "fixture-production"])
            self.assertEqual(recover()["status"], "VERIFIED_STOPPED")
            self.assertEqual(created, ["fixture", "fixture-production"])
