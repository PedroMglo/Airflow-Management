"""Trusted one-shot native Connection provisioner; input is validated request data."""

import json
import sys
from pathlib import Path

from provision_connections import (
    UnsupportedProvider,
    atomic_json,
    checked_connection,
    resolve,
    revoke_backend,
)
from resource_requests import authority

from validation.connections import certificate_only, public_connection, validate_request


def connectivity(conn_id, fields):
    try:
        connection = checked_connection(conn_id, fields)
    except UnsupportedProvider:
        return {"status": "PENDING_PROVIDER", "connectivity": "NOT_VERIFIED"}
    ok, _ = connection.test_connection()
    if ok is not True:
        return {"status": "PENDING_CONNECTIVITY", "connectivity": "FAIL"}
    return {"status": "VERIFIED", "connectivity": "PASS"}


def verify_worker(contract):
    from airflow.configuration import conf
    from airflow.secrets.local_filesystem import LocalFilesystemBackend

    if (
        conf.get("secrets", "backend")
        != "airflow.secrets.local_filesystem.LocalFilesystemBackend"
    ):
        return {"status": "PENDING_WORKER_BACKEND"}
    kwargs = json.loads(conf.get("secrets", "backend_kwargs"))
    if (
        kwargs.get("connections_file_path")
        != "/run/airflow-connections/connections.json"
    ):
        return {"status": "PENDING_WORKER_BACKEND"}
    connection = LocalFilesystemBackend(**kwargs).get_connection(
        contract["connection"]["conn_id"]
    )
    policy = authority()
    cert = certificate_only(contract, policy)
    if connection is None:
        return {"status": "PENDING_WORKER_BACKEND"}
    if (cert and connection.password is not None) or (not cert and not connection.password):
        return {"status": "PENDING_WORKER_BACKEND"}
    expected=public_connection(contract, policy)
    for field in ["conn_type", "host", "port", "schema", "login"]:
        if getattr(connection, field) != expected[field]:
            return {"status": "DRIFT"}
    if connection.extra_dejson != (expected["extra"] or {}):
        return {"status": "DRIFT"}
    fields = expected.copy()
    conn_id = fields.pop("conn_id")
    fields["password"] = connection.password
    return connectivity(conn_id, fields)


def main(*, credentials_file="/credentials.json", output_file="/out/connections.json"):
    data = json.load(sys.stdin)
    contract = data["contract"]
    conn_id = contract["connection"]["conn_id"]
    errors = validate_request(
        contract, conn_id + ".yml", contract["request"]["project_id"]
    )
    if errors:
        raise ValueError("Invalid native Connection request")
    if data["action"] == "verify":
        print(json.dumps(verify_worker(contract)))
        return
    output = Path(output_file)
    if data["action"] == "revoke":
        revoke_backend(contract,output)
        print(json.dumps({"status": "REVOKED"}))
        return
    if data["action"] != "grant":
        raise ValueError("Unknown administrative action")
    connection = resolve(contract, credentials_file)
    if connection is None:
        print(json.dumps({"status": "PENDING_CREDENTIALS"}))
        return
    outcome = connectivity(conn_id, connection)
    if outcome["status"] != "VERIFIED":
        print(json.dumps(outcome))
        return
    values = json.loads(output.read_text())
    values[conn_id] = connection
    atomic_json(output, values)
    print(json.dumps({"status": "VERIFIED", "connectivity": "PASS"}))


if __name__ == "__main__":
    main()
