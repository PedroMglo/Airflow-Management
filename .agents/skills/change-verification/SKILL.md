---
name: change-verification
description: Verificar alterações e documentação antes de revisão.
---

Revê o diff e o estado Git. No consumidor corre os testes de airflow/tests e airflow-manager validate. No manager corre python -m unittest discover -s tests, ruff check scripts validation infrastructure tests e git diff --check. Atualiza a documentação aplicável. Regista versões, comandos, resultados e limitações sem expor dados privados.

Confere o OBS-01, os testes de rollback/retry e o número de eventos de Asset antes e depois de no-op. Distingue o contrato e os exemplos estáticos dos recibos realmente emitidos em ambiente autorizado.
