# Readiness da plataforma — 13-12-2026

## Resultado e âmbito

A referência sintética executou de ponta a ponta no Airflow local: dlt incremental
→ PostgreSQL raw → dbt staging/intermediate/marts → testes/freshness → Asset.
O GitOps promoveu A, promoveu B e repôs A sem recuar dados nem checkpoints.
A plataforma está validada para esta conformidade, com as limitações abaixo.
Não constitui autorização de produção para os projetos ou recursos pendentes.

O manager guarda contratos, autorizações e deployment; o código consumidor fica
na branch órfã `airflow` de `PedroMglo/home-infrastructure`. O manifesto permanente
é [projects/casa-inteligente.json](../projects/casa-inteligente.json). Seleciona o
commit sintético A `4c7172d8f95309192e8f7cbb94fdd2a0933cec0d`; B é
`23d4475e4f26db40749e95ad3b33c1c18ed72326`. Ambos estão publicados no histórico
da branch consumidora, sem promover a migração de negócio entretanto adicionada.

## Arquitetura e versões observadas

| Componente | Versão / implementação |
|---|---|
| Airflow / Python | 3.4.1 / 3.12.13; imagem oficial por digest |
| Executor | CeleryExecutor; worker com CPU 2, RAM 2048 MiB, concorrência 2 |
| Providers Git / Celery / PostgreSQL | 1.1.0 / 4.0.1 / 7.1.2 |
| Provider OpenLineage / cliente | 2.21.2 / 1.55.0 |
| dlt | 1.33.0, extra PostgreSQL, venv dedicado, backend oficial simplejson |
| dbt Core / dbt-postgres | 1.12.8 / 1.11.0, venv dedicado |
| PostgreSQL existente | 18.7; identidades distintas para metadados/raw/dbt/Marquez |
| Marquez API / Web | 0.50.0, persistente, acesso privado |
| Redis | 7.2, digest fixado, autenticação e AOF |

O GitDagBundle inclui a pasta `airflow/` completa e fixa o SHA. O runtime base
aprovado é `sha256:584a16df1f39f334e99e58db7b2924f79ba09f71ad87fe3ad00bc3a63dbe2fd0`.
Configuração e código administrativo compõem uma imagem imutável derivada, sem
instalações de pacotes durante parsing/tasks. Promoções aguardam drain de todos
os runs queued/running. As execuções conservam recursos da versão do bundle.

Connections usam LocalFilesystemBackend oficial, credenciais locais RO e mTLS.
Pools controlam concorrência; Docker impõe o envelope agregado do worker e as
políticas efetivas de rede/volumes são verificadas no namespace observado.
Não há socket Docker, GPU ou credenciais dos metadados Airflow no workload.
Um único grupo Celery serve autores de confiança e runtimes compatíveis.
Estas decisões não oferecem sandbox para código arbitrário de terceiros.

## Evidências e critérios

| Critério | Resultado e prova |
|---|---|
| Contratos / aprovação / provisão | PASS: oito recursos efetivos; [provisão](evidence/RESOURCE-PROVISIONING-E2E.json), [CI](evidence/RESOURCE-AUTHORIZATION-CI.json) |
| Estrutura, hashes, dependências, políticas | PASS nos casos registados: [parsing](evidence/DAG-PARSING-GOVERNANCE.json), [runtime](evidence/RUNTIME-LAYER-BINDING.json) |
| Bloqueio de execução pendente | PASS nas fronteiras testadas: [gate](evidence/RESOURCE-EXECUTION-GATE.json), [Connections](evidence/CONNECTION-GATE.json) |
| Ingestão / incremental / deduplicação / falhas / recuperação dlt | PASS: 53 verificações isoladas, [relatório](evidence/REFERENCE-DATA-ISOLATED.json) |
| Pipeline no Celery real, qualidade e publicação | PASS: [runs reais](evidence/AIRFLOW-REFERENCE-E2E.json); falha dbt produz DAG failed e zero Assets |
| PostgreSQL / acessos negativos | PASS: 25 verificações reais, [permissões](evidence/POSTGRES-PERMISSIONS.json) |
| Timeout, branches e cleanup | PASS em fixture isolada pela API/CLI oficiais: [prova](evidence/AIRFLOW-CONTROL-FLOW.json); cleanup bem-sucedido não mascara falha |
| Logs persistentes | PASS: sete logs de run anterior continuam legíveis após rollouts, [prova](evidence/LOG-PERSISTENCE.json) |
| Rede / reinício de worker | PASS: [controlos](evidence/NETWORK-CONTROLS.json), [reinício real](evidence/WORKER-RESTART.json) |
| Promoção, drain e rollback | PASS: [A/B/A](evidence/VERSIONING-ROLLBACK.json); dados/checkpoint preservados, smoke A bem-sucedido |
| Lineage de datasets e parents | PASS: grafo real com 18 nós/18 arestas/5 datasets, [evidência](evidence/OPENLINEAGE-E2E.json) |
| Indisponibilidade Marquez | PASS: dados concluídos sem retry, 36 eventos persistidos e reenviados por REST oficial sem repetir ingestão, [prova](evidence/LINEAGE-OUTAGE.json) |
| Backup/restauro de metadados | PASS no destino isolado: [prova](evidence/METADATA-RESTORE.json); não é DR contra perda do disco |
| Lifecycle negativo de credenciais | PASS: ausência/ligação inválida→issue reaberta→trigger bloqueado→recuperação sem nova aprovação, [prova](evidence/CONNECTION-RECOVERY.json) |
| Alertas entregues a um canal real | APPROVED EXCEPTION: canal adiado pelo proprietário; não foi demonstrada receção |
| Vulnerabilidades orjson | APPROVED EXCEPTION somente conformidade/simplejson até 20-12-2026; produção bloqueada, [auditoria](evidence/DLT-DEPENDENCY-AUDIT.json) |
| Renderização visual Marquez | WARNING: HTML e proxy do grafo respondem; sessão gráfica bloqueada e browser automatizável indisponível. Renderização não observada |
| Lineage de colunas | WARNING: staging→intermediate→marts observado; ligação de coluna raw não confirmada. Não se fabricaram relações |

O último deployment administrativo validado é `cfa0daec7cf153cb61f18d3a43dc11dcfa832eb3`
(PR #63, workflow 49090794181), mantendo o commit consumidor A e os oito recursos
verificados. A imagem efetiva é
`sha256:e76bf6b5d5b94b704b5a66c97f8b6d70e7d4ced7315504989f4e3ec948c9c33b`.

Os testes unitários de aprovação não autorizada simulam a fronteira da API;
não representam um ensaio com uma segunda identidade GitHub real. Uma primeira
janela temporizada de observação do drain expirou; o teste subsequente independente
verificou o bloqueio efetivo. Um probe inicial usou uma asserção errada sobre
try_number; o probe corrigido verificou ausência de dispatch, start e worker.
As evidências preservam essas falhas do ensaio e distinguem os resultados.

## Recursos, operação e riscos residuais

Amostra após execução/rollback: worker 468 MiB/2 GiB; scheduler 338 MiB,
triggerer 237 MiB, processor 224 MiB, API 329 MiB, Marquez 384 MiB, Web 21 MiB,
Redis 5 MiB. PostgreSQL partilhado: 123 MiB nessa amostra. Não é benchmark nem
previsão de capacidade. CPU/RAM do contrato limitam o worker agregado; as queries
executam no PostgreSQL partilhado e não recebem quotas SQL por projeto através
desses limites. As roles de teste têm limite de 12 ligações. `init: true` mantém o processor em três PIDs nesta amostra;
timeouts DNS nativos evitaram a espera excessiva observada no ensaio de outage.

Instalação de nó único, sem HA. Backups verificados estão no NVMe interno e não
protegem contra perda física desse disco. Restauro de secrets, roles/GRANTs e
dados completos dos consumidores exige procedimento próprio; os testes registados
não o substituem. Preservar imagens, versões de bundle e backups necessários a
execuções/rollback. Não fazer prune, apagar volumes ou restaurar sobre bases ativas.

Os logs oficiais e artefactos dbt/dlt persistem nos volumes do projeto. Eventos
lineage persistidos usam o FileTransport oficial; o reenvio é uma operação explícita
e limitada aos ficheiros afetados, preservando IDs, sem fila própria. OpenLineage
não substitui logs, health checks ou métricas de infraestrutura.

O cron do GitHub é best effort. Autorizações permanentes não recebem uma validade
artificial de minutos; continuam vinculadas ao hash e aos controlos efetivos.
Exceções com data expiram e bloqueiam a execução. Não alargar a exceção orjson
nem promover produção sem resolver o bloqueio e rever o ambiente autorizado.

## Onboarding do próximo projeto

1. Copiar o [template](../templates/project/README.md) para a branch dedicada do
   consumidor. Escolher `project_id` estável, preencher `project.yml` e manter
   apenas os componentes necessários. Criar locks compatíveis sem secrets.
2. Preencher contratos individuais em `airflow/contracts/`, justificações em
   português. Pedem recursos; não concedem permissões. Credenciais ficam no
   backend aprovado e privilégios PostgreSQL exigem autorização administrativa.
3. Propor um PR no manager com o manifesto de oito campos em `projects/`, SHA
   completo publicado e ambiente correto. Configuração técnica Airflow é gerada.
4. Rever os pedidos/PRs de recursos ligados no Project Operations. Merge do PR
   de autorização concede apenas o conteúdo imutável revisto. O workflow valida
   e provisiona; issues fecham após sucesso. Falhas mantêm o deployment bloqueado.
5. Após CI/merge, acompanhar o workflow GitOps e o recibo derivado. Confirmar
   SHA efetivo, runtime, imports, recursos e execução técnica opt-in. Rollback
   é outro PR que repõe SHA aprovado; não recua dados/checkpoints automaticamente.

Procedimentos: [contrato](../contracts/v1/CONTRACT.md),
[deployment](GITOPS-DEPLOYMENT.md), [operação/recuperação](../OPERATIONS.md),
[plano e exceções](EXECUTION-PLAN.md), [observabilidade e diagnóstico](OBSERVABILITY.md). UI Airflow privada:
`https://fedora.tailbdd92e.ts.net:18443`; local `http://127.0.0.1:18880`.
Marquez Web local: `http://127.0.0.1:18730`. Credenciais nunca são publicadas aqui.
