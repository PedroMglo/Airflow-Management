"""Security audit is read-only and refuses to certify unavailable evidence."""
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import github_security_review as review


class SecurityReviewTests(unittest.TestCase):
    def setUp(self):
        self.policy = json.loads((ROOT / "policies/github-security.json").read_text())
        self.config = {"repository": "owner/manager", "administrators": ["owner"]}
        self.responses = {
            "branches/main": {"protected": True},
            "branches/main/protection": {
                "required_status_checks": self.policy["required_status_checks"],
                "required_pull_request_reviews": self.policy["required_pull_request_reviews"],
                "enforce_admins": {"enabled": True},
                "allow_force_pushes": {"enabled": False},
                "allow_deletions": {"enabled": False},
            },
            "branches/main/protection/required_signatures": {"enabled": True},
            "actions/permissions": self.policy["actions_permissions"],
            "actions/permissions/fork-pr-contributor-approval": {
                "approval_policy": self.policy["fork_pr_approval_policy"]},
            "actions/permissions/workflow": self.policy["workflow_permissions"].copy(),
            "collaborators": [{"login": "owner", "permissions": {
                "admin": True, "push": True, "maintain": True}}],
            "environments": {"environments": [{"name": name, "deployment_branch_policy": {
                "protected_branches": name != "proposal-publication",
                "custom_branch_policies": name == "proposal-publication"}}
                for name in self.policy["administrative_environments"]]},
            "environments/proposal-publication/deployment-branch-policies": {
                "branch_policies": [{"name": "main", "type": "branch"}]},
        }

    def api(self, method, endpoint):
        self.assertEqual(method, "GET")
        key = endpoint.removeprefix("repos/owner/manager/").split("?")[0]
        if key not in self.responses:
            raise HTTPError(endpoint, 403, "private fixture", None, None)
        return self.responses[key]

    def test_exact_native_controls_and_independent_identity_remain_distinct(self):
        result = review.audit(self.policy, self.config, self.api)
        self.assertEqual(set(result), set(review.CHECKS) - {"GH-14", "GH-15"})
        self.assertEqual({k for k, v in result.items() if v != review.PASS}, {"GH-13"})
        self.responses["actions/permissions/workflow"]["can_approve_pull_request_reviews"] = True
        self.responses["branches/main/protection"]["allow_force_pushes"]["enabled"] = True
        self.responses["collaborators"].append({"login": "private outsider", "permissions": {
            "admin": False, "push": True, "maintain": False}})
        result = review.audit(self.policy, self.config, self.api)
        self.assertEqual({k for k, v in result.items() if v == review.FAIL}, {"GH-06", "GH-10", "GH-11"})

    def test_forbidden_api_is_unknown_never_pass_and_reports_no_private_names(self):
        del self.responses["branches/main/protection"]
        del self.responses["environments"]
        with tempfile.TemporaryDirectory() as tmp, patch.object(review, "authority", return_value=self.config):
            summary = Path(tmp) / "summary"
            result = review.security_review(summary, api=self.api)
            self.assertEqual(result["GH-01"], review.PASS)
            self.assertEqual(result["GH-02"], review.UNKNOWN)
            self.assertEqual(result["GH-12"], review.UNKNOWN)
            self.assertNotIn("private fixture", summary.read_text())
            self.assertNotIn("owner/manager", summary.read_text())

    def test_missing_fields_and_truncated_inventory_never_certify(self):
        self.responses["actions/permissions"] = {"enabled": True}
        result = review.audit(self.policy, self.config, self.api)
        self.assertEqual(result["GH-08"], review.UNKNOWN)
        self.assertIsNone(review.paginated(lambda *_: [{}] * 100, "test"))

    def test_publisher_secret_requires_only_main(self):
        publication = next(v for v in self.responses["environments"]["environments"]
                           if v["name"] == "proposal-publication")
        publication["deployment_branch_policy"] = {"protected_branches": True}
        self.assertEqual(review.audit(self.policy,self.config,self.api)["GH-12"], review.FAIL)
        publication["deployment_branch_policy"] = {"custom_branch_policies": True}
        policies = self.responses["environments/proposal-publication/deployment-branch-policies"]
        policies["branch_policies"].append({"name": "development", "type": "branch"})
        self.assertEqual(review.audit(self.policy,self.config,self.api)["GH-12"], review.FAIL)

    def test_static_workflow_boundaries_and_negative_fixtures(self):
        self.assertEqual(review.static_workflow_review(ROOT, self.policy),
                         {"GH-14": review.PASS, "GH-15": review.PASS})
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            folder = root / ".github/workflows"
            folder.mkdir(parents=True)
            policy = self.policy | {"self_hosted_jobs": {"fixture.yml:job": ["airflow-production"]}}
            path = folder / "fixture.yml"
            valid = (
                "on: [workflow_dispatch]\njobs:\n  job:\n"
                "    if: github.ref == 'refs/heads/main'\n"
                "    environment: production\n    runs-on: [airflow-production]\n"
                "    steps:\n      - uses: actions/checkout@" + "a"*40 + "\n"
                "        with:\n          ref: main\n          persist-credentials: false\n"
            )
            path.write_text(valid)
            self.assertEqual(review.static_workflow_review(root, policy),
                             {"GH-14": review.PASS, "GH-15": review.PASS})
            for changed, failed in [(valid.replace("a"*40, "v4"), "GH-14"),
                                    (valid.replace("workflow_dispatch", "pull_request"), "GH-15"),
                                    (valid.replace("ref: main", "ref: feature"), "GH-15"),
                                    (valid.replace("persist-credentials: false", "persist-credentials: true"), "GH-15")]:
                path.write_text(changed)
                self.assertEqual(review.static_workflow_review(root, policy)[failed], review.FAIL)
