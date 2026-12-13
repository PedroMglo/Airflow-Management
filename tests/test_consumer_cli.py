"""Offline developer CLI. Real Git fixtures without remote access or Git writes by the CLI."""

import contextlib
import io
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from validation import __version__, cli
from validation.consumer_standard import (
    WORKFLOW,
    read_manifest,
    render,
    verify,
    write_file,
)
from validation.project import check_project


class DeveloperTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / "sample-work"
        self.root.mkdir()

    def invoke(self, *args, status=0, cwd=None):
        output = io.StringIO()
        with contextlib.chdir(cwd or self.root), contextlib.redirect_stdout(output):
            self.assertEqual(cli.main([*args, "--json"]), status, output.getvalue())
        return json.loads(output.getvalue())

    def git(self, *args):
        return subprocess.check_output(
            ["git", "-C", str(self.root), *args], text=True
        ).strip()

    def snapshot(self):
        return {
            p.relative_to(self.root): p.read_bytes()
            for p in self.root.rglob("*")
            if ".git" not in p.parts and p.is_file()
        }

    def test_offline_never_authorized(self):
        self.invoke("init", "--dry-run")
        self.assertFalse(list(self.root.iterdir()))
        self.assertEqual(self.invoke("init")["onboarding"], "PENDING")
        before = self.snapshot()
        self.assertIsNone(read_manifest(self.root)["ownership"]["repository"])
        self.assertEqual(self.invoke("validate")["local"], "SCAFFOLD_ONLY")
        self.assertEqual(self.invoke("init")["paths"], {})
        self.assertEqual(self.invoke("update", "--dry-run")["paths"], {})
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(check_project(self.root)[0]["status"], "FAIL")
        with self.assertRaises(ValueError):
            verify(self.root)

    def test_git_inference_and_parity(self):
        for name, branch, environment, url, components in [
            (
                "coral",
                "air-dev",
                "development",
                "git@github.com:team/coral.git",
                ["airflow"],
            ),
            (
                "meteor",
                "main",
                "production",
                "https://github.com/group/meteor",
                ["airflow", "dlt", "dbt"],
            ),
        ]:
            with self.subTest(name=name):
                self.root = self.root / name
                (self.root / "independent").mkdir(parents=True)
                self.git("init", "-q", "-b", branch)
                self.git("remote", "add", "origin", url)
                self.invoke(
                    "init",
                    "--components",
                    ",".join(components),
                    cwd=self.root / "independent",
                )
                repo = "team/coral" if name == "coral" else "group/meteor"
                self.assertEqual(
                    self.snapshot(), render(name, repo, environment, components)
                )
                self.assertEqual(self.git("symbolic-ref", "--short", "HEAD"), branch)
                self.assertEqual(self.git("ls-files"), "")
                self.assertEqual(self.invoke("validate")["remote"], "NOT_RUN")
                self.assertFalse((self.root / ".codex/hooks.json").exists())
                for component, role in [
                    ("dlt", "ingestion-engineer"),
                    ("dbt", "transformation-engineer"),
                ]:
                    self.assertEqual(
                        (self.root / ".codex/agents" / (role + ".toml")).exists(),
                        component in components,
                    )
                self.root = self.root.parent

    def test_preservation_and_conflict(self):
        for path in [
            "README.md",
            "AGENTS.md",
            ".gitignore",
            ".codex/hooks.json",
            ".github/CODEOWNERS",
            "src/job.py",
        ]:
            f = self.root / path
            f.parent.mkdir(exist_ok=True)
            f.write_bytes(b"custom")
        original = self.snapshot()
        self.invoke("init")
        for path, data in original.items():
            self.assertEqual((self.root / path).read_bytes(), data)
        workflow = self.root / WORKFLOW
        old = workflow.read_bytes().split(b"\n", 1)[1]
        workflow.write_bytes(old)
        self.assertEqual(
            self.invoke("update", "--dry-run")["paths"][str(WORKFLOW)], "update"
        )
        self.assertEqual(workflow.read_bytes(), old)
        self.invoke("update")
        self.assertIn(__version__, workflow.read_text())
        workflow.write_bytes(b"custom")
        (self.root / "airflow/docs/runbook.md").unlink()
        before = self.snapshot()
        self.assertEqual(
            self.invoke("update", status=1)["paths"][str(WORKFLOW)], "conflict"
        )
        self.assertEqual(self.snapshot(), before)

    def test_rollback_on_write_or_validation_error(self):
        count = 0

        def fail(*args):
            nonlocal count
            count += 1
            if count == 5:
                raise OSError("disk full")
            return write_file(*args)

        with patch("validation.consumer_standard.write_file", side_effect=fail):
            self.invoke("init", status=1)
        self.assertFalse(list(self.root.iterdir()))
        self.invoke("init", "--description", "short", status=1)
        self.assertFalse(list(self.root.iterdir()))

    def test_submodule_and_symlink(self):
        self.git("init", "-q")
        self.git(
            "update-index",
            "--add",
            "--cacheinfo",
            "160000," + "a" * 40 + ",airflow/dbt",
        )
        self.invoke("init", status=1)
        self.assertFalse(self.snapshot())
        self.git("update-index", "--force-remove", "airflow/dbt")
        (self.root / ".codex").symlink_to(self.root.parent)
        self.invoke("init", status=1)
        self.assertFalse((self.root.parent / "agents").exists())

    def test_invalid_harness_and_bad_bundle(self):
        self.invoke("init", "--components", "dbt", status=1)
        self.invoke("init", "--components", "airflow,dbt")
        for path in [
            ".codex/agents/pipeline-engineer.toml",
            ".codex/hooks.json.example",
            ".agents/skills/dbt-modeling/SKILL.md",
            "airflow/project.yml",
        ]:
            p = self.root / path
            old = p.read_bytes()
            p.write_text("invalid")
            self.invoke("validate", status=1)
            p.write_bytes(old)
        (self.root / "airflow/scripts/bad.py").write_text(
            "importlib.import_module('other')"
        )
        self.invoke("validate", status=1)
