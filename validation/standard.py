"""The tracked consumer template defines the minimum tree for each component."""

import ast
import json
import re
import tomllib
from pathlib import Path, PurePosixPath

from packaging.requirements import InvalidRequirement, Requirement
from packaging.utils import canonicalize_name
from packaging.version import InvalidVersion, Version

from . import SHARED_SKILLS
from .governance import load

TEMPLATE = Path(__file__).resolve().parents[1] / "templates/project"


SPECIALISTS = {
    "ingestion-engineer": "dlt",
    "dlt-ingestion": "dlt",
    "transformation-engineer": "dbt",
    "dbt-modeling": "dbt",
}


SHARED = {Path(".agents/skills") / name / "SKILL.md" for name in SHARED_SKILLS}


def template_source(rel):
    return (TEMPLATE.parents[1] if rel in SHARED else TEMPLATE) / rel


def files(components):
    for rel in sorted(SHARED):
        component = SPECIALISTS.get(rel.parent.name)
        if not component or component in components:
            yield rel
    for path in sorted(TEMPLATE.rglob("*")):
        if path.is_symlink():
            raise ValueError("Template must contain regular files only")
        if not path.is_file() or "__pycache__" in path.parts:
            continue
        rel = path.relative_to(TEMPLATE)
        if rel in SHARED:
            raise ValueError(f"Duplicate shared skill {rel}")
        if (
            rel.parts[0] == "airflow"
            and rel.parts[1] in ("dlt", "dbt")
            and rel.parts[1] not in components
        ):
            continue
        if rel.parts[0] in (".codex", ".agents"):
            component = SPECIALISTS.get(
                rel.parent.name if rel.name == "SKILL.md" else rel.stem
            )
            if component and component not in components:
                continue
        yield rel


def repository_files(components):
    return [
        p
        for p in files(components)
        if p.parts[0] not in ("airflow", "contract-examples")
    ]


def check_repository(read, components):
    """Read only manager-required blobs, never execute a consumer workflow."""
    for rel in repository_files(components):
        content = read(rel).strip()
        if not content:
            raise ValueError(f"Empty required file: {rel}")
        if (
            rel.parts[0] == ".github"
            and content != (TEMPLATE / rel).read_bytes().strip()
        ):
            raise ValueError(f"Managed workflow differs from standard: {rel}")

        if rel.suffix == ".toml":
            agent = tomllib.loads(content.decode())
            if agent.get("name") != rel.stem or not all(
                isinstance(agent.get(k), str) and agent[k].strip()
                for k in ("description", "developer_instructions")
            ):
                raise ValueError(f"Invalid agent: {rel}")
        elif rel.name == "SKILL.md":
            header, sep, body = (
                content.decode().removeprefix("---\n").partition("\n---\n")
            )
            meta = load(header) if sep and content.startswith(b"---\n") else None
            if (
                not isinstance(meta, dict)
                or meta.get("name") != rel.parent.name
                or not isinstance(meta.get("description"), str)
                or not meta["description"].strip()
                or not body.strip()
            ):
                raise ValueError(f"Invalid skill: {rel}")
        elif rel.name == "hooks.json.example" and json.loads(content) != json.loads(
            (TEMPLATE / rel).read_bytes()
        ):
            raise ValueError(f"Unexpected hook example: {rel}")


def check_structure(root, components, record):
    for optional in ("dlt", "dbt"):
        if optional not in components and (root / optional).exists():
            record(
                "STRUCT-02",
                False,
                f"Declare {optional} in project.yml or keep it outside airflow/",
            )
    for rel in files(components):
        if rel.parts[0] != "airflow":
            continue
        name = rel.relative_to("airflow")
        rule = "STRUCT-02" if name.parts[0] in ("dlt", "dbt") else "STRUCT-01"
        path = root / name
        if name.name == ".gitkeep":
            record(
                rule,
                path.parent.is_dir() and any(path.parent.iterdir()),
                "directory " + str(name.parent) + " requires .gitkeep when empty",
            )
        else:
            record(
                rule,
                path.is_file() and bool(path.read_bytes().strip()),
                "nonempty file " + str(name),
            )
    required = (TEMPLATE / "airflow/.airflowignore").read_text().split()
    ignore = root / ".airflowignore"
    patterns = ignore.read_text().splitlines() if ignore.is_file() else []
    record(
        "STRUCT-01",
        set(required) <= set(patterns)
        and not any(line.lstrip().startswith("!") for line in patterns),
        "exclude non-DAG code using glob syntax",
    )
    if "dlt" in components:
        config = tomllib.loads((root / "dlt/.dlt/config.toml").read_text())
        record("STRUCT-02", bool(config), "valid dlt configuration")
    if "dbt" in components:
        config = load((root / "dbt/dbt_project.yml").read_text())
        if (
            not isinstance(config, dict)
            or not config.get("name")
            or not config.get("profile")
        ):
            raise ValueError("dbt project requires name and profile")
        for key, paths in config.items():
            if key.endswith("-paths") and (
                not isinstance(paths, list) or any(not local_path(p) for p in paths)
            ):
                raise ValueError("dbt paths must stay inside the project")
        for name in ("packages.yml", "dependencies.yml"):
            if (root / "dbt" / name).is_file():
                dependencies = load((root / "dbt" / name).read_text())
                for package in dependencies.get("packages", []):
                    if "local" in package and not local_path(package["local"]):
                        raise ValueError("External dbt package")


def local_path(value):
    return (
        isinstance(value, str)
        and bool(value.strip())
        and not PurePosixPath(value).is_absolute()
        and ".." not in PurePosixPath(value).parts
        and not any(c in value for c in ("\\", ":", "{", "~"))
    )


def check_dependencies(root):
    def lines(name):
        text = (root / name).read_text().replace("\\\n", " ")
        for line in text.splitlines():
            line = line.partition("#")[0].strip()
            if line:
                yield line

    pins = {}
    try:
        for line in lines("requirements.lock"):
            match = re.fullmatch(
                r"([a-zA-Z0-9._-]+)==(\S+?)(?:\s+--hash=sha256:[0-9a-f]{64})+", line
            )
            if not match:
                return False
            name = canonicalize_name(match[1])
            if name in pins or name in {"duckdb", "airbyte", "meltano"}:
                return False
            pins[name] = Version(match[2])
        for line in lines("requirements.txt"):
            requirement = Requirement(line)
            version = pins.get(canonicalize_name(requirement.name))
            if (
                requirement.url
                or version is None
                or version not in requirement.specifier
            ):
                return False
    except (InvalidRequirement, InvalidVersion):
        return False
    return True


def check_references(tree, relative, siblings):
    """Conservative source checks for trusted authors, never Python confinement."""
    dynamic = {
        "__import__",
        "import_module",
        "spec_from_file_location",
        "SourceFileLoader",
        "run_path",
    }
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            if node.level > len(relative.parent.parts):
                raise ValueError("Import outside bundle")
            if not node.level and (node.module or "").split(".")[0] in siblings:
                raise ValueError("Repository sibling import")
            if node.module in (
                "importlib",
                "importlib.util",
                "importlib.machinery",
                "builtins",
                "runpy",
            ):
                dynamic.update(
                    alias.asname or alias.name
                    for alias in node.names
                    if alias.name in dynamic
                )
        elif isinstance(node, ast.Import):
            if any(alias.name.split(".")[0] in siblings for alias in node.names):
                raise ValueError("Repository sibling import")
        elif isinstance(node, ast.Call):
            fn = node.func
            if (isinstance(fn, ast.Name) and fn.id in dynamic) or (
                isinstance(fn, ast.Attribute) and fn.attr in dynamic
            ):
                raise ValueError("Dynamic source import requires review")
        elif (
            isinstance(node, ast.Constant)
            and isinstance(node.value, str)
            and ".." in PurePosixPath(node.value.replace("\\", "/")).parts
        ):
            raise ValueError("Parent traversal in source path")
