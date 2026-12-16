---
name: dbt-modeling
description: Alterar modelos, snapshots e testes dbt.
---

Usa source e ref entre staging, intermediate e marts. Define unique_key e janela para eventos tardios. Justifica snapshots SCD e testa intervalos. Executa dbt parse e dbt build em destino descartável. Confere freshness e contratos na publicação.

Usa os artefactos nativos para comprovar qualidade e guardar a referência por hash. Deixa nulas as contagens que o adapter não distingue. Uma publicação vincula a validação ao dataset, ao input e à transformação concretos.
