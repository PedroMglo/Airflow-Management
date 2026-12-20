"""Pure external transport bindings; no DNS, Docker, credentials or sockets."""

import unittest
from copy import deepcopy
from unittest.mock import patch

from validation.connections import public_connection, request_hash
from validation.external_postgres import (
    external_postgres_binding,
    external_postgres_network,
)
from validation.governance import bindings, fingerprint


def fixture(environment="dev"):
    value = {
        "request": {"project_id": "fixture", "required_by": ["fixture.pipeline"]},
        "credentials": {"secret_ref": "fixture_db"},
        "connection": {
            "conn_id": "fixture_db", "conn_type": "postgres", "host": None, "port": None,
            "schema": "fixture_data", "login": "fixture_reader", "password": None,
            "extra": {"sslmode": "verify-full", "sslrootcert": "/run/project-secrets/source-ca.crt",
                      "sslcert": "/run/project-secrets/fixture_db.crt", "sslkey": "/run/project-secrets/fixture_db.key"},
        },
    }
    route = {
        "environment": environment, "hostname": "db.example.test", "port": 5432,
        "worker_network": external_postgres_network("fixture", environment),
        "addresses": [{"ipv4": "100.64.1.2", "scope": "cgnat"}],
        "instance": "source-dev", "system_identifier_sha256": "a" * 64, "server_ca_sha256": "b" * 64,
    }
    policy = {
        "credential_refs": {"fixture_db": {"project_id": "fixture", "conn_id": "fixture_db", "login": "fixture_reader", "host": "db.example.test", "port": 5432, "authentication": "postgres_client_certificate"}},
        "postgres_authority": {"fixture": {"connections": {"fixture_db": {"instance": "source-dev", "system_identifier_sha256": "a" * 64}}}},
        "network_destinations": {"db.example.test": {"ports": [5432], "external_postgres": {"fixture": {"fixture_db": route}}}},
    }
    return value, policy, route


class ExternalPostgresBindingTests(unittest.TestCase):
    def binding(self, value, policy, environment="development"):
        return external_postgres_binding(value, policy, connection=public_connection(value, policy), environment=environment)

    def test_validation_import_does_not_require_operational_scripts(self):
        import importlib
        import sys

        import validation.external_postgres as module
        with patch.dict(sys.modules, {"scripts": None, "scripts.platform_environment": None}):
            importlib.reload(module)
            self.assertIsNone(module.external_postgres_binding(
                {"request": {"project_id": "fixture"}, "connection": {"conn_id": "fixture_db"}},
                {}, connection={"host": "db.example.test"}, environment=None,
            ))

    def test_explicit_external_connection_is_hashed_with_all_route_fields(self):
        value, policy, route = fixture()
        original = deepcopy(policy)
        resolved = bindings("connection", value, None, administrative=policy, environment="development")
        self.assertEqual(resolved["external_postgres"], route | {"project_id": "fixture", "conn_id": "fixture_db"})
        self.assertEqual(policy, original)
        base = fingerprint("connection", value, resolved)
        for field, replacement in (("addresses", [{"ipv4": "100.64.1.2", "scope": "cgnat"}, {"ipv4": "100.64.1.3", "scope": "cgnat"}]), ("server_ca_sha256", "c" * 64)):
            changed = deepcopy(policy)
            changed["network_destinations"]["db.example.test"]["external_postgres"]["fixture"]["fixture_db"][field] = replacement
            result = bindings("connection", value, None, administrative=changed, environment="dev")
            self.assertNotEqual(base, fingerprint("connection", value, result))
        changed = deepcopy(policy)
        changed["credential_refs"]["fixture_db"]["port"] = 5433
        dest = changed["network_destinations"]["db.example.test"]
        dest["ports"] = [5433]
        dest["external_postgres"]["fixture"]["fixture_db"]["port"] = 5433
        self.assertNotEqual(base, fingerprint("connection", value, bindings("connection", value, None, administrative=changed, environment="dev")))

    def test_no_opt_in_preserves_literal_identity(self):
        value, _, _ = fixture()
        self.assertIsNone(self.binding(value, {}))
        resolved = bindings("connection", value, None, administrative={})
        self.assertEqual(resolved, {})
        self.assertEqual(fingerprint("connection", value, resolved), request_hash(value))

    def test_no_environment_fallback_or_cross_environment(self):
        value, policy, _ = fixture()
        for env in (None, "conformance", "prd", "production", "wrong"):
            with self.subTest(env=env), self.assertRaises(ValueError):
                self.binding(value, policy, env)
        value, policy, route = fixture("prd")
        self.assertEqual(self.binding(value, policy, "production")["worker_network"], route["worker_network"])

    def test_authority_is_connection_scoped_and_physically_identical(self):
        value, policy, _ = fixture()
        for update in ({"instance": "other"}, {"system_identifier_sha256": "c" * 64}):
            changed = deepcopy(policy)
            changed["postgres_authority"]["fixture"]["connections"]["fixture_db"].update(update)
            with self.subTest(update=update), self.assertRaises(ValueError):
                self.binding(value, changed)
        changed = deepcopy(policy)
        changed["postgres_authority"]["fixture"] = {"instance": "source-dev", "system_identifier_sha256": "a" * 64}
        with self.assertRaises(ValueError):
            self.binding(value, changed)

    def test_conflicts_unknown_fields_and_wrong_connection_are_rejected(self):
        value, policy, _ = fixture()
        for key in ("private_endpoints", "https_proxies", "container", "dns_name", "unknown"):
            changed = deepcopy(policy)
            changed["network_destinations"]["db.example.test"][key] = {}
            with self.subTest(key=key), self.assertRaises(ValueError):
                self.binding(value, changed)
        changed = deepcopy(policy)
        changed["network_destinations"]["db.example.test"]["external_postgres"]["fixture"]["fixture_db"]["unknown"] = True
        with self.assertRaises(ValueError):
            self.binding(value, changed)
        other = deepcopy(value)
        other["connection"]["conn_id"] = "fixture_other"
        other["connection"].update(host="db.example.test", port=5432)
        with self.assertRaises(ValueError):
            self.binding(other, policy)

    def test_certificate_only_verify_full_network_and_ca_required(self):
        value, policy, _ = fixture()
        bad = deepcopy(value)
        bad["connection"]["extra"]["sslmode"] = "require"
        with self.assertRaises(ValueError):
            self.binding(bad, policy)
        for field, wrong in (("server_ca_sha256", "invalid"), ("worker_network", "unscoped"), ("hostname", "wrong.example.test"), ("port", True)):
            changed = deepcopy(policy)
            changed["network_destinations"]["db.example.test"]["external_postgres"]["fixture"]["fixture_db"][field] = wrong
            with self.subTest(field=field), self.assertRaises(ValueError):
                self.binding(value, changed)

    def test_address_inventory_is_explicit_bounded_and_classified(self):
        value, policy, _ = fixture()
        invalid = [[], [{"ipv4": "10.1.2.3/32", "scope": "rfc1918"}], [{"ipv4": "::1", "scope": "rfc1918"}], [{"ipv4": "100.64.1.2", "scope": "global"}], [{"ipv4": "127.0.0.1", "scope": "rfc1918"}], [{"ipv4": "169.254.1.1", "scope": "rfc1918"}], [{"ipv4": "224.0.0.1", "scope": "global"}], [{"ipv4": "192.0.2.1", "scope": "global"}], [{"ipv4": "192.0.0.9", "scope": "global"}], [{"ipv4": "192.88.99.1", "scope": "global"}], [{"ipv4": "10.0.0.2", "scope": "rfc1918"}] * 2, [{"ipv4": "10.0.0.2", "scope": "rfc1918"}, {"ipv4": "10.0.0.1", "scope": "rfc1918"}], [{"ipv4": "8.8.8.8", "scope": "global"}] * 17]
        for addresses in invalid:
            changed = deepcopy(policy)
            changed["network_destinations"]["db.example.test"]["external_postgres"]["fixture"]["fixture_db"]["addresses"] = addresses
            with self.subTest(addresses=addresses), self.assertRaises(ValueError):
                self.binding(value, changed)
        for address, scope in (("8.8.8.8", "global"), ("10.1.2.3", "rfc1918"), ("172.16.0.1", "rfc1918"), ("192.168.1.1", "rfc1918")):
            changed = deepcopy(policy)
            changed["network_destinations"]["db.example.test"]["external_postgres"]["fixture"]["fixture_db"]["addresses"] = [{"ipv4": address, "scope": scope}]
            self.assertEqual(self.binding(value, changed)["addresses"], [{"ipv4": address, "scope": scope}])

    def test_literal_ipv4_requires_singleton_and_no_resolution(self):
        value, policy, route = fixture()
        policy["network_destinations"]["100.64.1.2"] = policy["network_destinations"].pop("db.example.test")
        policy["credential_refs"]["fixture_db"]["host"] = route["hostname"] = "100.64.1.2"
        with patch("socket.getaddrinfo", side_effect=AssertionError("No DNS in pure validator")):
            self.assertEqual(self.binding(value, policy)["hostname"], "100.64.1.2")
        route["addresses"] = [{"ipv4": "100.64.1.3", "scope": "cgnat"}]
        with self.assertRaises(ValueError):
            self.binding(value, policy)
