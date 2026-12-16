"""Simulated GitHub writes. Real Git objects on the update path."""

import json
import os
import subprocess
import sys
import tempfile
import unittest
from io import BytesIO
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import consumer_workflow as workflow

from validation import __version__
from validation.consumer_standard import propose, read_manifest, render


class RemoteTests(unittest.TestCase):
    def setUp(self):
        self.repo = "group/coral"
        self.defaults = render("coral", self.repo, "development", ["dbt"], include_harness=True)
        self.gh = self.enterContext(patch.object(workflow, "gh"))

    def test_protection_exception_is_bound_to_the_two_approved_pairs(self):
        for project in ("home-core", "knowledge-base"):
            self.assertTrue(workflow.private_ruleset_exception(project, f"PedroMglo-Labs/{project}"))
            self.assertFalse(workflow.private_ruleset_exception(project, f"elsewhere/{project}"))
        self.assertFalse(workflow.private_ruleset_exception("home-core", "PedroMglo-Labs/knowledge-base"))
        self.assertFalse(workflow.private_ruleset_exception("coral", self.repo))

    def test_ruleset_exception_handles_only_the_verified_subscription_error(self):
        api = "repos/PedroMglo-Labs/home-core"
        limitation = {"message": workflow.RULESETS_PLAN_ERROR, "documentation_url": workflow.RULESETS_DOC}

        def reply(code, body):
            return self.enterContext(HTTPError(api, code, "api error", None, BytesIO(json.dumps(body).encode())))

        for allowed, code, body in (
            (False, 403, limitation),
            (True, 401, limitation),
            (True, 403, {"message": "Resource not accessible by integration"}),
            (True, 403, limitation | {"documentation_url": "https://docs.github.com/rest"}),
        ):
            with self.subTest(allowed=allowed, code=code, body=body):
                self.gh.side_effect = reply(code, body)
                with self.assertRaises(HTTPError):
                    workflow.protect(api, allow_plan_limitation=allowed)

        self.gh.reset_mock()
        self.gh.side_effect = reply(403, limitation)
        self.assertEqual(workflow.protect(api, allow_plan_limitation=True), "UNAVAILABLE_GITHUB_PLAN")
        self.gh.assert_called_once_with("GET", api + "/rulesets?includes_parents=false&per_page=100")

    def test_supported_ruleset_path_remains_mandatory(self):
        api = "repos/PedroMglo-Labs/home-core"
        self.gh.side_effect = [[], None]
        self.assertEqual(workflow.protect(api, allow_plan_limitation=True), "CONFIGURED")
        self.assertEqual(self.gh.call_args.args[:2], ("POST", api + "/rulesets"))
        self.assertEqual(self.gh.call_args.args[2]["enforcement"], "active")

        # An authorized Free exception must not suppress a failed ruleset write.
        self.gh.side_effect = [[], self.enterContext(HTTPError(api, 403, "post failed", None, BytesIO()))]
        with self.assertRaises(HTTPError):
            workflow.protect(api, allow_plan_limitation=True)

    def test_require_protected_current_main_and_both_admins(self):
        self.enterContext(
            patch.object(
                workflow,
                "authority",
                return_value={
                    "repository": "team/manager",
                    "administrators": ["admin"],
                },
            )
        )
        self.enterContext(
            patch.dict(
                os.environ,
                GITHUB_EVENT_NAME="workflow_dispatch",
                GITHUB_REPOSITORY="team/manager",
                GITHUB_SHA="a" * 40,
                GITHUB_REF="refs/heads/main",
                GITHUB_REF_PROTECTED="true",
                GITHUB_ACTOR="admin",
                GITHUB_TRIGGERING_ACTOR="admin",
                PROJECT_ID="coral",
                CONSUMER_ORG="group",
                REPOSITORY_NAME="coral",
            )
        )
        self.gh.return_value = {"object": {"sha": "a" * 40}, "permission": "admin"}
        self.assertEqual(workflow.authorize("bootstrap")["repository"], self.repo)
        for key, value in [
            ("GITHUB_REF_PROTECTED", "false"),
            ("GITHUB_SHA", "stale"),
            ("GITHUB_TRIGGERING_ACTOR", "other"),
            ("REPOSITORY_NAME", "../bad"),
        ]:
            with patch.dict(os.environ, {key: value}), self.assertRaises(ValueError):
                workflow.authorize("bootstrap")
        self.gh.return_value["permission"] = "write"
        with self.assertRaises(ValueError):
            workflow.authorize("bootstrap")

    def test_verified_bootstrap_and_resume(self):
        info = {
            "id": 123,
            "full_name": self.repo,
            "private": True,
            "default_branch": "main",
            "fork": False,
            "archived": False,
        }
        repo = None
        refs = {}
        rules = []
        heads = {}
        trees = {}
        marker = f"Consumer 123 / coral / {__version__}"

        def fake(method, url, data=None):
            nonlocal repo
            endpoint = url.removeprefix("repos/" + self.repo)
            if method == "GET":
                if endpoint == "" and repo:
                    return repo
                if endpoint == "users/group":
                    return {"login":"group","type":"Organization"}
                if endpoint.startswith("/commits/heads/"):
                    return heads[refs[endpoint.split("/")[-1]]]
                if endpoint.startswith("/git/trees/"):
                    contents = trees[endpoint.split("/")[-1].split("?")[0]]
                    return {
                        "truncated": False,
                        "tree": [
                            {
                                "path": p,
                                "sha": workflow.blob_id(v),
                                "type": "blob",
                                "mode": "100644",
                            }
                            for p, v in contents.items()
                        ],
                    }
                if endpoint.startswith("/git/ref/") and "air-dev" in refs:
                    return {"object": {"sha": refs["air-dev"]}}
                if endpoint.startswith("/rulesets?"):
                    return rules
                if endpoint == "/rulesets/1":
                    return rules[0]
                raise HTTPError(url, 404, "absent", None, None)
            if endpoint == "orgs/group/repos":
                self.assertTrue(data["private"])
                repo = info
                return repo
            if endpoint == "/contents/README.md":
                import base64

                trees["seed"] = {"README.md": base64.b64decode(data["content"])}
                refs["main"] = "seed"
                data = data | {"parents": [], "tree": "seed"}
            if endpoint == "/git/trees":
                tree = str(len(trees))
                trees[tree] = trees[data["base_tree"]] | {
                    i["path"]: i["content"].encode() for i in data["tree"]
                }
                return {"sha": tree}
            if endpoint in ("/contents/README.md", "/git/commits"):
                sha = data["message"].split()[-1]
                self.assertTrue(data["message"].startswith(marker))
                heads[sha] = {
                    "sha": sha,
                    "commit": {
                        "message": data["message"],
                        "tree": {"sha": data["tree"]},
                        "verification": {"verified": True},
                    },
                    "parents": [{"sha": s} for s in data["parents"]],
                    "author": {"login": "app[bot]"},
                }
                return {"sha": sha, "verification": {"verified": True}}
            if method == "PATCH":
                self.assertFalse(data["force"])
                refs["main"] = data["sha"]
                raise TimeoutError("lost reply")
            if endpoint == "/git/refs":
                refs["air-dev"] = data["sha"]
                return
            if endpoint == "/rulesets":
                rules.append(data | {"id": 1})
                return
            self.fail(endpoint)

        self.gh.side_effect = fake

        def run():
            return workflow.bootstrap(
                self.repo,
                "coral",
                "Fluxos de dados de group/coral",
                ["dbt"],
                "app[bot]",
            )

        with self.assertRaises(TimeoutError):
            run()
        run()
        self.assertEqual(trees["2"], {str(k): v for k, v in self.defaults.items()})
        self.assertEqual(rules[0]["enforcement"], "active")
        self.gh.reset_mock()
        run()
        heads["main"]["author"]["login"] = "someone"
        with self.assertRaises(ValueError):
            run()
        self.assertTrue(all(call.args[0] == "GET" for call in self.gh.call_args_list))

    def test_pr_only_for_known_files(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        root = Path(folder)
        portable = render("coral", self.repo, None, ["dbt"], include_harness=True)
        propose(root, portable, apply=True)
        (root / "README.md").write_text("private procedures")
        (root / "airflow/dags/extra.py").write_text(
            "raise RuntimeError('must never import')"
        )
        (root / "airflow/docs/runbook.md").unlink()

        def git(*args):
            return subprocess.check_output(
                ["git", "-C", folder, *args], text=True
            ).strip()

        git("init", "-q", "-b", "air-dev")
        git("add", ".")
        git(
            "-c",
            "user.name=Synthetic",
            "-c",
            "user.email=test@example.invalid",
            "-c",
            "commit.gpgsign=false",
            "commit",
            "-qm",
            "fixture",
        )
        sha = git("rev-parse", "HEAD")
        target = {
            "repository": self.repo,
            "id": "coral",
            "branch": "air-dev",
            "environment": "development",
        }
        head = {
            "sha": sha,
            "commit": {"tree": {"sha": git("rev-parse", "HEAD^{tree}")}},
        }
        self.gh.side_effect = [
            head,
            {"sha": "tree"},
            {"sha": "commit", "verification": {"verified": True}},
            HTTPError("", 404, "no branch", None, None),
            {},
            {"object": {"sha": sha}},
            {"html_url": "url"},
        ]
        plan = workflow.update(target, root, dry_run=True)
        self.assertEqual(plan["paths"], ["airflow/docs/runbook.md"])
        self.assertIsNone(read_manifest(root)["environment"])
        self.gh.assert_not_called()
        with patch.dict(os.environ, GITHUB_SHA="a" * 40):
            self.assertEqual(workflow.update(target, root)["status"], "PROPOSED")
        self.assertEqual(
            {f["path"] for f in self.gh.call_args_list[1].args[2]["tree"]},
            {"airflow/docs/runbook.md"},
        )
        self.assertEqual(self.gh.call_args.args[2]["base"], "air-dev")
        self.assertEqual(git("rev-parse", "HEAD"), sha)
        self.gh.side_effect = [head]
        with self.assertRaises(ValueError):
            workflow.update(target, root)

    def test_owner_prepared_seed_requires_the_exact_verified_root_history(self):
        seed_sha = "b" * 40
        root_sha = "a" * 40
        info = {"id": 123, "full_name": self.repo, "private": True,
                "default_branch": "main", "fork": False, "archived": False}
        seed = {
            "sha": seed_sha, "author": {"login": "admin"},
            "commit": {"message": f"Consumer 123 / coral / seed {__version__}",
                       "verification": {"verified": True}},
            "parents": [{"sha": root_sha}],
        }
        root = {"sha": root_sha, "parents": []}

        def reply(method, endpoint, data=None):
            self.assertEqual(method, "GET")
            if endpoint.endswith("/commits/heads/main"):
                return seed
            if endpoint.endswith(root_sha):
                return root
            if endpoint.endswith("/git/ref/heads/air-dev"):
                raise HTTPError(endpoint, 404, "absent", None, None)
            return info

        self.gh.side_effect = reply
        with (
            patch.object(workflow, "authority", return_value={"administrators": ["admin"]}),
            patch.object(workflow, "check_tree") as check,
            patch.object(workflow, "commit_tree", side_effect=TimeoutError("fixture stops before mutation")) as commit,
        ):
            with self.assertRaises(TimeoutError):
                workflow.bootstrap(self.repo, "coral", None, ["dbt"], "app[bot]", prepared_seed=seed_sha)
            readme = Path("README.md")
            original = self.defaults[readme]
            self.assertEqual(check.call_args_list[0].args[1:], (root, {readme: original}))
            self.assertEqual(check.call_args_list[1].args[1:], (
                seed, {readme: original + workflow.OWNER_PREPARATION},
            ))
            commit.reset_mock()
            for supplied in (None, "c" * 40):
                with self.assertRaisesRegex(ValueError, "Not a verified bootstrap"):
                    workflow.bootstrap(self.repo, "coral", None, ["dbt"], "app[bot]", prepared_seed=supplied)
            seed["commit"]["verification"]["verified"] = False
            with self.assertRaisesRegex(ValueError, "Not a verified bootstrap"):
                workflow.bootstrap(self.repo, "coral", None, ["dbt"], "app[bot]", prepared_seed=seed_sha)
            commit.assert_not_called()

    def test_plan_never_uses_remote_write_api(self):
        plan=workflow.bootstrap(self.repo,"coral","Fluxos de dados de group/coral",["dbt"],"",dry_run=True)
        self.assertEqual(plan["status"],"PLAN")
        self.assertEqual(set(plan["branches"]),{"main","air-dev"})
        self.gh.assert_not_called()

    def test_app_scope_refuses_manager_and_unrelated_repositories(self):
        with patch.object(workflow,"authority",return_value={"repository":"team/manager"}):
            self.gh.return_value={"repositories":[{"full_name":"team/manager"}]}
            with self.assertRaises(ValueError):workflow.validate_app_scope(self.repo,bootstrap=True)
            self.gh.return_value={"repositories":[{"full_name":self.repo},{"full_name":"group/other"}]}
            with self.assertRaises(ValueError):workflow.validate_app_scope(self.repo)
            self.gh.return_value={"repositories":[{"full_name":self.repo}]}
            workflow.validate_app_scope(self.repo)

    def test_unsigned_commit_cannot_advance_ref(self):
        self.gh.side_effect = [{"sha": "tree"}, {"verification": {"verified": False}}]
        with self.assertRaises(ValueError):
            workflow.commit_tree(
                "repos/" + self.repo,
                {"sha": "base", "commit": {"tree": {"sha": "tree"}}},
                self.defaults,
                "test",
            )
        self.assertEqual(self.gh.call_count, 2)
