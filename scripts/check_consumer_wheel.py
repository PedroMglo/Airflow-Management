"""Verify the offline consumer wheel against the reviewed source inventory."""
import argparse
import json
from pathlib import Path, PurePosixPath
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parents[1]
MODULES = {"__init__", "cli", "connections", "consumer_standard", "evidence", "governance", "https_egress", "observability", "project", "standard"}


def expected_files(root):
    # Load only static data from the package's source configuration.
    import runpy
    config = runpy.run_path(str(root / "validation/__init__.py"))
    paths = {Path("validation") / (name + ".py") for name in MODULES}
    schemas = root / "contracts/v1"
    paths.update(Path("contracts/v1") / (name + ".schema.json") for name in
                 ("project", "connection", "runtime", "resource", "access", "security_exception", "deployment-evidence",
                  "consumer-observability", "consumer-observation"))
    paths.update(p.relative_to(root) for p in (schemas / "providers").glob("*.schema.json"))
    paths.update(p.relative_to(root) for p in (root / "templates/project").rglob("*")
                 if p.is_file() and "__pycache__" not in p.parts)
    skills = set(config["SHARED_SKILLS"]) | set(config["CONSUMER_SHARED_SKILLS"])
    paths.update(Path(".agents/skills") / name / "SKILL.md" for name in skills)
    paths.update(Path("templates/consumer-harness") / name for name in config["CONSUMER_HARNESS_FILES"])
    paths.update({Path("runtime/dlt.in"), Path("runtime/dlt.lock")})
    result = {}
    for rel in paths:
        path = root / rel
        if not path.is_file() or path.is_symlink():
            raise ValueError(f"Invalid wheel source: {rel}")
        result["airflow_manager/" + rel.as_posix()] = path.read_bytes()
    providers = sorted(json.loads((root / "policies/resource-authority.json").read_text())["providers"])
    result["airflow_manager/policies/resource-authority.json"] = json.dumps({"providers": providers}).encode()
    return result


def verify_wheel(wheel, root=ROOT):
    expected = expected_files(root)
    with ZipFile(wheel) as archive:
        names = [entry.filename for entry in archive.infolist() if not entry.is_dir()]
        if len(set(names)) != len(names):
            raise ValueError("Duplicate wheel entry")
        if any(PurePosixPath(name).is_absolute() or ".." in PurePosixPath(name).parts or "\\" in name for name in names):
            raise ValueError("Unsafe wheel entry")
        metadata = {name for name in names if name.split("/")[0].endswith(".dist-info")}
        if len({name.split("/")[0] for name in metadata}) != 1:
            raise ValueError("Expected one wheel metadata directory")
        allowed_metadata = {"METADATA", "WHEEL", "entry_points.txt", "top_level.txt", "RECORD"}
        if any(len(name.split("/")) != 2 or name.split("/")[1] not in allowed_metadata for name in metadata):
            raise ValueError("Unexpected wheel metadata")
        if set(names) - metadata != set(expected):
            raise ValueError("Consumer wheel inventory mismatch")
        if any(archive.read(name) != data for name, data in expected.items()):
            raise ValueError("Consumer wheel content mismatch")
    return len(expected)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("wheel", type=Path)
    args = parser.parse_args()
    print(f"Consumer wheel inventory PASS: {verify_wheel(args.wheel)} payload files")
