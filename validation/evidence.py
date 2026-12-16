"""Administrative catalogue v1. Only callers running the checks supply observations.

The wire format is output only. Never ingest decisions, aggregate states, exemptions
or applicability from a report, agent or consumer.
"""

import hashlib
import json
import re
from collections import Counter
from functools import cache
from pathlib import Path

from jsonschema import Draft202012Validator

from . import __version__

CATALOG = 1
STATES = (
    "PASS",
    "FAIL",
    "PENDING",
    "NOT_VERIFIED",
    "NOT_APPLICABLE",
    "WARNING",
    "APPROVED_EXCEPTION",
)
CHECKS = {
    "PRE-01": ("Origem e identidade", ("origin",)),
    "PRE-02": ("Estrutura standard", ("repository", "structure")),
    "PRE-03": ("Configuração e contratos", ("manifest", "contracts")),
    "PRE-04": ("Fronteira do bundle", ("snapshot", "sources", "isolation")),
    "PRE-05": ("Dependências e runtime", ("lock", "runtime", "providers")),
    "PRE-06": ("Segurança e supply chain", ("secrets", "audit")),
    "PRE-07": ("Airflow", ("syntax", "parse", "policy")),
    "PRE-08": ("dlt", ("dlt_config", "incremental")),
    "PRE-09": ("dbt", ("dbt_config", "dbt_parse")),
    "PRE-10": ("Testes e qualidade", ("unit",)),
    "PRE-11": ("Recursos e isolamento", ("grants", "resources", "environment")),
    "PRE-12": ("Prontidão de rollout", ("approval", "rollback", "drain")),
    "POST-01": ("Versão publicada", ("bundle", "observed")),
    "POST-02": ("Runtime efetivo", ("image", "configuration")),
    "POST-03": ("DAGs disponibilizados", ("inventory", "imports", "admission")),
    "POST-04": (
        "Recursos e ambiente",
        ("worker", "effective_resources", "effective_isolation"),
    ),
    "POST-05": ("Saúde e continuidade", ("health", "continuity")),
}
RULES = {
    "CONTRACT-01": "PRE-03",
    "OBS-01": "PRE-03",
    "STRUCT-01": "PRE-02",
    "STRUCT-02": "PRE-02",
    "CONN-01": "PRE-03",
    "EXEC-01": "PRE-04",
    "DEPS-01": "PRE-05",
    "SEC-01": "PRE-06",
    "DAG-01": "PRE-07",
    "DAG-02": "PRE-07",
    "AUTH-01": "PRE-11",
    "SOURCE": "PRE-01",
}


@cache
def wire_validator():
    schema=json.loads((Path(__file__).resolve().parents[1]/'contracts/v1/deployment-evidence.schema.json').read_text())
    Draft202012Validator.check_schema(schema)
    expected=[v['allOf'][1]['properties']['id']['const'] for v in schema['properties']['checks']['prefixItems']]
    if expected!=list(CHECKS):raise ValueError('Evidence schema and check catalogue differ')
    return Draft202012Validator(schema)


def requirements(environment, components):
    profile = {k: v[1] for k, v in CHECKS.items()}
    for key, component in [("PRE-08", "dlt"), ("PRE-09", "dbt")]:
        if components is not None and component not in components:
            profile[key] = ()
    if environment == "development" and profile["PRE-08"]:
        profile["PRE-08"] = ("dlt_config",)
    if environment == "production":
        profile["PRE-10"] += ("integration", "regression", "quality")
        if profile["PRE-09"]:
            profile["PRE-09"] += ("dbt_quality",)
        profile["POST-05"] += ("smoke",)
    elif environment != "development":
        raise ValueError("No approved deployment profile")
    return profile


def static_checks(results, *, repository=False):
    """Reuse validator output. Early returns cannot attest later checks."""
    failed = {r["requirement"] for r in results if r["status"] not in {"PASS", "N/A"}}
    proofs = {}
    if repository:
        proofs["repository"] = "template"
    passed = {r["requirement"] for r in results if r["status"] == "PASS"} - failed
    if "STRUCT-01" in passed and "STRUCT-02" not in failed:
        proofs["structure"] = "STRUCT-01/02"
    if {"CONTRACT-01", "CONN-01"} <= passed and "OBS-01" not in failed:
        proofs["contracts"] = "CONTRACT-01/CONN-01" + ("/OBS-01" if "OBS-01" in passed else "")
    if "DEPS-01" in passed:
        proofs["lock"] = "DEPS-01"
    if "CONN-01" in passed and not failed:
        proofs.update(
            sources="EXEC-01",
            syntax="AST",
            dlt_config="STRUCT-02",
            dbt_config="STRUCT-02",
        )
    return proofs, failed


def report(
    manifest,
    components,
    proofs,
    *,
    revision,
    run,
    runtime=None,
    fingerprint=None,
    failures=(),
    pending=(),
    post=False,
):
    """Aggregate positive evidence only. v1 permits no warnings or exemptions."""
    profile = requirements(manifest["environment"], components)
    if not (
        re.fullmatch("[0-9a-f]{40}", revision or "")
        and re.fullmatch("[0-9a-f]{40}", manifest["commit_sha"])
        and manifest["branch"]
        == {"development": "air-dev", "production": "main"}[manifest["environment"]]
    ):
        raise ValueError("Invalid source or manager revision")
    if components is not None and (
        "airflow" not in components or not isinstance(components, list)
    ):
        raise ValueError("Validated components required")
    if not runtime or not re.fullmatch("sha256:[0-9a-f]{64}", runtime):
        runtime=None
        proofs = {k: v for k, v in proofs.items() if k != "runtime"}
    if not run or not fingerprint:
        proofs = {k: v for k, v in proofs.items() if k != "approval"}
    if set(failures) - RULES.keys() - CHECKS.keys() or set(pending) - CHECKS.keys():
        raise ValueError("Unknown check")
    failed = {RULES.get(f, f): f for f in sorted(failures)}
    checks = []
    for key, required in profile.items():
        missing = [
            s
            for s in required
            if not isinstance(proofs.get(s), str)
            or not proofs[s].strip()
            or proofs[s].strip() in STATES
        ]
        if key in failed:
            state, ref = "FAIL", failed[key]
        elif key.startswith("POST") and not post:
            state, ref = "PENDING", "rollout"
        elif not required:
            state, ref = "NOT_APPLICABLE", "componente ausente"
        elif key in pending:
            state, ref = "PENDING", ", ".join(missing) or "decisão pendente"
        elif missing:
            state, ref = "NOT_VERIFIED", ", ".join(missing)
        else:
            state, ref = "PASS", ", ".join(dict.fromkeys(proofs[s] for s in required))
        checks.append({"id": key, "status": state, "evidence": ref})
    counts = Counter(c["status"] for c in checks)
    ready = all(
        c["status"] in ("PASS", "NOT_APPLICABLE")
        for c in checks
        if c["id"].startswith("PRE")
    )
    status = (
        "FAIL"
        if counts["FAIL"]
        else "PASS"
        if ready and post and not (counts["NOT_VERIFIED"] or counts["PENDING"])
        else "PENDING"
        if ready
        else "BLOCKED"
    )
    binding = {
        "catalog": CATALOG,
        "standard": __version__,
        "manager": revision,
        "runtime": runtime,
        "project": manifest["project_id"],
        "environment": manifest["environment"],
        "branch": manifest["branch"],
        "sha": manifest["commit_sha"],
    }
    inputs = json.dumps(
        [binding, manifest, components, fingerprint, profile],
        sort_keys=True,
        separators=(",", ":"),
    )
    result = binding | {
        "run": run,
        "input_sha256": hashlib.sha256(inputs.encode()).hexdigest(),
        "status": status,
        "pre_ready": ready,
        "counts": dict(counts),
        "checks": checks,
    }
    wire_validator().validate(result)
    return result


def markdown(data):
    lines = [
        "### {project} · {environment} · {branch} · {status}".format(**data),
        "`{sha}` · standard {standard} · catálogo {catalog} · run {run}".format(**data),
        "Manager `{manager}` · runtime `{runtime}` · inputs `{input_sha256}`".format(
            **data
        ),
        " · ".join(f"{key} {count}" for key, count in data["counts"].items()),
    ]
    for stage, name in [
        ("PRE", "Deployment Compliance"),
        ("POST", "Deployment Verification"),
    ]:
        lines.extend(
            [
                "",
                "**" + name + "**",
                "",
                "| ID | Check | Estado | Evidência |",
                "|---|---|---|---|",
            ]
        )
        for row in data["checks"]:
            key = row["id"]
            if key.startswith(stage):
                lines.append(
                    f"| {key} | {CHECKS[key][0]} | {row['status']} | {row['evidence']} |"
                )
    return "\n".join(lines) + "\n"
