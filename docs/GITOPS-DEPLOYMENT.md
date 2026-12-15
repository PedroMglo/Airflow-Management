# Deployment declarativo

`projects/<project_id>.json` é a fonte administrativa permanente com os oito
campos do schema v1. O commit do consumidor deve pertencer à branch registada.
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

Para integrar outro projeto: preencher o template, publicar os contratos, propor
o manifesto e registar administrativamente a identidade read-only de origem e o
perfil de execução. Novos providers/runtimes precisam de suporte e auditoria
explícitos. O grupo atual exige uma imagem de dependências compatível; não
instalar packages nas tasks para contornar incompatibilidades. Segredos em falta
mantêm o pedido pendente.

Em 13-12-2026 o proprietário autorizou os commits locais desta missão sem
assinatura e delegou a integração dos PRs necessários até à conclusão do goal.
Usa-se uma opção por commit, preservando hooks e configuração global. A main
mantém a proteção de assinaturas. A publicação pela GitHub App conserva a árvore
exata que passou o CI e cria um commit verificado, integrado por PR com os checks
obrigatórios; não se altera a configuração global de assinaturas.
Esta delegação não amplia exceções de segurança nem o âmbito para dados reais.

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

### Preparação do protocolo de aprovação única (issue #320)

O renderer e parser suportam explicitamente a identidade reservada
`merge-only/v1`. O hash usa o prefixo de domínio
`platform-deployment/merge-only/v1\n` antes da revisão administrativa anterior
e do manifesto canónico. O formato histórico, incluindo o hash, permanece
inalterado. O parser só admite o novo formato com opt-in explícito; o corpo
integral, autor bot, manifesto e fingerprint continuam vinculados.

**Esta etapa não ativa o novo lifecycle.** A descoberta, admissão de CI e
verificação de promoção continuam a exigir o protocolo histórico. A próxima
etapa deve ligar o novo protocolo simultaneamente à criação de PR, aos checks
e à verificação de merge protegido; preservar os pedidos históricos sem
reescrever corpos ou reaproveitar decisões. Antes da ativação, definir a
rejeição/cancelamento persistente da mesma identidade, a seleção de pedidos
legados pendentes, a recuperação de falhas de publicação e a reativação
explícita. O opt-in no parser não confere autorização nem substitui recibos.
