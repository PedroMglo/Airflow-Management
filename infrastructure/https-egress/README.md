# Acesso HTTPS externo por projeto

Usar este proxy para pedidos `access` TCP 443 quando o fornecedor publica uma API
HTTPS sem endereços IP reservados para o consumidor. O pedido mantém o hostname
oficial. O gestor associa um listener CONNECT distinto a cada hostname e projeto
e acrescenta a configuração efetiva ao fingerprint aprovado.

Gerar `squid.conf` com `python3 -m validation.https_egress` a partir de um objeto JSON
que mapeia cada porta de escuta para um hostname literal. Construir a imagem com
`infrastructure/https-egress/Dockerfile`, `--build-arg REVIEWED_SQUID` com a
referência e o digest da imagem base revista, e o diretório que contém apenas
esse `squid.conf` como contexto. Guardar o digest
efetivo e o SHA-256 do ficheiro. O Squid aceita CONNECT na porta 443 do destino
associado ao listener, preserva a validação TLS pelo cliente e não faz cache.

Registar os destinos em `network_destinations` da autoridade do ambiente. Cada
registo define `ports: [443]` e `https_proxies`, com a identidade do projeto como
chave. Para cada destino, usar os campos `container`, `host`, `port`,
`worker_network`, `outbound_network`, `image` e `config_sha256`. Os dois últimos
identificam a imagem construída e a configuração gerada. Os nomes das redes são
`<compose-project>_<project>-https-proxy` e
`<compose-project>_<project>-https-outbound`, com o projeto Compose do Airflow
correspondente ao ambiente.

Provisionar o proxy aprovado com o Compose desta pasta e os cinco valores
`PROJECT_HTTPS_*` do registo. O Compose cria uma rede interna para o worker e uma
rede de saída exclusiva do proxy, sem portas publicadas. O Compose do Airflow
associa a rede interna ao worker dedicado. A reconciliação verifica o digest da
imagem e do ficheiro em execução, os membros das redes, a identidade, o modo de
leitura e a ausência de portas publicadas. A ACL do worker recebe o endereço
interno do proxy apenas com as portas dos pedidos aprovados. Alterações à lista
mudam o digest e requerem nova aprovação.

Validar cada listener a partir do worker com uma operação sintética autorizada
antes de ativar os DAGs. Verificar a recusa de destino alternativo, túnel para
outra porta, ligação direta e acesso por outro worker. Drenar o worker ao trocar
um proxy ou retirar uma autorização, de acordo com o processo do gestor.

O [recibo do ensaio](../../docs/evidence/HTTPS-EGRESS-VALIDATION.json) identifica
a imagem, a configuração sintética e os controlos verificados.

A documentação do Squid descreve a correspondência de `dstdomain` e a ordem de
aplicação de `http_access`. [ACLs](https://www.squid-cache.org/Doc/config/acl/) ·
[http_access](https://www.squid-cache.org/Doc/config/http_access/)
