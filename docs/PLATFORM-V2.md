# Platform v2 — trabalho em curso

Issues: #70, #73–#78. Esta evolução mantém a stack e a arquitetura oficial-first;
não cria uma nova framework, nem migra a lógica de negócio da Casa Inteligente.

## Primeira etapa: fronteira de origem e validação genérica (#73, #74)

- Vincular cada project_id à origem Git autorizada no catálogo administrativo
  existente, antes de resolver credenciais ou fontes Git.
- Rejeitar JSON administrativo ambíguo e chaves duplicadas no project.yml.
- Exigir Airflow nos componentes; dlt e dbt continuam opcionais.
- Testar estas regras com dois consumidores fictícios, sem consultar dados,
  credenciais, repositórios de negócio ou infraestrutura ativa.
- Declarar o CODEOWNERS do manager. A configuração efetiva de branch
  protection/reviews, o modelo de identidades e os runners ainda exigem
  verificação e aplicação administrativa. O ficheiro sozinho não oferece
  isolamento nem garante aprovação humana.

## Inventário inicial de generalização

| Área | Estado anterior | Trabalho remanescente |
|---|---|---|
| Origem Git | Manifesto determinava a origem, chave/caches resolvidos depois | Binding administrativo explícito; validar e aplicar com testes |
| Compose | Mounts, certificados e pools do primeiro consumidor | Gerar configuração por perfil aprovado |
| Dockerfile | Caminhos de venvs com nome do primeiro consumidor | Runtimes genéricos, migração compatível |
| dbt parse | Perfil de conformidade fixo em config/profiles.yml | Separar validação genérica sem secrets da configuração operacional |
| Testes | Parte da aceitação depende de uma fixture de negócio | Fixtures genéricas independentes, manter provas v1 |
| Connections | Provider PostgreSQL fixo | Reutilizar #21 |
| Deploy | Grupo Celery e drain globais | #75: separar ambientes e reduzir interferência |
| Autoridade GitHub | Operações administrativas usam keyring do owner em jobs privilegiados | #73: separar identidades/runners, validar regras efetivas |

Não remover referências legítimas a consumidores em registos de autorização,
manifestos, perfis aprovados ou evidências históricas. Não alterar dados,
credenciais, branches operacionais ou deployments reais nesta etapa.

## Segundo incremento: validação dbt independente (#74)

O parsing dbt de um candidato gera um perfil descartável a partir do nome
literal de profile declarado em dbt_project.yml e do ambiente autorizado. Usa
o adapter PostgreSQL existente, target lógico correspondente ao ambiente,
credenciais sintéticas e rede desativada. O perfil é eliminado após o comando
nativo dbt parse. A validação não monta config/profiles.yml, certificados nem
secrets reais, nem define variáveis específicas da Casa Inteligente.

Isto não altera o perfil operacional dbt, não provisiona Connections e não
prova conectividade ou permissões SQL. Perfis/targets reais e compatibilidade
com macros específicas necessitam dos testes de integração apropriados antes
de uma promoção. Os testes unitários exercitam perfis genéricos e os argumentos
do container; a validação com Docker/dbt real pertence à aceitação isolada.
