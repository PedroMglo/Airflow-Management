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

GOAL v1: owner manager + consumidor Casa Inteligente; contratos, authorizations,
locks, imagens ativas e rollback T1. Metadata Marquez em base própria T1, sem
recriar PostgreSQL; UI oficial sem dados próprios. Novos pulls Marquez/API/web
são artefactos oficiais fixados; revisão após14 dias, sem prune. Ambiente
.local/tools T1 interno, lock de ferramentas próprio, sem pacotes globais.
Artefactos dbt/lineage em volume próprio por projeto/run,30 dias solicitados,
preservados quando necessários a replay/rollback. Estado dlt nunca é cache
eliminável por nome. Novos fixtures de teste identificados, sem dados reais.

Native network control: official Debian image plus nftables, project-local build,
T1 immutable control-image digest/package receipt. One-shot NET_ADMIN container
joins only the target worker network namespace, no host network/PID/filesystems,
Docker socket, project source or secrets. No new daemon/service; workers retain
cap_drop ALL. Test fixtures use their own network namespaces, never the host
firewall. Retain active/rollback control images; no prune or automatic deletion.
