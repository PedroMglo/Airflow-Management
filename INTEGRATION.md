# Integrar projetos

1. Usar `templates/consumer/` como esqueleto revisto, substituindo PROJECT pelo
   ID do projeto e conservando `dlt/.dlt/config.toml`, sources/ e pipelines/.
   Não copiar o DAG smoke da Casa Inteligente como pipeline de negócio.
   Criar uma branch órfã `airflow` num worktree independente. Não mudar branches
   ativas ou copiar código existente. Guardar apenas a raiz `airflow/` com DAGs,
   scripts, esqueleto dbt, requirements e README; `.gitignore` na raiz. Pastas vazias
   usam `.gitkeep`. A Casa Inteligente é o exemplo inicial em
   `PedroMglo/home-infrastructure`, branch `airflow`.
2. Manter a lógica de negócio exclusivamente no repositório do projeto. Extração,
   ingestão e indexação futuras devem usar a PIF autorizada; nunca modificar a PIF
   ou desenvolver contornos no gestor. Esta fase não cria pipelines nem modelos.
3. Publicar commit assinado da branch e criar uma deploy key SSH só de leitura,
   distinta por projeto. Referenciar a chave pelo backend de secrets oficial.
4. Acrescentar ao catálogo um ID único, URL sem credenciais, branch, SHA completo,
   `subdir=airflow`, git_conn_id, hash SHA-256 de requirements e runtime próprio.
   Guardar também o SHA anterior via histórico Git. Recusar refs mutáveis e
   bundles que só incluam `airflow/dags`, pois excluiriam os scripts e dbt.
5. Preparar um venv/runtime fixado para as dependências do projeto na imagem de
   workers. Não instalar requirements automaticamente a partir de código Git.
   Para novos adapters usar os oficiais e testar com a versão dbt escolhida.
   Acrescentar perfis/identidades próprios com privilégio mínimo; sem secrets no Git.
6. Validar catálogo, estrutura, hash de requirements, imports DAGs, `dbt parse`
   e obtenção do commit pelo GitDagBundle real, tanto no processor como no worker.
   Para projetos com DAGs validar também imports e uma execução técnica isolada.
   Escrever outputs dbt em diretório gravável específico do run, fora do bundle.
7. Promover o catálogo em commit revisto; aguardar CI do SHA exato e acionar
   `Deploy reviewed release` em main. O deployment fixa imagem e bundles; não
   ativa novas schedules automaticamente. Rever o estado de pausa no Airflow.
8. Fazer rollback por SHA de release anterior e imagem compatível, conservando
   versões necessárias a reruns. Não reescrever histórico ou remover commits
   ainda referenciados. Documentar owner, retenção e recuperação do projeto.

DAGs futuros podem usar `Path(__file__).resolve().parents[1]` como raiz `airflow/`
se estiverem diretamente em `dags/`. Usar operadores oficiais (por exemplo
BashOperator com cwd/path explícito para o venv dbt) antes de adicionar frameworks
ou operadores terceiros. Não incluir pipelines fictícias para preencher a UI.

## dlt OSS

O template tem exatamente as raízes dags/, scripts/, dlt/ e dbt/. A convenção
oficial confirmada com dlt init é `.dlt/config.toml` e secrets.toml local; os
subdiretórios sources/ e pipelines/ são apenas organização Python do consumidor.
Não criar `dlt/__init__.py` na raiz que poderia confundir imports da biblioteca.

Cada projeto declara no catálogo dlt_runtime, dlt_state_dir e dlt_pool. Preparar
venv imutável, volume persistente próprio e pool de um slot; não instalar nada
no arranque das tasks. No processo da task, antes do primeiro import dlt, definir
DLT_PROJECT_DIR para o `dlt/` do bundle versionado, DLT_CONFIG_FOLDER=.dlt e
DLT_DATA_DIR para o volume do projeto. Evitar variáveis globais que apontem para
uma versão móvel do Git. Credentials só por ambiente ou providers oficiais,
no processo autorizado; nenhuma identidade de negócio é criada nesta fase.

Pipeline_name e dataset devem ser estáveis, prefixados pelo projeto. Dlt carrega
raw e guarda estado/metadata oficiais no destino; dbt transforma raw em staging,
intermediate e marts. Usar incremental + keys/write_disposition adequados para
idempotência. Serializar acesso ao mesmo working_dir/pipeline com pool e
max_active_runs=1; não partilhar estado com dev nem apagar pendências em retries.

Os testes do gestor usam um PostgreSQL novo, sem rede/portas, com dados sintéticos
para provar merge incremental, repetição sem duplicação, falha/retry e restauro
a partir do estado do destino. Não são uma fonte ou integração de negócio.
