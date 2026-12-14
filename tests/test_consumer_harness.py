"""Optional developer harness is never an administrative or deployment grant."""
import json
import tempfile
import tomllib
import unittest
from pathlib import Path

from validation.consumer_standard import HARNESS_MARKER, propose, render, verify
from validation.standard import consumer_harness, repository_files


class ConsumerHarnessTests(unittest.TestCase):
    def defaults(self, components=(), *, harness=True):
        return render("sample", "group/sample", "development", list(components),
                      include_harness=harness)

    def test_exact_consumer_distribution_by_component(self):
        for components in ([], ["dlt"], ["dbt"], ["dlt", "dbt"]):
            with self.subTest(components=components):
                assets = consumer_harness(components)
                roles = {"compliance-reviewer", "pipeline-engineer"}
                skills = {"consumer-compliance", "deployment-readiness", "resource-requests",
                          "airflow-pipelines", "change-verification", "lineage"}
                if "dlt" in components:
                    roles.add("ingestion-engineer")
                    skills.add("dlt-ingestion")
                if "dbt" in components:
                    roles.add("transformation-engineer")
                    skills.add("dbt-modeling")
                expected = {HARNESS_MARKER, Path(".codex/hooks.json.example")}
                expected.update(Path(".codex/agents") / (name + ".toml") for name in roles)
                expected.update(Path(".agents/skills") / name / "SKILL.md" for name in skills)
                self.assertEqual(set(assets), expected)
                self.assertEqual(json.loads(assets[HARNESS_MARKER]), {"schema": 1, "profile": "consumer"})
                self.assertEqual(set(assets) & set(repository_files(components)), set())
                self.assertEqual(set(self.defaults(components)) - set(self.defaults(components, harness=False)), expected)
                for role in roles:
                    settings = tomllib.loads(assets[Path(".codex/agents") / (role + ".toml")].decode())
                    self.assertEqual(settings["name"], role)
                    self.assertFalse(set(settings) - {"name", "description", "developer_instructions", "sandbox_mode"})
                reviewer = tomllib.loads(assets[Path(".codex/agents/compliance-reviewer.toml")].decode())
                self.assertEqual(reviewer["sandbox_mode"], "read-only")
                hook = json.loads(assets[Path(".codex/hooks.json.example")])
                self.assertEqual(hook, {"hooks": {"Stop": [{"hooks": [{"type": "command",
                    "command": "airflow-manager validate >&2 && printf '{}'", "timeout": 15}]}]}})

    def test_opt_in_preserves_existing_and_never_activates_hooks(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            old = self.defaults(["dbt"], harness=False)
            propose(root, old, apply=True)
            active = root / ".codex/hooks.json"
            active.parent.mkdir()
            active.write_text("custom hooks")
            custom = root / "README.md"
            custom.write_text("local instructions")
            new = self.defaults(["dbt"])
            planned = propose(root, new, update=True)
            self.assertFalse((root / HARNESS_MARKER).exists())
            self.assertEqual(set(planned), {str(p) for p in consumer_harness(["dbt"])})
            self.assertEqual(propose(root, new, apply=True, update=True), planned)
            self.assertFalse(verify(root))
            self.assertEqual(propose(root, new, apply=True, update=True), [])
            self.assertEqual(active.read_text(), "custom hooks")
            self.assertEqual(custom.read_text(), "local instructions")

    def test_conflict_fails_before_writes_and_modified_harness_is_not_validated(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            defaults = self.defaults()
            propose(root, defaults, apply=True)
            managed = root / ".codex/agents/compliance-reviewer.toml"
            managed.write_text('name = "modified"\n')
            missing = root / ".agents/skills/consumer-compliance/SKILL.md"
            missing.unlink()
            with self.assertRaisesRegex(ValueError, "harness"):
                propose(root, defaults, apply=True, update=True)
            self.assertFalse(missing.exists())
            self.assertEqual(managed.read_text(), 'name = "modified"\n')
            with self.assertRaises(ValueError):
                verify(root)

    def test_update_replaces_only_the_previous_stop_example(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            defaults = self.defaults()
            rel = Path(".codex/hooks.json.example")
            active = root / ".codex/hooks.json"
            old = defaults[rel].replace(b"validate >&2 && printf '{}'", b"validate")
            propose(root, defaults | {rel: old}, apply=True)
            active.write_bytes(old)
            self.assertFalse(verify(root))
            self.assertEqual(propose(root, defaults, update=True), [str(rel)])
            self.assertEqual(propose(root, defaults, apply=True, update=True), [str(rel)])
            self.assertEqual((root / rel).read_bytes(), defaults[rel])
            self.assertEqual(active.read_bytes(), old)

            (root / rel).write_bytes(old + b"\n")
            with self.assertRaisesRegex(ValueError, "harness"):
                propose(root, defaults, apply=True, update=True)
            self.assertEqual((root / rel).read_bytes(), old + b"\n")

    def test_legacy_consumer_validates_without_harness_and_optional_marker(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            propose(root, self.defaults(harness=False), apply=True)
            self.assertFalse(verify(root))
            self.assertFalse((root / HARNESS_MARKER).exists())
