# dlt OSS — PROJECT

Estrutura baseada no `dlt init <nome> postgres` oficial: a pasta `.dlt/` é
relativa à raiz do projeto dlt. `sources/` e `pipelines/` são organização Python
do consumidor, não configuração especial do dlt. Não adicionar `__init__.py`
na raiz `airflow/dlt/`, para evitar confusão com a biblioteca instalada `dlt`.
Não há fontes nem pipelines de negócio nesta fase.

Antes de importar dlt, executar com cwd nesta pasta ou definir explicitamente
`DLT_PROJECT_DIR` para esta pasta e `DLT_CONFIG_FOLDER=.dlt`. O DAG técnico passa
o caminho do bundle versionado. Nunca depender do cwd do scheduler/worker.
`DLT_DATA_DIR=/opt/airflow/project-state/PROJECT` é persistente e isolado;
as pipelines usam o subdiretório pipelines/ através do mecanismo oficial.
Nunca guardar checkpoints dentro do bundle Git ou incluir run_id no pipeline_name.

Runtime: `/opt/airflow/runtimes/PROJECT-dlt/bin/python`, com dlt[postgres]
fixado no gestor. Tasks nativas `@task.external_python` executam a biblioteca;
sem serviço, scheduler, runner dlt ou `dlt deploy`. Toda a ingestão futura fica
nesta pasta; DAGs só orquestram; os restantes scripts ficam em scripts/.

Credenciais de destinos/fontes são injetadas no processo da task por ambiente
(por exemplo DESTINATION__POSTGRES__CREDENTIALS) ou mecanismo oficial de secrets;
não versionar secrets.toml, DSNs, passwords, tokens ou state. Configuração pública
fica em config.toml. Não usar credenciais de metadados para ingestão de negócio.

Contrato futuro: carregar exclusivamente em *_raw, nomes estáveis por projeto e
pipeline, restore_from_destination=true, retries Airflow e uma só execução por
pipeline (pool de um slot e max_active_runs=1). Incremental/checkpoints/sync são
os oficiais do dlt; não implementar checkpoint próprio. Idempotência exige keys,
write_disposition e cursor apropriados ao contrato da fonte; append por si só
não elimina duplicados. dbt possui as transformações staging/intermediate/marts.

Recuperação: preservar diretório e pacotes pendentes; retomar com o mesmo nome,
destino/dataset e configuração. Sem diretório local, dlt restaura o estado do
destino após cargas bem-sucedidas. Nunca usar dev_mode, full_refresh, drop/sync
ou apagar estado como rotina. Backup/rollback inclui o estado e a base raw;
rollback de código não deve recuar automaticamente o cursor/dados.
