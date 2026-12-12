#!/usr/bin/env bash
set -euo pipefail
cd /home/pmglo/Projects/Airflow-Management
exec 8>.local/cd.lock
flock -n 8 || exit 75
[[ "$EXPECTED_REVISION" =~ ^[0-9a-f]{40}$ ]]
test -z "$(git status --porcelain)"
git fetch origin main
test "$(git rev-parse origin/main)" = "$EXPECTED_REVISION"
ci=$(gh run list --repo PedroMglo/Airflow-Management --workflow validate.yml --commit "$EXPECTED_REVISION" --status success --json headSha --jq '.[0].headSha // ""')
test "$ci" = "$EXPECTED_REVISION" || { echo 'Successful CI for this exact revision required' >&2; exit 1; }
git merge --ff-only origin/main
# No schema upgrade is performed by continuous deployment.
# Runtime upgrades require the documented pre-upgrade backup/migration procedure.
docker build --tag "airflow-management:git-$EXPECTED_REVISION" --iidfile .local/image.id .
cp .local/release.env .local/release.previous.env
python3 - <<'PYCODE'
from pathlib import Path
p = Path('.local/release.env')
s = p.read_text().splitlines()
image = Path('.local/image.id').read_text().strip()
p.write_text('\n'.join('AIRFLOW_RUNTIME_IMAGE='+image if x.startswith('AIRFLOW_RUNTIME_IMAGE=') else x for x in s)+'\n')
PYCODE
scripts/deploy.sh
