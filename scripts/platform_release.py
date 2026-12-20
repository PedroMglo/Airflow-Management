"""Cold reconstruction from native Docker images. Never starts or removes services."""

import argparse
import configparser
import fcntl
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tarfile
from contextlib import ExitStack
from pathlib import Path
from urllib.parse import unquote, urlsplit

from deployment_snapshot import healthy
from network_bootstrap import VARIABLE as NETWORK_BOOTSTRAP
from platform_environment import scoped_policy
from runtime_policy import checked_runtime, control_runtime

ROOT = Path(__file__).resolve().parents[1]
CONTROL = {"api", "dag-processor", "scheduler", "triggerer"}
SETUP = {"init", "volume-init"}
IMAGE = r"sha256:[0-9a-f]{64}"
LABEL = "io.airflow-management.cold-release"
CENTRAL = {"marquez", "marquez-web"}
OCI_INDEX = {"application/vnd.oci.image.index.v1+json",
             "application/vnd.docker.distribution.manifest.list.v2+json"}
OCI_MANIFEST = {"application/vnd.oci.image.manifest.v1+json",
                "application/vnd.docker.distribution.manifest.v2+json"}


def require(condition, message):
    if not condition:
        raise ValueError(message)


def command(*args, cwd=None, stdin=None):
    # Do not log resolved Compose, Docker environment or backend details.
    result = subprocess.run(
        args, cwd=cwd, input=stdin, text=True, capture_output=True, check=False
    )
    require(result.returncode == 0, "Command failed: " + " ".join(map(str, args[:2])))
    return result.stdout.strip()


def sha(path):
    require(
        path.is_file() and not path.is_symlink(),
        "Missing or linked release input: " + path.name,
    )
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def validate_oci_images(archive, members, rows, ids, platform):
    require(platform and re.fullmatch(r"[a-z0-9]+/[a-z0-9]+", platform), "Native OCI platform required")
    layout = json.load(archive.extractfile("oci-layout"))
    require(layout.get("imageLayoutVersion") == "1.0.0", "Invalid OCI layout version")
    index = json.load(archive.extractfile("index.json"))
    require(index["schemaVersion"] == 2, "Invalid OCI index")
    verified = set()
    runnable = set()

    def blob_path(descriptor):
        value = descriptor["digest"]
        require(re.fullmatch(IMAGE, value), "Invalid OCI descriptor digest")
        return "blobs/" + value.replace(":", "/", 1)

    def blob(descriptor, *, document=False):
        name = blob_path(descriptor)
        entry = members.get(name)
        require(entry is not None and entry.isfile() and entry.size == descriptor["size"],
                "OCI blob missing or wrong size")
        with archive.extractfile(entry) as stream:
            if document:
                require(entry.size <= 16 * 1024 * 1024, "Oversized OCI document")
                data = stream.read()
                digest = hashlib.sha256(data).hexdigest()
            elif name not in verified:
                digest = hashlib.file_digest(stream, "sha256").hexdigest()
            else:
                return name
        require(digest == name.rsplit("/", 1)[1], "OCI blob digest mismatch")
        verified.add(name)
        return json.loads(data) if document else name

    def inspect(descriptor, parents):
        name = blob_path(descriptor)
        require(name not in parents, "Recursive OCI index")
        metadata = descriptor.get("annotations", {})
        require(not {"org.opencontainers.image.ref.name", "io.containerd.image.name"} & metadata.keys(),
                "Named OCI images are not portable")
        value = blob(descriptor, document=True)
        kind = descriptor["mediaType"]
        require(value["schemaVersion"] == 2, "Invalid OCI manifest schema")
        if kind in OCI_INDEX:
            native = set()
            for child in value["manifests"]:
                if blob_path(child) not in members:
                    variant = child.get("platform", {})
                    declared = variant.get("os", "") + "/" + variant.get("architecture", "")
                    require(variant.get("os") and variant.get("architecture") and declared != platform,
                            "Native OCI manifest missing")
                    continue
                native.update(inspect(child, parents | {name}))
            return native
        require(kind in OCI_MANIFEST, "Unexpected OCI manifest type")
        config = blob(value["config"], document=True)
        config_path = blob_path(value["config"])
        layers = tuple(blob(layer) for layer in value["layers"])
        operating_system, architecture = config.get("os"), config.get("architecture")
        if operating_system not in (None, "unknown") and architecture not in (None, "unknown"):
            runnable.add((config_path, layers))
        return {value["config"]["digest"]} if f"{operating_system}/{architecture}" == platform else set()

    roots = set()
    native_configs = set()
    for descriptor in index["manifests"]:
        # Docker records distribution provenance on digest-only exports, without creating an image reference.
        require(all(re.fullmatch(r"containerd\.io/distribution\.source\.[a-z0-9][a-z0-9.:-]*", key)
                    for key in descriptor.get("annotations", {})), "Named OCI images are not portable")
        require(descriptor["digest"] not in roots, "Repeated OCI image")
        roots.add(descriptor["digest"])
        native = inspect(descriptor, set())
        require(native, "Native OCI manifest missing")
        native_configs.update(native)
    require(roots == ids or (native_configs == ids and len(roots) == len(ids)), "Image inventory differs from archive")
    require({(row["Config"], tuple(row["Layers"])) for row in rows} == runnable,
            "Docker and OCI image inventories differ")
    require({name for name, entry in members.items() if entry.isfile()}
            <= verified | {"manifest.json", "index.json", "oci-layout"}, "Unexpected OCI archive content")


def validate_archive(path, ids, expected=None, *, platform=None):
    digest = sha(path)
    require(expected is None or digest == expected, "Image archive checksum mismatch")
    with tarfile.open(path, "r:") as archive:
        entries = archive.getmembers()
        members = {entry.name: entry for entry in entries}
        require(len(entries) == len(members), "Repeated archive member")
        require("repositories" not in members, "Named legacy archive refused")
        rows = json.load(archive.extractfile("manifest.json"))
        found = set()
        for row in rows:
            require(not row.get("RepoTags"), "Refuse to replace image tags")
            if "index.json" not in members:
                with archive.extractfile(row["Config"]) as config:
                    found.add("sha256:" + hashlib.file_digest(config, "sha256").hexdigest())
        require(ids, "Image inventory differs from archive")
        if "index.json" in members:
            require(all(entry.isfile() or entry.isdir() for entry in entries), "Unexpected OCI archive member type")
            validate_oci_images(archive, members, rows, ids, platform)
        else:
            require(found == ids, "Image inventory differs from archive")

    return digest


def image_id(ref):
    value = command("docker", "image", "inspect", "--format", "{{.Id}}", ref)
    require(re.fullmatch(IMAGE, value), "Invalid Docker image ID")
    return value


def inventory():
    return set(
        command("docker", "image", "ls", "--no-trunc", "--all", "--quiet").splitlines()
    )


def image_transfer(kit, ids, expected, *, verify, dry_run, platform):
    require(all(re.fullmatch(IMAGE, i) for i in ids), "Full image IDs required")
    archive = kit / "images.tar"
    require(re.fullmatch(r"[a-f0-9]{64}", expected), "Invalid expected checksum")
    validate_archive(archive, ids, expected, platform=platform)
    missing = ids - inventory()
    if missing and not dry_run and not verify:
        command("docker", "image", "load", "--input", archive)
        missing = ids - inventory()
    if verify or not dry_run:
        require(not missing, "Missing required images")
    return len(missing)


def paths(root, env):
    if env == "dev":
        return root / ".local", root / "compose.yaml"
    return root / ".local/environments/prd", root / "compose.production.yaml"


def compose(root, env, *args, override=None):
    state, _ = paths(root, env)
    # The release file is data, never shell input. Prevent exported variables
    # or a developer .env file from overriding its two immutable references.
    lines = (state / "release.env").read_text().splitlines()
    require(
        len(lines) == 2 and all("=" in line for line in lines),
        "Invalid release variables",
    )
    values = dict(line.split("=", 1) for line in lines)
    require(
        set(values) == {"AIRFLOW_RUNTIME_IMAGE", "REDIS_IMAGE"}
        and re.fullmatch(IMAGE, values["AIRFLOW_RUNTIME_IMAGE"])
        and re.fullmatch(r"[a-z0-9./:_-]+@" + IMAGE, values["REDIS_IMAGE"]),
        "Invalid release.env",
    )
    base = root / ("compose.production.base.yaml" if env == "prd" else "compose.airflow.yaml")
    options = ["-f", base, "-f", state / "generated/workloads.json"]
    portable = "--no-path-resolution" in args
    state_input = "./" + state.relative_to(root).as_posix() if portable else state.resolve()
    if override is not None:
        options.extend(["-f", "-"])
    return command(
        "env",
        "-i",
        "PATH=" + os.environ["PATH"],
        "HOME=" + str(Path.home()),
        "AIRFLOW_STATE_DIR=" + str(state_input),
        *[
            key + "=" + os.environ[key]
            for key in (
                "DOCKER_HOST",
                "DOCKER_CONTEXT",
                "DOCKER_CONFIG",
                "XDG_RUNTIME_DIR",
            )
            if key in os.environ
        ],
        "docker",
        "compose",
        "--project-directory",
        root,
        "--env-file",
        state / "release.env",
        *options,
        *args,
        cwd=root,
        stdin=json.dumps(override) if override is not None else None,
    )


def describe(root, env, revision):
    state, model = paths(root, env)
    require(
        model.is_file() and not model.is_symlink(),
        f"{env}: reviewed Compose definition missing",
    )
    command(
        "git",
        "ls-files",
        "--error-unmatch",
        model.name,
        "policies/runtime-images.json",
        "policies/resource-authority.json",
        cwd=root,
    )
    for path in (
        state / "deployments/current.json",
        state / "generated/airflow.cfg",
        state / "runtime.env",
        state / "release.env",
    ):
        sha(path)
    receipt = json.loads((state / "deployments/current.json").read_text())
    require(
        receipt["status"] == "PASS" and receipt["manager_commit"] == revision,
        f"{env}: successful receipt matching checkout required",
    )
    policy = json.loads((root / "policies/runtime-images.json").read_text())["images"]
    allowed = {"production"} if env == "prd" else {"development", "conformance"}
    require(
        all(p["environment"] in allowed for p in receipt["projects"]),
        "Wrong release environment",
    )
    authority = scoped_policy(
        json.loads((root / "policies/resource-authority.json").read_text()), env
    )
    approved, _ = control_runtime(authority, receipt, policy, production=env == "prd")
    require(receipt["runtime_image"] == approved, "Control runtime receipt drift")
    runtimes = {approved}
    for project in receipt["projects"]:
        if not project["enabled"]:
            continue
        if project["environment"] != "conformance":
            require(
                receipt.get("deployment_checks", {}).get(project["id"], {}).get("status")
                == "PASS",
                "Missing successful environment checks",
            )
        runtimes.add(checked_runtime(project, authority, policy))
    mounts = state / "generated/workloads.json"
    mounts_digest = sha(mounts)
    config = json.loads(
        compose(root, env, "config", "--format", "json", "--no-path-resolution")
    )
    services = config["services"]
    workers = receipt["worker_images"]
    live = CONTROL | {"redis"} | (CENTRAL if env == "dev" else set())
    require(
        live <= services.keys()
        and workers
        and all(re.fullmatch(r"worker(?:-[a-z0-9][a-z0-9-]*)?", name) for name in workers),
        "Incomplete Airflow stack",
    )
    require(
        all(services[name]["image"] == receipt["image"] for name in CONTROL)
        and all(name in services and services[name]["image"] == image for name, image in workers.items())
        and services.keys() - live - SETUP - {"worker"} <= workers.keys(),
        "Airflow image or worker drift",
    )
    private = state.resolve()
    require(
        private.stat().st_uid == os.getuid() and not private.stat().st_mode & 0o022,
        "Unsafe state directory",
    )
    for volume in config.get("volumes", {}).values():
        require(
            not volume.get("external") and not volume.get("driver_opts"),
            "External or custom volume requires review",
        )
    for service in services.values():
        require(
            re.fullmatch(r"(?:[a-z0-9./:_-]+@)?" + IMAGE, service["image"])
            and "build" not in service,
            "Unpinned service or build context",
        )
        for mount in service.get("volumes", []):
            if mount["type"] == "bind":
                source = Path(mount["source"])
                path = (root / source).resolve(strict=True)
                require(
                    not source.is_absolute()
                    and ".." not in source.parts
                    and mount.get("read_only"),
                    "Unportable bind mount",
                )
                if source.parts[0] == ".local":
                    require(
                        path.is_relative_to(private)
                        and (
                            env != "dev"
                            or not path.is_relative_to(private / "environments")
                        ),
                        "Cross-environment private mount",
                    )
                else:
                    require(
                        path.is_relative_to(root)
                        and not path.is_relative_to((root / ".local").resolve()),
                        "Unexpected bind source",
                    )
    control = authority["network_control_image"]
    require(re.fullmatch(IMAGE, control), "Unpinned network controller")
    fingerprint = hashlib.sha256(
        json.dumps(config, sort_keys=True).encode()
    ).hexdigest()
    return config, {
        "project": config["name"],
        "runtimes": sorted(runtimes),
        "workloads_sha256": mounts_digest,
        "active_services": sorted(live | workers.keys()),
        "network_control": control,
        "compose_sha256": fingerprint,
        "cfg_sha256": sha(state / "generated/airflow.cfg"),
        "receipt_sha256": sha(state / "deployments/current.json"),
    }


def check_pair(models, root):
    if len(models) < 2:
        return
    dev, prd = models["dev"], models["prd"]
    require(dev["name"] != prd["name"], "Compose project collision")

    def private(model, key):
        return {
            v["name"]
            for name, v in model.get(key, {}).items()
            if not (
                key == "networks"
                and name in ("postgres", "lineage")
                and v.get("external")
            )
        }

    for key in ("volumes", "networks"):
        require(private(dev, key).isdisjoint(private(prd, key)), "Shared " + key)
    left, right = [paths(root, e)[0] for e in ("dev", "prd")]
    for name in ("fernet-key", "jwt-secret", "api-secret", "redis-password"):
        values = [
            (folder / "secrets" / name).read_bytes().strip() for folder in (left, right)
        ]
        require(all(values) and values[0] != values[1], "Missing or shared private key")
    databases = set()
    namespaces = set()
    for folder in (left, right):
        uri = urlsplit((folder / "secrets/database-uri").read_text().strip())
        require(uri.hostname and uri.path.strip("/"), "Missing metadata identity")
        databases.add(unquote(uri.path))
        cfg = configparser.ConfigParser(interpolation=None)
        cfg.read(folder / "generated/airflow.cfg")
        namespaces.add(cfg["openlineage"]["namespace"])
    require(
        len(databases) == len(namespaces) == 2 and "" not in namespaces,
        "Shared metadata or lineage namespace",
    )

    def ports(model):
        return {
            p["published"]
            for svc in model["services"].values()
            for p in svc.get("ports", [])
        }

    require(ports(dev).isdisjoint(ports(prd)), "Port collision")


def containers(project):
    ids = command(
        "docker",
        "ps",
        "-aq",
        "--no-trunc",
        "--filter",
        "label=com.docker.compose.project=" + project,
    ).splitlines()
    result = {}
    if ids:
        for obj in json.loads(command("docker", "inspect", *ids)):
            labels = obj["Config"]["Labels"]
            service = labels["com.docker.compose.service"]
            require(service not in result, "Duplicate Compose service")
            result[service] = obj
    return result


def hashes(root, env, override=None):
    rows = compose(root, env, "config", "--hash", "*", override=override)
    return dict(line.split() for line in rows.splitlines())


def check_limits(service, obj):
    """Docker update can change limits without refreshing Compose labels."""
    host = obj["HostConfig"]
    for field, key, factor in [
        ("cpus", "NanoCpus", 10**9),
        ("mem_limit", "Memory", 1),
        ("pids_limit", "PidsLimit", 1),
    ]:
        if field in service:
            require(
                host.get(key) == round(float(service[field]) * factor),
                "Effective Docker limit drift: " + field,
            )
    require(
        not host.get("Privileged")
        and not host.get("CapAdd")
        and not host.get("Devices")
        and not host.get("DeviceRequests")
        and bool(host.get("ReadonlyRootfs")) == bool(service.get("read_only"))
        and set(host.get("CapDrop") or []) == set(service.get("cap_drop") or []),
        "Unexpected container privileges",
    )


def pack(kit, models, records, revision, architecture, dry_run, root):
    ids = set()
    for env, model in models.items():
        active = containers(model["name"])
        expected = hashes(root, env)
        running = {name for name, obj in active.items() if obj["State"]["Running"]}
        record = records[env]
        require(running == set(record["active_services"]), f"{env}: live service inventory drift")
        services = {}
        for name, value in model["services"].items():
            expected_image = image_id(value["image"])
            if name in running:
                obj = active[name]
                # Format2 has no reviewed replay contract for post-ACL external
                # attachments and its per-boot proof. Never silently export an
                # externally attached worker as ordinary Compose-only topology.
                bootstrap = [value for value in obj["Config"].get("Env", [])
                             if value.startswith(NETWORK_BOOTSTRAP + "=")]
                require(
                    not (bootstrap == [NETWORK_BOOTSTRAP + "=required"]
                         and re.fullmatch(r"worker(?:-[a-z0-9][a-z0-9-]*)?", name)),
                    f"{env}: EXTERNAL_POSTGRES_COLD_PACK_PENDING: post-ACL transport replay requires review",
                )
                require(
                    healthy(obj) and obj["Image"] == expected_image,
                    f"{env}: service unavailable or image drift: {name}",
                )
                require(
                    obj["Config"]["Labels"].get("com.docker.compose.config-hash") == expected[name],
                    f"{env}: Compose drift: {name}",
                )
                attached = set(obj["NetworkSettings"]["Networks"])
                declared = {model["networks"][key]["name"] for key in value.get("networks", {})}
                require(attached == declared, f"{env}: live network attachment drift: {name}")
                check_limits(value, obj)
            services[name] = expected_image
        record["services"] = services
        ids.update([*services.values(), *record["runtimes"], record["network_control"]])
    size = sum(
        int(command("docker", "image", "inspect", "--format", "{{.Size}}", i))
        for i in ids
    )
    if dry_run:
        return {"status": "PLAN", "images": len(ids), "image_bytes": size}
    require(not kit.exists() and not kit.is_symlink(), "Use a fresh destination")
    require(
        shutil.disk_usage(kit.parent).free > size * 2, "Insufficient space for export"
    )
    kit.mkdir(mode=0o700)
    archive = kit / "images.tar"
    command("docker", "image", "save", "--output", archive, *sorted(ids))
    digest = validate_archive(archive, ids, platform=architecture)
    manifest = kit / "manifest.json"
    manifest.write_text(
        json.dumps(
            {
                "format": 2,
                "manager_commit": revision,
                "platform": architecture,
                "environments": records,
                "images_sha256": digest,
            },
            indent=2,
            sort_keys=True,
        )
        + "\n"
    )
    return {"status": "EXPORTED", "images": len(ids), "sha256": sha(manifest)}


def override(record, digest, model):
    return {
        "volumes": {k: {"labels": {LABEL: digest}} for k in model.get("volumes", {})},
        "networks": {
            k: {"labels": {LABEL: digest}}
            for k, n in model.get("networks", {}).items()
            if not n.get("external")
        },
        "services": {
            name: {
                "image": image,
                "restart": "no",
                "pull_policy": "never",
                "labels": {LABEL: digest},
            }
            for name, image in record["services"].items()
        },
    }


def inspect_target(
    model, record, digest, expected, *, shared_lineage=None, lineage_pending=False
):
    actual = containers(model["name"])
    wanted = record["services"]
    require(actual.keys() <= wanted.keys(), "Unexpected service on destination")
    for name, obj in actual.items():
        require(
            obj["Config"]["Labels"].get(LABEL) == digest
            and obj["Config"]["Labels"].get("com.docker.compose.config-hash")
            == expected[name]
            and obj["Image"] == wanted[name]
            and obj["State"]["Status"] == "created"
            and obj["HostConfig"]["RestartPolicy"]["Name"] == "no",
            "Destination active, foreign or changed",
        )
        check_limits(model["services"][name], obj)
    for kind in ("volume", "network"):
        known = set(command("docker", kind, "ls", "--format", "{{.Name}}").splitlines())
        for key, resource in model.get(kind + "s", {}).items():
            name = resource["name"]
            if resource.get("external"):
                shared = (
                    kind == "network" and key == "lineage" and name == shared_lineage
                )
                require(
                    kind == "network" and (name in known or (shared and lineage_pending)),
                    "Required external network missing",
                )
                if shared and name in known:
                    info = json.loads(command("docker", "network", "inspect", name))[0]
                    require(
                        info.get("Internal") is True
                        and (info["Labels"] or {}).get(LABEL) == digest,
                        "Shared lineage network differs from this recovery kit",
                    )
            elif name in known:
                info = json.loads(command("docker", kind, "inspect", name))[0]
                require(
                    (info["Labels"] or {}).get(LABEL) == digest,
                    "Foreign " + kind + " requires review",
                )
            elif actual.keys() == wanted.keys():
                raise ValueError("Missing " + kind + " on target")
    return sorted(wanted.keys() - actual.keys())


def recover(args, root, models, records, revision, architecture):
    kit = args.kit
    manifest = kit / "manifest.json"
    require(
        args.sha256 and sha(manifest) == args.sha256,
        "Trusted external manifest SHA-256 required",
    )
    data = json.loads(manifest.read_text())
    verify = args.operation == "verify"
    if data.get("contract_version") == 1 and data.get("owner") == "Airflow-Management":
        require(
            args.images_only and args.environment == "dev",
            "Historical backup supports DEV images only",
        )
        ids = set(data["images"].values())
        expected = data["files"]["images.tar"]["sha256"]
    else:
        require(
            data["format"] == 2 and data["platform"] == architecture,
            "Incompatible release format or platform",
        )
        require(
            data["manager_commit"] == revision, "Checkout differs from captured release"
        )
        ids = set()
        for env in selected(args.environment):
            record = data["environments"][env]
            if not args.images_only:
                model = models[env]
                require(
                    record == records[env] | {"services": record["services"]}
                    and record["services"].keys() == model["services"].keys(),
                    "Release configuration drift",
                )
                records[env] = record
            ids.update(
                [
                    *record["runtimes"],
                    record["network_control"],
                    *record["services"].values(),
                ]
            )
        # A combined kit is a single native archive. Never load the other environment implicitly.
        require(
            set(data["environments"]) == set(selected(args.environment)),
            "Select exactly the environments in this kit",
        )
        expected = data["images_sha256"]
    overrides = {
        env: override(records[env], args.sha256, model) for env, model in models.items()
    }
    checks = {env: hashes(root, env, overrides[env]) for env in models}
    dev_lineage = models.get("dev", {}).get("networks", {}).get("lineage", {})
    prd_lineage = models.get("prd", {}).get("networks", {}).get("lineage", {})
    shared_lineage = None
    if (
        dev_lineage.get("internal") and not dev_lineage.get("external")
        and prd_lineage.get("external") and dev_lineage["name"] == prd_lineage["name"]
    ):
        shared_lineage = dev_lineage["name"]
    pending = {}
    for env, model in models.items():
        pending[env] = inspect_target(
            model, records[env], args.sha256, checks[env],
            shared_lineage=shared_lineage, lineage_pending=bool(pending.get("dev")) and not verify,
        )
    missing = image_transfer(kit, ids, expected, verify=verify,
                             dry_run=args.dry_run, platform=architecture)
    if args.dry_run:
        return {
            "status": "PLAN",
            "missing_images": missing,
            "missing_services": pending,
        }
    if args.images_only:
        return {"status": "IMAGES_VERIFIED", "images": len(ids)}
    for env, services in pending.items():
        if services and not verify:
            require(
                inspect_target(
                    models[env], records[env], args.sha256, checks[env], shared_lineage=shared_lineage
                )
                == services,
                "Destination changed after bootstrap preflight",
            )
            compose(
                root,
                env,
                "create",
                "--no-build",
                "--no-recreate",
                "--pull",
                "never",
                override=overrides[env],
            )
        require(
            not inspect_target(
                models[env], records[env], args.sha256, checks[env], shared_lineage=shared_lineage
            ),
            "Cold environment incomplete",
        )
    return {
        "status": "CREATED_STOPPED" if any(pending.values()) else "VERIFIED_STOPPED",
        "environments": list(models),
        "images": len(ids),
    }


def selected(name):
    return ["dev", "prd"] if name == "all" else ["prd" if name == "prod" else name]


def execute(args):
    root = args.checkout.resolve(strict=True)
    require(
        not args.images_only or args.operation != "export",
        "Export requires release validation",
    )
    require(
        not args.dry_run or args.operation != "verify", "Verify is already read-only"
    )
    if not args.kit and args.dry_run and args.operation == "bootstrap":
        missing = []
        for env in selected(args.environment):
            state, model = paths(root, env)
            for path in (
                model,
                state / "deployments/current.json",
                state / "runtime.env",
                state / "release.env",
                state / "generated/airflow.cfg",
                state / "secrets",
                state / "generated/workloads.json",
            ):
                if not path.exists():
                    missing.append(str(path.relative_to(root)))
        command("docker", "compose", "version")
        command("docker", "version", "--format", "{{.Server.Os}}/{{.Server.Arch}}")
        return {
            "status": "INPUTS_REQUIRED",
            "missing": missing,
            "required": ["--kit", "--sha256"],
            "activated": False,
        }
    require(args.kit or (args.dry_run and args.operation == "export"), "Specify --kit")
    if args.operation == "export" and args.kit:
        require(
            not args.kit.resolve().is_relative_to(root),
            "Export to independent storage outside checkout",
        )
    require(
        Path(command("git", "rev-parse", "--show-toplevel", cwd=root)) == root,
        "Select a repository root",
    )
    revision = command("git", "rev-parse", "HEAD", cwd=root)
    require(
        not command("git", "status", "--porcelain", "--untracked-files=no", cwd=root),
        "Tracked changes in checkout",
    )
    architecture = command(
        "docker", "version", "--format", "{{.Server.Os}}/{{.Server.Arch}}"
    )
    command("docker", "compose", "version")
    with ExitStack() as locks:
        if not args.images_only:
            for env in selected(args.environment):
                state, _ = paths(root, env)
                lock = state / "deploy.lock"
                require(
                    state.is_dir() and not lock.is_symlink(),
                    "Missing private state or unsafe deployment lock",
                )
                handle = locks.enter_context(lock.open("a"))
                fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return transfer(args, root, revision, architecture)


def transfer(args, root, revision, architecture):
    records, models = {}, {}
    if not args.images_only:
        for env in selected(args.environment):
            models[env], records[env] = describe(root, env, revision)
        check_pair(models, root)
    if args.operation == "export":
        return pack(
            args.kit, models, records, revision, architecture, args.dry_run, root
        )
    return recover(args, root, models, records, revision, architecture)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("operation", choices=["export", "bootstrap", "verify"])
    parser.add_argument(
        "--environment", required=True, choices=["dev", "prd", "prod", "all"]
    )
    parser.add_argument("--checkout", type=Path, default=ROOT)
    parser.add_argument("--kit", type=Path)
    parser.add_argument("--sha256")
    parser.add_argument("--images-only", action="store_true")
    parser.add_argument("--dry-run", action="store_true")
    os.umask(0o077)
    try:
        print(json.dumps(execute(parser.parse_args()), sort_keys=True))
    except (
        RuntimeError,
        AttributeError,
        ValueError,
        TypeError,
        KeyError,
        OSError,
        tarfile.TarError,
        configparser.Error,
    ) as error:
        print(
            "BLOCKED:",
            str(error) if type(error) is ValueError else type(error).__name__,
            file=sys.stderr,
        )
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()
