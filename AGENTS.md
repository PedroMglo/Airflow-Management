# Airflow-Management

Gestor exclusivo da infraestrutura Airflow e runtimes dos projetos. Sem código
consumidor, dados ou secrets. Alterações do host ficam em sysworkspace com commit.
Não modificar PIF, branches existentes nem serviços externos. Preservar trabalho
concorrente. Manter hooks e assinatura YubiKey ativos. Não montar docker.sock.
Catálogo fixa SHAs completos; workers usam GitDagBundle oficial. Dependências de
projetos ficam isoladas dos pacotes Airflow. Antes de promover: validar catálogo,
locks, imagem, imports e dbt parse; só promover releases compatíveis. Nunca apagar
volumes ou restaurar sobre uma base ativa. SSH deploy keys read-only por projeto.
