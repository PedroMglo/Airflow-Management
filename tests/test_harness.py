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
            self.assertEqual(settings["name"], role)
            self.assertEqual(settings["sandbox_mode"], "read-only")
            self.assertIn(skill, settings["developer_instructions"])
            self.assertTrue((ROOT / ".agents/skills" / skill / "SKILL.md").is_file())
        for path in (ROOT / ".agents/skills").glob("*/SKILL.md"):
            _, info, body = path.read_text().split("---", 2)
            meta = load(info)
            self.assertEqual(meta["name"], path.parent.name)
            self.assertTrue(meta["description"] and body.strip())

    def test_only_shared_skills_and_no_active_hooks(self):
        files = render("sample", "group/sample", "production", ["dlt", "dbt"])
        delivered = {p.parent.name for p in files if p.name == "SKILL.md"}
        manager = {p.parent.name for p in (ROOT / ".agents/skills").glob("*/SKILL.md")}
        self.assertEqual(delivered & manager, set(SHARED_SKILLS))
        self.assertFalse(
            any(
                (ROOT / p).exists()
                for p in files
                if p.suffix == ".toml" and p.parts[0] == ".codex"
            )
        )
        self.assertFalse(
            any(p.name == "hooks.json" or ".githooks" in p.parts for p in files)
        )
        for path, event, command in [
            (
                ROOT,
                "SessionStart",
                "git --no-optional-locks -c core.fsmonitor=false status --short --branch --untracked-files=no",
            ),
            (ROOT / "templates/project", "Stop", "airflow-manager validate"),
        ]:
            example = json.loads((path / ".codex/hooks.json.example").read_text())
            self.assertEqual(list(example["hooks"]), [event])
            actions = example["hooks"][event][0]["hooks"]
            self.assertEqual(len(actions), 1)
            self.assertEqual(actions[0]["command"], command)
            self.assertLessEqual(actions[0]["timeout"], 15)
