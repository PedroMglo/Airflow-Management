"""Negative packaging fixtures contain no credentials or private data."""
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

from scripts.check_consumer_wheel import verify_wheel


class ConsumerWheelTests(unittest.TestCase):
    def test_exact_payload_and_no_administrative_extras(self):
        expected = {"airflow_manager/validation/cli.py": b"fixture"}
        with tempfile.TemporaryDirectory() as tmp, patch(
            "scripts.check_consumer_wheel.expected_files", return_value=expected
        ):
            path = Path(tmp) / "fixture.whl"

            def write(extra=None, changed=False):
                with ZipFile(path, "w") as archive:
                    archive.writestr("fixture.dist-info/METADATA", "fixture")
                    archive.writestr("fixture.dist-info/RECORD", "fixture")
                    for name, data in expected.items():
                        archive.writestr(name, b"changed" if changed else data)
                    if extra:
                        archive.writestr(extra, "unexpected")

            write()
            self.assertEqual(verify_wheel(path), 1)
            for extra in ("airflow_manager/scripts/gitops_deploy.py",
                          "airflow_manager/policies/approvals/example.json",
                          "airflow_manager/.codex/agents/security-governance.toml",
                          "fixture.dist-info/extra.json", "../unexpected"):
                write(extra)
                with self.assertRaises(ValueError):
                    verify_wheel(path)
            write(changed=True)
            with self.assertRaisesRegex(ValueError, "content mismatch"):
                verify_wheel(path)
