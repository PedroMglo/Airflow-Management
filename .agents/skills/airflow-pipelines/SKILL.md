---
name: airflow-pipelines
description: Criar ou alterar DAGs TaskFlow no Airflow 3.
---

Usa airflow.sdk e providers oficiais. Evita I/O durante import. Usa o intervalo lógico da execução, limita retries e testa duas execuções da mesma partição. Verifica erros de parsing no runtime autorizado.

Declara as operações de dados em `airflow/observability.yml`. Reutiliza recibos e identifica a tentativa com o contexto nativo. Faz skip da tarefa com outlet fixo em no-op; a entrega do Asset depende de commit, validação e uma publicação relevante.
