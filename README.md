# Airflow-Management

Infraestrutura central de engenharia de dados da estação. Repositório **privado**
exclusivo da configuração, manutenção e deployment Airflow e dos runtimes dbt.
Nenhum código de negócio dos consumidores vive aqui.

## Arquitetura

- Apache Airflow **3.4.1**, Python **3.12**, imagem oficial estendida e fixada por
  digest; dependências com hashes, resolvidas com as constraints oficiais.
- Executor **CeleryExecutor**, API/UI com **FAB Auth Manager**, scheduler, DAG
  processor, triggerer e worker separados. Redis privado com autenticação/AOF.
- PostgreSQL **18.7** existente: base/role `airflow_metadata` próprias, sem privilégios
  administrativos, SCRAM + mTLS `verify-full`. Sem restart do servidor ou alterações
  de HBA, roles existentes ou PIF.
- **dlt OSS 1.33.0** com extra oficial PostgreSQL, em venv por projeto; tasks
  nativas `@task.external_python` executam a biblioteca, sem scheduler/serviço dlt.
  Checkpoints/pacotes locais em volume próprio por projeto, pool de um slot e
  restauro oficial de estado a partir do PostgreSQL. Ingestão futura só em raw.
- dbt Core **1.12.8** e adapter oficial **dbt-postgres 1.11.0**, as versões estáveis
  mais recentes com suporte PostgreSQL. Venv separado dos pacotes Airflow/dlt.
  A distribuição dbt 2.0.19 foi verificada: o seu adapter PostgreSQL continua
  experimental e foi excluído do deployment. Nenhuma flag experimental ativada.
- GitDagBundle oficial, provider Git **1.1.0**, deploy key SSH só de leitura por
  repositório, known_hosts obtido pelo endpoint HTTPS oficial do GitHub e verificado.
- Catálogo `catalog/projects.json`: repositório, branch independente, **SHA completo**,
  raiz do bundle, hash dos requisitos e caminho do runtime. DagRuns ficam associados
  à versão nativa do bundle. Promoção por SHA; não seguir automaticamente uma branch.
- Bundle `subdir=airflow`: inclui `dags/`, `scripts/`, `dbt/` e requirements. Cada
  worker obtém a versão pedida pelo mecanismo oficial; sem git-sync, rsync ou cópia
  do código consumidor para a imagem/gestor.
- UI em `127.0.0.1:18880`, com acesso HTTPS privado pelo Tailscale Serve em `18443`.
  Sem Funnel, portas LAN públicas, alterações de firewall ou Docker socket no worker.

```mermaid
flowchart LR
  G[Casa Inteligente · branch airflow · SHA] --> B[GitDagBundle oficial]
  C[Catálogo central + CI] --> P[Deployment manual validado]
  P --> A[API · scheduler · DAG processor]
  B --> A
  B --> W[Celery worker · dlt OSS e dbt isolados]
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
O runner privado de CD tem autoridade Docker do operador e executa apenas jobs
manuais do gestor em main; PRs validam em runners GitHub-hosted.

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
