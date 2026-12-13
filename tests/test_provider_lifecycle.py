"""Simulated SDK / Docker boundaries. Real TLS tests live in provider_acceptance.py."""

import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import native_connection
import network_policy
import resource_connection as driver


class WithoutTest:
    pass


class ProviderLifecycleTests(unittest.TestCase):
    def test_missing_native_test_ignores_sdk_success(self):
        sdk = Mock()
        sdk.Connection.return_value.get_hook.return_value = WithoutTest()
        origin = Path(__file__)
        installed = SimpleNamespace(
            version="7.1.2",
            files=[SimpleNamespace(name=origin.name, locate=lambda: origin)],
        )
        provider = {
            "package": "apache-airflow-providers-postgres",
            "hook": __name__ + ".WithoutTest",
        }
        with (
            patch.dict(sys.modules, {"airflow.sdk": sdk}),
            patch("importlib.metadata.distribution", return_value=installed),
            patch(
                "provision_connections.authority",
                return_value={"providers": {"postgres": provider}},
            ),
        ):
            self.assertEqual(
                native_connection.connectivity("example", {"conn_type": "postgres"})[
                    "status"
                ],
                "PENDING_PROVIDER",
            )
            sdk.Connection.return_value.test_connection.assert_not_called()

    @patch("native_connection.checked_connection")
    def test_native_test_must_return_true(self, connection):
        for result in (False, None, "true", 1):
            connection.return_value.test_connection.return_value = (
                result,
                "private diagnostic",
            )
            self.assertEqual(
                native_connection.connectivity("example", {}),
                {"status": "PENDING_CONNECTIVITY", "connectivity": "FAIL"},
            )

    @patch("network_policy.nft")
    def test_drop_must_apply_to_output(self, nft):
        chain = {
            "family": "inet",
            "table": "data_platform",
            "name": "output",
            "hook": "output",
            "type": "filter",
            "policy": "drop",
        }
        for override in (
            {"hook": "input"},
            {"policy": "accept"},
            {"table": "other"},
            {},
        ):
            nft.return_value = json.dumps({"nftables": [{"chain": chain | override}]})
            if override:
                with self.assertRaises(RuntimeError):
                    network_policy.apply("worker", "control", [("127.0.0.1", 5432)])
            else:
                self.assertEqual(
                    network_policy.apply("worker", "control", [("127.0.0.1", 5432)])[
                        "default_policy"
                    ],
                    "drop",
                )


class WorkerTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.folder = self.root / ".local/secrets"
        self.folder.mkdir(parents=True)
        for file in (
            "connections.json",
            "variables.json",
            "connection-credentials.json",
        ):
            (self.folder / file).write_text("{}")
        self.worker = {
            "Id": "worker",
            "HostConfig": {"NetworkMode": "control"},
            "Mounts": [],
            "Config": {"Hostname": "example"},
            "Image": "sha256:example",
        }
        self.identity = {"worker_boot_id": "boot", "network_namespace": "net"}
        self.network = self.identity | {
            "container_id": "worker",
            "default_policy": "drop",
        }
        self.item = {"project_id": "test", "request": {"connection": {"extra": {}}}}
        self.enterContext(patch.object(driver, "ROOT", self.root))
        self.enterContext(
            patch.object(driver, "inspect_worker", return_value=({}, self.worker))
        )
        self.inspect = self.enterContext(
            patch.object(driver, "worker_identity", return_value=self.identity)
        )
        self.run = self.enterContext(patch.object(driver.subprocess, "run"))

    def test_before_launch_require_worker_and_matching_acl(self):
        for change in (
            {"container_id": "other"},
            {"default_policy": "accept"},
            {"worker_boot_id": "old"},
            {"network_namespace": None},
        ):
            self.assertEqual(
                driver.provision_connection(self.item, network=self.network | change)[
                    0
                ],
                "PENDING_NETWORK_POLICY",
            )
        self.worker["HostConfig"]["NetworkMode"] = "host"
        self.assertEqual(
            driver.provision_connection(self.item, network=self.network)[0],
            "PENDING_NETWORK_POLICY",
        )
        self.run.assert_not_called()

    def test_only_exact_read_only_worker_files(self):
        ca = self.folder / "test.crt"
        ca.touch()
        dest = "/run/project-secrets/ca.crt"
        value = {"extra": {"sslrootcert": dest}}
        mount = {"Source": str(ca), "Destination": dest, "Type": "bind", "RW": False}
        self.worker["Mounts"] = [mount]
        self.assertEqual(
            driver.credential_mounts(self.worker, value), ["-v", f"{ca}:{dest}:ro"]
        )
        symlink = self.folder / "link"
        symlink.symlink_to(ca)
        for mounts in (
            [],
            [mount, mount],
            [mount | {"RW": True}],
            [mount | {"Type": "volume"}],
            [mount | {"Source": str(symlink)}],
            [mount | {"Source": __file__}],
        ):
            self.worker["Mounts"] = mounts
            with self.assertRaises(ValueError):
                driver.credential_mounts(self.worker, value)

    def test_worker_must_independently_confirm_and_not_restart(self):
        ok = SimpleNamespace(
            returncode=0, stdout='{"status":"VERIFIED","connectivity":"PASS"}'
        )
        drift = SimpleNamespace(returncode=0, stdout='{"status":"DRIFT"}')
        self.run.side_effect = [ok, drift, ok, ok, ok, ok]
        self.inspect.side_effect = (
            [self.identity] * 3
            + [self.identity | {"worker_boot_id": "restart"}]
            + [self.identity] * 2
        )
        for expected in ("DRIFT", "PENDING_NETWORK_POLICY", "VERIFIED"):
            status, _ = driver.provision_connection(self.item, network=self.network)
            self.assertEqual(status, expected)
        grant, verify = self.run.call_args_list[:2]
        self.assertIn("container:worker", grant.args[0])
        self.assertIn(self.worker["Image"], grant.args[0])
        self.assertEqual(verify.args[0][:4], ["docker", "exec", "-i", "worker"])
        self.assertEqual(json.loads(verify.kwargs["input"])["action"], "verify")

    def test_worker_failure_restores_previous_backend(self):
        backend = self.folder / "native-connections" / "connections.json"
        backend.parent.mkdir()
        original = {"example": {"login": "previous"}}

        def reply(command, **kwargs):
            if command[1] == "run":
                backend.write_text('{"example":{"login":"candidate"}}')
                return SimpleNamespace(
                    returncode=0, stdout='{"status":"VERIFIED","connectivity":"PASS"}'
                )
            return SimpleNamespace(returncode=0, stdout='{"status":"VERIFIED"}')

        self.run.side_effect = reply
        backend.write_text(json.dumps(original))
        with self.assertRaises(RuntimeError):
            driver.provision_connection(self.item, network=self.network)
        self.assertEqual(json.loads(backend.read_text()), original)

    def test_denied_egress_prevents_provider_launch_even_after_approval(self):
        import reconcile_resources as coordinator

        item = self.item | {
            "kind": "connection",
            "id": "example",
            "request_sha256": "a" * 64,
            "bindings": {},
        }
        project = {
            "environment": "conformance",
            "commit": "b" * 40,
            "resource_envelopes": [item | {"path": "fixture.yml", "commit": "b" * 40}],
        }
        (self.root / "policies").mkdir()
        (self.root / "policies/legacy-approvals.json").write_text("{}")
        self.enterContext(patch.object(coordinator, "ROOT", self.root))
        for name, value in (
            ("issue_inventory", []),
            ("envelope", item),
            ("find_issue", {"number": 7}),
            ("decode_issue", item),
            ("decision", {"decision": "approve"}),
            ("reconcile_issue", None),
        ):
            self.enterContext(patch.object(coordinator, name, return_value=value))
        self.enterContext(
            patch("resource_requests.fetch_request", return_value=item["request"])
        )
        self.enterContext(
            patch("connection_visibility.reconcile_visibility", return_value={})
        )
        self.enterContext(
            patch.object(
                coordinator, "reconcile_network", side_effect=RuntimeError("denied")
            )
        )
        grant = self.enterContext(patch.object(driver, "provision_connection"))
        states = coordinator.reconcile(
            "test",
            project["commit"],
            self.root,
            state_path=self.root / "state.json",
            effective_project=project,
        )
        self.assertEqual(
            states["resources"]["test:connection:example"]["status"],
            "PENDING_NETWORK_POLICY",
        )
        grant.assert_not_called()
