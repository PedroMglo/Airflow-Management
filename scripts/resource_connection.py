"""Run native provider checks in the approved platform image, without consumer code."""
import json
import re
import subprocess
from pathlib import Path

from platform_environment import environment, runtime_uid, state_root, worker_backend
from provision_connections import atomic_json
from resource_provisioning import inspect_worker, worker_identity
from resource_requests import ROOT, authority

from validation.connections import POSTGRES_CLIENT_CERTIFICATE, certificate_only


def credential_inputs_ready(item):
    """Check input presence before staging; native backend/provider still validate.

    Only the approved administrative JSON store is read. No secret is returned,
    connection URI interpreted, provider imported or network operation performed.
    """
    folder=state_root(root=ROOT)/'secrets'
    path=folder/'connection-credentials.json'
    try:
        if path.is_symlink() or not path.is_file():return False
        contract = item['request']
        binding = item.get('bindings', {})
        cert = certificate_only(contract, authority())
        expected_mode = POSTGRES_CLIENT_CERTIFICATE if cert else None
        if binding.get('authentication') != expected_mode:
            return False
        values=json.loads(path.read_text())
        ref=contract['credentials']['secret_ref']
        value=values.get(ref) if isinstance(values,dict) else None
        connection=binding.get('connection',contract['connection'])
        login=connection.get('login')
        if cert:
            if (not isinstance(value, dict) or value.get('conn_type') != 'postgres'
                    or value.get('login') != login or 'password' not in value
                    or value['password'] is not None):
                return False
        elif not isinstance(value, (dict, str)) or not value or (isinstance(value, dict) and not value.get('password')):
            return False
        for field,target in (connection.get('extra') or {}).items():
            if not isinstance(target,str) or not target.startswith('/run/project-secrets/'):continue
            if not isinstance(login,str) or not re.fullmatch('[a-z][a-z0-9_]{0,62}',login):return False
            if field not in {'sslcert','sslkey','sslrootcert'}:return False
            name='ca.crt' if field=='sslrootcert' else login+('.key' if field=='sslkey' else '.crt')
            file=folder/name
            if file.is_symlink() or not file.is_file():return False
        return True
    except (OSError,ValueError,TypeError,KeyError):return False


def credential_mounts(worker, connection):
    """Use only individual read-only files already present on this worker."""
    folder = (state_root(root=ROOT)/'secrets').resolve()
    mounts = []
    for path in sorted(
        {
            v
            for v in (connection.get("extra") or {}).values()
            if isinstance(v, str) and v.startswith("/run/project-secrets/")
        }
    ):
        matches = [m for m in worker["Mounts"] if m["Destination"] == path]
        if len(matches) != 1 or matches[0]["RW"] or matches[0]["Type"] != "bind":
            raise ValueError("Missing reviewed worker file mount")
        source = Path(matches[0]["Source"])
        if (
            source.is_symlink()
            or source.resolve().parent != folder
            or not source.is_file()
            or source != source.resolve()
            or ":" in str(source)
            or not re.fullmatch(r"/run/project-secrets/[a-zA-Z0-9_.-]+", path)
            or path.rsplit("/", 1)[1] in (".", "..")
        ):
            raise ValueError("Invalid worker file mount")
        mounts.extend(["-v", str(source) + ":" + path + ":ro"])
    return mounts


def provision_connection(item, *, network, action="grant"):
    _, worker = inspect_worker(item["project_id"])
    if (
        not network
        or network.get("container_id") != worker["Id"]
        or network.get("default_policy") != "drop"
        or worker["HostConfig"].get("NetworkMode") in (None, "", "host", "none")
    ):
        return "PENDING_NETWORK_POLICY", {}
    expected = {
        key: network.get(key) for key in ("network_namespace", "worker_boot_id")
    }
    if not all(expected.values()) or worker_identity(worker["Id"]) != expected:
        return "PENDING_NETWORK_POLICY", {}
    if (
        action == "grant"
        and (not (state_root(root=ROOT)/'secrets/connection-credentials.json').is_file()
             or (item.get('bindings', {}).get('authentication') == POSTGRES_CLIENT_CERTIFICATE
                 and not credential_inputs_ready(item)))
    ):
        return "PENDING_CREDENTIALS", {
            "backend": "airflow.secrets.local_filesystem.LocalFilesystemBackend"
        }
    policy=authority()
    out = worker_backend(item['project_id'],policy,root=ROOT)
    out.mkdir(mode=0o700, parents=True, exist_ok=True)
    if not (out / "connections.json").exists():
        # Preserve platform Git source connection, never import old unapproved data credentials.
        original = json.loads((state_root(root=ROOT)/'secrets/connections.json').read_text())
        from deployments import load_manifests, project_binding
        registered=[project_binding(m) for m in load_manifests()]
        assigned=policy['project_profiles'][item['project_id']]
        source_ids={p['git_conn_id'] for p in registered if policy['project_profiles'].get(p['id'])==assigned}
        source = {key: value for key, value in original.items() if key in source_ids}
        atomic_json(out / "connections.json", source)
    if not (out / "variables.json").exists():
        variables=json.loads((state_root(root=ROOT)/'secrets/variables.json').read_text())
        # Runtime variables contain administrative paths, not credentials.
        atomic_json(out/'variables.json',{k:v for k,v in variables.items() if k.startswith(item['project_id'].replace('-','_')+'_')})
    command = [
        "docker",
        "run",
        "--rm",
        "--network",
        "container:" + worker["Id"],
        "--user",
        f"{runtime_uid()}:0",
        "--cap-drop",
        "ALL",
        "--security-opt",
        "no-new-privileges",
        "--read-only",
        "--env",
        "AIRFLOW_MANAGEMENT_ENVIRONMENT="+environment()["id"],
        "--tmpfs",
        "/tmp:rw,size=64m",
        "--memory",
        "512m",
        "--cpus",
        "1",
        "--entrypoint",
        "python",
        "-i",
        "-v",
        str(out) + ":/out:rw,z",
        "-v",
        str(state_root(root=ROOT)/'secrets/connection-credentials.json')
        + ":/credentials.json:ro,z",
    ]
    command += credential_mounts(worker, item["request"]["connection"])
    command += [worker["Image"], "/opt/airflow/management/native_connection.py"]
    # Both deployment and reconciliation hold .local/deploy.lock. Keep the
    # last published backend in memory only until the effective worker replies.
    backend = out / "connections.json"
    previous = json.loads(backend.read_text())
    confirmed = False
    try:
        record = native_result(command, action, item["request"])
        if action == "grant" and record["status"] == "VERIFIED":
            record = native_result(
                [
                    "docker",
                    "exec",
                    "-i",
                    worker["Id"],
                    "python",
                    "/opt/airflow/management/native_connection.py",
                ],
                "verify",
                item["request"],
            )
            if worker_identity(worker["Id"]) != expected:
                return "PENDING_NETWORK_POLICY", {}
        confirmed = record["status"] == "VERIFIED"
        return record["status"], {
            "backend": "airflow.secrets.local_filesystem.LocalFilesystemBackend",
            "connectivity": record.get("connectivity"),
            "worker_hostname": worker["Config"]["Hostname"],
        }
    finally:
        if (
            action == "grant"
            and not confirmed
            and json.loads(backend.read_text()) != previous
        ):
            atomic_json(backend, previous)


def native_result(command, action, contract):
    result = subprocess.run(
        command,
        input=json.dumps({"action": action, "contract": contract}),
        text=True,
        capture_output=True,
        check=False,
        timeout=60,
    )
    if not result.returncode:
        # Only the last line from the trusted entrypoint is a receipt.
        lines = result.stdout.rstrip().splitlines()
        if lines and lines[-1].startswith('{"status"'):
            record = json.loads(lines[-1])
            if record["status"] != "VERIFIED" or record.get("connectivity") == "PASS":
                return record
    raise RuntimeError("Missing or incomplete native Connection receipt")
