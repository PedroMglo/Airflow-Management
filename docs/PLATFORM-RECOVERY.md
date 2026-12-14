# Backup e recuperação da referência legada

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
