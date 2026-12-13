# Arquitetura e publicação

Registar as fontes, os responsáveis, a chave estável, o destino físico e os
consumidores de cada produto. Identificar os Assets produzidos e consumidos.
Publicar apenas após carga e qualidade bem-sucedidas. Usar TaskFlow e providers
oficiais. Não fazer I/O na importação dos DAGs.

Para dlt, documentar o cursor, a janela de atraso, a chave de deduplicação,
a estratégia de escrita e o isolamento do estado por pipeline e ambiente.
Para dbt, identificar sources, staging, intermediate e marts com source()/ref().
Indicar onde são necessários contratos nativos, histórico de alterações por
snapshot, dimensões, factos ou modelos incrementais e a respetiva unique_key.
Justificar o que não se aplica.
