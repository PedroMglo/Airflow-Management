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
| #77 | Evidência v1 de qualidade, Asset e lineage de datasets, incompleta para colunas | Guias de arquitetura, dicionário e recuperação por produto. Requer ensaio de lineage, alertas, outage e SCD com dois consumidores reais de teste. |
| #78 | Reconciliação relia o inventário por recurso e podia substituir grants antes de validar o candidato | Uma leitura paginada por projeto. Manter a versão efetiva do worker enquanto a nova aguarda rollout. DR bare metal, custódia da chave e capacidade continuam por testar. |

O PR #85 permanece separado. O CI 49103726066 de `faaad848` passou. Uma simulação Git sem
integração encontrou conflitos em `scripts/deployments.py`, `validation/project.py`
e `docs/GITOPS-DEPLOYMENT.md`. Preservar a leitura estrita e o registo da
origem do #85, bem como o fluxo de pedidos, os checks e os diretórios por
ambiente desta branch. Revalidar também o perfil dbt candidato. A branch `platform/dev-production-isolation` em `a750701`
define perfis e cliente de API para instâncias. Não confundir configuração com
prova de instalação. O PR operacional #84 e os registos de concessão permaneceram
intactos. O run de deployment 49117948429 da base indica falha, sem log do job
disponível na consulta. A causa de #101 não ficou demonstrada.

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
