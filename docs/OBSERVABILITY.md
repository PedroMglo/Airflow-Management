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

## Diagnóstico de publicação de produtos

1. Conferir a origem e o intervalo do run. Para dlt, comparar o cursor, os IDs
   dos loads e as chaves naturais antes de qualquer reprocessamento. Um load
   concluído pode ter avançado o cursor mesmo quando uma verificação dbt posterior
   falhou. Manter o estado do pipeline. Reprocessar um intervalo histórico com
   `initial_value` e `end_value` explícitos e validar o intervalo semiaberto,
   a chave de merge e o cursor persistido. Serializar escritas no mesmo estado.
2. Quando a origem exige freshness, executar `dbt source freshness` antes de
   `dbt build`. Conferir `sources.json` e `run_results.json` da mesma execução.
   Um erro em qualquer etapa deve impedir o outlet. Ajustar o limite ao SLA e
   à semântica do timestamp. Um backfill antigo não atesta freshness atual.
3. Na versão ensaiada do dbt Core (1.12.8), modelos incrementais com contrato
   ativo exigem `on_schema_change: fail` ou `append_new_columns`. Escolher
   `fail` até rever o impacto. Testar alterações aditivas em raw separadamente
   do contrato exposto. Verificar granularidade, unique_key, unicidade, nulidade
   e relações. Para dimensões SCD2, comparar a versão anterior fechada e a única
   versão corrente por chave. Não reescrever histórico por omissão.
4. Publicar o Asset numa task dependente do sucesso de todas as verificações.
   Confirmar os eventos produzidos e o respetivo run no Airflow. Repetir uma
   carga idempotente pode emitir outro evento. Os consumidores devem reconhecer
   a chave lógica da partição e a versão do produto. Manter dados fora de XCom.

### Reproduzir o ensaio sintético

O ensaio é opcional e separado do CI unitário. Usar um container descartável
sem rede externa, utilizador não root registado, sem capabilities, raiz em
leitura, /tmp em tmpfs e sem ficheiros, credenciais ou volumes da instalação.
Não usar um AIRFLOW_HOME existente. Reservar 2 CPU e 2 GiB para reproduzir
a amostra. Disponibilizar Python 3.12 com Airflow 3.4.1 e os binários do
PostgreSQL 18 no PATH. Montar só os dois ficheiros de teste
[product_acceptance.py](../tests/product_acceptance.py) e
[product_ingest.py](../tests/product_ingest.py) juntos em /fixture/dags.

Disponibilizar as bibliotecas em diretórios separados de site-packages para
o mesmo Python. Usar o runtime auditado dbt Core 1.12.8 com dbt-postgres 1.11.0
e openlineage-dbt 1.55.0, e dlt 1.33.0 com PostgreSQL. Rever o bloqueio de
dependências e o prazo da exceção de conformidade antes de repetir. O processo
dlt exige simplejson e verifica a ausência de orjson nos módulos carregados.

Dentro desta fixture com metadados SQLite novos, executar

```sh
set -eu
export HOME=/tmp AIRFLOW_HOME=/tmp/fixture-airflow
export AIRFLOW__CORE__DAGS_FOLDER=/fixture/dags AIRFLOW__CORE__LOAD_EXAMPLES=False
export DISPOSABLE_PRODUCTS=true DLT_LIB=/dltlibs DBT_LIB=/dbtlibs
export AIRFLOW__OPENLINEAGE__DISABLED=False
export AIRFLOW__OPENLINEAGE__NAMESPACE=fixture-development
export AIRFLOW__OPENLINEAGE__TRANSPORT='{"type":"file","log_file_path":"/tmp/airflow-events.jsonl","append":true}'
cd /tmp
python -m airflow db migrate
python -m airflow dags reserialize
python /fixture/dags/product_acceptance.py
```

Repetir num segundo container vazio com `fixture-production`. O listener do
Airflow escreve eventos locais. A macro oficial `lineage_parent_id` fornece a
identidade da task de build. O cliente dbt-ol 1.55.0 atribui ao job dbt-run
o namespace do pai e aos modelos o namespace explícito do ambiente e projeto.
O ensaio compara os IDs e os nomes em toda a cadeia, incluindo o COMPLETE do
Airflow. O evento de ingestão pertence à task que invoca dlt. Não atribuir
lineage interno a dlt sem um evento próprio.

O transporte composto do cliente dbt grava em ficheiro e tenta publicar num
endpoint de loopback indisponível. O teste exige recusa HTTP e verifica que
`dbt-ol send-events` preserva os tempos de escrita da ingestão e dos artefactos. Este comando pode gerar novos
IDs. Para recuperar eventos já emitidos usar o procedimento de reenvio dos
originais descrito acima. As tarefas de freshness e de qualidade falham de
propósito uma vez por fonte. O script valida a causa nos artefactos dbt e
termina com código zero apenas se a matriz completa passar.

## Diagnóstico manual Platform Maintenance

O workflow manual [Platform Maintenance](../.github/workflows/platform-maintenance.yml)
é manual em main protegida. A opção padrão `repository` corre em ubuntu-latest
com permissões de leitura. Mostra PRs integrados cuja branch local ao repositório
conserva o mesmo SHA, não está protegida e não tem PR aberto, e PRs abertos sem
atualização há 30 dias. Agrupa pedidos por ambiente, projeto, tipo, identidade
e hash. Uma referência antiga pode continuar a ser necessária para rollback.
O diagnóstico nunca remove branches ou recursos nem altera os pedidos.

A opção `installation` requer o runner administrativo da instalação. O resumo
agrega saúde e recursos DEV/conformidade, validade dos certificados .crt locais,
capacidade livre do filesystem do estado e integridade do ciphertext do último
backup local. Não imprime nomes de identidades, mensagens de providers, paths
privados ou credenciais. Por defeito só apresenta resultados. Ativar
`report_incident` explicitamente para reconciliar uma única incidência de
manutenção num job separado do GitHub. Este recebe apenas códigos fechados,
sem SMTP. Só PASS confirmado encerra a incidência. Uma interrupção sem
resultado mantém o estado anterior.

- Qualquer resultado diferente de PASS exige revisão e termina o job com erro.
  WARNING em certificados indica validade restante de até 30 dias. Confirmar
  a cadeia, o nome e a rotação separadamente. NOT_VERIFIED exige verificar os
  inputs e a disponibilidade das ferramentas no runner.
- Uma captura parcial ou um hash divergente impede a confirmação do backup.
  Rever o recibo privado, confirmar a cópia externa e seguir o
  [procedimento de recuperação](PLATFORM-RECOVERY.md). Um hash local pode ser
  alterado por quem controla o disco. Não prova autenticidade ou recuperabilidade.
- Confirmar o espaço do data root Docker e a ocupação externa separadamente.
  Não apagar dados para corrigir o alerta. Para testar uma mudança de máquina
  usar o [plano sem escrita](PORTABILITY.md).

O ciclo automático de incidentes existente continua independente do diagnóstico.
A leitura de issues percorre páginas até encontrar o incidente da automação ou
de um administrador. Um marcador publicado por outro utilizador é ignorado.
