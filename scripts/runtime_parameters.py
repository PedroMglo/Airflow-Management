"""Bounded non-secret metadata for the existing native runtime Variable.

Only protected administrative environment bindings select these values. They
are data, never resource authorizations, filesystem paths or executable input.
"""

import json
import math
import re

NATIVE_FIELDS = frozenset(
    {
        "runtime_id",
        "environment",
        "dlt_python",
        "state_dir",
        "dbt_binary",
        "dbt_profiles",
        "artifact_root",
    }
)
_RESERVED_WORDS = frozenset(
    {
        "access",
        "acl",
        "allowed",
        "approval",
        "approvals",
        "approved",
        "auth",
        "authentication",
        "authority",
        "authorization",
        "authorized",
        "binding",
        "bindings",
        "certificate",
        "certificates",
        "command",
        "commands",
        "connection",
        "connections",
        "credential",
        "credentials",
        "directory",
        "dir",
        "dsn",
        "endpoint",
        "endpoints",
        "environment",
        "exec",
        "executable",
        "file",
        "filename",
        "grant",
        "grants",
        "host",
        "key",
        "lease",
        "leases",
        "login",
        "mount",
        "mounts",
        "network",
        "networks",
        "password",
        "path",
        "permissions",
        "pool",
        "pools",
        "port",
        "private",
        "repository",
        "resource",
        "resources",
        "role",
        "runtime",
        "schema",
        "script",
        "secret",
        "secrets",
        "shell",
        "sslcert",
        "sslkey",
        "sslrootcert",
        "token",
        "uri",
        "url",
        "user",
        "username",
    }
)
_KEY = re.compile(r"[a-z][a-z0-9_]{0,63}")
_TOKEN = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,255}")
_MAX_NUMBER = 2**53 - 1


def normalized_parameters(value):
    """Validate and copy JSON data; no value is interpolated or executed here."""
    if type(value) is not dict:
        raise ValueError("Runtime parameters must be a JSON object")
    nodes = keys = 0

    def checked(item, depth):
        nonlocal nodes, keys
        nodes += 1
        if nodes > 256 or depth > 4:
            raise ValueError("Runtime parameters exceed structural bounds")
        if type(item) is dict:
            keys += len(item)
            if len(item) > 32 or keys > 64:
                raise ValueError("Runtime parameters exceed key bounds")
            for key in item:
                if (
                    type(key) is not str
                    or not _KEY.fullmatch(key)
                    or key in NATIVE_FIELDS
                    or set(key.split("_")) & _RESERVED_WORDS
                ):
                    raise ValueError("Reserved or invalid runtime parameter key")
            return {key: checked(item[key], depth + 1) for key in sorted(item)}
        if type(item) is list:
            if len(item) > 32:
                raise ValueError("Runtime parameters exceed list bounds")
            return [checked(child, depth + 1) for child in item]
        if item is None or type(item) is bool:
            return item
        if type(item) in (int, float):
            if abs(item) > _MAX_NUMBER or not math.isfinite(item):
                raise ValueError("Runtime parameter number must be finite and bounded")
            return item
        if type(item) is str and _TOKEN.fullmatch(item) and ".." not in item:
            return item
        raise ValueError(
            "Runtime parameters allow only JSON metadata tokens and scalars"
        )

    result = checked(value, 0)
    encoded = json.dumps(result, sort_keys=True, separators=(",", ":"), allow_nan=False)
    if len(encoded.encode("utf-8")) > 8192:
        raise ValueError("Runtime parameters exceed the 8KiB encoded bound")
    return result
