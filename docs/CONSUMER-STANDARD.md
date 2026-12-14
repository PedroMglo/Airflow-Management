# Preparar um consumidor · standard 1.1.0

Este incremento recupera o CLI e os perfis do PR #103, preservando os validadores
atuais. Os workflows administrativos Bootstrap Consumer e Update Consumer
Standard descritos no final continuam por integrar/configurar; não estão
operacionais por instalar o CLI. A publicação do wheel e o onboarding remoto
continuam sujeitos aos critérios do #76.

A versão do standard é independente do Project Contract 1.0 e do JSON de
deployment de oito campos. O wheel e os workflows leem a mesma árvore
`templates/project`, as skills partilhadas autorizadas em `validation/__init__.py`,
os schemas e os locks. O wheel contém apenas os nomes dos providers ativados,
sem o registo de autorizações, acessos, workflows administrativos ou agentes
do manager.

## Instalar a partir de uma revisão verificada

Usar Python 3.12, Git, gh já autenticado para leitura e uv. Numa máquina de
build autorizada, obter o SHA completo revisto e o hash do wheel do CI dessa
revisão por um canal de confiança. Nunca executar setup.py de uma origem
não verificada. Num clone do manager, com SHA e WHEEL_SHA256 definidos,
construir num diretório temporário. A origem privada pode usar SSH read-only.

```sh
set -eu
test "$(git rev-parse "$SHA^{commit}")" = "$SHA"
test "$(gh api "repos/PedroMglo/Airflow-Management/commits/$SHA" --jq .commit.verification.verified)" = true
work=$(mktemp -d)
(
umask 022
git archive "$SHA" | tar -x -C "$work"
cd "$work"
python3.12 -m venv .venv
.venv/bin/python -m pip install --require-hashes -r infrastructure/runtime/consumer-build.lock
SOURCE_DATE_EPOCH=1704067200 .venv/bin/python -m pip wheel --no-build-isolation --no-index --no-deps . -w dist
)
cd "$work"
wheel=dist/airflow_manager-1.1.0-py3-none-any.whl
printf '%s  %s\n' "$WHEEL_SHA256" "$wheel" | sha256sum -c -
.venv/bin/python -m pip download --only-binary=:all: --require-hashes -r infrastructure/runtime/validation.lock -d deps
uv tool install --no-index --find-links deps "$wheel"
airflow-manager --version
```

A umask 022 aplica-se apenas à subshell de build no diretório privado.
As permissões dos ficheiros entram no hash do wheel.
O último download prepara um conjunto de wheels que pode ser reutilizado.
O consumidor só necessita do artefacto verificado, dependências e uv. Pode
instalar offline. Para atualizar, repetir a verificação com a nova revisão
e executar `uv tool install --reinstall` com as mesmas opções. Usar o
executável da instalação verificada no PATH. Este PR não publica uma release.

## Utilização no repositório consumidor

```sh
airflow-manager init --dry-run
airflow-manager init --project-id exemplo --components airflow,dlt,dbt
airflow-manager validate --json
airflow-manager update --dry-run
airflow-manager update
git status --short
git diff
```

Sem argumentos, init deriva o ID do nome, inclui Airflow e usa a raiz Git,
a origem GitHub sem credenciais e a branch quando disponíveis. Sem Git usa
o diretório atual. Em main seleciona production, nas outras branches assume
development. Confirmar sempre a declaração, particularmente em branches de
trabalho. São aceites `--repository equipa/exemplo`, `--environment` e
`--description`. Sem origem, os dois campos de ownership ficam a null e
validate indica SCAFFOLD_ONLY. Preenchê-los manualmente após criar o remoto.
O manager rejeita a identificação incompleta. Um PASS local cobre apenas as
regras locais executadas. O relatório lista IDs PRE das regras observadas.
NOT_RUN identifica verificações ainda por executar. Códigos de saída 0 para
sucesso local ou plano sem conflitos, 1 para falha e 2 para argumentos inválidos.

A aplicação escreve apenas ficheiros ausentes. Update também pode migrar o
workflow v1 **exato** identificado pelo digest em validation/consumer_standard.py.
O novo workflow contém a versão. Também é reconhecido o workflow sem cabeçalho
da main protegida 3486e36, por digest exato mantido no manager.
Rever cada preserve e resolver conflitos
manualmente. Não confiar num hash declarado pelo consumidor. A lista do
dry-run distingue create, update, preserve e conflict e omite itens idênticos.
O plano não substitui a validação posterior. Não editar em simultâneo. Em
exceções normais a operação desfaz as próprias gravações inalteradas. Após
interrupção abrupta, inspecionar o diff, voltar a correr o plano e validar.
O CLI não troca de branch, não escreve no índice, não faz commits nem push.

Na migração, propor a atualização nos dois ramos antes da primeira promoção.
Manter `air-dev` em development e `main` em production. Preservar dados,
locks personalizados e código, incluindo pastas independentes fora de
airflow/. Não usar diretórios opcionais dentro do bundle sem declarar o
componente. Validar o conteúdo real dos commits após git add. Rever novos
ficheiros que regras .gitignore locais possam omitir. O lock candidato de dlt
permanece sujeito ao bloqueio de segurança. Uma reversão do standard exige
reverter a proposta no consumidor e confirmar compatibilidade com o manager.
A referência histórica conformance mantém o percurso anterior de rollout.

## Workflows administrativos

Configurar previamente dois GitHub Environments do manager, limitados à main
protegida, com revisão administrativa, proibição de autoaprovação e identidades
separadas. Em cada um disponibilizar a variável CONSUMER_APP_CLIENT_ID e
o secret CONSUMER_APP_PRIVATE_KEY. Conservar permissões de leitura do manager.
O dispatch verifica a revisão, o administrador registado e a permissão GitHub
do ator original e de quem repete a execução.

* **Bootstrap Consumer** usa consumer-bootstrap. Definir CONSUMER_ORG para
  uma organização dedicada que permita repositórios privados, main por defeito
  e rulesets. A instalação precisa de Administration, Contents e Workflows
  write nessa organização, incluindo novos repositórios. Não lhe dar escrita
  no manager. A API cria um repositório privado, o README inicial, a árvore
  PRD e a branch DEV. Verifica commits da App e blobs, e acrescenta um ruleset
  de PR com revisão, assinatura, proteção de eliminação e force-push. Não há
  registo de origem nem deployment implícito. Se falhar após o primeiro commit,
  repetir os mesmos inputs. Só retoma com o ID, marcador, identidade, assinatura
  e árvore esperados. Repositório vazio sem prova de origem, alterações
  concorrentes ou ausência de proteção exigem inspeção administrativa.
  Não disponibilizar o repositório antes de confirmar as proteções.
* **Update Consumer Standard** usa consumer-update. Selecionar ID e ambiente
  registados conforme [GitOps](GITOPS-DEPLOYMENT.md). Checkout por chave
  read-only. App distinta, limitada ao consumidor, Contents, Workflows e
  Pull requests write. A proposta parte do SHA da origem, preserva a árvore
  de negócio e abre PR apenas com os caminhos geridos. O manager não faz merge.
  Alterações da base ou da proposta exigem nova análise. Rever a proteção
  de workflows e as permissões do consumidor antes de conceder esta capacidade.

Os ensaios de API são simulados. A configuração destes ambientes, a emissão
dos tokens e o ciclo real dos PRs continuam por demonstrar. Não usar um PAT
pessoal como alternativa. Ver [perfis e hooks](AGENT-HARNESS.md).
