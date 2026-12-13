"""Translate reviewed release data to native Compose mounts. No host operations."""

import json
import re


def variables(projects):
    result = {}
    for p in projects:
        if not p["enabled"]:
            continue
        key = p["id"].replace("-", "_") + "_runtime"
        if key in result:
            raise ValueError("Duplicate runtime variable")
        runtime = {"runtime_id": p["runtime_id"], "environment": p["environment"]}
        if "dlt" in p["components"]:
            runtime.update(
                dlt_python=p["dlt_runtime"] + "/bin/python",
                state_dir=p["dlt_state_dir"] + "/" + p["environment"],
            )
        if "dbt" in p["components"]:
            runtime.update(
                dbt_binary=p["runtime"] + "/bin/dbt",
                dbt_profiles="/opt/airflow/dbt-profiles",
            )
        if p.get("artifact_dir"):
            runtime["artifact_root"] = p["artifact_dir"]
        result[key] = json.dumps(runtime)
    return result


def overlay(projects, policy):
    """Only DEV/conformance. Resource approvals are independently checked by prepare()."""
    volumes, files, worker, init = {}, {}, [], []
    environments = set()
    reserved = {"logs", "bundles", "redis", "lineage-events"}
    root = "/run/project-secrets/"

    def bind(name, target):
        if target in files:
            if name == files[target] == "ca.crt":
                return
            raise ValueError("Ambiguous worker secret target")
        files[target] = name
        worker.append(
            {
                "type": "bind",
                "source": "./.local/secrets/" + name,
                "target": target,
                "read_only": True,
                "bind": {"create_host_path": False, "selinux": "z"},
            }
        )

    for project in projects:
        if not project["enabled"]:
            continue
        pid = project["id"]
        env = project["environment"]
        environments.add(env)
        if not re.fullmatch("[a-z][a-z0-9-]{2,47}", pid) or env not in {
            "conformance",
            "development",
        }:
            raise ValueError("Unexpected DEV identity")
        key = pid + "-git"
        bind(key, "/run/airflow-secrets/" + key)
        for item in project["resource_envelopes"]:
            if (
                item["project_id"] != pid
                or item.get("environment", "conformance") != env
            ):
                raise ValueError("Resource outside deployment scope")
            req = item["request"]
            if item["kind"] == "access" and req["access"]["type"] == "volume":
                value = req["access"]
                name, target, mode = (
                    value[k] for k in ("volume", "mount_path", "mode")
                )
                allowed = policy["volumes"].get(pid, {}).get(name)
                local = name.removeprefix("airflow-management_")
                if (
                    not allowed
                    or allowed["mount_path"] != target
                    or allowed["mode"] != mode
                    or target
                    not in {
                        "/opt/airflow/" + k + "/" + pid
                        for k in ("project-state", "artifacts")
                    }
                    or not re.fullmatch("[a-z0-9][a-z0-9_-]*", local)
                    or local == name
                    or local in reserved
                    or local in volumes
                    or mode not in {"ro", "rw"}
                    or any(m["target"] == target for m in worker)
                ):
                    raise ValueError("Invalid or conflicting administrative volume")
                volumes[local] = {"name": name}
                mount = {
                    "type": "volume",
                    "source": local,
                    "target": target,
                    "read_only": mode == "ro",
                }
                worker.append(mount)
                if mode == "rw":
                    init.append(mount)
            if item["kind"] != "connection":
                continue
            conn = req["connection"]
            extra = conn.get("extra") or {}
            paths = {
                k: v
                for k, v in extra.items()
                if isinstance(v, str) and v.startswith(root)
            }
            if not paths:
                continue
            ref = req["credentials"]["secret_ref"]
            registered = policy["credential_refs"].get(ref)
            if (
                not registered
                or registered.get("conn_id") != item["id"]
                or registered["project_id"] != pid
                or any(
                    conn.get(k) != v for k, v in registered.items() if k != "project_id"
                )
                or not re.fullmatch("[a-z][a-z0-9_]{0,62}", registered.get("login", ""))
                or registered["login"] in {"client", "marquez_metadata", "ca"}
            ):
                raise ValueError("Unregistered certificate identity")
            for field, target in sorted(paths.items()):
                if field not in {
                    "sslcert",
                    "sslkey",
                    "sslrootcert",
                } or not re.fullmatch(
                    r"/run/project-secrets/[A-Za-z0-9_-]+\.(?:crt|key)", target
                ):
                    raise ValueError("Unsupported credential path")
                name = {
                    "sslcert": registered["login"] + ".crt",
                    "sslkey": registered["login"] + ".key",
                    "sslrootcert": "ca.crt",
                }[field]
                bind(name, target)
    if len(environments) > 1:
        raise ValueError("Migrate conformance before adding DEV to this installation")
    env = next(iter(environments), "development")
    services = {
        "worker": {
            "volumes": worker,
            "environment": {"OPENLINEAGE_NAMESPACE": "data-platform-" + env},
        }
    }
    if init:
        # Fixed commands and validated paths only. Never chown existing data recursively.
        dirs = [m["target"] for m in init]
        tasks = [
            "mkdir -p " + path + "/" + env for path in dirs if "/project-state/" in path
        ]
        targets = " ".join(
            [
                "/data",
                "/logs",
                "/bundles",
                "/lineage-events",
                *dirs,
                *(d + "/" + env for d in dirs if "/project-state/" in d),
            ]
        )
        tasks.extend(["chown 1000:0 " + targets, "chmod 0770 " + targets])
        services["volume-init"] = {"volumes": init, "command": [" && ".join(tasks)]}
    return {"services": services, "volumes": volumes}
