# PROJECT — integração Airflow

Esqueleto sem lógica de negócio. Substituir PROJECT pelo ID Python/SQL e runtime
revistos. Manter DAGs apenas como orquestração; ingestão em dlt/, transformações
SQL em dbt/, outros scripts em scripts/. Dlt carrega raw; dbt transforma camadas
seguintes. GitDagBundle inclui a raiz airflow/ completa. Config e estado seguem
dlt/README.md. Não colocar secrets ou checkpoints no Git. Registar o SHA desta
branch órfã e o hash dos requisitos no catálogo do Airflow-Management; validar e
promover pelo workflow central. Nenhum serviço ou scheduler dlt separado.
