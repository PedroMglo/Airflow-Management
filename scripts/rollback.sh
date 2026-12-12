#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
revision=${1:?Pass a previously validated management commit SHA}
[[ "$revision" =~ ^[0-9a-f]{40}$ ]]
exec 9>.local/deploy.lock
flock -n 9 || exit 75
# Receipts contain no credentials. Preserve all DB data and volumes.
docker compose --env-file .local/release.env exec -T scheduler python /opt/airflow/management/assert_idle.py
test -f ".local/receipts/$revision.cfg"
test -f ".local/receipts/$revision.env"
cp ".local/receipts/$revision.env" .local/release.env
cp ".local/receipts/$revision.cfg" .local/generated/airflow.cfg
docker compose --env-file .local/release.env up -d --force-recreate --wait --wait-timeout 240
printf '%s\n' "$revision" > .local/receipts/current
echo 'Runtime and bundle configuration restored. Revert catalogue in Git before the next deployment.'
