# Aceitação limitada da auditoria da imagem Casa

Standard 1.1.2; extensão compatível do Security Exception Contract v1.

Decisão expressa do proprietário no issue #238: adiar os 31 matches do relatório
existente desta imagem, além da exceção orjson já autorizada. A remediação fica
na milestone futura do proprietário; não há repack, atualização de dependências
ou declaração de correção nesta alteração.

O pedido `casa_image_production_v2` usa Security Exception Contract v1,
`IMAGE-SECURITY`, a imagem literal e873bf11… e o runtime Casa v2, apenas em
production até 20/12/2026 23:59:59 UTC. O hash canónico vincula o lock, SHA do
relatório original, multiset completo dos 31 matches e respetivas localizações.
A extensão de IDs admite o prefixo oficial GO, presente nesse relatório.

O registro runtime-images mantém `production_allowed: false`, os 31 matches e
o finding orjson. A avaliação pode aceitar a exceção exata, sem tratar a auditoria
como limpa. Alterações do relatório, imagem, lock, matches, âmbito ou validade
invalidam a aceitação; findings novos não se transferem. O control plane continua
a exigir o seu runtime limpo e aprovado, sem herdar exceções de um projeto.

O gerador inclui os dois pedidos de exceção no conjunto independente de recursos.
Os registos de autorização têm de ser aprovados por issues/PRs nativos, por hash
e ambiente. Uma exceção não substitui a outra. Tasks continuam bloqueadas sem os
recursos VERIFIED e dentro da validade, com identidade do worker e rede verificadas.
A política partilhada é usada no preflight e nos provisionadores; não há código
de decisão de risco nos DAGs ou no manifesto do consumidor.

Preflight aceite não é deployment nem paridade operacional. Connections, rede,
volumes, runtime efetivo, parsing, qualidade, lineage, recuperação e POST continuam
obrigatórios. Expiração/rejeição bloqueia novas execuções; não elimina dados,
volumes, logs ou checkpoints, nem reativa a PIF como rollback.
