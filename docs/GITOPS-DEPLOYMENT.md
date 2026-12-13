# Deployment declarativo

## Pedido gerido pelo manager

O GitHub Actions do manager lê a origem por SSH sem credenciais de escrita.
A administração define no registo `policies/project-bindings.json` os campos
`repository_slug`, `source_key_secret` e `deployment_environments` do projeto,
além do perfil, runtime e limites já exigidos. Exemplo parcial de registo
sintético, sem conceder acesso a qualquer projeto.

```json
{
  "repository_slug": "equipa/exemplo",
  "source_key_secret": "EXEMPLO_SOURCE_READ_KEY",
  "deployment_environments": ["development"]
}
```

| Origem | Ambiente | Manifesto | Aplicação |
|---|---|---|---|
| air-dev | development | projects/dev/<id>.json | DEV após gates e integração |
| main | production | projects/prd/<id>.json | só proposta e validação de catálogo até existir instância PRD |
| airflow | conformance | projects/<id>.json | compatibilidade da referência sintética |

Sem ambientes registados não existe descoberta. Migrar os projetos legados
explicitamente antes de aderir. Não ativar o mesmo ID em dois ficheiros DEV.
A descoberta reutiliza o agendamento de resource-requests, aos minutos 9 e 39.
É possível antecipá-la em **Request Deployment**. Para rollback indicar
projeto, ambiente e SHA completo ainda alcançável na branch selecionada.
Não fornecer URL, nomes de secrets ou caminhos por input.

O job hosted lê apenas dados. Confere a origem e o SHA, objetos Git, ficheiros
obrigatórios, schema, requisitos, referências estáticas e scanner. O issue
identifica falhas por regra sem publicar o código. Oito campos permanecem
no JSON. O hash do pedido inclui a revisão administrativa anterior daquele
manifesto. Assim a sequência A/B/A exige nova aprovação de A. Uma repetição
do mesmo pedido reutiliza o issue. A edição do corpo ou um resultado diferente
exigem revisão. Um issue fechado impede nova proposta automática idêntica.

Um administrador registado e com permissão admin escreve
`/approve-deployment <hash>` ou `/reject-deployment <hash>` sem editar o
comentário. A última decisão válida prevalece. O manager cria o PR interno
com commit verificado da App e pede CI completa. Rever e integrar de acordo
com as proteções. Um PR encerrado não é reaberto automaticamente. Na aplicação
de DEV o manager exige o merge do PR da App, o issue correspondente e a
aprovação. A decisão de deployment não aprova Connections nem outros recursos.
Um rollback também passa pela revisão e pelos gates atuais.

## Aplicação e recuperação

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

Uma promoção verifica pela API pública que não existem DagRuns queued/running.
Havendo execuções, devolve DEFERRED_DRAIN e mantém os serviços. Só depois de drain
pausa os DAGs, revalida o estado e recria os cinco componentes Airflow. PostgreSQL,
Redis, Marquez e volumes existentes permanecem ativos. O worker verifica os
exports versionados do GitDagBundle; a API confirma o SHA realmente publicado.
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

Runtimes incompatíveis não são promovidos em simultâneo neste grupo Celery.
Durante drain, um worker que já contém envelopes de recursos conserva a
verificação dos recursos da sua execução efetiva, ligados às aprovações originais.
Não trocar ou retirar identidades/credenciais em utilização; mudanças de
capacidade, revogação e desativação devem respeitar o procedimento de manutenção.
Revogações e expiração continuam a bloquear novos acessos e tasks. Um manifest
não confere acesso, e estes controlos não são uma sandbox para autores arbitrários.

Consultar o [onboarding](../INTEGRATION.md). Enquanto o grupo Celery é
partilhado, uma imagem incompatível ou um recurso pendente pode adiar todo
o rollout. A política de assinatura e revisão mantém-se. Uma autorização
histórica de integração não constitui autorização para novos merges.

O manager guarda o recibo anterior em `previous/receipt.json` e escreve
`APPLYING` com as pausas originais antes de alterar o primeiro DAG. Uma falha
de aplicação sem runs ativos tenta restaurar serviços e configuração e deixa
`ROLLED_BACK_PAUSED`. Com runs ativos ou API inacessível preserva `APPLYING`
para recuperação assistida. O recibo passa por `RESUMING` antes de reabrir
apenas DAGs ainda presentes. Estes três estados impedem uma repetição automática
de substituir o snapshot. Comparar o recibo anterior e o candidato com a imagem,
os mounts e o inventário vivos antes de decidir qual pode retomar. Reconciliar
os recursos da versão escolhida e confirmar novamente a ausência de runs.
A recuperação desta janela exige intervenção administrativa.
Interrupção neste ponto exige verificar a imagem, as versões observadas,
as autorizações, os runs e o campo `paused_intent` antes de concluir a retoma
administrativa. Não reativar DAGs desativados nem remover o recibo para forçar
nova tentativa. Falhas de notificação pós-commit não revertem os serviços.
Para `UNCHANGED` o manager exige o inventário paginado do Airflow, sem erros de
importação, a imagem e saúde dos cinco serviços, o SHA-256 do airflow.cfg
montado em cada um e os registos de recursos atuais no boot e namespace do
worker. Divergência com o mesmo fingerprint interrompe a operação. O controlo
não volta a testar cada endpoint, secret ou regra de rede.

Os registos históricos sem prefixo em `policies/approvals/` mantêm o âmbito
conformance. Novos pedidos DEV e PRD usam os prefixos `dev/` e `prd/` no
registo, branch e marcador de PR. O hash técnico mantém-se. O âmbito tem
de coincidir no pedido, registo e manifesto. Uma migração de conformance
exige novos pedidos. Não copiar registos antigos. O executor ativo continua
limitado a DEV/conformance.

A concorrência privilegiada é definida ao nível dos jobs elegíveis, com a fila
nativa `queue: max`. Eventos de CI de branches que não são promovíveis não
substituem deployments pendentes; reconciliação e deployment partilham a mesma
fila e o lock local. Um job já em execução nunca é cancelado para promover outro.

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

## Matriz de publicação v1

A ordem e os requisitos estão em `validation/evidence.py`. A importação
publica um comentário do manager com duas tabelas e JSON compacto no issue,
além do Job Summary. O comentário não é uma autorização. O corpo imutável
do pedido e os oito campos do manifesto mantêm-se separados. Uma repetição
com as mesmas entradas e estados não repete o comentário apenas por mudar
o run. A revisão do manager, o artefacto, a política e o perfil entram na
identificação de evidência. Na importação, o runtime pode ainda ser desconhecido.

O manager agrega regras estruturais, Git, contratos e scanner antes da
aprovação. A decisão permite propor o manifesto. Para aplicar, recalcula
os requisitos com dados administrativos, validação isolada e estado atual.
O novo caminho DEV/PRD exige evidência positiva para todos os PRE antes de
pausar DAGs. Ver os subchecks em falta em validation.json e no Job Summary.
A ausência de testes unitários não aprova a versão. O comando unittest em
airflow/tests/unit exige pelo menos um teste executado. PRD requer ainda
integração, regressões, qualidade e verificação de continuidade adicional.
Só a ausência declarada de dlt ou dbt dispensa as linhas respetivas.
O catálogo v1 não permite substituir provas por WARNING ou APPROVED_EXCEPTION.

POST fica pendente até haver rollout. O código compara o GitDagBundle,
as versões observadas pela API, os erros de importação, o worker e as
imagens. Guarda a matriz no recibo de sucesso. Só após POST completo e
retoma é admissível fechar o issue. A referência legada conformance mantém
a verificação anterior e não obtém estes estados DEV/PRD.

Antes de montar o checkout do consumidor, o manager executa uma vez por
candidato o controlo interno `validate_bundle.py --preflight`, sem rede nem
credenciais. Confere o SHA-256 do índice na imagem, o carregamento de
GitDagBundle e os hooks SDK das Connections de todos os projetos ativos
com a versão e o pacote aprovados. Não abre ligações. Invoca os pontos de
entrada de política do Airflow com um DAG não registado e uma task de teste.
A verificação de PRE-07 exige ainda parsing isolado dos DAGs do projeto.
A cache exige correspondência de imagem, fingerprint, índice e projetos.
Os comentários de PRE/POST identificam a revisão e o hash dos inputs, agora
também calculado com o ID da imagem candidata.

Pedido e aplicação executam Gitleaks com o mesmo ficheiro de configuração
do manager, ignorando supressões declaradas no código do consumidor. Falhas
detetadas no controlo da imagem, scanner, parsing ou testes unitários
interrompem o candidato antes da pausa. Quando há um pedido v2 na aplicação,
o manager guarda a matriz de falha e envia o resultado sem diagnósticos
brutos para o resumo e o issue. Erros de infraestrutura como timeout ou
indisponibilidade da API ainda podem impedir o envio.

**Estado de implementação** — ainda faltam a auditoria da imagem final,
isolamento efetivo de recursos e ambientes, incrementalidade dlt, qualidade
PRD e continuidade na instalação. A publicação DEV/PRD permanece bloqueada.
Não editar um recibo para completar a matriz. Executar os ensaios numa
instância descartável e rever o código que observa cada garantia.

## Composição por release

O índice imutável alimenta `scripts/workload.py`. A configuração genérica
`compose.airflow.yaml` é combinada pelo Compose com `workloads.json` do
candidato durante a aplicação. O ficheiro ativo fica em `.local/generated/`
e é incluído por `compose.yaml`. Só instalar o resultado revisto. Em rollback
recuperar o ficheiro anterior quando existir e o snapshot de serviços da versão
anterior. Não arrancar o modelo base sozinho.

Registar a deploy key de leitura por ID. Para o worker DEV, o manager só
aceita destinos TLS individuais, ligados a credential_refs, e volumes de
estado ou artefactos do próprio projeto com nome, destino e modo permitidos.
Para coexistência usar destinos de certificados distintos. A CA pública comum
pode ser partilhada. O modelo não concede acesso. A aprovação do hash,
a verificação de ACL e a releitura dos recursos continuam necessárias. Um
pedido incompatível bloqueia o grupo. Não juntar conformance e DEV na mesma
instância durante a migração. A desativação retira mounts da próxima composição
sem remover volumes. O acesso entre autores no mesmo processo ou grupo
Celery requer confiança mútua.

O bootstrap administrativo de variáveis lê o catálogo. A imagem antiga conserva
os seus caminhos de venv. Rever e migrar os bindings com a próxima imagem
auditada, preparar os ficheiros privados e verificar o backend efetivo. Não
trocar apenas o caminho no consumidor. Os scripts de DDL e o perfil operacional
de conformidade continuam específicos da referência e não são pré-requisitos
de onboarding de um consumidor genérico.

### Recuperação de publicação no GitHub

O recibo operacional PASS conserva `publication_pending` até à publicação das
matrizes e ao pedido de organização. Se a comunicação falhar, uma reconciliação
com o mesmo plano autorizado e provas atuais do worker e dos DAGs retoma esta
etapa sem repetir o rollout. Verifica projeto, issue, ambiente, branch, SHA e
revisão administrativa da prova. Reutiliza o comentário pelo digest e não
volta a fechar um pedido já encerrado. Um novo plano exige nova verificação.
Em caso de substituição antes da entrega, comparar o recibo anterior com o
histórico do pedido. Nunca aplicar a prova antiga a outro SHA. O disparo da
organização pode repetir-se se a resposta se perder.
