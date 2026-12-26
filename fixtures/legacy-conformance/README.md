# Baseline histórica de conformidade

Receita e fragmento HBA da instalação sintética inicial, preservados como
referência histórica. Não executar, importar ou usar no onboarding corrente.
O ficheiro Python tem extensão `.txt` para não ser confundido com código ativo.

O onboarding usa os provisioners genéricos em `infrastructure/postgres/` e os
contratos/autorizações centrais. A configuração existente no PGDATA mantém-se;
não houve reload, remoção de roles, dados, regras HBA ou alteração de serviços.
A inspeção dos mounts confirmou que o PostgreSQL não monta estes ficheiros-fonte.

As exceções de segurança históricas da Casa Inteligente retiradas do catálogo
ativo estão em `security-exceptions/`. Mantêm os bytes e identificadores originais
como fixtures de regressão; não são descobertas pelo manager nem autorizam um
novo deployment. Os registos de aprovação e auditoria imutáveis permanecem no
histórico administrativo. Não remontar volumes nem executar os ensaios legados
contra os ambientes DEV/PRD atuais.
