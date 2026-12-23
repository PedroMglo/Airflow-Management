# Interface Airflow e PostgresSQL-Manager

O [#263](https://github.com/PedroMglo/Airflow-Management/issues/263) mantém o
inventário, o procedimento de adoção e a decisão de transferência. A política
Airflow fixa a revisão do verificador PostgreSQL por projeto e ambiente.

| Autoridade | Responsabilidade |
| --- | --- |
| PostgresSQL-Manager | Instâncias, databases, schemas, roles e memberships, ACLs e GRANTs, certificados PostgreSQL, HBA, inventário, drift, backups e recuperação física. A própria main protegida autoriza pedidos e o próprio executor emite os recibos. |
| Airflow-Management | Necessidades do consumidor, autorização de uso, Connections, Secrets Backend, referências opacas a credenciais, perfis dbt, providers e verificação a partir do worker. Planeia pausa, drain e retoma dos workloads. |

```mermaid
flowchart LR
  C[Consumidor declara a necessidade no mesmo repositório] --> S[Manifesto Airflow fixa ambiente e SHA]
  S --> P[Descoberta periódica cria ou reutiliza o issue PostgreSQL]
  P --> Q[Decisão protegida e execução no PostgreSQL Manager]
  Q --> R[Recibo Ed25519 e binding privado]
  R --> A[Verificação do âmbito e vigência pelo Airflow]
  V[Autorização Airflow e referência à credencial] --> W[Provider oficial no worker do ambiente]
  A --> W
  W --> E[Connection verificada e evidência para os gates Airflow]
```

O consumidor declara a necessidade no seu repositório normal e usa o fluxo de
deployment Airflow. Depois de o operador registar o projeto e ambiente, o
manifesto Airflow encaminha as necessidades físicas declaradas para descoberta
automática. O PostgreSQL Manager cria o issue canónico, gere a aprovação e
aplica a decisão no seu repositório. O consumidor acompanha o estado da
Connection no Operations do Airflow.

1. A descoberta integrada no [PostgresSQL-Manager #22](https://github.com/PedroMglo/PostgresSQL-Manager/pull/22)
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
no #263. A transferência da administração física hoje exercida pelo Airflow depende
da decisão no #263 e da prova de executor único.

## Prontidão no anfitrião privado

No PostgresSQL-Manager, o ambiente GitHub `postgresql` autoriza apenas a branch
`main`. O operador configura o runner Linux dedicado com a etiqueta
`postgresql-manager` e o catálogo privado. A prova de prontidão começa com
`health` e `inventory` no workflow **PostgreSQL maintenance** na `main`,
habilitado pela variável de repositório `POSTGRES_MAINTENANCE_ENABLED=true`.
Os resultados ficam no diretório privado do anfitrião. A reconciliação física
tem um controlo próprio, `POSTGRES_MANAGER_ENABLED`, reservado à janela de
transferência aprovada no #263. [Ativação PostgreSQL](https://github.com/PedroMglo/PostgresSQL-Manager/blob/main/docs/ACTIVATION.md)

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

O formato anterior aplica uma única autoridade a todas as Connections PostgreSQL
do projeto e continua a usar `issuer.pem`. Um projeto que tenha Connections sob
autoridades distintas pode optar explicitamente pelo formato por Connection:

```json
{
  "postgres_authority": {
    "example-project": {
      "connections": {
        "example_raw": {
          "project": "examplepg",
          "instance": "example_dev",
          "manager_commit": "<SHA completo do verificador aprovado>",
          "receipt_commit": "<SHA completo da revisão de aprovação>",
          "issuer_key_sha256": "<SHA-256 do PEM público>",
          "system_identifier_sha256": "<SHA-256 da instância>",
          "receipt_source": "github",
          "receipt_repository": "PedroMglo/postgresql-dev-authority"
        }
      }
    }
  }
}
```

Neste formato, `connections` é a única propriedade da entrada do projeto.
Cada chave é o `conn_id` exato e contém um registo de autoridade completo.
Uma Connection PostgreSQL sem entrada própria fica bloqueada, incluindo quando
usa password. Não há herança de uma entrada vizinha nem fallback para o formato
anterior. As Connections de outros providers conservam o fluxo existente.
Cada entrada usa `<conn_id>.issuer.pem`, com o fingerprint aprovado e modo `0600`,
no mesmo diretório privado do projeto. A chave é a chave pública do emissor dos
recibos; não substitui a CA de TLS do servidor nem a identidade TLS do cliente.
Os nomes dos ficheiros de binding, recibo e issue permanecem os mesmos.

Cada entrada fixa o SHA aprovado do verificador em `manager_commit`. A árvore
selecionada tem de estar limpa e nesse SHA exato. Em cada ambiente, prepare
a nova árvore em `tools/postgres-authority/checkouts/<manager_commit>` antes
de mudar a política. O caminho existente `tools/postgres-authority/checkout`
serve os pins que ainda não têm árvore nesse diretório. A admissão não instala
ou troca código para satisfazer uma entrada. Os `receipt_commit` podem
diferir entre Connections, conforme a revisão aprovada de cada recibo. A
allowlist de repositórios Mesh por ambiente e as permissões do leitor permanecem.

Para uma autoridade privada da Mesh, escolha `receipt_source: "github"` e fixe
`receipt_repository` para `PedroMglo/postgresql-dev-authority` em DEV ou
`PedroMglo/postgresql-prd-authority` em PRD. Declare duas revisões completas.
`manager_commit` é o checkout aprovado do verificador. `receipt_commit` é
a revisão pública de aprovação incluída no payload assinado pelo Manager.
Verifique a proveniência de ambas antes de as registar. O formato anterior
mantém a compatibilidade usando `manager_commit` nas duas verificações.

Para uma autoridade privada separada da Mesh, registe-a apenas no âmbito da
Connection. Declare `receipt_source: "github"`, `receipt_repository` com o nome
completo do repositório e `private_authority_repository_id` com o ID numérico
do GitHub. Prepare a autoridade com main protegida e assinada e aprove a chave,
a instância e as duas revisões para o ambiente dessa Connection. O reconciliador
confere o ID, nome e visibilidade privada antes de ler o issue. A credencial
própria do repositório tem `Issues: read` e fica em
`secrets/postgres-authority/repository-<id>.github-read-token`, em modo `0600`.
O checkout do verificador e a leitura do relatório atual seguem os mesmos
guardas das autoridades Mesh.

Na autoridade privada do runner, disponibilize a árvore PostgreSQL imutável
desse commit num dos caminhos acima e o Python com as
dependências fixadas em `tools/postgres-authority/bin/python`. Em
`secrets/postgres-authority/<airflow-project>/`, entregue `issuer.pem` e
`<conn_id>.binding.json` em modo `0600`. No modo de entrega por ficheiros,
adicione `<conn_id>.receipt.json` com o mesmo modo.
Os caminhos são relativos ao estado do ambiente. A emissão e atualização do
recibo ficam no PostgreSQL Manager. A entrega pode usar ficheiros privados ou
leitura automática dos pedidos PostgreSQL. Neste último modo, registe
`receipt_source: "github"` no projeto, guarde o número do issue canónico em
`<conn_id>.issue` e a credencial `Issues: read` da autoridade em
`secrets/postgres-authority/postgresql-dev-authority.github-read-token` em DEV
ou `secrets/postgres-authority/postgresql-prd-authority.github-read-token` em PRD.
O formato anterior, com recibos no repositório público, mantém o ficheiro
`secrets/postgres-authority/github-read-token`. A reconciliação privada confere
o issue canónico encerrado e o relatório nativo atual. A revogação e o drift
impedem a admissão da Connection. O hash do recibo muda com a renovação. O
âmbito e o pedido permanecem fixados no binding.

O Airflow compara o projeto PostgreSQL, a instância, o ambiente, a base, a
role e a referência opaca à credencial. O verificador oficial confirma a
assinatura, o `CONNECT` e a vigência antes de a reconciliação admitir a
Connection. Operations mostra `Blocked` com a razão
`PENDING_POSTGRES_AUTHORITY` quando a prova falta ou diverge. O estado só passa
a `VERIFIED` após o teste do provider no worker.

Para grants verificados numa autoridade privada, selecione
`receipt_mode: "current_authority"` com `receipt_source: "github"` e fixe um
`manager_commit` que disponibilize `postgresctl admin verify-connect-receipt`.
A reconciliação lê o relatório canónico atual e mantém a autorização sem
prazo artificial quando o recibo assinado não tem `expires_at`. Quando o
recibo tem uma data de expiração explícita, o Airflow aplica-a antes de
admitir novas tasks. A compatibilidade com provas de ficheiro e verificadores
anteriores usa `receipt_mode: "recent"` por omissão e conserva o limite de
duas horas. Prepare o checkout do verificador e qualifique-o no ambiente
isolado antes de atualizar os registos. Após a atualização, reconcilie o
catálogo para substituir os estados antigos. O
`receipt_commit` continua a identificar a revisão do recibo assinado.

A autoridade PostgreSQL aplica a revogação na base e publica o novo estado
no issue canónico. A reconciliação seguinte bloqueia a Connection no Airflow.
O catálogo do worker serve para a admissão e o PostgreSQL continua a impor
os privilégios de cada sessão. A manutenção do material TLS segue o seu
ciclo próprio.

Uma verificação de uma Connection é apenas a prova PostgreSQL dessa
Connection. Não concede aprovação Airflow, rede, mounts, worker, acesso a outras
Connections ou admissão do projeto completo. O fluxo existente continua a exigir
os recursos de todo o worker e o teste real do provider; uma entrada em falta
não é dispensada para criar um worker parcial. Este formato não altera os gates
de bootstrap, provisionamento ou promoção DEV/PRD.

Para uma Connection PostgreSQL cuja autenticação por certificado foi aprovada,
declare `authentication: "postgres_client_certificate"` na entrada exata de
`environment_overrides.<dev|prd>.credential_refs`. O modo passa a fazer parte do
hash do pedido. O contrato mantém `verify-full` e os três caminhos de TLS
individuais. O descritor privado da Connection fixa `conn_type: "postgres"`, a
role aprovada em `login` e `password: null`. O worker só usa a Connection
publicada no backend de ficheiros depois do recibo vigente e da prova do
provider. O perfil dbt usa uma string vazia no campo `password` deste modo.
As restantes Connections continuam a exigir a credencial de password habitual.

Para um lote selado, a renovação é uma nova execução autorizada do workflow
PostgreSQL com o manifesto previamente aprovado. O reconciliador revê os
recursos no PRE e no POST e atualiza o relatório do mesmo issue. Se a nova
assinatura citar outra revisão pública do Manager, aprove o novo
`receipt_commit` no registo Airflow. Em `current_authority`, um grant sem
expiração explícita pode continuar a usar o recibo atual enquanto a autoridade
mantiver o pedido verificado.
