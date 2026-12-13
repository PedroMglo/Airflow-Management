# Desenvolvimento de pipelines

Manter a aplicação Airflow autónoma em `airflow/`. Usar APIs públicas do SDK
e providers oficiais. Testar reexecução, qualidade e falha antes de publicar
Assets. Os contratos solicitam recursos e o manager verifica as autorizações.
Não guardar credenciais, estados ou resultados no Git. Alterar o standard por PR.

Este âmbito cobre o repositório e o bundle. Selecionar apenas a skill
relevante em `.agents/skills`. Delegar só quando solicitado. O revisor de
conformidade trabalha em leitura. O manager deteta versões, pede aprovação
e publica. Nunca escrever no manager, modificar hooks Git ou alterar assinaturas.

Verificar com `airflow-manager validate` e reportar testes em falta.
O exemplo em `.codex/hooks.json.example` fica inativo. Rever o comando e a
origem do executável antes de integrar manualmente em hooks.json e autorizar.
