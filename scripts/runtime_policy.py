"""Runtime binding shared by deployment and cold reconstruction."""

from datetime import UTC, datetime
from pathlib import Path

ROOT=Path(__file__).resolve().parents[1]


def production_image_exception_matches(item, audit, image, digest):
    """Exact accepted image report; does not grant resources or waive dlt findings."""
    from validation.governance import fingerprint, image_audit_binding

    try:
        request=item['request'];exception=request['security_exception']
        expected=audit['production_image_exception_sha256']
        expires=datetime.fromisoformat(exception['expires_at'])
        current=image_audit_binding(audit,lambda path:(ROOT/path).read_bytes())
        return (
            item.get('environment')==exception['environment']=='production'
            and item['project_id']==request['request']['project_id']
            and exception['policy_id']=='IMAGE-SECURITY' and exception['artifact']==image
            and item['bindings']['runtime']=={'image':image,'dependencies_sha256':digest}
            and item['bindings']['image_audit']==current==audit['production_image_exception_audit']
            and item['request_sha256']==expected
            and fingerprint('security_exception',request,item['bindings'])==expected
            and expires.tzinfo is not None and expires>datetime.now(UTC)
        )
    except (OSError,ValueError,TypeError,KeyError):
        return False


def production_image_accepted(project_id, runtime_id, audit, image, digest):
    """Shared provisioning policy; independent native grants still gate every task."""
    from validation.governance import discover_security

    try:
        records=discover_security(project_id,{runtime_id:{'image':image,'dependencies_sha256':digest}},environment='production')
        return any(production_image_exception_matches({
            'project_id':project_id,'environment':'production','request':r['contract'],
            'bindings':r['bindings'],'request_sha256':r['request_sha256']},audit,image,digest)
            for r in records if r['contract']['security_exception']['policy_id']=='IMAGE-SECURITY')
    except (OSError,ValueError,TypeError,KeyError):
        return False


def covers_dependency_finding(exception, finding):
    advisories = exception['advisory_ids']
    return (
        exception['policy_id'] == 'DEPS-SECURITY'
        and exception['artifact'] == f"pkg:pypi/{finding['name']}@{finding['version']}"
        and isinstance(advisories, list) and bool(advisories)
        and len(set(advisories)) == len(advisories)
        and set(advisories) == set(finding['advisory_ids'])
    )


def dependency_exception_matches(item, audit, image, digest, environment):
    """Check the audit binding. The independent resource decision is still required."""
    from validation.governance import (
        dependency_audit_binding,
        fingerprint,
        historical_production_dependency_exception,
    )

    try:
        request = item['request']
        exception = request['security_exception']
        resolved = item['bindings']
        runtime = {'image': image, 'dependencies_sha256': digest}
        expires = datetime.fromisoformat(exception['expires_at'])
        if not (
            environment in {'development', 'production'}
            and item.get('environment') == exception['environment'] == environment
            and item['project_id'] == request['request']['project_id']
            and resolved['runtime'] == runtime
            and expires.tzinfo is not None and expires > datetime.now(UTC)
            and item['request_sha256'] == fingerprint('security_exception', request, resolved)
            and any(covers_dependency_finding(exception, finding) for finding in audit['audit_findings'])
        ):
            return False
        if (environment == 'production' and resolved == {'runtime': runtime}
                and historical_production_dependency_exception(audit, item['request_sha256'])):
            return True
        return resolved == {
            'runtime': runtime,
            'dependency_audit': dependency_audit_binding(audit, runtime, lambda path: (ROOT / path).read_bytes()),
        }
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        return False


def control_runtime(config, receipt, audits, *, production=False):
    """An explicit administrative upgrade overrides the last observed runtime."""
    image=config.get('control_plane_runtime_image') or receipt.get('runtime_image')
    if not image:raise ValueError('Bootstrap the empty environment before its first deployment')
    audit=audits.get(image,{})
    core=audit.get('locks',{}).get('/tmp/airflow.lock')
    if not core:raise ValueError('Control runtime requires an approved Airflow/provider lock')
    if production and (audit.get('production_allowed') is not True or audit.get('audit_findings')!=[] or audit.get('image_audit_matches',0)!=0):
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
    image_accepted=environment=='production' and any(
        item.get('project_id')==project['id'] and item['request']['security_exception']['runtime_id']==project['runtime_id']
        and production_image_exception_matches(item,audit,image,digest)
        for item in envelopes if item['kind']=='security_exception')
    if environment == "production" and not (
        profile.get("production_enabled") is True
        and (audit.get("production_allowed") is True or image_accepted)
    ):
        raise ValueError("Production requires both profile and runtime approval")
    if environment == "production" and audit.get("image_audit_matches", 0) != 0 and not image_accepted:
        raise ValueError("Production image has additional audit matches outside the dependency exception")
    exceptions = [
        (item, item["request"]["security_exception"])
        for item in envelopes
        if item["kind"] == "security_exception"
    ]
    if any(
        e["environment"] != environment or e["runtime_id"] != project["runtime_id"]
        for _, e in exceptions
    ):
        raise ValueError("Security exception outside assigned environment or runtime")
    for _, exception in exceptions:
        expires = datetime.fromisoformat(exception.get("expires_at") or "")
        if expires.tzinfo is None or expires <= datetime.now(UTC):
            raise ValueError("Expired or undated runtime exception")
    for finding in audit["audit_findings"]:
        if not any(
            covers_dependency_finding(e, finding) and (
                environment == "conformance"
                or (
                    item.get("project_id") == project["id"]
                    and dependency_exception_matches(item, audit, image, digest, environment)
                )
            )
            for item, e in exceptions
        ):
            raise ValueError("Uncovered runtime audit finding")
    return image
