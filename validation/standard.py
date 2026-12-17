"""The tracked consumer template defines the minimum tree for each component."""

import ast
import hashlib
import json
import re
import tomllib
from pathlib import Path, PurePosixPath

from packaging.requirements import InvalidRequirement, Requirement
from packaging.utils import canonicalize_name
from packaging.version import InvalidVersion, Version

from . import CONSUMER_HARNESS_FILES, CONSUMER_SHARED_SKILLS, SHARED_SKILLS
from .governance import load

TEMPLATE = Path(__file__).resolve().parents[1] / "templates/project"

# Exact stock workflow published through 9b659f3 (standard 1.1.0). Retain
# compatibility for existing consumers while updates propose the current file.
# No consumer-supplied digest can add a workflow to this reviewed allowlist.
PREVIOUS_WORKFLOW_SHA256 = "4fae15d7240c8cb9b3f18283ba17e261f6acd0bcbd49c73b61d9d4874c78d72e"


def previous_workflow(content):
    return hashlib.sha256(content).hexdigest() == PREVIOUS_WORKFLOW_SHA256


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


def consumer_harness(components):
    """Exact allowlist, separate from the mandatory deployment standard."""
    root = TEMPLATE.parent / "consumer-harness"
    result = {}
    assets = [(Path(name), root / name) for name in CONSUMER_HARNESS_FILES]
    assets.extend((Path(".agents/skills") / name / "SKILL.md",
                   TEMPLATE.parents[1] / ".agents/skills" / name / "SKILL.md")
                  for name in CONSUMER_SHARED_SKILLS)
    for rel, source in assets:
        specialist = rel.parent.name if rel.name == "SKILL.md" else rel.stem
        component = SPECIALISTS.get(specialist)
        if component and component not in components:
            continue
        if not source.is_file() or source.is_symlink():
            raise ValueError(f"Missing or linked consumer harness asset: {rel}")
        result[rel] = source.read_bytes()
    return result


def repository_files(components):
    return [
        p
        for p in files(components)
        if p.parts[0] not in ("airflow", "contract-examples")
    ]


def check_repository(read, components):
    """Read only manager-required blobs, never execute a consumer workflow."""
    for rel in repository_files(components):
        original = read(rel)
        content = original.strip()
        if not content:
            raise ValueError(f"Empty required file: {rel}")
        if (
            rel.parts[0] == ".github"
            and content != (TEMPLATE / rel).read_bytes().strip()
            and not (rel == Path(".github/workflows/airflow.yml") and previous_workflow(original))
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


def repository_siblings(names, request_entries=()):
    """Keep Python siblings while recognizing PostgreSQL's data-only request tree."""
    declarations = tuple(request_entries)
    requests_are_data = declarations and all(
        regular and re.fullmatch(r"requests/(?:(?:dev|prd)/)?[a-z][a-z0-9_-]*/[a-zA-Z0-9_.-]+\.json", path)
        for path, regular in declarations
    )
    return {
        Path(name).stem for name in names
        if name and name != "airflow" and (name != "requests" or not requests_are_data)
    }


def git_repository_siblings(read_git, revision):
    roots = read_git(["ls-tree", "--name-only", "-z", revision]).split("\0")
    entries = []
    if "requests" in roots:
        tree = read_git(["ls-tree", "-r", "-z", revision, "--", "requests"])
        for entry in tree.split("\0"):
            if entry:
                mode, path = entry.split("\t", 1)
                entries.append((path, mode.startswith("100644 blob ")))
    return repository_siblings(roots, entries)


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
    _check_path_references(tree, relative)


def _check_path_references(tree, relative):
    """Check path operands, not arbitrary strings or lexical security fixtures.

    This is a conservative compliance check, not Python confinement. Runtime
    mounts, identities and author trust remain separate platform controls.
    """
    parents = {child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)}
    scopes = (ast.Module, ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef)
    aliases = {}
    definitions = {}

    def scope(node):
        while not isinstance(node, scopes):
            node = parents[node]
        return node

    def assigned(node):
        owner = scope(node)
        while True:
            if (owner, node.id) in definitions:
                return definitions[owner, node.id]
            if owner is tree:
                return []
            owner = scope(parents[owner])

    def qualified(node, seen=frozenset()):
        if node is None or node in seen:
            return ""
        seen = seen | {node}
        if isinstance(node, ast.Name):
            values = {qualified(value, seen) for value in assigned(node)}
            if len(values) == 1:
                return values.pop()
            return aliases.get(node.id, node.id)
        if isinstance(node, ast.Attribute):
            return qualified(node.value, seen) + "." + node.attr
        return ""

    def is_path(node, seen=frozenset()):
        if node is None or node in seen:
            return False
        seen = seen | {node}
        if isinstance(node, ast.Name):
            return any(is_path(value, seen) for value in assigned(node))
        if isinstance(node, ast.Call):
            return qualified(node.func) in {
                "pathlib.Path", "pathlib.PosixPath", "pathlib.WindowsPath"
            } or (isinstance(node.func, ast.Attribute) and is_path(node.func.value, seen))
        return False

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for name in node.names:
                aliases[name.asname or name.name.split(".")[0]] = name.name if name.asname else name.name.split(".")[0]
        elif isinstance(node, ast.ImportFrom) and not node.level:
            for name in node.names:
                aliases[name.asname or name.name] = (node.module or "") + "." + name.name
        elif isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            for target in targets:
                if isinstance(target, ast.Name):
                    definitions.setdefault((scope(node), target.id), []).append(node.value)
        elif isinstance(node, ast.arg):
            # A parameter shadows an outer constant with the same spelling.
            definitions.setdefault((scope(node), node.arg), []).append(None)

    def literals(node, seen=frozenset()):
        if node is None or node in seen:
            return
        seen = seen | {node}
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            yield node.value
        elif isinstance(node, ast.Name):
            for value in assigned(node):
                yield from literals(value, seen)
        elif isinstance(node, (ast.BinOp, ast.JoinedStr, ast.FormattedValue, ast.List, ast.Tuple, ast.Set)):
            for child in ast.iter_child_nodes(node):
                yield from literals(child, seen)
        elif isinstance(node, ast.Call):
            # Follow path-building expressions only when used by a filesystem
            # consumer. Plain PurePath comparisons/negative fixtures are data.
            if isinstance(node.func, ast.Attribute):
                yield from literals(node.func.value, seen)
            for value in [*node.args, *(k.value for k in node.keywords)]:
                yield from literals(value, seen)

    def check(values, node):
        if any(".." in PurePosixPath(value.replace("\\", "/")).parts
               for value in values):
            raise ValueError(f"Parent traversal in source path at {relative}:{node.lineno}")

    single = {"open", "builtins.open", "io.open", "os.open", "os.chdir", "os.listdir",
              "os.scandir", "os.walk", "os.stat", "os.lstat", "os.readlink", "os.mkdir",
              "os.makedirs", "os.remove", "os.unlink", "os.rmdir", "os.chmod",
              "os.path.exists", "os.path.isfile", "os.path.isdir", "os.path.getsize",
              "glob.glob", "glob.iglob", "shutil.rmtree", "pathlib.Path",
              "pathlib.PosixPath", "pathlib.WindowsPath"}
    double = {"os.rename", "os.replace", "os.link", "os.symlink", "shutil.copy",
              "shutil.copy2", "shutil.copyfile", "shutil.copytree", "shutil.move"}
    methods = {"open", "read_text", "read_bytes", "write_text", "write_bytes",
               "iterdir", "stat", "lstat", "unlink", "mkdir", "rmdir", "rename",
               "replace", "glob", "rglob", "joinpath"}
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            name = qualified(node.func)
            count = 2 if name in double else 1
            if name in single | double or name in {"sys.path.append", "sys.path.extend", "sys.path.insert"}:
                offset = 1 if name == "sys.path.insert" else 0
                values = node.args[offset:offset + count]
                values += [k.value for k in node.keywords if k.arg in {"file", "path", "src", "dst", "filename"}]
                for value in values:
                    check(literals(value), node)
            elif isinstance(node.func, ast.Attribute) and node.func.attr in methods:
                check(literals(node.func.value), node)
                # Explicit pathlib receivers also consume rename/glob targets.
                receiver = node.func.value
                if (is_path(receiver)
                        and node.func.attr in {"rename", "replace", "glob", "rglob", "joinpath"}):
                    for value in node.args:
                        check(literals(value), node)
        elif isinstance(node, (ast.Assign, ast.AnnAssign, ast.AugAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            for target in targets:
                if isinstance(target, ast.Subscript):
                    target = target.value
                if qualified(target) == "sys.path":
                    check(literals(node.value), node)
