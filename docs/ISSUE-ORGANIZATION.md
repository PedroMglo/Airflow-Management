# Organização automática de issues

O manager usa dois GitHub Projects privados nativos, ligados ao repositório:

- [Engineering](https://github.com/users/PedroMglo/projects/2): desenvolvimento da
  plataforma, agrupamento por Area, Status, milestone e vista de bloqueios.
- [Operations](https://github.com/users/PedroMglo/projects/3): pedidos dos
  consumidores, campos Consumer, Environment, Category, Status e Next action, vistas por consumidor,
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

`.github/workflows/issue-organization.yml` executa perante eventos de issues, dispatch explícito e conclusão de CI relevante dos PRs e da main. A agenda
nativa de Actions reconcilia a cada 30 minutos, cobrindo eventos suprimidos pelo
GITHUB_TOKEN e alterações de campos/dependências. Todas as execuções são
serializadas. Não exige triagem administrativa manual.
O evento pull_request_target é bloqueado por defeito pelo GitHub em repositórios
públicos. O organizador conserva essa proteção e usa a conclusão de CI já existente.
Outras transições de PR ficam cobertas pela agenda; o filtro nativo is:open
retira imediatamente de My Actions um PR encerrado.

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

Para cada consumidor com pedidos, conserva o parent identificado pelo marcador
estável, incluindo #225 para PDKP. Abaixo dele organiza ambientes e segmentos de
80 números de issue. Um pedido fica sempre no mesmo segmento, independentemente
do seu estado ou da ordem de leitura. Quando necessário, acrescenta níveis de
intervalos em base 80, até à profundidade nativa de oito níveis. A margem para
100 filhos diretos é verificada antes de cada mutação. Parents vazios não são
criados por categoria. A migração move os pedidos primeiro, libertando o parent
saturado antes de anexar os ambientes; não altera números, decisões, contratos,
milestones, comentários ou recibos. Um parent manual não é substituído. Parents
fecham apenas após leitura dos filhos nativos, incluindo filhos externos.

A reconciliação separa consumidor e ambiente. Uma falha fica NOT_VERIFIED no
relatório e não impede os âmbitos independentes. Eventos de issues/PRs operacionais
reconciliam o âmbito correspondente; a agenda e o dispatch explícito mantêm a
reconciliação integral. `--consumer` e `--environment` permitem retomas limitadas.
`--dry-run` só consulta e apresenta o plano. Não aplicar a migração com uma versão
antiga do organizador ainda ativa: ela tentaria repor a hierarquia anterior.
Pedidos de recursos são encerrados após provisionamento validado; versões históricas
sem autorização ou com substituição verificada podem ser encerradas como Superseded.
Pedidos de deployment são encerrados como Done apenas após recibo nativo; antecessores
sem aprovação podem ser retirados após validação de uma revisão posterior na mesma
branch, e promoções antigas apenas após o sucesso efetivo da promoção sucessora.
Um PR de deployment antigo nunca pode obter CI obrigatório com uma aprovação vinculada
a um manifesto administrativo anterior. Um parent ou cartão Done não constitui aprovação.
Os bloqueios usam dependências nativas e respetivos estados, não listas de
checkboxes paralelas. Milestones, comentários, números e histórico permanecem.

## Campos independentes e My Actions

Operations conserva Status/Next action para compatibilidade e projeta seis campos
independentes: Operational state, Administrative decision, Action owner, Blocker
cause, Required action e Owner intervention. Uma dependência não apaga o estado
operacional nem a decisão já registada. Uma falha técnica ou credencial ausente
não transforma um recurso aprovado num novo pedido de aprovação.

My Actions filtra exclusivamente `is:open "Owner intervention":Yes`. Inclui o PR
elegível para decisão administrativa, com CI do HEAD exato, ou a revisão nativa
solicitada ao administrador após CI. O issue associado remete para esse PR sem
duplicar a intervenção. CI pendente, geração de proposta, provisionamento,
rollout, credenciais, falha técnica e histórico ficam com o responsável adequado.
Um estado indecidível nunca aparece como pronto para merge.

Os campos de um cartão são enviados numa operação GraphQL nativa e lidos de
novo. Campos e vistas já equivalentes dispensam novas leituras de detalhes.
O Job Summary regista resultados por âmbito e falhas; o relatório JSON inclui
o inventário e o índice de lineage. Nenhum campo de Project autoriza recursos.
O resumo também conta chamadas REST/GraphQL, retries e leituras 304, sem tokens
ou payloads. A ausência de dependências usa o resumo nativo quando os dois
contadores blocked_by/total_blocked_by são inteiros zero. Dependências concluídas
continuam a ser lidas quando o total é positivo; dados ausentes ou incoerentes
exigem a consulta completa. A primeira migração dispõe de 30 minutos; qualquer
retoma aproveita as relações já verificadas, sem cancelar mutações em curso.
O histórico de comentários é lido em lotes GraphQL nativos de até 20 issues.
Históricos com mais de 100 comentários continuam pela paginação REST completa.
Não há cache persistente de recibos/autorizações; falhas de leitura excluem o
âmbito afetado da atualização de cartões/índices, com NOT_VERIFIED explícito.
Na hierarquia, só são lidos os parents do ambiente selecionado; os filhos já
observados são reutilizados e alterações de estado exigem nova leitura nativa.
O CI conserva o scanner obrigatório com o binário nativo fixado e verificado,
sem consulta de conta/licença pela API. A verificação percorre o histórico completo
alcançável pelo HEAD e falha perante deteções ou erros do scanner.

Os comentários de lineage são publicados a intervalos mínimos de dois segundos,
até 200 alterações por ronda. Um limite ou falha conserva o readback de Projects
e as publicações concluídas no relatório; a execução seguinte compara o índice
já existente antes de retomar. Corpos de erro da API não são publicados.

## Lineage operacional

`scripts/operation_lineage.py` produz nós e relações nos dois sentidos para
consumidor/ambiente, SHA, contrato/hash, issue, proposta, registo administrativo,
merge, dependências nativas, workflow, provisionamento e recibo publicado. Só
associa propostas e recibos ao âmbito e hash correspondentes. Um relatório de
validação sem POST PASS não é um recibo de deployment efetivo. A ausência de
registo não é apresentada como aprovação. O índice não substitui a validação
de Git, autorização, validade, worker ou recibos privados.

A descoberta de contratos reconcilia as dependências nativas do deployment da
versão desejada antes da geração dos mounts ou do provisionamento. Reutiliza os
pedidos canónicos de mesmo hash, origem e ambiente, mesmo quando o rollout está
bloqueado. A ronda periódica existente recupera eventos ou relações em falta;
relações já verificadas não são recriadas e dependências manuais são conservadas.
Esta associação não aprova contratos nem declara recursos efetivos. A entrega do
GitOps exige descobrir, representar e retomar os bloqueios; não exige que um
agente assuma a custódia ou provisione manualmente todos os workloads.

O organizador publica um comentário de links por pedido sob a identidade do bot,
atualizando apenas o seu próprio índice após readback. Recibos e comentários
históricos permanecem. Os recibos novos de recursos acrescentam o âmbito, commit
administrativo e workflow; os antigos continuam reconhecidos sem migração ou
reaprovação. Propostas individuais históricas e lotes são indexados.
Relatórios antigos de administradores registados só entram no índice para pedidos
encerrados como completed, após validar hash/âmbito. São identificados como
históricos, sem criar prova de grant atual ou alterar autorização. Relatórios de
deployment têm de corresponder também à branch exata do pedido.

Cada run conserva o relatório JSON, incluindo o grafo bidirecional e readback dos
cartões, num artefacto GitHub Actions identificado por run/attempt, durante 30 dias.
Só se publica esse ficheiro de apresentação; diretórios do runner, credenciais e
corpos de comentários não são incluídos. Resultados parciais NOT_VERIFIED também
são conservados quando o relatório existe, sem transformar falha em sucesso.
O log mostra identidades das alterações e contadores API. O artefacto expira;
decisões, recibos e referências canónicas permanecem nos issues/PRs e no Git.

A interface é evidência por identidade e URL, sem credenciais, SQL ou acoplamento
a um provider. Pode ser reutilizada pelo PostgreSQL Manager na adoção do #263.
Nesta fase não há escrita nesse repositório, encaminhamento físico novo ou cutover.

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

O ambiente exato do contrato permanece no cartão. Agregadores com vários ambientes
mostram Multiple. Trabalho genérico sem ambiente mostra Unspecified. O vínculo
entre issue e PR de deployment exige número do issue, projeto, ambiente e digest.
As propostas agrupadas de recursos só se refletem em issues com a mesma
identidade e hash. Referências em trabalho de Engineering não afetam esses pedidos.
Um hash igual não mistura repositórios ou branches de origem. Um pedido de origem
anterior pode conservar a decisão histórica e aparecer em Historical review;
não volta a pedir provisionamento na nova origem nem perde o histórico. Sinais
operacionais explícitos, como drift, continuam separados dessa decisão.

| Situação observada | Status | Next action |
| --- | --- | --- |
| Pedido de autorização sem PR elegível | Awaiting approval | Administrator · authorization |
| PR pronto, check correspondente ao SHA e GitHub indica merge possível | Ready for merge | Administrator · merge |
| PR draft | Draft | Author · review |
| PR ainda sem prova do HEAD exato ou atrás da main | Awaiting CI | Automation |
| CI falhou ou a revisão está bloqueada | CI failed / Review blocked | Operator · failure / Operator · dependency |
| Credencial pendente | Awaiting credentials | Credential custodian |
| Proposta, provisionamento ou rollout pendentes | Awaiting proposal / Awaiting provisioning / Awaiting rollout | Automation |
| Provisionamento, validação ou rollout falhou | Failed | Operator · failure |
| Pedido terminado, substituído, rejeitado, cancelado ou encerrado sem prova | Done / Superseded / Rejected / Cancelled / Closed without verification | History |

O merge termina o PR. O issue de deployment só aparece como Done com o recibo
nativo no âmbito exato. O provisionador mantém a responsabilidade de fechar
issues de recursos após prova efetiva ou supersession segura. O parent agrega
os sub-issues nativos. Estas vistas orientam a intervenção e o GitHub e os
validadores mantêm a autoridade sobre revisões, checks e autorização.
