---
name: consumer-compliance
description: Verificar estrutura e contrato do projeto.
---

Executa `airflow-manager validate --json` na raiz. Confere a origem e os componentes em airflow/project.yml. Investiga cada falha antes de propor `update --dry-run`. Preserva configurações locais e não alteres o manager.

Revê `airflow/observability.yml` e as fixtures do OBS-01. Procura dupla publicação, contagens sem medição, evidência de qualidade fora do input e exposição de identificadores privados.
