# Reconstrução a frio de DEV e PRD

A entrada administrativa é `python3 platform`. O objetivo é transportar os
IDs exatos das imagens e verificar a configuração da release antes da retoma.
A reconstrução termina com containers criados e **parados**. Não inicia
processos, faz migrações, atribui permissões ou restaura bases de dados.

## Diagnóstico sem escrita

No checkout revisto do manager, com Python 3.12, Git, Docker Linux e Compose
v2 com suporte a `!override` (ensaio em 2.40.3), executar

```sh
python3 platform bootstrap --environment all --dry-run
```

Sem kit, `INPUTS_REQUIRED` enumera ficheiros em falta. É um inventário inicial.
Para validar o conteúdo usar o comando com kit e hash abaixo. Aceita `dev`,
`prd` (também `prod`) ou `all`. Um kit individual não deve transportar imagens
do outro ambiente. Usar dois kits individuais se os SHAs administrativos forem
diferentes. `all` exige as duas releases verificáveis na mesma revisão Git.

## Preparar antes de perder o anfitrião

1. Reservar armazenamento privado autorizado fora do checkout. Verificar espaço
   livre na origem, destino e data root do Docker, incluindo a expansão das
   layers. Fazer o backup cifrado pelo [procedimento existente](PLATFORM-RECOVERY.md).
   Confirmar a custódia independente da chave e do recibo. Um kit de imagens
   sozinho não recupera secrets, metadados, logs, históricos ou checkpoints.
2. Escolher em `RELEASE` a raiz do checkout Git limpo do SHA do recibo PASS,
   com Compose e estado privado da instalação. O comando de exportação pode
   correr a partir de uma versão posterior revista do manager. Reservar
   `KIT` como diretório novo em armazenamento cifrado autorizado. O exemplo usa
   variáveis da sessão administrativa. Não publicar os caminhos ou os ficheiros.
3. No Docker local da instalação, com serviços saudáveis, executar

```sh
python3 platform export --environment all --checkout "$RELEASE" --dry-run
python3 platform export --environment all --checkout "$RELEASE" --kit "$KIT"
```

O comando compara o hash nativo do Compose e inspeciona os limites de CPU,
memória e processos declarados, privilégios, dispositivos, modo de leitura,
imagens e recibos e usa o lock de deployment. O Docker guarda as imagens por ID
sem tags em `images.tar`, deduplicadas entre serviços, com runtime e controlo
de rede. O inventário `manifest.json` é um recibo de transporte do manager.
O seu SHA-256 é emitido por `export`. Guardá-lo num canal autenticado independente.
O hash não identifica quem o aprovou. Nunca obter o valor de confiança do próprio
kit recebido. Tratar imagens e inventário como privados, mesmo sem ficheiros
de secrets anexos. Cifrar o kit no transporte e repouso com o mecanismo já
autorizado. Se a exportação falhar, preservar a pasta parcial para análise e
escolher uma nova para repetir.

## Reconstruir noutra máquina

1. Preparar um Docker local dedicado e vazio, com o mesmo SO e arquitetura.
   Validar as versões de Compose nos dois lados. Obter o checkout do SHA exato
   por Git e confirmar a sua assinatura e proveniência. As portas e redes têm
   de estar disponíveis. PostgreSQL e o Marquez central exigem ligações
   administrativas prévias. O comando não instala esses serviços externos.
2. Após autenticar e decifrar o backup em armazenamento privado, repor os
   ficheiros autorizados **num checkout de recuperação separado**, sem runner
   ativo. Usar modo 0700 nos diretórios e 0600 nos ficheiros privados e manter
   owners compatíveis com o runtime. Nunca substituir um destino ativo.
   A raiz privada é `.local` em DEV e `.local/environments/prd` em PRD.
   Preservar por ambiente `runtime.env`, `release.env`, `secrets/`,
   `generated/airflow.cfg`, `generated/authorization/` e o recibo original
   `deployments/current.json`. Na captura v1 o recibo chama-se `deployment.json`,
   o diretório de autorização chama-se `authorization` e `airflow.cfg` fica
   na raiz do payload das novas capturas. Em DEV com `compose.airflow.yaml`
   repor também `workloads.json` como `generated/workloads.json`. O manager
   recalcula o modelo antes de o aceitar. PRD só suporta preparação sem
   consumidores ativos até existirem bindings dedicados. Revalidar a autorização antes da
   retoma. Um recibo histórico não prova a saúde desta máquina.
3. Definir `RELEASE` para o novo checkout, `KIT` para a cópia protegida e
   `SHA` para o digest independente do inventário. Executar

```sh
python3 platform bootstrap --environment all --checkout "$RELEASE" --kit "$KIT" --sha256 "$SHA" --dry-run
python3 platform bootstrap --environment all --checkout "$RELEASE" --kit "$KIT" --sha256 "$SHA"
python3 platform verify --environment all --checkout "$RELEASE" --kit "$KIT" --sha256 "$SHA"
```

O dry-run completo verifica o arquivo e reporta as imagens e serviços ausentes.
O bootstrap usa `docker image load` se necessário e `docker compose create`
com os IDs capturados, sem pull, build, restart ou recriação de containers.
Recusa imagens com tags, ficheiros divergentes, projeto ativo, volumes
ou redes privadas alheios e colisões entre os dois modelos. Um erro a meio
pode deixar imagens e containers parados. Corrigir a causa e repetir com
o mesmo kit. Os objetos da reconstrução têm a label
`io.airflow-management.cold-release`. Não existe limpeza automática.

`VERIFIED_STOPPED` confirma a presença das imagens, a identidade da configuração
e o estado parado dos serviços. As versões instaladas, os dados persistentes,
a validade dos certificados e o isolamento efetivo voltam a exigir provas
no destino. Restaurar dados e checkpoints em destino vazio sob autorização
separada, com a mesma janela de recuperação. Rever ACLs, mounts, identidades,
runtime, aprovações e PRE/POST antes de retomar. O GitOps normal e o drain
continuam responsáveis pela ativação. Se falhar, manter o destino isolado,
preservar a origem e os backups e repetir num destino novo com a última release
verificada. Não executar `compose down -v`, prune ou rollback automático de dados.

### Recuperar apenas imagens

Usar `--images-only` em bootstrap e verify com um kit aprovado. Para o backup
histórico v1 usar `--environment dev` e apontar `--kit` ao diretório `platform/`
já autenticado e decifrado que contém `manifest.json` e `images.tar`. O digest
exigido é o do manifest, não o do ciphertext. Para capturas anteriores, usar
apenas um digest confirmado no arquivo autenticado por fonte independente.
Isto permite repor imagens antes do teste de restauro. Não pressupor que
arquivos antigos incluem o conjunto completo da configuração privada.

## Ambientes e limites da prova

`compose.production.yaml` reutiliza os cinco serviços Airflow e Redis pelo
`extends` do Compose. Substitui os mounts e o env_file, usa API local na porta
19880 e worker de 4 CPU, 4096 MiB e concorrência 4. DEV conserva porta 18880,
2 CPU, 2048 MiB e concorrência 2. As redes externas PRD de PostgreSQL e
lineage são dedicadas e requerem preparação autorizada. A configuração base
de PRD não inclui mounts de consumidores ou um segundo Marquez. Cada acesso
de workload exige o binding autorizado e confirmação no worker. Renderizar os
dois candidatos sem deploy com `python scripts/catalog.py --render dev.cfg
--render-production prd.cfg`. O catálogo PRD atual está vazio e o único
runtime auditado tem `production_allowed=false`.

Os workflows administrativos leem `AIRFLOW_MANAGEMENT_STATE_DIR` do ambiente
local do runner, com caminho absoluto para o estado privado. Por compatibilidade
o valor por omissão é `$HOME/Projects/Airflow-Management/.local`. Recriar
`tools/bin/python` com as dependências de validação fixadas. Não transportar
o venv, a sessão gh ou as credenciais do runner como parte das imagens.

Em 13-12-2026 a fixture Docker Linux amd64 usou diretórios distintos, dois
projetos de seis serviços sem volumes ou rede e uma imagem sintética com um
processo de espera. Após retirar a imagem de teste da cache, o dry-run identificou
uma imagem e doze serviços ausentes. O bootstrap recuperou o ID original.
Doze containers ficaram em estado created. A repetição e verify devolveram
VERIFIED_STOPPED. O ensaio exercitou as funções de exportação e recuperação
com recibos sintéticos. O CI renderiza separadamente os dois modelos reais
com entradas fictícias, testa adulteração e recusa PRD sem aprovação.
Faltam a exportação das imagens reais, o ensaio noutro host físico e o arranque
com autorização, dados restaurados, redes e serviços centrais. Não há certificação
de RTO, RPO ou recuperação bare metal.
