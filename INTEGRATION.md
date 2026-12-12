# Integrar projetos

1. Criar uma branch órfã `airflow` num worktree independente. Não mudar branches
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
