#!/usr/bin/env bash
set -euo pipefail
echo 'Rollback: propõe um PR que reponha o commit_sha aprovado em projects/<project_id>.json.' >&2
echo 'Após merge, deploy.yml valida e aplica o rollback com drain. Consulta docs/GITOPS-DEPLOYMENT.md.' >&2
exit 64
