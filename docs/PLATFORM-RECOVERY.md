# Recuperação da plataforma

## Preparar DEV ou PRD num destino isolado

Usar Git, Python e Docker Engine com Compose no destino autorizado. Selecionar
explicitamente o daemon descartável que vai receber a recuperação. Confirmar
que o seu armazenamento, redes e serviços são independentes da instalação
ativa. Manter os reconciliadores parados e as redes recuperadas separadas dos
workloads ativos durante a preparação.

Usar o [verificador revisto](../scripts/platform_release.py) e um checkout limpo
do `manager_commit` registado no kit. São dois caminhos distintos quando o
verificador foi integrado depois da revisão recuperada. Para exportar de uma
instalação validada, usar `export --dry-run` e depois `export --kit` com um
destino novo e independente. O export verifica o recibo, os serviços e as imagens
efetivas e devolve o SHA-256 do manifesto. Guardar esse valor num recibo de
confiança separado do kit. Em armazenamento externo sujeito a verificação de
identidade, ler e escrever sempre através do guard local autorizado.

No destino, começar com `bootstrap --dry-run` sem o kit para identificar as
entradas em falta. Recuperar do mesmo ponto o recibo PASS, o `release.env`, o
`runtime.env` e a configuração gerada de `.local` para DEV ou
`.local/environments/prd` para PRD. Usar a cópia cifrada autenticada para a
configuração e o backup aprovado para os dados. A custódia da chave, os
certificados e as credenciais de serviço seguem o procedimento aprovado de cada
ambiente. As redes externas exigidas têm de existir no daemon selecionado.

Definir `AIRFLOW_RECOVERY_TOOL`, `AIRFLOW_RECOVERY_CHECKOUT` e
`AIRFLOW_RECOVERY_KIT` com os caminhos absolutos revistos. Definir também
`AIRFLOW_RECOVERY_ENV` como `dev` ou `prd` e `AIRFLOW_RECOVERY_SHA256` com o
SHA-256 de confiança.

```sh
python3 "$AIRFLOW_RECOVERY_TOOL" bootstrap --environment "$AIRFLOW_RECOVERY_ENV" \
  --checkout "$AIRFLOW_RECOVERY_CHECKOUT" --dry-run
python3 "$AIRFLOW_RECOVERY_TOOL" bootstrap --environment "$AIRFLOW_RECOVERY_ENV" \
  --checkout "$AIRFLOW_RECOVERY_CHECKOUT" --kit "$AIRFLOW_RECOVERY_KIT" \
  --sha256 "$AIRFLOW_RECOVERY_SHA256" --dry-run
python3 "$AIRFLOW_RECOVERY_TOOL" bootstrap --environment "$AIRFLOW_RECOVERY_ENV" \
  --checkout "$AIRFLOW_RECOVERY_CHECKOUT" --kit "$AIRFLOW_RECOVERY_KIT" \
  --sha256 "$AIRFLOW_RECOVERY_SHA256"
python3 "$AIRFLOW_RECOVERY_TOOL" verify --environment "$AIRFLOW_RECOVERY_ENV" \
  --checkout "$AIRFLOW_RECOVERY_CHECKOUT" --kit "$AIRFLOW_RECOVERY_KIT" \
  --sha256 "$AIRFLOW_RECOVERY_SHA256"
```

`all` requer um único kit com ambos os ambientes na mesma revisão. A primeira
preparação cria serviços parados com imagens imutáveis e sem pull ou restart
automático. Uma repetição equivalente devolve `VERIFIED_STOPPED` e preserva o
inventário. Se o verificador recusar drift ou recursos preexistentes, preservar
o destino e o recibo, corrigir os pré-requisitos e retomar com o hash aprovado.
O comando preserva contentores, redes e volumes preexistentes.

No modo conjunto, o Compose DEV cria a rede interna de lineage antes de o
Compose PRD a usar como rede externa. Antes de preparar PRD, o bootstrap
confirma no Docker que a rede continua interna e pertence ao mesmo kit. Uma
retoma reaproveita o inventário DEV equivalente. No modo PRD separado,
preparar a rede previamente.

Restaurar depois o estado autorizado em volumes e bases isolados e verificar
metadados, owners/GRANTs, checkpoints e artefactos. A ativação é uma etapa
separada, com PostgreSQL, Redis e lineage verificados, pausas preservadas e
PRE/POST do fluxo GitOps habitual. Para associar um runner autorizado à instalação
recuperada, `AIRFLOW_MANAGEMENT_STATE_DIR` pode indicar o diretório de estado
absoluto. O [runner](../scripts/runner_state.py) valida o proprietário e as
permissões antes de o associar ao checkout.

Pedir ao responsável do PostgreSQL o recibo da cópia cifrada e o resultado do
restauro isolado do mesmo SHA-256. Confirmar no manifesto privado as bases de
metadados DEV/PRD, o Marquez e as bases dos consumidores autorizados para a
release. Registar o ponto de captura de cada base e volume. Os dumps lógicos
têm pontos próprios. O kit, a configuração, os checkpoints e os logs mantêm
recibos próprios, ligados à revisão recuperada. A autorização de restauro
permanece com cada responsável. [Coordenação PostgreSQL](https://github.com/PedroMglo/postgres-ops/issues/1)

Numa VM independente, o kit conjunto de `2c5f61e` preparou 17 serviços e
recuperou seis bases. Os 15 serviços da topologia ativa passaram os checks de
saúde, com os dois workers genéricos parados como na origem. Os três DAGs
mantiveram-se pausados e o checkpoint dlt de Tabular e o histórico Airflow foram
preservados. O ensaio usou credenciais e uma CA descartáveis, além de cópias Git
locais dos SHAs autorizados. Uma cópia cifrada complementar recuperou 35 logs
de tarefas DEV com hashes verificados. PROD tinha zero execuções sintéticas.
Os tempos por etapa e os pontos de captura constam da evidência operacional.
A custódia independente da chave, o acesso às
origens e credenciais reais e o RPO/RTO ponta a ponta continuam por verificar.
[Evidência operacional](https://github.com/PedroMglo/Airflow-Management/issues/78#issuecomment-7709377851)

## Backup e recuperação da referência legada

Este procedimento reproduz o arquivo v1 já validado. Não é uma garantia de backup
genérico DEV/PRD nem deve ser aplicado a novos consumidores. A captura e o restauro
de novos projetos precisam do procedimento de recuperação do respetivo release.

O procedimento usa pg_dump/pg_restore, tar, docker image save e GnuPG nativos.
Não instala um serviço de backups, não inclui dados de negócio nem restaura sobre
bases ativas. O arquivo contém secrets: apenas a cópia cifrada pode sair do
armazenamento privado do projeto.

## Captura coordenada

1. Confirmar os manifests e o recibo `.local/deployments/current.json`, drenar runs
   queued/running e manter a referência sintética pausada. Reservar espaço interno
   para as imagens e para duas cópias temporárias do payload. Não apagar artefactos
   ou imagens para abrir espaço sem inventário/autorização.
2. Executar `.local/tools/bin/python tests/legacy_conformance_backup.py`. O comando toma
   o lock nativo de deployment e falha se aparecer uma execução. Captura somente
   airflow_metadata, marquez_metadata e casa_inteligente_conformance, quatro roles
   delimitadas, owners/ACLs, secrets locais do projeto, autorizações, código Git,
   estado dlt, artefactos dbt/lineage, logs e seis imagens imutáveis. O código
   administrativo arquivado corresponde ao commit do recibo efetivamente
   instalado, não à branch de trabalho do operador. Alterações à
   política das roles exigem revisão; não são silenciosamente normalizadas.
3. Verificar o recibo privado, a integridade GnuPG e o SHA256 do ciphertext. A chave
   existente é `/home/pmglo/.local/state/postgres-ops/recovery.key`, autorizada pelo
   proprietário, privada e fora do Git. Não colocar a chave junto ao arquivo.
4. Para copiar para armazenamento externo, usar `storage-governance external-run`
   com comando e paths absolutos; o wrapper altera o diretório corrente e verifica
   UUID/mount. Criar pasta 0700, ciphertext 0600, copiar sem sobrescrever arquivos
   existentes e comparar SHA256 completo. Sem mount validado, abortar, sem fallback.

Capturas incompletas são preservadas para revisão. A captura seguinte começa numa
pasta nova, sem reutilizar dumps de outro instante nem misturar checkpoints mais
recentes. O resume utilizado durante o diagnóstico inicial foi removido do comando
de captura. Logs ativos são uma captura best effort, identificada no recibo. A
consistência coordenada limita-se aos workloads geridos pelo manager; não representa
snapshot transacional de outros escritores externos.

## Restauro de ensaio

Executar, dentro do wrapper externo quando o arquivo reside nesse SSD:

```sh
storage-governance external-run -- \
 /home/pmglo/Projects/Airflow-Management/.local/tools/bin/python \
 /home/pmglo/Projects/Airflow-Management/tests/restore_platform_backup.py \
 /mnt/sdisk-ssd-ext/airflow-management/ARQUIVO-EXPLICITO.tar.gpg
```

A ferramenta autentica/desencripta, verifica todos os ficheiros e usa um PostgreSQL
novo sem rede externa ou portas, limitado a 1 GiB/1 CPU. Restaura as quatro roles,
três bases, owners/ACLs e dados; testa SCRAM, permissões negativas, metadados,
certificados e checkpoint oficial dlt. A fixture é parada no finally. Nunca apontar
este teste para um servidor ativo. Os ficheiros privados desencriptados ficam no
projeto para revisão; não são publicados. `--resume PATH` reaproveita somente uma
extração previamente autenticada do mesmo arquivo, revalidando todos os hashes e
preservando o relatório de falha anterior.

O ensaio [PLATFORM-RECOVERY.json](evidence/PLATFORM-RECOVERY.json) recuperou 11 chaves,
6.800 kWh e cursor 131, incluindo owners/GRANTs e credenciais. Foram corrigidos dois
problemas reais de ferramentas: gzip não disponível na imagem e readiness durante
o servidor temporário de bootstrap PostgreSQL. Os relatórios iniciais foram retidos.

## Retenção e limites

Arquivo T1: owner Airflow-Management, dependente da chave, imagens e versões registadas;
reter até revisão explícita de recuperação. Caches/fixtures T2 não são autorização
para eliminação automática. Rollback de código não recua dados, schema ou checkpoint.

A cópia cifrada está num SSD diferente do NVMe; não é offsite. Falta confirmar que
a chave existe num cofre/cópia independente acessível após perda do NVMe. O teste
não inclui cold-start de Airflow/Marquez restaurados, carga das imagens no daemon
ou reconstrução bare metal; não atribui um RTO/RPO que não foi medido. Um desastre
real exige novo host privado, recuperação segura da chave, imagens/configuração,
restauro coordenado, validação mTLS e só depois abertura da execução. Nenhuma base
existente pode ser substituída sem inventário e autorização explícita.

A CA privada e a chave/certificado do servidor PostgreSQL pertencem ao PostgreSQL
Ops e precisam do seu próprio backup de recuperação. Este arquivo da plataforma
inclui os quatro certificados de cliente e a CA pública, sem copiar o cofre ou
a identidade privada de administração. A recuperação comprovada é do ponto B
registado; não certifica disponibilidade offline de todas as releases históricas.
