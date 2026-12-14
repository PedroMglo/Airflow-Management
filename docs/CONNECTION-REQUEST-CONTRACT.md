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

A primeira implementação permite apenas o provider oficial PostgreSQL 7.1.2 e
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

A validação usa `PostgresHook.test_connection()` / SELECT 1. O teste negativo real
confirmou que ambos os registos visuais, mesmo com certificados de cliente,
falham a autenticação SCRAM sem a password do backend. Recursos pendentes ou
revogados continuam sujeitos ao gate de execução; a existência do registo visual
não concede execução nem acesso PostgreSQL. Credenciais não passam a ser geridas
pela UI e não são guardadas na base de metadados.

## Pedido, PR de autorização e provisionamento

1. A descoberta lê objetos Git imutáveis e valida schema, provider, âmbito,
   dependências e secrets, sem executar código consumidor.
2. Cria ou reutiliza o issue canónico. O corpo visível contém o contrato uma
   única vez. Metadados de integridade e proveniência acompanham o pedido.
3. Prepara ou atualiza automaticamente um PR de autorização por projeto, com referência às issues,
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
o `pre_execute` público que falha antes da task, incluindo tasks já enfileiradas.
Callbacks `on_execute` não constituem bloqueio: a versão instalada pode absorver
essas exceções. Pausa e tags são apenas apresentação.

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
credencial já autorizada no keyring local, sem a exportar. Só autoriza esse CI
quando o PR pertence ao bot do manager, ao mesmo repositório, e altera apenas
registos JSON limitados e válidos. Compara SHAs imutáveis e exige código herdado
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

O fluxo atual agrupa pedidos por projeto num PR cumulativo, com atualização automática da branch e CI curto. Ver [aprovações agrupadas](BATCHED-RESOURCE-APPROVALS.md).
