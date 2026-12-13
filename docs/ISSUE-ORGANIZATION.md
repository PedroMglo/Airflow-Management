# Organização automática de issues

O manager usa dois GitHub Projects privados nativos, ligados ao repositório:

- [Engineering](https://github.com/users/PedroMglo/projects/2): desenvolvimento da
  plataforma, agrupamento por Area, Status, milestone e vista de bloqueios.
- [Operations](https://github.com/users/PedroMglo/projects/3): pedidos dos
  consumidores, campos Consumer/Category/Status, vistas por consumidor,
  categoria, ambiente de deployment e aprovações pendentes.

`policies/issue-organization.json` contém apenas regras administrativas. O script
`scripts/organize_issues.py` utiliza as APIs REST/GraphQL oficiais. Não altera
contratos, permissões, aprovação, deployment ou credenciais dos consumidores.
O job corre em ubuntu-latest e usa GITHUB_TOKEN com escrita de issues e
leitura de PRs. Para Projects pessoais exige uma identidade dedicada com
acesso aos Projects e ao repositório, fornecida como PROJECTS_TOKEN apenas no
environment issue-organization, restrito à main protegida. Confirmar suporte,
escopo mínimo, titularidade e rotação antes de integrar. Não exportar a
credencial pessoal do runner. Na ausência da identidade, o workflow mantém
a hierarquia e assinala falha explícita na sincronização de Projects.
Os pedidos DEV e PRD e os seus PRs levam o campo Environment. Registos
anteriores permanecem em conformance.

A área Engineering mantém #70 sob #1 e agrupa #73–#78 e #104 sob #70. As relações
de dependência nativas definem bloqueios. O manager classifica pedidos e PRs
de deployment da App em Operations pelo projeto e ambiente, sem lhes atribuir
poder de aprovação. A apresentação depende da reconciliação depois do merge.

## Manutenção contínua

`.github/workflows/issue-organization.yml` executa perante eventos de issues,
PRs, dispatch explícito e validação bem-sucedida de main. A agenda
nativa de Actions reconcilia a cada 30 minutos, cobrindo eventos suprimidos pelo
GITHUB_TOKEN e alterações de campos/dependências. Todas as execuções são
serializadas. Não exige triagem administrativa manual.

Só é executado código administrativo de main. O runner não faz checkout de
consumidores ou PRs nem interpreta comandos/código dos issues. O conteúdo é
tratado como dados. O job não usa Docker, a instalação local ou o keyring do operador.

A classificação automática de um pedido canónico usa o project_id e tipo do
contrato. A classificação pode apresentar um consumidor ainda não autorizado;
isso não o regista nem concede recursos. Novos trabalhos da plataforma entram
em Engineering/General sem necessitar de um número de issue pré-registado.
Operações gerais com a label de um consumidor registado são encaminhadas para
Operations, sem serem apresentadas como aprovações de recurso.

Para cada consumidor com pedidos, cria ou reutiliza um único parent identificado
por marcador estável. Não cria parents vazios ou por categoria. O parent reúne
os sub-issues nativos, fecha quando todos terminam e reabre com novos pedidos.
O encerramento de pedidos de recursos continua a ser responsabilidade exclusiva
do provisionamento validado. Um parent ou cartão Done não constitui aprovação.
Os bloqueios usam dependências nativas e respetivos estados, não listas de
checkboxes paralelas. Milestones, comentários, números e histórico permanecem.

## Estado verificado

Projects 2/3, parent de Operations #15, relações com #6–#12 e a hierarquia
Engineering foram aplicados e consultados pela API. A reconciliação seguinte
não reportou diferenças, preservando IDs. Evidência:
`docs/evidence/ISSUE-ORGANIZATION.json`; testes de classificação e lifecycle em
`tests/test_issue_organization.py`.

O workflow foi ativado pelo merge do PR #16 e executou automaticamente com
sucesso na main protegida. Os PRs de autorização #23/#24 entraram no Operations;
os issues #6/#7 foram encerrados pelo provisionamento validado, preservando as
referências e o histórico. Falha de autenticação/API falha o job e deixa o estado
anterior; uma reconciliação posterior retoma sem aprovar recursos.
