# Data Platform Project Contract 1.0

Aplica-se aos projetos novos e à referência de conformidade. O manifesto
`airflow/project.yml`, validado por project.schema.json (JSON Schema2020-12),
contém só metadados, componentes e pedidos de recursos. A autorização efetiva
está nas políticas e registos de autorização do manager; nenhuma chave do consumidor concede privilégios.

## MUST — bloqueante

- CONTRACT-01: schema válido, project_id único, owner/repository, environment e
  criticidade explícitos. Sem secrets, schedules ou definições de pipelines/modelos.
- STRUCT-01: airflow/{project.yml,README.md,.airflowignore,requirements.txt,
  requirements.lock,dags,scripts,tests,docs}. DAGs organizados por domínio funcional
  ingestion/transformation/maintenance/monitoring. Docs architecture/data_dictionary/runbook.
- STRUCT-02: dlt ativo exige dlt/{.dlt/config.toml,sources,pipelines,README.md};
  dbt ativo exige dbt_project.yml, models/{staging,intermediate,marts}, macros,
  snapshots,seeds,tests,analyses. Componentes inativos não exigem estas pastas.
- DEPS-01: requirements.lock com hashes é a única resolução do ambiente Python
  consumidor; manager fixa o hash aprovado. dbt/Airflow têm locks separados por
  ambientes distintos, não cópias concorrentes do lock consumidor.
- DAG-01: APIs públicas airflow.sdk/providers; IDs project.domain.operation;
  tags project/domain/type/criticality; owner, descrição/doc, schedule explícito,
  timezone/start_date determinísticos, catchup, retries/delay, timeouts e limites.
- DAG-02: apenas orquestração nos DAGs; dlt em dlt/, SQL em dbt/, especializados
  em scripts/. Nenhum I/O externo, SQL, instalação ou secrets durante parsing.
- AUTH-01: Connections/Pools/runtime pedidos pertencem aos conjuntos aprovados;
  código não pode autoconceder recursos. Não usar superuser, metadados Airflow
  ou credenciais de outro ambiente/projeto. Autores de DAG são de confiança;
  validação, RBAC e Cluster Policies não são uma sandbox.
- EXEC-01: SHA aprovado imutável, bundle airflow/ completo, runtime e lock
  compatíveis. Workers usam os recursos da versão do run, não um path móvel.
  Sem dependências instaladas no parsing/tasks; sem paths específicos do host.
- STATE-01: dlt com identidade estável, working_dir por projeto/ambiente e pool
  single-writer, estado persistido/restaurável; falhas de load não são sucesso.
- DBT-01: source()/ref(), schemas físicos validados, docs/granularidade/tests
  proporcionais, artefactos nativos por run preservados; qualidade falhada falha a task.
- DATA-01: referência é exclusivamente sintética/conformance, desativada por
  defeito; não dispara consumidores reais; Assets só após sucesso e qualidade.
- OBS-01: logs nativos, logging Python, correlação Airflow/dlt/dbt e retenção;
  lineage real com identidade física canónica, parents e facets mínimas.
- SEC-01: secrets fora de Git/logs/lineage; candidatos executados em isolamento
  sem secrets de produção, rede desnecessária, host privilegiado ou docker.sock.
- ACCEPT-01: validações positivas/negativas, execução real e recuperação,
  aprovação/deployment/rollback comprovados; preservar dados/checkpoints no rollback.

## SHOULD — exceção justificada

TaskGroups quando houver etapas funcionais, Asset-aware scheduling quando houver
consumo real, schema/data contracts, freshness e snapshots quando aplicáveis,
unit tests dbt para lógica relevante, reconciliação e documentação de granularidade.
ALERT-DELIVERY: notifiers/callbacks e canal testado; exceção ALERT-CHANNEL-001
aprovada pelo owner adia a escolha/ativação do canal (policies/exceptions.yml).

## MAY

Dynamic Task Mapping, branches, sensores/deferrable, dimensions/facts, custom
macros, modelos incrementais e snapshots conforme a natureza do projeto. Não
criar componentes ou grupos vazios apenas para cumprir um desenho visual.

## Exceções e evolução

Exceções pertencem ao manager: ID, requisito, scope, justificação, aprovador,
data, validade/revisão. Não podem desativar proteção de secrets ou alterar o
âmbito autorizado. Sem requisito aplicável: NOT APPLICABLE, com motivo.
Relatórios: PASS/FAIL/WARNING/APPROVED EXCEPTION/NOT APPLICABLE; MUST FAIL bloqueia.
Versões1.x apenas acrescentam capacidades compatíveis; incompatibilidade exige
v2, migração explícita e compatibilidade de runtime testada. Sem atualização
silenciosa de contratos ou exceções criadas pelo consumidor.

## Connection Request Contract v1

CONN-01 (MUST): cada Connection pedida tem um contrato individual completo em
`airflow/contracts/connections/<conn_id>.yml` e DAGs dependentes explícitos. Schema fechado, password
null, extras oficiais seguros e Secrets Backend aprovado. Pedidos não concedem
privilégios. CONN-02 (MUST): merge por administrador autorizado de um PR de
aprovação ligado ao hash imutável; credenciais resolvidas e conectividade
validada antes de executar tasks dependentes. Comentários não concedem recursos.
Tags e pausa são apresentação; a execução exige controlos efetivos. Quando não
puderem ser garantidos, apenas preview isolado ou não promoção de código.
A localização antiga `airflow/connections/` é um alias de migração compatível.

Para destinos HTTPS externos, o gestor pode acrescentar um binding
`https_proxy` a um pedido de rede TCP 443. O pedido conserva o hostname de origem.
O binding inclui a identidade do proxy, o listener dedicado ao destino e o
digest da configuração. Uma alteração ao binding exige nova aprovação. O worker
mantém a ACL de rede e o cliente valida o certificado TLS do serviço de origem.

JUSTIFICATION-01 (MUST): request.justification é redigida em português, com a
finalidade concreta e o âmbito do pedido. Identificadores, nomes de campos,
valores nativos e referências técnicas mantêm os formatos originais. A revisão
do PR confirma a clareza e o idioma; não se presume uma prova linguística a
partir de JSON Schema. Templates e mensagens geradas usam português.

### Entrega efetiva e destinos HTTPS públicos

A autorização de um contrato é distinta da disponibilidade no worker. O manager
pode registar referências de credenciais, volumes aninhados privados e um destino
HTTPS literal já aprovado sem modificar os campos do pedido. As passwords,
certificados e perfis OAuth permanecem no backend/estado privado; não os deduzir
de outro consumidor nem de credenciais de coleta cloud. Registos de autorização
inalterados são reutilizados pelo hash, com revalidação da proveniência.

A autoridade administrativa pode selecionar resolução DNS IPv4 global para um
hostname exato em TCP 443, impondo os IPs/porta pela ACL nftables existente. Isto
não confina hostnames HTTP em IPs partilhados de CDN; os clientes validam TLS e
os autores continuam de confiança. Respostas DNS não públicas falham fechadas.
Não afirmar conectividade, persistência ou permissões apenas por renderizar a
configuração. Um runtime/lock diferente necessita de binding e exceção próprios,
quando aplicável; a aprovação de outro runtime/ambiente não se transfere.
