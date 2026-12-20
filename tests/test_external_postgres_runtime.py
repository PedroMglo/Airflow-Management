"""Synthetic topology/CA/DNS observations; no Docker, resolver or server calls."""

import copy
import hashlib
import json
import socket
import sys
import tempfile
import unittest
from contextlib import ExitStack
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import resource_provisioning as provision

from scripts import workload

PROJECT = "sample"
NETWORK = "airflow-management_sample-external-postgres"
HOST = "postgres.source.example"


class ExternalPostgresRuntime(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        (Path(self.tmp.name) / "secrets").mkdir()
        self.ca = Path(self.tmp.name) / "secrets" / "ca.crt"
        self.ca.write_bytes(b"PUBLIC CA FIXTURE")
        self.route = {
            "environment": "dev",
            "hostname": HOST,
            "port": 5432,
            "worker_network": NETWORK,
            "addresses": [{"ipv4": "10.77.1.9", "scope": "rfc1918"}],
            "instance": "origin-fixture",
            "system_identifier_sha256": "a" * 64,
            "server_ca_sha256": hashlib.sha256(self.ca.read_bytes()).hexdigest(),
            "project_id": PROJECT,
            "conn_id": "sample_reader",
        }
        self.policy = {
            "network_destinations": {
                HOST: {
                    "ports": [5432],
                    "external_postgres": {PROJECT: {"sample_reader": self.route}},
                }
            }
        }
        self.connection = {
            "conn_type": "postgres",
            "conn_id": "sample_reader",
            "host": HOST,
            "port": 5432,
            "schema": "source_fixture",
            "login": "sample_reader",
            "extra": {
                "sslmode": "verify-full",
                "sslrootcert": "/run/project-secrets/server-ca.crt",
            },
        }
        self.item = {
            "kind": "connection",
            "id": "sample_reader",
            "project_id": PROJECT,
            "request": {
                "request": {"project_id": PROJECT},
                "connection": self.connection,
            },
            "bindings": {
                "connection": copy.deepcopy(self.connection),
                "external_postgres": copy.deepcopy(self.route),
            },
        }
        self.profile = {"scope": "project", "trusted_projects": [PROJECT]}
        self.worker = {
            "Id": "worker-fixture",
            "NetworkSettings": {"Networks": {NETWORK: {}, NETWORK + "-bootstrap": {}}},
            "Config": {"Hostname": "worker-fixture"},
            "Mounts": [
                {
                    "Type": "bind",
                    "Destination": self.connection["extra"]["sslrootcert"],
                    "Source": str(self.ca),
                    "RW": False,
                }
            ],
        }
        self.network = {
            "Name": NETWORK,
            "Driver": "bridge",
            "Internal": False,
            "Containers": {"worker-fixture": {}},
        }
        self.bootstrap = {
            "Name": NETWORK + "-bootstrap",
            "Driver": "bridge",
            "Internal": True,
            "Containers": {"worker-fixture": {}},
        }

    def observe(self, *, expected="default", dns="default", allow_unattached=False):
        value = self.route if expected == "default" else expected
        addresses = ["10.77.1.9"] if dns == "default" else dns
        with ExitStack() as stack:
            stack.enter_context(
                patch.object(provision, "environment", return_value={"id": "dev"})
            )
            stack.enter_context(
                patch.object(
                    provision, "compose_project", return_value="airflow-management"
                )
            )
            stack.enter_context(
                patch.object(provision, "external_postgres_binding", return_value=value)
            )

            def topology(*args):
                if args == ("network", "inspect", NETWORK + "-bootstrap"):
                    return json.dumps([self.bootstrap])
                if args == ("network", "inspect", NETWORK):
                    return json.dumps([self.network])
                raise AssertionError("Unexpected Docker operation")

            stack.enter_context(
                patch.object(provision, "state_root", return_value=Path(self.tmp.name))
            )
            docker = stack.enter_context(
                patch.object(provision, "docker", side_effect=topology)
            )
            resolve = stack.enter_context(
                patch.object(
                    provision.socket,
                    "getaddrinfo",
                    return_value=[
                        (socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, 5432))
                        for ip in addresses
                    ],
                )
            )
            result = provision.verified_external_postgres(
                self.item,
                self.profile,
                self.worker,
                self.policy,
                allow_unattached=allow_unattached,
            )
            return result, docker.call_args_list, resolve.call_args_list

    def test_exact_external_route_resolves_only_ipv4_port_without_origin_inspection(
        self,
    ):
        result, calls, dns = self.observe()
        self.assertEqual(result, {("10.77.1.9", 5432)})
        self.assertEqual(
            [x.args for x in calls],
            [
                ("network", "inspect", NETWORK + "-bootstrap"),
                ("network", "inspect", NETWORK),
            ],
        )
        self.assertEqual(dns[0].args, (HOST, 5432, socket.AF_INET, socket.SOCK_STREAM))

    def test_literal_ipv4_uses_no_dns(self):
        self.connection["host"] = "10.77.1.9"
        self.item["bindings"]["connection"]["host"] = "10.77.1.9"
        self.route["hostname"] = "10.77.1.9"
        self.item["bindings"]["external_postgres"] = copy.deepcopy(self.route)
        result, _, dns = self.observe()
        self.assertEqual(result, {("10.77.1.9", 5432)})
        self.assertEqual(dns, [])

    def test_preflight_can_only_accept_an_empty_unattached_outbound_network(self):
        del self.worker["NetworkSettings"]["Networks"][NETWORK]
        self.network["Containers"] = {}
        self.assertEqual(self.observe(allow_unattached=True)[0], {("10.77.1.9", 5432)})
        with self.assertRaises(ValueError):
            self.observe()
        self.network["Containers"] = {"other": {}}
        with self.assertRaises(ValueError):
            self.observe(allow_unattached=True)

    def test_internal_bootstrap_network_cannot_be_missing_or_shared(self):
        for change in ("missing", "public", "shared"):
            old = copy.deepcopy(self.worker), copy.deepcopy(self.bootstrap)
            if change == "missing":
                del self.worker["NetworkSettings"]["Networks"][NETWORK + "-bootstrap"]
            elif change == "public":
                self.bootstrap["Internal"] = False
            else:
                self.bootstrap["Containers"]["other"] = {}
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.observe()
            self.worker, self.bootstrap = old

    def test_removed_changed_or_unapproved_optin_has_no_fallback(self):
        for expected in (None, self.route | {"instance": "another-origin"}):
            with self.subTest(expected=expected), self.assertRaises(ValueError):
                self.observe(expected=expected)
        del self.item["bindings"]["external_postgres"]
        with self.assertRaises(ValueError):
            self.observe()

    def test_dns_set_must_be_exact_not_a_subset(self):
        for dns in ([], ["10.77.1.8"], ["10.77.1.9", "10.77.1.8"], ["::1"]):
            with self.subTest(dns=dns), self.assertRaises(ValueError):
                self.observe(dns=dns)

    def test_dedicated_worker_network_and_environment_are_required(self):
        for field, value in (
            ("scope", "shared"),
            ("trusted_projects", [PROJECT, "other"]),
        ):
            old = copy.deepcopy(self.profile)
            self.profile[field] = value
            with self.subTest(field=field), self.assertRaises(ValueError):
                self.observe()
            self.profile = old
        for field, value in (
            ("environment", "prd"),
            ("hostname", "another.example"),
            ("worker_network", "other_sample-external-postgres"),
            ("port", 6432),
        ):
            original = self.route[field]
            self.route[field] = value
            self.item["bindings"]["external_postgres"] = copy.deepcopy(self.route)
            with self.subTest(field=field), self.assertRaises(ValueError):
                self.observe()
            self.route[field] = original

    def test_network_must_be_outbound_bridge_with_only_this_worker(self):
        for key, value in (
            ("Driver", "host"),
            ("Internal", True),
            ("Containers", {"worker-fixture": {}, "other": {}}),
            ("Containers", {}),
            ("Name", "other"),
        ):
            old = copy.deepcopy(self.network)
            self.network[key] = value
            with self.subTest(field=key), self.assertRaises(ValueError):
                self.observe()
            self.network = old

    def test_ca_must_be_exact_regular_public_file_mounted_readonly(self):
        for change in (
            "missing",
            "writable",
            "volume",
            "duplicate",
            "digest",
            "symlink",
        ):
            old = copy.deepcopy(self.worker["Mounts"])
            if change == "missing":
                self.worker["Mounts"] = []
            elif change == "writable":
                self.worker["Mounts"][0]["RW"] = True
            elif change == "volume":
                self.worker["Mounts"][0]["Type"] = "volume"
            elif change == "duplicate":
                self.worker["Mounts"] *= 2
            elif change == "digest":
                self.ca.write_bytes(b"CHANGED PUBLIC CA")
            elif change == "symlink":
                link = Path(self.tmp.name) / "link.crt"
                link.symlink_to(self.ca)
                self.worker["Mounts"][0]["Source"] = str(link)
            with self.subTest(change=change), self.assertRaises(ValueError):
                self.observe()
            self.worker["Mounts"] = old
            self.ca.write_bytes(b"PUBLIC CA FIXTURE")

    def test_key_mount_is_never_read(self):
        key = Path(self.tmp.name) / "reader.key"
        key.write_bytes(b"PRIVATE FIXTURE DO NOT READ")
        self.worker["Mounts"].append(
            {
                "Type": "bind",
                "RW": False,
                "Source": str(key),
                "Destination": "/run/project-secrets/reader.key",
            }
        )
        original = Path.read_bytes
        reads = []

        def read(path):
            reads.append(path)
            return original(path)

        with patch.object(Path, "read_bytes", read):
            self.observe()
        self.assertEqual(reads, [self.ca])

    def test_arbitrary_host_ca_path_is_rejected_before_read_even_with_matching_hash(
        self,
    ):
        outside = Path(self.tmp.name) / "unapproved.crt"
        outside.write_bytes(b"PUBLIC CA FIXTURE")
        self.worker["Mounts"][0]["Source"] = str(outside)
        with patch.object(Path, "read_bytes") as read, self.assertRaises(ValueError):
            self.observe()
        read.assert_not_called()

    def test_default_drop_precedes_attachment_and_proof_follows_verified_second_acl(
        self,
    ):
        self._reconcile_order()

    def test_acl_failure_or_restart_never_releases_the_waiting_entrypoint(self):
        for fault in ("first-acl", "second-acl", "restart", "membership"):
            with self.subTest(fault=fault):
                self._reconcile_order(fault)

    def test_compensation_does_not_disconnect_a_preexisting_attachment(self):
        self._reconcile_order("second-acl", preexisting=True)

    def _reconcile_order(self, fault=None, *, preexisting=False):
        events = []
        worker = copy.deepcopy(self.worker)
        if not preexisting:
            del worker["NetworkSettings"]["Networks"][NETWORK]
        current = copy.deepcopy(self.worker)
        challenge = {"nonce": "synthetic-challenge"}

        def docker(*args):
            if args[0] == "ps":
                return "platform"
            if args == ("network", "connect", NETWORK, worker["Id"]):
                self.assertIn("acl", events)
                events.append("connect")
                return ""
            if args == ("network", "disconnect", NETWORK, worker["Id"]):
                self.assertFalse(preexisting)
                events.append("disconnect")
                return ""
            if args == ("inspect", worker["Id"]):
                return json.dumps([current])
            return json.dumps(
                [
                    {
                        "NetworkSettings": {
                            "Networks": {"default": {"IPAddress": "172.20.0.2"}}
                        }
                    }
                ]
            )

        def apply(*args):
            events.append("acl")
            self.assertEqual(args[2][-1], ("172.20.0.2", 8080))
            count = events.count("acl")
            if (fault == "first-acl" and count == 1) or (
                fault == "second-acl" and count == 2
            ):
                raise RuntimeError("ACL refused")
            return {"default_policy": "drop"}

        def bootstrap(*args):
            events.append("challenge")
            return challenge

        def release(*args, **kwargs):
            self.assertEqual(events.count("acl"), 2)
            self.assertEqual(kwargs["expected_challenge"], challenge)
            self.assertEqual(args[0], current)
            events.append("release")

        def verify(*args, **kwargs):
            if fault == "membership" and not kwargs.get("allow_unattached"):
                raise ValueError("membership drift")
            return {("10.77.1.9", 5432)}

        with (
            patch.object(
                provision, "inspect_worker", return_value=(self.profile, worker)
            ),
            patch.object(
                provision,
                "authority",
                return_value={"network_control_image": "fixture"},
            ),
            patch.object(
                provision,
                "worker_identity",
                side_effect=[{"boot": 1}, {"boot": 2 if fault == "restart" else 1}],
            ),
            patch.object(
                provision, "compose_project", return_value="airflow-management"
            ),
            patch.object(provision, "github_git_endpoints", return_value=set()),
            patch.object(provision, "docker", side_effect=docker),
            patch.object(
                provision,
                "verified_external_postgres",
                side_effect=verify,
            ),
            patch.object(
                provision, "network_bootstrap_challenge", side_effect=bootstrap
            ),
            patch.object(
                provision, "release_network_bootstrap", side_effect=release
            ) as final,
            patch.object(provision, "apply_network", side_effect=apply),
        ):
            if fault:
                with self.assertRaises((RuntimeError, ValueError)):
                    provision.reconcile_network(PROJECT, [self.item])
                final.assert_not_called()
            else:
                provision.reconcile_network(PROJECT, [self.item])
        if not fault:
            self.assertEqual(events, ["challenge", "acl", "connect", "acl", "release"])
        elif fault == "first-acl" or preexisting:
            self.assertNotIn("connect", events)
            self.assertNotIn("disconnect", events)
        else:
            self.assertEqual(events[-1], "disconnect")

    def test_runtime_rejection_prevents_private_or_generic_fallback(self):
        def docker(*args):
            if args[0] == "ps":
                return "platform"
            return json.dumps(
                [
                    {
                        "NetworkSettings": {
                            "Networks": {"default": {"IPAddress": "172.20.0.2"}}
                        }
                    }
                ]
            )

        with (
            patch.object(
                provision, "inspect_worker", return_value=(self.profile, self.worker)
            ),
            patch.object(provision, "authority", return_value={}),
            patch.object(provision, "worker_identity", return_value={"pid": 1}),
            patch.object(
                provision, "compose_project", return_value="airflow-management"
            ),
            patch.object(provision, "github_git_endpoints", return_value=set()),
            patch.object(provision, "docker", side_effect=docker),
            patch.object(
                provision, "verified_external_postgres", side_effect=ValueError("drift")
            ),
            patch.object(provision, "verified_private_endpoint") as private,
            patch.object(provision, "apply_network") as apply,
            self.assertRaisesRegex(ValueError, "drift"),
        ):
            provision.reconcile_network(PROJECT, [self.item])
        private.assert_not_called()
        apply.assert_not_called()

    def test_overlay_scope_and_drift_checks(self):
        project = {"id": PROJECT, "enabled": True, "resource_envelopes": [self.item]}
        selected = {"id": "dev", "compose_project": "airflow-management"}
        with patch.object(
            workload, "external_postgres_binding", return_value=self.route
        ):
            networks = workload._external_postgres_networks(
                [project], self.profile, {}, selected
            )
        self.assertEqual(
            networks, {"sample-external-postgres": {"name": NETWORK, "external": True}}
        )
        self.assertNotIn("driver", networks["sample-external-postgres"])
        with (
            patch.object(workload, "external_postgres_binding", return_value=None),
            self.assertRaises(ValueError),
        ):
            workload._external_postgres_networks([project], self.profile, {}, selected)
        with (
            patch.object(
                workload, "external_postgres_binding", return_value=self.route
            ),
            self.assertRaises(ValueError),
        ):
            workload._external_postgres_networks(
                [project], self.profile, {}, {"id": "prd", "compose_project": "other"}
            )

    def test_overlay_boot_attaches_only_internal_bootstrap_plus_existing_private_routes(
        self,
    ):
        private_name = "sample-private-mesh"
        proxy_name = "sample-https-proxy"
        items = [
            self.item,
            {
                "kind": "access",
                "project_id": PROJECT,
                "request": {
                    "access": {"type": "network", "host": "mesh", "port": 5432}
                },
                "bindings": {
                    "private_endpoint": {
                        "worker_network": "airflow-management_" + private_name
                    }
                },
            },
            {
                "kind": "access",
                "project_id": PROJECT,
                "request": {
                    "access": {
                        "type": "network",
                        "host": "approved.example",
                        "port": 443,
                    }
                },
                "bindings": {
                    "https_proxy": {
                        "worker_network": "airflow-management_" + proxy_name
                    }
                },
            },
        ]
        project = {"id": PROJECT, "enabled": True, "resource_envelopes": items}
        profile = self.profile | {
            "service": "worker",
            "queue": "sample",
            "max_cpu": 1,
            "max_memory_mb": 1024,
            "max_concurrent_tasks": 1,
        }
        group = {"profile": profile, "projects": [project]}
        part = {
            "services": {"worker": {"volumes": [], "environment": {}}},
            "volumes": {},
        }
        policy = {"execution_profiles": {"sample": profile}}
        with (
            patch.object(workload, "groups", return_value={"worker": group}),
            patch.object(workload, "_group_overlay", return_value=part),
            patch.object(
                workload,
                "external_postgres_binding",
                side_effect=lambda contract, *a, **k: (
                    self.route if "connection" in contract else None
                ),
            ),
            patch.object(
                workload,
                "worker_backend",
                return_value=workload.state_root("dev") / "secrets" / "native-sample",
            ),
        ):
            model = workload.overlay([project], policy, target_environment="dev")
        worker = model["services"]["worker"]
        bootstrap_name = "sample-external-postgres-bootstrap"
        self.assertEqual(
            set(worker["networks"]), {bootstrap_name, private_name, proxy_name}
        )
        self.assertNotIn("sample-external-postgres", worker["networks"])
        self.assertEqual(
            model["networks"][bootstrap_name],
            {
                "name": NETWORK + "-bootstrap",
                "driver": "bridge",
                "internal": True,
            },
        )
        self.assertEqual(
            model["networks"]["sample-external-postgres"],
            {"name": NETWORK, "external": True},
        )
        self.assertEqual(
            worker["environment"]["AIRFLOW_MANAGEMENT_NETWORK_BOOTSTRAP"], "required"
        )
        self.assertEqual(worker["healthcheck"], {"disable": True})


if __name__ == "__main__":
    unittest.main()
