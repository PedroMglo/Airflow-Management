"""GitHub calls are simulated. No live request, approval or deployment."""

import hashlib
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import ANY, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import deployment_requests as requests
from deployments import load_manifests
from organize_issues import classify, classify_pr, engineering_parents


class DeploymentRequestTests(unittest.TestCase):
    def setUp(self):
        self.repo = "owner/manager"
        self.binding = {
            "repository_slug": "team/example",
            "source_key_secret": "EXAMPLE_SOURCE_READ_KEY",
            "deployment_environments": ["development", "production"],
        }
        self.dev, self.prd = requests.targets({"sample": self.binding})
        self.manifest = {
            "project_id": "sample",
            "bundle_path": "airflow",
            "contract_version": 1,
            "repository": "team/example",
            "branch": "air-dev",
            "environment": "development",
            "commit_sha": "b" * 40,
            "enabled": True,
        }
        self.marker, self.digest, self.body = requests.request_body(
            self.manifest, "initial", []
        )
        self.issue = {
            "number": 42,
            "user": {"login": requests.BOT},
            "state": "open",
            "body": self.body,
        }
        self.comment = {
            "id": 22,
            "body": "/approve-deployment " + self.digest,
            "user": {"login": "operator", "type": "User"},
            "created_at": "T1",
            "updated_at": "T1",
        }
        auth = {"repository": self.repo, "administrators": ["operator"]}
        for module in ["resource_requests", "deployment_requests"]:
            self.enterContext(patch(module + ".authority", return_value=auth))
        self.gh = self.enterContext(
            patch("deployment_requests.gh", return_value={"permission": "admin"})
        )
        self.pages = self.enterContext(patch("deployment_requests.pages"))
        self.enterContext(patch("deployment_requests.project_binding"))
        self.open_pr = self.enterContext(
            patch(
                "deployment_requests.verified_pr", return_value={"status": "OPENED_PR"}
            )
        )

    def test_isolated_targets_and_legacy(self):
        self.assertEqual(self.dev["branch"], "air-dev")
        self.assertEqual(self.prd["branch"], "main")
        self.assertEqual(requests.targets({"legacy": {}}), [])
        with self.assertRaises(ValueError):
            requests.targets({"sample": self.binding}, "unknown")
        with tempfile.TemporaryDirectory() as folder:
            for target in [self.dev, self.prd]:
                path = Path(folder) / target["path"]
                path.parent.mkdir(parents=True)
                path.write_text(
                    json.dumps(
                        self.manifest
                        | {
                            "branch": target["branch"],
                            "environment": target["environment"],
                        }
                    )
                )
            self.assertEqual(load_manifests(Path(folder) / "projects"), [self.manifest])
            self.assertEqual(
                load_manifests(Path(folder) / "projects", production=True)[0]["branch"],
                "main",
            )

    def request(self, failures=None):
        return requests.reconcile_request(
            self.repo, self.dev, self.manifest, "initial", failures or []
        )["status"]

    def test_explicit_reactivation_targets_one_environment_and_sha(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "policies").mkdir()
            (root / "policies/project-bindings.json").write_text(
                json.dumps({"projects": {"sample": self.binding}})
            )
            inputs = {
                "PROJECT_ID": "sample",
                "TARGET_ENVIRONMENT": "development",
                "COMMIT_SHA": self.manifest["commit_sha"],
                "GITHUB_EVENT_NAME": "workflow_dispatch",
                "REACTIVATE_PROJECT": "true",
            }
            with patch.object(requests, "ROOT", root), patch.dict(os.environ, inputs, clear=True):
                self.assertEqual(
                    requests.plan(),
                    [self.dev | {"revision": self.manifest["commit_sha"], "reactivate": True}],
                )
                for missing in ("PROJECT_ID", "TARGET_ENVIRONMENT", "COMMIT_SHA"):
                    with patch.dict(os.environ, {missing: ""}), self.assertRaises(ValueError):
                        requests.plan()
                with patch.dict(os.environ, {"GITHUB_EVENT_NAME": "schedule"}), self.assertRaises(ValueError):
                    requests.plan()

    def test_disabled_project_requires_exact_reactivation_bound_to_disabling_merge(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            (root / "contracts/v1").mkdir(parents=True)
            (root / "contracts/v1/deployment.schema.json").write_bytes(
                (ROOT / "contracts/v1/deployment.schema.json").read_bytes()
            )
            path = root / self.dev["path"]
            path.parent.mkdir(parents=True)
            path.write_text(json.dumps(self.manifest | {"enabled": False}))
            event = root / "event.json"
            disabled_merge = "d" * 40
            env = {
                "GITHUB_ACTIONS": "true",
                "GITHUB_REF": "refs/heads/main",
                "GITHUB_SHA": disabled_merge,
                "GITHUB_ACTOR": "operator",
                "GITHUB_RUN_ID": "123",
                "RESOURCE_SOURCE_REPOSITORY": folder,
                "GITHUB_EVENT_PATH": str(event),
                "GITHUB_EVENT_NAME": "workflow_dispatch",
            }
            sha = self.manifest["commit_sha"]
            target = self.dev | {"revision": sha}
            self.gh.side_effect = lambda method, api: (
                {"protected": True, "commit": {"sha": disabled_merge}}
                if api.endswith("branches/main")
                else {"permission": "admin"}
            )
            with (
                patch.object(requests, "ROOT", root), patch.dict(os.environ, env, clear=True),
                patch.object(requests, "require_current_main"), patch.object(requests, "source", return_value=sha),
                patch.object(requests.subprocess, "check_output", return_value=disabled_merge),
                patch.object(requests, "validate_candidate", return_value=[]) as validate,
                patch.object(requests, "summary"),
                patch.object(requests, "find_request", return_value=(None, True)) as find,
                patch.object(requests, "reconcile_request", return_value={"status": "REQUESTED"}) as reconcile,
            ):
                self.assertEqual(requests.process(target), {"status": "DISABLED"})
                validate.assert_not_called()
                with patch.dict(os.environ, {"GITHUB_ACTOR": "unapproved"}), self.assertRaises(ValueError):
                    requests.process(target | {"reactivate": True})
                with patch.object(requests, "source", return_value="c" * 40), self.assertRaises(ValueError):
                    requests.process(target | {"reactivate": True})
                reconcile.assert_not_called()
                self.assertEqual(requests.process(target | {"reactivate": True}), {"status": "REQUESTED"})
                reconcile.assert_called_once_with(
                    self.repo, target | {"reactivate": True}, self.manifest, disabled_merge, [],
                    request=(None, True), matrix=ANY, validation_key=ANY,
                )
                reconcile.reset_mock()
                with patch.dict(os.environ, {"GITHUB_EVENT_NAME": "issue_comment"}):
                    event.write_text(json.dumps({"issue": self.issue}))
                    self.assertEqual(requests.process(target), {"status": "DISABLED"})
                    reconcile.assert_not_called()
                    _, _, body = requests.request_body(self.manifest, disabled_merge, [])
                    legacy = self.issue | {"body": body}
                    find.return_value = (legacy, False)
                    event.write_text(json.dumps({"issue": legacy}))
                    self.assertEqual(requests.process(target), {"status": "REQUESTED"})
                    reconcile.assert_called_once_with(self.repo, target, self.manifest, disabled_merge, [],
                                                      request=(legacy, False), matrix=ANY, validation_key=ANY)

    def test_creation_and_retry(self):
        marker, digest, body = requests.request_body(self.manifest, "initial", [], merge_only=True)
        issue = self.issue | {"body": body}
        pr = {"number": 43, "state": "open", "body": marker, "user": issue["user"],
              "head": {"ref": f"deployment/development/sample/{digest}-abcdef01", "repo": {"full_name": self.repo}}}
        self.pages.side_effect = [[], [], [], [issue], [], [pr], []]
        self.gh.return_value = issue
        with patch.dict(os.environ, {"GITHUB_EVENT_NAME": "schedule"}), patch.object(requests, "approval") as approval:
            self.assertEqual(self.request(), "OPENED_PR")
            self.assertEqual(self.request(), "EXISTING_PR")
            approval.assert_not_called()
        self.gh.assert_called_once()
        self.assertEqual(self.gh.call_args.args[2]["body"], body)
        self.open_pr.assert_called_once()
        self.assertIn("Refs #42 · merge-only/v1", self.open_pr.call_args.args[5])

    def test_cancelled_and_rejected_proposals_are_terminal(self):
        marker, digest, body = requests.request_body(self.manifest, "initial", [], merge_only=True)
        issue = self.issue | {"body": body}
        pr = {"number": 43, "state": "closed", "body": marker, "user": issue["user"],
              "head": {"ref": f"deployment/development/sample/{digest}-abcdef01", "repo": {"full_name": self.repo}}}
        for responses, status in [
            ([[issue | {"state": "closed"}]], "CANCELLED"),
            ([[issue], [{"event": "closed"}]], "CANCELLED"),
            ([[issue], [], [pr]], "REJECTED"),
            ([[issue], [], [pr | {"state": "open"}], [{"event": "closed"}]], "REJECTED"),
        ]:
            self.pages.side_effect = responses
            self.assertEqual(self.request(), status)
        self.open_pr.assert_not_called()
        self.gh.assert_not_called()

    def test_static_proof_reuse_is_exact_and_bot_only(self):
        body = "<!-- deployment-candidate-pass " + "a" * 64 + " -->\n"
        approved = {"body": body, "user": self.issue["user"]}
        self.pages.return_value = [approved]
        self.assertTrue(requests.candidate_passed(self.repo, 42, "a" * 64))
        self.assertFalse(requests.candidate_passed(self.repo, 42, "b" * 64))
        self.pages.return_value = [approved | {"user": {"login": "operator"}}]
        self.assertFalse(requests.candidate_passed(self.repo, 42, "a" * 64))

    def test_invalid_is_report_only(self):
        self.pages.return_value = []
        self.gh.return_value = self.issue
        with patch.dict(os.environ, {"GITHUB_EVENT_NAME": "schedule"}):
            self.assertEqual(self.request(["EXEC-01"]), "INVALID")
        self.assertNotIn("/approve-deployment", self.gh.call_args.args[2]["body"])
        self.open_pr.assert_not_called()

    def test_approval_scope_edit_and_rejection(self):
        for change in [
            {"updated_at": "T2"},
            {"user": {"type": "User", "login": "guest"}},
            {"body": "/approve " + self.digest},
            {"body": "/reject-deployment " + self.digest},
            {"body": "/approve-deployment " + "c" * 64},
        ]:
            self.pages.side_effect = [[self.issue], [self.comment | change]]
            self.assertEqual(self.request(), "NOT_APPROVED")
        self.gh.return_value = {"permission": "write"}
        self.pages.side_effect = [[self.issue], [self.comment]]
        self.assertEqual(self.request(), "NOT_APPROVED")
        self.pages.side_effect = [[self.issue | {"body": self.body + "edited"}]]
        with self.assertRaises(ValueError):
            self.request()
        for candidate, previous in [
            (self.manifest, "previous"),
            (
                self.manifest | {"environment": "production", "branch": "main"},
                "initial",
            ),
        ]:
            self.assertNotEqual(
                requests.request_body(candidate, previous, [])[1], self.digest
            )
        self.open_pr.assert_not_called()

    def test_approved_pr_is_internal_narrow_and_deduplicated(self):
        self.pages.side_effect = [[self.issue], [self.comment], []]
        self.assertEqual(self.request(), "OPENED_PR")
        call = self.open_pr.call_args
        self.assertEqual(call.args[2:4], ("projects/dev/sample.json", self.manifest))
        self.assertEqual(len(call.args[3]), 8)
        existing = {
            "head": {
                "ref": call.args[1] + "-abcdef01",
                "repo": {"full_name": self.repo},
            },
            "user": self.issue["user"],
            "number": 43,
            "state": "open",
        }
        self.pages.side_effect = [[self.issue], [self.comment], [existing]]
        self.assertEqual(self.request(), "EXISTING_PR")
        self.open_pr.assert_called_once()

    def test_immutable_request_parser_rejects_spoofed_or_modified_body(self):
        self.assertEqual(requests.decode_deployment_request(self.issue)[0],self.manifest)
        for changed in [self.issue|{"user":{"login":"external"}},self.issue|{"body":self.body+"edit"}]:
            with self.assertRaises(ValueError):requests.decode_deployment_request(changed)

    def test_merge_only_protocol_is_distinct_and_not_enabled_by_default(self):
        marker, digest, body = requests.request_body(
            self.manifest, "initial", [], merge_only=True
        )
        self.assertNotEqual(digest, self.digest)
        self.assertEqual(
            self.digest,
            hashlib.sha256(
                ("initial\n" + json.dumps(self.manifest, sort_keys=True, indent=2)).encode()
            ).hexdigest(),
        )
        self.assertNotIn("/approve-deployment", body)
        issue = self.issue | {"body": body}
        with self.assertRaises(ValueError):
            requests.decode_deployment_request(issue)
        self.assertEqual(
            requests.decode_deployment_request(issue, allow_merge_only=True),
            (self.manifest, "initial", marker, digest),
        )
        self.assertEqual(
            requests.decode_deployment_request(self.issue, allow_merge_only=True),
            (self.manifest, "initial", self.marker, self.digest),
        )
        self.open_pr.assert_not_called()

    def test_merge_only_protocol_rejects_cross_mode_and_tampered_requests(self):
        marker, digest, body = requests.request_body(
            self.manifest, "initial", [], merge_only=True
        )
        _, _, failed = requests.request_body(
            self.manifest, "initial", ["SEC-01"], merge_only=True
        )
        for tampered in (
            body.replace(marker, self.marker),
            self.body.replace(self.marker, marker),
            body.replace("merge-only/v1", "merge-only/v2"),
            body.replace("initial", "c" * 40),
            body.replace("b" * 40, "a" * 40),
            failed,
        ):
            with self.subTest(body=tampered), self.assertRaises(ValueError):
                requests.decode_deployment_request(
                    self.issue | {"body": tampered}, allow_merge_only=True
                )
        for manifest, previous in (
            (self.manifest | {"commit_sha": "a" * 40}, "initial"),
            (self.manifest | {"branch": "main", "environment": "production"}, "initial"),
            (self.manifest, "c" * 40),
        ):
            self.assertNotEqual(
                requests.request_body(manifest, previous, [], merge_only=True)[1], digest
            )
        with self.assertRaises(ValueError):
            requests.decode_deployment_request(
                self.issue | {"body": body, "user": {"login": "external"}},
                allow_merge_only=True,
            )

    def test_unapproved_predecessor_requires_scope_ancestry_and_no_pr(self):
        older=self.manifest|{"commit_sha":"a"*40}
        marker,_,body=requests.request_body(older,"initial",[])
        issue=self.issue|{"number":41,"body":body}
        unrelated=older|{"project_id":"other"}
        other=self.issue|{"number":40,"body":requests.request_body(unrelated,"initial",[])[2]}
        def inventory(endpoint):
            if "/pulls?" in endpoint:return []
            if "/issues?" in endpoint:return [issue,other,self.issue]
            return []
        self.pages.side_effect=inventory
        with (patch.object(requests,"require_current_main",return_value="c"*40),
              patch.object(requests,"source",return_value="b"*40) as git,
              patch.object(requests,"approval",return_value=None),
              patch.object(requests,"mark_superseded",return_value=True) as close,
              patch.dict(os.environ,{"GITHUB_EVENT_NAME":"schedule"})):
            self.assertEqual(requests.retire_unapproved_deployments(self.repo,self.dev,self.manifest,42),[41])
            close.assert_called_once()
            git.assert_any_call({"repository_slug":"team/example"},["merge-base","--is-ancestor","a"*40,"b"*40])
            close.reset_mock()
            self.pages.side_effect=lambda endpoint: [{"body":marker}] if "/pulls?" in endpoint else [issue]
            self.assertEqual(requests.retire_unapproved_deployments(self.repo,self.dev,self.manifest,42),[])
            close.assert_not_called()
            self.assertEqual(requests.retire_unapproved_deployments(self.repo,self.dev|{"revision":"b"*40},self.manifest,42),[])

    def test_failed_ancestor_is_history_only_after_a_reviewed_successor(self):
        old=self.manifest|{'commit_sha':'a'*40}
        _,_,body=requests.request_body(old,'initial',['PRE-02'])
        issue=self.issue|{'number':41,'body':body}
        with self.assertRaises(ValueError):
            requests.decode_deployment_request(issue)
        self.assertEqual(requests.decode_deployment_request(issue,allow_failed=True)[0],old)
        self.pages.side_effect=lambda endpoint: [issue] if '/issues?' in endpoint else []
        with (patch.object(requests,'require_current_main',return_value='c'*40),
              patch.object(requests,'source',return_value=self.manifest['commit_sha']),
              patch.object(requests,'approval',return_value=None),
              patch.object(requests,'verify_promotion',side_effect=[ValueError('not verified'),42]),
              patch.object(requests,'mark_superseded',return_value=True) as mark,
              patch.dict(os.environ,{'GITHUB_EVENT_NAME':'schedule'})):
            self.assertEqual(requests.retire_unapproved_deployments(self.repo,self.dev,self.manifest),[])
            mark.assert_not_called()
            self.assertEqual(requests.retire_unapproved_deployments(self.repo,self.dev,self.manifest),[41])
            mark.assert_called_once_with(self.repo,issue,42,ANY)

    def test_applied_successor_records_supersession_with_issue_write_scope(self):
        older=self.manifest|{"commit_sha":"a"*40}
        marker,_,body=requests.request_body(older,"initial",[],merge_only=True)
        issue=self.issue|{"number":41,"body":body}
        pr={"number":43,"state":"open","body":marker+"\n\nRefs #41 · merge-only/v1\n",
            "user":issue["user"],"base":{"ref":"main"},"head":{"repo":{"full_name":self.repo}},"changed_files":1}
        other_marker,_,_=requests.request_body(older|{"project_id":"unrelated"},"initial",[],merge_only=True)
        unrelated=pr|{"number":44,"body":other_marker+"\n\nRefs #99 · merge-only/v1\n"}
        self.pages.return_value=[unrelated,pr]
        self.gh.side_effect=[issue,pr]
        base='c'*40
        with (patch.object(requests,'require_current_main',return_value=base),
              patch.object(requests.subprocess,'check_output',side_effect=[base,json.dumps(self.manifest)]),
              patch.object(requests,'verify_promotion',return_value=42),
              patch.object(requests,'mark_superseded',return_value=True) as mark):
            self.assertEqual(requests.retire_applied_predecessors(self.repo,self.manifest,42),[41])
        mark.assert_called_once_with(self.repo,issue,42,ANY)
        self.assertTrue(all(call.args[0]=='GET' for call in self.gh.call_args_list))
        self.assertEqual(self.gh.call_count,2)

    def test_supersession_report_can_resume_after_issue_close_fails(self):
        issue=self.issue|{"labels":[{"name":requests.SUPERSEDED_LABEL}]}
        reason="Sucessor verificado."
        body=(f"Pedido de deployment substituído por #44. {reason} "
              "Não revoga aprovações, não altera manifestos nem declara esta versão aplicada.")
        self.gh.side_effect=[issue,{"state":"closed"}]
        self.pages.return_value=[{"user":{"login":requests.BOT},"body":body}]
        self.assertTrue(requests.mark_superseded(self.repo,issue,44,reason))
        self.assertEqual([call.args[0] for call in self.gh.call_args_list],["GET","PATCH"])

    @patch("deployment_requests.subprocess.check_output", return_value="c" * 40 + "\n")
    def test_merged_provenance(self, history):
        brief = {"user": self.issue["user"], "merge_commit_sha": "c" * 40, "number": 43}
        pr = {
            "body": self.marker + "\n\nRefs #42 · approval",
            "base": {"ref": "main"},
            "merged": True,
            "head": {"repo": {"full_name": self.repo}},
            "changed_files": 1,
            "merged_by": {"login": "operator"},
        }
        self.pages.return_value = [self.comment]
        self.gh.side_effect = [[brief], pr, self.issue, {"permission": "admin"}]
        requests.verify_promotion(self.manifest)
        self.gh.side_effect = [[brief], pr | {"changed_files": 2}]
        with self.assertRaises(ValueError):
            requests.verify_promotion(self.manifest)
        self.gh.side_effect = [[]]
        with self.assertRaises(ValueError):
            requests.verify_promotion(self.manifest)

    def test_merge_only_requires_signed_exact_administrative_merge(self):
        marker, digest, body = requests.request_body(self.manifest, "initial", [], merge_only=True)
        issue = self.issue | {"body": body}
        commit = "c" * 40
        brief = {"user": issue["user"], "merge_commit_sha": commit, "number": 43}
        path = self.dev["path"]
        pr = brief | {"merged": True, "merged_at": "2026-12-15T10:00:00Z",
            "base": {"ref": "main", "repo": {"full_name": self.repo}}, "changed_files": 1,
            "body": marker + "\n\nRefs #42 · merge-only/v1\n", "merged_by": {"login": "operator", "type": "User"},
            "head": {"ref": f"deployment/development/sample/{digest}-abcdef01", "repo": {"full_name": self.repo}}}
        events = [{"event": "merged", "commit_id": commit}, {"event": "closed", "created_at": pr["merged_at"]}]
        with patch.object(requests, "approval") as approval:
            signing = {"verification": {"verified": True}}
            git = [commit, path, "100644 blob ", json.dumps(self.manifest)]
            for change, proof, timeline, commands, accepted in [
                ({}, signing, events, git, True),
                ({"merged_by": {"login": "operator", "type": "Bot"}}, signing, events, git, False),
                ({"merged_by": {"login": "delegate", "type": "User"}}, signing, events, git, False),
                ({}, {"verification": {"verified": False}}, events, git, False),
                ({}, signing, events[::-1], git, False),
                ({}, signing, events, [commit, 'other.json'], False),
                ({}, signing, events, [commit, path, '120000 blob '], False),
            ]:
                self.gh.side_effect = [[brief], pr | change, issue, {"permission": "admin"}, {"protected": True}, proof]
                self.pages.side_effect = [timeline, []]
                with patch.object(requests.subprocess, "check_output", side_effect=commands):
                    if accepted:
                        self.assertEqual(requests.verify_promotion(self.manifest), 42)
                    else:
                        with self.assertRaises(ValueError):
                            requests.verify_promotion(self.manifest)
            approval.assert_not_called()

    def test_organization(self):
        config = json.loads((ROOT / "policies/issue-organization.json").read_text())
        for data in [classify(self.issue, config, {}), classify_pr(self.issue, config)]:
            self.assertEqual(
                (data["lane"], data["environment"]), ("operations", "development")
            )
        classified = {n: {"lane": "engineering"} for n in (1, 21, 70, 75, 104)}
        self.assertEqual(
            engineering_parents(classified, config), {75: 70, 104: 70}
        )
        self.assertEqual(engineering_parents(classified, config, {21: {'milestone': {'number': 1}}}),
                         {21: 1, 75: 70, 104: 70})

    def test_real_git_candidate_and_modified_cache(self):
        import shutil
        import subprocess

        from validation.consumer_standard import propose, render

        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "candidate"
            propose(
                path, render("sample", "team/example", "development", []), apply=True
            )
            metadata = path / "requests/sample/database.json"
            metadata.parent.mkdir(parents=True)
            metadata.write_text('{}\n')
            script = path / "airflow/scripts/http_reader.py"
            script.parent.mkdir(exist_ok=True)
            script.write_text('import requests\n')

            def git(*args):
                return subprocess.check_output(
                    ["git", "-c", "commit.gpgsign=false", "-C", str(path), *args], text=True
                ).strip()

            git("init", "-q", "-b", "air-dev")
            git("remote", "add", "origin", "https://github.com/team/example")
            git("add", ".")
            git(
                "-c",
                "user.name=Synthetic",
                "-c",
                "user.email=test@example.invalid",
                "commit",
                "-qm",
                "candidate",
            )
            git("update-ref", "refs/remotes/origin/air-dev", "HEAD")
            sha = git("rev-parse", "HEAD")
            manifest = self.manifest | {"commit_sha": sha}
            with patch.dict(os.environ, {"RESOURCE_SOURCE_REPOSITORY": str(path)}):
                original = subprocess.run

                def run(cmd, **kwargs):
                    if cmd[0] == "gitleaks" and not shutil.which("gitleaks"):
                        return subprocess.CompletedProcess(cmd, 0)
                    return original(cmd, **kwargs)

                with patch("subprocess.run", side_effect=run):
                    self.assertEqual(
                        requests.validate_candidate(self.dev, path, manifest), []
                    )
                    self.assertEqual(
                        requests.validate_candidate(
                            self.dev | {"revision": sha}, path, manifest
                        ),
                        [],
                    )
                    (path / "airflow/README.md").write_text("drift")
                    with self.assertRaises(ValueError):
                        requests.validate_candidate(self.dev, path, manifest)

