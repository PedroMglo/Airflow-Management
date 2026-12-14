# Consumer CLI (offline)

Install from a reviewed manager checkout using Python 3.12+:

```sh
python -m pip install .
airflow-manager --version
```

Run inside a consumer worktree: `airflow-manager init --dry-run`, then `airflow-manager init`, `airflow-manager validate`, `airflow-manager update --dry-run`. Use `--json` for automation. On initialization optionally supply `--project-id`, `--repository owner/name`, `--environment development|production`, `--components airflow,dlt,dbt`.

The CLI does not create remote repositories, push, request approvals, provision resources, execute DAGs or access credentials. Local PASS is not runtime/remote certification. No Git origin means SCAFFOLD_ONLY and pending onboarding. Existing files are preserved, unknown managed workflows cause a conflict, and only the command's own writes are rolled back upon validation failure. Manager profiles and private policies are not distributed. Remote onboarding and consumer harness rollout remain separate from this delivery.
