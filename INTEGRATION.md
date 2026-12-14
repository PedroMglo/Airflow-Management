# Integrar projetos

O procedimento vigente usa o [Data Platform Project Contract v1](contracts/v1/CONTRACT.md),
os [templates](templates/project/README.md) e o [deployment GitOps](docs/GITOPS-DEPLOYMENT.md).
A PIF está descontinuada e não integra a arquitetura.

1. Criar `air-dev` para DEV e promover o mesmo SHA aprovado para `main` em PRD,
   sem migrar código nem alterar a arquitetura operacional de outros projetos.
   A branch órfã `airflow` da referência original mantém a compatibilidade legada
   de conformidade. Copiar apenas `templates/project/airflow/` e o
   `.gitignore` adequado; substituir identificadores e preencher `project.yml`.
   Ativar dlt/dbt apenas quando necessários. DAGs organizam tasks; ingestão fica
   em dlt/, SQL de negócio em dbt/ e código especializado em scripts/.
2. Definir `project_id` estável, ownership, ambiente e componentes. DAG IDs
   seguem `project.domain.operation`, tags e limites do contrato. Usar APIs
   públicas, TaskFlow e providers oficiais. Parsing sem I/O, secrets ou instalação.
3. Fixar dependências e hashes num único requirements.lock do runtime. Propor
   o Runtime Contract com imagem imutável auditada. Runtimes incompatíveis exigem
   isolamento aprovado ou drain; venvs não isolam autores não confiáveis.
4. Declarar recursos individuais em `airflow/contracts/{connections,runtimes,resources,access}/`.
   Todos os campos presentes, não aplicáveis null, justificações em português.
   Password é null; credenciais resolvidas pelo Secrets Backend aprovado.
   Pedido não concede privilégios. Roles/GRANTs PostgreSQL são administração
   separada, com menor privilégio e testes negativos. Exceções de segurança só
   existem no manager, temporárias e limitadas ao artefacto/ambiente aprovados.
5. Publicar o commit na branch autorizada e registar a origem/ownership,
   componentes, perfil de execução e recursos permitidos no catálogo administrativo.
   Instalar deploy key SSH read-only por repositório e ambiente autorizado.
   O workflow **Request Deployment** importa a origem sem executar código,
   cria o pedido imutável e, após `/approve-deployment <hash>`, propõe o manifesto
   por PR. Também pode ser proposto diretamente em `projects/dev/<project_id>.json`
   ou `projects/prd/<project_id>.json`, sujeito à mesma aprovação vinculada:
   apenas
   contract_version, project_id, repository, branch, commit_sha, bundle_path,
   environment e enabled. O bundle_path é airflow; usar SHA completo imutável.
   Não editar o JSON técnico GitDagBundle nem copiar código para o manager.
6. O CI valida contrato, segurança, compatibilidade e DAGs em ambiente isolado.
   Após merge em main protegida, Actions descobre/reutiliza pedidos de recursos,
   prepara PRs de autorização e reconcilia apenas o conteúdo aprovado por merge.
   Issues/PRs aparecem ligados no Project Operations, com hierarquia automática.
   Aprovações continuam válidas enquanto conteúdo/bindings relevantes coincidirem.
7. O deployment gera configuração nativa, valida o candidato, aguarda drain e
   aplica imagem/código associados. Connections e recursos pendentes são visíveis
   com tags; hooks nativos de política/execução e controlos efetivos bloqueiam
   tasks. Tags/pausa não são segurança. Sem controlo garantido, não promover código.
8. Confirmar SHA efetivo, runtime, imports, recursos verificados e execução técnica
   opt-in. Confirmar paths relativos ao bundle e artefactos por run. Ativar schedule
   ou alterar pausa apenas conforme a intenção operacional revista do projeto.
   Rollback propõe o SHA anterior por PR; não reverte dados, schemas ou checkpoints.

## dlt OSS

A organização é `.dlt/config.toml`, sources/ e pipelines/ dentro de airflow/dlt/.
A pasta dlt/ não tem `__init__.py` que sombreie a biblioteca. Antes do primeiro
import, a task define cwd/DLT_PROJECT_DIR para o dlt/ do **bundle da execução**,
DLT_CONFIG_FOLDER=.dlt e `pipelines_dir`/DLT_PIPELINES_DIR para o volume autorizado
por projeto/ambiente.
Não há paths específicos do anfitrião nem scheduler/runner dlt independente.

Preservar pipeline_name, destino e identidade incremental. Pool single-writer e
max_active_runs=1 protegem a mesma identidade. dlt carrega raw e os seus metadados
nativos; dbt transforma raw em staging/intermediate/marts. Chave estável, cursor,
write disposition e schema contract são definidos pelos formatos/APIs nativos.
Usar `raise_on_failed_jobs()` e propagar erros. Não apagar pacotes pendentes em
retries nem criar uma tabela própria de checkpoints. Recuperação do destino é
verificada em fixtures sintéticas descartáveis; nunca apagar estado real para testar.

## dbt e lineage

Usar source()/ref(), adapter oficial, schemas físicos confirmados e testes/docs
proporcionais. Airflow inicia o comando; dbt resolve o grafo de modelos. Guardar
manifest.json, run_results.json, freshness e catalog.json quando produzido em
artefactos isolados por run. Qualidade falhada deve falhar a task e impedir Assets.

Usar OpenLineage oficial e namespace/nome físico canónico para PostgreSQL. Não
inventar fontes ou lineage de colunas. Preservar parent run IDs e limitar facets
sensíveis. A perda do backend não pode repetir dados já carregados; consultar
[readiness e evidências](docs/READINESS.md) para os mecanismos e limites testados.

## Referências independentes verificadas

`conformance-tabular` demonstra dlt incremental, recuperação nativa, dbt e lineage
conectado da fonte sintética até aos marts. `conformance-files` usa seeds/dbt e
lineage de modelos, sem instalar ou exigir dlt. Cada worker executou apenas a
projeção do seu projeto, sem a fixture da Casa no índice de execução. Ambos usam
configuração, contratos e autorizações; adicionar um consumidor não exige editar
código funcional, workflows ou Compose base.

As [evidências reais](docs/evidence/GENERIC-CONSUMERS.json) incluem resultados SQL,
invocation IDs dbt, recusas PostgreSQL, runtimes e commits observados. O manager
observa estes dados nativamente para os gates PRD; relatórios do consumidor não
substituem evidência. Código não aprovado é validado em isolamento, sem secrets de
produção, socket Docker ou acesso privilegiado. Autores aprovados são de confiança;
workers, Pools e Cluster Policies não são uma sandbox para código arbitrário.
