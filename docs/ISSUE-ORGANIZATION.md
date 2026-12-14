# Organização automática de issues

O manager usa dois GitHub Projects privados nativos, ligados ao repositório:

- [Engineering](https://github.com/users/PedroMglo/projects/2): desenvolvimento da
  plataforma, agrupamento por Area, Status, milestone e vista de bloqueios.
- [Operations](https://github.com/users/PedroMglo/projects/3): pedidos dos
  consumidores, campos Consumer/Environment/Category/Status, vistas por consumidor,
  ambiente, categoria, aprovações pendentes, PR Review, Provisioning, Action Required,
  Deployments e History.

`policies/issue-organization.json` contém apenas regras administrativas. O script
`scripts/organize_issues.py` utiliza as APIs REST/GraphQL oficiais. Não altera
contratos, permissões, aprovação, deployment ou credenciais dos consumidores.
O GITHUB_TOKEN não tem acesso a Projects de utilizador. O runner alojado utiliza
`PROJECTS_TOKEN`, credencial dedicada ao scope project; as mutações de issues usam
GITHUB_TOKEN. Não usa keyring do proprietário, Docker ou credenciais do host.
A leitura posterior dos campos verifica estado, âmbito e pertença de todos os cartões geridos.

## Manutenção contínua

`.github/workflows/issue-organization.yml` executa perante eventos de issues,
comentários de decisão, dispatch explícito e validação de main/PR relevante. A agenda
nativa de Actions reconcilia a cada 30 minutos, cobrindo eventos suprimidos pelo
GITHUB_TOKEN e alterações de campos/dependências. Todas as execuções são
serializadas. Não exige triagem administrativa manual.

Só é executado código administrativo de main. O runner não faz checkout de
consumidores ou PRs nem interpreta comandos/código dos issues. O conteúdo é
tratado como dados. Este runner é privilegiado e destina-se exclusivamente aos
operadores de confiança da plataforma.

A classificação automática de um pedido canónico usa o project_id e tipo do
contrato. A classificação pode apresentar um consumidor ainda não autorizado;
isso não o regista nem concede recursos. Novos trabalhos da plataforma entram
em Engineering/General sem necessitar de um número de issue pré-registado.
Operações gerais com a label de um consumidor registado são encaminhadas para
Operations, sem serem apresentadas como aprovações de recurso.

Para cada consumidor com pedidos, cria ou reutiliza um único parent identificado
por marcador estável. Não cria parents vazios ou por categoria. O parent reúne
os sub-issues nativos, fecha quando todos terminam e reabre com novos pedidos.
Pedidos de recursos são encerrados após provisionamento validado; versões históricas
sem autorização ou com substituição verificada podem ser encerradas como Superseded.
Pedidos de deployment são encerrados como Done apenas após recibo nativo; antecessores
sem aprovação podem ser retirados após validação de uma revisão posterior na mesma
branch, e promoções antigas apenas após o sucesso efetivo da promoção sucessora.
Um PR de deployment antigo nunca pode obter CI obrigatório com uma aprovação vinculada
a um manifesto administrativo anterior. Um parent ou cartão Done não constitui aprovação.
Os bloqueios usam dependências nativas e respetivos estados, não listas de
checkboxes paralelas. Milestones, comentários, números e histórico permanecem.

## Estado verificado

Projects 2/3, parent de Operations #15, relações com #6–#12 e a hierarquia
Engineering foram aplicados e consultados pela API. A reconciliação seguinte
não reportou diferenças, preservando IDs. Evidência:
`docs/evidence/ISSUE-ORGANIZATION.json`; testes de classificação e lifecycle em
`tests/test_issue_organization.py`.

O workflow foi ativado pelo merge do PR #16 e executou automaticamente com
sucesso na main protegida. Os PRs de autorização #23/#24 entraram no Operations;
os issues #6/#7 foram encerrados pelo provisionamento validado, preservando as
referências e o histórico. Falha de autenticação/API falha o job e deixa o estado
anterior; uma reconciliação posterior retoma sem aprovar recursos.

## Estados e ambiente

O ambiente exato do contrato é projetado sem converter conformance em development.
Agregadores com vários ambientes mostram Multiple; trabalho genérico não classificado
por ambiente mostra Unspecified. Um PR draft não é uma aprovação pendente. Um issue de
deployment com PR aberto está Awaiting review; após merge fica Awaiting rollout até
a prova nativa. Marcadores criados por autores externos não são pedidos administrativos.
A reconciliação não atribui autorizações nem aplica código.
