"""Native health/SMTP + GitHub Issues incident deduplication, invoked by Actions."""
import argparse
import fcntl
import hashlib
import html
import json
import os
import re
import shutil
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path

import yaml
from platform_environment import compose_project, environment, runtime_uid, state_root
from provision_connections import atomic_json
from resource_requests import (
    LEGACY_MARKER,
    MARKER,
    ROOT,
    authority,
    gh,
    managed_issue,
    marker_item,
    normalized,
    pages,
)

LABEL='platform:incident'
PENDING='alert:pending'


class NotificationNotReady(RuntimeError):
    """Known pre-delivery failure; safe to retry after prerequisites recover."""


def deliver_incident(issue,title,body):
    """Checkpoint SMTP acceptance before projecting delivery to GitHub.

    SMTP has no idempotency key. A crash/ambiguous failure after starting a send
    cannot safely be retried automatically. No data task is ever repeated here.
    """
    folder=state_root(root=ROOT)/'generated/alerts';folder.mkdir(mode=0o700,parents=True,exist_ok=True)
    path=folder/(str(issue['number'])+'.json')
    with (folder/'delivery.lock').open('a') as lock:
        fcntl.flock(lock,fcntl.LOCK_EX)
        receipt=json.loads(path.read_text()) if path.exists() else {}
        if receipt.get('status')=='CONFIRMED':return False
        if receipt.get('status') in ('SENDING','UNCONFIRMED'):
            raise RuntimeError('SMTP_DELIVERY_UNCONFIRMED; inspect native delivery before retrying')
        value={'issue':issue['number'],'environment':environment()['id'],
               'attempted_at':datetime.now(UTC).isoformat(),'status':'SENDING'}
        atomic_json(path,value)
        try:native_send(title,body)
        except NotificationNotReady:
            atomic_json(path,value|{'status':'WAITING_PREREQUISITE'});raise
        except (OSError,ValueError,RuntimeError,subprocess.SubprocessError):
            atomic_json(path,value|{'status':'UNCONFIRMED'});raise
        atomic_json(path,value|{'status':'CONFIRMED'})
        return True


def native_send(title,body):
    credential=state_root(root=ROOT)/'secrets/platform-smtp.json'
    if credential.is_symlink() or not credential.is_file():
        raise NotificationNotReady('SMTP_CREDENTIAL_NOT_PROVISIONED')
    path=state_root(root=ROOT)/'deployments/current.json'
    if path.exists():image=json.loads(path.read_text())['image']
    else:
        # Empty bootstrap has native containers before its first consumer receipt.
        image=subprocess.check_output(['docker','inspect',compose_project()+'-api-1','--format','{{.Image}}'],text=True).strip()
    channel=yaml.safe_load((ROOT/'policies/alerts.yml').read_text())['profiles']['high']['channel']
    code="""import json,sys
from platform_alerts import configure_smtp
if not configure_smtp():raise RuntimeError('SMTP credential pending')
from airflow.providers.smtp.notifications.smtp import SmtpNotifier
request=json.load(sys.stdin)
SmtpNotifier(smtp_conn_id='platform_smtp',to=request['to'],subject=request['subject'],html_content=request['body']).notify({})
"""
    uid = runtime_uid()
    result=subprocess.run(['docker','run','--rm','--network','bridge','--user',f'{uid}:0',
        '--cap-drop','ALL','--security-opt','no-new-privileges','--read-only','--memory','384m','--cpus','1',
        '--pids-limit','64','--tmpfs',f'/tmp:rw,size=64m,uid={uid},gid=0',
        '--env','AIRFLOW_HOME=/tmp/airflow',
        '--volume',str(state_root(root=ROOT)/'secrets/platform-smtp.json')+':/run/airflow-secrets/platform-smtp.json:ro,z',
        '--entrypoint','python','-i',image,'-c',code],
        input=json.dumps({'to':channel['to'],'subject':title,'body':body}),text=True,
        capture_output=True,check=False,timeout=90)
    if result.returncode:
        # Fixed diagnostics only. Never publish provider stderr/credentials.
        if 'ModuleNotFoundError' in result.stderr:
            raise NotificationNotReady('SMTP_RUNTIME_COMPONENT_NOT_PROVISIONED')
        if 'SMTP credential pending' in result.stderr:
            raise NotificationNotReady('SMTP_CREDENTIAL_NOT_PROVISIONED')
        raise RuntimeError('SMTP_DELIVERY_UNCONFIRMED; incident remains pending')



def bootstrap_worker_healthy(name):
    """Unknown Docker health is acceptable only through native boot proof."""
    from deployment_snapshot import healthy
    from network_bootstrap import VARIABLE

    try:
        result = subprocess.run(
            ["docker", "inspect", "--type", "container", name],
            text=True, capture_output=True, check=False, timeout=30,
        )
        if result.returncode or len(result.stdout.encode()) > 8 * 1024 * 1024:
            return False
        rows = json.loads(result.stdout)
        if not isinstance(rows, list) or len(rows) != 1:
            return False
        info = rows[0]
        flags = [value for value in info["Config"].get("Env", [])
                 if value.startswith(VARIABLE + "=")]
        service = info["Config"]["Labels"].get("com.docker.compose.service", "")
        if (info["Name"].removeprefix("/") != name or not info["State"]["Running"]
                or info["State"].get("Paused") or flags != [VARIABLE + "=required"]
                or not re.fullmatch(r"worker(?:-[a-z0-9][a-z0-9-]*)?", service)):
            return False
        return healthy(info)
    except (OSError, ValueError, TypeError, KeyError, AttributeError, subprocess.SubprocessError):
        return False


def container_faults(containers):
    # Missing containers may leave partial output. Match by name, never position.
    fields = "{{.Name}} {{.State.Running}} {{if .State.Health}}{{.State.Health.Status}}{{else}}unknown{{end}}"
    batch = subprocess.run(
        ["docker", "inspect", "--type", "container", "--format", fields, *containers],
        text=True,
        capture_output=True,
        check=False,
        timeout=30,
    )
    observed = {}
    for line in batch.stdout.splitlines():
        if not line.strip():
            continue
        if len(line.split()) != 3:
            return ["Invalid Docker health response"]
        name, running, status = line.split()
        observed[name.removeprefix("/")] = (running, status)
    result = []
    for name in containers:
        running, status = observed.get(name, ("false", "unavailable"))
        if running == "true" and status == "unknown" and bootstrap_worker_healthy(name):
            continue
        if running != "true" or status != "healthy":
            result.append(name + ": " + ("stopped" if status == "healthy" else status))
    if batch.returncode and not result:
        result.append("Docker inspection incomplete")
    return result


def faults():
    path=state_root(root=ROOT)/'deployments/current.json'
    receipt=json.loads(path.read_text()) if path.exists() else None
    workers=list((receipt or {}).get('worker_images') or {'worker':None})
    names=['api','scheduler','dag-processor',*workers,'triggerer','marquez','marquez-web','redis']
    owners=authority().get('platform_service_projects',{})
    containers=[owners.get(name,compose_project())+'-'+name+'-1' for name in names]+['pmglo-postgresql']
    result=container_faults(containers)
    path=state_root(root=ROOT)/'deployments/current.json'
    if not path.exists():
        from deployments import load_manifests
        if any(m['enabled'] for m in load_manifests()):result.append('Deployment receipt: MISSING')
        return result
    receipt=json.loads(path.read_text())
    if receipt.get('status')!='PASS':result.append('Deployment requires recovery')
    states=json.loads((state_root(root=ROOT)/'generated/authorization/resources.json').read_text())['resources']
    for project in receipt['projects']:
        if not project.get('enabled',True):continue
        for request in project.get('resource_requirements',[]):
            key=project['id']+':'+request['kind']+':'+request['id']
            value=states.get(key,{})
            if (value.get('status')!='VERIFIED' or value.get('project_id')!=project['id']
                or value.get('environment','conformance')!=project.get('environment','conformance')
                or value.get('request_sha256')!=request['request_sha256']):
                status=value.get('status','MISSING')
                result.append(key+': '+('DRIFT' if status=='VERIFIED' else status))
            elif value.get('expires_at') and datetime.fromisoformat(value['expires_at'])<=datetime.now(UTC):
                result.append(key+': EXPIRED')
    return result


def reconcile_incident(key, errors, *, smtp=True):
    config = authority()
    base = "repos/" + config["repository"]
    marker = "<!-- airflow-platform-alert:" + key + " -->"
    authors = {"github-actions[bot]", *config.get("administrators", [])}
    issues = pages(base + "/issues?state=open&labels=platform%3Aincident")
    issue = next(
        (
            v
            for v in issues
            if not v.get("pull_request")
            and v.get("user", {}).get("login") in authors
            and (v.get("body") or "").startswith(marker)
        ),
        None,
    )
    changed = False
    if not errors:
        if issue:
            gh(
                "POST",
                base + f"/issues/{issue['number']}/comments",
                {
                    "body": "Recuperação confirmada pelos controlos nativos. A incidência foi encerrada automaticamente."
                },
            )
            gh(
                "PATCH",
                base + f"/issues/{issue['number']}",
                {"state": "closed", "state_reason": "completed"},
            )
            changed = True
        return {"status": "HEALTHY", "incident_closed": bool(issue), "changed": changed}
    if issue is None:
        wanted = [LABEL, PENDING] if smtp else [LABEL]
        labels = {v["name"] for v in pages(base + "/labels")}
        for label in wanted:
            if label not in labels:
                gh("POST", base + "/labels", {"name": label, "color": "d73a4a"})
        issue = gh(
            "POST",
            base + "/issues",
            {
                "title": "Plataforma: " + key + " indisponível",
                "body": marker
                + "\n\nDetetado por health checks/reconciliação nativos.\n\n"
                + "\n".join("- " + error for error in errors)
                + "\n\nSem payloads ou credenciais. A monitorização não repete tasks de dados.",
                "labels": wanted,
            },
        )
        changed = True
    pending = smtp and any(v["name"] == PENDING for v in issue["labels"])
    sent=False
    if pending:
        sent=deliver_incident(
            issue,
            "[Airflow-Management] Incidência: " + key,
            "<p>"
            + html.escape("; ".join(errors))
            + '</p><p><a href="'
            + issue["html_url"]
            + '">Incidência operacional</a></p>',
        )
        # Remove only the delivery label; preserve concurrent labels/decisions.
        gh("DELETE", base + f"/issues/{issue['number']}/labels/"+PENDING)
        gh(
            "POST",
            base + f"/issues/{issue['number']}/comments",
            {
                "body": "Alerta enviado pelo SmtpNotifier oficial. Repetições da mesma incidência não reenviam emails; a recuperação encerra esta issue."
            },
        )
        changed = True
    return {
        "status": "UNHEALTHY",
        "issue": issue["number"],
        "email_sent": sent,
        "delivery_confirmed": pending,
        "changed": changed,
    }


def backup_check(state):
    folder = state / "backups"
    if folder.is_symlink():
        return "BLOCKED"
    captures = sorted(folder.glob("platform-*"))
    if not captures:
        return "NOT_VERIFIED"
    latest = captures[-1]
    receipt = latest / "receipt.json"
    if latest.is_symlink() or receipt.is_symlink() or not receipt.is_file():
        return "BLOCKED"
    record = json.loads(receipt.read_text())
    if record.get("status") != "LOCAL_CAPTURE_PASS":
        return "BLOCKED"
    # Historical receipts can name a different capture timestamp. Use only the
    # basename from the receipt, so verification stays inside the selected backup.
    recorded_archive = record.get("archive", latest.name + ".tar.gpg")
    if not isinstance(recorded_archive, str):
        return "BLOCKED"
    archive_name = Path(recorded_archive).name
    if not re.fullmatch(r"platform-[0-9]{8}T[0-9]{6}Z\.tar\.gpg", archive_name):
        return "BLOCKED"
    archive = latest / archive_name
    if archive.is_symlink() or not archive.is_file():
        return "BLOCKED"
    with archive.open("rb") as stream:
        actual = hashlib.file_digest(stream, "sha256").hexdigest()
    return "PASS" if actual == record["archive_sha256"] else "FAIL"


def certificates(state):
    files = list((state / "secrets").glob("*.crt"))
    if not files:
        return "NOT_VERIFIED"
    warning = False
    for cert in files:
        if cert.is_symlink() or not cert.is_file():
            return "BLOCKED"
        for days in (0, 30):
            result = subprocess.run(
                [
                    "openssl",
                    "x509",
                    "-in",
                    cert,
                    "-noout",
                    "-checkend",
                    str(days * 86400),
                ],
                check=False,
                capture_output=True,
                timeout=10,
            )
            if result.returncode:
                if not days:
                    return "FAIL"
                warning = True
    return "WARNING" if warning else "PASS"


def repository_review(summary):
    """Only numeric GitHub references and fixed conclusions enter the report."""
    config = authority()
    base = "repos/" + config["repository"]
    refs = {
        v["name"]: v["commit"]["sha"]
        for v in pages(base + "/branches")
        if not v["protected"] and v["name"] != "main"
    }
    merged = []
    inactive = []
    busy = set()
    cutoff = datetime.now(UTC) - timedelta(days=30)
    for pr in pages(base + "/pulls?state=all"):
        head = pr["head"]
        local = (head.get("repo") or {}).get("full_name") == config["repository"]
        if pr["state"] == "open":
            if local:
                busy.add(head["ref"])
            if datetime.fromisoformat(pr["updated_at"]) < cutoff:
                inactive.append(int(pr["number"]))
        elif (
            local
            and pr.get("merged_at")
            and pr["base"]["ref"] == "main"
            and refs.get(head["ref"]) == head["sha"]
        ):
            merged.append((head["ref"], int(pr["number"])))
    groups = {}
    malformed = []
    for issue in pages(base + "/issues?state=all"):
        if not managed_issue(issue, config["administrators"]) or not (
            issue.get("body") or ""
        ).startswith((MARKER, LEGACY_MARKER)):
            continue
        number = int(issue["number"])
        try:
            item = normalized(marker_item(issue))
            scope = (
                item["project_id"],
                item.get("environment", "conformance"),
                item["kind"],
                item["id"],
            )
            groups.setdefault(scope, {}).setdefault(item["request_sha256"], []).append(
                number
            )
        except (ValueError, TypeError, KeyError, IndexError, yaml.YAMLError):
            malformed.append(number)

    def links(values):
        return " ".join("#" + str(n) for n in sorted(values)) or "—"

    report = [
        "## Revisão do repositório em leitura",
        "Branches sem proteção com o mesmo SHA de um PR integrado em main e sem outro PR aberto — "
        + links(n for ref, n in merged if ref not in busy),
        "PRs abertos sem atualização há pelo menos 30 dias — " + links(inactive),
        "Pedidos com apresentação inválida — " + links(malformed),
        "",
        "### Pedidos com a mesma identidade e ambiente",
    ]
    for hashes in groups.values():
        if len(hashes) > 1 or any(len(v) > 1 for v in hashes.values()):
            report.append(
                "- " + " / ".join(links(values) for values in hashes.values())
            )
    report.append(
        "Cada grupo separado por / tem um hash distinto. Confirmar versões operacionais, candidatas e de rollback antes de decidir. Nenhuma alteração."
    )
    with summary.open("a") as stream:
        stream.write("\n".join(report) + "\n")
    return not malformed



def workflow_review(summary):
    """Bounded native Actions sample. Wall time is not billed compute."""
    repo=authority()['repository']
    runs=gh('GET',f'repos/{repo}/actions/runs?per_page=100')['workflow_runs']
    counts={}
    for run in runs:
        key=int(run['workflow_id'])
        row=counts.setdefault(key,{'runs':0,'skipped':0,'cancelled':0,'failure':0,'success':0,'queue_seconds':0,'wall_seconds':0,'timed':0})
        row['runs']+=1
        conclusion=run.get('conclusion')
        if conclusion in ('skipped','cancelled','failure','success'):row[conclusion]+=1
        if run.get('status')!='completed' or not run.get('run_started_at'):continue
        created=datetime.fromisoformat(run['created_at'])
        started=datetime.fromisoformat(run['run_started_at'])
        updated=datetime.fromisoformat(run['updated_at'])
        row['queue_seconds']+=max(0,(started-created).total_seconds())
        row['wall_seconds']+=max(0,(updated-started).total_seconds())
        row['timed']+=1
    lines=['## Actions · amostra de até 100 runs','', '| Workflow ID | Runs | Sucesso | Falha | Skipped | Cancelled | Fila média (s) | Duração média (s) |','|---|---:|---:|---:|---:|---:|---:|---:|']
    for key,row in sorted(counts.items()):
        n=row['timed']
        q=round(row['queue_seconds']/n) if n else '—'
        w=round(row['wall_seconds']/n) if n else '—'
        lines.append(f"| {key} | {row['runs']} | {row['success']} | {row['failure']} | {row['skipped']} | {row['cancelled']} | {q} | {w} |")
    lines.append('Amostra de runs recentes; duração observada não é tempo faturado nem utilização de CPU/RAM. Sem alterações.')
    with summary.open('a') as stream:stream.write('\n'.join(lines)+'\n')
    return counts

MAINTENANCE_CHECKS = {
    "health": "Saúde e autorizações",
    "certificates": "Certificados locais",
    "backup": "Último backup local",
    "storage": "Capacidade de armazenamento",
}


def maintenance_incident(result):
    if result == "PASS":
        errors = []
    else:
        codes = result.split(",")
        if not codes or len(codes)!=len(set(codes)) or not set(codes) <= MAINTENANCE_CHECKS.keys():
            raise ValueError("Invalid maintenance result")
        errors = [
            MAINTENANCE_CHECKS[c]
            + " requer revisão no Job Summary de Platform Maintenance."
            for c in codes
        ]
    return reconcile_incident("maintenance:" + environment()["id"], errors, smtp=False)


def storage_check(state):
    usage = shutil.disk_usage(state)
    if usage.total <= 0 or not 0 <= usage.free <= usage.total:
        return "NOT_VERIFIED"
    # Conservative review thresholds, not a storage reservation or an RPO.
    return "WARNING" if usage.free < 5 * 1024**3 or usage.free / usage.total < 0.1 else "PASS"


def maintenance(summary, output=None):
    """Report only fixed labels and aggregate measurements. Never reconcile or notify."""
    state = state_root(root=ROOT)
    checks = [
        (
            "health",
            lambda: "FAIL" if faults() else "PASS",
            "Verificar containers, hashes e expirações",
        ),
        (
            "certificates",
            lambda: certificates(state),
            "Verificar validade e planear rotação se restarem até 30 dias",
        ),
        (
            "backup",
            lambda: backup_check(state),
            "Comparar SHA-256 do ciphertext e ensaiar restauro separado",
        ),
        (
            "storage",
            lambda: storage_check(state),
            "Rever espaço livre (<5 GiB ou <10%); nunca eliminar automaticamente",
        ),
    ]
    report = [
        "## Manutenção em leitura · " + environment()["id"],
        "",
        "| Controlo | Estado | Seguimento |",
        "|---|---|---|",
    ]
    failed = [];observed={}
    for code, check, action in checks:
        title = MAINTENANCE_CHECKS[code]
        try:
            status = check()
        except (OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError):
            status = "NOT_VERIFIED"
        report.append(f"| {title} | {status} | {action} |")
        observed[code]=status
        if status != "PASS":
            failed.append(code)
    try:
        usage = shutil.disk_usage(state)
        disk = f"Espaço livre — {usage.free // (1024**2)} MiB de {usage.total // (1024**2)} MiB."
    except OSError:
        disk = "Espaço livre — NOT_VERIFIED."
    report.extend(
        [
            "",
            disk,
            "Sem alterações. O hash local não comprova cópia externa, decifragem ou restauro.",
        ]
    )
    with summary.open("a") as stream:
        stream.write("\n".join(report) + "\n")
    print(json.dumps({'environment':environment()['id'],'maintenance_checks':observed},sort_keys=True))
    if output:
        with Path(output).open("a") as stream:
            stream.write("result=" + (",".join(failed) or "PASS") + "\n")
    return not failed


def deployment_observation(result, suffix, summary=None):
    """A healthy effective release does not resolve a deferred desired rollout."""
    status = result['status']
    deferred = result.get('deferred_projects', {})
    if status in ('DEFERRED_VALIDATION','PENDING_APPROVAL','PENDING_CREDENTIALS'):
        deferred = result.get('projects', deferred)
    if deferred:
        if summary:
            with summary.open('a') as stream:
                stream.write('## Deployments pendentes\n\n')
                for name, project in sorted(deferred.items()):
                    check = project.get('check') or 'gate pendente'
                    reason = f" · `{project['reason']}`" if project.get('reason') else ''
                    stream.write(f"- `{name}` · `{project['status']}` · {check}{reason}\n")
        return {'status':'DEFERRED_PROJECTS','projects':deferred,'changed':False}
    if status in ('PASS','UNCHANGED'):
        return reconcile_incident('deployment'+suffix,[])
    return {'status':status,'changed':False}


def main():
    parser=argparse.ArgumentParser();parser.add_argument('--event',choices=['health','deployment_failure','deployment_success','maintenance','repository','maintenance_incident'],default='health')
    parser.add_argument('--result-path',type=Path);args=parser.parse_args()
    if args.event=='maintenance_incident':
        print(json.dumps(maintenance_incident(os.environ['MAINTENANCE_RESULT'])))
        return
    if args.event in ('maintenance','repository'):
        if not args.result_path:parser.error('--result-path required')
        if args.event=='repository':
            from github_security_review import security_review
            from workflow_metrics import compare
            ok=repository_review(args.result_path)
            before=os.environ.get('MAINTENANCE_BASELINE_START','')
            after=os.environ.get('MAINTENANCE_COMPARISON_START','')
            if before or after:
                compare(args.result_path,before,after,int(os.environ.get('MAINTENANCE_WINDOW_MINUTES','15')))
            else:workflow_review(args.result_path)
            security=security_review(args.result_path)
            ok=ok and 'FAIL' not in security.values()
        else:ok=maintenance(args.result_path,os.getenv('GITHUB_OUTPUT'))
        raise SystemExit(0 if ok else 1)
    suffix='' if environment()['id']=='dev' else ':prd'
    if args.event=='health':result=reconcile_incident('health'+suffix,faults())
    elif args.event=='deployment_failure':result=reconcile_incident('deployment'+suffix,['O workflow de deployment falhou; consultar os logs oficiais do GitHub Actions.'])
    else:
        if not args.result_path or not args.result_path.is_file():raise RuntimeError('Native deployment result is required')
        summary=os.environ.get('GITHUB_STEP_SUMMARY')
        result=deployment_observation(json.loads(args.result_path.read_text()),suffix,Path(summary) if summary else None)
    if result.get('changed'):
        gh('POST',f"repos/{authority()['repository']}/actions/workflows/issue-organization.yml/dispatches",{'ref':'main'})
    print(json.dumps(result,indent=2))


if __name__=='__main__':main()
