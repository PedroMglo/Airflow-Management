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

O recibo corrente passa por `RESUMING` antes de restaurar as pausas.
Interrupção neste ponto exige verificar a imagem, as versões observadas,
as autorizações, os runs e o campo `paused_intent` antes de concluir a retoma
administrativa. Não reativar DAGs desativados nem remover o recibo para forçar
nova tentativa. Falhas de notificação pós-commit não revertem os serviços.
A verificação de `UNCHANGED` compara as versões reportadas pela API paginada.
Não substitui inspeção do worker ou verificação de drift de rede e de secrets.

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
