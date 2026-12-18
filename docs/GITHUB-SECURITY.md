# Segurança administrativa no GitHub

Os contratos são pedidos; só o merge protegido pelo administrador autoriza o
conteúdo imutável. A validação do manager compara hash, ambiente, origem, commit,
registo e administrador real do merge. Aprovar um run de CI não aprova recursos.

A organização dos dois Projects e a manutenção dos checks dos PRs correm em
runners alojados. GITHUB_TOKEN tem permissões de repositório limitadas ao job;
PROJECTS_TOKEN tem exclusivamente `project`. O ensaio real recebeu 403 ao tentar
uma escrita idempotente num issue com o token Projects. Não há fallback para o
keyring do proprietário. O token permanece no secret GitHub; a referência local é
um ficheiro privado 0600. A renovação usa uma nova credencial e atualização do
secret, sem a colocar em Git, logs ou argumentos de processos.

Os links nativos dos Projects ao repositório foram criados no bootstrap
administrativo. A reconciliação lê e reutiliza a associação existente; não pede
novamente autorização de escrita no repositório para uma relação já estabelecida.
Criar ou alterar essa relação é uma operação administrativa distinta, não uma
permissão implícita do organizador. Issues, sub-issues, campos, vistas e estados
continuam a ser mantidos pelas APIs nativas dos Projects.

CODEOWNERS cobre workflows, scripts, validadores, schemas, políticas e
infraestrutura. Os registos data-only em policies/approvals/ ficam excluídos:
continuam sujeitos ao CI e à decisão por merge. O check platform-required é
vinculado à aplicação GitHub Actions e os uses externos exigem SHA completo.
A configuração nativa esperada está em policies/github-security.json; as provas
ficam em docs/evidence/GITHUB-SECURITY-PARTIAL.json.

O repositório só tem o proprietário como colaborador administrativo. A política
nativa exige aprovação para Actions de todos os contribuidores externos. Não
aprovar workflows não confiáveis para o runner administrativo. O job que aprova
CI de PRs do bot só admite alterações data-only limitadas, verificadas contra a
main protegida. A manutenção inclui os registos de autorização e os manifestos
de deployment: um único JSON de oito campos, origem e ambiente registados,
branch e marcador do pedido coerentes. Atualizar a branch ou admitir o CI não
aprova o pedido, não faz merge e não concede recursos. Os jobs locais de
deployment/reconciliação usam exclusivamente a
main revista e rejeitam snapshots desatualizados ou sem o CI nativo correspondente.

A atualização de uma branch por GITHUB_TOKEN pode não emitir outro evento de
Actions. O manager aguarda brevemente a conclusão da atualização assíncrona,
revalida o novo head e a main protegida e usa `workflow_dispatch` quando ainda
não existe CI para esse head. Reutiliza a mesma lane e os mesmos checks; não
volta a executar um CI que já está em curso, passou ou falhou. Se o head não
avançar ou aparecer código adicional, não admite o CI. O agendamento existente
permite retomar uma atualização que demore além desta observação limitada.

Este é um modelo de autores administrativos e de DAGs de confiança. Labels de
runner, RBAC, Connections, Pools e Cluster Policies não são uma sandbox. Não se
autoriza execução de autores arbitrários não confiáveis no host ou nos workers.
Um comprometimento da identidade administrativa conserva o seu alcance; a
manutenção delegada no contexto do proprietário não constitui uma identidade de
agente separada. A introdução de agentes autónomos ou de outros autores exige os
controlos próprios do #104 antes de lhes atribuir acesso.

## Delegação administrativa

A autorização de trabalho é registada no issue ou PR com tarefa, repositório,
refs, permissões e duração. Cada sessão de engenharia usa identidade própria.
Uma identidade controlada pelo proprietário continua a ser a identidade do
proprietário. O parecer de um agente serve a revisão humana. A separação exige
identidades verificáveis nos eventos e na proveniência do merge.

| Operação | Identidade | Âmbito |
| --- | --- | --- |
| Investigação e revisão independente | Sessão do agente em leitura | Código, checks e metadados do repositório autorizado. |
| Implementação de engenharia delegada | GitHub App instalada apenas no repositório de trabalho | Token de instalação de curta duração, `contents` e `pull_requests` conforme a tarefa. Escrita na branch da proposta sob proteção nativa. Revisão, merge e administração reservados ao administrador. |
| Leitura das fontes | Deploy keys SSH e App de leitura dos consumidores | A App recebe `contents: read` para um único repositório por token. Os vínculos e chaves DEV/PRD são governados pelos seus contratos. |
| Pedidos, commits e recuperação de CI | `github-actions[bot]` nos workflows de main | GitHub assina os commits dos pedidos. Os workflows conservam a atualização das branches e propostas, os comentários e a admissão do CI do HEAD exato. |
| Abertura automática de PRs de deployment e recursos | `airflow-management-proposal-pub[bot]` após ativação | Token efémero com `pull_requests: write` e Metadata read, instalado só no Airflow-Management. A transição conserva os PRs do publicador nativo. |
| Bootstrap e updates de consumidores | Apps de bootstrap e de update dos consumidores | Chaves e ambientes GitHub distintos. O token de update fica limitado ao consumidor selecionado, com escrita em contents, workflows e PRs para atualizar o standard. |
| Checks de propostas | CI em leitura e manutenção separada na main | A validação lê Git e a API. A recuperação de eventos usa `actions` e `statuses` num job distinto que valida a proposta antes de reportar. |
| Autorização administrativa | Administrador humano registado | Merge sob a proteção, os checks e a revisão nativos. A identidade de proposta não pode servir como autoridade de merge. |
| Execução e verificação | Job confiável do ambiente DEV ou PRD | Main revista e CI confirmado, executor local e credenciais próprias do ambiente. |
| Apresentação | Job alojado e token Projects dedicado | Credencial `project` do proprietário para os dois Projects pessoais. A escrita em issues usa o token separado do job. |

A instalação e renovação de uma App administrativa requerem decisão própria. A
App não recebe `administration`, bypass de branch protection, segredos do host
ou credenciais humanas. GitHub App com escrita em PRs é uma capacidade ampla.
A identidade, as restrições de refs, os gates de merge e a separação de
credenciais têm de ser comprovados no ambiente real. Um agente com sessão
separada continua impedido de autorizar o seu PR pelas proteções aplicáveis.

O PR #777 confirma contribuição de `pedromglo-devops-pr-author[bot]` com
committer `web-flow`, seguida de atualização da branch, revisão do HEAD e merge
por PedroMglo. A publicação Codex em #653 usou PedroMglo, com atribuição a
`chatgpt-codex-connector`. Cada sessão deve identificar o principal
autenticado, o autor do PR, os autores dos commits, o committer, a assinatura e
o ator que reviu/integrou. GH-13 exige também prova do âmbito efetivo e dos bloqueios.

## Ativar a abertura de propostas pela App

1. Criar o ambiente `proposal-publication` limitado à branch `main`. Registar
   a App privada `airflow-management-proposal-pub` com Pull requests
   Read and write e Metadata Read. Instalar exclusivamente no Airflow-Management.
   Conservar a App de engenharia e as Apps de consumidores nos seus âmbitos
   atuais. A chave da App de propostas é exclusiva do ambiente de publicação.
2. Após integração revista, colocar a chave em `PROPOSAL_APP_PRIVATE_KEY` no
   ambiente e definir `PROPOSAL_APP_CLIENT_ID` nesse mesmo ambiente para ativar
   a emissão. Os dois workflows pedem o token para o único repositório e
   confirmam o slug, o ID nativo do bot e o âmbito. Se a emissão ou a validação falhar, a abertura
   fica pendente para a reconciliação seguinte.
3. Observar um PR novo de cada fluxo, Request Deployment e Validate em
   `resource-prs`. Registar run, instalação, login do PR, autor e committer
   do commit, verificação de assinatura, check nativo do HEAD e projeção em
   Operations. Primeira entrega, recuperação e repetições devem conservar
   o mesmo pedido. Usar candidatos naturais do GitOps e observar os resultados
   nativos de reconciliação de autorizações revistas.
4. Só depois de confirmar ambos os fluxos, o proprietário pode desativar
   a opção conjunta de criação e aprovação de PRs por `GITHUB_TOKEN`.
   Repetir a auditoria GH-10 e observar nova publicação em ambos os fluxos.
   Para voltar ao caminho nativo, confirmar primeiro a opção conjunta ativa
   e só então remover `PROPOSAL_APP_CLIENT_ID`. Os PRs existentes conservam
   o autor e o histórico nos dois sentidos da transição.

As regressões exercitam autor bot exigido, ator externo, merge feito por bot,
origem fora do registo, branch/ambiente/hash divergentes, alteração de conteúdo
e histórico de rejeição. A leitura da main e dos checks pela integração não
concede administração. Quando a API responde 403 nos detalhes da proteção,
GH-02–GH-07 dependem de evidência independente. GH-13 só pode passar com
registos de identidade, permissões efetivas e separação da revisão. A prova de
configuração da App para agentes permanece NOT_VERIFIED até existir instalação
com âmbito definido e validação independente.

## Verificação contínua em leitura

Platform Maintenance (repository) também compara a configuração observada com policies/github-security.json através dos checks GH-01–GH-15. O resultado é sanitizado e não inclui credenciais, nomes de colaboradores ou corpos de erros. NOT_VERIFIED indica falta de acesso/prova, nunca conformidade. A proteção da branch, checks vinculados à App, revisão, assinatura, proteção de administradores, force push/delete, Actions, revisão de forks, permissões default, colaboradores e ambientes são verificações distintas. A política exige leitura por defeito e desativação da capacidade de aprovação de PRs pelo GITHUB_TOKEN; não foi alterada a configuração nativa por este trabalho. GH-13 fica NOT_VERIFIED até existir evidência de identidade independente. Não usar credenciais de administrador em workflows públicos ou não confiáveis para obter um PASS.

GH-14/GH-15 verificam estaticamente as dependências Actions fixadas por SHA e as declarações dos jobs self-hosted permitidos (eventos, checkout main e credenciais não persistidas). Não demonstram a semântica integral de expressões, o isolamento da máquina, nem impedem um autor administrativo de alterar o workflow. Alterações à lista exigem revisão explícita.

Para uma leitura autorizada das configurações que o token do job não alcança, o proprietário pode usar o mesmo script numa instalação administrativa revista com a sessão `gh` já autenticada: `python scripts/platform_observability.py --event repository --result-path .local/governance-review.md`. Não copiar o token do proprietário para Actions. A falta de acesso permanece NOT_VERIFIED.
