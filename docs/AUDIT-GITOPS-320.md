# Auditoria e recuperação GitOps — #320

Auditoria de 18-12-2026. Baseline inicial `8d7494e6e151462fb81e4df79642d5eea1acf982`,
revalidada em `b69df27641bfdccd4e10fef9a92fc977b46f6650` após integração concorrente
do #574. Esse PR altera apenas a validação do diretório da identidade de origem
PRD e os seus testes; foi preservado integralmente. #430/#103 e as propostas
operacionais existentes conservam os seus âmbitos. Nenhum outro repositório foi
alterado e não houve concessão, aprovação humana automática, merge ou bypass.

## Inventário observado

Inventário REST paginado: 335 issues e 239 PRs, incluindo encerrados. Foram lidos
os comentários e as dependências nativas dos 259 pedidos operacionais, sem falhas
de leitura ou marcadores inválidos. Os números são desta consulta, não uma promessa
de ausência de alterações concorrentes. O export conserva identidade por
consumidor, ambiente, tipo, recurso e hash; não contém credenciais ou dados de negócio.

| Projeção de recursos na baseline | Quantidade | Tratamento |
|---|---:|---|
| Aprovado, ainda aberto/sem recibo de fecho | 140 | Conservar autorização; não pedir nova aprovação nem fechar por merge |
| Done | 58 | Conservar o histórico e revalidar uso/validade nos executores |
| Superseded | 9 | Conservar pedido, decisão e referência ao sucessor |
| Closed without verification | 1 | Não converter em sucesso; inspeção de evidência |

Esta tabela é projeção dos registos e estados nativos, não prova de um grant
ativo no worker. O provisionador existente continua a verificar proveniência,
Git, ambiente, revogação/expiração, recurso efetivo e recibo. O inventário inclui
pedidos históricos aprovados que não podem ser retomados cegamente sobre um
consumidor diferente ou uma revisão substituída.

PDKP tem 108 pedidos: 75 DEV e 33 PRD. #225 tem exatamente 100 filhos diretos.
O organizador tenta anexar mais um e recebe HTTP 422. A implementação anterior
também removia milestones de Operations e projetava bloqueio/ação/responsável
num campo único. A nova hierarquia conserva #225 e migra folhas antes de anexar
ambientes, com segmentos estáveis de 80 números e readback de cada relação.

## Incidentes e ambientes reais

Na amostra dos últimos 100 runs, de 17-12 13:52 a 18-12 11:39 UTC, observaram-se
13 falhas e sete startup failures do organizador, oito falhas do workflow de
reconciliação de recursos e três de CI. A amostra inclui skips e cancelamentos;
não equivale a 100 execuções úteis nem mede custo ou CPU.

- [Organizador 50260069146](https://github.com/PedroMglo/Airflow-Management/actions/runs/50260069146):
  HTTP 422 ao anexar sub-issue, consistente com a saturação nativa de #225.
- [Reconciliação 50261338127](https://github.com/PedroMglo/Airflow-Management/actions/runs/50261338127):
  DEV passou. Em PRD, o passo de reconciliação passou e o passo de health/SMTP
  falhou em `native_send`. Não atribuir essa falha ao provisionamento.
- #503 permanece aberto com health PRD indisponível e recibo de deployment ausente
  na observação publicada. #410/#412 preservam a falha de deployment e a ausência
  de prova de recuperação do estado desejado. Não foram encerrados nesta auditoria.
- [Manutenção PRD 50299882767](https://github.com/PedroMglo/Airflow-Management/actions/runs/50299882767):
  diagnóstico em leitura executado na nova baseline; controlos de manutenção
  falharam. O workflow antigo conserva os detalhes no Job Summary; não se presume
  qual controlo passou nem se declara recuperação integral.
- [Manutenção DEV 50299879567](https://github.com/PedroMglo/Airflow-Management/actions/runs/50299879567):
  diagnóstico em leitura concluído com sucesso após espera pelo runner. Não
  constitui prova da migração ou dos novos campos de Projects.
- [Manutenção do repositório 50299886498](https://github.com/PedroMglo/Airflow-Management/actions/runs/50299886498):
  terminou com sucesso. Um job bem-sucedido não transforma controlos inacessíveis
  em prova de conformidade.

Os três diagnósticos usaram o workflow existente, `report_incident=false`, sem
SMTP, reconciliação, instalação de identidades ou alterações nos serviços. Não
foram copiados secrets do host nem usadas credenciais do proprietário fora da
ligação autorizada.

## Pacotes e dependências

| Issue | Prioridade | Pacote | Bloqueadores nativos |
|---|---|---|---|
| #566 | P0 | Hierarquia e isolamento | Início independente |
| #567 | P1 | Campos separados e My Actions | #566 |
| #568 | P1 | Lineage, dependências e interface reutilizável | #566, #567 |
| #569 | P0 | Recuperação de snapshots/API/PRs | Início independente |
| #570 | P0 | Aprovações e independência | Início independente; coordenação #73 |
| #571 | P1 | Reconciliação integral e histórica | #566, #567, #568, #569, #570 |
| #572 | P1 | Incidentes e prova de recuperação | #569, #570 |
| #573 | P2 | Eficiência e convergência | #569, #571; coordenação #78 |

Foram criadas relações nativas sob #320, na milestone Platform v2 existente.
A política incorpora esses grupos para que o organizador os conserve. #73, #78
e #263 são referências de coordenação e não novos bloqueios de pedidos dos
consumidores. Os issues continuam abertos até haver prova operacional suficiente.

## Alterações e ensaios

- Hierarquia com margem e limite de profundidade; parent manual protegido;
  falhas isoladas; milestones preservadas. Fixture migra 201 pedidos de um root
  com 100 filhos, preserva estado e conteúdo e repete sem mutações. Outro ensaio
  verifica 19 999 números, fanout máximo 80, identidade e profundidade.
- Operational state, Administrative decision, Action owner, Blocker cause,
  Required action e Owner intervention separados. My Actions só inclui decisões
  administrativas elegíveis; o issue não duplica a ação do PR.
- Índice de lineage com adjacência nos dois sentidos e comentários de links
  idempotentes. Recibos novos incluem âmbito, revisão administrativa e workflow.
  Testes recusam receipt de outro ambiente ou autor e preservam histórico.
- Snapshots desatualizados retomam pelos workflows nativos após CI da nova main;
  nenhuma mudança de checkout durante mutações. Pré-condições e operações
  verificadas permanecem; decisões não são inferidas de indisponibilidade da API.
- Falhas de um consumidor/PR deixam resultado NOT_VERIFIED e permitem continuar
  os independentes. Leituras têm backoff limitado; mutações ambíguas não são
  repetidas. APPLYING/RESUMING e os locks existentes permanecem.
- Entrega SMTP tem checkpoint privado: sucesso confirmado não reenvia após falha
  da API. Pré-requisitos ausentes podem recuperar; confirmação ambígua exige
  inspeção nativa antes de novo envio. SMTP não permite prometer exactly-once.
- Campos de um cartão são agrupados numa mutação GraphQL nativa. Na fixture,
  duas alterações usam uma chamada e a repetição usa zero. Campos/vistas já
  equivalentes não repetem consultas de detalhes. Eventos delimitam o âmbito;
  fallback integral e checks obrigatórios são conservados. A redução em produção
  e a latência após integração continuam NOT_VERIFIED.

Foram reutilizados os testes de autorização, governação, snapshots, rollout,
revogação, expiração e providers. A suite local, Ruff 0.17.7 e diff-check são
executados sobre a baseline concorrente mais as alterações propostas: 387 testes
passaram sem skips, incluindo os ensaios com Gitleaks 8.30.1 fixado. O scanner da
proposta não encontrou secrets. Estes ensaios não substituem prova de produção.
O PR e #320 conservam os resultados finais do HEAD.

## Limites e ativação

A ligação atual recebeu 403 nos Projects privados e nos detalhes de branch
protection. GH-13, independência administrativa real e testes negativos com
identidade delegada continuam NOT_VERIFIED. Não se alteraram proteções ou
identidades para obter um PASS. A publicação pela ligação autorizada conserva
a identidade dessa ligação e não serve de revisão administrativa independente.

Após revisão e integração nativas, executar o organizador atualizado, verificar
#225, Projects/My Actions e uma segunda reconciliação sem mutações. Verificar os
recursos e os recibos nos runners autorizados antes de fechar pedidos ou incidentes.
Não aplicar uma migração definitiva enquanto a versão anterior ainda tenta repô-la.
Se uma mutação de apresentação falhar, retomar o âmbito; não apagar os grupos ou
recriar pedidos. Um rollback de código não deve repor a hierarquia saturada.

O PostgreSQL Manager pode reutilizar identidade, URL, hash, decisão e evidência
de origem, com credenciais próprias e recibos verificados pela sua autoridade.
Esta evolução não o modifica, não faz cutover e não concede SQL a partir de uma
aprovação de Connection. A adoção e a prova física continuam no #263.
