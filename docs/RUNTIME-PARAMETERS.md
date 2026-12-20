# Parâmetros da Variable runtime

O registo administrativo protegido `policies/project-bindings.json` pode
acrescentar metadata não secreta à Variable nativa `<project_id_normalizado>_runtime`.
O namespace continua a substituir `-` por `_` e recusa colisões entre projetos.
Não há nova Variable, backend, contrato de recursos ou mecanismo de execução.

A única origem é o objeto `runtime_parameters` dentro de
`projects.<id>.environments.dev` ou `projects.<id>.environments.prd`:

```json
{
  "environments": {
    "dev": {
      "runtime_parameters": {
        "publication": {"enabled": false, "max_rows": 20, "edition": "v1.0"}
      }
    }
  }
}
```

PRD não herda esse objeto DEV. `runtime_parameters` no nível geral do projeto
é recusado, mesmo se existir um override de ambiente. A ausência ou um objeto
vazio conserva os bytes anteriores da Variable e a assinatura runtime anterior.
O manifesto e o código consumidor não selecionam estes valores; Params de DAG
também não os autorizam. Metadata pode identificar um destino ou uma edição,
mas não cria Connection, privilégio, lease, rota, mount ou admissão de worker.
Os gates desses recursos continuam obrigatórios e independentes.

O contrato é JSON limitado: objeto raiz, até quatro arestas de profundidade,
32 entradas por objeto/lista, 64 chaves e 256 valores/coleções no total, com
serialização canónica UTF-8 de até 8192 bytes. Chaves usam
`[a-z][a-z0-9_]{0,63}`; strings são tokens de 1–256 caracteres ASCII alfanuméricos,
ponto, hífen ou underscore, começando por alfanumérico e sem `..`. Não são texto
livre, URLs, paths, templates ou comandos. Números são finitos e têm módulo no
máximo `2^53-1`; booleanos e null também são aceites. Valores são copiados e
ordenados por chave; listas conservam a ordem.

Os campos nativos `runtime_id`, `environment`, `dlt_python`, `state_dir`,
`dbt_binary`, `dbt_profiles` e `artifact_root` são reservados. Em qualquer
profundidade, segmentos de chaves que designam credenciais, autoridade, recursos,
rotas, paths ou execução são recusados pelo allowlist estrutural e pelas reservas
em `scripts/runtime_parameters.py`. Nunca colocar segredos aqui: a validação de
estrutura não consegue reconhecer um segredo disfarçado de metadata legítima.
O registo, índices e recibos administrativos podem conter estes valores.

Os dados validados são fundidos apenas nas chaves adicionais da Variable já
gerada por `workload.variables`. O writer nativo, os ficheiros por trust group,
os snapshots e o rollback de `gitops_deploy` permanecem os mesmos. A identidade
normalizada participa de `runtime_signature`: qualquer alteração efetiva exige
o drain do grupo de worker existente no rollout normal. Não se edita a Variable
por API/UI nem se usa este campo para antecipar a autorização do consumidor.
