# Autorizações e configurações por ambiente

O manifesto de deployment mantém oito campos. O ambiente administrativo e a
branch são vinculados: `projects/dev/` → `development`/`air-dev`;
`projects/prd/` → `production`/`main`. O alias plano legado continua a pertencer
apenas à conformidade em DEV. Registar uma origem não autoriza produção; a
inscrição central deve enumerar explicitamente os ambientes permitidos.

O código pode usar `project.yml` com `environment: null` para promover o mesmo
SHA entre ambientes. As permissões e credenciais não acompanham o código.

## Aprovações

Os registos novos usam `policies/approvals/dev/` ou `policies/approvals/prd/`.
Os antigos, sem prefixo, continuam exclusivamente de conformidade. Os PRs
cumulativos são um por projeto **e ambiente**. O CI curto só aceita JSON regular,
até 32 KiB por registo, até 200 registos e um único âmbito. Isto é verificado
antes de disponibilizar a chave de leitura do consumidor.

O hash canónico não depende do commit do código. Inclui os artefactos resolvidos:
lock do runtime, configuração pública de Connection resolvida e mapeamento
físico de volumes, quando aplicável. Uma alteração administrativa relevante
invalida a aprovação. Os pedidos não conseguem alterar a origem nem os ambientes
autorizados no registo central.

## Connections portáveis

O contrato fixo não ganha campos. `connection.schema` continua a representar a
base de dados para o provider PostgreSQL; os schemas SQL são configuração dbt e
permissões PostgreSQL independentes. Não criar uma Connection por schema SQL.

Campos nativos não sensíveis podem ser `null` quando o registo central da
referência de credenciais fornece o valor efetivo. A resolução só preenche `null`
e exige correspondência exata de `project_id` e `conn_id`. Não substitui valores
literais. O pedido mostra os valores efetivos na aprovação e o hash vincula-os.
Uma referência incompleta ou alheia não concede acesso: permanece pendente.

`password` permanece sempre `null` no Git. Só o Secrets Backend oficial fornece
credenciais na execução. O CI de parsing não recebe credenciais, certificados ou
rede de produção. PostgreSQL continua a exigir TLS `verify-full`.

## dbt e armazenamento

O manager lê o nome literal de `profile` no `dbt_project.yml`; gera um perfil
nativo por projeto a partir da Connection e do schema de destino autorizados.
A password é uma referência `DBT_ENV_SECRET_*`, resolvida pela task através do
backend Airflow e entregue apenas ao subprocesso dbt. O perfil de parsing é
separado, descartável e sem credenciais operacionais.

Uma identificação lógica de volume pode mapear para nomes físicos distintos
em DEV/PRD, autorizados centralmente. Mounts fora das raízes do projeto, Docker
socket, privilégios ou destinos não inscritos continuam rejeitados.

## Workers e limites de confiança

Um perfil autorizado atribui serviço e fila Celery, CPU, memória, concorrência,
runtime e projetos de confiança. Workers dedicados recebem backends, fontes Git,
configuração de bundles e volumes próprios. Não se deduz isolamento de segurança
apenas da fila, Pool, venv ou Cluster Policy. Os autores de DAGs continuam entidades
de confiança; código arbitrário não confiável não está autorizado neste modelo.

A configuração operacional é um artefacto gerado. Os mounts por diretório evitam
que substituir um ficheiro no host deixe um container preso ao inode anterior.
Mudar um SHA fixo requer recarregar o DAG processor; os recursos versionados das
execuções anteriores devem ser retidos. Alterações incompatíveis de dependências
ou acessos exigem drain do perfil afetado.

## Matriz de deployment

O catálogo v1 mantém PRE-01..12 e POST-01..05. O JSON é validado pelo schema
`contracts/v1/deployment-evidence.schema.json`; o Markdown usa o mesmo resultado.
Evidência omitida é `NOT_VERIFIED`, POST não executado é `PENDING`. Ambos impedem
um falso sucesso. Em v1 não há warnings ou exceções que satisfaçam um gate
obrigatório. A aprovação do deployment nunca transforma uma falha em PASS.

## Estado da implementação

Este documento descreve os mecanismos em consolidação nos issues #74/#75.
Os testes de componentes e o rendering não demonstram por si só continuidade,
isolamento efetivo ou prontidão de produção. Consultar os recibos e a checklist
real de aceitação antes de promover consumidores. A exceção dlt/orjson existente
permanece limitada à conformidade e não é ampliada por esta alteração.


## Atualizações por projeto e configuração nativa

A pendência de um consumidor mantém a sua versão anterior observada; não impede
outros consumidores independentes. Alterações apenas de código reutilizam a imagem
por hash dos inputs da plataforma e base auditada, preservando os workers e os
bundles das execuções iniciadas. Alterar dependências, mounts, limites ou perfis
exige drain do grupo Celery afetado. Alterar a plataforma exige drain global.

O manager publica Variables de runtime e Connections Git no Secrets Backend
oficial. Os descritores públicos AIRFLOW_CONN_* contêm exclusivamente metadata
não sensível e permitem nomes físicos determinísticos durante parsing, sem I/O
nem resolução de passwords. O backend privado tem precedência oficial sobre as
variáveis de ambiente. Secrets de dados pertencem apenas ao respetivo grupo de
workers. Um projeto novo permanece sem admissão explícita até à reconciliação.

Rollback restaura também os diretórios de configuração montados e os descritores
anteriores. Não elimina recursos novos, volumes, dados ou versões de bundles.
As verificações PRE continuam bloqueantes: integração de infraestrutura não
substitui os critérios de conformidade de um novo deployment.
