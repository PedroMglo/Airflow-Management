"""Runtime binding shared by deployment and cold reconstruction."""

from datetime import UTC, datetime


def control_runtime(config, receipt, audits, *, production=False):
    """An explicit administrative upgrade overrides the last observed runtime."""
    image=config.get('control_plane_runtime_image') or receipt.get('runtime_image')
    if not image:raise ValueError('Bootstrap the empty environment before its first deployment')
    audit=audits.get(image,{})
    core=audit.get('locks',{}).get('/tmp/airflow.lock')
    if not core:raise ValueError('Control runtime requires an approved Airflow/provider lock')
    if production and (audit.get('production_allowed') is not True or audit.get('audit_findings')!=[]):
        raise ValueError('Production control runtime requires explicit approval without audit findings')
    return image,core


def checked_runtime(project, config, audits):
    """Check each active bundle independently before grouping compatible images."""
    profile = config["execution_profiles"][config["project_profiles"][project["id"]]]
    if project["id"] not in profile["trusted_projects"]:
        raise ValueError("Project outside execution profile")
    envelopes = project["resource_envelopes"]
    runtimes = [item for item in envelopes if item["kind"] == "runtime"]
    if len(runtimes) != 1 or runtimes[0]["id"] != project["runtime_id"]:
        raise ValueError("Exactly one assigned runtime contract is required")
    runtime = runtimes[0]
    image = runtime["request"]["runtime"]["image"]
    audit = audits.get(image)
    if not audit:
        raise ValueError("Runtime image has no administrative audit")
    locks=audit.get('locks',{})
    required={'airflow':('/tmp/airflow.lock',),'dbt':('/tmp/dbt.lock',),'dlt':('/tmp/dlt.lock',)}
    if not locks.get('/tmp/airflow.lock') or any(
        not locks.get(path) for component in project['components']
        for path in required.get(component,())):
        raise ValueError('Runtime lacks an audited environment for a selected component')
    # The immutable Runtime Contract is approved separately by the resource gate.
    # A worker profile fixes trust/queue/capacity, not an extra manual image promotion.
    digest = project["requirements_lock_sha256"]
    if (
        digest not in audit.get("dependency_locks_sha256", [audit.get("dependencies_sha256")])
        or runtime["bindings"].get("dependencies_sha256") != digest
    ):
        raise ValueError("Audited runtime, contract and project lock must agree")
    environment = project["environment"]
    if environment == "production" and not (
        profile.get("production_enabled") is True
        and audit.get("production_allowed") is True
    ):
        raise ValueError("Production requires both profile and runtime approval")
    exceptions = [
        item["request"]["security_exception"]
        for item in envelopes
        if item["kind"] == "security_exception"
    ]
    if any(
        e["environment"] != environment or e["runtime_id"] != project["runtime_id"]
        for e in exceptions
    ):
        raise ValueError("Security exception outside assigned environment or runtime")
    for exception in exceptions:
        expires = datetime.fromisoformat(exception.get("expires_at") or "")
        if expires.tzinfo is None or expires <= datetime.now(UTC):
            raise ValueError("Expired or undated runtime exception")
    for finding in audit["audit_findings"]:
        artifact = f"pkg:pypi/{finding['name']}@{finding['version']}"
        if environment != "conformance" or not any(
            e["artifact"] == artifact
            and e["policy_id"] == "DEPS-SECURITY"
            and set(e["advisory_ids"]) == set(finding["advisory_ids"])
            for e in exceptions
        ):
            raise ValueError("Uncovered runtime audit finding")
    return image
