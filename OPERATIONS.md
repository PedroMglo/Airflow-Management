# Operação

## Bootstrap da máquina

Pré-requisitos já presentes: Docker/Compose, Tailscale, PostgreSQL central com
CA local, Git/gh, Python/uv, assinatura YubiKey e gitleaks. Não reinstalar os
serviços existentes. Consultar a governação de armazenamento em sysworkspace.

1. Clonar o gestor privado para `~/Projects/Airflow-Management`; configurar
   `git config core.hooksPath .githooks`. Manter assinatura e hooks ativos.
2. Gerar secrets: `python3 scripts/bootstrap_secrets.py --ca-dir CAMINHO_DA_CA`.
   O CA é usado apenas no host; a chave da CA nunca é montada em containers.
   `.local/` deve ter modo 0700 e ficheiros privados 0600. Não imprimir passwords.
3. Confirmar que `airflow_metadata` ainda não existe e executar uma única vez
   `python3 scripts/provision_database.py`. Recusa contas/bases homónimas; nunca
   usar para alterar passwords existentes. Conta exclusiva: sem superuser,
   createdb, createrole, replication; limite 40 ligações. A base não dá acesso a PUBLIC.
4. Registar `.local/secrets/casa-inteligente-git.pub` como deploy key **read-only**
   no repositório Casa Inteligente. Obter host keys com
   `gh api meta --jq '.ssh_keys[] | "github.com " + .' > .local/secrets/known_hosts`;
   rever a origem/fingerprints. Não usar StrictHostKeyChecking=no.
5. Criar `.local/runtime.env` com `AIRFLOW_HOME=/opt/airflow`,
   `AIRFLOW_CONFIG=/opt/airflow/airflow.cfg`, `DBT_SEND_ANONYMOUS_USAGE_STATS=false`
   e `AIRFLOW__API__BASE_URL=https://NOME_TAILNET:18443`.
6. Reservar este passo à **primeira instalação**, com o SHA consumidor já
   validado e os contratos autorizados. Gerar o índice completo com
   `python3 scripts/generate_release.py --source casa-inteligente=/checkout/revisto --output .local/generated/release`.
   O checkout deve conter o commit fixado no manifesto e o histórico da branch
   autorizada. BuildKit necessita dos contextos nomeados:
   `docker build --build-context project_dependencies=/checkout/revisto/airflow --build-context manager_configuration=.local/generated/release --tag airflow-management:bootstrap --iidfile .local/image.id .`.
   Na instalação existente, usar o workflow GitOps, que reutiliza a imagem
   auditada e prepara automaticamente estes contextos; não refazer o bootstrap.
   Criar `.local/release.env` com `AIRFLOW_RUNTIME_IMAGE=sha256:...` do iidfile
   e `REDIS_IMAGE=redis@sha256:...` do digest da imagem oficial 7.2-bookworm.
7. `docker compose --env-file .local/release.env config --quiet`;
   `docker compose --env-file .local/release.env run --rm --no-deps volume-init`;
   `docker compose --env-file .local/release.env run --rm --no-deps init`.
   Migra só a base Airflow nova e cria o administrador FAB; não imprime password.
8. Só numa instalação nova, preparar metadados Airflow por ambiente com
   `infrastructure/postgres/provision_environment.py` e novos consumidores com
   `infrastructure/postgres/provision_project.py`. Preservar/reutilizar as
   identidades e os backups dos metadados Marquez; a configuração privada do
   servidor é renderizada por `infrastructure/runtime/render_private.py`.
   As Variables dos consumidores são geradas pelo GitOps autorizado.
   A receita inicial específica de conformidade foi arquivada em
   `fixtures/legacy-conformance/`; não é um procedimento executável de onboarding
   ou restauro. Confirmar nomes/destinos antes de qualquer criação e nunca
   recriar identidades/dados existentes.
   `docker compose --env-file .local/release.env up -d --wait --wait-timeout 240`.
   Executar `validate_bundle.py` por `compose exec -T` no DAG processor e worker.
   Validar import errors, Celery ping e saúde do scheduler/triggerer/API.
9. Tailscale Serve e serviço do runner são integração do anfitrião; fontes,
   instalação e rollback ficam em `~/sysworkspace/docs/AIRFLOW-MANAGEMENT.md`.
   O acesso HTTPS continua a exigir login FAB. Password inicial no ficheiro
   privado `.local/secrets/admin-password`; não incluir em chat/Git/logs.

Os scripts não instalam pacotes Python no arranque. Não usar
`_PIP_ADDITIONAL_REQUIREMENTS`, ambiente global ou montar docker.sock.
Volumes novos herdam o owner do diretório /opt/airflow da imagem oficial;
confirmar UID/GID antes do primeiro arranque e ajustar apenas volumes deste stack
se necessário. Não mudar owner/SELinux do PGDATA nem de recursos partilhados.

## CI/CD e futuras releases

`validate.yml` corre em GitHub-hosted runners: catálogo, testes das fronteiras,
compilação, scan de secrets, construção da imagem e verificação dos ambientes.
O repositório é privado; limitar writers a operadores de confiança.

`deploy.yml` é iniciado automaticamente após CI bem-sucedido de um merge na
main, pelo agendamento nativo ou por workflow_dispatch. O deploy, a reconciliação
de recursos e a manutenção usam `airflow-production` para DEV e
`airflow-production-vps` para PRD. Registar a label PRD exclusivamente no
runner da VPS `pedrolabs-prd`. O estado administrativo privado e o acesso ao
PostgreSQL de produção devem estar disponíveis nesse anfitrião antes da promoção.
A API de produção mantém a escuta local em `127.0.0.1:19880` na VPS.

Os workflows usam o UID do runner, proprietário do estado administrativo,
nas imagens GitOps, containers e volumes. Numa execução manual, defina
`AIRFLOW_RUNTIME_UID` com a identidade de destino quando esta difere de `1000`.
Num restauro para um UID diferente, prepare primeiro os volumes e os ficheiros
da cópia com essa identidade e valide o acesso antes da ativação.

O deploy usa a fila nativa e preserva os rollouts em execução. O runner oficial
2.339.0 fica em `.local/runner`, com registo limitado ao gestor. O código de PRs
corre em runners GitHub-hosted e em containers de validação sem secrets, rede ou
socket. A unidade de arranque da conta pertence ao sysworkspace.

A fonte administrativa é `projects/<project_id>.json`, proposta por PR. Depois do
merge, `gitops_deploy.py` lê objetos imutáveis, valida a associação ao runtime e
as aprovações, gera a configuração GitDagBundle e aguarda todos os DagRuns
queued/running. Só depois prepara o snapshot privado da configuração observada
no Docker e recria os cinco componentes Airflow. Revalida SHA, recursos e
identidade do worker antes de restaurar a pausa operacional. PostgreSQL, Redis,
Marquez e volumes existentes não são recriados pelo deployment de um projeto.

Para pedir uma reconciliação: `scripts/deploy.sh` ou
`gh workflow run deploy.yml --repo PedroMglo/Airflow-Management --ref main`.
O comando é assíncrono: confirmar o resultado no workflow e no recibo
`.local/deployments/current.json`. Este é um comprovativo derivado; Git continua
a ser a fonte de verdade. Snapshots de recuperação podem conter configuração
privada e permanecem locais 0600. `cd.sh` e o antigo rollback por cópia de recibos
estão desativados; não existe uma segunda rota de aplicação manual de config.

Atualizações do Airflow/metadata exigem manutenção planeada: backup fresco,
restauro isolado validado, análise de migrações e dependências, nova imagem,
paragem apenas deste stack depois de drenar, `airflow db migrate`, arranque e
validação. O CD normal **não executa migrações**. Não fazer downgrade cego do
schema. O rollback de schema usa recuperação para uma base nova, sem sobrescrever
a base ativa, e exige plano próprio. PostgreSQL central permanece em execução.

Regenerar locks por versão estável revista, com uv e `--generate-hashes`, Python
3.12 e constraint local `runtime/constraints-3.12.txt` para Airflow. Fixar também
o digest da imagem base, rever diff/hashes e guardar `runtime/sources.json`.
O adapter Python oficial dbt-postgres é instalado no venv pelo lock, sem downloads
de drivers em runtime. Confirmar PostgreSQL mTLS via `dbt debug` técnico.
Não ativar DBT_ALLOW_EXPERIMENTAL_ADAPTERS: o PostgreSQL de dbt 2.0.19 é experimental.

## Rollback

Propor um PR que reponha o `commit_sha` previamente aprovado no manifesto
`projects/<project_id>.json`. Após merge, o workflow GitOps valida a associação
código/runtime/recursos e aguarda drain antes da promoção. Conservar commits e
imagens enquanto necessários a execuções anteriores. Os scripts manuais antigos
não são o procedimento de rollback; ver [o fluxo vigente](docs/GITOPS-DEPLOYMENT.md).
O rollback de código não reverte dados, schemas ou checkpoints. Uma versão antiga
incompatível exige um plano de recuperação próprio. Nunca force-push, `down -v`,
prune ou restart do PostgreSQL para fazer rollback de código.

## Janela Airflow para backup de um projeto

Para uma janela de manutenção autorizada, chamar o gestor no anfitrião com a
identidade que gere o estado do ambiente. Usar o SHA completo do recibo de
deployment e o mesmo `operation-id` (32 dígitos hexadecimais) nas três ações.

```sh
python3 scripts/project_maintenance.py enter "$PROJECT" --environment dev --release "$SHA" --operation-id "$OPERATION"
python3 scripts/project_maintenance.py check "$PROJECT" --environment dev --release "$SHA" --operation-id "$OPERATION"
python3 scripts/project_maintenance.py leave "$PROJECT" --environment dev --release "$SHA" --operation-id "$OPERATION"
```

`enter` exige o inventário exato do recibo e ausência de DagRuns ativos ou em
fila. Guarda as pausas, pausa os DAGs desse projeto pela API pública e fecha a
admissão de tasks no worker. `check` confirma a identidade da janela, o SHA, as
pausas e a ausência de novos runs antes de publicar o arquivo. O deployment do
ambiente aguarda enquanto houver uma janela por fechar.

O procedimento de backup do projeto coordena as escritas externas, a captura e
o restauro dos serviços. Chamar `leave` depois de os serviços estarem saudáveis.
Repetir a ação com o mesmo identificador após uma interrupção. `leave` repõe as
pausas registadas ou devolve `absent` se a operação nunca adquiriu a janela. A
opção `prd` seleciona o recibo e a API de produção.

## Secrets, renovação e backup

Ficheiros montados read-only em `/run/airflow-secrets`; o entrypoint lê-os em
runtime, sem valores em Dockerfile/Compose/Git. Connections Git usam o backend
oficial LocalFilesystemBackend. A configuração versionada contém referências,
não credenciais. O perfil dbt é apenas template; não concede permissões de negócio.
O workload sintético usa Connections e roles próprias de raw/dbt, sem acesso aos
metadados Airflow. Projetos futuros recebem identidades/destinos próprios antes
de executar dados; aprovar uma Connection não concede privilégios PostgreSQL.

### Recuperação verificada e limites históricos

`docs/evidence/METADATA-RESTORE.json` regista o teste real de 13-12-2026:
`pg_dump --format=custom --no-owner --no-acl --serializable-deferrable` com mTLS
e a role de cada base, arquivos privados 0600 em `.local/backups/<timestamp>/`,
listagem nativa `pg_restore --list` e restauro com `--exit-on-error` em bases novas
de uma fixture PostgreSQL 18.7 sem rede. A fixture usa a imagem instalada por
digest, UID postgres, capabilities removidas, rootfs readonly, tmpfs e limites;
não monta credenciais nem bases ativas. Usar o socket padrão da imagem durante
o bootstrap. Os dumps entram por stdin de `docker exec -i`, não por um mount do
diretório de secrets. A fixture foi parada após confronto das contagens.

O ensaio inicial acima não certificava owners/GRANTs, secrets, certificados ou
estado dlt. Foi complementado pelo [procedimento completo delimitado](docs/PLATFORM-RECOVERY.md)
e pela [prova](docs/evidence/PLATFORM-RECOVERY.json): três bases, quatro roles,
owners/ACLs, secrets e checkpoint restaurados em fixture, com cópia cifrada num
SSD independente. Custódia da chave fora do NVMe e cold-start completo continuam
por demonstrar. Nunca restaurar por cima de uma base ativa.

Renovar o certificado de cliente antes de 365 dias, emitido pela CA já existente;
validar CN=airflow_metadata e cadeia, substituir apenas os ficheiros desta aplicação
e recriar os containers Airflow após drain. Nunca rodar a CA ou roles de terceiros.
Rotação da deploy key: registar chave read-only nova, validar clone, substituir
referência e revogar a antiga após confirmar que nenhum run depende dela.
Passwords FAB rodam pelo mecanismo oficial FAB, não pela alteração do ficheiro
de bootstrap (só usado na primeira criação). Fernet/JWT seguem o procedimento
oficial Airflow; preservar chaves antigas até terminar a rotação e runs em curso.

Postgres-ops inclui bases descobertas dinamicamente no backup cifrado; verificar
recibo novo antes de afirmar proteção de `airflow_metadata`. Existe agora uma cópia cifrada no SSD independente validado; não é offsite.
Backups e secrets apenas no mesmo NVMe não protegem contra perda do host. Custódia independente da chave de recuperação/CA/secrets
é necessária, através do mecanismo privado do proprietário. Não exportar cofres.
Logs persistem em volume; rever retenção após 30 dias, sem eliminação automática.

## dlt: operação e recuperação

Runtime por projeto em `/opt/airflow/runtimes/<id>-dlt`, com `dlt[postgres]` fixado
e sem DuckDB. Não executar `dlt deploy`, dashboard ou scheduler dlt. Airflow é o
único orquestrador. `DLT_DATA_DIR` fica no volume próprio do worker; nunca no Git.
A Casa Inteligente tem volume `casa-dlt-state` e pool `casa_inteligente_dlt` (1 slot).
Não ampliar paralelismo da mesma pipeline sem rever os mecanismos oficiais.

Na task, usar cwd no dlt/ ou DLT_PROJECT_DIR explícito antes de importar dlt;
DLT_CONFIG_FOLDER=.dlt garante a descoberta de config.toml. Secrets.toml está
ignorado no template; preferir environment/provider oficial no processo da task.
Não injetar credenciais de negócio no código dos DAGs nem no catálogo.

Preservar pipeline_name/dataset/destino e restore_from_destination=true. Após
falha, retomar pacotes pendentes com o working_dir original; se for perdido,
recuperar o estado oficial do destino numa área nova e rever o checkpoint.
Idempotência exige cursor e chave/disposição adequados, não apenas retries.
Backup consistente inclui estado/pacotes locais e PostgreSQL. Um revert de código
não recua dados ou checkpoints. Nunca usar drop/full_refresh/reset como rollback.

O DAG vigente é `casa-inteligente.energy.conformance`, manual, pausado e opt-in
(`execute_conformance=true`). O antigo smoke foi substituído; usar
`tests/airflow_reference.py` para a verificação técnica pela API nativa. A referência
executa exclusivamente dados sintéticos e mantém os artefactos por run. Consultar
[as evidências reais](docs/evidence/AIRFLOW-REFERENCE-E2E.json) e
[o relatório de readiness](docs/READINESS.md).
