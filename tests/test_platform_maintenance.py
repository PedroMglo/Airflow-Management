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
            archive = folder / "platform-20261213T130001Z.tar.gpg"
            archive.write_bytes(data)
            (folder / "receipt.json").write_text(
                json.dumps(
                    {
                        "status": "LOCAL_CAPTURE_PASS",
                        "archive": "/old/backup/location/" + archive.name,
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
                patch.object(monitor.shutil, "disk_usage", return_value=SimpleNamespace(total=100*1024**3, free=50*1024**3)),
            ):
                report = root / "summary"
                output = root / "github_output"
                for target, expected in {
                    "dev": "result=health,certificates\n",
                    "prd": "result=health,certificates,backup\n",
                }.items():
                    with (self.subTest(target=target),
                          patch.dict("os.environ", {"AIRFLOW_MANAGEMENT_ENVIRONMENT": target}),
                          patch.object(monitor, "backup_check", return_value="NOT_VERIFIED") as probe):
                        output.write_text("")
                        self.assertFalse(monitor.maintenance(report, output))
                        self.assertEqual(output.read_text(), expected)
                        if target == "dev":
                            probe.assert_not_called()
                        else:
                            probe.assert_called_once_with(state / "environments/prd")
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

    def test_inventory_excludes_moved_protected_and_busy_branches(self):
        names = ["match", "protected", "moved", "busy"]
        refs = [
            {"name": name, "commit": {"sha": "abc"}, "protected": name == "protected"}
            for name in names
        ]
        pulls = [
            {
                "head": {
                    "repo": {"full_name": "owner/manager"},
                    "ref": name,
                    "sha": "old" if name == "moved" else "abc",
                },
                "number": i,
                "merged_at": "date",
                "base": {"ref": "main"},
                "state": "closed",
            }
            for i, name in enumerate(names, 1)
        ]
        pulls.append(
            pulls[-1]
            | {"state": "open", "number": 5, "updated_at": "2020-01-01T00:00:00Z"}
        )
        issues = [
            {
                "number": 6,
                "user": {"login": "github-actions[bot]"},
                "body": monitor.MARKER + "broken private",
            }
        ]
        with (
            tempfile.TemporaryDirectory() as temp,
            patch.object(monitor, "pages", side_effect=[refs, pulls, issues]),
            patch.object(
                monitor,
                "authority",
                return_value={"repository": "owner/manager", "administrators": []},
            ),
        ):
            path = Path(temp) / "summary"
            self.assertFalse(monitor.repository_review(path))
            text = path.read_text()
            for n in (1, 5, 6):
                self.assertIn(f"#{n}", text)
            for value in ("#2", "#3", "#4", "private"):
                self.assertNotIn(value, text)

    def test_maintenance_incident_requires_fixed_codes_and_has_no_smtp(self):
        open_issues = []

        def pages(path):
            if "/labels" in path:
                return [{"name": monitor.LABEL}]
            return open_issues

        def gh(method, path, body):
            if method == "POST" and path.endswith("/issues"):
                issue = body | {
                    "number": 42,
                    "user": {"login": "github-actions[bot]"},
                    "labels": [{"name": monitor.LABEL}],
                }
                open_issues.append(issue)
                return issue
            if method == "PATCH":
                self.assertEqual(body["state"], "closed")
                open_issues.clear()

        with (
            patch.object(monitor, "pages", side_effect=pages),
            patch.object(monitor, "gh", side_effect=gh) as write,
            patch.object(monitor, "native_send") as send,
        ):
            for value in ("", "PASS,backup", "unknown", "health\nsecret"):
                with self.assertRaises(ValueError):
                    monitor.maintenance_incident(value)
            write.assert_not_called()
            for _ in range(2):
                self.assertEqual(
                    monitor.maintenance_incident("certificates,backup")["issue"], 42
                )
            self.assertEqual(write.call_count, 1)
            self.assertTrue(monitor.maintenance_incident("PASS")["incident_closed"])
            send.assert_not_called()

    @patch("platform_observability.shutil.disk_usage")
    def test_storage_capacity_threshold_is_actionable(self, usage):
        for total, free, status in [(100, 50, "WARNING"), (100*1024**3, 10*1024**3, "PASS"),
                                    (100*1024**3, 9*1024**3, "WARNING"), (0, 0, "NOT_VERIFIED")]:
            usage.return_value = SimpleNamespace(total=total, free=free)
            self.assertEqual(monitor.storage_check(Path(".")), status)
