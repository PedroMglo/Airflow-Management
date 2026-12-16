"""Administrative workflow entry points. No registration, grants or deployment."""

import base64
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path
from urllib.error import HTTPError

from deployment_requests import TARGETS, targets
from reconcile_workflow import bundle_tree, verify_snapshot
from resource_requests import ROOT, authority, gh

from validation import __version__
from validation.consumer_standard import (
    MANIFEST,
    harness_installed,
    propose,
    read_manifest,
    render,
    safe_path,
)


def authorize(mode):
    policy = authority()
    repo = policy["repository"]
    env = os.environ
    if (
        env["GITHUB_EVENT_NAME"] != "workflow_dispatch"
        or env["GITHUB_REPOSITORY"] != repo
        or env["GITHUB_REF"] != "refs/heads/main"
        or env["GITHUB_REF_PROTECTED"] != "true"
        or gh("GET", f"repos/{repo}/git/ref/heads/main")["object"]["sha"]
        != env["GITHUB_SHA"]
    ):
        raise ValueError("Current protected manager main required")
    for actor in {env["GITHUB_ACTOR"], env["GITHUB_TRIGGERING_ACTOR"]}:
        if (
            actor not in policy["administrators"]
            or gh("GET", f"repos/{repo}/collaborators/{actor}/permission")["permission"]
            != "admin"
        ):
            raise ValueError("Authorized administrator required")
    project = env["PROJECT_ID"]
    bindings = json.loads((ROOT / "policies/project-bindings.json").read_text())[
        "projects"
    ]
    if mode == "bootstrap":
        owner, name = env["CONSUMER_ORG"], env["REPOSITORY_NAME"]
        if not re.fullmatch("[a-z][a-z0-9-]{2,47}", project) or project in bindings:
            raise ValueError("New project ID required")
        if not re.fullmatch("[a-zA-Z0-9-]{3,39}", owner) or not re.fullmatch(
            "[a-zA-Z0-9][a-zA-Z0-9_.-]{2,99}", name
        ):
            raise ValueError("Invalid organization or repository")
        output = {"repository": f"{owner}/{name}"}
        if output["repository"].lower() in {v["repository_slug"].lower() for v in bindings.values()}:
            raise ValueError("Repository already registered")
    else:
        if not project or env["TARGET_ENVIRONMENT"] not in TARGETS:
            raise ValueError("Explicit registration required")
        (output,) = targets(bindings, project, env["TARGET_ENVIRONMENT"])
        owner, name = output["repository"].split("/")
    if output["repository"].lower() == repo.lower() or name in (".", ".."):
        raise ValueError("Consumer repository required")
    return output | {"owner": owner, "name": name}


def optional(endpoint):
    try:
        return gh("GET", endpoint)
    except HTTPError as exc:
        if exc.code != 404:
            raise
        return None


def commit_tree(api, base, changes, title):
    entries = [
        {
            "path": str(path),
            "type": "blob",
            "mode": "100644",
            "content": data.decode("utf-8"),
        }
        for path, data in changes.items()
    ]
    tree = gh(
        "POST",
        api + "/git/trees",
        {"base_tree": base["commit"]["tree"]["sha"], "tree": entries},
    )
    result = gh(
        "POST",
        api + "/git/commits",
        {"message": title, "tree": tree["sha"], "parents": [base["sha"]]},
    )
    if not result["verification"]["verified"]:
        raise ValueError("Unverified GitHub App commit. No ref published")
    return result


def blob_id(data):
    return hashlib.sha1(
        f"blob {len(data)}\0".encode() + data, usedforsecurity=False
    ).hexdigest()


def check_tree(api, commit, expected):
    tree = gh(
        "GET", api + "/git/trees/" + commit["commit"]["tree"]["sha"] + "?recursive=1"
    )
    actual = {
        entry["path"]: (entry["mode"], entry["sha"])
        for entry in tree["tree"]
        if entry["type"] != "tree"
    }
    if tree["truncated"] or actual != {
        str(k): ("100644", blob_id(v)) for k, v in expected.items()
    }:
        raise ValueError("Repository content changed. Refusing to resume")


RULESETS_PLAN_ERROR = "Upgrade to GitHub Pro or make this repository public to enable this feature."
RULESETS_DOC = "https://docs.github.com/rest/repos/rules#get-all-repository-rulesets"


def private_ruleset_exception(project, repo):
    policy = json.loads((ROOT / "policies/github-security.json").read_text())
    return policy.get("private_bootstrap_ruleset_exceptions", {}).get(project) == repo


def rulesets_unavailable_for_plan(error):
    if error.code != 403:
        return False
    try:
        body = json.loads(error.read(4096))
    except (ValueError, UnicodeError):
        return False
    return (
        isinstance(body, dict)
        and body.get("message") == RULESETS_PLAN_ERROR
        and body.get("documentation_url") == RULESETS_DOC
    )


def protect(api, *, allow_plan_limitation=False):
    # Additive ruleset. Never PUT over existing protections or grant bypass.
    rules = {
        "name": "Airflow consumer branches",
        "target": "branch",
        "enforcement": "active",
        "conditions": {
            "ref_name": {
                "include": ["refs/heads/main", "refs/heads/air-dev"],
                "exclude": [],
            }
        },
        "rules": [
            {"type": t} for t in ("deletion", "non_fast_forward", "required_signatures")
        ]
        + [
            {
                "type": "pull_request",
                "parameters": {
                    "required_approving_review_count": 1,
                    "dismiss_stale_reviews_on_push": True,
                    "require_code_owner_review": False,
                    "require_last_push_approval": True,
                    "required_review_thread_resolution": True,
                },
            }
        ],
    }
    try:
        entries = gh("GET", api + "/rulesets?includes_parents=false&per_page=100")
    except HTTPError as error:
        if allow_plan_limitation and rulesets_unavailable_for_plan(error):
            return "UNAVAILABLE_GITHUB_PLAN"
        raise
    if len(entries) >= 100:
        raise ValueError("Review ruleset inventory before continuing")
    matches = [r for r in entries if r["name"] == rules["name"]]
    if not matches:
        gh("POST", api + "/rulesets", rules)
    else:
        detail = gh("GET", api + "/rulesets/" + str(matches[0]["id"]))
        if (
            len(matches) != 1
            or detail.get("bypass_actors")
            or detail["enforcement"] != "active"
            or detail["conditions"] != rules["conditions"]
            or not all(
                any(
                    item["type"] == r["type"]
                    and item.get("parameters", {}).items()
                    >= r.get("parameters", {}).items()
                    for item in detail["rules"]
                )
                for r in rules["rules"]
            )
        ):
            raise ValueError("Review existing protections. No changes made")
    return "CONFIGURED"


def validate_app_scope(repo, *, bootstrap=False):
    """A dedicated installation must not have manager access; update is target-only."""
    manager=authority()["repository"].lower()
    seen=set()
    page=1
    while True:
        response=gh("GET",f"installation/repositories?per_page=100&page={page}")
        values=response["repositories"]
        seen.update(v["full_name"].lower() for v in values)
        if len(values)<100:break
        page+=1
    if manager in seen:
        raise ValueError("Consumer App installation includes the manager")
    if not bootstrap and seen!={repo.lower()}:
        raise ValueError("Update token must be restricted to the registered consumer")


OWNER_PREPARATION = b"\n<!-- Airflow-Management: repository prepared by its owner -->\n"


def bootstrap(repo, project, description, components, bot, *, dry_run=False, prepared_seed=None):
    if prepared_seed is not None and not re.fullmatch(r"[a-f0-9]{40}", prepared_seed):
        raise ValueError("An exact prepared seed SHA is required")
    defaults = {}
    with tempfile.TemporaryDirectory() as temp:
        for environment, (branch, _) in TARGETS.items():
            defaults[branch] = render(
                project, repo, environment, components, description, include_harness=True
            )
            propose(Path(temp) / branch, defaults[branch], apply=True)
    if dry_run:
        return {"status":"PLAN","repository":repo,"branches":{k:len(v) for k,v in defaults.items()},"standard":__version__}
    owner, name = repo.split("/")
    api = "repos/" + repo
    existing = optional(api)
    if prepared_seed and existing is None:
        raise ValueError("The prepared private repository is outside this installation")
    account = gh("GET",f"users/{owner}") if not existing else None
    if account is not None and (account.get("login","").lower()!=owner.lower() or account.get("type") not in ("User","Organization")):
        raise ValueError("Unexpected repository owner")
    endpoint = "user/repos" if account and account["type"]=="User" else f"orgs/{owner}/repos"
    info = existing or gh(
        "POST",
        endpoint,
        {"name": name, "private": True, "auto_init": False, "description": description},
    )
    if (
        info["full_name"] != repo
        or not info["private"]
        or info["default_branch"] != "main"
        or info["fork"]
        or info["archived"]
    ):
        raise ValueError(
            "Expected private, independent repository with main as default"
        )
    marker = f"Consumer {info['id']} / {project} / {__version__}"
    owner_marker = f"Consumer {info['id']} / {project} / seed {__version__}"
    readme = Path("README.md")
    if not existing:
        gh(
            "PUT",
            api + "/contents/README.md",
            {
                "message": marker + " / seed",
                "content": base64.b64encode(defaults["main"][readme]).decode(),
            },
        )

    def owned(branch):
        head = gh("GET", api + "/commits/heads/" + branch)
        author = (head.get("author") or {}).get("login")
        message = head["commit"]["message"]
        app_seed = author == bot and message in [marker + " / " + branch, marker + " / seed"]
        owner_seed = (
            branch == "main" and prepared_seed is not None and head["sha"] == prepared_seed
            and message == owner_marker and author in authority()["administrators"]
        )
        if not head["commit"]["verification"]["verified"] or not (app_seed or owner_seed):
            raise ValueError("Not a verified bootstrap. Existing repository left intact")
        return head

    main = owned("main")
    message = main["commit"]["message"]
    if message == owner_marker:
        if len(main["parents"]) != 1 or optional(api + "/git/ref/heads/air-dev"):
            raise ValueError("Prepared repository must contain only the initial seed on main")
        parent = gh("GET", api + "/commits/" + main["parents"][0]["sha"])
        if parent["parents"]:
            raise ValueError("Prepared seed must directly follow the initial README")
        check_tree(api, parent, {readme: defaults["main"][readme]})
        check_tree(api, main, {readme: defaults["main"][readme] + OWNER_PREPARATION})
    elif message == marker + " / seed":
        if main["parents"]:
            raise ValueError("Expected initial seed only")
        check_tree(api, main, {readme: defaults["main"][readme]})
    if message in (owner_marker, marker + " / seed"):
        commit = commit_tree(api, main, defaults["main"], marker + " / main")
        gh(
            "PATCH",
            api + "/git/refs/heads/main",
            {"sha": commit["sha"], "force": False},
        )
        main = owned("main")
    check_tree(api, main, defaults["main"])
    if not optional(api + "/git/ref/heads/air-dev"):
        commit = commit_tree(
            api, main, {MANIFEST: defaults["air-dev"][MANIFEST]}, marker + " / air-dev"
        )
        gh(
            "POST",
            api + "/git/refs",
            {"ref": "refs/heads/air-dev", "sha": commit["sha"]},
        )
    dev = owned("air-dev")
    if [p["sha"] for p in dev["parents"]] != [main["sha"]]:
        raise ValueError("Unexpected development branch parent")
    check_tree(api, dev, defaults["air-dev"])
    allow_plan_limitation = (
        info.get("visibility") == "private"
        and info.get("owner", {}).get("type") == "Organization"
        and private_ruleset_exception(project, repo)
    )
    protection = protect(api, allow_plan_limitation=allow_plan_limitation)
    return {
        "main": main["sha"],
        "air-dev": dev["sha"],
        "standard": __version__,
        "rulesets": protection,
    }


def update(target, root, *, dry_run=False, include_harness=False):
    api = "repos/" + target["repository"]
    branch = target["branch"]
    if dry_run:
        base=subprocess.check_output(["git","-C",str(root),"rev-parse","HEAD"],text=True).strip()
        head=None
    else:
        head = gh("GET", api + "/commits/heads/" + branch)
        base = head["sha"]
    verify_snapshot(root, bundle_tree(root, base))
    m = read_manifest(root)
    if (
        m["project_id"] != target["id"]
        or m["ownership"]["repository"] != target["repository"]
        or m["environment"] not in (None, target["environment"])
    ):
        raise ValueError("Unexpected consumer identity or environment")
    defaults = render(
        target["id"],
        target["repository"],
        m["environment"],
        m["components"],
        m.get("description"),
        include_harness=include_harness or harness_installed(root),
    )
    # Compare every managed root blob against Git before proposing any replacement.
    tree = subprocess.check_output(["git", "-C", str(root), "ls-tree", "-rz", base])
    entries = {}
    for entry in tree.split(b"\0"):
        if entry:
            header, path = entry.split(b"\t", 1)
            entries[Path(path.decode())] = header.decode().split()
    for rel in defaults:
        path = safe_path(root, rel)
        if any(p in entries for p in rel.parents):
            raise ValueError("Submodule or link in managed path")
        if rel in entries:
            if entries[rel] != ["100644", "blob", blob_id(path.read_bytes())]:
                raise ValueError("Managed file differs from Git")
        elif path.exists():
            raise ValueError("Unexpected untracked file")
    paths = propose(root, defaults, apply=not dry_run, update=True)
    if dry_run:
        return {"status":"PLAN","base":base,"paths":paths,"standard":__version__}
    if not paths:
        return {"status": "CURRENT"}
    changes = {p: defaults[Path(p)] for p in paths}
    title = f"Consumer standard {__version__} / {branch}"
    ref = f"standard/{__version__}-{branch}-{base[:12]}"
    commit = commit_tree(api, head, changes, title)
    previous = optional(api + "/git/ref/heads/" + ref)
    if previous:
        other = gh("GET", api + "/git/commits/" + previous["object"]["sha"])
        if (
            other["tree"]["sha"] != commit["tree"]["sha"]
            or not other["verification"]["verified"]
            or [p["sha"] for p in other["parents"]] != [base]
        ):
            raise ValueError("Existing proposal differs. No branch overwritten")
        prs = gh(
            "GET",
            api
            + f"/pulls?state=all&base={branch}&head={target['repository'].split('/')[0]}:{ref}",
        )
        if prs:
            return {"status": prs[0]["state"], "url": prs[0]["html_url"]}
    else:
        gh(
            "POST",
            api + "/git/refs",
            {"ref": "refs/heads/" + ref, "sha": commit["sha"]},
        )
    if gh("GET", api + "/git/ref/heads/" + branch)["object"]["sha"] != base:
        raise ValueError("Base changed. Review before retrying")
    body = (
        f"Manager `{os.environ['GITHUB_SHA']}` · base `{base}` · static validation only.\n\n"
        + "\n".join(f"- `{p}`" for p in paths)
    )
    pr = gh(
        "POST",
        api + "/pulls",
        {
            "title": title,
            "base": branch,
            "head": ref,
            "body": body,
            "maintainer_can_modify": False,
        },
    )
    return {"status": "PROPOSED", "url": pr["html_url"]}


if __name__ == "__main__":
    action = sys.argv[1]
    if action == "authorize":
        with open(os.environ["GITHUB_OUTPUT"], "a") as out:
            for key, value in authorize(sys.argv[2]).items():
                print(f"{key}={value}", file=out)
    elif action == "bootstrap":
        env = os.environ
        dry_run=env.get("APPLY")!="true"
        prepared_seed=env.get("PREPARED_SEED") or None
        if not dry_run:validate_app_scope(env["REPOSITORY"],bootstrap=prepared_seed is None)
        print(
            bootstrap(
                env["REPOSITORY"],
                env["PROJECT_ID"],
                env["DESCRIPTION"],
                [k for k in ("dlt", "dbt") if env[k.upper()] == "true"],
                env.get("BOT",""),
                dry_run=dry_run, prepared_seed=prepared_seed,
            )
        )
    elif action == "update":
        target=json.loads(os.environ["TARGET"])
        dry_run=os.environ.get("APPLY")!="true"
        if not dry_run:validate_app_scope(target["repository"])
        print(update(target, ROOT / ".local/consumer",dry_run=dry_run,
                     include_harness=os.environ.get("INCLUDE_HARNESS")=="true"))
