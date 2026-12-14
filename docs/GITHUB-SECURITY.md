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

## Verificação contínua em leitura

Platform Maintenance (repository) também compara a configuração observada com policies/github-security.json através dos checks GH-01–GH-15. O resultado é sanitizado e não inclui credenciais, nomes de colaboradores ou corpos de erros. NOT_VERIFIED indica falta de acesso/prova, nunca conformidade. A proteção da branch, checks vinculados à App, revisão, assinatura, proteção de administradores, force push/delete, Actions, revisão de forks, permissões default, colaboradores e ambientes são verificações distintas. A política exige leitura por defeito e desativação da capacidade de aprovação de PRs pelo GITHUB_TOKEN; não foi alterada a configuração nativa por este trabalho. GH-13 fica NOT_VERIFIED até existir evidência de identidade independente. Não usar credenciais de administrador em workflows públicos ou não confiáveis para obter um PASS.

GH-14/GH-15 verificam estaticamente as dependências Actions fixadas por SHA e as declarações dos jobs self-hosted permitidos (eventos, checkout main e credenciais não persistidas). Não demonstram a semântica integral de expressões, o isolamento da máquina, nem impedem um autor administrativo de alterar o workflow. Alterações à lista exigem revisão explícita.

Para uma leitura autorizada das configurações que o token do job não alcança, o proprietário pode usar o mesmo script numa instalação administrativa revista com a sessão `gh` já autenticada: `python scripts/platform_observability.py --event repository --result-path .local/governance-review.md`. Não copiar o token do proprietário para Actions. A falta de acesso permanece NOT_VERIFIED.
