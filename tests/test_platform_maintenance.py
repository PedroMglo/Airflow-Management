"""Read-only probes and incident pagination on synthetic inputs."""

import hashlib
import json
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import platform_observability as monitor


class MaintenanceTests(unittest.TestCase):
    @patch("platform_observability.subprocess.run")
    def test_batch_matches_names_and_preserves_partial_failure(self, run):
        run.return_value = SimpleNamespace(
            returncode=1, stdout="\n/b true healthy\n\n/a false healthy\n"
        )
        self.assertEqual(
            monitor.container_faults(["a", "b", "c"]), ["a: stopped", "c: unavailable"]
        )
        run.assert_called_once()
        run.return_value = SimpleNamespace(returncode=1, stdout="/b true healthy\n")
        self.assertTrue(monitor.container_faults(["b"]))

    def test_skip_forged_marker_and_find_existing_incident_after_page_one(self):
        marker = "<!-- airflow-platform-alert:health -->"
        unrelated = {"body": marker, "number": 1, "user": {"login": "outsider"}}
        trusted = {
            "body": marker,
            "number": 22,
            "user": {"login": "github-actions[bot]"},
            "labels": [],
        }
        with (
            patch(
                "resource_requests.gh", side_effect=[[unrelated] * 100, [trusted]]
            ) as read,
            patch.object(monitor, "gh") as write,
            patch.object(monitor, "native_send"),
        ):
            self.assertEqual(
                monitor.reconcile_incident("health", ["unavailable"])["issue"], 22
            )
            self.assertEqual(read.call_count, 2)
            write.assert_not_called()

    def test_report_does_not_expose_values_or_send_incidents(self):
        with tempfile.TemporaryDirectory() as path:
            root = Path(path)
            state = root / ".local"
            folder = state / "backups/platform-20261213T130000Z"
            folder.mkdir(parents=True)
            data = b"private fixture payload"
            archive = folder / (folder.name + ".tar.gpg")
            archive.write_bytes(data)
            (folder / "receipt.json").write_text(
                json.dumps(
                    {
                        "status": "LOCAL_CAPTURE_PASS",
                        "archive_sha256": hashlib.sha256(data).hexdigest(),
                    }
                )
            )
            self.assertEqual(monitor.backup_check(state), "PASS")
            archive.write_bytes(b"truncated")
            self.assertEqual(monitor.backup_check(state), "FAIL")
            with (
                patch.object(monitor, "ROOT", root),
                patch.object(monitor, "faults", return_value=["private fixture"]),
                patch.object(monitor, "gh") as gh,
                patch.object(monitor, "native_send") as send,
            ):
                report = root / "summary"
                self.assertFalse(monitor.maintenance(report))
                self.assertIn("NOT_VERIFIED", report.read_text())
                self.assertNotIn("private", report.read_text())
                gh.assert_not_called()
                send.assert_not_called()

    @patch("platform_observability.subprocess.run")
    def test_certificate_expiry_warning_and_block(self, run):
        with tempfile.TemporaryDirectory() as folder:
            state = Path(folder)
            (state / "secrets").mkdir()
            (state / "secrets/fixture.crt").touch()
            for codes, status in [([1], "FAIL"), ([0, 1], "WARNING"), ([0, 0], "PASS")]:
                run.side_effect = [SimpleNamespace(returncode=code) for code in codes]
                self.assertEqual(monitor.certificates(state), status)
