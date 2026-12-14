"""Synthetic worktrees and local Git objects, independent of production."""

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import yaml
from jsonschema import Draft202012Validator

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from reconcile_workflow import bundle_tree, verify_snapshot

from validation.consumer_standard import WORKFLOW, propose, render, verify
from validation.governance import discover
from validation.standard import TEMPLATE


class StandardTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / "repo"
        self.bundle = self.root / "airflow"
        self.defaults = render("lake-one", "team/lake-one", "development", [])

    def test_matrix_and_independent_directories(self):
        for i, components in enumerate([[], ["dbt"], ["dlt"], ["dbt", "dlt"]]):
            name = "synthetic-" + str(i)
            defaults = render(
                name,
                "group/" + name,
                "production" if i % 2 else "development",
                components,
            )
            repo = self.root / name
            propose(repo, defaults, apply=True)
            (repo / "unrelated").mkdir()
            (repo / "unrelated/invalid.py").write_text("invalid syntax!")
            verify(repo)
            self.assertEqual(discover(repo, name), [])
            self.assertEqual(propose(repo, defaults), [])
            for optional in ["dlt", "dbt"]:
                self.assertEqual(
                    (repo / "airflow" / optional).exists(), optional in components
                )

    def test_no_workflow_trust_and_controlled_migration(self):
        self.assertTrue(propose(self.root, self.defaults))
        self.assertFalse(self.root.exists())
        propose(self.root, self.defaults, apply=True)
        docs = self.bundle / "docs/runbook.md"
        docs.write_text("Project-specific notes")
        workflow = self.root / WORKFLOW
        workflow.write_bytes(b"old")
        with self.assertRaises(ValueError):
            verify(self.root)
        with self.assertRaises(ValueError):
            propose(self.root, self.defaults, previous=b"other", apply=True)
        self.assertEqual(
            propose(self.root, self.defaults, previous=b"old", apply=True),
            [str(WORKFLOW)],
        )
        self.assertEqual(docs.read_text(), "Project-specific notes")
        workflow.unlink()
        with self.assertRaises(OSError):
            verify(self.root)
        propose(self.root, self.defaults, apply=True)
        (self.bundle / "scripts/app.py").write_text("import os")
        (self.bundle / "scripts/.gitkeep").unlink()
        self.assertEqual(propose(self.root, self.defaults), [])

    def test_external_references_rejected(self):
        propose(self.root, self.defaults, apply=True)
        (self.root / "other").mkdir()
        path = self.bundle / "scripts/source.py"
        for code in [
            "from other import data",
            "import other.lib",
            "from ..other import config",
            "import importlib as lib; lib.import_module(name)",
            "from importlib import import_module as resolve; resolve(name)",
            'open("../../other/data")',
            "__import__(name)",
        ]:
            with self.subTest(code=code):
                path.write_text(code)
                with self.assertRaises(ValueError):
                    verify(self.root)
        path.unlink()
        path.symlink_to(self.root / "README.md")
        with self.assertRaises(ValueError):
            verify(self.root)
        with self.assertRaises(ValueError):
            propose(self.root, self.defaults, apply=True)

    def test_one_hash_does_not_cover_a_lock(self):
        propose(self.root, self.defaults, apply=True)
        lock = self.bundle / "requirements.lock"
        text = "sample==1 --hash=sha256:" + "1" * 64 + "\n"
        (self.bundle / "requirements.txt").write_text("sample>=1")
        lock.write_text(text)
        verify(self.root)
        for suffix in [
            "file:../path",
            "-r other.txt",
            "other==1",
            "sample==2",
            "other==2 --hash=sha256:abcd",
        ]:
            lock.write_text(text + suffix)
            with self.assertRaises(ValueError):
                verify(self.root)
        lock.write_text(text)
        for spec in ["sample==2", "sample @ file:///tmp/dependency", "absent"]:
            (self.bundle / "requirements.txt").write_text(spec)
            with self.assertRaises(ValueError):
                verify(self.root)

    def test_component_configuration(self):
        defaults = render("sample", "team/sample", "development", ["dbt", "dlt"])
        propose(self.root, defaults, apply=True)
        for path, content in [
            (
                "dbt/dbt_project.yml",
                "name: example\nprofile: test\nmodel-paths: [../external]",
            ),
            ("dbt/packages.yml", "packages: [{local: /tmp/external}]"),
            ("dlt/.dlt/config.toml", "[invalid"),
            ("docs/runbook.md", " "),
            (".airflowignore", "# dlt/** dbt/** scripts/** tests/**"),
        ]:
            target = self.bundle / path
            target.write_text(content)
            with self.assertRaises(ValueError):
                verify(self.root)
            target.unlink()
            if Path("airflow") / path in defaults:
                target.write_bytes(defaults[Path("airflow") / path])

    def test_all_examples_match_fixed_schema_fields(self):
        for schema in (ROOT / "contracts/v1").rglob("*.schema.json"):
            Draft202012Validator.check_schema(json.loads(schema.read_text()))
        for path in [
            *(TEMPLATE / "contract-examples").glob("*.example"),
            ROOT / "templates/manager/security_exception.yml.example",
        ]:
            example = yaml.safe_load(path.read_text())
            schema = json.loads(
                (
                    ROOT / "contracts/v1" / (path.name.split(".")[0] + ".schema.json")
                ).read_text()
            )
            self.assertEqual(set(example), set(schema["required"]))
            for name, section in example.items():
                if isinstance(section, dict):
                    self.assertEqual(
                        set(section), set(schema["properties"][name]["required"])
                    )

    def test_immutable_git_tree_including_gitlinks_and_cache_mutations(self):
        propose(self.root, self.defaults, apply=True)

        def git(*args):
            return subprocess.check_output(
                ["git", "-C", str(self.root), *args], text=True
            ).strip()

        git("init", "-q")
        git("add", ".")
        tree = git("write-tree")
        blobs = bundle_tree(self.root, tree)
        verify_snapshot(self.root, blobs)
        (self.bundle / "README.md").write_text("changed")
        with self.assertRaises(ValueError):
            verify_snapshot(self.root, blobs)
        for mode in ("120000", "160000"):
            git(
                "update-index",
                "--add",
                "--cacheinfo",
                mode + "," + blobs["airflow/README.md"] + ",airflow/external",
            )
            with self.assertRaises(ValueError):
                bundle_tree(self.root, git("write-tree"))
