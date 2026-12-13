# Projeto Airflow

Substituir as identidades de exemplo em `project.yml`, selecionar componentes,
remover dlt/dbt inativos e resolver um único `requirements.lock` com hashes.
Os DAGs contêm orquestração; ingestão pertence a `dlt/`, SQL de negócio a `dbt/`
e código especializado a `scripts/`.

Os pedidos opcionais ficam em `contracts/{connections,runtimes,resources,access}`.
São pedidos administrativos, não autorizações. Cada pedido tem todos os campos
v1 e uma `request.justification` em português. Secrets e estado de execução não
são versionados. O manager promove apenas commits e recursos autorizados.
