# Airflow-Management

Infraestrutura central de engenharia de dados da estação. Repositório **público por decisão do proprietário em 13-12-2026**
exclusivo da configuração, manutenção e deployment Airflow e dos runtimes dlt/dbt.
Nenhum código de negócio dos consumidores vive aqui.

A evolução Data Platform v1 está integrada na main e acompanhada pela milestone
da plataforma e pelos Projects Engineering e Operations.
Consultar [o plano e critérios de aceitação](docs/EXECUTION-PLAN.md),
[contrato v1](contracts/v1/CONTRACT.md), [templates](templates/project/README.md)
e [evidências](docs/evidence/). Infraestrutura saudável não significa readiness
concluída. A referência live e a promoção/rollback passaram; consultar
[o relatório de readiness e os limites de produção](docs/READINESS.md). As autorizações dos oito recursos sintéticos foram provisionadas e
verificadas pelo fluxo Issue → PR → merge → reconciliação.

## Arquitetura

- Apache Airflow **3.4.1**, Python **3.12**, imagem oficial estendida e fixada por
  digest; dependências com hashes, resolvidas com as constraints oficiais.
- Executor **CeleryExecutor**, API/UI com **FAB Auth Manager**, scheduler, DAG
  processor, triggerer e worker separados. Redis privado com autenticação/AOF.
- PostgreSQL **18.7** existente: base/role `airflow_metadata` próprias, sem privilégios
  administrativos, SCRAM + mTLS `verify-full`. Sem restart do servidor ou alterações
  de HBA ou roles de terceiros. Cada workload sintético tem bases/roles próprias.
- **dlt OSS 1.33.0** com extra oficial PostgreSQL, em venv por projeto; tasks
  nativas TaskFlow executam a biblioteca no venv aprovado, sem scheduler/serviço dlt.
  Checkpoints/pacotes locais em volume próprio por projeto, pool de um slot e
  restauro oficial de estado a partir do PostgreSQL. Ingestão futura só em raw.
- dbt Core **1.12.8** e adapter oficial **dbt-postgres 1.11.0**, as versões estáveis
  mais recentes com suporte PostgreSQL. Venv separado dos pacotes Airflow/dlt.
  A distribuição dbt 2.0.19 foi verificada: o seu adapter PostgreSQL continua
  experimental e foi excluído do deployment. Nenhuma flag experimental ativada.
- GitDagBundle oficial, provider Git **1.1.0**, deploy key SSH só de leitura por
  repositório, known_hosts obtido pelo endpoint HTTPS oficial do GitHub e verificado.
- Manifestos permanentes `projects/dev/<project_id>.json` e
  `projects/prd/<project_id>.json`, com exatamente oito
  campos administrativos. A configuração técnica GitDagBundle é gerada,
  incluindo SHA imutável. Políticas e autorizações ficam separadas em `policies/`.
  O workflow GitOps pós-merge gera e valida os artefactos, aguarda drain e aplica
  a promoção; não requer editar JSON técnico do Airflow manualmente. Consultar
  [deployment e rollback](docs/GITOPS-DEPLOYMENT.md) e as evidências do rollout.
- Bundle `subdir=airflow`: inclui `dags/`, `scripts/`, `dlt/`, `dbt/`, contratos e requirements. Cada
  worker obtém a versão pedida pelo mecanismo oficial; sem git-sync, rsync ou cópia
  do código consumidor para a imagem/gestor.
- UI em `127.0.0.1:18880`, com acesso HTTPS privado pelo Tailscale Serve em `18443`.
  Sem Funnel, portas LAN públicas, alterações de firewall ou Docker socket no worker.

```mermaid
flowchart LR
  G[Repositórios consumidores · branch autorizada · SHA] --> B[GitDagBundle oficial]
  C[Manifestos Git + aprovação por PR + CI] --> P[Workflow GitOps · drain · deployment]
  P --> A[API · scheduler · DAG processor]
  B --> A
  B --> W[Workers Celery por perfil · dlt/dbt opcionais]
  A --> R[Redis privado]
  R --> W
  A --> D[PostgreSQL central · base própria · mTLS]
  W --> S[Estado dlt persistente por projeto]
  W --> D
  T[Tailscale HTTPS + login FAB] --> A
```

Compose é uma instalação de **nó único**, sem alta disponibilidade. Partilha o
modelo de confiança habitual do Airflow: autores de DAGs são operadores de
confiança. Venvs isolam dependências; não são uma fronteira de segurança entre
tenants hostis. Para tenants de confiança distinta usar deployments separados.
Os PRs de contribuidores externos exigem sempre aprovação nativa antes de
executar workflows. Essa aprovação não transforma código em sandbox; não aprovar
workflows externos que usem o runner administrativo. O consumidor mantém-se privado.
O runner administrativo tem autoridade Docker do operador e executa apenas
código revisto do gestor em main; PRs validam em runners GitHub-hosted.

## Integrar um novo consumidor

1. No repositório consumidor, aplicar o template `airflow/`, declarar os recursos
   necessários e publicar o primeiro candidato na branch `air-dev`.
2. No Airflow-Management, pedir ao operador o registo do projeto e a configuração
   do acesso de leitura. O runner local e o Airflow usam uma deploy key SSH
   dedicada por consumidor e ambiente para obter o código aprovado. O operador
   regista apenas a chave pública no repositório consumidor e guarda a privada
   no estado local. É um passo de integração, reutilizado nas releases seguintes.
3. O workflow `Request Deployment` abre o PR de deployment. O merge protegido
   autoriza a versão e a reconciliação confirma o resultado no ambiente. Consultar
   [o guia de onboarding, incluindo onde instalar a chave e como verificar o acesso](INTEGRATION.md).

Num projeto integrado com o PostgreSQL Manager, declare as necessidades de
bases, schemas, roles e grants no repositório consumidor. O manifesto Airflow
encaminha os pedidos declarados para aprovação e execução no PostgreSQL
Manager. O consumidor acompanha as Connections no Airflow.
[Interface e ativação PostgreSQL](docs/POSTGRES-MANAGER-INTERFACE.md)

## Primeira instalação e operação

Ver [OPERATIONS.md](OPERATIONS.md), [INTEGRATION.md](INTEGRATION.md) e
[STORAGE.md](STORAGE.md). O estado efetivamente validado fica em
[docs/VALIDATION.md](docs/VALIDATION.md). Credenciais, perfis autenticados e
recibos locais nunca entram em Git.

Fontes oficiais revistas em 12-12-2026:

- https://airflow.apache.org/docs/apache-airflow/3.4.1/installation/prerequisites.html
- https://airflow.apache.org/docs/apache-airflow/3.4.1/howto/docker-compose/index.html
- https://airflow.apache.org/docs/apache-airflow-providers-git/1.1.0/connections/git.html
- https://airflow.apache.org/docs/apache-airflow-providers-git/1.1.0/_api/airflow/providers/git/bundles/git/index.html
- https://docs.getdbt.com/docs/local/install-dbt
- https://docs.getdbt.com/docs/local/dbt-networking-requirements
- https://pypi.org/project/dbt-core/1.12.8/
- https://pypi.org/project/dbt-postgres/1.11.0/
- https://pypi.org/project/dlt/1.33.0/
- https://dlthub.com/docs/general-usage/credentials/setup
- https://dlthub.com/docs/general-usage/pipeline

Dois consumidores independentes foram executados em DEV, com ingestão incremental,
dbt, permissões negativas e lineage real. As [evidências de generalização](docs/evidence/GENERIC-CONSUMERS.json)
delimitam o que foi observado. A conclusão funcional do #74 não autoriza produção:
o #75 e o pré-requisito de segurança #73 mantêm os seus gates independentes.
