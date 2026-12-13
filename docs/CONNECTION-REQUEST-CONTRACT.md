# Airflow Connection Request Contract v1

Cada pedido tem um ficheiro `airflow/contracts/connections/<conn_id>.yml`.
A localização anterior `airflow/connections/` permanece como alias compatível;
uma mudança de pasta não muda o hash, issue ou autorização. O schema fechado
`contracts/v1/connection.schema.json` exige todos os campos, rejeita propriedades
extras e permite apenas YAML `null` no campo `password` versionado.

`request.project_id` é a identidade estável da plataforma, não necessariamente o
nome do repositório. `required_by` lista os DAG IDs dependentes; `justification`
explica a finalidade em português. `credentials.secret_ref` é uma referência
opaca ao backend aprovado, nunca um token, URI ou caminho arbitrário. Uma
referência null pode ser pedida, mas não permite provisionar sem credenciais.

No provider PostgreSQL, `connection.schema` significa **base de dados**. Não
representa um schema SQL e não concede GRANTs. Os schemas raw/staging/intermediate/
marts pertencem às configurações nativas dlt/dbt e à administração PostgreSQL.
Não se cria uma Connection por camada; identidades distintas podem ser necessárias
para separar responsabilidades de ingestão e transformação.

## Provider e credenciais

A política atual autoriza apenas o provider oficial PostgreSQL 7.1.2 e
um subconjunto revisto dos seus extras. Exige TLS verify-full, destino/porta/base
válidos e caminhos de certificados fixos aprovados. Recusa SQL, `options`, SSL
inseguro, secrets em extra e configurações cloud não ativadas. Um provider novo
exige revisão dos requisitos oficiais e dos controlos; não se presume suporte.

A autoridade administrativa está em `policies/resource-authority.json`.
O backend é o `airflow.secrets.local_filesystem.LocalFilesystemBackend` oficial.
Credenciais são resolvidas a partir de um ficheiro nativo privado do backend e
publicadas atomicamente no ficheiro nativo de Connections disponibilizado ao
runtime. O código consumidor não recebe passwords durante parsing. A existência
de uma Connection não concede permissões PostgreSQL nem isola código arbitrário.

O Secrets Backend não aparece diretamente na lista nativa de Connections da UI.
O manager reconcilia um registo de visibilidade no metastore através da API pública,
derivado do contrato aprovado, com host/base/login/extra não sensíveis, estado,
hash e ligação ao pedido na descrição. Password sempre null; o secret_ref e as
credenciais resolvidas não são copiados. O backend oficial mantém precedência de
leitura. Alterações na UI são repostas a partir do Git; um registo não gerido com
ID em conflito exige revisão e não é sobrescrito. Isto não é uma segunda fonte
administrativa nem uma aprovação de permissões.

O SDK Airflow resolve o Hook com `Connection.get_hook()` e executa
`Connection.test_connection()`. Em PostgreSQL o Hook usa SELECT 1. O teste negativo real
confirmou que ambos os registos visuais, mesmo com certificados de cliente,
falham a autenticação SCRAM sem a password do backend. Recursos pendentes ou
revogados continuam sujeitos ao gate de execução; a existência do registo visual
não concede execução nem acesso PostgreSQL. Credenciais não passam a ser geridas
pela UI e não são guardadas na base de metadados.

### Habilitar um provider no manager

1. Confirmar no runtime imutável a compatibilidade das APIs do SDK, do driver,
   da autenticação e do teste nativo. Rever dependências, hashes, auditoria da
   imagem e versão fixada em `runtime/constraints-3.12.txt`. A alteração de
   runtime segue o processo de revisão próprio antes de qualquer pedido.
2. Rever em PR administrativo a entrada `providers[conn_type]` de
   `policies/resource-authority.json` com pacote oficial e nome completo do
   Hook esperado. O SDK escolhe a classe. O manager compara nome, distribuição
   proprietária do ficheiro e versão instalada. A declaração não executa imports.
3. Definir o subconjunto seguro em `contracts/v1/providers/<conn_type>.schema.json`.
   Restringir extras, autenticação, TLS e destinos. Ausência de política ou schema
   impede o pedido. Pacote ausente ou incompatível, Hook divergente ou sem
   teste nativo utilizável deixam a verificação em `PENDING_PROVIDER`.
   Só o resultado booleano positivo do teste permite prosseguir.
4. Provar sucesso e recusa em ambiente isolado, incluindo privilégios negativos,
   destino e identidade. Se o teste não cobrir a autenticação exigida, manter o
   tipo desativado até revisão. Verificar driver e TLS para MySQL/MariaDB,
   redirects e origem em HTTP, host keys em SSH/SFTP e OAuth delegado, renovação
   e scopes mínimos em Graph. Estes exemplos não estão habilitados.

### Pedir outra Connection de um tipo autorizado

Manter os campos do contrato v1, incluindo null quando aplicável. Submeter o
ficheiro pelo percurso abaixo. A administração associa a referência de credencial
ao projeto, ID, login e destino em `credential_refs`. O backend deve fornecer
uma password do tipo pedido. A rede atual suporta destinos TCP de containers
explicitamente registados em `network_destinations` numa rede do worker.
Certificados em `/run/project-secrets/` exigem mounts individuais read-only já
presentes nesse worker. Não são admitidos caminhos livres, links ou diretórios.

A reconciliação aplica a ACL de saída antes de testar. O processo descartável
partilha a imagem e a rede do worker. Uma segunda verificação corre no worker e
relê o backend. Uma mudança do arranque ou namespace invalida a prova. Se a
confirmação falhar durante o grant, o manager repõe o conteúdo anterior sob o
lock de deployment. Uma interrupção abrupta exige reconciliação e nova prova.
Qualquer alteração de privilégios na origem exige autorização própria.

### Ensaio descartável de interoperabilidade

Executar `python tests/provider_acceptance.py` apenas em container temporário
sem rede externa (`--network none`), utilizador não root, sem capabilities,
raiz read-only, `HOME` e `AIRFLOW_HOME` em /tmp e tmpfs vazios e graváveis em
/tmp, /run/airflow-connections e /run/project-secrets. Disponibilizar o checkout
em leitura, Python 3.12 com dependências de validação, Airflow 3.4.1, providers
PostgreSQL 7.1.2 e SMTP 3.2.2, OpenSSL e binários PostgreSQL 18 no PATH.
Definir `DISPOSABLE_PROVIDER_FIXTURE=true`. Não montar credenciais ou volumes
operacionais. O ensaio usa uma política temporária e endpoints TLS em loopback.
SMTP recebe autenticação e NOOP. Não há envio de mensagens. A releitura usa
um segundo processo, sem interagir com workers da instalação.

## Pedido, PR de autorização e provisionamento

1. A descoberta lê objetos Git imutáveis e valida schema, provider, âmbito,
   dependências e secrets, sem executar código consumidor.
2. Cria ou reutiliza o issue canónico. O corpo visível contém o contrato uma
   única vez. Metadados de integridade e proveniência acompanham o pedido.
3. Prepara automaticamente um PR de autorização, com referência ao issue,
   configuração pedida, artefactos resolvidos, diferenças e riscos. O PR tem
   validação curta de dados, source/hash e âmbito; não recompila DAGs/runtimes.
4. A aprovação efetiva é o **merge por administrador autorizado em main
   protegida**, ligado ao hash imutável. Fechar um issue, deixar um review ou
   escrever `/approve` não provisiona recursos. Um comando legado pode pedir um
   PR, nunca substituir a decisão administrativa por merge.
5. A reconciliação privilegiada executa exclusivamente código revisto do manager,
   verifica a aprovação/proveniência e resolve credenciais pelo backend oficial.
   Ausência de credenciais ou falha da ligação deixa o pedido pendente.
6. Apenas após provisionamento e validação bem-sucedidos, regista o estado
   VERIFIED, publica o comprovativo no issue e fecha-o automaticamente. O PR usa
   referência normal ao issue, sem `Closes`/`Fixes`, evitando fecho antes da prova.

Issues e PRs são cartões nativos nos Projects. Operations agrupa-os por consumidor
 e categoria; Engineering acompanha o desenvolvimento da plataforma. Ligações
nativas por referência permitem navegar entre o issue e o PR. Um cartão Done de
um PR significa merge/encerramento desse PR; o issue de recurso só termina após
validação efetiva. Aprovação de recurso não aprova código de consumidores.

## Bloqueio e recuperação

O estado efetivo pertence ao manager. Hash, projeto, validade explícita e runtime devem corresponder à execução.
Aprovações permanentes não recebem uma lease periódica artificial; boot do
worker e namespace de rede continuam a exigir provas efetivas atuais. Estado ausente/corrupto,
expirado, revogado ou divergente bloqueia novas tasks. A tag `connections:pending`
mostra a pendência. O Pool nativo zero slots e o hook de scheduler complementam
a [política do manager](../infrastructure/airflow/airflow_local_settings.py).
O worker Python do Airflow 3.4.1 importa o bundle com o contexto da task.
A `dag_policy` verifica novamente o pedido no DAG selecionado, incluindo
tarefas mapeadas. A `task_policy` envolve o método público `pre_execute`
dos operadores concretos para verificar o estado imediatamente antes da
execução, preservando o método próprio. O consumidor não tem de instalar um
callback. Um operador mapeado ainda sem método concreto depende da verificação
no carregamento pelo worker. Uma alteração posterior a essa verificação pode
exigir drenagem. Callbacks `on_execute` podem absorver exceções. Pausa e tags
são apenas apresentação.

Para verificar a política num ambiente isolado, indicar a imagem Airflow 3.4.1
local previamente auditada e identificada pelo ID Docker. O ensaio usa código
administrativo do checkout com três projetos sintéticos e SQLite temporário.

```sh
python3 validation/dags/guard.py --image "$AIRFLOW_IMAGE_ID"
```

O antigo argumento para a pasta de um consumidor deixou de ser necessário.
O ensaio exige que não se execute o corpo da task nem se publique o Asset
nos casos negativos. O parsing mapeado usa contexto simulado. Confirmar no
worker real antes de promover, em especial após mudança de versão do SDK.

Estes controlos destinam-se a autores de DAG de confiança. Não constituem uma
sandbox contra código arbitrário ou administração privilegiada. Se os controlos
necessários não forem garantidos, usar preview isolado ou não promover o código.
Preservar `is_paused` e a intenção operacional; não ativar DAGs automaticamente
só porque um pedido terminou. Revogação efetiva/reconfiguração incompatível exige
drenagem segura; não retira retroativamente credenciais de uma task em execução.
Não elimina dados, recursos partilhados ou checkpoints automaticamente.

## Estado da implementação

O PR #16 ativou os workflows na main protegida. Os pedidos #6/#7 geraram os PRs
#23/#24 através do GitHub Actions App, com commits verificados pelo GitHub e CI
curto. A aprovação efetiva continua a depender do merge pelo administrador; o
resultado do provisionamento é registado separadamente no issue.
Os dois pedidos sintéticos foram aprovados pelo proprietário, provisionados e
validados no worker; os issues fecharam automaticamente com comprovativos.
Evidência: `docs/evidence/CONNECTION-APPROVAL-E2E.json`. Isto não aprova os
restantes recursos nem demonstra o deployment integral de produção.

A descoberta precisa dos objetos completos dos commits históricos: um checkout
parcial pode tentar obter blobs depois de a action retirar a chave read-only.
Os jobs administrativos de origem usam fetch completo e não executam o código.

O GitHub também pode exigir autorização para executar CI de PRs criados pelo
bot. O job `managed-authorization-ci` usa exclusivamente código de main e a
identidade temporária do job em ubuntu-latest. Se a API recusar a atualização
da branch ou o CI, encaminhar para o administrador. Não existe fallback para
o keyring. Só autoriza esse CI
quando o PR pertence ao bot do manager, ao mesmo repositório, e altera um único
registo JSON limitado e válido. Compara SHAs imutáveis e exige código herdado
da main protegida; se necessário pede primeiro a atualização nativa da branch.
Nunca aprova recursos, deixa reviews ou faz merge. PRs com código ou origem
externa não são admitidos por este mecanismo.

## Apresentação dos cinco tipos de pedidos

O formato de apresentação **v5** é independente do contrato v1 e do seu hash.
Issues de Connection, Runtime, Resource, Access e Security Exception mostram
apenas o contrato YAML, com Unicode legível, sem wrapping introduzido pelo
emissor. Strings multiline usam blocos literais quando o YAML o permite;
aspas/escapes continuam a representar exatamente tabs, CRLF e espaços finais.
U+0085 (NEL) exige double quotes e `\N`, evitando a normalização YAML para espaço/LF.
Não se reescrevem nem se traduzem as justificações. O schema aceita acentos,
parágrafos e texto natural dentro dos limites existentes.

`scripts/request_presentation.py` é o renderer comum aos issues e aos contratos
nos novos PRs de autorização. A cerca Markdown tem mais backticks que qualquer
sequência do conteúdo, mantendo HTML, menções e comandos como texto literal.
Os metadados ocultos escapam delimitadores HTML sem modificar os valores JSON.
UTF-8 e escaping JSON no transporte são independentes dos escapes YAML visíveis.

Os renderers antigos, incluindo v4 e o marcador legado de Connections, ficam
congelados para verificação exata dos pedidos existentes. O parser v5 mantém
a comparação integral com o renderer; a validação posterior continua a exigir
origem Git imutável, repositório/branch autorizados, bindings e fingerprint.
A apresentação não concede recursos nem altera identidade do aprovador.

Para atualizar os pedidos abertos existentes, usar o checkout Git autorizado
de cada projeto, sem executar código consumidor:

```sh
export RESOURCE_SOURCE_REPOSITORY=/checkout/autorizado/do/projeto
python scripts/migrate_request_presentation.py --project-id PROJETO
python scripts/migrate_request_presentation.py --project-id PROJETO --write
```

O primeiro comando inventaria todos os pedidos operacionais abertos e valida
o projeto selecionado, sem escrever. O segundo valida todo o lote antes da
primeira escrita, verifica novamente o corpo/estado corrente, faz PATCH apenas
de `body` e valida uma nova leitura da API. Erros interrompem o processo;
uma repetição retoma o lote sem duplicar issues. Outros projetos no inventário
precisam do seu próprio checkout e execução. A descoberta normal também migra
pedidos abertos com hash idêntico, preservando a sua proveniência original.

Uma migração visual conserva contrato, SHA de origem, path, bindings, hash e
aprovações. Não cria/substitui/fecha pedidos nem altera labels, milestone,
comentários ou hierarquia. Contratos divergentes são recusados; alterações
semânticas continuam a exigir o lifecycle de autorização existente.
