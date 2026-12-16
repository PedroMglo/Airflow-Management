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
- GitDagBundle oficial, provider Git **1.1.0**. A origem registada usa uma
  deploy key SSH de leitura ou uma GitHub App de leitura com token limitado ao
  repositório. O GitDagBundle usa o espelho local das revisões aprovadas para
  origens autenticadas por App.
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
2. No Airflow-Management, pedir ao operador o registo do projeto, dos ambientes
   autorizados e do acesso de leitura. Configurar a App de leitura da organização
   ou a deploy key SSH prevista no registo. O acesso é reutilizado nas releases
   seguintes. [Configuração das origens privadas](docs/GITOPS-DEPLOYMENT.md#origens-privadas-com-github-app)
3. O workflow `Request Deployment` abre o PR de deployment. O merge protegido
   autoriza a versão e a reconciliação confirma o resultado no ambiente. Consultar
   [o guia de onboarding, incluindo onde instalar a chave e como verificar o acesso](INTEGRATION.md).

## Pedir e verificar recursos de um consumidor

1. Declare Connections, Pools, runtime, volumes e acessos de rede nos contratos
   em `airflow/contracts/`. O operador revê o mapeamento do projeto em
   `policies/project-bindings.json` e os valores por ambiente em
   `policies/resource-authority.json`. Guarde no Git os identificadores e a
   configuração pública. Entregue credenciais pelo canal privado do ambiente.
2. Publique o SHA completo na branch registada. Se ainda não houver pedido para
   esse SHA, abra-o pelo workflow nativo. Use `development` com `air-dev` ou
   `production` com `main`. Para reativar um manifesto desativado, acrescente
   `-f reactivate=true` ao pedido explícito.

   ```sh
   gh workflow run request-deployment.yml --repo "$MANAGER_REPOSITORY" --ref main \
     -f project_id="$PROJECT_ID" -f environment="$DEPLOYMENT_ENVIRONMENT" \
     -f commit_sha="$CONSUMER_SHA"
   ```

3. Reveja o PR gerado para o manifesto e o PR agrupado de recursos do projeto e
   ambiente. Os merges protegidos autorizam, respetivamente, o SHA e os hashes
   dos recursos. O GitOps executa o apply após o CI da `main`. Entregue os
   recursos externos que o reconciliador indicar como pendentes.
   [Aprovações agrupadas](docs/BATCHED-RESOURCE-APPROVALS.md)
4. Após entregar credenciais ou recursos, a reconciliação seguinte verifica os
   recursos no worker. Se precisar de antecipar o ciclo agendado, use o workflow
   protegido e acompanhe os resultados na vista Operations.

   ```sh
   gh workflow run reconcile-resources.yml --repo "$MANAGER_REPOSITORY" --ref main
   gh run list --repo "$MANAGER_REPOSITORY" --workflow reconcile-resources.yml \
     --branch main --limit 5
   gh run watch "$RUN_ID" --repo "$MANAGER_REPOSITORY" --exit-status
   ```

   Confira o estado de cada recurso, o resultado PRE/POST, o SHA efetivo e os
   DAGs no recibo GitOps do ambiente. Um workflow concluído pode ter mantido um
   projeto adiado enquanto aguarda um recurso. Consulte a lista detalhada de
   recursos no recibo. `PENDING_APPROVAL` pode agrupar autorizações ainda em
   falta e entradas `credentials:` por entregar. `PENDING_CREDENTIALS` indica
   que o bloqueio restante está na entrega das credenciais.
   [Matriz de deployment](docs/ENVIRONMENT-GOVERNANCE.md#matriz-de-deployment)

### Bases, identidades e certificados PostgreSQL

1. Registe a instância, o ambiente, as bases, as roles e os privilégios pedidos.
   Se o projeto já estiver adotado pelo PostgreSQL Manager, declare a necessidade
   física no repositório consumidor, em `requests/<projeto-postgresql>/`. A
   autoridade PostgreSQL trata o pedido, a decisão e o recibo assinado. A
   autorização da Connection e a verificação no worker continuam no Airflow.
   [Interface e ativação PostgreSQL](docs/POSTGRES-MANAGER-INTERFACE.md)
2. Na instalação existente gerida pelo Airflow, combine a provisão com o
   responsável pela instância. Para bases novas e roles próprias registadas na
   política do manager, execute o provisionador a partir da `main` revista no
   anfitrião administrativo, com o estado do runner anexado. Confirme previamente
   a instância, o ambiente e a CA de cliente em que o servidor já confia.
   O responsável pela CA executa a emissão com a referência local aprovada.
   Confirme o caminho da CA pública e valide que o HBA tem zero erros de parsing.

   ```sh
   docker exec -u postgres "$APPROVED_POSTGRES_CONTAINER" psql -X -At \
     -d postgres -v ON_ERROR_STOP=1 -c 'SHOW ssl_ca_file' \
     -c 'SELECT count(*) FROM pg_hba_file_rules WHERE error IS NOT NULL'
   ```

   ```sh
   AIRFLOW_MANAGEMENT_ENVIRONMENT="$MANAGER_ENVIRONMENT" \
     "$MANAGER_PYTHON" infrastructure/postgres/provision_project.py \
     --project-id "$PROJECT_ID" --ca-dir "$APPROVED_CLIENT_CA_DIR"
   ```

   `MANAGER_ENVIRONMENT` é `dev` ou `prd` e seleciona política e estado. Este
   comando usa a instância PostgreSQL local definida no
   [provisionador](infrastructure/postgres/provision_project.py).
   Para outra instância ou alterações a bases e roles existentes, siga o
   procedimento da respetiva autoridade PostgreSQL.
3. Para emissão ou rotação numa instância adotada pelo PostgreSQL Manager, o
   operador prepara um CSR com o `CN` igual à role e conserva a chave privada no
   estado privado. O pedido aprovado `security-operation` fixa a instância, a
   fingerprint da CA, o binding e o hash do CSR. O operador disponibiliza o CSR
   como `<sha256>.csr` em `PGMANAGER_PKI_STATE`. O runner resolve a CA existente
   em `PGMANAGER_CLIENT_CA_ROOT/<instância>` e emite o certificado sob o lock da
   autoridade. O staging gera o recibo de preparação. A entrega e a prova de
   ligação seguem a janela operacional aprovada.

   ```sh
   "$PGMANAGER_PYTHON" "$PGMANAGER_CODE_ROOT/postgresctl" admin stage-security \
     "$APPROVED_REQUEST_SHA256"
   "$PGMANAGER_PYTHON" "$PGMANAGER_CODE_ROOT/postgresctl" control certificate-status \
     "$CLIENT_CERTIFICATE" "$CA_CERTIFICATE"
   ```

   [Procedimento de emissão, rotação e revogação](https://github.com/PedroMglo/PostgresSQL-Manager/blob/main/security/README.md)
4. O responsável pelas bases aplica as migrações e os grants revistos do
   consumidor. Para identidades emitidas externamente, entregue ao operador
   do Airflow as referências para `secrets/connection-credentials.json`, os
   certificados `<login>.crt`, as chaves `<login>.key` e a CA pública `ca.crt`
   no estado administrativo do ambiente. O operador preserva as entradas
   existentes, atualiza o ficheiro sob `deploy.lock` e mantém as chaves em
   modo `0600`. O reconciliador confirma base, login e ligação `verify-full`
   a partir do worker autorizado. Valide também a recusa de ligações fora
   do âmbito aprovado. A chave da CA fica com o emissor.
   [Provisionamento e verificações de recursos](docs/ENVIRONMENT-GOVERNANCE.md)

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
