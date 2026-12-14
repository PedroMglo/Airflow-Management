# Revisão com Codex

Perfis e procedimentos recuperados do PR #103. As medições e observações do
cliente 0.172.0 abaixo pertencem a esse trabalho anterior. Neste incremento,
os testes determinísticos verificam configuração e distribuição; não demonstram
invocação de agentes, revisão independente ou ativação de hooks no cliente atual.
O #104 permanece aberto até essa verificação.

O principal seleciona apenas o perfil necessário, mediante autorização de
delegação. Por exemplo, pedir «Usa contract-compliance em leitura para
comparar a geração local e remota deste diff e indicar testes em falta».
Para um procedimento isolado, indicar a skill pelo nome, por exemplo
`$change-verification`. A tabela descreve a seleção pretendida e os ensaios
determinísticos associados. Não representa chamadas reais a modelos.

| Quando | Perfil do manager | Evidência a confrontar |
|---|---|---|
| Mudar contrato ou template | contract-compliance | test_standard e test_consumer_cli, exemplos, versões e conflitos |
| Diagnosticar PRE falhado | deployment-gitops | test_evidence, validation.json e recibo |
| Rever alterações sensíveis | security-governance | revisão independente, proveniência, grants, secret scan e bloqueios |
| Rever engenharia de dados | data-engineering | parsing, repetição incremental, qualidade e eventos observados |
| Investigar custo ou falha | performance-reliability | test_rollout, paginação, tempos comparáveis e recuperação |
| Preparar manutenção | maintenance-evolution | catálogo, runbooks, issues, compatibilidade e testes de restauro |

Os seis perfis são read-only. Confirmar separação real de contas, credenciais,
rede e sandbox antes de delegar. Instruções e permissões declaradas não
substituem estes controlos. A revisão independente deve ser feita por outro
revisor. Para alterar um perfil, rever o TOML e correr test_manager_harness.py por
unittest discover. Para uma skill, manter metadados breves e referenciar o
validador canónico. As capacidades de revisão de PR e gestão de issues estão
consolidadas, assim como revisão de deployment e ciclo GitOps.

O harness do manager permanece separado. O scaffold local/remoto inclui apenas perfis de consumidor e cinco skills explicitamente selecionadas (dlt/dbt opcionais). Projetos existentes recebem a opção por atualização explícita, sem transformar os assets de IA em requisitos de deployment. A matriz de publicação continua calculada em Python, sem modelo ou agente.

## Clientes e hooks

Referências oficiais de [agentes](https://developers.openai.com/codex/subagents/),
[skills](https://developers.openai.com/codex/skills/) e
[hooks](https://developers.openai.com/codex/hooks/). No Codex CLI
0.172.0-alpha.2, skills/list reconheceu 15 skills do manager e 8 no consumidor
completo. hooks/list devolveu zero hooks ativos. Validámos o formato dos
perfis e a separação de ficheiros. A consulta config/read não enumerou os
perfis autónomos. A invocação efetiva e a disponibilidade dos perfis no
Cloud estão por confirmar. Se não estiverem disponíveis, executar os testes
e pedir revisão humana. O CI não exige Codex.

O hook SessionStart do manager é um **exemplo inativo**. O hook Stop de consumidor é distribuído apenas como exemplo inativo. Antes de ativar, verificar o PATH
e o conteúdo, combinar manualmente com o hooks.json local existente e aceitar
o trust apenas em projeto revisto. Verificar os eventos em /hooks no cliente
compatível. Preservar hooks personalizados, assinatura e configuração Git.
O exemplo SessionStart do manager consulta a branch e o estado de ficheiros
seguidos com limite de três segundos. Stop no consumidor executa
`airflow-manager validate` com limite de 15 segundos. Envia o diagnóstico para
stderr e devolve JSON ao Codex quando a validação passa. O update substitui o
exemplo antigo intacto. A cópia ativa continua a exigir revisão manual.
Em dez execuções diretas,
medianas de 3,9 ms e 197,1 ms respetivamente, máximos de 4,8 e 253,8 ms.
Medições locais sem o custo do cliente. Diagnosticar timeout executando
o comando manualmente e verificando raiz e instalação. Não ativar
automaticamente. Não acrescentámos hooks Git ou de ferramentas redundantes.
O pre-commit existente continua a correr Gitleaks sobre o índice.
