---
name: deployment-attestation
description: Interpretar PRE e POST sem conceder estados.
---

Com validation.json ou receipt.json verifica SHA, revisão, inputs e ambiente. Localiza cada check em validation/evidence.py e o produtor em scripts/deployment_requests.py ou scripts/gitops_deploy.py. Reporta IDs bloqueados, evidências em falta e teste de correção. Nunca atribuas PASS manualmente nem reutilizes evidência incompatível.
