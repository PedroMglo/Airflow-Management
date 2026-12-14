# Consumer CLI (offline)

Install from a reviewed manager checkout using Python 3.12+:

```sh
python -m pip install .
airflow-manager --version
```

Run inside a consumer worktree: `airflow-manager init --dry-run`, then `airflow-manager init`, `airflow-manager validate`, `airflow-manager update --dry-run`. Use `--json` for automation. On initialization optionally supply `--project-id`, `--repository owner/name`, `--environment development|production`, `--components airflow,dlt,dbt`.

The CLI does not create remote repositories, push, request approvals, provision resources, execute DAGs or access credentials. Local PASS is not runtime/remote certification. No Git origin means SCAFFOLD_ONLY and pending onboarding. Existing files are preserved, unknown managed workflows cause a conflict, and only the command's own writes are rolled back upon validation failure. Manager profiles and private policies are not distributed. Remote onboarding, App configuration and actual agent invocation remain separate from local validation.

## Consumer-only harness

New `init` scaffolds include the selected agents and skills by default. Use `init --no-harness` for an installation without developer AI configuration. Existing projects are unchanged unless you explicitly run `update --harness --dry-run` and then `update --harness`. A previously installed harness is retained and validated automatically. Unknown/custom files (including active hooks) are preserved; conflicting managed files cause a failure before any write. The marker is local tooling metadata, not a deployment contract. The manager's deployment checks do not require these optional assets. No hook is activated, no model is called and no administrative role or credential is distributed.

## Build and installation evidence

The full CI builds two wheels independently from the reviewed Git tree with a fixed SOURCE_DATE_EPOCH, compares their bytes, and prints the SHA-256. It checks the archive against the consumer module/asset inventory and sanitized provider policy, then installs into a fresh venv from the hash-locked dependency wheelhouse using --no-index. The minimal and full synthetic scaffolds exercise init, validate and update. This proves local distribution only; it is not a published release, remote approval or runtime attestation.

For offline distribution, obtain the full reviewed commit and the matching CI wheel checksum through a trusted channel, build with the same pinned backend and fixed epoch, verify the SHA-256, then install from a verified dependency wheelhouse. Do not copy the manager checkout, grants, or credentials into consumer repositories.
