"""Read-only native GitHub governance evidence; never a grant or settings writer."""

import json
from pathlib import Path
from urllib.error import HTTPError, URLError

from resource_requests import ROOT, authority, gh

PASS = "PASS"
FAIL = "FAIL"
UNKNOWN = "NOT_VERIFIED"


def equal_fields(observed, expected):
    if not isinstance(observed, dict) or not expected.keys() <= observed.keys():
        return UNKNOWN
    return PASS if all(observed[k] == v for k, v in expected.items()) else FAIL


def flag(value):
    if not isinstance(value, dict) or not isinstance(value.get("enabled"), bool):
        return UNKNOWN
    return PASS if value["enabled"] else FAIL


def disabled(value):
    state = flag(value)
    return {PASS: FAIL, FAIL: PASS, UNKNOWN: UNKNOWN}[state]


def read(api, endpoint):
    try:
        return api("GET", endpoint)
    except (HTTPError, URLError, OSError, RuntimeError, ValueError):
        # Do not print API bodies, tokens, collaborator names or exception text.
        return None


def paginated(api, endpoint, key=None):
    rows = []
    for page in range(1, 11):
        value = read(api, endpoint + ("&" if "?" in endpoint else "?") + f"per_page=100&page={page}")
        if key and isinstance(value, dict):
            value = value.get(key)
        if not isinstance(value, list) or not all(isinstance(v, dict) for v in value):
            return None
        rows.extend(value)
        if len(value) < 100:
            return rows
    return None  # bounded inventory; never certify a possibly truncated list


def audit(policy, config, api=gh):
    if policy.get("schema") != 1 or policy.get("branch") != "main":
        raise ValueError("Unsupported GitHub security policy")
    prefix = "repos/" + config["repository"]
    branch = prefix + "/branches/main"
    protection = branch + "/protection"
    results = {}

    def record(code, value):
        results[code] = value

    def obj(endpoint):
        result = read(api, endpoint)
        return result if isinstance(result, dict) else {}

    info = obj(branch)
    record("GH-01", PASS if info.get("protected") is True else
           FAIL if info.get("protected") is False else UNKNOWN)
    rules = obj(protection)
    required = policy["required_status_checks"]
    actual = rules.get("required_status_checks")
    if not isinstance(actual, dict):
        record("GH-02", UNKNOWN if not rules else FAIL)
    elif "checks" not in actual or "strict" not in actual:
        record("GH-02", UNKNOWN)
    else:
        checks = actual["checks"]
        record("GH-02", PASS if actual["strict"] is required["strict"]
               and isinstance(checks, list)
               and all(v in checks for v in required["checks"]) else FAIL)
    reviews = rules.get("required_pull_request_reviews")
    record("GH-03", equal_fields(reviews, policy["required_pull_request_reviews"])
           if reviews is not None else UNKNOWN if not rules else FAIL)
    signatures = obj(protection + "/required_signatures")
    record("GH-04", flag(signatures))
    record("GH-05", flag(rules.get("enforce_admins")))
    for code, field in (("GH-06", "allow_force_pushes"), ("GH-07", "allow_deletions")):
        record(code, disabled(rules.get(field)))
    record("GH-08", equal_fields(obj(prefix + "/actions/permissions"),
                                 policy["actions_permissions"]))
    record("GH-09", equal_fields(obj(prefix + "/actions/permissions/fork-pr-contributor-approval"),
                                 {"approval_policy": policy["fork_pr_approval_policy"]}))
    record("GH-10", equal_fields(obj(prefix + "/actions/permissions/workflow"),
                                 policy["workflow_permissions"]))
    collaborators = paginated(api, prefix + "/collaborators?affiliation=all")
    if collaborators is None:
        record("GH-11", UNKNOWN)
    else:
        admins = set(config["administrators"])
        writers = set()
        complete = True
        for row in collaborators:
            perms = row.get("permissions")
            if not isinstance(perms, dict) or not isinstance(row.get("login"), str):
                complete = False
                continue
            if any(not isinstance(perms.get(k), bool) for k in ("admin", "push", "maintain")):
                complete = False
                continue
            if any(perms[k] for k in ("admin", "push", "maintain")):
                writers.add(row["login"])
        record("GH-11", FAIL if writers - admins else PASS if complete and writers == admins else UNKNOWN)
    # Environment rules require an actual native readback, not the name of a
    # workflow job. Restrict each environment to protected branches or main.
    envs = paginated(api, prefix + "/environments", key="environments")
    if envs is None:
        record("GH-12", UNKNOWN)
    else:
        by_name = {v.get("name"): v for v in envs}
        states = []
        for name in policy["administrative_environments"]:
            item = by_name.get(name)
            if not item:
                states.append(FAIL)
                continue
            branch_policy = item.get("deployment_branch_policy")
            if not isinstance(branch_policy, dict):
                states.append(FAIL if branch_policy is None and "deployment_branch_policy" in item else UNKNOWN)
            elif branch_policy.get("protected_branches") is True:
                states.append(PASS)
            elif branch_policy.get("custom_branch_policies") is True:
                policies = paginated(api, prefix + "/environments/" + name + "/deployment-branch-policies", key="branch_policies")
                if policies is None:
                    states.append(UNKNOWN)
                else:
                    states.append(PASS if policies and all(v.get("name") == "main" and v.get("type") == "branch" for v in policies) else FAIL)
            else:
                states.append(FAIL)
        record("GH-12", FAIL if FAIL in states else UNKNOWN if UNKNOWN in states else PASS)
    # A branch rule alone cannot prove separation of agents or an actual
    # independent reviewer. That evidence remains a separate criterion.
    record("GH-13", UNKNOWN)
    return results


CHECKS = {
    "GH-01": "Main protegida",
    "GH-02": "CI obrigatório vinculado à App e base atualizada",
    "GH-03": "Revisão e CODEOWNERS",
    "GH-04": "Assinaturas obrigatórias",
    "GH-05": "Proteção também para administradores",
    "GH-06": "Force-push proibido",
    "GH-07": "Eliminação da main proibida",
    "GH-08": "Política Actions e pinning",
    "GH-09": "Aprovação de workflows de contribuidores externos",
    "GH-10": "Permissões default read e sem autoaprovação de PRs pelo token",
    "GH-11": "Inventário de colaboradores com escrita dentro da autoridade",
    "GH-12": "Environments administrativos restringem branches",
    "GH-13": "Identidades independentes e revisão real (prova externa)",
}


def security_review(summary, *, api=gh, root=ROOT):
    policy = json.loads((root / "policies/github-security.json").read_text())
    results = audit(policy, authority(), api)
    state = FAIL if FAIL in results.values() else UNKNOWN if UNKNOWN in results.values() else PASS
    lines = ["## Segurança administrativa · " + state, "", "| ID | Controlo | Estado |",
             "|---|---|---|"]
    lines.extend(f"| {code} | {CHECKS[code]} | {status} |" for code, status in results.items())
    lines.extend(["", "NOT_VERIFIED significa resposta ausente/incompleta ou sem acesso; não equivale a PASS.",
                  "Somente GET. Não concede acesso nem prova sandbox, isolamento operacional ou revisão independente."])
    with Path(summary).open("a") as stream:
        stream.write("\n".join(lines) + "\n")
    return results
