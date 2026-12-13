# Operação, lineage e diagnóstico

## Saúde e logs

Usar os health checks oficiais no Compose e a API pública Airflow, sem queries
dos DAGs aos metadados. `docker compose --env-file .local/release.env ps` mostra
os componentes do stack. `docker stats --no-stream` dá uma amostra de recursos;
não substitui um histórico nem constitui um teste de capacidade. PostgreSQL
central permanece sob a sua gestão existente. Não instalar outra stack de métricas.

Logs de tasks são os nativos do Airflow, persistidos em volume, correlacionados
por DAG/run/task/tentativa. dlt regista pipeline/load IDs/contagens; dbt conserva
invocation ID e artefactos oficiais por run. Não usar XCom para datasets, nem
imprimir DSNs, passwords, payloads privados ou dumps de contextos completos.
Os logs Docker rodam por `json-file` em 10 MiB × três ficheiros por container.
Logs/artefactos persistentes têm revisão de retenção aos 30 dias, conservando
os necessários a diagnóstico e recuperação. Não existe eliminação automática
dos volumes, logs antigos ou dados nesta fase; acompanhar o espaço e autorizar
uma lista concreta antes de eliminar. O metadata cleanup requer manutenção
planeada com ferramentas Airflow oficiais e backup, não queries ad hoc em DAGs.

O canal escolhido é Gmail STARTTLS, pelo provider SMTP oficial já fixado. O teste
técnico teve receção confirmada pelo proprietário. A política central acrescenta
um SmtpNotifier de falha terminal do DAG, sincronizando o indicador público do SDK
quando a Cluster Policy é aplicada depois da construção do DAG. Não notifica cada
retry. A credencial fica no ficheiro privado 0600 platform-smtp.json e no backend
de environment oficial dos processos de controlo, sem mount/env no worker. O
notifier usa timeout 10 s e zero retries de transporte. A [verificação de privacidade](evidence/SMTP-PRIVACY.json)
confirmou zero ocorrências da nova credencial no Git, logs e lineage. Nunca repetir uma ingestão
concluída para reenviar um alerta.

Os workflows existentes reconciliam health checks/recursos e falhas de deployment
em Issues nativas, com um email por incidência aberta e fecho após recuperação.
Falha de envio mantém alert:pending; a próxima reconciliação tenta o mesmo incidente.
O teste real parou brevemente apenas Marquez, verificou deduplicação e recuperou
sem tasks de dados. O teste de deployment simulou explicitamente a falha; não é
uma alegação de rollout falhado real. Ver [health](evidence/HEALTH-ALERT.json),
[deployment](evidence/DEPLOYMENT-ALERT.json) e [SMTP](evidence/SMTP-ALERTS.json).

Falha do canal foi testada com DAG.test nativo numa fixture sem rede/credenciais:
notifier recebeu ConnectionRefused e o DAG permaneceu failed. Alterações manuais
de estado não executam callbacks; a reconciliação de infraestrutura não substitui
esse callback nem garante alerta de toda a falha possível dentro de código futuro.
Callbacks de DAG não têm replay durável de email. Falhas de transporte lineage são
visíveis nos logs oficiais; a indisponibilidade do backend é coberta pelo health
check. Cron Actions é best effort e não constitui monitorização contínua/HA.

## Lineage e privacidade

Airflow usa provider OpenLineage oficial; dbt usa integração oficial e os seus
artefactos. O adaptador dlt mínimo usa o cliente público para datasets conhecidos,
sem catálogo ou storage próprios. A fonte sintética e o destino físico são
explícitos. Todos os observadores PostgreSQL usam `postgres://postgres:5432` e
`database.schema.table`. O nome `postgres` é o alias canónico autorizado, não
um hostname alternativo emitido por cada componente.

Marquez usa metadados PostgreSQL próprios, health check e imagens fixadas.
API/admin são internos; a Web está em `127.0.0.1:18730`. Não expor sem uma
camada autenticada revista. O grafo verificado liga source→dlt→raw→dbt→mart e
os eventos filhos referenciam os IDs das tasks Airflow. A cobertura de colunas
é parcial e está descrita em [OPENLINEAGE-E2E.json](evidence/OPENLINEAGE-E2E.json).
SQL/source code facets foram excluídas nas integrações; a inspeção dos eventos
regista precisamente as facets/credenciais verificadas, sem alegar uma garantia
universal sobre qualquer código futuro de consumidores.

## Backend indisponível e recuperação

A configuração oficial CompositeTransport escreve primeiro com FileTransport
em volume persistente e tenta HTTP com timeout/retry limitados. Erros de emissão
são observáveis nos logs; o sucesso dos dados não é revertido nem repetido para
voltar a emitir lineage. A integração async_http experimental não foi ativada.

1. Verificar saúde do Marquez/PostgreSQL e os logs oficiais. Comparar runs/IDs e
   o período de indisponibilidade, preservando os ficheiros originais de eventos.
2. Recuperar apenas os componentes deste stack que falharam; não reiniciar
   PostgreSQL partilhado nem limpar dados, checkpoints, logs ou pacotes dlt.
3. Selecionar explicitamente os `event-*.json` afetados no volume de lineage e
   reenviá-los por POST para o endpoint oficial `/api/v1/lineage`, dentro da rede
   privada autorizada. Manter integralmente run IDs, eventTime e payload; não
   criar IDs novos, não reexecutar a task e não emitir uma relação inventada.
4. Confirmar aceitação HTTP e consultar o run/grafo no backend, incluindo o
   estado terminal e parent IDs. Conservar recibos/ficheiros até revisão.

O ensaio real reenviou 36 eventos, todos com HTTP 201, sem repetir ingestão:
[LINEAGE-OUTAGE.json](evidence/LINEAGE-OUTAGE.json). Este procedimento é explícito;
não há promessa de entrega automática após outage, fila própria ou replay
indiscriminado de todos os ficheiros. O FileTransport não recupera um evento que
nunca chegou a ser persistido; disco cheio ou perda do volume precisam de
diagnóstico próprio e não estão cobertos por essa evidência.

## DAG ou deployment pendente

Consultar o workflow, a issue/PR ligado e o estado efetivo do recurso. Tags
`:pending` são apresentação; o gate lê hashes/status/expiração e identidade do
worker. Falta de credenciais ou conectividade mantém a mesma autorização pendente,
sem novo pedido para conteúdo inalterado. A recuperação revalida o recurso,
atualiza o DAG pela CLI oficial e conserva a pausa pretendida. Nunca retirar
um gate, aumentar Pools de pendência ou marcar tasks de dados como sucesso para
contornar uma falha. Um trigger manual pode ficar queued, mas não recebe
autorização para executar. Código arbitrário de autores não confiáveis continua
fora do modelo de confiança desta instalação.
