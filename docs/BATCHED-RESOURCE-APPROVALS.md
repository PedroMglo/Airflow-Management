# Aprovações agrupadas de recursos

Há uma issue por contrato imutável, mas **um PR pendente por projeto** em
`resource-authorization/<project_id>/pending`. Tipos diferentes podem coexistir
no mesmo PR. O manifesto de deployment e os contratos não mudam.

O PR apresenta a lista de issues, decisão e hash, seguida dos contratos,
proveniência, DAGs, artefactos resolvidos, diferenças e riscos. Basta rever o
conjunto e fazer um merge. Não usar `Closes` nas referências: cada issue só fecha
quando o recurso foi provisionado e verificado; uma falha mantém-na pendente.
Aprovar recursos não promove código nem altera o commit de deployment.

A descoberta compara as issues com os contratos imutáveis no manifesto desejado
na main protegida e na ponta da branch autorizada. O manifesto desejado tem
prioridade por identidade quando a ponta já mudou e o seu hash ainda aguarda
uma decisão. A ponta continua elegível para contratos adicionais ou para um novo
hash após a decisão sobre o hash desejado. O manifesto só é elegível quando a
revisão desejada continua na história da branch registada. Uma decisão explícita
sobre outro hash elegível ou uma revogação conserva o seu próprio registo.
Fechar uma issue manualmente
não aprova nem rejeita o contrato permanente; a proposta continua elegível e a
issue é reaberta quando o novo PR estiver publicado. Pedidos aprovados ou
rejeitados na main não são novamente propostos, mesmo que aguardem credenciais
ou provisionamento. Pedidos ausentes das duas revisões preservam o histórico e ficam fora das aprovações automáticas.
As duas localizações de Connections são reconhecidas sem duplicar o hash.

Novos pedidos entram no mesmo PR na reconciliação seguinte. Uma mudança do
conteúdo gera um novo commit verificado pela App, sem force push, e novos checks.
Reviews obsoletos são invalidados pela proteção nativa da main. Rever sempre o
HEAD atual; o merge deve ser feito sobre o SHA revisto. Não há merge automático.
Para rejeitar um pedido do conjunto, usar `/reject HASH` na respetiva issue:
a automação muda a decisão desse registo para `reject`. O merge aplica ambas as
decisões explícitas. Uma descoberta periódica não converte uma rejeição pendente
em aprovação. Uma aprovação anteriormente rejeitada exige revisão administrativa,
sem reaprovação automática. Exceções de segurança continuam exclusivas do manager.

O CI curto valida todos os registos, JSON Schema, âmbito, origem e hash sem
importar DAGs nem executar código consumidor. Um PR só pode conter um projeto,
ficheiros JSON de autorização e proveniência válida; código misturado não usa
esta via. A manutenção automática atualiza a branch face à main, sem intervenção
manual. Checks obsoletos da mesma branch são coalescidos pelo GitHub Actions.
Pushes das branches automáticas não repetem o CI; o bot solicita a validação
curta por workflow_dispatch. A fila de mutações continua serializada.

PRs individuais existentes só são encerrados como substituídos após os mesmos
registos e decisões estarem no novo PR. As issues e respetivos IDs mantêm-se.
O PR agrupado aparece em Operations, por consumidor; as issues conservam a
categoria específica. A integração seguinte reutiliza a branch se o ciclo
anterior foi integrado, sem apagar branches ou histórico. Alterações concorrentes,
branches inesperadas ou código extra fazem abortar a mutação com erro.

Limites defensivos: até 200 registos, 32 KiB por registo e 60 KB para o texto
revisto no PR. A tabela contém sempre todos os pedidos. Quando os detalhes completos não
cabem, o PR indica a consulta do contrato na respetiva issue; os registos no diff
preservam sempre a proveniência e hash imutáveis. Não se divide uma decisão
silenciosamente. Um lote que exceda estes limites é recusado explicitamente.


## Estado no GitHub Projects

`Awaiting approval` corresponde a pedidos sem decisão administrativa. Pedidos
com aprovação registada em main e issue ainda aberta aparecem `Awaiting provisioning`
ou o estado nativo do reconciliador (credenciais, rollout, falha, etc.). Uma versão
histórica sem decisão aparece `Historical review`; um issue mais recente não
prova que o anterior deixou de ser efetivo. Só o reconciliador, depois de verificar
o hash efetivo substituto, encerra pedidos anteriores da mesma identidade e âmbito
como `Superseded`, sem revogar/apagar recursos ou alterar autorizações. Para pedidos
que nunca tiveram decisão em Git, a descoberta periódica pode encerrar antecipadamente
um hash ausente tanto da branch atual como do manifesto desejado, com substituto
comprovado e sem PR de autorização aberto no mesmo âmbito. Qualquer falha de prova
preserva o pedido aberto. Uma rejeição ou revogação permanece visível enquanto requer remediação; PR fechado sem merge aparece `Cancelled` e um
pedido fechado sem verificação nunca aparece `Done`. As milestones de engenharia
não incluem operações; os cartões em Projects incompatíveis são arquivados, não
eliminados. As vistas Provisioning, Action Required, Deployments e History separam
intervenção humana, entrega e histórico.
O PR aberto do lote continua `Awaiting approval` até à decisão sobre o conjunto.
Esta leitura do registo em Git é apenas apresentação; a autorização e o estado
efetivo continuam a ser verificados integralmente pelo reconciliador existente.
