# Transporte PostgreSQL externo por Connection

Este modo permite propor uma rota PostgreSQL externa para uma Connection
individual. É um opt-in administrativo, distinto dos peers Docker privados e
dos proxies HTTPS existentes. O código não cria redes, acessos PostgreSQL,
certificados, HBA ou listeners. A configuração específica e as suas evidências
permanecem no âmbito administrativo do ambiente.

## Contrato administrativo

Na política efetiva do ambiente, o destino é
`network_destinations[<host efetivo>]`. Contém apenas `ports: [<porta>]` e
`external_postgres[<project_id>][<conn_id>]`. A entrada dessa Connection contém:

| Campo | Conteúdo revisto |
| --- | --- |
| `environment` | `dev` ou `prd`, igual ao ambiente do pedido. |
| `hostname` | Host efetivo da Connection e nome usado por TLS. |
| `port` | Porta inteira, igual à Connection e à única porta do destino. |
| `worker_network` | `<compose_project>_<project_id>-external-postgres`. |
| `addresses` | Lista ordenada de 1–16 objetos `{ipv4, scope}`, únicos e individuais. |
| `instance` | Instância da autoridade PostgreSQL desta Connection. |
| `system_identifier_sha256` | Fingerprint físico aprovado, na convenção do recibo. |
| `server_ca_sha256` | SHA-256 dos bytes do ficheiro público de CA/bundle do servidor. |

Cada endereço declara `scope: global`, `rfc1918` ou `cgnat`. A classe tem de
corresponder ao endereço real; `cgnat` significa exclusivamente `100.64.0.0/10`.
CIDRs, IPv6, loopback, link-local, multicast, documentação e restantes endereços
especiais não são aceites. Um host IPv4 literal exige inventário singleton igual
ao host e um certificado compatível com `verify-full` para esse IP.

A Connection tem de ser PostgreSQL, usar o modo administrativo
`postgres_client_certificate`, `sslmode: verify-full` e os caminhos TLS aprovados.
É obrigatória a autoridade individual em
`postgres_authority[<project_id>].connections[<conn_id>]`, com a mesma instância
e fingerprint físico. O formato de autoridade única por projeto continua válido
nos transportes existentes, mas não habilita este novo modo.

Os ambientes permanecem separados por `environment_overrides`. Não se deve
copiar um endpoint, CA, lease ou endereço DEV para PRD por analogia. Uma
Connection sem opt-in conserva o comportamento anterior. Uma entrada inválida,
alterada ou retirada de um pedido já aprovado bloqueia a rota, sem fallback
para o caminho Docker ou HTTPS.

## Aprovação e reconciliação

O binding normalizado integra o fingerprint nativo da Connection. Mudanças de
host, porta, IPs, classe dos IPs, CA, rede, ambiente ou identidade física exigem
nova decisão administrativa. Um contrato `Access` não pode conceder este modo
nem substituir a aprovação da Connection ou a lease PostgreSQL vigente.

O worker tem de ser dedicado ao projeto. A rede externa administrativa é uma
bridge não interna cujo único membro, depois da entrega, é esse worker. O
Compose arranca o worker numa bridge interna de bootstrap, juntamente com as
redes privadas/proxy já aprovadas. A externa tem de existir por entrega própria;
não é ligada ao worker pelo Compose. O reconciliador aplica primeiro a ACL
default-drop, liga a bridge externa e volta a verificar ACL, membros e identidade.

Este opt-in exige o entrypoint nativo revisto e healthchecks desativados durante
o bootstrap. Antes de ler credenciais ou executar o entrypoint oficial Airflow,
o processo espera uma prova do controlador, montada RO, com um nonce novo e a
namespace de rede deste arranque. O controlador confere o hash dos dois scripts,
aplica a ACL e só depois publica essa prova. Um restart, incluindo do mesmo
container com attachments persistidas pelo Docker, gera outro nonce: uma prova
anterior não liberta o processo. Uma mudança durante a instalação também recusa
a publicação. Este é o modelo de código administrativo e autores de confiança
descrito em GITHUB-SECURITY; não concede execução administrativa arbitrária.
O snapshot exige essa prova atual e um ping nativo Celery depois da libertação;
um processo ainda à espera não é considerado um worker saudável. O snapshot
conserva o entrypoint, a opção obrigatória e o healthcheck desativado, pelo que a
restauração também passa pelo handshake do novo arranque.

Na reconciliação, o manager compara o binding com a aprovação imutável, verifica
a topologia da rede e o mount individual RO da CA pública, e confere o seu hash.
Para DNS, o conjunto IPv4 resolvido tem de ser exatamente o inventário aprovado.
Uma rotação DNS que mude esse conjunto bloqueia até restauração ou nova revisão.
Só os pares IP/porta aprovados entram na ACL nativa de saída, que conserva a
negação por defeito. O manager não inspeciona o servidor externo como container
nem altera as suas portas publicadas.

Os verificadores atuais de lease, emissor, revisão, expiração e teste do provider
continuam obrigatórios. A lease atesta o efeito PostgreSQL emitido pela
autoridade; `verify-full` valida o certificado e o nome TLS. O teste atual do
provider não consulta `system_identifier` no servidor remoto. A correspondência
endpoint–instância tem de estar demonstrada na evidência administrativa; não é
deduzida apenas de DNS, da CA ou de um teste de conectividade bem-sucedido.

## Sequência de entrega

1. Rever a identidade física, o endpoint, a CA pública, o inventário de IPs e o
   âmbito de cada Connection, separadamente em DEV e PRD.
2. Autorizar e entregar a rede, os certificados, HBA e ACLs pelos fluxos próprios.
   Conservar os direitos dos clientes existentes e o rollback aprovado.
3. Rever o binding e o novo fingerprint da Connection no fluxo nativo. Uma
   política de transporte não concede SQL ou acesso a dados.
4. Reconciliar a Connection com lease vigente e provar TLS/provider no worker.
   O projeto completo continua dependente de todos os seus recursos e entradas.

Os ensaios de código usam fixtures sintéticas e mocks de DNS/Docker. A aprovação
do código ou o resultado desses ensaios não comprova uma rota entregue, uma
origem ativa, um worker admitido ou a promoção de um consumidor.

O exportador cold-pack de formato 2 não representa a reinstalação das attachments
pós-ACL nem das provas por arranque. Este opt-in deixa esse percurso bloqueado com
`EXTERNAL_POSTGRES_COLD_PACK_PENDING`; não exporta uma topologia incompleta como
se fosse reproduzível. A entrega pelo GitOps existente continua sujeita à revisão
e qualificação do ambiente. O cold-pack deste modo requer contrato e qualificação
próprios antes de ser considerado um percurso de recuperação disponível.
