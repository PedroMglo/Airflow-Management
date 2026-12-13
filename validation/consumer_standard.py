"""Generate or check a consumer worktree. No credentials, push or approval."""

import json
import re
import subprocess
import tempfile
from pathlib import Path

import yaml

from validation.governance import load
from validation.project import check_project
from validation.standard import TEMPLATE, check_repository, files

ROOT = Path(__file__).resolve().parents[1]
WORKFLOW = Path(".github/workflows/airflow.yml")


def render(project_id, repository, environment, components):
    if not re.fullmatch(r"[a-z][a-z0-9-]{2,47}", project_id):
        raise ValueError("Use a lowercase deployment ID of 3 to 48 characters")
    if not re.fullmatch(r"[A-Za-z0-9-]{3,}/[A-Za-z0-9_.-]{3,100}", repository):
        raise ValueError("Expected owner/repository")
    if environment not in ("development", "production") or not set(components) <= {
        "airflow",
        "dlt",
        "dbt",
        "openlineage",
    }:
        raise ValueError("Unsupported target or component")
    selected = ["airflow", *sorted(set(components) - {"airflow"})]
    output = {p: (TEMPLATE / p).read_bytes() for p in files(selected)}
    manifest = Path("airflow/project.yml")
    value = load(output[manifest])
    value.update(
        project_id=project_id,
        name=repository.split("/")[1],
        components=selected,
        environment=environment,
        description="Fluxos de dados de " + repository,
    )
    value["ownership"] = {"owner": repository.split("/")[0], "repository": repository}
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
    path = root
    for part in rel.parts:
        path = path / part
        if path.is_symlink():
            raise ValueError("Refusing symlink in managed path")
    return path


def verify(root):
    check_repository(lambda path: safe_path(root, path).read_bytes())
    failures = [r for r in check_project(root) if r["status"] == "FAIL"]
    if failures:
        raise ValueError(json.dumps(failures))


def propose(root, defaults, *, previous=None, apply=False):
    """Add missing skeleton files. Only a proven old stock workflow can be replaced."""
    root = Path(root)
    if root.is_symlink():
        raise ValueError("Refusing symlink destination")
    changes = {}
    for rel, data in defaults.items():
        path = safe_path(root, rel)
        if path.exists():
            if rel != WORKFLOW or path.read_bytes() == data:
                continue
            if previous is None or path.read_bytes() != previous:
                raise ValueError("Managed workflow has local changes or unknown origin")
        elif (
            rel.name == ".gitkeep"
            and path.parent.is_dir()
            and any(path.parent.iterdir())
        ):
            continue
        changes[rel] = data
    if apply:
        for rel, data in changes.items():
            path = safe_path(root, rel)
            path.parent.mkdir(parents=True, exist_ok=True)
            if rel == WORKFLOW and previous is not None and path.exists():
                if path.read_bytes() != previous:
                    raise ValueError("Workflow changed during update")
                with tempfile.NamedTemporaryFile(
                    dir=path.parent, delete=False
                ) as stream:
                    stream.write(data)
                Path(stream.name).replace(path)
            else:
                with path.open("xb") as stream:
                    stream.write(data)
        verify(root)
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
            args.project_id, args.repository, args.environment, args.component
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
    changes = propose(args.root, defaults, previous=previous, apply=args.apply)
    print(json.dumps({"applied": args.apply, "paths": changes}, indent=2))
