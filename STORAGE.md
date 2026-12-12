# Armazenamento

Owner: Airflow-Management (PedroMglo). Apenas disco interno; nenhum fallback externo.
T1: catálogo, locks, commits/imagens de releases ativas e anteriores, deploy keys,
CA/certificados, secrets e metadados. T2: build intermediário e bundles obtidos de
commits publicados, conservados enquanto referenciados por DagRuns/release.
Volumes Compose nomeados guardam logs e caches Git oficiais. Docker em
/var/lib/docker; ficheiros privados em .local/ (0700/0600), nunca no Git.
Locks: flock .local/deploy.lock serializa promoções; GitDagBundle usa os seus
locks nativos. Não partilhar caches mutáveis com outros domínios.
Retenção: conservar releases necessárias a reruns e rollback; rever logs após
30 dias e artefactos de build após 14 dias, sem eliminação automática.
Não executar prune, down -v ou clean. Eliminação exige lista e autorização.
Backup: base airflow_metadata abrangida pelo inventário dinâmico postgres-ops;
secrets precisam de custódia privada independente. Não declarar DR validado sem
backup e restauro isolado; o SSD externo atualmente indisponível limita offsite.

Estado dlt: volume casa-dlt-state, T1, owner Casa Inteligente; checkpoints, schemas,
traces e pacotes pendentes são protegidos. Não inferir que são cache regenerável.
O backup/recuperação deve coordenar estado local e tabelas de metadata dlt no raw.
Teste dlt usa container PostgreSQL temporário, network none, PGDATA tmpfs e dados
sintéticos; só esse fixture pode ser removido pelo teste. Sem DuckDB ou outros
serviços de ingestão. Ambiente local .local/dlt-validate é T1 de validação/offline;
referência gerada por dlt init está ignorada e não é publicada nem executada.
