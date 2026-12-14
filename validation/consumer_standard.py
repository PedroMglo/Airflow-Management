"""Generate or check a consumer worktree. No credentials, push or approval."""

import hashlib
import json
import os
import re
import subprocess
import tempfile
from pathlib import Path

import yaml

from .governance import load
from .project import check_project
from .standard import (
    check_repository,
    consumer_harness,
    files,
    previous_workflow,
    template_source,
)

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = Path(".github/workflows/airflow.yml")


MANIFEST = Path("airflow/project.yml")
HARNESS_MARKER = Path(".codex/airflow-manager-harness.json")
HOOK_EXAMPLE = Path(".codex/hooks.json.example")
# Exact workflow distributed at 02db704. Never trust consumer-supplied fingerprints.
V1_WORKFLOW = "c9eb2c40496009e7e344fcdb223277d51eb4ef0eda2a977ffa78c112de2ef64d"
PREVIOUS_HOOK_EXAMPLE = "3093a988bc45f32210b82b47af886b1edf75d76dc9d2f21ea921dbf297f5ed18"


def render(project_id, repository, environment, components, description=None, *, include_harness=False):
    if not re.fullmatch(r"[a-z][a-z0-9-]{2,47}", project_id):
        raise ValueError("Use a lowercase deployment ID of 3 to 48 characters")
    if repository is not None and not re.fullmatch(
        r"[A-Za-z0-9-]{3,}/[A-Za-z0-9_.-]{3,100}", repository
    ):
        raise ValueError("Expected owner/repository")
    if environment not in (None, "development", "production") or not set(components) <= {
        "airflow",
        "dlt",
        "dbt",
        "openlineage",
    }:
        raise ValueError("Unsupported target or component")
    selected = ["airflow", *sorted(set(components) - {"airflow"})]
    output = {p: template_source(p).read_bytes() for p in files(selected)}
    if include_harness:
        output.update(consumer_harness(selected))
    manifest = MANIFEST
    value = load(output[manifest])
    value.update(
        project_id=project_id,
        name=repository.split("/")[1] if repository else project_id,
        components=selected,
        environment=environment,
        description=description or "Fluxos de dados de " + (repository or project_id),
    )
    value["ownership"] = {
        "owner": repository.split("/")[0] if repository else None,
        "repository": repository,
    }
    value["resources"].update(runtime=project_id + "-py312-v1", pools=[])
    output[manifest] = yaml.safe_dump(
        value, sort_keys=False, allow_unicode=True
    ).encode()
    if "dlt" in selected:
        for name, suffix in [("requirements.txt", "in"), ("requirements.lock", "lock")]:
            output[Path("airflow") / name] = (
                ROOT / "runtime" / ("dlt." + suffix)
            ).read_bytes()
    if "dbt" in selected:
        path = Path("airflow/dbt/dbt_project.yml")
        name = project_id.replace("-", "_")
        output[path] = yaml.safe_dump(
            load(output[path]) | {"name": name, "profile": name}, sort_keys=False
        ).encode()
    return output


def safe_path(root, rel):
    path = Path(root)
    if rel.is_absolute() or ".." in rel.parts or ".git" in rel.parts or not rel.parts:
        raise ValueError(f"Unsafe destination: {rel}")
    if any(p.is_symlink() for p in (path, *path.parents)):
        raise ValueError("Refusing symlink destination")
    for part in rel.parts:
        path = path / part
        if path.is_symlink() or (path.is_dir() and (path / ".git").exists()):
            raise ValueError(f"Link or nested repository: {rel}")
    if path.exists() and not path.is_file():
        raise ValueError(f"Expected regular file: {rel}")
    return path


def read_manifest(root):
    value = load(safe_path(root, MANIFEST).read_bytes())
    if not isinstance(value, dict) or value.get("contract_version") != "1.0":
        raise ValueError("Unsupported project contract, explicit migration required")
    return value


def harness_installed(root):
    path = Path(root) / HARNESS_MARKER
    return path.exists() or path.is_symlink()


def verify(root, *, local=False, checks=None):
    manifest = read_manifest(root)
    pending = manifest.get("ownership") == {"owner": None, "repository": None}
    results = check_project(root, local=local and pending)
    if checks is not None:
        checks.extend(results)
    failures = [r for r in results if r["status"] == "FAIL"]
    if failures:
        raise ValueError(json.dumps(failures))
    check_repository(
        lambda path: safe_path(root, path).read_bytes(), manifest["components"]
    )
    if harness_installed(root):
        # The local scaffold verifies the exact managed assets. Deployment
        # validation does not call this optional developer-tool check.
        for rel, expected in consumer_harness(manifest["components"]).items():
            current = safe_path(root, rel).read_bytes()
            if rel == HOOK_EXAMPLE and can_update_managed(rel, current, update=True):
                continue
            if current != expected:
                raise ValueError(f"Managed consumer harness differs: {rel}")
    return pending


def can_update_managed(rel, content, *, previous=None, update=False):
    if rel == WORKFLOW:
        return content == previous or (
            update and (hashlib.sha256(content).hexdigest() == V1_WORKFLOW or previous_workflow(content))
        )
    return update and rel == HOOK_EXAMPLE and hashlib.sha256(content).hexdigest() == PREVIOUS_HOOK_EXAMPLE


def plan(root, defaults, *, previous=None, update=False):
    actions = {}
    for rel, data in defaults.items():
        path = safe_path(root, rel)
        action = "create"
        if path.exists():
            current = path.read_bytes()
            action = "unchanged" if current == data else "preserve"
            if action == "preserve" and (rel == WORKFLOW or rel.parts[0] in (".agents", ".codex")):
                stock = can_update_managed(rel, current, previous=previous, update=update)
                action = "update" if stock else "conflict"
        elif (
            rel.name == ".gitkeep"
            and path.parent.is_dir()
            and any(path.parent.iterdir())
        ):
            action = "preserve"
        actions[rel] = action
    return actions


def write_file(path, data, original=None):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        temp = Path(stream.name)
        try:
            stream.write(data)
            stream.close()
            temp.chmod(0o644)
            if original is None:
                os.link(temp, path)
            else:
                if path.is_symlink() or path.read_bytes() != original:
                    raise ValueError("Workflow changed during update")
                temp.replace(path)
        finally:
            temp.unlink(missing_ok=True)


def propose(root, defaults, *, previous=None, apply=False, update=False, local=False):
    root = Path(root)
    actions = plan(root, defaults, previous=previous, update=update)
    if "conflict" in actions.values():
        raise ValueError("Managed workflow or harness has local changes or unknown origin")
    changes = [p for p, a in actions.items() if a in ("create", "update")]
    if apply:
        written = {}
        created = []
        try:
            for rel in changes:
                path = safe_path(root, rel)
                old = None
                if actions[rel] == "update":
                    old = path.read_bytes()
                    if not can_update_managed(rel, old, previous=previous, update=update):
                        raise ValueError(f"Managed file changed during update: {rel}")
                for parent in reversed(path.parents):
                    if not parent.exists():
                        parent.mkdir()
                        created.append(parent)
                write_file(path, defaults[rel], old)
                written[rel] = old
            verify(root, local=local)
        except BaseException:
            # Only undo this operation's own bytes. Preserve concurrent edits.
            for rel, old in reversed(written.items()):
                path = safe_path(root, rel)
                if path.exists() and path.read_bytes() == defaults[rel]:
                    if old is None:
                        path.unlink()
                    else:
                        write_file(path, old, defaults[rel])
            for folder in reversed(created):
                if folder.exists() and not any(folder.iterdir()):
                    folder.rmdir()
            raise
    return [str(p) for p in changes]


def manage(args, parser):
    args.root = Path(args.project)
    previous = None
    if args.mode == "check":
        verify(args.root)
        return
    if args.mode == "bootstrap":
        if args.root.exists() or not args.project_id or not args.repository:
            parser.error(
                "Bootstrap requires a new destination, project ID and repository"
            )
        defaults = render(
            args.project_id, args.repository, args.environment, args.component, include_harness=True
        )
    else:
        manifest = load(safe_path(args.root, Path("airflow/project.yml")).read_text())
        if (
            manifest.get("contract_version") != "1.0"
            or "airflow" not in manifest["components"]
        ):
            parser.error("Incompatible project contract, explicit migration required")
        defaults = render(
            manifest["project_id"],
            manifest["ownership"]["repository"],
            manifest["environment"],
            manifest["components"],
            include_harness=harness_installed(args.root),
        )
        if args.previous_manager_sha:
            if not re.fullmatch("[a-f0-9]{40}", args.previous_manager_sha):
                parser.error("Previous manager version requires full SHA")
            git = ["git", "-C", str(ROOT)]
            subprocess.run(
                [
                    *git,
                    "merge-base",
                    "--is-ancestor",
                    args.previous_manager_sha,
                    "HEAD",
                ],
                check=True,
            )
            previous = subprocess.check_output(
                [
                    *git,
                    "show",
                    args.previous_manager_sha + ":templates/project/" + str(WORKFLOW),
                ]
            )
    changes = propose(
        args.root,
        defaults,
        previous=previous,
        apply=args.apply,
        update=args.mode == "update",
    )
    print(json.dumps({"applied": args.apply, "paths": changes}, indent=2))
