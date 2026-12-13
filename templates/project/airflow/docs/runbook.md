# Operação

Documentar o SLA, alertas, diagnóstico por run_id, consultas de qualidade,
localização dos artefactos dbt e identificação dos datasets em Marquez.
Nunca registar credenciais. Identificar Connections e pools autorizados.

Antes de reprocessar, identificar o intervalo, o último checkpoint confirmado
e o risco de duplicação. Serializar escritores do mesmo estado dlt. Ensaiar
retries, backfill limitado e recuperação após falha parcial. Uma falha de
qualidade impede publicação. Uma indisponibilidade de lineage requer reenvio
de eventos preservados sem repetir ingestão. Reverter código por SHA mantém
os dados e checkpoints. Restauros exigem autorização e destino isolado.
