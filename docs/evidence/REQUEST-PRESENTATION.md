# Issue #37 — apresentação Unicode dos pedidos

## Reprodução e causa

Origem: `PedroMglo/home-infrastructure`, commit
`d3d21a06f0fca54f549808147165df07e748880b`, ficheiro
`airflow/contracts/runtimes/casa-inteligente-py312-v1.yml`.
O preflight de 13-12-2026 leu o issue #12 pela API e validou o contrato contra
esse objeto Git e o lock de dependências original, sem executar consumidores.

A justificação em Python já contém os acentos corretos. O renderer v4 chama
`yaml.safe_dump` com Unicode desativado e largura predefinida. O YAML representa
caracteres por escapes e introduz continuations em strings double-quoted,
incluindo quebras dentro de palavras. O parse desse YAML recupera o valor
original: não houve corrupção UTF-8. A API recebe/devolve uma string JSON;
Markdown mostra literalmente o YAML escapado dentro da cerca de código.

Antes (fragmento de #12, não um contrato novo):

```text
refer\xEAncia sint\xE9tica
Docker imut\xE1vel
tamb\xE9\
    m
```

Depois: a mesma justificação, sem reformulação, numa única linha YAML:

```yaml
justification: Executar a referência sintética de conformidade num ambiente Docker imutável, com dependências fixadas e auditadas. Suportar também os fluxos de migração do existente, sujeitos às mesmas aprovações e sem ativação automática.
```

Hash preservado:
`e55a4554e141f69aef0bcaef84eff30a7f4b43cfbb991f544df1b990145fb50d`.
Binding de dependências preservado:
`54096357790f396de68d78891cf510f4f898ca8e4a57aad86d8f48086b5cbc91`.

## Verificação reproduzível

`tests/test_request_presentation.py` cobre a justificação original de #12,
round-trip YAML/JSON, Unicode, aspas, barras, null, múltiplos parágrafos, texto
longo, CRLF/tabs/espaços, separadores Unicode NEL/LS/PS, os cinco tipos e os formatos antigos. Verifica
hash/bindings, aprovação inalterada apenas para conteúdo idêntico, rejeição de
tampering e de origem divergente, cercas Markdown/HTML/menções maliciosas,
dry-run, migração idempotente, preservação de metadados, edição concorrente,
bloqueio de secrets e o renderer partilhado dos PRs sem efeitos operacionais.

Validação local: 51 testes passaram; Ruff passou. Preflight real: os nove
pedidos #8, #9, #10, #11, #12, #17, #18, #19 e #22 foram aceites pela validação
de origem, bindings e hash antes e depois da representação proposta. Não havia
comentários nesses nove issues. Os corpos e metadados anteriores e a hierarquia
de #15 foram guardados apenas em `.local/` privado, fora do Git.

A evidência da execução efetiva e leitura posterior da API será publicada no
issue #37 após integrar a correção. Esta evidência local não constitui aprovação,
provisionamento ou deployment. Não se alteram contratos dos consumidores.
