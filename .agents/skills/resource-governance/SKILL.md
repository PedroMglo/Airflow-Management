---
name: resource-governance
description: Conferir autorizações e revogação por ambiente.
---

Para cada alteração, compara o contrato e bindings em validation/governance.py com scripts/approval_registry.py e scripts/reconcile_resources.py. Confere origem, hash, PR, âmbito, expiração e consumidores ativos ou de rollback. Reporta recursos pendentes, inconsistentes e bloqueios. Não alteres grants.
