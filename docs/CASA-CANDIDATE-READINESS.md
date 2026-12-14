# Casa Inteligente — candidato preparado, sem ativação

Evidência reproduzível: [CASA-CANDIDATE-READINESS.json](evidence/CASA-CANDIDATE-READINESS.json).
Coordenação: [Casa #11](https://github.com/PedroMglo/home-infrastructure/issues/11),
[manager #20](https://github.com/PedroMglo/Airflow-Management/issues/20).

## Identidade e proposta nativa

A proposta incluída no candidato é estruturalmente válida mas ainda referencia
`471f4c242bc535c353db8ff496f4c2372c3eb4d0`. Para preparar o SHA solicitado pelo
proprietário, utilizar estes mesmos oito campos, sem editar a branch da Casa:

```json
{
  "contract_version": 1,
  "project_id": "casa-inteligente",
  "repository": "PedroMglo/home-infrastructure",
  "branch": "airflow",
  "commit_sha": "498a5674101be5ee9af09cc14612de24ca6ac9c5",
  "bundle_path": "airflow",
  "environment": "conformance",
  "enabled": true
}
```

A proposta foi renderizada apenas numa pasta privada de preview; não foi integrada
em `projects/` nem aplicada. O catálogo observado conserva `23d4475e4f26db40749e95ad3b33c1c18ed72326`.
Os recibos operacionais são independentes deste preview. Nenhuma branch operacional,
serviço ativo, recurso ou secret da Casa foi alterado.

## Associação administrativa

O candidato declara `casa-inteligente-py312-v2`, imagem
`sha256:e873bf1173b10742ac88dce714282566af49cc740daaad1b3e280661e7447965`,
lock `c5c4b68adad785a33ef8dba06bdae081bea00c0666f87a4dc7498bbb74bfdb4c`.
O gerador associa agora o runtime declarado, em vez de manter o default v1.
Os 17 fingerprints correspondem a registos nativos de aprovação em conformance;
não foram criados pedidos repetidos nem novos registos de aprovação.

O conjunto de Connections é: `casa_inteligente_test_raw`,
`casa_inteligente_test_dbt`, `casa_inteligente_recorder_read`,
`casa_inteligente_postgres_raw`, `casa_inteligente_postgres_dbt`,
`casa_inteligente_legacy_iot_read`, `casa_inteligente_eredes_raw`,
`casa_inteligente_eredes_dbt`. Os Pools pedidos são `casa_inteligente_dlt`
e `casa_inteligente_tasks`. Estes nomes são pedidos/aprovações administrativas;
a entrega e a disponibilidade não foram verificadas nesta tarefa.

A exceção de segurança v1 é filtrada quando o runtime/ambiente não correspondem.
Uma exceção selecionada expirada continua a falhar. O binding de uma exceção usa
agora a imagem e o lock do Runtime Contract do SHA selecionado, com correspondência
no catálogo de auditoria, sem herdar a imagem antiga do perfil de execução.

## Resultados observados

| Verificação | Resultado |
|---|---|
| Regressões e suite do manager | 174 testes passaram |
| Candidato com associação administrativa | 57 checks PASS, zero FAIL |
| Associação v1 existente | Oito fingerprints preservados na regeneração offline comparada com o recibo ativo |
| Aprovações nativas por fingerprint | 17/17 registos `approve`, sem inferir entrega |
| Parser oficial Airflow 3.4.1 na camada manager | 10 DAGs, zero import errors; nenhuma task executada |
| Imagem/locks | 184 pins Airflow, 70 dbt e 48 dlt correspondem às versões instaladas |
| Compatibilidade | `pip check` passa nos três ambientes |
| dlt isolado | Full/incremental e repetição sem novo load, filesystem sintético, `simplejson` |
| dbt isolado | `dbt parse` de um modelo sintético com adapter postgres, sem contacto com BD |
| Auditorias Python completas | Airflow e dbt sem advisories; dlt com quatro advisories orjson |
| Grype 0.122.1 com feed DHI | 31 matches, preservados na evidência |
| Recursos e dados reais da Casa | NOT_VERIFIED — excluídos expressamente |
| Rollout/execução de negócio/ativação PROD | Não realizados |

O parsing requer a camada nativa do manager, além da imagem de dependências:
`resource_gate` não existe na base do consumidor. Foi construída uma imagem
**apenas de teste** pelo Dockerfile existente, com o índice de preview; não foi
publicada nem utilizada por serviços. A identidade explícita no parser isolado
corrige o caso de UID sem entrada em `/etc/passwd` ao contornar o entrypoint.

A prova dlt usa um destino filesystem descartável, não os destinos PostgreSQL da
Casa. Não atesta permissões SQL, credenciais, recuperação remota de checkpoints,
OAuth ou conectividade de produção. Os 143 testes e as duas CIs do consumidor já
verdes não foram repetidos para justificar estes checks do manager.

## Segurança adiada e produção

O proprietário aceitou prosseguir com os restantes trabalhos apesar dos findings,
adiando a remediação para o [issue P0 urgente #163](https://github.com/PedroMglo/Airflow-Management/issues/163).
A imagem conserva os pacotes oficiais e os metadados originais; `orjson 3.13.0`
continua instalado. `DLT_USE_JSON=simplejson` não equivale a uma auditoria limpa.
Foram auditados todos os pacotes instalados nos três ambientes, sem remapeamento
de versões nem exclusão de dependências. Os matches Grype incluem ferramentas e
bibliotecas herdadas que também necessitam de triagem.

A entrada nova em `policies/runtime-images.json` regista esta auditoria exata e
mantém `production_allowed: false`. A flag é uma autorização de produção, não um
resultado de `pip check`. A política em vigor também só admite findings cobertos
por exceções em conformance. Esta tarefa não transforma a decisão de adiar
remediação numa aprovação de produção nem altera a exceção v1; a definição da
exceção específica v2 e a eventual política de produção seguem o fluxo nativo,
com âmbito/imagem/lock/ambiente/advisories/expiração explícitos. Sem findings
cobertos, o gate continua a impedir ativação; a preparação offline permanece útil.
A revisão de risco foi proposta até 20-12-2026, sem fabricar aprovação no GitHub.

## Entrega seguinte, por responsabilidade

1. **Entrega de recursos (fora desta tarefa):** provisionar e verificar no ambiente
   correto Connections/credenciais, roles, Pools, volumes de estado/artefactos,
   OAuth OneDrive e acessos de rede. Preservar dados, coletor E-REDES cloud, HA/VM
   e PostgreSQL. Aprovação administrativa não substitui estas verificações.
2. **Segurança adiada pelo proprietário:** resolver/aceitar formalmente os findings
   exatos no fluxo nativo e no ambiente aplicável, conforme #163. Não ampliar
   silenciosamente a exceção v1 ou ativar produção apenas mudando uma flag.
3. **Transição futura de branches:** o contrato exige `airflow`→conformance,
   `air-dev`→development e `main`→production. O candidato atual **não** é uma
   proposta de produção válida. O owner da Casa define a transição preservando
   branches operacionais; depois o manager valida o SHA publicado em `main`,
   registo administrativo de produção e aprovações próprias desse ambiente.
   Aprovações conformance não concedem produção.
4. **Ativação futura:** somente após os gates anteriores, promover o manifesto
   nativo pelo PR GitOps normal e executar PRE/POST, preservando runs em curso.
   Esta tarefa não troca a referência ativa nem executa os DAGs de negócio.

## Reproduzir apenas as provas autorizadas

O comando de preview está em [GITOPS-DEPLOYMENT.md](GITOPS-DEPLOYMENT.md).
`tests/integration/runtime_identity.py` executa dentro da imagem imutável com
`--network none --read-only --cap-drop ALL --security-opt no-new-privileges`, UID
não privilegiado, limites de CPU/RAM/PIDs e scratch `TMPDIR=/work`. Montar apenas
o script como read-only; usar tmpfs em `/work`, **não em `/tmp`**, pois os locks
originais da imagem estão em `/tmp`. Não montar secrets, dados ou Docker socket.
Para parsing, usar `validation.dags.parse.parse` com a imagem da camada manager
e o índice de preview, mantendo as restrições existentes e sem executar tasks.
