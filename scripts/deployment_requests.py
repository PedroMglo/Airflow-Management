"""Manager-only pull discovery. Reuse the eight-field manifest and verified PR path."""

import hashlib
import json
import os
import re
import subprocess
from pathlib import Path

import yaml
from jsonschema import Draft202012Validator
from open_authorization_pr import require_current_main, verified_pr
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
from validation.standard import check_repository

BOT = "github-actions[bot]"
TARGETS = {"development": ("air-dev", "dev"), "production": ("main", "prd")}
MARKER = "<!-- platform-deployment "


def targets(bindings, selected="", environment=""):
    entries = []
    for project, binding in bindings.items():
        if selected and selected != project:
            continue
        for env in binding.get("deployment_environments", []):
            if environment and env != environment:
                continue
            repo = binding["repository_slug"]
            secret = binding["source_key_secret"]
            if (
                not re.fullmatch("[a-z][a-z0-9-]{2,47}", project)
                or not re.fullmatch("[A-Za-z0-9-]+/[A-Za-z0-9_.-]+", repo)
                or not re.fullmatch("[A-Z][A-Z0-9_]+", secret)
                or env not in TARGETS
            ):
                raise ValueError("Invalid administrative registration")
            branch, folder = TARGETS[env]
            entry = {
                "id": project,
                "repository": repo,
                "environment": env,
                "branch": branch,
                "source_key_secret": secret,
                "path": f"projects/{folder}/{project}.json",
            }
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


def validate_candidate(target, checkout, manifest, evidence=None):
    """Check only immutable data on the hosted runner. Never import consumer code."""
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
    check_repository(
        lambda path: git_file(project, sha, path.as_posix()), value["components"]
    )
    roots = source(project, ["ls-tree", "--name-only", "-z", sha]).split("\0")
    siblings = {Path(name).stem for name in roots if name and name != "airflow"}
    results = check_project(checkout, siblings=siblings)
    passed, failures = static_checks(results, repository=True)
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


def decode_deployment_request(issue, *, allow_merge_only=False):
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
    manifest = json.loads(body.split("```json\n", 1)[1].split("\n```", 1)[0])
    from deployments import validate_manifest
    validate_manifest(manifest)
    for merge_only in (False, True) if allow_merge_only else (False,):
        marker, digest, expected = request_body(
            manifest, previous[1], [], merge_only=merge_only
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
    label = "request-lifecycle:superseded"
    gh("POST", prefix + "/labels", {"labels": [label]})
    gh("POST", prefix + "/comments", {"body":
        f"Pedido de deployment substituído por #{successor}. {reason} "
        "Não revoga aprovações, não altera manifestos nem declara esta versão aplicada."})
    gh("PATCH", prefix, {"state": "closed", "state_reason": "not_planned"})
    return True


def retire_unapproved_deployments(repo, target, manifest, current_issue):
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
            old, _, marker, digest = decode_deployment_request(issue)
        except (ValueError, KeyError, IndexError, TypeError):
            continue
        if any(old[k] != manifest[k] for k in ("project_id", "environment", "repository", "branch")):
            continue
        if old["commit_sha"] == head or not old["enabled"]:
            continue
        # A previous promotion, even a closed PR, stays outside this path.
        if any((pr.get("body") or "").startswith(marker) for pr in pulls):
            continue
        if approval(prefix, issue, digest) is not None:
            continue
        try:
            source(checkout, ["merge-base", "--is-ancestor", old["commit_sha"], head])
        except (ValueError, OSError, subprocess.SubprocessError):
            continue
        if require_current_main(repo) != base:
            raise RuntimeError("Administrative snapshot changed during deployment reconciliation")
        if approval(prefix, issue, digest) is not None:
            continue
        if any((pr.get("body") or "").startswith(marker) for pr in pages(prefix + "/pulls?state=all&base=main")):
            continue
        if mark_superseded(repo, issue, current_issue, "Nova revisão validada na mesma branch; não havia decisão administrativa nem PR."):
            closed.append(issue["number"])
    return closed


def retire_applied_predecessors(repo, manifest, current_issue):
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
    if not older:
        return []
    candidates = {}
    for pr in pages(prefix + "/pulls?state=closed&base=main"):
        if pr.get("merged_at") and pr.get("merge_commit_sha") in older:
            match = re.match(r"^<!-- platform-deployment [^\n]+ -->\n\nRefs #([1-9][0-9]*) ", pr.get("body") or "")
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
            old, previous, marker, _ = decode_deployment_request(issue)
        except (ValueError, KeyError, IndexError, TypeError):
            continue
        if any(old[k] != manifest[k] for k in ("project_id", "environment", "repository", "branch")):
            continue
        pr = gh("GET", f"{prefix}/pulls/{brief['number']}")
        merge = pr.get("merge_commit_sha")
        if (merge not in older or not pr.get("merged") or pr["user"]["login"] != BOT
            or pr["base"]["ref"] != "main" or (pr["head"].get("repo") or {}).get("full_name") != repo
            or pr.get("changed_files") != 1 or (pr.get("merged_by") or {}).get("login") not in authority()["administrators"]
            or not (pr.get("body") or "").startswith(marker + f"\n\nRefs #{number} ")):
            continue
        index = history.index(merge)
        if previous != (history[index + 1] if index + 1 < len(history) else "initial"):
            continue
        if json.loads(subprocess.check_output(command + ["show", merge + ":" + path], text=True)) != old:
            continue
        if require_current_main(repo) != base:
            raise RuntimeError("Administrative snapshot changed during deployment publication")
        if mark_superseded(repo, issue, current_issue, "O manifesto sucessor foi aplicado e passou a verificação nativa; o manifesto anterior permanece no histórico Git."):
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
    marker, digest, body = request_body(manifest, previous, [])
    for brief in gh("GET", f"{prefix}/commits/{commit}/pulls"):
        if brief["user"]["login"] != BOT or brief["merge_commit_sha"] != commit:
            continue
        pr = gh("GET", f"{prefix}/pulls/{brief['number']}")
        match = re.match(
            re.escape(marker) + r"\n\nRefs #([0-9]+) ", pr.get("body") or ""
        )
        if (
            not match
            or not pr["merged"]
            or pr["base"]["ref"] != "main"
            or pr["head"]["repo"]["full_name"] != repo
            or pr["changed_files"] != 1
            or pr["merged_by"]["login"] not in authority()["administrators"]
        ):
            continue
        issue = gh("GET", prefix + "/issues/" + match[1])
        if issue["user"]["login"] == BOT and issue["body"] == body:
            decision = approval(prefix, issue, digest)
            if decision and decision["decision"] == "approve":
                return int(match[1])
    raise ValueError("Missing approved manager deployment PR")


def reconcile_request(repo, target, manifest, previous, failures):
    marker, digest, body = request_body(manifest, previous, failures)
    prefix = "repos/" + repo
    matches = [
        i
        for i in pages(prefix + "/issues?state=all&creator=github-actions%5Bbot%5D")
        if "pull_request" not in i
        and i["user"]["login"] == BOT
        and (i.get("body") or "").startswith(marker)
    ]
    title = f"Deployment {target['id']} / {target['environment']} / {manifest['commit_sha'][:12]}"
    if os.environ.get("GITHUB_EVENT_NAME") == "issue_comment":
        event = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_text())
        if not matches or matches[0]["number"] != event["issue"]["number"]:
            return {"status": "STALE_REQUEST"}
    if not matches:
        issue = gh("POST", prefix + "/issues", {"title": title, "body": body})
        return {
            "status": "INVALID" if failures else "REQUESTED",
            "issue": issue["number"],
        }
    if len(matches) != 1 or matches[0]["body"] != body:
        raise ValueError(
            "Ambiguous, edited or changed request. Administrative review required."
        )
    issue = matches[0]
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
            pr["user"]["login"] == BOT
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
    return verified_pr(
        repo, branch, target["path"], manifest, title, pr_body, mode="validate"
    )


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


def process(target):
    repo = authority()["repository"]
    if (
        os.environ.get("GITHUB_ACTIONS") != "true"
        or os.environ.get("GITHUB_REF") != "refs/heads/main"
    ):
        raise ValueError("Manager main required")
    main = gh("GET", f"repos/{repo}/branches/main")
    if not main["protected"] or main["commit"]["sha"] != os.environ["GITHUB_SHA"]:
        raise ValueError("Stale or unprotected main")
    require_current_main(repo)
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
        return {"status": "UNCHANGED"}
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
        revision=os.environ["GITHUB_SHA"],
        run=os.environ["GITHUB_RUN_ID"],
        failures=failures,
        pending={"PRE-11", "PRE-12"},
        fingerprint=previous,
    )
    summary(matrix)
    result = reconcile_request(repo, target, manifest, previous, failures)
    if not failures and result.get("issue") and result["status"] in {"REQUESTED", "NOT_APPROVED"}:
        retired = retire_unapproved_deployments(repo, target, manifest, result["issue"])
        if retired:
            result["historical_deployments_closed"] = retired
            gh("POST", f"repos/{repo}/dispatches", {"event_type": "issue-organization"})
    if result.get("issue") and result["status"] in {
        "REQUESTED",
        "INVALID",
        "NOT_APPROVED",
        "BLOCKED",
    }:
        publish_report(repo, result["issue"], matrix)
    return result


def summary(matrix):
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as out:
            print(markdown(matrix), file=out)


def publish_report(repo, number, matrix):
    # Keep mutable evidence outside the immutable approval body. A comment
    # cannot authorize anything. Retain one durable record per distinct result.
    prefix = f"repos/{repo}/issues/{number}/comments"
    payload = json.dumps(matrix, sort_keys=True, separators=(",", ":"))
    digest = hashlib.sha256(
        json.dumps(matrix | {"run": None}, sort_keys=True).encode()
    ).hexdigest()
    marker = f"<!-- deployment-matrix {digest} -->"
    if any(
        c["user"]["login"] == BOT and (c["body"] or "").startswith(marker)
        for c in pages(prefix)
    ):
        return
    body = f"{marker}\n{markdown(matrix)}\n<details><summary>JSON</summary>\n\n```json\n{payload}\n```\n</details>"
    gh("POST", prefix, {"body": body})
