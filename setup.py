"""Build the developer wheel from the reviewed checkout. No manager credentials."""

import json
import runpy
from pathlib import Path

from setuptools import setup
from setuptools.command.build_py import build_py


class ConsumerBuild(build_py):
    def find_package_modules(self, package, package_dir):
        modules = super().find_package_modules(package, package_dir)
        allowed = {
            "__init__",
            "cli",
            "connections",
            "consumer_standard",
            "evidence",
            "governance",
            "https_egress",
            "observability",
            "project",
            "standard",
        }
        return [module for module in modules if module[1] in allowed]

    def run(self):
        super().run()
        target = Path(self.build_lib) / "airflow_manager"
        schemas = Path("contracts/v1")
        files = [
            schemas / (name + ".schema.json")
            for name in (
                "project",
                "connection",
                "runtime",
                "resource",
                "access",
                "security_exception",
                "deployment-evidence",
                "consumer-observability",
                "consumer-observation",
            )
        ]
        files.extend((schemas / "providers").glob("*.schema.json"))
        files.extend(Path("templates/project").rglob("*"))
        config = runpy.run_path("validation/__init__.py")
        skills = set(config["SHARED_SKILLS"]) | set(config["CONSUMER_SHARED_SKILLS"])
        files.extend(Path(".agents/skills") / name / "SKILL.md" for name in sorted(skills))
        files.extend(Path("templates/consumer-harness") / name for name in config["CONSUMER_HARNESS_FILES"])
        files.extend([Path("runtime/dlt.in"), Path("runtime/dlt.lock")])
        for path in files:
            if path.is_symlink():
                raise ValueError(f"Unexpected symlink {path}")
            if path.is_file() and "__pycache__" not in path.parts:
                (target / path).parent.mkdir(parents=True, exist_ok=True)
                self.copy_file(str(path), str(target / path))
        # Only the list of enabled provider names, never grants or account data.
        policy = Path("policies/resource-authority.json")
        providers = sorted(json.loads(policy.read_text())["providers"])
        (target / policy.parent).mkdir(exist_ok=True)
        (target / policy).write_text(json.dumps({"providers": providers}))


setup(cmdclass={"build_py": ConsumerBuild})
