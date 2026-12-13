# Template de onboarding

Copiar `airflow/`, `.github/` e `.gitignore` para a branch dedicada do consumidor. Substituir os
identificadores de exemplo, selecionar os componentes necessários e remover
pastas dlt/dbt quando estiverem inativos. Os diretórios vazios usam `.gitkeep`.

## Contratos de recursos

Os quatro exemplos em [contract-examples/](contract-examples/) têm os campos
fixos do contrato v1, inicialmente com `null`. São fichas por preencher, não
pedidos válidos. Copiar apenas o exemplo necessário para o destino indicado:

| Contrato | Exemplo | Destino no consumidor |
|---|---|---|
| Connection | `connection.yml.example` | `airflow/contracts/connections/<conn_id>.yml` |
| Runtime | `runtime.yml.example` | `airflow/contracts/runtimes/<id>.yml` |
| Resource | `resource.yml.example` | `airflow/contracts/resources/<id>.yml` |
| Access | `access.yml.example` | `airflow/contracts/access/<id>.yml` |

Preencher todos os campos aplicáveis e conservar `null` nos restantes.
`request.project_id` é a identidade estável do projeto; `required_by` lista os
DAG IDs dependentes; `justification` deve explicar a finalidade em português.
`connection.password` permanece obrigatoriamente `null`. Credenciais nunca
entram no Git. A antiga localização `airflow/connections/` só é aceite para
compatibilidade; novos projetos usam `airflow/contracts/connections/`.

Security Exception é exclusivamente administrativo: o exemplo está em
[../manager/security_exception.yml.example](../manager/security_exception.yml.example),
não deve ser copiado para um consumidor.

## Deployment

O [manifesto de deployment](../deployment.json.example) pertence ao manager:
`projects/<project_id>.json`. Contém exatamente os oito campos administrativos
previstos, incluindo `project_id` e o SHA completo do commit de origem.
Não contém a configuração técnica do Airflow nem concede recursos.

Os JSON Schemas de validação estão em [../../contracts/v1/](../../contracts/v1/).
A descoberta abre ou reutiliza o issue do pedido e prepara um PR de autorização.
O issue mostra o contrato uma vez; o administrador decide através do merge do
PR revisto. Uma mensagem `/approve` não provisiona recursos diretamente.
