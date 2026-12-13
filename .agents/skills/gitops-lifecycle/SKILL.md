---
name: gitops-lifecycle
description: Rever pedidos de deployment, reconciliação e rollback.
---

Cruza o manifesto com scripts/deployment_requests.py e scripts/gitops_deploy.py. Segue SHA, origem, ambiente, aprovações, drain e transição RESUMING. Executa test_deployment_requests.py e test_rollout.py localmente por unittest discover. Regista divergências entre versão desejada, observada e recuperável. Não publiques nem aproveites credenciais.
