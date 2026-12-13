"""Review role selection and distribution as data. No model or hook invocation."""

import json
import tomllib
import unittest
from pathlib import Path

from validation import SHARED_SKILLS
from validation.consumer_standard import render
from validation.governance import load

ROOT = Path(__file__).resolve().parents[1]


class HarnessTests(unittest.TestCase):
    def assert_profile(self, settings, role):
        self.assertEqual(settings["name"], role)
        self.assertEqual(settings["sandbox_mode"], "read-only")
        self.assertEqual(
            set(settings),
            {"name", "sandbox_mode", "description", "developer_instructions"},
        )
        self.assertTrue(
            settings["description"].strip()
            and settings["developer_instructions"].strip()
        )

    def test_manager_roles_and_skill_discovery(self):
        roles = {
            "contract-compliance": "consumer-bootstrap",
            "deployment-gitops": "deployment-attestation",
            "security-governance": "security-audit",
            "data-engineering": "dbt-modeling",
            "performance-reliability": "performance-optimization",
            "maintenance-evolution": "issue-management",
        }
        agents = ROOT / ".codex/agents"
        self.assertEqual({p.stem for p in agents.glob("*.toml")}, roles.keys())
        for role, skill in roles.items():
            settings = tomllib.loads((agents / (role + ".toml")).read_text())
            self.assert_profile(settings, role)
            self.assertIn(skill, settings["developer_instructions"])
            self.assertTrue((ROOT / ".agents/skills" / skill / "SKILL.md").is_file())
        for path in (ROOT / ".agents/skills").glob("*/SKILL.md"):
            _, info, body = path.read_text().split("---", 2)
            meta = load(info)
            self.assertEqual(meta["name"], path.parent.name)
            self.assertTrue(meta["description"] and body.strip())

    def assert_distribution(self, files, components):
        roles = {"compliance-reviewer", "pipeline-engineer"}
        shared = set(SHARED_SKILLS)
        for component, role, skill in [
            ("dlt", "ingestion-engineer", "dlt-ingestion"),
            ("dbt", "transformation-engineer", "dbt-modeling"),
        ]:
            if component in components:
                roles.add(role)
            else:
                shared.remove(skill)
        skills = shared | {
            "consumer-compliance",
            "deployment-readiness",
            "resource-requests",
        }
        expected = {Path(".codex/hooks.json.example")}
        expected.update(Path(".codex/agents", role + ".toml") for role in roles)
        expected.update(Path(".agents/skills", skill, "SKILL.md") for skill in skills)
        self.assertEqual(
            {p for p in files if p.parts[0] in (".codex", ".agents")}, expected
        )
        self.assertFalse(
            any(
                ".githooks" in p.parts or p.name in ("hooks.json", ".env")
                for p in files
            )
        )
        hook = Path(".codex/hooks.json.example")
        self.assertEqual(files[hook], (ROOT / "templates/project" / hook).read_bytes())
        for role in roles:
            profile = tomllib.loads(
                files[Path(".codex/agents", role + ".toml")].decode()
            )
            self.assertEqual(profile["name"], role)
            if role == "compliance-reviewer":
                self.assert_profile(profile, role)
            else:
                self.assertEqual(
                    set(profile), {"name", "description", "developer_instructions"}
                )
        for skill in shared:
            path = Path(".agents/skills", skill, "SKILL.md")
            self.assertEqual(files[path], (ROOT / path).read_bytes())

    def test_profiles_and_shared_skills_by_component(self):
        for components in ([], ["dlt"], ["dbt"], ["dlt", "dbt"]):
            files = render("sample", "group/sample", "production", components)
            self.assert_distribution(files, components)

    def test_misplaced_administrative_files_and_modified_scope(self):
        files = render("sample", "group/sample", "development", [])
        profile = Path(".codex/agents/security-governance.toml")
        content = (ROOT / profile).read_bytes()
        for path in [
            profile,
            Path(".codex/hooks.json"),
            Path(".codex/auth.json"),
            Path(".agents/skills/security-audit/SKILL.md"),
            Path(".env"),
        ]:
            with self.subTest(path=path), self.assertRaises(AssertionError):
                self.assert_distribution(files | {path: content}, [])
        hook = Path(".codex/hooks.json.example")
        altered = files[hook].replace(b"airflow-manager validate", b"git push")
        with self.assertRaises(AssertionError):
            self.assert_distribution(files | {hook: altered}, [])
        original = tomllib.loads(content.decode())
        for change in (
            {"sandbox_mode": "workspace-write"},
            {"mcp_servers": {}},
            {"name": "pipeline-engineer"},
        ):
            with self.assertRaises(AssertionError):
                self.assert_profile(original | change, "security-governance")

    def test_exact_hook_examples(self):
        for path, event, command, timeout in [
            (
                ROOT,
                "SessionStart",
                "git --no-optional-locks -c core.fsmonitor=false status --short --branch --untracked-files=no",
                3,
            ),
            (ROOT / "templates/project", "Stop", "airflow-manager validate", 15),
        ]:
            example = json.loads((path / ".codex/hooks.json.example").read_text())
            action = {"type": "command", "command": command, "timeout": timeout}
            # Compare the entire example, including additional matchers or commands.
            self.assertEqual(example, {"hooks": {event: [{"hooks": [action]}]}})
