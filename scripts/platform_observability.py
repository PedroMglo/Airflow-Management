"""Native health/SMTP + GitHub Issues incident deduplication, invoked by Actions."""

import argparse
import hashlib
import html
import json
import shutil
import subprocess
from datetime import UTC, datetime
from pathlib import Path

import yaml
from resource_requests import ROOT, authority, gh, pages

LABEL = "platform:incident"
PENDING = "alert:pending"


def native_send(title,body):
    receipt=json.loads((ROOT/'.local/deployments/current.json').read_text())
    channel=yaml.safe_load((ROOT/'policies/alerts.yml').read_text())['profiles']['high']['channel']
    code="""import json,sys
from platform_alerts import configure_smtp
if not configure_smtp():raise RuntimeError('SMTP credential pending')
from airflow.providers.smtp.notifications.smtp import SmtpNotifier
request=json.load(sys.stdin)
SmtpNotifier(smtp_conn_id='platform_smtp',to=request['to'],subject=request['subject'],html_content=request['body']).notify({})
"""
    result=subprocess.run(['docker','run','--rm','--network','bridge','--user','1000:0',
        '--cap-drop','ALL','--security-opt','no-new-privileges','--read-only','--memory','384m','--cpus','1',
        '--pids-limit','64','--tmpfs','/tmp:rw,size=64m,uid=1000,gid=0',
        '--env','AIRFLOW_HOME=/tmp/airflow',
        '--volume',str(ROOT/'.local/secrets/platform-smtp.json')+':/run/airflow-secrets/platform-smtp.json:ro,z',
        '--entrypoint','python','-i',receipt['image'],'-c',code],
        input=json.dumps({'to':channel['to'],'subject':title,'body':body}),text=True,
        capture_output=True,check=False,timeout=90)
    if result.returncode:raise RuntimeError('Native SMTP notification failed; incident remains pending')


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
        if running != "true" or status != "healthy":
            result.append(name + ": " + ("stopped" if status == "healthy" else status))
    if batch.returncode and not result:
        result.append("Docker inspection incomplete")
    return result


def faults():
    names = [
        "api",
        "scheduler",
        "dag-processor",
        "worker",
        "triggerer",
        "marquez",
        "marquez-web",
        "redis",
    ]
    containers = ["airflow-management-" + name + "-1" for name in names] + [
        "pmglo-postgresql"
    ]
    result = container_faults(containers)
    receipt = json.loads((ROOT / ".local/deployments/current.json").read_text())
    states = json.loads(
        (ROOT / ".local/generated/authorization/resources.json").read_text()
    )["resources"]
    for project in receipt["projects"]:
        for request in project.get("resource_requirements", []):
            key = project["id"] + ":" + request["kind"] + ":" + request["id"]
            value = states.get(key, {})
            if (
                value.get("status") != "VERIFIED"
                or value.get("request_sha256") != request["request_sha256"]
            ):
                result.append(key + ": " + value.get("status", "MISSING"))
            elif value.get("expires_at") and datetime.fromisoformat(
                value["expires_at"]
            ) <= datetime.now(UTC):
                result.append(key + ": EXPIRED")
    return result


def reconcile_incident(key, errors):
    config = authority()
    base = "repos/" + config["repository"]
    marker = "<!-- airflow-platform-alert:" + key + " -->"
    authors = {"github-actions[bot]", *config.get("administrators", [])}
    issues = pages(base + "/issues?state=open")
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
        labels = {v["name"] for v in gh("GET", base + "/labels?per_page=100")}
        for label in [LABEL, PENDING]:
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
                "labels": [LABEL, PENDING],
            },
        )
        changed = True
    pending = any(v["name"] == PENDING for v in issue["labels"])
    if pending:
        native_send(
            "[Airflow-Management] Incidência: " + key,
            "<p>"
            + html.escape("; ".join(errors))
            + '</p><p><a href="'
            + issue["html_url"]
            + '">Incidência operacional</a></p>',
        )
        labels = [v["name"] for v in issue["labels"] if v["name"] != PENDING]
        gh("PATCH", base + f"/issues/{issue['number']}", {"labels": labels})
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
        "email_sent": pending,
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
    archive = latest / (latest.name + ".tar.gpg")
    if (
        latest.is_symlink()
        or receipt.is_symlink()
        or archive.is_symlink()
        or not archive.is_file()
    ):
        return "BLOCKED"
    record = json.loads(receipt.read_text())
    if record.get("status") != "LOCAL_CAPTURE_PASS":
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


def maintenance(summary):
    """Report only fixed labels and aggregate measurements. Never reconcile or notify."""
    state = ROOT / ".local"
    checks = [
        (
            "Saúde e autorizações",
            lambda: "FAIL" if faults() else "PASS",
            "Verificar containers, hashes e expirações",
        ),
        (
            "Certificados locais",
            lambda: certificates(state),
            "Verificar validade e planear rotação se restarem até 30 dias",
        ),
        (
            "Último backup local",
            lambda: backup_check(state),
            "Comparar SHA-256 do ciphertext e ensaiar restauro separado",
        ),
    ]
    report = [
        "## Manutenção em leitura · DEV/conformidade",
        "",
        "| Controlo | Estado | Seguimento |",
        "|---|---|---|",
    ]
    success = True
    for title, check, action in checks:
        try:
            status = check()
        except (OSError, ValueError, TypeError, KeyError, subprocess.SubprocessError):
            status = "NOT_VERIFIED"
        report.append(f"| {title} | {status} | {action} |")
        success = success and status == "PASS"
    usage = shutil.disk_usage(state)
    report.extend(
        [
            "",
            f"Espaço livre no estado administrativo — {usage.free // (1024**2)} MiB de {usage.total // (1024**2)} MiB.",
            "Sem alterações. O hash local não comprova cópia externa, decifragem ou restauro.",
        ]
    )
    with summary.open("a") as stream:
        stream.write("\n".join(report) + "\n")
    return success


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--event",
        choices=["health", "deployment_failure", "deployment_success", "maintenance"],
        default="health",
    )
    parser.add_argument("--result-path", type=Path)
    args = parser.parse_args()
    if args.event == "maintenance":
        if not args.result_path:
            parser.error("--result-path required for maintenance")
        raise SystemExit(0 if maintenance(args.result_path) else 1)
    if args.event == "health":
        result = reconcile_incident("health", faults())
    elif args.event == "deployment_failure":
        result = reconcile_incident(
            "deployment",
            [
                "O workflow de deployment falhou; consultar os logs oficiais do GitHub Actions."
            ],
        )
    else:
        if not args.result_path or not args.result_path.is_file():
            raise RuntimeError("Native deployment result is required")
        state = json.loads(args.result_path.read_text())["status"]
        result = (
            reconcile_incident("deployment", [])
            if state in ["PASS", "UNCHANGED"]
            else {"status": state, "changed": False}
        )
    if result.get("changed"):
        gh(
            "POST",
            f"repos/{authority()['repository']}/actions/workflows/issue-organization.yml/dispatches",
            {"ref": "main"},
        )
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
