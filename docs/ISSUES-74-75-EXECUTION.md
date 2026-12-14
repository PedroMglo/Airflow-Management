# Execução dos issues #74 e #75

Baseline: main ea7498539dbc0debe477eb0f17a0432744e60c12, instalação de
conformidade funcional, oito recursos efetivos verificados, nenhum DagRun ativo,
PRs #85 e #103 ainda sem integração. Alterações locais DEV/PRD de outra sessão
preservadas no checkout canónico.

## Sequência e aceitação

1. Conciliar a implementação genérica de #103/#85 com a main, preservando o PR
   cumulativo de aprovações, os estados de Projects, assinaturas e guardas de
   origem. Inventário antes/depois de referências de consumidores.
2. Separar configuração administrativa por projeto/ambiente e rendering nativo
   de Compose, GitDagBundle, runtimes, Connections, Pools, mounts e rede. Não
   copiar lógica de consumidores para o manager. Preservar conformance existente.
3. Validar dois consumidores sintéticos independentes com PostgreSQL, ingestão,
   transformação e lineage aplicáveis. Provider oficial distinto conforme #21;
   recusas de configurações, providers e acessos não autorizados.
4. Instalar DEV/PRD com as mesmas versões e capacidades, recursos menores em DEV,
   metadata, brokers, secrets, volumes, artefactos, logs, grants e UIs isolados.
   PRD inicialmente vazia. Não converter concessões legadas em produção.
5. Completar descoberta pull-based, pedidos imutáveis, aprovação, manifesto de
   oito campos, gates PRE-01..12/POST-01..05 e observação real. Sem trusts em
   relatórios do consumidor ou em IA. Diferenciar CI DEV/PRD e medir duração.
6. Executar promoção, A/B/A, continuidade com outro consumidor pendente/em
   execução, permissões negativas e isolamento. Rollback de código não reverte
   dados/checkpoints. Só fechar issues com evidência por critério.

## Riscos e limites

- O runtime dlt atual contém orjson 3.13.0; a exceção é exclusivamente de
  conformidade até 20-12-2026. Não amplia autorizações PRD. Novos runtimes precisam
  de auditoria e compatibilidade comprovadas, mantendo a stack oficial.
- Autores de DAGs são de confiança; Pools, tags, venvs e políticas não constituem
  sandbox. Isolamento técnico de workers e ambientes deve corresponder aos
  acessos aprovados.
- A main ativa não receberá uma topologia parcialmente configurada. Preparação,
  instalação e verificação são passos separados. Novos grants não se inferem de
  manifestos nem da conclusão dos testes.
- Worktree T2 proprietário #74/#75, interno, revisão de retenção em 14 dias;
  dependências e dados permanecem no projeto. Sem eliminação automática.

## Portabilidade do SHA entre ambientes

O manifesto JSON continua a ter oito campos e fixa ambiente/branch/SHA. O
project.yml pode declarar `environment: null` para código portável entre DEV e
PRD; isto não autoriza qualquer ambiente. A autorização central e os contratos,
catálogos e credenciais separados continuam obrigatórios. As declarações antigas
com ambiente explícito preservam o seu âmbito. Esta extensão compatível evita
alterar código apenas para promover o mesmo SHA aprovado entre branches.
