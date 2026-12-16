#!/usr/bin/env bash
set -euo pipefail

fixture=$(cd -- "$(dirname -- "$0")" && pwd)
if [ "$#" -ne 1 ]; then
    echo "Provide an audited local Airflow 3.4 image reference" >&2
    exit 2
fi
docker run --pull=never --rm --network none --read-only \
    --tmpfs /tmp:rw,size=256m --cap-drop ALL --security-opt no-new-privileges \
    --memory 1g --cpus 2 --pids-limit 128 --user 1000:0 \
    --mount "type=bind,source=$fixture,target=/candidate,readonly" \
    --entrypoint bash "$1" -ceu '
        export HOME=/tmp USER=fixture LOGNAME=fixture AIRFLOW_HOME=/tmp/airflow PYTHONPATH=/candidate
        export AIRFLOW__DATABASE__SQL_ALCHEMY_CONN=sqlite:////tmp/airflow-test.db
        export AIRFLOW__CORE__LOAD_EXAMPLES=false AIRFLOW__CORE__DAGS_FOLDER=/candidate
        export AIRFLOW__OPENLINEAGE__DISABLED=true
        export AIRFLOW__CORE__AUTH_MANAGER=airflow.api_fastapi.auth.managers.simple.simple_auth_manager.SimpleAuthManager
        export AIRFLOW__CORE__SIMPLE_AUTH_MANAGER_ALL_ADMINS=true
        AIRFLOW__API_AUTH__JWT_SECRET=$(python -c "import secrets; print(secrets.token_hex(32))")
        export AIRFLOW__API_AUTH__JWT_SECRET
        airflow db migrate >/tmp/migration.log 2>&1 || { tail -35 /tmp/migration.log; exit 1; }
        python -B /candidate/probe.py >/tmp/probe.log 2>&1 || {
            tail -65 /tmp/probe.log
            if [ -f /tmp/observability-api.log ]; then tail -30 /tmp/observability-api.log; fi
            exit 1
        }
        tail -n 1 /tmp/probe.log
    '
