# Casa — entrega de recursos, sem execução de negócio

## Rollout de 14/12 após o PR #196

O candidato `9fd4c10` passou a validação isolada de dez DAGs e dbt. No staging
da [run 49331660338](https://github.com/PedroMglo/Airflow-Management/actions/runs/49331660338),
17 dos 18 envelopes passaram, mas o volume OAuth foi observado com UID 1000 e
modo 0770, contrariando o 0700 autorizado. A agregação dos grupos em
`workload.overlay` reconstruía o inicializador com defaults 0770 e perdia o
modo privado já tratado por `_group_overlay`.

A correção preserva os modos privados dos volumes efetivamente montados e aplica
0700 depois dos defaults partilhados. Um teste executa os comandos mkdir/chmod
gerados numa árvore descartável com dois grupos: OAuth 0700, estado e bundles
0770; um registo administrativo não montado não é inicializado. Não se alteram
contratos, permissões autorizadas, secrets, gates ou lógica do consumidor.

O gate bloqueou a publicação e o rollback nativo deixou a versão anterior em
`ROLLED_BACK_PAUSED`. O perfil OAuth não foi entregue. As verificações do staging
não representam recursos efetivos no worker restaurado. Antes de repetir o
deployment é necessário rever a configuração restaurada, as versões, recursos e
pausa operacional; um estado de recuperação não deve ser editado para PASS sem
essas provas. O workflow PRD terminou com sucesso; a Casa continua só conformance.

Recibo: [CASA-RESOURCE-DELIVERY.json](evidence/CASA-RESOURCE-DELIVERY.json).
Coordenar em [Casa #11](https://github.com/PedroMglo/home-infrastructure/issues/11)
e [manager #20](https://github.com/PedroMglo/Airflow-Management/issues/20).

A revalidação posterior ao novo arranque confirmou os 17 grants existentes e os
seis checks de provisioners disponíveis no worker atual. Os marcadores sintéticos
anteriores sobreviveram ao reinício; os testes de permissões e egress negativo
passaram. Ver `current_revalidation` no recibo. Não equivale à entrega do v2.

O proprietário aprovou expressamente a exceção v2 nesta tarefa, registada no
[P0 #163](https://github.com/PedroMglo/Airflow-Management/issues/163#issuecomment-7701113353).
A formalização segue o issue e PR nativos, vinculada à imagem/lock/conformance e
20-12-2026; os 17 grants anteriores não são reaprovados.

Antes de trocar o worker, o GitOps verifica a presença dos inputs privados das
Connections aprovadas. Uma referência/password ou ficheiro TLS ausente mantém
`PENDING_CREDENTIALS` e retém a versão operacional. Isto só verifica disponibilidade;
a resolução e os testes continuam a pertencer ao backend/provider nativos. Evita
um staging falhado ou reinício do worker por credenciais que ainda não chegaram.

A ponta de `airflow` é `5debf05…`, uma atualização documental. A proposta vigente
seleciona `498a5674101be5ee9af09cc14612de24ca6ac9c5`. As 17 aprovações foram
revalidadas pelo `approved_decision` nativo contra a main protegida, os objetos
Git imutáveis e os PRs efetivamente integrados pelo administrador; nenhum hash
foi reaprovado ou substituído. O preview completo do Compose mantém os 17 hashes.

## Resultado real no worker autorizado

Chamaram-se os provisioners existentes após revalidar cada aprovação, sem executar
código consumidor, alterar o catálogo de execução ou substituir a imagem ativa.

| Grupo | Resultado observado |
|---|---|
| Connections de teste raw/dbt | 2 testes nativos PASS no worker |
| Pools `casa_inteligente_dlt`/`casa_inteligente_tasks` | 2 provisioners nativos VERIFIED, limites efetivos confirmados |
| Volumes dlt e artefactos | 2 provisioners VERIFIED; escrita/fsync e leitura por processo independente PASS |
| Connections PostgreSQL de negócio | 6 PENDING_CREDENTIALS; as seis roles também não existem no servidor observado |
| Volume OAuth | PENDING_CONTROL na main observada; registo e suporte de mount aninhado preparados neste PR |
| Graph, Microsoft-login e CDN | 3 PENDING_NETWORK_POLICY; registos e resolução pública limitados preparados neste PR |
| Runtime v2 | DRIFT: o worker ainda herda a imagem v1 |

**Seis checks de provisionamento passaram; não são 17 recursos admitidos.** O
catálogo ativo continua associado à versão anterior. Não se alteraram manualmente
estados para VERIFIED, não se fecharam pedidos por aprovação ou por um preview,
e não se declarou concluído o rollout. Os provisioners de Pools são idempotentes;
a disponibilidade continua a ser reavaliada pelo reconciliador.

Nos dois utilizadores de teste, o Hook PostgreSQL oficial abriu a ligação,
permitiu CREATE TABLE no schema próprio dentro de transação posteriormente
revertida e recusou CREATE no schema não autorizado (SQLSTATE 42501). O backend
montado read-only recusou escrita; a credencial da BD de metadados não está
montada no worker. Um IP externo não aprovado foi recusado. Não se executou DDL
nem consultas com dados de negócio. Os pequenos marcadores de persistência são
sintéticos e ficam identificados no recibo para revisão em 14 dias; nada existente
foi eliminado. Não se reiniciou um worker só para repetir esta prova.

## Configuração declarativa preparada

O PR seleciona o candidato no manifesto nativo de oito campos, sem produção.
A versão anterior permanece retida pelos gates até o candidato ter runtime,
autorizações e recursos verificados. O fluxo GitOps existente continua responsável
por drain, staging do worker, reconciliação, publicação e PRE/POST; não há um
segundo mecanismo de deployment ou um ficheiro técnico Airflow editado à mão.

A autoridade central regista as seis referências de credenciais que faltavam,
o volume OAuth e os três endpoints já pedidos/aprovados. Como os valores nativos
das Connections e os nomes físicos dos volumes permanecem iguais, os 17 hashes
não mudam. Aprovação não permite inventar passwords, reutilizar outra identidade
ou atribuir GRANTs de dados a partir do Connection Contract.

O gerador aceita um mount aninhado explicitamente registado dentro do estado do
mesmo projeto. Mantém a rejeição de paths alheios, traversal, duplicação, mounts
privilegiados e opções não autorizadas. O diretório OAuth recebe UID 1000 e modo
0700; o provisioner confirma owner/modo efetivos. A configuração OAuth deve ter
0600. A renovação exige escrita local neste volume, sem escrita remota no OneDrive.

O provisioner de rede existente passa a aceitar um hostname público centralmente
registado em TCP 443, resolve apenas IPv4 unicast global e acrescenta os IPs à
ACL nftables existente do worker. Rejeita respostas privadas, locais, link-local,
CGNAT, multicast, vazias ou excessivas. Não cria proxy, serviço ou exposição de
portas. A ACL é de **IP/porta**, não um isolamento de hostnames HTTP: IPs de CDN
podem ser partilhados e a resolução pode mudar. Os clientes continuam a validar
TLS para o hostname original; os autores são de confiança. A reconciliação
revalida DNS/ACL. Não afirmar funcionamento remoto antes do readback no worker.

## Credenciais e acessos que continuam em falta

Ficheiro privado de entrega, já preparado em modo 0600:

`/home/pmglo/Projects/Airflow-Management/.local/secrets/casa-migration-credentials.pending.json`

Contém apenas os seis nomes/logins esperados e `password: null`. O owner de
PostgreSQL deve entregar credenciais **depois** de criar/habilitar as identidades,
os acessos SQL limitados e as regras mTLS/HBA apropriadas. O onboarding genérico
atual cria bases novas isoladas por ambiente: não o forçar a adotar/migrar as
bases operacionais `casa_tapo` e `acounting` nem executar automaticamente SQL do
consumidor. A autorização de Connection não aprova privilégios SQL.

| secret_ref / conn_id | Login PostgreSQL | Base |
|---|---|---|
| casa_inteligente_recorder_read | casa_migration_recorder_read | casa_tapo |
| casa_inteligente_postgres_raw | casa_migration_raw | casa_tapo |
| casa_inteligente_postgres_dbt | casa_migration_dbt | casa_tapo |
| casa_inteligente_legacy_iot_read | casa_migration_legacy_read | casa_tapo |
| casa_inteligente_eredes_raw | casa_migration_eredes_raw | acounting |
| casa_inteligente_eredes_dbt | casa_migration_eredes_dbt | acounting |

Cada entrada deve manter `conn_type: postgres`, o login indicado e a password
real. Entregar os certificados correspondentes em
`/home/pmglo/Projects/Airflow-Management/.local/secrets/<login>.crt` e
`<login>.key`, chave 0600, assinados pela CA já confiada no PostgreSQL. O Compose
nativo monta-os nos paths SSL dos contratos; não os inserir em Git, issues,
Variables, argumentos de processo ou mensagens. Não substituir a CA existente.

O mecanismo final continua a ser o ficheiro nativo
`.local/secrets/connection-credentials.json`, preservando todas as entradas
anteriores, e o `LocalFilesystemBackend` oficial. O administrador funde as entradas
privadas validadas com `provision_connections.atomic_json` sob o `deploy.lock`
existente; o reconciliador nativo testa o provider antes de publicar cada
Connection e repete a prova no worker. Nunca enviar passwords/certificados pelo
chat. Esta tarefa não gerou passwords fictícias nem alterou roles operacionais.

## OAuth preservado

O perfil existente é
`/home/pmglo/home-infrastructure-airflow/.state/onedrive-ingestion-auth/rclone.conf`.
Foi confirmada a aplicação pública `Airflow-OneDrive-Ingestion`, ID
`f9bd87e8-2a3c-4a46-8657-99bef2ad872b`, sem client secret, com
`Files.Read offline_access`, access token e refresh token presentes, 0700/0600.
Não se copiaram tokens para o Git nem se pediu novo consentimento.

Depois de o fluxo nativo criar/montar o volume
`airflow-management_casa-onedrive-auth`, o administrador entrega **apenas** este
perfil dedicado em
`/opt/airflow/project-state/casa-inteligente/onedrive-auth/rclone.conf`, UID 1000,
0600, através de uma montagem local controlada sem rede. Confirmar previamente
a identidade do volume; não criar uma pasta fallback. Usar o rclone oficial
1.75.2 do runtime v2 para uma prova de autenticação/renovação sem downloads de
originais, publicar apenas o resultado sanitizado. O perfil e a credencial do
coletor E-REDES cloud ficam intocados. A transferência e a prova remota ainda não
foram efetuadas: o volume não está entregue ao worker.

## Ordem de conclusão pelos workflows existentes

1. Integrar a configuração declarativa preparada pelo PR protegido.
2. A exceção v2 proposta segue o contrato central e a aprovação nativa própria.
   É **um pedido novo**, porque imagem/lock/runtime/âmbito diferem da v1; não é
   reaprovado nenhum dos 17 hashes. O risco foi aceite pelo proprietário e
   permanece no [P0 #163](https://github.com/PedroMglo/Airflow-Management/issues/163),
   com expiração proposta até 20-12-2026; o ficheiro de pedido não concede a
   aprovação. `production_allowed` permanece false.
3. Entregar as seis identidades/credenciais/certificados pelo mecanismo acima.
4. Executar os workflows GitOps/reconcile existentes: o staging monta o worker
   e revalida imagem/locks, limites, backend, ACL e volumes antes de publicar o
   novo bundle. Manter as tasks de negócio sem execução.
5. Entregar o perfil OAuth exclusivo e testar autenticação/renovação no worker;
   registar os 17 resultados no catálogo e nos issues somente após observação.

Permanecem NOT_VERIFIED a conectividade das seis identidades novas, os seus testes
SQL negativos, a autenticação OneDrive no worker e o runtime v2 efetivo. A validação
funcional da migração pertence à sessão da Casa. Não houve DAG de negócio, carga
real, ativação de produção, alteração do coletor ou reinício de serviços.
