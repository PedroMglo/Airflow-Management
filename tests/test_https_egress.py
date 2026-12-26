"""HTTPS proxy bindings are administrative and use one listener per approval."""

import hashlib
import json
import sys
import unittest
from copy import deepcopy
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from resource_provisioning import (
    available_isolated_requests,
    reconcile_network,
    verified_https_proxy,
    verified_private_endpoint,
)

from scripts.platform_environment import scoped_policy
from validation.governance import bindings, fingerprint
from validation.https_egress import squid_config

PROJECT = "example"
PROXY = "example-https-proxy"
FRONT = "airflow-management_example-https-proxy"
OUTBOUND = "airflow-management_example-https-outbound"
OAUTH = "oauth.example.net"
DOCUMENTS = "documents.example.net"


class HttpsEgressTests(unittest.TestCase):
    def setUp(self):
        self.cfg = squid_config({31281: OAUTH, 31282: DOCUMENTS})
        self.route = {
            "container": "proxy-example", "host": PROXY, "worker_network": FRONT, "outbound_network": OUTBOUND,
            "image": "sha256:" + "a" * 64, "config_sha256": hashlib.sha256(self.cfg.encode()).hexdigest(),
            "port": 31281,
        }
        self.policy = {"network_destinations": {
            OAUTH: {"ports": [443], "https_proxies": {PROJECT: self.route}},
            DOCUMENTS: {"ports": [443], "https_proxies": {PROJECT: self.route | {"port": 31282}}},
        }}
        self.contract = {
            "access": {"type": "network", "host": OAUTH, "port": 443, "protocol": "tcp"},
            "request": {"project_id": PROJECT},
        }
        self.item = {"kind": "access", "project_id": PROJECT, "request": self.contract,
                     "bindings": bindings("access", self.contract, None, administrative=self.policy)}

    def test_literal_per_port_config_is_bound_to_the_resource(self):
        self.assertIn("http_access allow listener_31281 origin_31281 !non_public", self.cfg)
        self.assertIn(f"acl origin_31282 dstdomain -n {DOCUMENTS}", self.cfg)
        self.assertTrue(self.cfg.endswith("http_access deny all\n"))
        self.assertEqual(self.item["bindings"], {"https_proxy": self.route})
        self.assertNotEqual(fingerprint("access", self.contract),
                            fingerprint("access", self.contract, self.item["bindings"]))
        other = self.contract | {"request": {"project_id": "unregistered"}}
        self.assertEqual(bindings("access", other, None, administrative=self.policy), {})
        self.policy["network_destinations"][DOCUMENTS]["https_proxies"][PROJECT]["port"] = 31281
        with self.assertRaisesRegex(ValueError, "one project and destination"):
            bindings("access", self.contract, None, administrative=self.policy)
        with self.assertRaises(ValueError):
            squid_config({31281: ".example.net"})

    def test_listeners_on_one_proxy_require_one_topology(self):
        self.policy["network_destinations"][DOCUMENTS]["https_proxies"][PROJECT]["outbound_network"] = "different-network"
        with self.assertRaisesRegex(ValueError, "same reviewed topology"):
            bindings("access", self.contract, None, administrative=self.policy)

    def test_running_listener_requires_exact_approved_container_and_network_membership(self):
        proxy = {
            "Id": "proxy", "Name": "/proxy-example", "State": {"Running": True}, "Image": self.route["image"],
            "Config": {"User": "1000:0"}, "Mounts": [],
            "HostConfig": {"Privileged": False, "CapDrop": ["ALL"], "ReadonlyRootfs": True,
                           "SecurityOpt": ["no-new-privileges:true"]},
            "NetworkSettings": {"Networks": {
                FRONT: {"Aliases": [PROXY], "IPAddress": "172.20.1.3"},
                OUTBOUND: {"IPAddress": "172.20.2.3"},
            }},
        }
        worker = {"Id": "worker", "NetworkSettings": {"Networks": {FRONT: {}, "control": {}}}}
        profile = {"scope": "project", "trusted_projects": [PROJECT]}
        network = {"Name": FRONT, "Internal": True, "Driver": "bridge", "Containers": {"proxy": {}, "worker": {}}}
        outbound = {"Name": OUTBOUND, "Internal": False, "Driver": "bridge", "Containers": {"proxy": {}}}

        def docker(*args):
            return {
                ("inspect", "proxy-example"): lambda: json.dumps([proxy]),
                ("network", "inspect", FRONT): lambda: json.dumps([network]),
                ("network", "inspect", OUTBOUND): lambda: json.dumps([outbound]),
            }[args]()

        proxy_config = self.cfg.encode()
        with (patch("resource_provisioning.compose_project", return_value="airflow-management"),
              patch("resource_provisioning.inspect_worker", return_value=(profile, worker)),
              patch("resource_provisioning.authority", return_value=self.policy),
              patch("resource_provisioning.docker", side_effect=docker),
              patch("resource_provisioning.subprocess.check_output", side_effect=lambda *a, **k: proxy_config)):
            self.assertEqual(verified_https_proxy(self.item, profile, worker, self.policy), ("172.20.1.3", 31281))
            legacy = self.item | {"bindings": {}}
            invalid = deepcopy(self.item)
            invalid["bindings"]["https_proxy"]["port"] = 31282
            self.assertEqual(available_isolated_requests(PROJECT, [legacy, invalid, self.item]), [self.item])
            proxy["HostConfig"]["SecurityOpt"] = []
            with self.assertRaisesRegex(ValueError, "approved topology"):
                verified_https_proxy(self.item, profile, worker, self.policy)
            proxy["HostConfig"]["SecurityOpt"] = ["no-new-privileges:true"]
            network["Containers"]["unapproved-worker"] = {}
            with self.assertRaisesRegex(ValueError, "membership"):
                verified_https_proxy(self.item, profile, worker, self.policy)
            network["Containers"].pop("unapproved-worker")
            proxy_config = b"changed configuration"
            with self.assertRaisesRegex(ValueError, "configuration"):
                verified_https_proxy(self.item, profile, worker, self.policy)

    def test_removed_binding_does_not_fall_back_to_direct_access(self):
        with (patch("resource_provisioning.docker") as docker,
              self.assertRaisesRegex(ValueError, "immutable approval")):
            verified_https_proxy(self.item, {}, {}, {})
        docker.assert_not_called()

    def test_worker_acl_receives_only_the_approved_proxy_listener(self):
        worker = {"Id": "worker", "Config": {"Hostname": "synthetic"}}
        profile = {"scope": "project"}
        policy = self.policy | {"network_control_image": "sha256:" + "c" * 64}
        platform_peer = {"NetworkSettings": {"Networks": {"control": {"IPAddress": "172.20.1.4"}}}}

        def docker(*args):
            return "platform-peer" if args[0] == "ps" else json.dumps([platform_peer])

        with (
            patch("resource_provisioning.inspect_worker", return_value=(profile, worker)),
            patch("resource_provisioning.authority", return_value=policy),
            patch("resource_provisioning.docker", side_effect=docker),
            patch("resource_provisioning.github_git_endpoints", return_value=set()),
            patch("resource_provisioning.worker_identity", return_value={"worker_boot_id": "boot"}),
            patch("resource_provisioning.verified_https_proxy", return_value=("172.20.1.3", 31281)) as proxy,
            patch("resource_provisioning.apply_network", return_value={}) as apply,
        ):
            reconcile_network(PROJECT, [self.item])
        proxy.assert_called_once_with(self.item, profile, worker, policy)
        endpoints = apply.call_args.args[2]
        self.assertIn(("172.20.1.3", 31281), endpoints)
        self.assertNotIn(("172.20.1.3", 31282), endpoints)
        self.assertTrue(all(port != 443 for _, port in endpoints))


class PrivateEndpointTests(unittest.TestCase):
    def test_only_the_approved_peer_and_worker_can_share_the_endpoint(self):
        host = "example-documents"
        network = "airflow-management_example-private-example-documents"
        approved = {"container": "documents-dev", "worker_network": network, "image": "sha256:" + "a" * 64}
        policy = {"network_destinations": {host: {"ports": [8000], "private_endpoints": {PROJECT: approved}}}}
        contract = {"access": {"type": "network", "host": host, "port": 8000, "protocol": "tcp"},
                    "request": {"project_id": PROJECT}}
        resolved = bindings("access", contract, None, administrative=policy)
        self.assertEqual(resolved, {"private_endpoint": approved})
        self.assertNotEqual(fingerprint("access", contract), fingerprint("access", contract, resolved))
        unrelated = contract | {"request": {"project_id": "unrelated"}}
        self.assertEqual(bindings("access", unrelated, None, administrative=policy), {})
        item = {"kind": "access", "project_id": PROJECT, "request": contract, "bindings": resolved}
        profile = {"scope": "project", "trusted_projects": [PROJECT]}
        worker = {"Id": "worker", "NetworkSettings": {"Networks": {network: {}}}}
        peer = {"Id": "peer", "Name": "/documents-dev", "State": {"Running": True}, "Image": approved["image"],
                "HostConfig": {"Privileged": False, "PortBindings": {}},
                "NetworkSettings": {"Networks": {network: {"Aliases": [host], "IPAddress": "172.20.3.9"}}}}
        members = {"worker": {}, "peer": {}}
        model = {"Name": network, "Driver": "bridge", "Internal": True, "Containers": members}

        def docker(*args):
            target = {("inspect", "documents-dev"): peer, ("network", "inspect", network): model}[args]
            return json.dumps([target])

        with (patch("resource_provisioning.compose_project", return_value="airflow-management"),
              patch("resource_provisioning.docker", side_effect=docker)):
            self.assertEqual(verified_private_endpoint(item, profile, worker, policy), ("172.20.3.9", 8000))
            members["unrelated"] = {}
            with self.assertRaisesRegex(ValueError, "approved topology"):
                verified_private_endpoint(item, profile, worker, policy)
            members.pop("unrelated")
            peer["HostConfig"]["PortBindings"] = {"8000/tcp": [{}]}
            with self.assertRaisesRegex(ValueError, "approved topology"):
                verified_private_endpoint(item, profile, worker, policy)
            with self.assertRaisesRegex(ValueError, "immutable approval"):
                verified_private_endpoint(item, profile, worker, {})

    def test_postgres_connection_fingerprints_the_environment_bound_endpoint(self):
        host = "example-mesh-dev"
        approved = {"container": "mesh-dev", "worker_network": f"airflow-management_example-private-{host}",
                    "image": "sha256:" + "a" * 64}
        contract = {"request": {"project_id": PROJECT}, "credentials": {"secret_ref": "example_sql"},
                    "connection": {"conn_id": "example_sql", "conn_type": "postgres", "host": None, "port": None}}
        credential = {"project_id": PROJECT, "conn_id": "example_sql", "host": host, "port": 5432}
        control = {"environment_overrides": {
            "dev": {"credential_refs": {"example_sql": credential}, "network_destinations": {
                host: {"ports": [5432], "private_endpoints": {PROJECT: approved}},
            }},
            "prd": {"credential_refs": {"example_sql": credential | {"host": "postgres"}}},
        }}
        development = scoped_policy(control, "dev")
        resolved = bindings("connection", contract, None, administrative=development)
        self.assertEqual(resolved["connection"]["host"], host)
        self.assertEqual(resolved["private_endpoint"], approved)
        unbound = bindings("connection", contract, None, administrative=scoped_policy(control, "prd"))
        self.assertEqual(unbound, {"connection": contract["connection"] | {"host": "postgres", "port": 5432}})
        before = bindings("connection", contract, None, administrative={**development, "network_destinations": {}})
        self.assertNotEqual(fingerprint("connection", contract, resolved), fingerprint("connection", contract, before))
        for port in (None, 5433):
            changed = deepcopy(development)
            changed["credential_refs"]["example_sql"]["port"] = port
            with self.subTest(port=port), self.assertRaisesRegex(ValueError, "administrative private endpoint"):
                bindings("connection", contract, None, administrative=changed)
        item = {"kind": "connection", "project_id": PROJECT, "request": contract, "bindings": resolved}
        with self.assertRaisesRegex(ValueError, "immutable approval"):
            verified_private_endpoint(item, {}, {}, scoped_policy(control, "prd"))

    def test_postgres_network_uses_only_the_verified_private_address(self):
        host = "example-mesh-dev"
        network = f"airflow-management_example-private-{host}"
        approved = {"container": "mesh-dev", "worker_network": network, "image": "sha256:" + "b" * 64}
        destination = {"ports": [5432], "container": approved["container"], "private_endpoints": {PROJECT: approved}}
        policy = {"network_destinations": {host: destination}, "network_control_image": "controller"}
        connection = {"conn_id": "example_sql", "conn_type": "postgres", "host": host, "port": 5432}
        contract = {"connection": connection, "request": {"project_id": PROJECT}}
        item = {"kind": "connection", "project_id": PROJECT, "request": contract,
                "bindings": bindings("connection", contract, None, administrative=policy)}
        profile = {"scope": "project", "trusted_projects": [PROJECT]}
        worker = {"Id": "worker", "Config": {"Hostname": "worker"},
                  "NetworkSettings": {"Networks": {"legacy": {}, network: {}}}}
        peer = {"Id": "peer", "Name": "/mesh-dev", "State": {"Running": True}, "Image": approved["image"],
                "HostConfig": {"Privileged": False, "PortBindings": {}},
                "NetworkSettings": {"Networks": {"legacy": {"IPAddress": "172.20.1.9"},
                                                 network: {"Aliases": [host], "IPAddress": "172.20.3.9"}}}}
        model = {"Name": network, "Driver": "bridge", "Internal": True, "Containers": {"worker": {}, "peer": {}}}
        platform_peer = {"NetworkSettings": {"Networks": {"control": {"IPAddress": "172.20.2.9"}}}}

        def docker(*args):
            if args[0] == "ps":
                return "platform-peer"
            return json.dumps([{
                ("inspect", "platform-peer"): platform_peer,
                ("inspect", "mesh-dev"): peer,
                ("network", "inspect", network): model,
            }[args]])

        with (
            patch("resource_provisioning.compose_project", return_value="airflow-management"),
            patch("resource_provisioning.inspect_worker", return_value=(profile, worker)),
            patch("resource_provisioning.authority", return_value=policy),
            patch("resource_provisioning.docker", side_effect=docker),
            patch("resource_provisioning.github_git_endpoints", return_value=set()),
            patch("resource_provisioning.worker_identity", return_value={"worker_boot_id": "boot"}),
            patch("resource_provisioning.apply_network", return_value={}) as apply,
        ):
            reconcile_network(PROJECT, [item])
            self.assertEqual({entry for entry in apply.call_args.args[2] if entry[1] == 5432}, {("172.20.3.9", 5432)})
            apply.reset_mock()
            invalid = deepcopy(item)
            invalid["bindings"]["private_endpoint"]["image"] = "sha256:" + "0" * 64
            shared = item | {"bindings": {}}
            self.assertEqual(available_isolated_requests(PROJECT, [invalid, shared, item]), [item])
            apply.assert_not_called()
            for entry, key, wrong in (
                (peer, "Image", "sha256:" + "0" * 64),
                (peer["HostConfig"], "PortBindings", {"5432/tcp": [{}]}),
                (peer["NetworkSettings"]["Networks"][network], "Aliases", ["another-host"]),
                (model, "Driver", "overlay"),
                (model, "Internal", False),
                (model, "Containers", {"worker": {}, "peer": {}, "other": {}}),
            ):
                original = entry[key]
                entry[key] = wrong
                with self.subTest(key=key), self.assertRaisesRegex(ValueError, "approved topology"):
                    reconcile_network(PROJECT, [item])
                entry[key] = original
            worker["NetworkSettings"]["Networks"].pop(network)
            with self.assertRaisesRegex(ValueError, "dedicated project network"):
                reconcile_network(PROJECT, [item])
            destination.pop("private_endpoints")
            with self.assertRaisesRegex(ValueError, "immutable approval"):
                reconcile_network(PROJECT, [item])
            apply.assert_not_called()
            reconcile_network(PROJECT, [item | {"bindings": {}}])
            self.assertEqual({entry for entry in apply.call_args.args[2] if entry[1] == 5432}, {("172.20.1.9", 5432)})
