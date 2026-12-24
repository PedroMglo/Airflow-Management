# Gateway TCP para endpoint privado

O gateway aceita TCP na porta 2222 da rede interna do projeto e encaminha a ligação para um único peer SSH privado na porta 2222. A imagem contém a configuração do Nginx. O cliente SSH continua a verificar a chave de host no destino e apresenta a identidade do seu domínio.

1. Construa e audite a imagem a partir deste diretório. Registe o ID da imagem e o resultado da análise no pedido do ambiente. Prepare a rede de saída dedicada e autorize apenas o peer revisto na porta 2222.
2. No estado privado do ambiente, defina `PROJECT_TCP_GATEWAY_IMAGE`, `PROJECT_TCP_GATEWAY_CONTAINER`, `PROJECT_TCP_GATEWAY_HOST`, `PROJECT_TCP_GATEWAY_NETWORK`, `PROJECT_TCP_GATEWAY_OUTBOUND_NETWORK` e `PROJECT_TCP_GATEWAY_PEER_IP`. Valide a configuração com `docker compose config` antes da janela de aplicação.
3. Registe o alias, a porta, a imagem, o container e a rede interna em `environment_overrides.<dev|prd>.network_destinations` pelo processo de [endpoints privados](../../docs/GITOPS-DEPLOYMENT.md#serviços-privados-por-consumidor). Só o worker aprovado e o gateway pertencem à rede interna. O Compose publica zero portas no anfitrião.
4. Confirme a versão da imagem, o destino TCP, a chave de host e a resposta MCP a partir do worker após a reconciliação. Se o ensaio falhar, reponha o binding e a imagem anteriores pela mesma janela revista.
