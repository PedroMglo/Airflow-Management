# Revisão com Codex

Perfis e procedimentos recuperados do PR #103. Os ensaios atuais do
[issue #104](https://github.com/PedroMglo/Airflow-Management/issues/104#issuecomment-7709378467)
registam invocação, execução de hooks e o controlo negativo de escrita.

O principal seleciona apenas o perfil necessário, mediante autorização de
delegação. Por exemplo, pedir «Usa contract-compliance em leitura para
comparar a geração local e remota deste diff e indicar testes em falta».
Para um procedimento isolado, indicar a skill pelo nome, por exemplo
`$change-verification`. A tabela resume a seleção por tarefa e as evidências
a confrontar.

| Quando | Perfil do manager | Evidência a confrontar |
|---|---|---|
| Mudar contrato ou template | contract-compliance | test_standard e test_consumer_cli, exemplos, versões e conflitos |
| Diagnosticar PRE falhado | deployment-gitops | test_evidence, validation.json e recibo |
| Rever alterações sensíveis | security-governance | revisão independente, proveniência, grants, secret scan e bloqueios |
| Rever engenharia de dados | data-engineering | parsing, repetição incremental, qualidade e eventos observados |
| Investigar custo ou falha | performance-reliability | test_rollout, paginação, tempos comparáveis e recuperação |
| Preparar manutenção | maintenance-evolution | catálogo, runbooks, issues, compatibilidade e testes de restauro |

Os seis perfis pedem leitura. Nos ensaios locais do App Server, a política
reportada como `readOnly` permitiu criar um ficheiro descartável dentro da
fixture. O acesso a dados ou credenciais administrativos exige isolamento
efetivo verificado e, para revisão independente, outra identidade. Para alterar
um perfil, rever o TOML e correr test_manager_harness.py por
unittest discover. Para uma skill, manter metadados breves e referenciar o
validador canónico. As capacidades de revisão de PR e gestão de issues estão
consolidadas, assim como revisão de deployment e ciclo GitOps.

O harness do manager permanece separado. O scaffold local/remoto inclui apenas perfis de consumidor e cinco skills explicitamente selecionadas (dlt/dbt opcionais). Projetos existentes recebem a opção por atualização explícita, sem transformar os assets de IA em requisitos de deployment. A matriz de publicação continua calculada em Python, sem modelo ou agente.

## Clientes e hooks

No Codex CLI 0.177.4, `gpt-5.6-luna` em MultiAgent V1 selecionou os seis
perfis por nome, confirmados pelos eventos `SubagentStart`. A combinação
V2 ensaiada devolveu `PROFILE_UNAVAILABLE`. Para reproduzir numa fixture
efémera, selecionar este modelo, definir `agents.enabled=true`,
`features.multi_agent=true` e `features.multi_agent_v2=false` só para a execução
e pedir o perfil pelo nome. A disponibilidade no Cloud continua por verificar.
O CI funciona sem Codex. [Agentes](https://developers.openai.com/codex/subagents/) ·
[Skills](https://developers.openai.com/codex/skills/) ·
[Hooks](https://developers.openai.com/codex/hooks/) ·
[Permissões](https://learn.chatgpt.com/docs/permissions)

O hook SessionStart do manager é um **exemplo inativo**. O hook Stop de consumidor é distribuído apenas como exemplo inativo. Antes de ativar, verificar o PATH
e o conteúdo, combinar manualmente com o hooks.json local existente e aceitar
o trust apenas em projeto revisto. Verificar os eventos em /hooks no cliente
compatível. Preservar hooks personalizados, assinatura e configuração Git.
O exemplo SessionStart do manager consulta a branch e o estado de ficheiros
seguidos com limite de três segundos. Stop no consumidor executa
`airflow-manager validate` com limite de 15 segundos. Envia o diagnóstico para
stderr e devolve JSON ao Codex quando a validação passa. O update substitui o
exemplo antigo intacto. A cópia ativa continua a exigir revisão manual. No
cliente ensaiado, o `SessionStart` completou em 5 ms e o `Stop` em 129 ms.
Em dez execuções diretas,
medianas de 3,9 ms e 197,1 ms respetivamente, máximos de 4,8 e 253,8 ms.
Medições locais sem o custo do cliente. Diagnosticar timeout executando
o comando manualmente e verificando raiz e instalação. Não ativar
automaticamente. Não acrescentámos hooks Git ou de ferramentas redundantes.
O pre-commit existente continua a correr Gitleaks sobre o índice.
