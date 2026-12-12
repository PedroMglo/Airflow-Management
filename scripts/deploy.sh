#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
exec 9>.local/deploy.lock
flock -n 9 || { echo 'Deployment already in progress' >&2; exit 75; }
test -z "$(git status --porcelain)" || { echo 'Commit reviewed changes first' >&2; exit 1; }
docker compose --env-file .local/release.env exec -T scheduler python /opt/airflow/management/assert_idle.py
python3 scripts/catalog.py --render .local/generated/airflow.cfg.candidate
docker compose --env-file .local/release.env config --quiet
cp .local/generated/airflow.cfg .local/generated/airflow.cfg.previous
cp .local/generated/airflow.cfg.candidate .local/generated/airflow.cfg
# force-recreate loads updated file bind mounts. Existing DagRuns must be drained
# before deployment; all projects in this first phase contain zero DAGs.
if docker compose --env-file .local/release.env up -d --force-recreate --wait --wait-timeout 240 &&
   docker compose --env-file .local/release.env exec -T dag-processor python /opt/airflow/management/validate_bundle.py &&
   docker compose --env-file .local/release.env exec -T worker python /opt/airflow/management/validate_bundle.py; then
  mkdir -p .local/receipts
  revision=$(git rev-parse HEAD)
  cp .local/release.env ".local/receipts/$revision.env"
  cp catalog/projects.json ".local/receipts/$revision.catalog.json"
  cp .local/generated/airflow.cfg ".local/receipts/$revision.cfg"
  printf '%s\n' "$revision" > .local/receipts/current
else
  cp .local/generated/airflow.cfg.previous .local/generated/airflow.cfg
  if test -f .local/release.previous.env; then cp .local/release.previous.env .local/release.env; fi
  docker compose --env-file .local/release.env up -d --force-recreate --wait --wait-timeout 240
  echo 'Candidate failed; previous stack configuration restored' >&2
  exit 1
fi
