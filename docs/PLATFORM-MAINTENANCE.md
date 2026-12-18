# Platform Maintenance

Manual Actions workflow, repository review is the default and read-only. Only the repository owner on protected main can run it. No branch, volume, image, backup, credential or DAG is removed, started or changed.

- Repository: native branch/PR history, grouped immutable requests, malformed requests, and a bounded sample of up to 100 Actions runs with average queue and wall time. These are candidates for review, not deletion authorization or billed compute.
- DEV or PRD: owner-controlled administrative runner and corresponding GitHub Environment; fixed health, certificate, local encrypted backup checksum and storage checks. No workflow executes consumer code. The optional incident job accepts only fixed check IDs, and deduplicates per environment; it does not send SMTP or perform remediation.

An existing local archive checksum is not evidence of recoverability or external backup. Real restoration on a second isolated host, external destination authorization, RPO/RTO, credential recovery and production isolation remain independently required. A failed or missing check is not PASS. See #78.

## Comparar janelas e segurança

Em scope repository, preencher baseline_start e comparison_start com instantes UTC (YYYY-MM-DDTHH:MM:SSZ) e window_minutes (5–60) para comparar períodos completos, iguais e não sobrepostos. O inventário pagina, deteta truncamento/duplicação e usa intervalos semiabertos; reduz a duração se atingir o limite. O resultado inclui conclusões, mix de eventos, medianas de fila e duração observada. Não é um cálculo de custo/CPU e não prova causalidade. Sem datas continua a amostra recente de até 100 runs.

A revisão administrativa usa os controlos fixos GH-01 a GH-15 de policies/github-security.json e exclusivamente GETs nativos. FAIL é configuração observada em desacordo; NOT_VERIFIED é resposta ausente, incompleta ou sem acesso. O GITHUB_TOKEN de leitura poderá não obter configurações de administração: o relatório não certifica o que não consegue ler. A falha observada torna o job não conforme; não se altera configuração automaticamente.

Storage passa a ter check próprio; aviso com menos de 5 GiB ou 10% livres (limiares conservadores de revisão, não reservas nem RPO). A falta de prova de DR independente permanece documentada.

Os resultados fixos dos quatro controlos também ficam no log, sem detalhes de
credenciais, além do Job Summary. Uma falha de SMTP é distinta de uma falha de
reconciliação. O envio confirma pré-requisitos antes de montar a credencial e
devolve apenas códigos fixos de diagnóstico.

O envio de incidentes conserva um recibo privado em `generated/alerts` por issue
e ambiente, sob lock nativo. Uma aceitação SMTP confirmada não é repetida se a
publicação no GitHub falhar. Pré-requisitos comprovadamente ausentes podem ser
reavaliados pela execução seguinte. Um envio interrompido ou sem confirmação fica
UNCONFIRMED e exige verificar a entrega nativa antes de decidir repetir: SMTP
não oferece chave de idempotência. O alerta continua pendente e o job não reporta
sucesso. Apenas a label de entrega é removida; outras classificações são preservadas.
Não se repetem tasks, provisionamentos ou deployments por causa do canal de alerta.
