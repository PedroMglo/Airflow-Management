# Auditoria Platform v2 · 13 de dezembro de 2026

Base administrativa `0991d2ecaca75fac5f09cdeb7520017f97627cb7`. Âmbito e
dependências em [#70](https://github.com/PedroMglo/Airflow-Management/issues/70)
e na [milestone 2](https://github.com/PedroMglo/Airflow-Management/milestone/2).
A instalação e os dados operacionais ficaram fora do ensaio.

## Observações e decisões

| Área | Base observada | Alteração e limite |
|---|---|---|
| #73 | Main pública protegida, platform-required, sem rulesets devolvidos. API de detalhes devolveu 403 | Confirmar reviews, bypass, assinaturas, escopos de Apps e isolamento do runner antes de PRD. Comentários comuns deixam de chamar jobs administrativos. O keyring humano permanece um risco. |
| #74 e #21 | Git, PostgresHook, volumes, certificados e testes ligados à referência | Bootstrap Git lê o catálogo. SDK resolve o hook oficial e requer correspondência com política e schema. PostgreSQL continua o único tipo autorizado. Compose, rede, paths de venv, perfil operacional, backups e testes de aceitação precisam de migração. |
| #75 | Branch única, inventário limitado a 100 DAGs, fallback sem contrato de runtime e risco de rollback depois de reabrir execução | Descoberta por leitura, JSON de oito campos, PR interno, gates por imagem, lock, ambiente, hash e exceção, paginação e transição RESUMING. Ainda existe um único grupo Celery e drain global. Nenhuma ativação PRD. |
| #76 | Estrutura copiada em listas, um hash satisfazia várias linhas, apenas DAGs analisados | A árvore do template serve geração, atualização e validação. Cache conferida com blobs Git. CLI e workflows partilham a implementação. A escrita remota foi simulada. |
| #77 | Evidência v1 de qualidade, Asset e lineage de datasets, incompleta para colunas | Guias de arquitetura, dicionário e recuperação por produto. Dois DAGs sintéticos validados com snapshots e lineage dbt local. Faltam provas de ponta a ponta por ambiente. |
| #78 | Reconciliação relia o inventário por recurso e podia substituir grants antes de validar o candidato | Uma leitura paginada por projeto. Manter a versão efetiva do worker enquanto a nova aguarda rollout. DR bare metal, custódia da chave e capacidade continuam por testar. |

O PR #85 permanece separado. O CI 49103726066 de `faaad848` passou. Uma simulação Git sem
integração encontrou conflitos em `scripts/deployments.py`, `validation/project.py`
e `docs/GITOPS-DEPLOYMENT.md`. Preservar a leitura estrita e o registo da
origem do #85, bem como o fluxo de pedidos, os checks e os diretórios por
ambiente desta branch. Revalidar também o perfil dbt candidato. A branch `platform/dev-production-isolation` em `a750701`
define perfis e cliente de API para instâncias. Não confundir configuração com
prova de instalação. O PR operacional #84 e os registos de concessão permaneceram
intactos. O [job 151085712868](https://github.com/PedroMglo/Airflow-Management/actions/runs/49115818238/job/151085712868)
falhou por falta de Gitleaks. Depois de #102 a instalação do scanner passou.
A anotação do [job 151092442889](https://github.com/PedroMglo/Airflow-Management/actions/runs/49117948429/job/151092442889)
regista perda de comunicação do runner durante a aplicação. O passo de alerta
ficou sem conclusão. A causa da desconexão e a recuperação de #101 continuam
por verificar. Confirmar saúde, recibo e SHA efetivo antes de retomar.

### Fronteiras

O manager autentica o pedido de deployment, não executa código consumidor no
job de pedido e valida novamente antes da aplicação. Os ficheiros externos
ao bundle são independentes. A raiz do repositório fornece metadados e o
workflow obrigatório. A verificação estática cobre ligações, gitlinks, imports
de pastas irmãs, formas comuns de import dinâmico, percursos ascendentes,
caminhos de modelos e packages locais dbt. Não demonstra confinamento de Python,
Jinja, subprocessos ou I/O arbitrário. Cada grupo exige autores de confiança.
Não admitir tenants mutuamente hostis. O nome da origem e o SHA aparecerão no
issue público. Registar apenas origens autorizadas para essa divulgação.

Connections pedem um provider, referências e extras permitidos. Runtimes
vinculam imagem e dependências. Resources limitam o perfil agregado e pools.
Access pede rede ou volume. Security Exceptions são exclusivas do manager,
com âmbito e prazo. As cinco autorizações continuam separadas da aprovação
do deployment. Não se acrescentaram contratos nem permissões de recursos.
Um único namespace, backend e worker partilhados não isolam consumidores.
As ACLs por worker, permissões SQL, mounts, rotação e revogação efetiva
necessitam de provas por grupo antes de coexistência operacional.

## Ensaios desta branch

* Python 3.12.14 e ferramentas do lock de validação. Baseline de 70 testes, 93 na primeira revisão e 110 após #75, #76 e #104.
  A bateria alargada inclui quatro combinações de componentes, um repositório
  Git descartável, alterações da cache e verificação de todos os schemas.
* GitHub, PRs e operações de rollout simulados. Um inventário de 101 DAGs
  exigiu duas páginas. O driver anterior só via 100. Para oito recursos
  sintéticos, oito consultas completas ao inventário passam a uma. Não se
  extrapolam latência, CPU ou RAM. Na amostra inicial de 100 runs havia 18
  sucessos e 3 falhas do workflow de validação e 12 cancelamentos de organização.
* Airflow 3.4.1 em ambiente virtual com SQLite descartável, `dags list --local`
  devolveu `sample-a.maintenance.check` e zero erros de import. Sem prova de
  execução no Celery, políticas live ou GitDagBundle remoto.
* PostgreSQL 18.7 descartável sem rede, apenas socket privado. dlt OSS 1.33.0
  com simplejson, sem orjson carregado, mesmo pipeline, primary key id e cursor
  incremental. Entradas [1,2], [1,2], [1,2,3] produziram contagens 2, 2, 3 e
  máximos 2, 2, 3. As primeiras tentativas de endereço de socket falharam.
  A ligação corrigida usou o host no parâmetro libpq. dbt Core 1.12.8 e
  dbt-postgres 1.11.0 executaram parse e build de uma vista, unique e not_null,
  três sucessos. Não houve ligação a uma base operacional.
* SDK Airflow e provider PostgreSQL 7.1.2 da versão de constraints, instalado
  separadamente na fixture, executaram SELECT 1. Porta indisponível e SMTP
  não autorizado foram recusados. Resolução nativa do SmtpHook instalado e
  teste negativo sem envio na primeira verificação.
* actionlint 1.7.12 aceitou os workflows alterados. No conjunto reportou
  `queue: max` nos dois jobs preexistentes de deploy e reconciliação. Manter a
  [fila nativa documentada](https://docs.github.com/en/actions/how-tos/write-workflows/choose-when-workflows-run/control-workflow-concurrency)
  para não perder eventos. Nenhuma exclusão configurada.

### Auditorias de dependências

pip-audit 2.10.1 sobre os locks completos devolveu zero avisos conhecidos
em 184 distribuições Airflow e 70 dbt. Em 38 dlt, quatro avisos de orjson
3.13.0 sem versão corrigida, PYSEC-2026-4403 a 4406. A [release PyPI](https://pypi.org/project/orjson/)
mantinha 3.13.0 e [dlt #4763](https://github.com/dlt-hub/dlt/pull/4763) seguia
aberto. Não substituir o backend por um fork, retirar dlt, ampliar a exceção
ou promover produção. Reauditar o candidato completo após correção oficial.

O pull da base Airflow esgotou espaço no driver Docker VFS. Trivy 0.77.0
analisou o digest público do Dockerfile diretamente no registry. Contou 1082
ocorrências, 756 identificadores distintos, 3 críticas, 126 altas, 534 médias,
384 baixas e 35 desconhecidas. As críticas foram CVE-2026-6653 em libxml2,
CVE-2026-143060 em linux-libc-dev e CVE-2026-60002 em openssh-client, sem
correção indicada pelo scanner. 18 ocorrências de outras severidades indicam
versão corrigida. Triar aplicabilidade e comparar a imagem final com uma base
corrigida. Não se infere explorabilidade no worker a partir deste inventário.

### Referências de compatibilidade

[Airflow DAG bundles 3.4.1](https://airflow.apache.org/docs/apache-airflow/3.4.1/administration-and-deployment/dag-bundles.html)
e [provider Git 1.1.0](https://airflow.apache.org/docs/apache-airflow-providers-git/1.1.0/_api/airflow/providers/git/bundles/git/index.html)
mantêm versionamento nativo. [Cursor incremental dlt](https://dlthub.com/docs/general-usage/incremental/cursor)
e [dbt parse](https://docs.getdbt.com/reference/commands/parse) foram ensaiados
nas versões acima. Não introduzir scheduler, serviço de publicação ou motor
de qualidade paralelo. Ver [operação e rollback](GITOPS-DEPLOYMENT.md).

## Revisão de #75, #76 e #104

O [CLI](CONSUMER-STANDARD.md) foi instalado com uv tool offline em diretório
isolado. Duas builds do wheel 1.1.0 em árvores limpas produziram o mesmo
SHA-256 `8c0dd809c4bfd07276bad15d22406b945546ef3b8f9d5edf291248ade1da5b05`.
Após observar diferenças entre os modos 0600 e 0644 no ZIP, reproduzimos o
hash do CI 49127660292 com umask 022 num diretório privado.
79 entradas, lista de providers limitada a postgres, sem grants. Git e
validação locais reais, serviços GitHub simulados. O ensaio do comando de
testes unitários verificou sucesso, erro, conjunto vazio e inteiramente
ignorado em Python local. As opções de isolamento Docker foram verificadas
por simulação. O ensaio não demonstrou execução na imagem de produção.
Ver [clientes, hooks e limites](AGENT-HARNESS.md) e
[matriz de publicação](GITOPS-DEPLOYMENT.md). A associação de #104 a #70
foi confirmada pela API. A integração não devolveu a lista dos Projects.

## Verificação adicional de Connections · #21

O [ensaio reproduzível](CONNECTION-REQUEST-CONTRACT.md#ensaio-descartável-de-interoperabilidade)
de `tests/provider_acceptance.py` usou Airflow 3.4.1, SDK 1.4.1, Python 3.12.14
e PostgreSQL 18.7 sem rede externa. O ciclo real do Secrets Backend incluiu
credencial ausente, grant, verificação por releitura, pacote ausente, versão
incompatível, tipo de credencial divergente, password errada, preservação da
configuração anterior e revogação. PASS para PostgreSQL 7.1.2 com SCRAM e
verify-full e para SMTP 3.2.2 com TLS implícito, AUTH e NOOP. Sem envio.
O schema e a autorização SMTP existiram só na cópia temporária.

A suite unitária simula o SDK sem teste utilizável, a aplicação nftables, a
troca de worker, a mudança de arranque, mounts e a falha na confirmação.
Os registos [de rede](evidence/NETWORK-CONTROLS.json),
[de restart](evidence/WORKER-RESTART.json) e
[de recuperação](evidence/CONNECTION-RECOVERY.json) pertencem à instalação v1.
A nova imagem requer revisão e implantação antes da verificação operacional.
Mantêm-se os limites de confiança do grupo Celery e do backend partilhado.

## Produtos sintéticos e qualidade · #77

[Ensaio em container descartável](OBSERVABILITY.md#reproduzir-o-ensaio-sintético)
com `DAG.test()`, dois DAGs serializados pelo Airflow 3.4.1, duas bases e
identidades PostgreSQL 18.7, dlt 1.33.0 e dbt Core 1.12.8. A primeira origem
lê CSV e a segunda JSON Lines. Cada uma tem estado, schema raw, modelos dbt
e Asset próprios. A segunda execução confirmou a recusa de CONNECT cruzado
nas duas direções. Os testes posteriores repetiram a matriz em dois containers.
A autenticação local trust foi usada só no socket descartável. O teste
mede permissões das roles e não demonstra isolamento contra código hostil.
Os resultados por origem foram iguais.

| Cenário | Cursor dlt | Chaves raw | Resultado do DAG | Eventos do Asset acumulados |
|---|---:|---:|---|---:|
| Origem antiga | 2 | 2 | Falha de freshness | 0 |
| Valor fora do contrato | 3 | 3 | Falha de accepted_values | 0 |
| Correção e nova coluna raw | 4 | 3 | Sucesso | 1 |
| Repetição | 4 | 3 | Sucesso | 2 |
| Mudança de atributo | 5 | 3 | Sucesso | 3 |
| Backfill do intervalo [0, 1) | 5 | 4 | Sucesso | 4 |

O SDK leu os eventos por inlet e confirmou as fases publicadas por ordem.
Uma repetição manteve os dados estáveis, mas emitiu novo evento. A snapshot
SCD2 terminou com cinco versões, quatro atuais e a versão anterior fechada.
O primeiro ensaio de dbt recusou o valor por omissão de on_schema_change
num incremental com contrato ativo. A fixture corrigida explicita fail.
O primeiro DagRun exigiu ainda a serialização prévia dos DAGs, e a inspeção
do cursor foi corrigida para ler a chave da pipeline em cada origem.

Em 13 de dezembro, os dois ambientes sintéticos fixture-development e
fixture-production completaram 24 DagRuns no total. Oito falharam como
previsto e 16 tiveram sucesso. O listener do Airflow e o cliente oficial dbt
permitiram comparar as quatro cadeias task → dbt-run → modelos por UUID, nome e
namespace. Recebemos 14 eventos dbt por origem e ambiente, com seis ocorrências
da facet de colunas em outputs por combinação. O transporte HTTP falhou em
loopback em todas as combinações. Os ficheiros de ingestão e os artefactos dbt
mantiveram os tempos de escrita. Para dlt observou-se a task que invoca o
processo, sem alegar um evento interno próprio. O teste lê
os eventos do ficheiro e exige inputs e outputs no mart. Estes totais não
medem cobertura nem representam colunas únicas. A evidência de
[reenvio após falha do Marquez](evidence/LINEAGE-OUTAGE.json) e de
[alertas](evidence/SMTP-ALERTS.json) é histórica da v1. Falta observar estes
dois DAGs no Celery e o percurso completo Airflow/dlt/dbt no Marquez em
ambientes separados. O ensaio não alimenta os gates de promoção.

## Distribuição de perfis · #104

Quatro combinações de componentes verificadas. A suite compara os perfis, as
skills e os exemplos de hooks entregues, deteta perfis administrativos, comandos
alterados, escrita indevida no perfil de revisão e ficheiros de autenticação
colocados na distribuição sintética. A comparação cobre ficheiros e configuração.
A revisão independente do PR continua pendente.

## Portabilidade e manutenção · #74, #75 e #78

O [ensaio de reconstrução](PORTABILITY.md) transportou uma imagem sintética
por ID e preparou 12 containers parados após retirar a imagem de teste da cache.
O teste de configuração dos modelos efetivos é separado. PRD continua bloqueada.
A configuração do runner usa um diretório administrativo local configurável.

O [diagnóstico de manutenção](OBSERVABILITY.md#diagnóstico-manual-platform-maintenance)
não altera a instalação. O probe de saúde passou de nove chamadas docker inspect
para uma, com associação pelo nome mesmo em resposta parcial. Em cinco medições
alternadas após um aquecimento, com nove nomes sintéticos ausentes, a mediana
do conjunto passou de 260,5 ms para 23,7 ms. O primeiro ensaio expôs linhas vazias
do CLI em caso de ausência. O teste de regressão cobre esse formato. A medição
inclui o custo do cliente local e não mede a latência do workflow ou do host
operacional. Faltam o ensaio naquele runner, a revisão da capacidade e retenção
e a prova integral de DR por ambiente.

## Autorizações e interrupção durante rollout · #73, #75, #76, #78 e #101

Os 20 registos administrativos existentes passaram no validador de schema,
caminho e ambiente sem alteração de conteúdo. O teste sintético mantém o mesmo
hash em três âmbitos, impede reutilização e rejeita marcadores de terceiros.
A publicação de N recursos passou de até 2N pesquisas completas de issues a
um inventário paginado por projeto. A via curta de CI preserva a origem de
renames e confere modo e tamanho antes de usar a identidade de leitura.
Os dois jobs que recorriam ao keyring passam a runners alojados. Verificar os
escopos reais das APIs e preparar a [identidade de Projects](ISSUE-ORGANIZATION.md)
antes da integração. Não foi instalada nenhuma credencial.

Para o snapshot de cinco serviços, a descoberta e inspeção passam de dez
chamadas Docker a duas. A confirmação de uma versão inalterada ganhou
verificações de saúde, imagem, configuração, inventário e recursos. O custo
adicional não foi medido no runner. Testes com Git real temporário e APIs de
Docker, Airflow e GitHub simuladas. Interrupção, drift e rollback são cobertos
em [test_rollout.py](../tests/test_rollout.py). O novo comportamento não
comprova a recuperação de #101.

## Composição e recuperação · #74, #75 e #78

* Dockerfile, Compose base, init dos pools, variáveis privadas e captura
  deixaram de fixar o ID do primeiro consumidor. Os descriptors históricos
  #6 a #12, lidos sem alterações, produziram os mesmos 20 mounts do worker
  da revisão 6df796b, incluindo os dois volumes com os nomes originais.
  A comparação é de configuração. Não houve deployment. O perfil dbt
  operacional e o bootstrap PostgreSQL de referência continuam específicos.
* Dois projetos sintéticos em Compose real, uma combinação só com Airflow,
  desativação independente, zero mounts do projeto desativado e testes
  negativos de permissões e colisões. O pool de bloqueio criado no init
  passa a usar a função gate_pool já aplicada nas tasks.
* A recuperação do kit sintético de 672 KiB repôs a imagem ausente e criou
  doze containers parados. Duas verificações sem recriação. Um docker update
  de pids_limit num dos containers de teste foi detetado apesar do hash de
  Compose intacto. A imagem e os containers descartáveis foram removidos.
* Cifra e decifragem reais com GnuPG, chave descartável e 128 KiB aleatórios.
  Retoma autenticada, deteção de manifesto adulterado, estado modificado e
  ciphertext truncado. O envio direto ao GnuPG evita uma cópia tar integral
  em disco. A primeira tentativa na sandbox falhou ao iniciar o agente de
  cifra. O ensaio com socket local autorizado passou. Não houve utilização
  de chave real, restauro de dados operacionais ou prova de custódia externa.

## Reconciliação e inventário de manutenção · #73, #75, #76 e #78

- Leitura paginada de GitHub em 13 de dezembro. 39 PRs integrados em main
  tinham branches sem proteção ainda no mesmo SHA e sem PR aberto. Nenhum PR
  aberto sem atualização há 30 dias. A contagem identifica candidatos a revisão.
- Oito grupos com hashes distintos, incluindo pedidos fechados. #55/#29/#11,
  #54/#28/#10, #53/#18, #52/#17, #51/#22, #48/#27/#9, #44/#26/#8 e #30/#12.
  Antes de marcar um pedido como substituído, verificar o recibo da instalação,
  candidatos e versões de rollback. Nenhum pedido alterado.
- As etiquetas resource-state alimentam a vista Operations. Não participam na
  decisão. O manager relê o pedido antes de o alterar e evita escritas estáveis.
  Os comentários de verificação omitem configuração efetiva e dados de rede.
  A API de Projects continua por confirmar com identidade própria.
- A autorização efetiva inclui ambiente. Recibos antigos sem ambiente só valem
  em conformidade. A rejeição protegida do hash previamente concedido retira
  apenas a entrada correspondente do backend gerido. Divergência bloqueia e
  exige revisão. O cofre, as sessões existentes e as roles externas ficam
  intactos. Os testes de coordenação usam GitHub e ACL simulados.
- Com um candidato diferente do worker, o teste passou de duas preparações de
  código para uma, apenas da versão efetiva. Para um projeto ativo estável,
  deixam de ser necessárias a autenticação e as duas consultas globais de
  DagRuns para classificar o estado. Os controlos de drain no rollout e na
  desativação continuam obrigatórios.

## Política de execução do manager · #73 e #74

O contrato atribuía ao manager a verificação de tasks já enfileiradas.
A configuração anterior só registava a política de DAG e o hook de scheduler.
A função de verificação existia, mas a execução dependia da colaboração do DAG.
Com o estado alterado para pendente após o parsing, uma task sintética sem
hooks terminou com sucesso e publicou um Asset no ensaio inicial.

O [novo ensaio](../validation/dags/guard.py) usa BundleDagBag e DAG.test do
Airflow 3.4.1 com as bibliotecas montadas em container efémero isolado. Após
registar a política de task e verificar o contexto de parsing no worker,
sete cenários falharam com AirflowFailException sem executar o corpo nem
publicar Assets. Foram exercitados pedido pendente, expiração, revogação,
hash divergente, reinício, namespace de rede e ambiente divergentes. A tarefa
autorizada publicou um Asset e o outro projeto publicou durante a revogação
do primeiro. Um terceiro projeto com expansão dinâmica foi rejeitado e depois
admitido ao simular apenas o contexto de parsing do worker. Falta a integração
com Celery e GitDagBundle na imagem de destino. Estes controlos mantêm o
pressuposto de autores de confiança.

O antigo script validate_api ativava o smoke já retirado. Não tinha chamadores
no repositório. A prova histórica usa o ensaio de referência documentado em
OPERATIONS.md. A verificação nova prescinde de credenciais e de DAGs externos.

## Verificação da imagem candidata · #73 e #75

A matriz exigia providers e políticas em PRE-05 e PRE-07, mas não havia
código a fornecer estes resultados. O novo [controlo da imagem](../scripts/validate_bundle.py)
é comum aos projetos do candidato. Quatro ensaios em containers sem rede
usaram Airflow 3.4.1, Git, SDK e provider PostgreSQL reais montados em leitura
com dois registos sintéticos. O índice com uma Connection e um projeto sem
Connections produziu o SHA-256 esperado. Alterar a classe do hook e retirar,
separadamente, a política de task e a de DAG produziram as três recusas
esperadas. Não houve credenciais nem chamadas à rede. É prova das bibliotecas
e do código de verificação. A imagem operacional exige ensaio próprio.

Os testes simulados verificam que uma prova vazia, repetida, de outro índice
ou de um processo falhado não permite avançar. Mudar a imagem obriga a nova
validação. Uma falha de política não divulga a saída bruta no relatório.
Gitleaks 8.30.1 em diretório descartável aceitou código limpo e recusou um
marcador sintético mesmo com comentário de exclusão. Os restantes controlos
mantêm-se independentes, incluindo a autorização e a conectividade no worker.
