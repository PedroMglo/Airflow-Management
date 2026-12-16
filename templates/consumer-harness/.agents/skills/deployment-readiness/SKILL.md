---
name: deployment-readiness
description: Preparar evidência para validação de uma versão.
---

Confirma air-dev em development ou main em production, SHA, lock e plano de rollback em airflow/docs/runbook.md. Valida localmente e regista os testes ainda pendentes. Acompanha o pedido criado pelo manager. Não escrevas no manager nem publiques diretamente.

Confirma que os DAGs declarados para auditoria constam da análise nativa. Para publicação real, procura a evidência de commit, qualidade e entrega do Asset na revisão e ambiente em causa.
