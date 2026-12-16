"""Offline developer assistance only. No credential lookup, Git writes or execution."""

import argparse
import json
import re
import shutil
import subprocess
from pathlib import Path

import yaml

from . import __version__
from .consumer_standard import (
    MANIFEST,
    harness_installed,
    plan,
    propose,
    read_manifest,
    render,
    safe_path,
    verify,
)
from .evidence import RULES


def context(cwd):
    def git(*args):
        return subprocess.check_output(
            ["git", "-c", "core.fsmonitor=false", "-C", str(cwd), *args],
            text=True,
            stderr=subprocess.DEVNULL,
            timeout=15,
        ).rstrip("\n")

    if not any(
        (p / ".git").is_file() or (p / ".git/HEAD").is_file()
        for p in (cwd, *cwd.parents)
    ):
        return cwd, None, None
    if not shutil.which("git"):
        raise ValueError("Git required to inspect this worktree")
    root = Path(git("rev-parse", "--show-toplevel"))
    if not cwd.is_relative_to(root):
        raise ValueError("Unexpected Git root")
    for entry in git("ls-files", "--stage", "--full-name", "-z", "--", ":/").split(
        "\0"
    ):
        if entry.startswith("160000 "):
            name = entry.split("\t", 1)[1]
            if name.split("/")[0] in {
                "airflow",
                ".github",
                ".codex",
                ".agents",
                "contract-examples",
            }:
                raise ValueError("Submodule in a managed path")
    try:
        # Never connect or display a credential-bearing URL.
        url = git("config", "--local", "--get", "remote.origin.url")
    except subprocess.CalledProcessError:
        url = ""
    match = re.fullmatch(
        r"(?:git@github\.com:|https://github\.com/|ssh://git@github\.com/)([\w-]+/[\w.-]+?)(?:\.git)?/?",
        url,
        re.ASCII,
    )
    try:
        branch = git("symbolic-ref", "--short", "HEAD")
    except subprocess.CalledProcessError:
        branch = None
    return root, match[1] if match else None, branch


def defaults_for(root, args, origin, branch):
    if safe_path(root, MANIFEST).exists() or args.command == "update":
        m = read_manifest(root)
        for key in ("project_id", "environment", "description"):
            if getattr(args, key, None) and getattr(args, key) != m.get(key):
                raise ValueError(f"Existing {key} differs. Review airflow/project.yml")
        if (
            getattr(args, "repository", None)
            and args.repository != m["ownership"]["repository"]
        ):
            raise ValueError("Review repository ownership in airflow/project.yml")
        if getattr(args, "components", None) and set(args.components.split(",")) != set(
            m["components"]
        ):
            raise ValueError("Review components in airflow/project.yml")
        return render(
            m["project_id"],
            m["ownership"]["repository"],
            m["environment"],
            m["components"],
            m.get("description"),
            include_harness=bool(args.harness) or harness_installed(root),
        )
    repo = args.repository or origin
    default = repo.split("/")[1] if repo else root.name
    project = args.project_id or re.sub("[^a-z0-9-]+", "-", default.lower()).strip("-")
    components = (args.components or "airflow").split(",")
    if "airflow" not in components:
        raise ValueError("--components must include airflow")
    return render(
        project,
        repo,
        args.environment or ("production" if branch == "main" else "development"),
        components,
        args.description,
        include_harness=args.harness is not False,
    )


def check_origin(manifest, origin, branch):
    if (
        origin
        and manifest["ownership"]["repository"]
        and origin.lower() != manifest["ownership"]["repository"].lower()
    ):
        raise ValueError("Git origin differs from airflow/project.yml")
    if branch in ("main", "air-dev") and manifest["environment"] != (
        "production" if branch == "main" else "development"
    ):
        raise ValueError("Branch and environment differ in airflow/project.yml")


def main(argv=None):
    parser = argparse.ArgumentParser(prog="airflow-manager", allow_abbrev=False)
    parser.add_argument(
        "--version", action="version", version="%(prog)s " + __version__
    )
    commands = parser.add_subparsers(dest="command", required=True)
    for name in ("init", "validate", "update"):
        sub = commands.add_parser(name, allow_abbrev=False)
        sub.add_argument("--json", action="store_true")
        if name != "validate":
            sub.add_argument("--dry-run", action="store_true")
            sub.add_argument("--harness", action=argparse.BooleanOptionalAction, default=None,
                             help="Include consumer-only agents/skills; default on for new init, opt-in for existing projects")
        if name == "init":
            sub.add_argument("--project-id")
            sub.add_argument("--repository", help="GitHub owner/repository")
            sub.add_argument("--description")
            sub.add_argument("--components", help="airflow[,dlt][,dbt]")
            sub.add_argument("--environment", choices=["production", "development"])
    args = parser.parse_args(argv)
    result = {
        "version": __version__,
        "local": "NOT_RUN",
        "remote": "NOT_RUN",
        "runtime": "NOT_RUN",
        "branches": "main (production), air-dev (development). Review and create manually.",
    }
    checks = []
    try:
        root, origin, branch = context(Path.cwd())
        dry = getattr(args, "dry_run", False)
        if args.command != "validate":
            defaults = defaults_for(root, args, origin, branch)
            identity = (
                read_manifest(root)
                if (root / MANIFEST).exists()
                else yaml.safe_load(defaults[MANIFEST])
            )
            check_origin(identity, origin, branch)
            update = args.command == "update"
            actions = plan(root, defaults, update=update)
            result["paths"] = {
                str(k): v for k, v in actions.items() if v != "unchanged"
            }
            if "conflict" in actions.values():
                raise ValueError(
                    "Resolve the managed workflow or harness conflict before applying"
                )
            if not dry:
                propose(root, defaults, apply=True, update=update, local=True)
        if not dry:
            pending = (
                verify(root, local=True, checks=checks)
                if args.command == "validate"
                else read_manifest(root)["ownership"]["repository"] is None
            )
            manifest = read_manifest(root)
            check_origin(manifest, origin, branch)
            result["local"] = "SCAFFOLD_ONLY" if pending else "PASS"
            result["onboarding"] = "PENDING" if pending or not origin else "UNVERIFIED"
    except (
        ValueError,
        TypeError,
        AttributeError,
        KeyError,
        OSError,
        subprocess.SubprocessError,
        yaml.YAMLError,
    ) as exc:
        result.update(
            local="FAIL",
            error="Invalid YAML, check syntax"
            if isinstance(exc, yaml.YAMLError)
            else str(exc),
        )
    if args.command == "validate":
        result["local_rules"] = [
            {
                "check": RULES[rule],
                "rule": rule,
                "status": next(
                    status for status in ("FAIL", "PASS", "N/A")
                    if any(r["requirement"] == rule and r["status"] == status for r in checks)
                ),
            }
            for rule in sorted({r["requirement"] for r in checks})
        ]
        if result["local"] == "SCAFFOLD_ONLY":
            for item in result["local_rules"]:
                if item["rule"] == "CONTRACT-01":
                    item["status"] = "PENDING"
    if args.json:
        print(json.dumps(result, sort_keys=True))
    else:
        for key, value in result.items():
            if key == "paths":
                for path, action in value.items():
                    print(f"{action:10} {path}")
            else:
                print(f"{key}  {value}")
    return int(result["local"] == "FAIL")


if __name__ == "__main__":
    raise SystemExit(main())
