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
commit sintético B (após ensaio A/B/A) `23d4475e4f26db40749e95ad3b33c1c18ed72326`; A é
`4c7172d8f95309192e8f7cbb94fdd2a0933cec0d`. Ambos estão publicados no histórico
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
| Concorrência da identidade de pipeline | PASS: dois runs reais serializados por max_active_runs=1, Pool dlt de um slot, sem operações de dados; [prova](evidence/PIPELINE-CONCURRENCY.json) |
| Pipeline no Celery real, qualidade e publicação | PASS: [runs reais](evidence/AIRFLOW-REFERENCE-E2E.json); falha dbt produz DAG failed e zero Assets |
| PostgreSQL / acessos negativos | PASS: 25 verificações reais, [permissões](evidence/POSTGRES-PERMISSIONS.json) |
| Timeout, branches e cleanup | PASS em fixture isolada pela API/CLI oficiais: [prova](evidence/AIRFLOW-CONTROL-FLOW.json); cleanup bem-sucedido não mascara falha |
| Logs persistentes | PASS: sete logs de run anterior continuam legíveis após rollouts, [prova](evidence/LOG-PERSISTENCE.json) |
| Rede / reinício de worker | PASS: [controlos](evidence/NETWORK-CONTROLS.json), [reinício real](evidence/WORKER-RESTART.json) |
| Promoção, drain e rollback | PASS: [A/B/A](evidence/VERSIONING-ROLLBACK.json); dados/checkpoint preservados, smoke A bem-sucedido |
| Lineage de datasets e parents | PASS: grafo real com 18 nós/18 arestas/5 datasets, [evidência](evidence/OPENLINEAGE-E2E.json) |
| Indisponibilidade Marquez | PASS: dados concluídos sem retry, 36 eventos persistidos e reenviados por REST oficial sem repetir ingestão, [prova](evidence/LINEAGE-OUTAGE.json) |
| Backup/restauro delimitado | PASS: três bases, quatro roles/ACLs, secrets/certificados, checkpoint e imagens; cópia cifrada em SSD independente, [prova](evidence/PLATFORM-RECOVERY.json). Sem cold-start bare metal |
| Lifecycle negativo de credenciais | PASS: ausência/ligação inválida→issue reaberta→trigger bloqueado→recuperação sem nova aprovação, [prova](evidence/CONNECTION-RECOVERY.json) |
| Alertas num canal real | PASS: receção confirmada do teste de canal e do alerta automático do DAG real, [SMTP](evidence/SMTP-ALERTS.json). Health/recovery/deduplicação e falha do canal comprovados |
| Vulnerabilidades orjson | APPROVED EXCEPTION somente conformidade/simplejson até 20-12-2026; produção bloqueada, [auditoria](evidence/DLT-DEPENDENCY-AUDIT.json) |
| Renderização visual Marquez | PASS: grafo source→raw→staging→intermediate→marts observado no browser, [prova sanitizada](evidence/MARQUEZ-VISUAL.json); screenshots privadas |
| Lineage de colunas | WARNING: staging→intermediate→marts observado; ligação de coluna raw não confirmada. Não se fabricaram relações |

O deployment administrativo observado é `06e2319847ed5393d36be41e136accdf6d2d436d`
(PR #97, CI 49107069514), bundle B e oito recursos verificados. A imagem é
`sha256:a7e426038e386540a062e46ad1143a27d41499aa7238e8277964dd96bb751515`.
Recibos locais distinguem a primeira aplicação PASS da reconciliação UNCHANGED.

A promoção de B foi tentada com um run opt-out A efetivamente ativo: resultado
DEFERRED_DRAIN, mesmo worker e código A até terminar; só depois B foi aplicada,
[prova explícita](evidence/VERSION-DRAIN-EXPLICIT.json). O ensaio com identidade
GitHub App não administradora real foi rejeitado pelo mesmo handler, sem novos
PRs de autorização, [prova](evidence/GITHUB-REAL-UNAUTHORIZED.json). GITHUB_TOKEN
não encadeia automaticamente eventos de comentários: essa limitação está registada.

Falhas iniciais de fixtures (readiness/bootstrap/política isolada), uma primeira
janela de observação do drain expirada e uma asserção inicial incorreta sobre
try_number foram preservadas. Os resultados corrigidos têm evidências separadas;
não representam incidentes de perda de dados nem justificam apagar históricos.

## Recursos, operação e riscos residuais

Amostra após execução/rollback: worker 468 MiB/2 GiB; scheduler 338 MiB,
triggerer 237 MiB, processor 224 MiB, API 329 MiB, Marquez 384 MiB, Web 21 MiB,
Redis 5 MiB. PostgreSQL partilhado: 123 MiB nessa amostra. Não é benchmark nem
previsão de capacidade. CPU/RAM do contrato limitam o worker agregado; as queries
executam no PostgreSQL partilhado e não recebem quotas SQL por projeto através
desses limites. As roles de teste têm limite de 12 ligações. `init: true` mantém o processor em três PIDs nesta amostra;
timeouts DNS nativos evitaram a espera excessiva observada no ensaio de outage.

Instalação de nó único, sem HA. O backup cifrado de 1.55 GB foi copiado para
SSD independente e restaurado numa fixture sem rede/portas, preservando owners,
ACLs, 11 chaves, 6.800 kWh e cursor 131. Custódia independente da chave ainda não
confirmada, sem cópia geograficamente remota e sem cold-start de toda a plataforma.
Não certificar RTO/RPO bare metal não medidos. Ver [recuperação](PLATFORM-RECOVERY.md).
Preservar imagens, versões e backups; sem prune, eliminação de volumes ou restauro
sobre bases ativas.

Em 13-12 o proprietário tornou o manager público para permitir CI hosted após
bloqueio da faturação privada. O consumidor continua privado. A política nativa
exige aprovação de workflows de todos os contribuidores externos; validação não
privilegiada e deployment de main protegida mantêm-se separados. Não aprovar nem
executar PRs externos no runner administrativo. Repositório público não transforma
os autores de DAGs em entidades não confiáveis suportadas por esta instalação.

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
