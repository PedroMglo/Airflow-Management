import sys
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import platform_observability


class PlatformIncidentTests(unittest.TestCase):
    def test_native_issue_deduplicates_delivery_and_closes_on_recovery(self):
        issues = []
        comments = []

        def gh(method, path, value=None):
            if method == "GET" and "/issues?" in path:
                return issues
            if method == "GET" and "/labels?" in path:
                return [{"name": v} for v in ["platform:incident", "alert:pending"]]
            if method == "POST" and path.endswith("/issues"):
                issue = {
                    "number": 99,
                    "user": {"login": "github-actions[bot]"},
                    "html_url": "https://example.test/99",
                    "body": value["body"],
                    "labels": [{"name": v} for v in value["labels"]],
                    "state": "open",
                }
                issues.append(issue)
                return issue
            if method == "POST" and path.endswith("/comments"):
                comments.append(value)
                return {}
            if method == "PATCH":
                if "labels" in value:
                    issues[0]["labels"] = [{"name": v} for v in value["labels"]]
                if "state" in value:
                    issues[0]["state"] = value["state"]
                return issues[0]
            raise AssertionError((method, path))

        with (
            patch("resource_requests.gh", side_effect=gh),
            patch.object(platform_observability, "gh", side_effect=gh),
            patch.object(platform_observability, "native_send") as send,
            patch.object(
                platform_observability,
                "authority",
                return_value={"repository": "owner/manager"},
            ),
        ):
            first = platform_observability.reconcile_incident(
                "health", ["fixture: stopped"]
            )
            second = platform_observability.reconcile_incident(
                "health", ["fixture: stopped"]
            )
            self.assertTrue(first["email_sent"])
            self.assertFalse(second["email_sent"])
            self.assertEqual(send.call_count, 1)
            result = platform_observability.reconcile_incident("health", [])
            self.assertTrue(result["incident_closed"])
            self.assertEqual(issues[0]["state"], "closed")

    def test_delivery_failure_keeps_issue_pending_without_retrying_data(self):
        issue = {
            "number": 99,
            "user": {"login": "github-actions[bot]"},
            "html_url": "https://example.test/99",
            "body": "<!-- airflow-platform-alert:health -->",
            "labels": [{"name": "platform:incident"}, {"name": "alert:pending"}],
        }
        with (
            patch("resource_requests.gh", return_value=[issue]),
            patch.object(platform_observability, "gh", return_value=[issue]) as gh,
            patch.object(
                platform_observability,
                "native_send",
                side_effect=RuntimeError("fixture channel unavailable"),
            ),
            patch.object(
                platform_observability,
                "authority",
                return_value={"repository": "owner/manager"},
            ),
        ):
            with self.assertRaises(RuntimeError):
                platform_observability.reconcile_incident(
                    "health", ["fixture: stopped"]
                )
            self.assertFalse(any(c.args[0] == "PATCH" for c in gh.call_args_list))
