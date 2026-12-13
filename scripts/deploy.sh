#!/usr/bin/env bash
set -euo pipefail
# Reviewed main and native Actions own validation, drain, application and receipts.
exec gh workflow run deploy.yml --repo PedroMglo/Airflow-Management --ref main
