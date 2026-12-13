# Baseline observada — 12-12-2026

Manager: main c96bec0f3c900004b46fb5a4d6ca5a18ce178817, privado. Alteração local
prévia preservada em scripts/validate_dbt_connection.py. Host: oito commits locais
anteriores preservados; três fontes de integração Airflow staged com commit
assinatura pendente. Consumidor airflow: d649238ff13f18c913416afd6364566b8d7d7aef,
árvore independente; branch operacional/checkout original não alterados.

Airflow3.4.1 / SDK1.4.1 / Python3.12.13; providers standard1.22.1, Git1.1.0,
Celery4.0.1, FAB3.12.0, OpenLineage2.21.2; cliente OL1.55.0 instalado.
dlt OSS1.33.0; dbt Core1.12.8 e postgres1.11.0 isolados. dbt2.0.19 foi
excluído na validação anterior por adapter PostgreSQL experimental. PostgreSQL18.7.

Seis containers Airflow saudáveis: API, scheduler, DAG processor, worker,
triggerer e Redis7.2.17. API127.0.0.1:18880, Tailscale privado18443. Base e role
Airflow próprias, SCRAM/mTLS verify-full; oito ligações na amostra. Postgres
central saudável sem restart; restantes workloads existentes preservados.
Networks control(internal), egress e rede PostgreSQL externa existente. Volumes
bundles, logs, redis e casa-dlt-state; worker recebe o bundle completo versionado.
Somatório indicativo Airflow/Redis ~1.35GiB RAM na amostra; não é pico sob carga.
Host30GiB RAM,18GiB disponíveis, NVMe297GiB livres. Fixture PostgreSQL de teste
anterior ativo com network none/tmpfs, não confundir com dados de produção.

Teste nativo anterior: infrastructure_validation_20261212T235019Z, duas tasks
success à primeira tentativa, bundle d649238. dbt parse e ligação mTLS passaram.
CI49040996248 passou runtime e teste dlt PostgreSQL sintético incremental/recovery.

Lacunas: sem manifesto/schema, cluster policies, gates adversariais ou aprovação
por runtime; main sem proteção; DAG hardcode de paths; broad shared mount de
secrets e identidade técnica de metadados reutilizada no perfil dbt; ausência de
roles consumidoras, lineage/transporte/Marquez, alertas, retenção task logs e
artefactos dbt persistentes. Rollback/CD preparados mas não demonstrados.
Documentação de validação inicial desatualizada; não constitui aceitação final.

Não foram capturados valores de secrets, ambientes completos, payloads, perfis
ou inventário recursivo do host. Dados e credenciais permanecem privados.
