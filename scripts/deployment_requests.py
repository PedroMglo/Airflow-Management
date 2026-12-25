"""Manager-only pull discovery. Reuse the eight-field manifest and verified PR path."""

import hashlib
import json
import os
import re
import subprocess
from pathlib import Path

import yaml
from dbt_profiles import DbtPostgresMetadataNotProvisioned
from deployments import project_binding, validate_manifest
from jsonschema import Draft202012Validator
from open_authorization_pr import require_current_main, verified_pr
from proposal_publisher import managed_proposal
from reconcile_workflow import bundle_tree, scan_bundle, verify_snapshot
from resource_requests import (
    ROOT,
    authority,
    decision_comment,
    gh,
    git_file,
    pages,
    source,
)

from validation.evidence import markdown, report, static_checks
from validation.governance import load
from validation.project import check_project
from validation.standard import check_repository, git_repository_siblings

BOT = "github-actions[bot]"
TARGETS = {"development": ("air-dev", "dev"), "production": ("main", "prd")}
MARKER = "<!-- platform-deployment "
SUPERSEDED_LABEL = "request-lifecycle:superseded"
ROLLOUT_STATUS = {"PENDING_APPROVAL": "Awaiting approval", "PENDING_CREDENTIALS": "Awaiting credentials",
                  "NOT_VERIFIED": "Blocked", "DEPLOYED_WITH_PENDING_CHECKS": "Verifying"}


def merge_only_request(manifest, previous, digest):
    return digest == request_body(manifest, previous, [], merge_only=True)[1]


def closed_before(repo, number, before=None, *, merge=None, api=None):
    """Use native events so reopening cannot silently reinstate a proposal."""
    for event in pages(f"repos/{repo}/issues/{number}/events", api=api):
        if merge and event["event"] == "merged" and event.get("commit_id") == merge:
            return False
        if event["event"] == "closed" and (before is None or event["created_at"] <= before):
            return True
    return bool(merge)  # A merged proposal must have a native merge event.



def targets(bindings, selected="", environment=""):
    from source_access import source_settings

    entries = []
    for project, binding in bindings.items():
        if selected and selected != project:
            continue
        for env in binding.get("deployment_environments", []):
            if environment and env != environment:
                continue
            repo = binding["repository_slug"]
            if (
                not re.fullmatch("[a-z][a-z0-9-]{2,47}", project)
                or not re.fullmatch("[A-Za-z0-9-]+/[A-Za-z0-9_.-]+", repo)
                or env not in TARGETS
            ):
                raise ValueError("Invalid administrative registration")
            branch, folder = TARGETS[env]
            entry = {
                "id": project,
                "repository": repo,
                "environment": env,
                "branch": branch,
                "path": f"projects/{folder}/{project}.json",
            } | source_settings(binding)
            if entry in entries:
                raise ValueError("Duplicate registration")
            entries.append(entry)
    if selected and not entries:
        raise ValueError("Unregistered project or environment")
    return entries


def plan():
    revision = os.environ.get("COMMIT_SHA", "")
    selected = os.environ.get("PROJECT_ID", "")
    environment = os.environ.get("TARGET_ENVIRONMENT", "")
    event_name = os.environ.get("GITHUB_EVENT_NAME")
    reactivation = os.environ.get("REACTIVATE_PROJECT") == "true"
    if reactivation and (
        event_name != "workflow_dispatch" or not all((selected, environment, revision))
    ):
        raise ValueError(
            "Reactivation requires a manual request with project, environment and full SHA"
        )
    if event_name == "issue_comment":
        event = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text())
        issue = event["issue"]
        if "pull_request" in issue or issue["user"]["login"] != BOT:
            return []
        match = re.match(
            r"<!-- platform-deployment ([a-z0-9-]+) (development|production) ",
            issue["body"] or "",
        )
        if not match:
            return []
        selected, environment = match.groups()
        # The comment can only select the approved object. Never interpret a ref
        # or a repository URL from the issue as a checkout instruction.
        revision = json.loads(
            issue["body"].split("```json\n", 1)[1].split("\n```", 1)[0]
        )["commit_sha"]
    bindings = json.loads((ROOT / "policies/project-bindings.json").read_text())[
        "projects"
    ]
    entries = targets(bindings, selected, environment)
    if revision:
        if len(entries) != 1 or not re.fullmatch("[0-9a-f]{40}", revision):
            raise ValueError(
                "A pinned request requires one registration and an immutable SHA"
            )
        entries[0]["revision"] = revision
    if reactivation:
        entries[0]["reactivate"] = True
    return entries


def validate_source_revision(target, manifest):
    """Re-observe registration and branch ancestry even on a validation cache hit."""
    project_binding(manifest)
    project = {"repository_slug": target["repository"]}
    sha = manifest["commit_sha"]
    if target.get("revision"):
        if target["revision"] != sha:
            raise ValueError("Wrong pinned checkout")
        source(
            project, ["merge-base", "--is-ancestor", sha, "origin/" + target["branch"]]
        )
    elif source(project, ["rev-parse", "origin/" + target["branch"]]).strip() != sha:
        raise ValueError("Not the selected branch tip")


def validate_candidate(target, checkout, manifest, evidence=None):
    """Check only immutable data on the hosted runner. Never import consumer code."""
    validate_source_revision(target, manifest)
    project = {"repository_slug": target["repository"]}
    sha = manifest["commit_sha"]
    if evidence is None:
        evidence = {}
    evidence["proofs"] = {"manifest": "deployment.schema.json"}
    proofs = evidence["proofs"]
    evidence["stage"] = "PRE-04"
    verify_snapshot(checkout, bundle_tree(checkout, sha))
    proofs["snapshot"] = "Git blobs"
    evidence["stage"] = "PRE-03"
    value = load(git_file(project, sha, "airflow/project.yml"))
    if (
        value["project_id"] != target["id"]
        or value["environment"] not in (None,target["environment"])
        or value["ownership"]["repository"] != target["repository"]
    ):
        raise ValueError("Source identity or environment mismatch")
    proofs["origin"] = "registration + Git SHA"
    evidence["stage"] = "PRE-02"
    repository_ready = True
    try:
        check_repository(
            lambda path: git_file(project, sha, path.as_posix()), value["components"]
        )
    except (OSError, ValueError, TypeError, subprocess.CalledProcessError):
        if target["environment"] != "development":
            raise
        repository_ready = False
    siblings = git_repository_siblings(lambda args: source(project, args), sha)
    results = check_project(checkout, siblings=siblings)
    passed, failures = static_checks(results, repository=repository_ready)
    proofs.update(passed)
    if "contracts" in passed:
        evidence["components"] = value["components"]
    evidence["stage"] = "PRE-06"
    if not scan_bundle(checkout):
        failures.add("SEC-01")
    else:
        proofs["secrets"] = "gitleaks"
    return sorted(failures)


def request_body(manifest, previous, failures, *, merge_only=False):
    """Render a versioned immutable request without changing legacy identities.

    The merge-only format is reserved for the new protocol. Its hash domain
    cannot be confused with a historical comment-and-merge authorization.
    """
    content = json.dumps(manifest, sort_keys=True, indent=2)
    identity = previous + "\n" + content
    if merge_only:
        identity = "platform-deployment/merge-only/v1\n" + identity
    digest = hashlib.sha256(identity.encode()).hexdigest()
    marker = f"{MARKER}{manifest['project_id']} {manifest['environment']} {digest} -->"
    status = "FAIL (" + ", ".join(failures) + ")" if failures else "PASS"
    approval = (
        ""
        if failures
        else f"\nAdministrador · `/approve-deployment {digest}` ou `/reject-deployment {digest}`\n"
    )
    body = (
        f"{marker}\n\n## Deployment · {manifest['environment']}\n\n"
        f"Versão administrativa anterior `{previous}`\n\n```json\n{content}\n```\n\n"
        f"Origem, estrutura, contratos, dependências e segredos · **{status}**\n\n"
        "Parsing nativo, runtime, autorizações independentes e aplicação · PENDENTES. "
        "A aprovação permite propor este manifesto por PR interno. Não concede recursos.\n"
        + approval
    )
    if merge_only:
        body = (
            f"{marker}\n\n## Deployment · {manifest['environment']}\n\n"
            f"Versão administrativa anterior `{previous}`\n\n```json\n{content}\n```\n\n"
            f"Origem, estrutura, contratos, dependências e segredos · **{status}**\n\n"
            "Protocolo de autorização · merge-only/v1.\n\n"
            "Parsing nativo, runtime, autorizações independentes e aplicação · PENDENTES. "
            "O merge administrativo do PR interno autoriza apenas este manifesto. "
            "Não concede recursos.\n"
        )
    return marker, digest, body


def reported_failures(body):
    match = re.search(r"· \*\*FAIL \(([A-Z0-9,-]+(?: [A-Z0-9,-]+)*)\)\*\*", body)
    return match[1].split(", ") if match else []


def decode_deployment_request(issue, *, allow_merge_only=False, allow_failed=False):
    """Read exact bot requests; legacy-only unless explicitly opted in.

    Parsing a proposal is not permission to promote it. The PR admission and
    protected-merge verifier must independently enforce the selected protocol.
    """
    if (issue.get("user") or {}).get("login") != BOT:
        raise ValueError("Untrusted deployment request")
    body = issue.get("body") or ""
    match = re.match(r"^<!-- platform-deployment ([a-z][a-z0-9-]{2,47}) (development|production) ([0-9a-f]{64}) -->", body)
    previous = re.search(r"\nVersão administrativa anterior `(initial|[0-9a-f]{40})`\n", body)
    if not match or not previous:
        raise ValueError("Invalid deployment request identity")
    parts = body.split("```json\n", 1)
    if len(parts) != 2 or "\n```" not in parts[1] or "pull_request" in issue:
        raise ValueError("Invalid deployment request body")
    manifest = validate_manifest(json.loads(parts[1].split("\n```", 1)[0]))
    failures = reported_failures(body) if allow_failed else []
    for merge_only in (False, True) if allow_merge_only else (False,):
        marker, digest, expected = request_body(
            manifest, previous[1], failures, merge_only=merge_only
        )
        if (manifest["project_id"], manifest["environment"], digest) == match.groups() and body == expected:
            return manifest, previous[1], marker, digest
    raise ValueError("Deployment request differs from the validated immutable proposal")


def mark_superseded(repo, issue, successor, reason):
    """Native issue bookkeeping only, preserving immutable body and approval history."""
    prefix = f"repos/{repo}/issues/{issue['number']}"
    fresh = gh("GET", prefix)
    if fresh["state"] != "open" or fresh.get("body") != issue.get("body"):
        return False
    if SUPERSEDED_LABEL not in {label["name"] for label in fresh.get("labels", [])}:
        gh("POST", prefix + "/labels", {"labels": [SUPERSEDED_LABEL]})
    body = (f"Pedido de deployment substituído por #{successor}. {reason} "
            "Não revoga aprovações, não altera manifestos nem declara esta versão aplicada.")
    publishers = {BOT, *authority()["administrators"]}
    if not any(c.get("body") == body and (c.get("user") or {}).get("login") in publishers
               for c in pages(prefix + "/comments")):
        gh("POST", prefix + "/comments", {"body": body})
    gh("PATCH", prefix, {"state": "closed", "state_reason": "not_planned"})
    return True


def retire_unapproved_deployments(repo, target, manifest, current_issue=None):
    """Retire only older never-approved requests on normal forward discovery."""
    if target.get("revision") or os.environ.get("GITHUB_EVENT_NAME") == "issue_comment":
        return []
    prefix = f"repos/{repo}"
    base = require_current_main(repo)
    checkout = {"repository_slug": target["repository"]}
    head = source(checkout, ["rev-parse", "origin/" + target["branch"]]).strip()
    if head != manifest["commit_sha"]:
        return []
    pulls = list(pages(prefix + "/pulls?state=all&base=main"))
    closed = []
    for issue in pages(prefix + "/issues?state=open&creator=github-actions%5Bbot%5D"):
        if "pull_request" in issue or issue["number"] == current_issue:
            continue
        try:
            old, previous, marker, digest = decode_deployment_request(issue, allow_merge_only=True, allow_failed=True)
        except (ValueError, KeyError, IndexError, TypeError):
            continue
        if any(old[k] != manifest[k] for k in ("project_id", "environment", "repository", "branch")):
            continue
        if old["commit_sha"] == head or not old["enabled"]:
            continue
        # A previous promotion, even a closed PR, stays outside this path.
        if any((pr.get("body") or "").startswith(marker) for pr in pulls):
            continue
        if not merge_only_request(old, previous, digest) and approval(prefix, issue, digest) is not None:
            continue
        try:
            source(checkout, ["merge-base", "--is-ancestor", old["commit_sha"], head])
        except (ValueError, OSError, subprocess.SubprocessError):
            continue
        if require_current_main(repo) != base:
            raise RuntimeError("Administrative snapshot changed during deployment reconciliation")
        if not merge_only_request(old, previous, digest) and approval(prefix, issue, digest) is not None:
            continue
        if any((pr.get("body") or "").startswith(marker) for pr in pages(prefix + "/pulls?state=all&base=main")):
            continue
        if current_issue is None:
            try:
                current_issue = verify_promotion(manifest)
            except ValueError:
                return closed
        if mark_superseded(repo, issue, current_issue, "Nova revisão validada na mesma branch; não havia decisão administrativa nem PR."):
            closed.append(issue["number"])
    return closed


def retire_applied_predecessors(repo, manifest, current_issue, *, pulls=None):
    """Only invoked after a native PASS receipt for the selected manifest.

    Historical merged promotions can never become current by replaying the old
    issue; rollback uses a new request bound to the new administrative parent.
    """
    prefix = f"repos/{repo}"
    folder = TARGETS[manifest["environment"]][1]
    path = f"projects/{folder}/{manifest['project_id']}.json"
    command = ["git", "-C", str(ROOT)]
    base = require_current_main(repo)
    history = subprocess.check_output(
        command + ["log", "--first-parent", "--format=%H", base, "--", path], text=True
    ).splitlines()
    if not history or json.loads(subprocess.check_output(
        command + ["show", base + ":" + path], text=True
    )) != manifest:
        return []
    if verify_promotion(manifest) != current_issue:
        raise ValueError("Verified deployment receipt differs from current administrative promotion")
    older = set(history[1:])
    candidates = {}
    scope = f"{MARKER}{manifest['project_id']} {manifest['environment']} "
    if pulls is None:
        pulls = pages(prefix + "/pulls?state=all&base=main")
    for pr in pulls:
        body = pr.get("body") or ""
        if not body.startswith(scope):
            continue
        if pr["state"] == "open" or (pr.get("merged_at") and pr.get("merge_commit_sha") in older):
            match = re.match(r"^<!-- platform-deployment [^\n]+ -->\n\nRefs #([1-9][0-9]*) ", body)
            if match:
                candidates[int(match[1])] = pr
    closed = []
    for number, brief in candidates.items():
        if number == current_issue:
            continue
        issue = gh("GET", f"{prefix}/issues/{number}")
        if issue.get("state") != "open":
            continue
        try:
            old, previous, marker, digest = decode_deployment_request(issue, allow_merge_only=True)
        except (ValueError, KeyError, IndexError, TypeError):
            continue
        if any(old[k] != manifest[k] for k in ("project_id", "environment", "repository", "branch")):
            continue
        pr = gh("GET", f"{prefix}/pulls/{brief['number']}")
        merge = pr.get("merge_commit_sha")
        if (not managed_proposal(pr) or pr["base"]["ref"] != "main"
            or (pr["head"].get("repo") or {}).get("full_name") != repo
            or pr.get("changed_files") != 1
            or not (pr.get("body") or "").startswith(marker + f"\n\nRefs #{number} ")):
            continue
        if pr["state"] == "open" and not pr.get("merged"):
            if not merge_only_request(old, previous, digest) or previous not in older | {"initial"}:
                continue
            # The rollout token can record supersession on the canonical issue.
            # CI maintenance closes the now-stale PR under its existing scope.
            reason = "O deployment sucessor foi verificado e a proposta anterior perdeu a revisão administrativa de base."
        else:
            if (merge not in older or not pr.get("merged")
                or (pr.get("merged_by") or {}).get("login") not in authority()["administrators"]):
                continue
            index = history.index(merge)
            if previous != (history[index + 1] if index + 1 < len(history) else "initial"):
                continue
            if json.loads(subprocess.check_output(command + ["show", merge + ":" + path], text=True)) != old:
                continue
            reason = "O manifesto sucessor foi aplicado e passou a verificação nativa; o manifesto anterior permanece no histórico Git."
        if require_current_main(repo) != base:
            raise RuntimeError("Administrative snapshot changed during deployment publication")
        if mark_superseded(repo, issue, current_issue, reason):
            closed.append(number)
    return closed


def approval(prefix, issue, digest):
    number = issue["number"]
    comments = list(pages(f"{prefix}/issues/{number}/comments"))

    def permission(actor):
        return gh("GET", f"{prefix}/collaborators/{actor}/permission")["permission"]

    return decision_comment(
        issue, {"request_sha256": digest}, comments, permission, suffix="-deployment"
    )


def verify_promotion(manifest):
    """The protected merge must match the manager request and its exact previous revision."""
    if manifest["environment"] == "conformance" or not manifest["enabled"]:
        return
    repo = authority()["repository"]
    prefix = "repos/" + repo
    folder = TARGETS[manifest["environment"]][1]
    path = f"projects/{folder}/{manifest['project_id']}.json"
    commits = subprocess.check_output(
        [
            "git",
            "-C",
            str(ROOT),
            "log",
            "--first-parent",
            "-2",
            "--format=%H",
            "origin/main",
            "--",
            path,
        ],
        text=True,
    ).splitlines()
    if not commits:
        raise ValueError("Missing deployment history")
    commit = commits[0]
    previous = commits[1] if len(commits) > 1 else "initial"
    for brief in gh("GET", f"{prefix}/commits/{commit}/pulls"):
        if not managed_proposal(brief) or brief["merge_commit_sha"] != commit:
            continue
        pr = gh("GET", f"{prefix}/pulls/{brief['number']}")
        match = re.match(r"^<!-- platform-deployment [^\n]+ -->\n\nRefs #([1-9][0-9]*) ", pr.get("body") or "")
        merger = pr.get("merged_by") or {}
        if (
            not match
            or not pr["merged"]
            or pr["base"]["ref"] != "main"
            or (pr["head"].get("repo") or {}).get("full_name") != repo
            or pr["changed_files"] != 1
            or merger.get("login") not in authority()["administrators"]
        ):
            continue
        number = int(match[1])
        issue = gh("GET", f"{prefix}/issues/{number}")
        try:
            requested, reviewed, marker, digest = decode_deployment_request(issue, allow_merge_only=True)
        except (ValueError, KeyError, TypeError):
            continue
        if (requested, reviewed) != (manifest, previous) or not pr["body"].startswith(marker):
            continue
        if not merge_only_request(manifest, previous, digest):
            decision = approval(prefix, issue, digest)
            if decision and decision["decision"] == "approve":
                return number
            continue
        if verified_merge_only(repo, pr, issue, commit, path, digest, manifest):
            return number
    raise ValueError("Missing approved manager deployment PR")


def verified_merge_only(repo, pr, issue, commit, path, digest, manifest):
    """Bind execution to the signed native merge of the canonical data-only PR."""
    prefix = f"repos/{repo}"
    merger = pr.get("merged_by") or {}
    branch = f"deployment/{manifest['environment']}/{manifest['project_id']}/{digest}"
    merged_at = pr.get("merged_at")
    if (
        not merged_at or pr.get("merge_commit_sha") != commit
        or not managed_proposal(pr) or merger.get("type") != "User"
        or not re.fullmatch(re.escape(branch) + r"-[0-9a-f]{8}", pr["head"]["ref"])
        or (pr["base"].get("repo") or {}).get("full_name") != repo
        or gh("GET", f"{prefix}/collaborators/{merger['login']}/permission").get("permission") != "admin"
        or not gh("GET", prefix + "/branches/main").get("protected")
        or not gh("GET", f"{prefix}/git/commits/{commit}").get("verification", {}).get("verified")
    ):
        return False
    if (closed_before(repo, pr["number"], merged_at, merge=commit, api=gh)
        or closed_before(repo, issue["number"], merged_at, api=gh)):
        return False
    command = ["git", "-C", str(ROOT)]
    changed = subprocess.check_output(command + ["diff", "--name-only", commit + "^1", commit], text=True)
    if changed.splitlines() != [path]:
        return False
    entry = subprocess.check_output(command + ["ls-tree", commit, "--", path], text=True)
    if not entry.startswith("100644 blob "):
        return False
    contents = subprocess.check_output(command + ["show", f"{commit}:{path}"], text=True)
    return json.loads(contents) == manifest


def find_request(repo, manifest, previous):
    identities = {request_body(manifest, previous, [], merge_only=mode)[0]: mode for mode in (False, True)}
    found = []
    for issue in pages(f"repos/{repo}/issues?state=all&creator=github-actions%5Bbot%5D"):
        if "pull_request" in issue or (issue.get("user") or {}).get("login") != BOT:
            continue
        marker = (issue.get("body") or "").split("\n", 1)[0]
        if marker in identities:
            found.append((issue, identities[marker]))
    if len(found) > 1:
        raise ValueError("Ambiguous deployment request identity")
    return found[0] if found else (None, True)


def reconcile_request(repo, target, manifest, previous, failures, *, request=None, matrix=None, validation_key=None):
    issue, merge_only = request if request is not None else find_request(repo, manifest, previous)
    marker, digest, body = request_body(manifest, previous, failures, merge_only=merge_only)
    prefix = "repos/" + repo
    title = f"Deployment {target['id']} / {target['environment']} / {manifest['commit_sha'][:12]}"
    if os.environ.get("GITHUB_EVENT_NAME") == "issue_comment":
        event = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text())
        if merge_only or not issue or issue["number"] != event["issue"]["number"]:
            return {"status": "STALE_REQUEST"}
    if not issue:
        issue = gh("POST", prefix + "/issues", {"title": title, "body": body})
    if merge_only:
        if matrix is not None and issue["state"] == "open":
            publish_report(repo, issue["number"], matrix, candidate_key=validation_key if not failures else None)
        return propose_merge_only(repo, target, manifest, previous, failures, issue, title)
    if issue["body"] != body:
        raise ValueError(
            "Ambiguous, edited or changed request. Administrative review required."
        )
    number = issue["number"]
    if (not failures and issue["state"] == "closed"
        and any(v["name"] == "request-lifecycle:superseded" for v in issue.get("labels", []))
        and os.environ.get("GITHUB_EVENT_NAME") != "issue_comment"):
        # A reverted source head can become current again. Restore the original
        # immutable request rather than creating duplicate approval identities.
        gh("DELETE", prefix + f"/issues/{number}/labels/request-lifecycle:superseded")
        issue = gh("PATCH", prefix + f"/issues/{number}", {"state": "open"})
    if failures or issue["state"] != "open":
        return {"status": "BLOCKED", "issue": number}
    decision = approval(prefix, issue, digest)
    if not decision or decision["decision"] != "approve":
        return {"status": "NOT_APPROVED", "issue": number}
    branch = f"deployment/{target['environment']}/{target['id']}/{digest}"
    for pr in pages(prefix + "/pulls?state=all&base=main"):
        if (
            managed_proposal(pr)
            and pr["head"]["ref"].startswith(branch + "-")
            and pr["head"]["repo"]
            and pr["head"]["repo"]["full_name"] == repo
        ):
            return {
                "status": "EXISTING_PR",
                "number": pr["number"],
                "state": pr["state"],
            }
    pr_body = (
        f"{marker}\n\nRefs #{number} · aprovação administrativa "
        f"[{decision['approved_by']}](https://github.com/{repo}/issues/{number}#issuecomment-{decision['comment_id']})\n\n"
        "Apenas manifesto. Preservar revisão, CI e gates de recursos antes da aplicação."
    )
    return verified_pr(repo, branch, target["path"], manifest, title, pr_body)


def propose_merge_only(repo, target, manifest, previous, failures, issue, title):
    marker, digest, passed = request_body(manifest, previous, [], merge_only=True)
    number = issue["number"]
    result = {"issue": number}
    prefix = f"repos/{repo}"
    branch = f"deployment/{target['environment']}/{target['id']}/{digest}"
    if issue["state"] != "open" or closed_before(repo, number, api=gh):
        return result | {"status": "CANCELLED"}
    for pr in pages(prefix + "/pulls?state=all&base=main"):
        if (managed_proposal(pr)
            and re.fullmatch(re.escape(branch) + r"-[0-9a-f]{8}", pr["head"]["ref"])
            and (pr["head"].get("repo") or {}).get("full_name") == repo):
            if pr.get("merged_at"):
                status = "EXISTING_PR"
            elif pr["state"] == "closed" or closed_before(repo, pr["number"], api=gh):
                status = "REJECTED"
            else:
                status = "EXISTING_PR"
            return result | {"status": status, "number": pr["number"], "state": pr["state"]}
    if failures:
        return result | {"status": "INVALID"}
    if issue["body"] != passed:
        # The bot can promote a canonical FAIL report to PASS after validator
        # inputs change. Preserve the same issue and immutable request identity.
        prior_failures = reported_failures(issue["body"])
        if not prior_failures or issue["body"] != request_body(manifest, previous, prior_failures, merge_only=True)[2]:
            raise ValueError("Edited deployment request requires administrative review")
        path = f"{prefix}/issues/{number}"
        if gh("GET", path)["body"] != issue["body"]:
            raise ValueError("Deployment request changed during reconciliation")
        gh("PATCH", path, {"body": passed})
    pr_body = (
        f"{marker}\n\nRefs #{number} · merge-only/v1\n\n"
        "A decisão aplica-se ao manifesto deste PR. Para rejeitar, feche o PR sem merge."
    )
    return result | verified_pr(repo, branch, target["path"], manifest, title, pr_body)


def can_request_reactivation(repo, target, manifest, current, previous):
    if current | {"enabled": True} != manifest or not previous or previous == "initial":
        return False
    event_name = os.environ.get("GITHUB_EVENT_NAME")
    if event_name == "workflow_dispatch" and target.get("reactivate"):
        actor = os.environ.get("GITHUB_ACTOR")
        return actor in authority()["administrators"] and (
            gh("GET", f"repos/{repo}/collaborators/{actor}/permission")["permission"] == "admin"
        )
    if event_name == "issue_comment":
        event = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text())
        try:
            requested, reviewed, _, _ = decode_deployment_request(event["issue"])
        except (ValueError, KeyError, TypeError, IndexError):
            return False
        # A request issued before the disabling merge cannot enable it again.
        return requested == manifest and reviewed == previous
    return False


def candidate_key(manifest, revision):
    """The preliminary data checks depend on the source SHA and reviewed tools."""
    records = subprocess.check_output(
        ["git", "-C", str(ROOT), "ls-tree", "-r", revision, "--", "scripts", "validation",
         "contracts", "policies", "templates", "runtime", "infrastructure", ".gitleaks.toml",
         ".github/workflows/request-deployment.yml"], text=True,
    ).splitlines()
    inputs = [row for row in records if "\tpolicies/approvals/" not in row]
    return hashlib.sha256(json.dumps([manifest, inputs], sort_keys=True).encode()).hexdigest()


def candidate_passed(repo, number, key, *, api=None):
    marker = f"<!-- deployment-candidate-pass {key} -->\n"
    return any((comment.get("user") or {}).get("login") == BOT
               and (comment.get("body") or "").startswith(marker)
               for comment in pages(f"repos/{repo}/issues/{number}/comments", api=api))


def process(target):
    repo = authority()["repository"]
    if (
        os.environ.get("GITHUB_ACTIONS") != "true"
        or os.environ.get("GITHUB_REF") != "refs/heads/main"
    ):
        raise ValueError("Manager main required")
    main = gh("GET", f"repos/{repo}/branches/main")
    revision=subprocess.check_output(['git','-C',str(ROOT),'rev-parse','HEAD'],text=True).strip()
    if not main["protected"]:raise ValueError("Unprotected main")
    if main["commit"]["sha"] != revision:
        from approval_registry import StaleAdministrativeSnapshot
        raise StaleAdministrativeSnapshot('Stale administrative deployment request')
    require_current_main(repo)
    if target.get("revision") and os.environ.get("GITHUB_EVENT_NAME") == "workflow_dispatch":
        actor = os.environ.get("GITHUB_ACTOR")
        if actor not in authority()["administrators"] or gh(
            "GET", f"repos/{repo}/collaborators/{actor}/permission"
        )["permission"] != "admin":
            raise ValueError("An administrator must select a pinned rollback or reactivation")
    checkout = Path(os.environ["RESOURCE_SOURCE_REPOSITORY"])
    sha = source(
        {"repository_slug": target["repository"]}, ["rev-parse", "HEAD"]
    ).strip()
    manifest = {
        "contract_version": 1,
        "project_id": target["id"],
        "repository": target["repository"],
        "branch": target["branch"],
        "environment": target["environment"],
        "commit_sha": sha,
        "bundle_path": "airflow",
        "enabled": True,
    }
    Draft202012Validator(
        json.loads((ROOT / "contracts/v1/deployment.schema.json").read_text())
    ).validate(manifest)
    if (ROOT / "projects" / (target["id"] + ".json")).exists():
        return {"status": "LEGACY_MIGRATION_REQUIRED"}
    path = ROOT / target["path"]
    current = json.loads(path.read_text()) if path.exists() else None
    disabled = current is not None and not current["enabled"]
    if target.get("reactivate") and not disabled:
        raise ValueError("Reactivation requires a disabled manifest")
    if current == manifest:
        return record_supersession(repo, target, manifest, {"status": "UNCHANGED"})
    if disabled and not (
        target.get("reactivate") or os.environ.get("GITHUB_EVENT_NAME") == "issue_comment"
    ):
        return {"status": "DISABLED"}
    previous = (
        subprocess.check_output(
            [
                "git",
                "-C",
                str(ROOT),
                "log",
                "--first-parent",
                "-1",
                "--format=%H",
                "HEAD",
                "--",
                target["path"],
            ],
            text=True,
        ).strip()
        or "initial"
    )
    if disabled and not can_request_reactivation(repo, target, manifest, current, previous):
        if target.get("reactivate"):
            raise ValueError("Reactivation requires an administrator and the exact disabled manifest")
        return {"status": "DISABLED"}
    request = find_request(repo, manifest, previous)
    issue, merge_only = request
    if os.environ.get("GITHUB_EVENT_NAME") == "issue_comment" and merge_only:
        return {"status": "STALE_REQUEST"}
    if merge_only and issue and issue["state"] != "open":
        return {"status": "CANCELLED", "issue": issue["number"]}
    key = candidate_key(manifest, revision)
    if issue and candidate_passed(repo, issue["number"], key):
        validate_source_revision(target, manifest)
        require_current_main(repo)
        result = reconcile_request(repo, target, manifest, previous, [], request=request)
        if result["status"] in {"OPENED_PR", "EXISTING_PR", "NOT_APPROVED"} and result.get("issue"):
            record_supersession(repo, target, manifest, result)
        return result | {"candidate_validation": "REUSED"}
    evidence = {}
    try:
        failures = validate_candidate(target, checkout, manifest, evidence)
    except (
        OSError,
        ValueError,
        TypeError,
        KeyError,
        subprocess.SubprocessError,
        AttributeError,
        yaml.YAMLError,
    ):
        failures = [evidence.get("stage", "SOURCE")]
    require_current_main(repo)
    matrix = report(
        manifest,
        evidence.get("components"),
        evidence.get("proofs", {}),
        revision=revision,
        run=os.environ["GITHUB_RUN_ID"],
        failures=failures,
        pending={"PRE-11", "PRE-12"},
        fingerprint=previous,
    )
    summary(matrix)
    result = reconcile_request(repo, target, manifest, previous, failures, request=request,
                               matrix=matrix, validation_key=key)
    if not failures and result.get("issue") and result["status"] in {"OPENED_PR", "EXISTING_PR", "NOT_APPROVED"}:
        record_supersession(repo, target, manifest, result)
    if not merge_only and result.get("issue") and result["status"] in {
        "REQUESTED",
        "INVALID",
        "NOT_APPROVED",
        "BLOCKED",
    }:
        publish_report(repo, result["issue"], matrix, candidate_key=key if not failures else None)
    return result


def record_supersession(repo, target, manifest, result):
    retired = retire_unapproved_deployments(repo, target, manifest, result.get("issue"))
    if retired:
        result["historical_deployments_closed"] = retired
        gh("POST", f"repos/{repo}/dispatches", {"event_type": "issue-organization"})
    return result


def summary(matrix):
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as out:
            print(markdown(matrix), file=out)


def publish_report(repo, number, matrix, *, candidate_key=None, rollout=None):
    # Keep mutable evidence outside the immutable approval body. A comment
    # cannot authorize anything. Retain one durable record per distinct result.
    prefix = f"repos/{repo}/issues/{number}/comments"
    payload = json.dumps(matrix, sort_keys=True, separators=(",", ":"))
    identity = matrix | {"run": None}
    if rollout:
        identity["rollout"] = rollout
    digest = hashlib.sha256(json.dumps(identity, sort_keys=True).encode()).hexdigest()
    marker = f"<!-- deployment-matrix {digest} -->"
    if candidate_key:
        marker = f"<!-- deployment-candidate-pass {candidate_key} -->\n{marker}"
    if any(c["user"]["login"] == BOT and (c["body"] or "").startswith(marker) for c in pages(prefix)):
        return
    rollout_summary = ""
    if rollout:
        status = rollout["status"]
        if status not in ROLLOUT_STATUS:
            raise ValueError("Unknown deployment rollout status")
        reason = rollout.get("reason", "")
        if (
            reason and reason not in ("EXECUTION_PROFILE_NOT_PROVISIONED", DbtPostgresMetadataNotProvisioned.code)
            and not re.fullmatch(r"SOURCE_[A-Z_]+", reason)
        ):
            raise ValueError("Unknown deployment rollout reason")
        reason_display = f" · `{reason}`" if reason else ""
        rollout_summary = f"<!-- deployment-rollout {status} -->\n\nRollout · {ROLLOUT_STATUS[status]}{reason_display}\n\n"
    body = f"{marker}\n{rollout_summary}{markdown(matrix)}\n<details><summary>JSON</summary>\n\n```json\n{payload}\n```\n</details>"
    gh("POST", prefix, {"body": body})
