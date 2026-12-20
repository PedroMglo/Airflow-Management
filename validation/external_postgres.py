"""Pure, opt-in administrative transport binding for external PostgreSQL."""

import ipaddress
import re

from .connections import certificate_only, public_connection

KEYS = {
    "environment", "hostname", "port", "worker_network", "addresses", "instance",
    "system_identifier_sha256", "server_ca_sha256",
}
ENVIRONMENTS = {"development": "dev", "production": "prd", "dev": "dev", "prd": "prd"}
RFC1918 = tuple(ipaddress.IPv4Network(value) for value in (
    "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16",
))
CGNAT = ipaddress.IPv4Network("100.64.0.0/10")
# Keep special protocol/documentation ranges closed even where a Python/IANA
# version classifies individual protocol anycast addresses as globally reachable.
SPECIAL_GLOBAL = tuple(ipaddress.IPv4Network(value) for value in (
    "0.0.0.0/8", "127.0.0.0/8", "169.254.0.0/16", "192.0.0.0/24",
    "192.0.2.0/24", "192.88.99.0/24", "198.18.0.0/15", "198.51.100.0/24",
    "203.0.113.0/24", "224.0.0.0/4", "240.0.0.0/4",
))
PROJECT = re.compile(r"[a-z][a-z0-9-]{0,62}")
NAME = re.compile(r"[a-z][a-z0-9_-]{0,95}")
HOSTNAME = re.compile(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)*")
SHA = re.compile(r"[0-9a-f]{64}")


def external_postgres_network(project, environment):
    # Operational environment policy is needed only for this explicit opt-in.
    # Importing the reusable validation package must not require scripts.
    from scripts.platform_environment import environment as administrative_environment

    selected = ENVIRONMENTS.get(environment)
    if selected is None or not isinstance(project, str) or not PROJECT.fullmatch(project):
        raise ValueError("External PostgreSQL requires an explicit project and environment")
    return administrative_environment(selected)["compose_project"] + "_" + project + "-external-postgres"


def normalized_addresses(values):
    """Accept only exact individual IPv4 endpoints in explicitly reviewed classes."""
    if not isinstance(values, list) or not 1 <= len(values) <= 16:
        raise ValueError("External PostgreSQL requires one to sixteen approved IPv4 endpoints")
    result = []
    for value in values:
        if not isinstance(value, dict) or set(value) != {"ipv4", "scope"}:
            raise ValueError("Invalid external PostgreSQL address registration")
        raw, scope = value["ipv4"], value["scope"]
        if not isinstance(raw, str) or not isinstance(scope, str):
            raise TypeError("Invalid external PostgreSQL address registration")
        try:
            address = ipaddress.IPv4Address(raw)
        except ipaddress.AddressValueError:
            raise ValueError("Expected an individual canonical IPv4 endpoint") from None
        if str(address) != raw:
            raise ValueError("Expected an individual canonical IPv4 endpoint")
        private = any(address in network for network in RFC1918)
        shared = address in CGNAT
        global_address = (
            address.is_global and not address.is_multicast and not address.is_reserved
            and not address.is_loopback and not address.is_link_local and not address.is_unspecified
            and not any(address in network for network in SPECIAL_GLOBAL)
        )
        if not ((scope == "rfc1918" and private) or (scope == "cgnat" and shared)
                or (scope == "global" and global_address)):
            raise ValueError("IPv4 endpoint is outside its approved address class")
        result.append({"ipv4": raw, "scope": scope})
    ips = [value["ipv4"] for value in result]
    if ips != sorted(set(ips)):
        raise ValueError("External PostgreSQL IPv4 endpoints must be sorted and unique")
    return result


def external_postgres_binding(contract, policy, *, connection, environment):
    """Bind a resolved Connection without DNS, sockets, Docker or credential access."""
    project = contract["request"]["project_id"]
    conn_id = contract["connection"]["conn_id"]
    host = connection.get("host")
    destination = policy.get("network_destinations", {}).get(host, {})
    if not isinstance(destination, dict):
        raise TypeError("Invalid external PostgreSQL destination")
    registrations = destination.get("external_postgres")
    if registrations is None:
        return None
    if not isinstance(registrations, dict):
        raise TypeError("Invalid external PostgreSQL registration")
    if project not in registrations:
        return None
    connections = registrations[project]
    if not isinstance(connections, dict) or conn_id not in connections:
        raise ValueError("External PostgreSQL requires an exact Connection registration")
    value = connections[conn_id]
    selected = ENVIRONMENTS.get(environment)
    if (
        not isinstance(value, dict) or set(value) != KEYS
        or set(destination) != {"ports", "external_postgres"}
        or selected is None or value["environment"] != selected
        or connection != public_connection(contract, policy)
        or connection.get("conn_id") != conn_id or connection.get("conn_type") != "postgres"
        or connection.get("password") is not None
        or not certificate_only(contract, policy)
        or not isinstance(host, str) or len(host) > 253 or not HOSTNAME.fullmatch(host)
        or value["hostname"] != host
        or type(value["port"]) is not int or not 1 <= value["port"] <= 65535
        or value["port"] != connection.get("port") or destination["ports"] != [value["port"]]
        or value["worker_network"] != external_postgres_network(project, selected)
        or not isinstance(value["instance"], str) or not NAME.fullmatch(value["instance"])
        or any(not isinstance(value[k], str) or not SHA.fullmatch(value[k])
               for k in ("system_identifier_sha256", "server_ca_sha256"))
    ):
        raise ValueError("Invalid administrative external PostgreSQL binding")
    authorities = policy.get("postgres_authority", {}).get(project)
    if not isinstance(authorities, dict) or set(authorities) != {"connections"}:
        raise ValueError("External PostgreSQL requires a Connection-scoped PostgreSQL authority")
    authority_connections = authorities["connections"]
    authority = authority_connections.get(conn_id) if isinstance(authority_connections, dict) else None
    if (not isinstance(authority, dict)
            or authority.get("instance") != value["instance"]
            or authority.get("system_identifier_sha256") != value["system_identifier_sha256"]):
        raise ValueError("External PostgreSQL route differs from the Connection authority")
    addresses = normalized_addresses(value["addresses"])
    try:
        literal = ipaddress.ip_address(host)
    except ValueError:
        if host.replace(".", "").isdigit():
            raise ValueError("Non-canonical IPv4 hostname is forbidden") from None
    else:
        if not isinstance(literal, ipaddress.IPv4Address) or [a["ipv4"] for a in addresses] != [host]:
            raise ValueError("Literal PostgreSQL host requires its exact singleton IPv4 endpoint")
    return {**value, "addresses": addresses, "project_id": project, "conn_id": conn_id}
