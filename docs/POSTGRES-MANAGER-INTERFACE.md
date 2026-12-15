# Interface Airflow e PostgresSQL-Manager

O [#263](https://github.com/PedroMglo/Airflow-Management/issues/263) mantém o
inventário, o procedimento de adoção e a decisão de transferência. A interface
usa os contratos e recibos do PostgresSQL-Manager na revisão integrada
[`209dfbd`](https://github.com/PedroMglo/PostgresSQL-Manager/commit/209dfbde11af70f881873bb45e7e8c4fb6827bf3).

| Autoridade | Responsabilidade |
| --- | --- |
| PostgresSQL-Manager | Instâncias, databases, schemas, roles e memberships, ACLs e GRANTs, certificados PostgreSQL, HBA, inventário, drift, backups e recuperação física. A própria main protegida autoriza pedidos e o próprio executor emite os recibos. |
| Airflow-Management | Necessidades do consumidor, autorização de uso, Connections, Secrets Backend, referências opacas a credenciais, perfis dbt, providers e verificação a partir do worker. Planeia pausa, drain e retoma dos workloads. |

```mermaid
flowchart LR
  C[Consumidor declara a necessidade no mesmo repositório] --> S[Manifesto Airflow fixa ambiente e SHA]
  S --> P[PostgresSQL-Manager cria o pedido canónico]
  P --> Q[Decisão protegida e leitura do estado físico]
  Q --> R[Recibo Ed25519 e binding privado]
  R --> A[Verificação do âmbito e vigência pelo Airflow]
  V[Autorização Airflow e referência à credencial] --> W[Provider oficial no worker do ambiente]
  A --> W
  W --> E[Prova efetiva para PRE e POST]
```

O consumidor interage apenas com o Airflow-Management. Quando a integração
estiver ativa, o Airflow encaminha automaticamente todas as necessidades físicas
PostgreSQL declaradas e suportadas, incluindo criação e alteração. A autoridade
PostgreSQL cria o issue canónico, gere a aprovação e aplica a decisão no seu
repositório. O Airflow mostra o vínculo e o estado da dependência no pedido
original. O mesmo pedido conserva a identidade e o vínculo nas reexecuções.

1. A proposta de descoberta em [PostgresSQL-Manager #21](https://github.com/PedroMglo/PostgresSQL-Manager/pull/21)
   usa o manifesto Airflow da main protegida e assinada como vínculo de
   ambiente e revisão. O consumidor declara a necessidade física em
   `requests/<projeto-postgresql>/<id>.json` no seu repositório normal. O
   PostgreSQL Manager lê o contrato na revisão selecionada, confere a
   ancestralidade e cria ou reutiliza o pedido pelo hash canónico. O seu
   registo administrativo fixa projeto, ambiente, instância e repositórios.
   A descoberta periódica usa leitura e as decisões continuam no fluxo
   protegido do PostgreSQL Manager. Segredos ficam no armazenamento privado.
2. A integração lê o binding e o recibo assinado com identidade de leitura
   limitada ao âmbito. Reutiliza o `verify` upstream com a chave pública fixada,
   a revisão emissora autorizada, o binding confiável e o ambiente explícito.
   O verificador confronta a assinatura Ed25519, o hash do envelope e do pedido,
   o projeto, a instância, o ambiente, o fingerprint físico, a revisão, a
   validade, os estados PRE/POST e o `CONNECT` para a base e role esperadas.
   Legados sem âmbito servem consulta histórica. A integração exige âmbito
   assinado e segue novamente o estado efetivo perante drift ou revogação.
3. A prova física de CONNECT é uma dependência. Após a própria autorização
   Airflow, o worker correto resolve a referência de credencial no backend
   aprovado e verifica o provider. A adoção futura exige ambos os resultados
   no mesmo ambiente e para a mesma Connection. O executor SQL e a chave de
   assinatura ficam na fronteira PostgreSQL. As credenciais do worker ficam
   no backend Airflow, fora de Git, issues e recibos.

O #263 documenta o ensaio PostgreSQL 18.7 descartável de CONNECT e a rejeição
cross-environment e cross-instance, além da leitura nativa do backend e do
provider Airflow. Os PRs PostgreSQL [#19](https://github.com/PedroMglo/PostgresSQL-Manager/pull/19)
e [#20](https://github.com/PedroMglo/PostgresSQL-Manager/pull/20) integraram a
implementação de autoridade e o plano de ativação. O [CI da integração](https://github.com/PedroMglo/PostgresSQL-Manager/actions/runs/49526146005)
passou. A matriz de adoção real, emissão para todos os bindings e exclusividade
do executor dependem do catálogo privado, do runner e da janela autorizada
no #263. Esta interface conserva a autoridade operacional Airflow até essa
transição e requer uma decisão separada para a ativação do novo caminho.

## Identidade dos metadados Airflow

O bootstrap aceita `--postgres-identity-dir` com a identidade já entregue ao
Airflow pela autoridade PostgreSQL. O diretório privado contém `identity.json`
com `environment`, `database` e `role`, além de `database-password`, `ca.crt`,
`client.crt` e `client.key`. O bootstrap confere a correspondência com o
ambiente e valida a cadeia TLS, o nome da role e o par certificado/chave antes
de preparar o backend Airflow. O provisionamento e a rotação do PostgreSQL
continuam na autoridade que emite a identidade. A substituição da identidade
existente segue a janela de migração do #263.

## Gate de Connections para projetos adotados

Após a aprovação e o shadow do projeto, registe-o em
`environment_overrides.<dev|prd>.postgres_authority` da política Airflow.
Cada entrada declara `project` e `instance` PostgreSQL, `manager_commit`
aprovado, `issuer_key_sha256` do PEM público e `system_identifier_sha256`
da instância. DEV e PRD têm registos independentes.

Na autoridade privada do runner, disponibilize a árvore PostgreSQL imutável
desse commit em `tools/postgres-authority/checkout` e o Python com as
dependências fixadas em `tools/postgres-authority/bin/python`. Em
`secrets/postgres-authority/<airflow-project>/`, entregue `issuer.pem` e
`<conn_id>.binding.json` em modo `0600`. No modo de entrega por ficheiros,
adicione `<conn_id>.receipt.json` com o mesmo modo.
Os caminhos são relativos ao estado do ambiente. A emissão e atualização do
recibo ficam no PostgreSQL Manager. A entrega pode usar ficheiros privados ou
leitura automática dos pedidos PostgreSQL. Neste último modo, registe
`receipt_source: "github"` no projeto, guarde o número do issue canónico em
`<conn_id>.issue` e a credencial de leitura em
`secrets/postgres-authority/github-read-token`. A credencial fica limitada a
leitura de issues em `PostgresSQL-Manager`. A reconciliação usa o relatório
nativo atual e falha quando o emissor publicar revogação ou drift. O hash do
recibo muda com a renovação. O âmbito e o pedido permanecem fixados no binding.

O Airflow compara o projeto PostgreSQL, a instância, o ambiente, a base, a
role e a referência opaca à credencial. O verificador oficial confirma a
assinatura, o `CONNECT` e a vigência antes de a reconciliação admitir a
Connection. Operations mostra `Blocked` com a razão
`PENDING_POSTGRES_AUTHORITY` quando a prova falta ou diverge. O estado só passa
a `VERIFIED` após o teste do provider no worker. O gate Airflow aplica a
expiração do recibo antes de admitir novas tasks. A equipa mantém a prova no
canal privado e renova-a antes do limite de duas horas ou da expiração do grant.
