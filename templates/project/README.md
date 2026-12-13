# Projeto de engenharia de dados

O bundle versionado vive em [airflow/](airflow/README.md). Outras aplicações
podem coexistir no repositório, desde que o bundle não dependa delas.

Desenvolver em `air-dev` e promover para `main` por PR explícito. Confirmar o
ambiente em `airflow/project.yml` em cada branch. O manager seleciona o SHA,
valida a origem e os recursos e controla a promoção. Atualizar este README
com o objetivo, o responsável e os contactos operacionais do projeto.

## Contratos

Os exemplos de [contract-examples/](contract-examples/) têm os campos fixos
inicializados a null. Copiar apenas o necessário, mantendo os campos opcionais
e preenchendo a justificação em português.

| Exemplo | Destino em airflow/contracts |
|---|---|
| connection.yml.example | `connections/<conn_id>.yml` |
| runtime.yml.example | `runtimes/<id>.yml` |
| resource.yml.example | `resources/<id>.yml` |
| access.yml.example | `access/<id>.yml` |

Nunca preencher passwords. Usar referências administrativas a credenciais.
Exceções de segurança pertencem exclusivamente ao manager. A aprovação exige
revisão administrativa do conteúdo e do âmbito. O workflow local só verifica
sintaxe e segredos. A conformidade é decidida pelo manager.
