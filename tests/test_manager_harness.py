"""Validate manager-only, read-only profiles without invoking models or hooks."""
import json
import tomllib
import unittest
from pathlib import Path

from validation.consumer_standard import render
from validation.governance import load

ROOT = Path(__file__).resolve().parents[1]


class ManagerHarnessTests(unittest.TestCase):
    def test_manager_roles_and_skill_discovery(self):
        roles = {
            "contract-compliance": "consumer-bootstrap",
            "deployment-gitops": "deployment-attestation",
            "security-governance": "security-audit",
            "data-engineering": "dbt-modeling",
            "performance-reliability": "performance-optimization",
            "maintenance-evolution": "issue-management",
        }
        profiles = ROOT / ".codex/agents"
        self.assertEqual({p.stem for p in profiles.glob("*.toml")}, roles.keys())
        for role, skill in roles.items():
            settings = tomllib.loads((profiles / (role + ".toml")).read_text())
            self.assertEqual(set(settings), {"name", "sandbox_mode", "description", "developer_instructions"})
            self.assertEqual(settings["name"], role)
            self.assertEqual(settings["sandbox_mode"], "read-only")
            self.assertTrue(settings["description"].strip())
            self.assertIn(skill, settings["developer_instructions"])
            self.assertTrue((ROOT / ".agents/skills" / skill / "SKILL.md").is_file())
        skills = list((ROOT / ".agents/skills").glob("*/SKILL.md"))
        self.assertEqual(len(skills), 15)
        for path in skills:
            _, header, body = path.read_text().split("---", 2)
            meta = load(header)
            self.assertEqual(meta["name"], path.parent.name)
            self.assertTrue(meta["description"] and body.strip())

    def test_no_manager_harness_distributed_to_consumers(self):
        for components in ([], ["dlt"], ["dbt"], ["dlt", "dbt"]):
            files = render("sample", "group/sample", "development", components)
            self.assertFalse(any(p.parts[0] in (".codex", ".agents") for p in files))
            self.assertFalse(any(p.name in ("hooks.json", ".env") for p in files))

    def test_hook_example_is_inactive_and_bounded(self):
        self.assertFalse((ROOT / ".codex/hooks.json").exists())
        example = json.loads((ROOT / ".codex/hooks.json.example").read_text())
        self.assertEqual(example, {"hooks": {"SessionStart": [{"hooks": [{
            "type": "command",
            "command": "git --no-optional-locks -c core.fsmonitor=false status --short --branch --untracked-files=no",
            "timeout": 3,
        }]}]}})
