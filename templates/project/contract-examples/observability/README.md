# Instrumentação de dados v1

`airflow/observability.yml` declara as operações reais pelo ID técnico,
DAG, tarefa e dataset. Declara também o produto e o Asset nas operações de
publicação e de entrega. Os exemplos usam um projeto sintético. Se o
projeto já tem essas operações, adapta o exemplo de declaração e cria casos
sintéticos em `airflow/tests/integration/observability/events.json`.
Se o projeto ainda não tem operações de dados, conserva o mapa vazio.

| Operação | Fonte de evidência |
| --- | --- |
| Verificar a fonte | Resultado do controlo leve, revisão e watermark por hash. `changed`, `no_change`, `no_data`, `inaccessible`, `failed` e `skipped` têm significados distintos. |
| Escrita e partições | Reutiliza recibos e métricas dlt, dbt ou SQL. Regista o identificador estável da operação e confirma a escrita na mesma transação quando possível. |
| Qualidade | Usa o resultado da regra e a versão. Associa os hashes do input e transformação ao resultado que autoriza publicação. Referencia artefactos dbt por hash. |
| Publicar | Grava o recibo de publicação após commit e qualidade. Associa a versão, o Asset e o resultado de qualidade do mesmo dataset e versões. |
| Entregar o Asset | Usa a tarefa Airflow que entrega a publicação confirmada. Regista ou reconcilia a entrega pela identidade da publicação, incluindo falhas de transporte. |

O evento usa UTC, o SHA completo do bundle, o hash SHA-256 dos bytes UTF-8
do run ID, a tarefa, o índice mapeado e a tentativa do SDK. Usa o ID
OpenLineage somente quando observado. Usa IDs técnicos aprovados, hashes e
códigos de erro fixos. Dados de negócio, SQL, credenciais e caminhos de
documentos permanecem fora dos exemplos, logs, XCom e facets.

Em no-op, termina a verificação com o estado adequado. A tarefa que declara
um outlet fixo termina como skipped se não tiver nova publicação. O sucesso
da tarefa com um outlet fixo faz o Airflow emitir um evento para esse Asset.
Numa tarefa que pode resolver vários Assets durante a execução, usa as APIs
nativas para resolver apenas os que correspondem a publicações válidas.
Confirma no ambiente autorizado que retries e reconciliação conservam a
identidade da publicação e não emitem a mesma entrega outra vez.

Cada contador representa linhas. Zero significa que a contagem foi medida
e deu zero. Um contador desconhecido fica nulo ou ausente no log.
`exact` e `estimated` identificam a precisão e `origin` identifica a
fonte. O recibo PostgreSQL conserva contagens exatas; estimativas mantêm
a origem e a precisão no evento de log. A cobertura tem escala de 0 a 1.
As partições lógicas têm janelas absolutas fechadas à esquerda e abertas à
direita. Freshness usa a cadência e a cobertura aprovadas para o produto.

Executa `airflow-manager validate --json` e verifica o OBS-01. O teste
estático valida o contrato e as sequências sintéticas. Para publicação real,
confirma o commit, qualidade, evento de Asset e lineage no ambiente de
execução. Em falha de auditoria, suspende a publicação e revalida o estado
da operação. Em falha de transporte OpenLineage, reconcilia os eventos
nativos preservados, sem voltar a ingerir dados.
