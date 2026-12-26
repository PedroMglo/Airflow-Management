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

## Consumidores sintéticos independentes

`PedroMglo/de-conformance-tabular` contém uma fonte determinística, pipeline dlt
incremental/merge e modelos/testes dbt. `PedroMglo/de-conformance-files` usa seed
CSV e dbt, sem ativar dlt. São repositórios privados distintos, com o mesmo SHA
portável em `air-dev` e `main`; grants e credenciais nunca são promovidos entre
ambientes. Continuam pausados e opt-in por defeito, sem dados ou consumidores reais.

Cada projeto tem um worker Celery/queue próprios, imagem por digest, Secrets
Backend e volumes próprios. DEV pede menos capacidade que PRD. A configuração é
administrativa; o contrato do consumidor não escolhe mounts ou credenciais do host.
Os limites são do grupo de confiança, não uma sandbox para autores não confiáveis.
O procedimento `infrastructure/postgres/provision_project.py` cria apenas bases
novas registadas e roles limitadas, por ambiente, mantendo o servidor existente.
Usa o mecanismo TLS/CA existente e recarrega o HBA com regras específicas para
cada par de base e role. Cada role de um projeto com várias bases fica restrita
a uma única base. O provisionador concede CONNECT e o projeto aplica as suas
migrações e grants revistos antes da ativação. No caso tabular de uma única base,
dlt escreve raw e raw_staging e dbt lê raw e gere as camadas seguintes. Nomes de
volumes e roles são autorizados no manager, fora dos contratos de Connections.
Recursos não são eliminados automaticamente.

Uma imagem auditada pode reconhecer vários locks consumidores explicitamente
registados, correspondentes aos ambientes que contém. Isto permite consumidores
apenas dbt sem os obrigar a declarar dependências dlt. O hash do lock de cada
consumidor continua vinculado ao seu contrato de runtime e à aprovação imutável.

Para uma nova exceção `DEPS-SECURITY` em DEV ou PRD, o catálogo da imagem regista
`dependency_audit_reports` como mapa do SHA-256 do lock para o SHA-256 do relatório
original. `validation` aponta para `docs/evidence/DEPENDENCY-AUDIT-*.json`. A
evidência revista identifica `image` e uma entrada em `reports` com
`report_sha256`, `dependencies_sha256` e `findings` iguais aos findings do catálogo.
O relatório original fica sob custódia privada.

O fingerprint de `security_exception` v1 inclui a imagem, o lock e os digests
do relatório e da evidência. Cada ambiente requer a sua decisão administrativa
no PR de autorização. A expiração e os DAGs declarados continuam a limitar a
execução. A decisão anterior de dependências em PRD mantém o seu fingerprint
histórico e os controlos de imagem e do control plane continuam independentes.

## Candidato de dependências sem orjson

A imagem candidata herda os ambientes já instalados e auditados. O wheel dlt tem
apenas metadata de empacotamento alterada, com versão local explícita; todos os
621 ficheiros de biblioteca coincidem com o wheel oficial. O backend é o simplejson
oficial. A reprodução usa `repack_dlt_simplejson.py`, o tooling hash-locked e
`clean-runtime.Dockerfile`, sem instalação durante parsing ou tasks.

A evidência `CLEAN-RUNTIME-DEPENDENCIES.json` contém hashes dos três relatórios
pip-audit já executados, com zero vulnerabilidades Python e sem advisory ignorada.
Não atesta auditoria do sistema operativo nem validação funcional em PRD. O
candidato permanece bloqueado para produção até à promoção administrativa própria;
a exceção antiga de conformidade mantém integralmente o âmbito e a validade.

## Gate PRE e rapidez operacional

Os workers e recursos aprovados são preparados antes de publicar DAGs novos. As
queues novas ainda não têm DagRuns publicados; a admissão explícita continua
falsa. Grupos incompatíveis são previamente drenados. O manager comprova imagem,
locks, limites, backend, rede e volumes pelos provisioners nativos antes do PRE-11.
Uma falha restaura a configuração anterior e mantém recursos novos bloqueados.

As validações de parsing, secrets, unidade e dbt são reutilizadas por projeto,
SHA, imagem e inputs dos validadores/políticas. A autorização, validade e
existência dos recursos são sempre reavaliadas. Alterar A não invalida a evidência
imutável de B. O perfil DEV valida configuração dlt e compatibilidade; a promoção
PRD continua a exigir prova real de incrementalidade e integração, sem aceitar
uma configuração como prova de execução. Os IDs PRE/POST permanecem iguais.

A execução administrativa local na main protegida usa identificador `local-SHA`
e os mesmos locks/gates. Não se apresenta como um run GitHub Actions. Este caminho
permite aplicar diretamente sem aguardar a fila administrativa do runner.

O namespace dos jobs OpenLineage é fixo por instância (`data-platform-development`
ou `data-platform-production`), igual no scheduler, processor e respetivos workers,
incluindo quando o catálogo DEV contém a referência legada de conformidade.
O histórico `data-platform-conformance` é preservado. Identidades físicas dos
mesmos datasets PostgreSQL continuam canónicas; não são renomeadas por este passo.

A pós-verificação não repete o provisionamento que acabou de passar no staging:
lê o estado efetivo e a identidade do worker. Só reaprovisiona se o worker ou a
concessão tiverem mudado. Remover um manifesto ativo é rejeitado; desativação
exige manifesto permanente com `enabled: false` e drain. Workers retirados são
parados apenas após verificar dependências; os volumes e recursos permanecem.
Para retomar a mesma revisão, um administrador pode usar Request Deployment
com `reactivate` e indicar projeto, ambiente e SHA completo do manifesto
desativado. O pedido exige nova aprovação de deployment vinculada ao merge
que desativou o consumidor. O workflow agendado continua a ignorá-lo.

O runner mantém `PrivateTmp`. Perfis de parsing dbt, sem credenciais, são criados
em `validation-inputs` do estado do ambiente, fora do `/tmp` privado do serviço,
para que o daemon Docker veja o mesmo ficheiro. A validação continua sem rede,
secrets ou escrita no bundle. Não é necessário alterar a unidade systemd.
O resultado do deployment inclui explicitamente consumidores pendentes retidos.

## Pendências administrativas limitadas

Deployment e reconciliação de recursos usam a fila nativa `single` por ambiente
e operação. Há uma execução ativa e, no máximo, uma sucessora pendente de cada
tipo. Uma nova pendência substitui apenas a anterior; `cancel-in-progress` fica
falso. Os jobs leem novamente a main protegida e validam a sua revisão/CI antes
de alterar recursos. Manter dezenas de crons antigos não preserva uma promoção
intermédia: os manifestos e os merges Git conservam esse histórico.

As duas operações têm grupos nativos distintos para que um cron de recursos não
substitua o deployment pendente. O lock `deploy.lock` do estado de DEV ou PRD
continua a serializar as mutações entre workflows e execução administrativa local.
Nunca cancelar uma transação iniciada para reduzir uma fila; após indisponibilidade
do runner, rever jobs efetivos e preservar os que já começaram. Autorizações,
recibos e versões dos bundles não são removidos por esta política.

O backend montado no API server contém apenas descritores Git e Variables de
runtime sem credenciais. O fallback da Execution API pode devolver metadados
públicos das Connections, mas não passwords dos workers de outros projetos.
As credenciais de dados mantêm-se nos backends dos respetivos grupos. O SMTP fica
no ambiente dos processos de controlo que enviam callbacks. Isto reduz exposição;
não transforma Airflow, RBAC ou Cluster Policies numa sandbox de autores de DAGs.

A imagem efetiva do worker vem do Runtime Contract imutável, do audit registry e
da autorização específica desse recurso. Um upgrade aprovado não exige uma
segunda edição manual da imagem no perfil: este limita confiança, queue e
capacidade. A herança real da imagem e dos locks continua a ser verificada.
Um worker registado ainda não criado é `AWAITING_ROLLOUT`; a ausência inicial não
é tratada como falha de um worker existente. Ambiguidade ou drift continuam a falhar.

Adicionar ou retirar uma identidade de bundle exige recarregar a configuração dos
processos de controlo. Na topologia de API única isto é feito após drain, sem
recriar workers cuja configuração permaneça igual. Mudar apenas o SHA de um
bundle já registado não reinicia API/scheduler: recarrega apenas o DAG processor,
com versões anteriores disponíveis nos workers para os runs iniciados.

CI ainda pendente ou um snapshot ultrapassado antes de alterações produz
`DEFERRED_CI`/`DEFERRED_REVISION`, mantendo os gates e a versão ativa. CI falhado ou
uma transação já iniciada continuam a falhar; não se disfarçam erros como sucesso.
A monitorização usa os workers efetivos do recibo e suporta a instância vazia
antes do primeiro consumidor. O canal SMTP aprovado é configurado separadamente
no estado privado de cada ambiente; nenhuma password é colocada no Git.

### Rotação DNS da origem Git

O primeiro clone real dos novos workers expôs a diferença entre o IP resolvido
na preparação e o IP devolvido no clone: a ACL correta para um único IP podia
bloquear o mesmo hostname GitHub aprovado. O controller usa agora os intervalos
IPv4 oficiais de Git SSH de `https://api.github.com/meta`, exclusivamente na
porta TCP 22, em sets interval do nftables. Recusa inventários vazios, excessivos,
privados ou demasiado abrangentes; IPv6 e restantes destinos continuam negados.
Não infere acesso de rede a partir de código ou conteúdo de issues.
Referência nativa: https://wiki.nftables.org/wiki-nftables/index.php/Concatenations.

A recriação do control plane pode alterar o IP interno da API. Depois do `up`
e health check, o rollout reconcilia novamente os endpoints aprovados nas ACLs
dos workers antes do readback final. Preserva hashes, estados e identidade dos
workers verificados; não aprova recursos nem repete ingestões ou testes dbt.

Marquez é o backend central partilhado: DEV e PRD ligam-se à sua rede interna
`airflow-management_lineage`, com saída dos workers limitada ao endpoint de
lineage. As redes de controlo, PostgreSQL, brokers, volumes e secrets continuam
separadas. Os namespaces de jobs distinguem o ambiente e os datasets distinguem
a base física. Não se pressupõe multi-tenancy/RBAC no Marquez. A rede PRD antiga
é preservada; não são eliminados recursos por esta alteração. Usar dois aliases
homónimos em interfaces distintas não garante que Jetty escute ambos os IPs.

### Evidência observada antes de promover

Os gates PRD de integração/qualidade/regressão leem os runs DEV pela API pública,
comparam o SHA e todas as versões do DagRun, os estados reais das tasks e a
identidade do worker. O runtime é comprovado pelas layers da imagem atual ou
pelos snapshots administrativos Docker preservados. Mudanças em validadores,
contratos, policies nativas ou locks invalidam evidência incompatível.

Os artefactos nativos `run_results.json`/`manifest.json` têm de corresponder,
com testes dbt executados e todos os resultados aprovados. Para dlt, o LoadInfo
nativo não pode ter jobs falhados/incompletos nem transições pendentes; é exigido
estado incremental com progresso e pelo menos duas versões de estado. Estas
leituras não repetem ingestões nem testes SQL. As assertions dbt e a validação
unitária DEV existente são reutilizadas como regressão, em vez de as duplicar.

O template de referência preserva artefactos por UUIDv5 de um run ID único no
projeto. O gate recusa ausência de artefactos, de runtime histórico comprovável
ou de evidência nativa; um documento enviado pelo consumidor não preenche gates.
Aprovações e controlos PRD continuam independentes e são reconciliados de novo.

Para DAGs com produtores separados, o binding administrativo do projeto em
`policies/project-bindings.json` pode declarar `promotion_artifact_tasks`. Este
mapa associa cada DAG efetivo a `tasks`, com os IDs das tarefas produtoras de
`dbt` ou `dlt`, e a `run_key`, com `uuid` para a forma canónica com hífen ou
`hex` para a forma hexadecimal sem hífen.
O mapa tem de cobrir todos os DAGs efetivos e todos os componentes aplicáveis,
e coincidir entre o recibo DEV e o candidato PRD. O gate usa a tarefa
bem-sucedida e a tentativa da API para ler o diretório
`UUIDv5(NAMESPACE_URL, dag_id + run_id)/task_id/try_number/{dbt,dlt}`
no volume do projeto, no formato declarado pelo binding. Um produtor dlt pode
declarar `state_subdir`, um único subdiretório no diretório de estado DEV do
projeto. O gate lê o checkpoint da pipeline indicada pelo `LoadInfo`.
Neste formato, uma tarefa em falta, mapeada ou sem artefactos da tentativa
observada bloqueia a qualificação.

Para um produtor dlt de snapshots completos, o binding administrativo UUID/hex
pode declarar `dlt_evidence: load`. O valor por defeito continua a ser
`incremental`; só são aceites estes dois valores e apenas quando `tasks` inclui
`dlt`. O modo `load` exige um `LoadInfo` nativo da tentativa bem-sucedida, com
identidade de pipeline, pacotes não vazios carregados e jobs completos sem
falhas. Não afirma progresso incremental. Mantêm-se o run e runtime comprovados
e a cobertura explícita de todos os DAGs efetivos. Um mapa que usa esta opção
tem de conservar pelo menos um produtor incremental, por exemplo o ingest
Recorder, e a promoção do projeto continua a exigir o seu checkpoint real e a
qualidade dbt. Declarar todos os produtores dlt como `load` é recusado.

O campo pertence a `policies/project-bindings.json`, protegido pela revisão
administrativa, e não ao `project.yml` do consumidor. A omissão não insere um
novo default no mapa registado nem altera a sua representação. O consumidor
deve conservar os caminhos UUID e IDs de tarefas documentados acima; uma
fixture standalone ou um recibo fornecido pelo consumidor não substitui os
runs DEV e artefactos nativos observados.

Para produtores mapeados, o binding pode selecionar `run_key: sha256-task-instance`
e indicar em `volume` uma montagem privada RW já autorizada para o DAG. O
observador confirma a montagem no worker DEV e usa cada índice e tentativa
bem-sucedidos da API para ler
`evidence/sha256(dag_id + NUL + run_id)/task_id/map-N/attempt-N/{dbt,dlt}`.
Cada instância produtora precisa da evidência dessa tentativa. Reuso dlt só é
aceite com `allow_reuse: true`, continua a exigir pelo menos um load novo por
DAG elegível e não prova progresso. Um produtor dlt com `checkpoint: true`
comprova progresso quando já tinha checkpoint, o valor observado mudou e a
versão de estado aumentou. O formato guarda a comparação, sem guardar valores
do cursor.

A ligação não altera os oito campos do manifesto.

Rollouts apenas de código reconciliam o projeto alterado; os restantes mantêm
os grants vigentes e a sua identidade efetiva é confirmada sem repetir testes
de Connections ou provisionamento. Uma mudança do control plane continua a
reconciliar todos os endpoints afetados. Configurações e profiles gerados são
publicados com rename atómico, evitando leituras parciais por tasks em curso.

### Atualização do controlo e catálogo vazio

O catálogo vazio não dispensa a manutenção do Airflow. DEV e PRD usam o mesmo
procedimento de build, preflight, snapshot, Compose, health e readback, incluindo
o worker nativo inativo quando não existem consumidores. Nenhum DAG é criado
para atualizar a plataforma. A ausência de consumidores não atesta a promoção
de um projeto nem a execução dos respetivos checks de dados.

O runtime do controlo contém apenas Airflow e os providers aprovados. Workers
apenas com dbt não instalam dlt. A elegibilidade das duas imagens oficiais está
registada em [OFFICIAL-RUNTIMES.json](evidence/OFFICIAL-RUNTIMES.json), vinculada
aos digests e inventários efetivamente auditados. O runtime dlt continua sujeito
às suas restrições próprias. Não se alteram os pacotes dlt para obter elegibilidade.

O código e as aprovações de uma transação ficam vinculados ao snapshot
administrativo validado. Se main avançar, compara-se o diff Git completo:
apenas adições de registos de aprovação válidos, regulares e limitados são
toleradas. Essas novas aprovações não são usadas pela transação em curso;
serão lidas pelo próximo workflow a partir da nova main. A leitura de grants e
da sua proveniência continua no SHA original. Não se reutilizam decisões de
uma versão diferente nem se concede um recurso a partir de um diff.

Qualquer alteração de código, manifestos, políticas, registos existentes,
remoção, rejeição/revogação ou histórico incompatível interrompe a reconciliação.
Uma transação já interrompida mantém o estado protegido e exige recuperação
verificada antes de novo rollout. Não converter um snapshot incompatível em
ausência de aprovação nem reabrir pedidos por esse motivo.

A verificação de pedidos de uma release retida usa o runtime do seu SHA efetivo,
sem o substituir pelo runtime de um candidato pendente. Repositório, branch e
ambiente continuam vinculados ao registo administrativo. Uma exceção antiga não
passa a autorizar a nova imagem: contrato, bindings, hash e validade são sempre
verificados para a release a que efetivamente pertencem.

### Quota GitHub e fallback periódico

A reconciliação periódica de recursos passa de cinco para quinze minutos.
Os eventos de CI da main e as decisões administrativas continuam a desencadear
reconciliação; o controlo local de expiração nas tasks não depende do cron.
O cron é um fallback best effort, não uma garantia de recuperação em quinze
minutos. Alterações externas de credenciais/rede podem aguardar esse fallback
ou o dispatch manual nativo. A mudança reduz disparos periódicos configurados;
não atesta uma medição de redução do número de chamadas.

O limite REST efetivamente esgotado está registado em
[GITHUB-AUTOMATION-RATE-LIMIT.json](evidence/GITHUB-AUTOMATION-RATE-LIMIT.json).
Um 403 com remaining=0 deve aguardar o reset indicado, sem repetir validações
bem-sucedidas nem substituir o token temporário por credenciais do proprietário.
A conclusão do CI dispatched de PRs de dados volta ao mesmo handler de admissão,
que relê a main protegida e valida origem, conteúdo e âmbito antes de autorizar
checks pendentes. Não aprova recursos, não faz merge e não executa código do PR.

O ensaio nativo observou CI dispatched concluído sem o evento seguinte esperado.
Por isso o CI de branches geradas despacha explicitamente o handler na main
protegida depois do check obrigatório ter sucesso. O job não faz checkout, só
possui `actions:write` e pede `ci_only=true`: não redescobre contratos nem inicia
outra ronda de propostas. O handler continua a validar o PR e só autoriza os
checks de dados correspondentes. A execução pull_request retomada não repete o
dispatch, evitando recursão. Ver as [exceções nativas para GITHUB_TOKEN](https://docs.github.com/en/actions/concepts/security/github_token#when-github_token-triggers-workflow-runs).

A continuação usa `!cancelled()` e exige `platform-required == success`:
as lanes opcionais ignoradas não impedem o job subsequente. O run real
`49329974594` confirmou que a condição implícita anterior ignorava a continuação,
apesar do check obrigatório ter passado. Ver a [semântica oficial das funções
de estado](https://docs.github.com/en/actions/reference/workflows-and-actions/expressions#status-check-functions).

O GitHub não aceita os checks dos jobs `workflow_dispatch` como checks obrigatórios
de PR. Quando a suite do PR não dispõe de um run aprovável, a admissão da main
reporta o resultado da validação real por Commit Status oficial no SHA exato.
Exige o workflow, origem, ator, branch, SHA, estado terminal e link oficiais;
revalida a proveniência administrativa, o PR e a main protegida antes de escrever.
Não reporta sucesso para runs falhados, cancelados, incompletos ou de outra origem,
nem substitui um run de PR existente. A branch testada não recebe `statuses:write`.
Este reporte não aprova recursos, faz merge, fecha pedidos ou dispensa deployment.
Ver as [regras oficiais de avaliação e reporte de checks](https://docs.github.com/en/pull-requests/how-tos/merge-and-close-pull-requests/troubleshooting-required-status-checks).

A inicialização Compose combinada preserva os comandos validados de cada grupo
após os defaults comuns. Isso mantém diretórios privados em `0700` e os diretórios
por ambiente, sem chown recursivo. O rollout DEV `49331660338` detetou drift antes
de publicar a nova versão e restaurou a configuração anterior, com DAGs pausados.
A correção foi [verificada em tmpfs isolado](evidence/PRIVATE-VOLUME-MULTI-WORKER.json);
a publicação real corrigida permanece por verificar nessa evidência.
