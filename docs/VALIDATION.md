# Validação da fase 1 — 12-12-2026

Preparação: catálogo e testes de fronteira passam; nova branch órfã publicada,
commit raiz assinado `0a11c8885c9317395d6a397c18366475c258dc69`, sem parents.
Apenas `.gitignore` e o esqueleto `airflow/`; nenhuma alteração de branches atuais.
Repositório gestor criado privado; deploy key da Casa Inteligente read-only.

PostgreSQL 18.7 existente: nova base/role `airflow_metadata`, limite 40 ligações,
sem privilégios administrativos; certificado CN próprio emitido pela CA existente.
HBA/TLS/serviços/PIF preservados. Volumes novos próprios inicializados com UID1000.
Runner oficial 2.339.0 obtido com SHA-256 verificado, registado apenas no gestor,
label exclusiva; unidade user ativa e versionada em sysworkspace.

Instalação e ensaios de runtime ainda em execução neste commit inicial. A revisão
final deste ficheiro registará as observações reais, incluindo limitações.
