---
name: consumer-bootstrap
description: Verificar bootstrap, conformidade e atualização segura.
---

Com o diff do standard, corre python -m unittest discover -s tests -p "test_consumer*.py". Compara árvores da mesma versão, componentes, hashes e segunda execução. Revê conflitos e falha parcial. Reporta alterações e limites da simulação sem criar repositórios.
