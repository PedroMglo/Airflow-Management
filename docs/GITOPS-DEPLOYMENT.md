# Deployment declarativo

`projects/dev/<project_id>.json` e `projects/prd/<project_id>.json` são a fonte
administrativa permanente com os oito campos do schema v1. O catálogo flat
histórico serve de alias em DEV. Aliases divergentes bloqueiam o catálogo.
O commit do consumidor deve pertencer à branch registada.
O JSON técnico do GitDagBundle e o índice dos recursos são gerados, não editados.

Após CI e merge na main protegida, o workflow `deploy.yml` usa exclusivamente
código administrativo revisto. Lê objetos Git, verifica contratos e decisões
imutáveis, associa o lock à imagem auditada e prepara uma imagem da plataforma
sobre esse runtime. Não reinstala dependências funcionais. Código e parsing do
consumidor são validados num container sem rede, secrets, capabilities, escrita
no host ou Docker socket. Parsing oficial Airflow e dbt usam as ferramentas
nativas. DAG IDs duplicados entre bundles bloqueiam a promoção.

Os resultados aprovados ficam associados ao fingerprint dos inputs e à imagem
imutável em `.local/deployments/validated/`. Inputs idênticos reutilizam os
resultados. Aprovações, expiração e disponibilidade de recursos são reconciliadas
novamente; um cache de testes nunca concede uma autorização.

Snapshots administrativos desatualizados produzem DEFERRED_REVISION, não uma
rejeição de recurso. O executor conserva a transação e os recibos anteriores.
`administrative_recovery.py` consulta a main protegida, exige o CI nativo da nova
revisão e utiliza um dispatch do workflow existente quando não há sucessor em
curso. CI pendente e limites prolongados aguardam o fallback periódico. Não muda
o checkout durante uma mutação, não reenvia rollback/reativação com inputs
implícitos e não aprova nem integra PRs. APPLYING/RESUMING continuam protegidos.

Request Deployment lê a main administrativa atual e vincula a proposta ao HEAD
real do checkout; o SHA antigo do evento em fila não invalida uma proposta nova
legítima. Cada consumidor da reconciliação de recursos e cada PR da manutenção de
CI têm resultado próprio. Falhas não são convertidas em concessões ou retiradas;
consumidores independentes continuam e o resultado agregado fica NOT_VERIFIED.
Uma retoma consulta novamente Git, decisões e estado efetivo. Leituras transitórias
têm até três tentativas e backoff nativo limitado; mutações ambíguas não são
reenviadas. Branches data-only mantêm o HEAD esperado e a admissão existente.

O rollout verifica pela API pública as execuções queued/running no âmbito
afetado. Alterações incompatíveis de runtime, recursos ou configuração do
worker aguardam o drain do respetivo grupo. Alterações ao plano de controlo
aguardam todos os grupos do ambiente. Se houver execuções abrangidas, o rollout
devolve `DEFERRED_DRAIN`. Uma revisão compatível do bundle pode avançar com
execuções em curso. Antes de aplicar, o manager pausa os DAGs afetados e
revalida o estado. O worker verifica os exports do GitDagBundle e a API confirma
o SHA publicado.
As credenciais e os controlos efetivos são novamente verificados para o novo
worker antes de restaurar a pausa operacional anterior. Projetos desativados
permanecem pausados. Nenhum recurso ou dado é eliminado.

O snapshot de recuperação é construído da configuração efetivamente observada
no Docker, incluindo readonly rootfs, tmpfs, limites, redes e volumes externos.
Pode conter informação privada do ambiente: fica local, com acesso 0600, sem
upload para Actions, Git ou logs. Um rollout falhado restaura a configuração
anterior e deixa os DAGs pausados para revisão. Não faz rollback de dados,
schemas ou checkpoints. O rollback administrativo normal é um PR que repõe
o commit aprovado no manifesto; snapshots são recuperação técnica, não uma
segunda fonte de verdade. Não executar os antigos scripts manuais sobre uma
base ativa; `gitops_deploy.py` é o único comando de promoção.

Cada grupo Celery reúne projetos de confiança e runtimes compatíveis.
Durante drain, um worker que já contém envelopes de recursos conserva a
verificação dos recursos da sua execução efetiva, ligados às aprovações originais.
Não trocar ou retirar identidades/credenciais em utilização; mudanças de
capacidade, revogação e desativação devem respeitar o procedimento de manutenção.
Revogações e expiração continuam a bloquear novos acessos e tasks. Um manifest
não confere acesso, e estes controlos não são uma sandbox para autores arbitrários.

Para integrar outro projeto: preencher o template, publicar os contratos, propor
o manifesto e registar administrativamente a identidade read-only de origem e o
perfil de execução. Novos providers/runtimes precisam de suporte e auditoria
explícitos. O grupo atual exige uma imagem de dependências compatível; não
instalar packages nas tasks para contornar incompatibilidades. Segredos em falta
mantêm o pedido pendente.

A main exige commits assinados. Usar a assinatura local configurada e os hooks
do repositório. Os fluxos de publicação pela GitHub App vinculam o commit
verificado à árvore revista e passam pelo PR e pelos checks obrigatórios.

Deployment e reconciliação de recursos têm filas separadas por ambiente, ambas
com `queue: single` e `cancel-in-progress: false`. Os dois workflows usam o
mesmo `deploy.lock` dentro de cada ambiente para serializar mutações no host.

### Coordenar integrações durante o rollout

Integrar PRs de Engineering no host administrativo sob os locks existentes,
primeiro DEV e depois PRD. Usar o diretório de estado do runner e abrir uma
shell com os dois locks:

```sh
: "${AIRFLOW_MANAGEMENT_STATE_DIR:?Defina o diretório de estado do runner}"
test -f "$AIRFLOW_MANAGEMENT_STATE_DIR/deploy.lock" &&
  test -f "$AIRFLOW_MANAGEMENT_STATE_DIR/environments/prd/deploy.lock" &&
  flock "$AIRFLOW_MANAGEMENT_STATE_DIR/deploy.lock" \
    flock "$AIRFLOW_MANAGEMENT_STATE_DIR/environments/prd/deploy.lock" sh
```

Com os locks adquiridos, confirmar os recibos DEV e PRD. Se uma transação ficou
em `APPLYING` ou `RESUMING`, verificar o snapshot e a intenção de pausa pelo
procedimento de recuperação antes de um merge de rotina. Para integrar,
verificar os checks do SHA revisto e usar
`gh pr merge --merge --match-head-commit "$PR_HEAD_SHA" "$PR_NUMBER"`
no repositório do manager. Sair da shell para libertar os locks antes de
aguardar Actions. Para encadear rollouts, confirmar no resultado e no recibo
qual revisão ficou efetiva e quais projetos ficaram diferidos.

O GitOps revalida a main antes de confirmar. Uma alteração ao código, às
políticas ou ao catálogo obriga a nova preparação. Uma aprovação estritamente
aditiva pode preservar a transação, que continua a usar o snapshot inicial.

Quando DEV e PRD correm em hosts distintos, o operador pode indicar um único
`promotion_project` no workflow de deployment da main protegida. O job DEV lê o
recibo, a API, o worker e os artefactos nativos sob o lock DEV. O job PRD recebe
só os IDs dos checks positivos e o vínculo ao manifesto, imagem e lock exatos,
na mesma revisão e tentativa do workflow. Os dados, artefactos e IDs privados
dos DagRuns continuam no host DEV. Uma prova ausente, divergente ou com mais de
15 minutos mantém a promoção pendente. Um retry requer ambos os jobs para essa
tentativa. O workflow sem `promotion_project` mantém a reconciliação habitual.

Quando o rollout exigir uma janela com a main fixa, coordenar no issue e
registar as proteções atuais. Criar uma regra GitHub adicional **Restrict
updates**, só para `refs/heads/main`, sem bypass, e registar o ID. Libertar os
locks antes de aguardar o workflow GitOps. No fecho, confirmar que terminou a
mutação e verificar o recibo e o estado efetivo. Em caso de falha, registar a
recuperação ou a intervenção necessária. Remover a regra temporária pelo ID
registado e confirmar por leitura que as restantes proteções permanecem ativas.
O operador que retomar uma janela interrompida usa o registo do issue para
concluir esta verificação. [Regras nativas](https://docs.github.com/en/repositories/configuring-branches-and-merges-in-your-repository/managing-rulesets/available-rules-for-rulesets#restrict-updates)

Contratos de recursos representam estado permanente. Uma aprovação inalterada
não recebe uma validade artificial de quinze minutos dependente da pontualidade
do cron do GitHub. A reconciliação continua a verificar estado efetivo e drift;
status, hash, boot do worker e namespace de rede continuam bloqueantes nas tasks.
Uma exceção de segurança mantém sempre a sua validade explícita e expira mesmo
sem uma reconciliação. Registos antigos com uma lease explícita continuam a ser
respeitados pelo gate até serem revalidados pelo gestor.

Os componentes Airflow usam `init: true` do Docker Compose para recolher processos
filhos órfãos. O diagnóstico de 13-12 encontrou 252 processos zombie no DAG
processor e 254/256 entradas no cgroup, impedindo os health checks. A correção
mantém o limite de processos e é aplicada pelo rollout normal após drain. Os
snapshots preservam também esta opção para recuperação.

### Preparar um candidato sem substituir o deployment ativo

O mesmo gerador aceita um manifesto nativo de oito campos fora do catálogo:

```sh
python scripts/generate_release.py \
  --manifest /caminho/privado/candidato.json \
  --source projeto=/caminho/checkout-git-autorizado \
  --index-only --output .local/candidate-preview
```

A proposta passa pelo mesmo JSON Schema e identidade administrativa. O SHA deve
pertencer à branch autorizada. O runtime é selecionado pelo `project.yml` e deve
ter exatamente um Runtime Contract correspondente. Imagem e lock permanecem
vinculados ao pedido imutável; auditoria, aprovação e entrega continuam gates
independentes. A seleção do runtime não reutiliza o default histórico do perfil.

`--index-only` gera apenas `project-index.json` e `airflow.cfg`, com GitDagBundle
oficial fixado no SHA. Não gera mounts/perfis operacionais, não provisiona recursos,
não verifica ligações nem aplica configuração aos serviços. Estes ficheiros são
artefactos privados descartáveis: nunca devem substituir manualmente o catálogo
ou ser apresentados como deployment concluído. A aplicação continua pelo fluxo
GitOps existente, após todos os controlos obrigatórios.

O gate de referências examina operandos de caminhos de filesystem e pesquisa de
imports, incluindo aliases e constantes locais simples. Literais em comparações
de segurança, mensagens e fixtures negativas não são referências executáveis.
A regra é igual para código e testes; não constitui confinamento de Python nem
substitui o isolamento e a confiança dos autores.

A análise da Casa em `docs/CASA-CANDIDATE-READINESS.md` mostra uma preparação sem
ativação, distinguindo aprovações administrativas de recursos entregues.

## Iteração em DEV

Para verificar uma alteração antes de pedir um deployment, execute a validação
de contratos e o parser Airflow na estação. A partir do checkout do Manager,
use o ambiente Python do projeto, um checkout do consumidor e uma imagem de
worker revista que já exista no Docker local.

```bash
consumer=/caminho/do/consumidor
image=sha256:ID_DA_IMAGEM_LOCAL
snapshot=$(mktemp -d)
docker image inspect "$image" >/dev/null
git -C "$consumer" archive HEAD airflow | tar -x -C "$snapshot"
python -m validation.project "$snapshot"
PYTHONPATH="$PWD/scripts:$PWD" python -m validation.dags.parse "$snapshot" --image "$image"
```

O parser usa SQLite descartável, rede desativada e apenas os ficheiros
versionados da pasta `airflow`. Esta verificação local dispensa GitHub Actions
e pode ser repetida antes de cada pedido de deployment gerido.

Um manifesto DEV integrado continua a selecionar um SHA imutável da fonte registada.
O GitOps publica os DAGs importáveis mesmo quando uma ligação, credencial ou outra
autorização ainda está pendente. Os DAGs que declaram essa dependência continuam
sinalizados e bloqueados no respetivo pool. O worker recebe apenas os volumes,
credenciais e rotas com autorização efetiva para DEV. Ao aparecer a autorização ou
o input necessário, a reconciliação do GitOps atualiza a configuração no mesmo SHA.

As verificações dos ficheiros auxiliares do repositório, os testes unitários, o
`dbt parse` e a matriz PRE/POST são informação de revisão em DEV. Uma falha fica no
relatório e não impede o deploy. A promoção continua a exigir evidências de
qualidade válidas. As fronteiras da fonte, a ausência de segredos no bundle, os
imports Airflow, a compatibilidade do runtime e o isolamento do worker são
requisitos de funcionamento também em DEV.

Quando uma revisão nova chega depois de um rollback DEV concluído, o GitOps
confirma o recibo, o inventário e as pausas, e tenta aplicar a nova revisão
automaticamente. Uma transação interrompida durante aplicação ou retoma exige
revisão dos seus registos. O GitOps guarda a configuração da transação para
restaurar os serviços e as pausas em caso de falha. DEV é descartável e o
Manager não captura backups de bases, volumes, dados ou credenciais de DEV.

Em PROD, recursos, qualidade, evidência DEV e a matriz PRE/POST continuam a
condicionar a promoção e o rollout.

## Aprovação única dos novos deployments

```mermaid
flowchart TD
  A[Branch registada e SHA do consumidor] --> B[Verificação inicial em leitura]
  B --> C[Issue canónico por ambiente, SHA e revisão administrativa anterior]
  C -->|Validação inicial aprovada| D[PR automático com um manifesto JSON]
  C -->|Validação inicial falhou| F[Falha projetada no Operations]
  D --> E[platform-required para o HEAD exato]
  E -->|Check aprovado| G[Merge por administrador na main protegida]
  D -->|Fecho sem merge| H[Rejeitado]
  C -->|Fecho antes do merge| I[Cancelado]
  G --> J[PRE, recursos independentes e evidência DEV para PRD]
  J --> K[Drain quando necessário e rollout]
  K --> L[POST e recibo nativo de sucesso]
  L --> M[Fecho do issue e supersession comprovada]
```

A descoberta usa `air-dev` para DEV e `main` para PRD. Após a verificação
inicial, o manager abre o issue e o PR data-only na mesma reconciliação. O
manifesto retém os oito campos. O issue associa a origem registada, o SHA,
o ambiente e o último commit first-parent que alterou o manifesto. O digest
`merge-only/v1` usa o domínio `platform-deployment/merge-only/v1` e aparece no
issue, no PR e na branch interna. O commit do bot é verificado pelo GitHub.
O PR referencia o issue pelo número nativo e preserva o check obrigatório
`platform-required`. O merge protegido é a decisão administrativa do deployment.
A autorização de cada recurso continua a seguir o respetivo contrato e prova.

Pedidos que já existem com a identidade histórica preservam o corpo, o hash,
o número e o fluxo de comentário seguido de merge, incluindo pedidos ainda
pendentes. A verificação de promoção reconhece os dois protocolos. A admissão
confere o manifesto exato, a origem, o ambiente, o digest e a revisão anterior.
Para o novo protocolo confere também a prova inicial da versão atual dos
validadores e o histórico de fecho. Antes de aplicar, o manager exige commit de merge
assinado e decisão do administrador autorizado, o conteúdo efetivo no
histórico first-parent e os gates PRE/POST e de autorização em vigor.

- **Rejeição.** Fechar o PR sem merge. O manager conserva a proposta e faz valer
  a decisão mesmo perante reabertura do PR. A mesma identidade não volta a gerar
  um PR.
- **Cancelamento.** Fechar o issue canónico antes do merge. A admissão e a
  aplicação consultam eventos nativos, inclusive quando o issue foi reaberto.
  O fecho posterior à aplicação conserva a prova histórica.
- **Supersession.** Uma proposta já baseada numa revisão anterior perde
  elegibilidade no próximo check. A reconciliação só encerra uma proposta com
  PR aberto após o sucessor no mesmo âmbito passar POST. O executor regista a
  supersession no issue. O reconciliador de CI fecha o PR obsoleto no seu ciclo
  seguinte, após voltar a verificar o âmbito e a revisão administrativa.
  Pedidos sem PR ou decisão podem ser encerrados quando um descendente foi
  validado na mesma branch. O reconciliador reconhece relatórios iniciais FAIL
  para este fim e conserva a exigência de PASS na admissão e na execução.
  Históricos e recibos continuam consultáveis nos issues originais.
- **Reativação.** O administrador usa `Request Deployment`, com projeto, ambiente,
  SHA completo e `reactivate` para a versão do manifesto desativado. A identidade
  é vinculada ao commit que o desativou e segue o mesmo PR protegido.
- **Rollback.** O administrador seleciona explicitamente um SHA ainda contido na
  branch registada. Trata-se de um novo pedido com a revisão administrativa
  atual. Uma identidade rejeitada ou cancelada exige mudança legítima do SHA ou
  da revisão administrativa anterior. A recuperação técnica mantém o seu
  procedimento de snapshot, validação e observação de estado.

A prova inicial é reutilizada apenas para o mesmo manifesto e os mesmos objetos
Git dos validadores, políticas, contratos, runtime e scanner fixado. O manager
confirma novamente a origem e a relação do SHA com a branch. A prova de CI de
PR data-only é obtida a partir da main revista e do HEAD exato. Quando o evento
nativo é suprimido, a reconciliação procura primeiro um run existente e faz
`workflow_dispatch` apenas se não houver run. O sucesso inicial e o CI de
proposta não substituem parsing nativo, autorizações vigentes, drift, verificação
no worker, análise DEV/PRD ou recibo POST.

A interface PostgreSQL documentada com o #263 está em
[Integração PostgreSQL](POSTGRES-MANAGER-INTERFACE.md).

## Origens privadas com GitHub App

No registo administrativo do consumidor, `source_app` fixa `app_id` e
`installation_id`. `source_key_secret` aponta para a chave da App nos Actions
do manager. A App tem apenas leitura de conteúdo, nos repositórios autorizados.
Cada checkout recebe um token de instalação limitado ao repositório indicado.

No runner, entregar o PEM da App em `source-apps/<app_id>.pem`, com modo `0600`
no estado do ambiente. Esse diretório fica fora de `secrets`, que é montado no
Airflow. O GitOps verifica a origem, o SHA e o bundle antes de disponibilizar o
commit aprovado num espelho Git montado para leitura. O GitDagBundle lê esse
espelho e mantém as revisões aprovadas para recuperação. Cada worker vê só os
espelhos dos projetos do seu grupo. A chave da App fica na administração central.

Para a App partilhada `6251864` em PRD, o proprietário pode executar **Install
production source reader** na `main` revista através de Actions. O workflow
usa o secret existente `AIRFLOW_CONSUMER_READER_PRIVATE_KEY`. Verifica que a App
e a instalação têm permissões de leitura de conteúdo e metadados, que a
instalação usa repositórios selecionados e que um token limitado ao Knowledge Base
consegue ler a revisão selecionada.
O resultado `INSTALLED_VERIFIED` ou `ALREADY_VERIFIED` confirma a presença da
identidade no estado privado do runner de produção. Consultar o relatório GitOps
do consumidor para confirmar o estado do rollout. Para trocar ou revogar a
chave, seguir a operação de custódia da App.

## Serviços privados por consumidor

Para um serviço privado de um único consumidor, registe o alias TCP e porta em
`environment_overrides.<dev|prd>.network_destinations`. Em `private_endpoints`,
associe ao projeto o nome do container, o ID imutável da imagem e a rede
`<compose-project>_<project>-private-<alias>`. O operador disponibiliza esta
rede bridge interna e liga apenas o serviço com o alias registado. O GitOps
liga o worker dedicado à mesma rede quando o acesso estiver aprovado.

A topologia entra no hash do contrato de acesso. Antes de admitir o worker,
o manager confirma a imagem, o alias, a ausência de portas publicadas e que
a rede contém apenas esse worker e o serviço aprovado. O proxy HTTPS continua
na sua própria rede. Os mapeamentos são independentes em DEV e PRD.

Uma Connection PostgreSQL pode usar o mesmo endpoint privado através do seu
host e porta efetivos. Declare o binding em `private_endpoints` para esse
projeto e ambiente. A topologia passa a integrar o hash da Connection e exige a
aprovação nativa desse hash. O worker verifica a bridge e permite TCP apenas
para o IP do serviço nessa rede. As Connections sem binding privado continuam
a usar os destinos registados nas redes já partilhadas.

Se uma rota falhar durante a reconciliação DEV, o Manager pode admitir as
rotas aprovadas em bridges privadas que consiga verificar separadamente. A
ACL mantém a política de rejeição por omissão e os restantes recursos de
rede ficam pendentes até à próxima verificação.

## Medição dos automatismos

O inventário Actions em UTC de 15-12-2026, 10:38–11:38, é a referência anterior
à integração do #320. Os tempos usam o início do run, não o tempo por job.

| Workflow | Runs | Sucessos | Skips | Cancelamentos | Falhas | Fila mediana (s) | Duração mediana (s) |
| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| Issue organization | 35 | 8 | 4 | 22 | 1 | 0 | 4 |
| Resource request automation | 13 | 1 | 12 | 0 | 0 | 0 | 1 |
| Request Deployment | 9 | 0 | 9 | 0 | 0 | 0 | 1 |
| Reconcile deployments | 4 | 0 | 3 | 0 | 1 | 0 | 4,5 |
| Reconcile resources | 4 | 1 | 3 | 0 | 0 | 0 | 1,5 |
| Validate management release | 5 | 2 | 0 | 1 | 2 | 0 | 52 |

A conclusão por run distingue disparos, skips e falhas. A comparação por job
usa os endpoints de jobs e passos para contar validações iniciadas, incluindo
runs que acabam cancelados, e as provas reutilizadas no summary. A alteração
retira o trigger de comentário do organizador. Na janela anterior, esse evento
originou nove runs do organizador. Na janela posterior de 15-12-2026,
12:39–13:39 UTC, o número total de runs do organizador caiu de 35 para 12 e os
disparos por comentário de 9 para 0. No conjunto dos workflows, houve 70 e 46
runs, respetivamente. A carga variou entre janelas. Os eventos nativos de issues,
PR e CI, os `dispatches` explícitos e a agenda mantêm a projeção. As janelas
podem ser repetidas com o coletor `Platform Maintenance`.

A validação de engenharia corre ao abrir ou atualizar o PR. O evento `push`
fica reservado à `main`, cuja validação autoriza a reconciliação do commit
integrado. No #325, o `push` da branch e o evento `pull_request` iniciaram o
mesmo workflow para o mesmo HEAD. O cancelamento da primeira execução bloqueou
o merge apesar do check de PR aprovado. Os PRs gerados conservam a recuperação
via `workflow_dispatch` se o evento nativo faltar, com verificação do HEAD exato.

## Rollout pendente

Um run pode validar a versão efetiva e ainda ter outros projetos à espera de
rollout. O resultado e o resumo mostram os `deferred_projects` também quando a
versão efetiva fica `UNCHANGED`. Uma incidência de deployment existente mantém
esse estado enquanto houver projetos diferidos. O issue canónico mostra a espera
por autorização ou por credencial, ou a falha no gate aplicável.

Quando `PRE-01` falha depois de confirmar a promoção, o relatório indica em que
parte da preparação da fonte falhou. Os códigos distinguem identidade de leitura,
cache, remoto, fetch, associação à branch e snapshot Git. A operação conserva os
locks, as verificações de identidade e os snapshots. Erros do cliente Git e valores
de configuração ficam fora dos comentários operacionais.
