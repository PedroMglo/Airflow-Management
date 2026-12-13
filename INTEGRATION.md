# Integrar projetos

O procedimento vigente usa o [Data Platform Project Contract v1](contracts/v1/CONTRACT.md),
os [templates](templates/project/README.md) e o [deployment GitOps](docs/GITOPS-DEPLOYMENT.md).
A PIF está descontinuada e não integra a arquitetura.

1. Usar `air-dev` para DEV e `main` para PRD. Preservar a branch `airflow`
   da referência de conformidade. Gerar o standard numa pasta nova e rever o
   diff no repositório do consumidor. Airflow é sempre obrigatório. Escolher
   só os componentes necessários. A criação e proteção de repositórios e
   branches no GitHub requerem ainda intervenção administrativa.
2. Definir `project_id` estável, ownership, ambiente e componentes. DAG IDs
   seguem `project.domain.operation`, tags e limites do contrato. Usar APIs
   públicas, TaskFlow e providers oficiais. Parsing sem I/O, secrets ou instalação.
3. Fixar dependências e hashes num único requirements.lock por ambiente. Propor
   o Runtime Contract com imagem imutável auditada. Runtimes incompatíveis exigem
   isolamento aprovado ou drain; venvs não isolam autores não confiáveis.
4. Declarar recursos individuais em `airflow/contracts/{connections,runtimes,resources,access}/`.
   Todos os campos presentes, não aplicáveis null, justificações em português.
   Password é null; credenciais resolvidas pelo Secrets Backend aprovado.
   Pedido não concede privilégios. Roles/GRANTs PostgreSQL são administração
   separada, com menor privilégio e testes negativos. Exceções de segurança só
   existem no manager, temporárias e limitadas ao artefacto/ambiente aprovados.
5. Publicar o commit na branch do consumidor. A administração regista no
   manager a origem, os ambientes, o perfil técnico e uma chave só de leitura
   por repositório. O consumidor não escreve no manager, não altera os
   manifestos, não recebe tokens do manager e não lhe propõe PRs.
6. O manager faz descoberta ou recebe **Request Deployment**. Um administrador
   revê o SHA e o resultado dos checks no issue. A aprovação vinculada ao hash
   permite ao manager gerar um PR administrativo com os oito campos. Após CI
   e merge protegido, cada recurso continua sujeito ao seu próprio contrato,
   aprovação por PR e verificação. A instância atual só aplica DEV/conformidade.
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
DLT_CONFIG_FOLDER=.dlt e DLT_DATA_DIR para o volume autorizado por projeto/ambiente.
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

## Gerar e atualizar a estrutura

Consultar [CLI e workflows de consumidor](docs/CONSUMER-STANDARD.md) para instalação, bootstrap e migração.

Na raiz do manager com o lock de validação instalado, o validador existente
apresenta o plano por defeito. Exemplo para um worktree novo de DEV com dbt.

```sh
python -m validation.project ../exemplo --mode bootstrap --project-id exemplo --repository equipa/exemplo --component dbt
python -m validation.project ../exemplo --mode bootstrap --project-id exemplo --repository equipa/exemplo --component dbt --apply
python -m validation.project ../exemplo --mode check
python -m validation.project ../exemplo --mode update
```

Para dlt acrescentar `--component dlt`. O lock candidato de dlt continua
bloqueado fora da exceção de conformidade. Para preparar a outra branch usar
`--environment production` num destino novo ou rever o ambiente da declaração
durante a promoção. Nunca promover estado, referências de secrets ou aprovações
de DEV. Usar `--mode update --previous-manager-sha <SHA>` com uma versão ancestral
do manager para atualizar um workflow inalterado. Acrescentar `--apply` só num
worktree de proposta. O gerador desfaz as suas gravações em falhas normais. Após uma interrupção, inspecionar o estado. Rever o diff, corrigir conflitos e submeter PR no consumidor.
Um lock existente, regras de negócio e documentação local nunca são reescritos.
A aprovação de deployment é independente deste PR.
