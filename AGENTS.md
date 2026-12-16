# Airflow-Management

Gestor exclusivo da infraestrutura Airflow e runtimes dos projetos. Sem código
consumidor, dados ou secrets. Alterações do host ficam em sysworkspace com commit.
Não modificar PIF, branches existentes nem serviços externos. Preservar trabalho
concorrente. Manter hooks e assinatura YubiKey ativos. Não montar docker.sock.
Catálogo fixa SHAs completos; workers usam GitDagBundle oficial. Dependências de
projetos ficam isoladas dos pacotes Airflow. Antes de promover: validar catálogo,
locks, imagem, imports e dbt parse; só promover releases compatíveis. Nunca apagar
volumes ou restaurar sobre uma base ativa. SSH deploy keys read-only por projeto.

Agentes administrativos usam uma identidade própria com acesso limitado à tarefa.
Uma publicação de engenharia através da ligação autorizada pelo proprietário
conserva a identidade dessa ligação. Uma proposta ou parecer do agente não é
revisão administrativa. Não obter credenciais ou chaves do proprietário. A
autorização administrativa exige a identidade humana registada e os checks e
a revisão nativos. Ver `docs/GITHUB-SECURITY.md`.

Para integrar alterações de Engineering na main, usar os locks do runner
na ordem DEV → PRD. Respeitar os estados APPLYING e RESUMING e as janelas de rollout
registadas no issue. Ver `docs/GITOPS-DEPLOYMENT.md`.

Nas alterações de DAGs ou do standard de consumidores, verificar o OBS-01 e
reusar os recibos e os mecanismos nativos de Airflow, dlt, dbt e OpenLineage.
Preservar a diferença entre escrita confirmada, qualidade, publicação e
entrega de Asset. Usar só fixtures sintéticas nos gates estáticos.
