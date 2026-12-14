---
name: dlt-ingestion
description: Implementar ou corrigir ingestão incremental dlt.
---

Fixa pipeline_name, destino e chave. Define cursor e contrato de schema. Serializa escritores da mesma identidade. Testa carga, repetição e lote tardio em estado descartável. Propaga erros de load com raise_on_failed_jobs(). Nunca apagues checkpoints em retries.
