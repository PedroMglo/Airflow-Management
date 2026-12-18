"""Administrative bindings for network access from dedicated workers."""

import hashlib
import json
import re
import sys

NAME = re.compile(r"[a-z0-9][a-z0-9_-]{1,95}")
HOST = re.compile(r"[a-z][a-z0-9-]{1,62}")
DESTINATION = re.compile(r"[a-z0-9](?:[a-z0-9-]*[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]*[a-z0-9])?)+")
BINDING_KEYS = {"container", "host", "port", "worker_network", "outbound_network", "image", "config_sha256"}


def private_endpoint_name(project, host):
    return f"{project}-private-{host}"


def private_endpoint_binding(contract, policy, *, connection=None):
    if connection is None:
        target = contract["access"]
        if target["type"] != "network":
            return None
        protocol = target["protocol"]
    else:
        if connection.get("conn_type") != "postgres":
            return None
        target = connection
        protocol = "tcp"
    host = target.get("host")
    port = target.get("port")
    project = contract["request"]["project_id"]
    destination = policy.get("network_destinations", {}).get(host, {})
    binding = destination.get("private_endpoints", {}).get(project)
    if binding is None:
        return None
    if (
        not isinstance(binding, dict)
        or binding.keys() != {"container", "image", "worker_network"}
        or not isinstance(host, str) or not HOST.fullmatch(host)
        or protocol != "tcp"
        or type(port) is not int or not 1 <= port <= 65535
        or destination.get("ports") != [port]
        or any(not isinstance(binding[key], str) or not NAME.fullmatch(binding[key])
               for key in ("container", "worker_network"))
        or not isinstance(binding["image"], str)
        or not re.fullmatch(r"sha256:[a-f0-9]{64}", binding["image"])
    ):
        raise ValueError("Invalid administrative private endpoint binding")
    return binding.copy()


def squid_config(listeners):
    """Render a distinct CONNECT listener for each literal HTTPS origin."""
    if not listeners or any(
        type(port) is not int or not 1024 <= port <= 65535
        or not isinstance(host, str) or not DESTINATION.fullmatch(host)
        or host.replace(".", "").isdigit()
        for port, host in listeners.items()
    ):
        raise ValueError("Invalid HTTPS listener map")
    lines = [
        "visible_hostname project-https-proxy",
        "pid_filename none",
        "coredump_dir /tmp",
        "access_log none",
        "cache_log /dev/null",
        "cache deny all",
        "acl tls_port port 443",
        "acl tunnel method CONNECT",
        ("acl non_public dst 0.0.0.0/8 10.0.0.0/8 100.64.0.0/10 127.0.0.0/8 169.254.0.0/16 "
         "172.16.0.0/12 192.168.0.0/16 198.18.0.0/15 224.0.0.0/4 240.0.0.0/4 ::/128 ::1/128 fc00::/7 fe80::/10"),
        "http_access deny !tunnel",
        "http_access deny !tls_port",
    ]
    for port, host in sorted(listeners.items()):
        lines += [
            f"http_port {port}",
            f"acl listener_{port} localport {port}",
            f"acl origin_{port} dstdomain -n {host}",
            f"http_access allow listener_{port} origin_{port} !non_public",
        ]
    return "\n".join([*lines, "http_access deny all", ""])


def https_proxy_binding(contract, policy):
    """Keep the original destination in the request and lock the transport separately."""
    access = contract["access"]
    if access["type"] != "network":
        return None
    destinations = policy.get("network_destinations", {})
    target = access["host"]
    project = contract["request"]["project_id"]
    registration = destinations.get(target, {})
    binding = registration.get("https_proxies", {}).get(project)
    if binding is None:
        return None
    if (
        not isinstance(binding, dict)
        or binding.keys() != BINDING_KEYS
        or access["port"] != 443 or access["protocol"] != "tcp"
        or registration.get("ports") != [443]
        or not DESTINATION.fullmatch(target)
        or any(not isinstance(binding[key], str) or not NAME.fullmatch(binding[key])
               for key in ("container", "worker_network", "outbound_network"))
        or not isinstance(binding["host"], str) or not HOST.fullmatch(binding["host"])
        or type(binding["port"]) is not int or not 1024 <= binding["port"] <= 65535
        or binding["worker_network"] == binding["outbound_network"]
        or not isinstance(binding["image"], str) or not re.fullmatch(r"sha256:[a-f0-9]{64}", binding["image"])
        or not isinstance(binding["config_sha256"], str)
        or not re.fullmatch(r"[a-f0-9]{64}", binding["config_sha256"])
    ):
        raise ValueError("Invalid administrative HTTPS proxy binding")
    listeners = {}
    for host, other in destinations.items():
        for owner, route in other.get("https_proxies", {}).items():
            if route.get("container") != binding["container"]:
                continue
            port = route.get("port")
            if owner != project or port in listeners:
                raise ValueError("Each HTTPS proxy listener requires one project and destination")
            if route != binding | {"port": port}:
                raise ValueError("Listeners on one HTTPS proxy must share the same reviewed topology")
            listeners[port] = host
    expected = hashlib.sha256(squid_config(listeners).encode()).hexdigest()
    if binding["config_sha256"] != expected:
        raise ValueError("HTTPS proxy configuration must match the reviewed listener map")
    return binding.copy()


if __name__ == "__main__":
    sys.stdout.write(squid_config({int(port): host for port, host in json.load(sys.stdin).items()}))
