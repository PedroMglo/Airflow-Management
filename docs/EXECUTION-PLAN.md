# Data Engineering Platform v1 — plano de execução

Owner: PedroMglo. Autorização: GOAL de 12-12-2026. Apenas Airflow-Management,
branch órfã airflow da Casa Inteligente e integração host versionada em sysworkspace.
Sem PIF, dados reais, branches operacionais alteradas ou serviços públicos.

## Fases e dependências

| Fase | Entrega | Depende de | Aceitação verificável |
|---|---|---|---|
| 0 | Discovery, baseline, compatibilidade, milestone/issues | estado atual | versões reais, inventário sanitizado, lacunas e recursos |
| 1 | Contract v1, manifesto/schema, autorizações centrais, template | 0 | projeto conforme aceite; estrutura/metadados/privilégios inválidos rejeitados |
| 2 | Standards/cluster policies, CI isolado, runtime/bundle por SHA | 1 | parsing oficial; IDs/Connections/Pools/locks/runtime validados; commits não aprovados bloqueados |
| 3 | PostgreSQL roles, referência sintética dlt→dbt→Assets | 2 | incremental/retry/qualidade/isolamento e artefactos reais |
| 4 | Marquez/OpenLineage e observabilidade nativa | 3 | grafo conectado, parents, privacidade e falha/recovery do transporte |
| 5 | Adversariais, A/B/drain/rollback, DR, hardening e documentação | 2–4 | evidências esperadas/observadas, recursos medidos e limitações explícitas |

As fases são commits coerentes, mantendo hooks. Em 13-12 o proprietário autorizou
commits locais desta missão sem assinatura e delegou os merges necessários até à
conclusão do goal; a main mantém commits verificados e checks obrigatórios.
Preparação/validação e aplicação live são registadas separadamente.
O scope sintético novo está isolado de metadados Airflow/Marquez e de dados reais.
Não reinstalar Airflow/PostgreSQL funcionais; manter versões até prova de necessidade.

## Riscos e mecanismos

- Código de DAG é de autor de confiança. Policies/RBAC não são sandbox. CI de
  candidatos em containers sem secrets, rede ou socket Docker; não executar PR
  não confiável no runner de deployment. Runner privado executa apenas main aprovado.
- Runtimes diferentes não podem substituir uma execução ativa: drenar primeiro;
  testar bloqueio da promoção e persistência de código/runtime A, depois promover B.
- Checkpoints e dados não recuam num rollback de código. Não apagar estado real.
- Permissões PostgreSQL testadas positivamente e negativamente; certificados e
  passwords são privados. Novas roles/bases só deste workload, sem alterar terceiros.
- Marquez é sem autenticação nativa: API/admin apenas na rede interna de lineage;
  UI/API de consulta somente loopback até existir uma exposição autenticada revista.
- Metadados lineage podem revelar SQL/código; controlar facets e inspecionar eventos.
- Backup cifrado copiado para SSD independente e restaurado em fixture isolada.
  Custódia independente da chave e cold-start completo continuam por comprovar;
  não certificar DR bare metal nem cópia geograficamente remota.
- Retenção protege releases/runs, artefactos e checkpoints. Sem prune ou eliminação
  de dados existentes. Fixtures novos descartáveis têm lifecycle explícito.

## Exceções autorizadas

`ALERT-CHANNEL-001` foi resolvida: o proprietário escolheu Gmail SMTP e confirmou
receção do teste técnico. O provider SMTP já existia no runtime aprovado; não se
instalou serviço de notificações. Callback nativo de falha terminal, isolamento das
credenciais e falha do canal foram ensaiados; evidências em SMTP-ALERTS.json e
SMTP-CHANNEL-FAILURE.json. A receção individual do novo email do DAG é registada
separadamente, sem inferir entrega à inbox só porque o callback foi executado.

A exceção de dependências orjson mantém exclusivamente o âmbito autorizado de
conformidade/simplejson até 20-12-2026; produção bloqueada. O proprietário pediu
para tratar esta decisão no fim, sem alargar o âmbito entretanto.

## Relatório

Cada critério terá PASS / FAIL / WARNING / APPROVED EXCEPTION / NOT APPLICABLE,
com evidência e limites. Não fechar a milestone com requisitos bloqueantes falhados.

## Adenda: Declarative Resource Governance & Approval Lifecycle

13-12-2026: generalizar o fluxo existente para Connection, Runtime, Resource,
Access e Security Exception. Um único adaptador de Issues/Actions, hashes sem
commit/path, credenciais só no backend oficial e provisão nativa por tipo.
Migrar connections/ para contracts/connections/ mantendo os hashes/issues #6/#7.
CeleryExecutor mantém-se; workers podem ser partilhados por compatibilidade e
confiança, com limites agregados explícitos. Separar workers só quando exigido.
CPU/RAM/GPU não são garantidos por Pools. Políticas de rede precisam de controlo
kernel efetivo ou preview isolado; não promover código executável sem garantias.
Exceções são manager-only, exatas e temporárias. /reject revoga autorização;
remoção de ficheiros/expiração nunca elimina dados, volumes ou recursos usados.
Aceitação: lifecycle dos cinco tipos, autorização/integridade, drift, expiração,
revogação, recuperação, sucessivos deployments e bloqueio UI/API/backfill real.
Integração na milestone #1 e issues existentes, sem criar um sistema administrativo.

## Adenda: GitOps por projeto

`projects/<project_id>.json` passa a conter exclusivamente contract_version,
project_id, repository, branch, commit_sha, bundle_path, environment e enabled.
PRs propõem deployments/upgrades; main protegida autoriza o código por SHA. Push
após merge inicia automaticamente descoberta dos projetos alterados, validação
isolada, reconciliação/aprovação de recursos, geração GitDagBundle e deployment.
Configurações técnicas são artefactos gerados, não uma segunda fonte editável.
Alteração incompatível de runtime aguarda drain; rollback é alteração Git do
manifesto para código/runtime previamente aprovados, preservando dados e estado.
Integra-se no GOAL e milestone #1, não substituindo nenhuma entrega anterior.

## Adenda: organização contínua de issues

Manter milestone #1 e todos os números/histórico. Projects nativos separados
Engineering/Operations; reutilizar #1 como parent Engineering e um parent por
consumidor apenas quando existirem pedidos operacionais. Sem agregadores por
categoria enquanto labels/campos/vistas forem suficientes. Usar sub-issues e
blocked-by nativos. A organização é reconciliada automaticamente por workflows
main de eventos/schedule e pelos pedidos gerados; sem código consumidor ou
conteúdo de issues executado. Estado administrativo não concede aprovações.
Projects pessoais exigem scope project; credencial fica no keyring local do
runner administrativo, nunca no Git, nas tasks ou em secrets Actions amplos.

## Adenda confirmada: DEV automático, promoção explícita para PROD

O proprietário confirmou a separação em 13-12-2026: a instância existente é
DEV/conformidade; PROD será nova, vazia e isolada. Mesmas versões, imagens,
providers, executor e políticas; DEV terá menos CPU/RAM/concorrência. Identidades,
URLs, metadados, brokers, volumes e secrets são separados por necessidade de
isolamento. PostgreSQL e Marquez centrais são reutilizados; sem duplicar outra
stack de observabilidade ou instalar um orquestrador diferente.

DEV recebe deployments automáticos. PROD conserva a última versão autorizada
até PR explícito de promoção no manifesto permanente de oito campos. CI não
recebe credenciais de produção; código externo não aprovado fica nos testes
isolados. A configuração GitDagBundle continua gerada. Nenhuma DAG sintética
pode entrar em PROD. O bloqueio do runtime dlt com orjson continua em vigor.

Aceitação adicional obrigatória: paridade de imagens/versões, recursos menores
em DEV, metadados e broker distintos, acessos cruzados rejeitados, secrets não
partilhados, DEV automático sem alteração de PROD, promoção exclusivamente por
PR, preservação dos runs e rollback independente. Até à execução dessas provas,
a existência das duas instâncias e do fluxo de promoção não está concluída.
