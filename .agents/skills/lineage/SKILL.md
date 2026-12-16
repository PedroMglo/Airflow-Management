---
name: lineage
description: Verificar lineage de Assets e produtos de dados.
---

Concilia os nomes físicos no dicionário e os eventos OpenLineage de origem e destino. Confirma parent run no Marquez. Regista lacunas de colunas e omite valores sensíveis. Publica o Asset só após testes de qualidade.

Usa o UUID observado do provider no recibo quando estiver disponível. Distingue publicação persistida, entrega do Asset e transporte OpenLineage. Recupera o transporte pelos mecanismos oficiais sem repetir a escrita.
