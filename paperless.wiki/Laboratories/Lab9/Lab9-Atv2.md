# Lab 9 — Atividade 2 — Observabilidade e monitoramento

A stack integrada no Azure envia eventos de Paperless, OCR e Search ao
OpenTelemetry Collector. O Collector envia os logs estruturados ao Loki e
mantém uma cópia rotacionada no volume `paperless-otel-logs`. Os traces seguem
para o Jaeger. O Prometheus coleta métricas da aplicação e o cAdvisor coleta CPU
e memória dos contêineres. O Grafana reúne as visualizações.

A configuração está em `paperless/prototype/observability/`. O dashboard
**Ingestion, OCR, indexing and query** acompanha disponibilidade, latência,
indexação, falhas e recursos. A captura do Prometheus mostra Paperless, OCR,
Search e cAdvisor em `UP`.

![Quatro alvos ativos no Prometheus](evidencias/Atv2/prometheus-targets.png)

![Disponibilidade, indexação e atividade OCR no Grafana](evidencias/Atv2/grafana-dashboard-top.png)

[Dashboard completo](evidencias/Atv2/grafana-dashboard-full.png)

No Explore do Grafana, a consulta ao Loki reúne registros dos serviços por
`service_name`. O Jaeger mostra uma operação do Paperless com chamadas
ao Search, distribuídas em 43 spans ao longo de 2,14 s. Esse tempo descreve
uma execução do laboratório.

![Logs centralizados no Loki](evidencias/Atv2/grafana-loki-explore.png)

![Trace distribuído entre Paperless e Search](evidencias/Atv2/jaeger-trace.png)

## Incidente simulado

Ao parar o Search, a métrica `up{job="search"}` caiu para zero, enquanto os
outros três alvos permaneceram disponíveis. O Prometheus registrou
`ServiceUnavailable` em estado `firing`. Os logs no Loki registraram a
atividade do Paperless no intervalo. A causa do incidente foi a parada planejada
do contêiner.

O Search voltou a responder após iniciar o mesmo contêiner. Às 01:18:35 UTC, o Prometheus confirmou os quatro alvos em UP e o alerta encerrado. A saída está no [registro da recuperação](evidencias/Atv3/recuperacao.jsonl).

![Queda da série Search no painel de disponibilidade](evidencias/Atv3/grafana-incident-availability.png)

![Alerta ServiceUnavailable em firing](evidencias/Atv3/prometheus-alert-firing.png)

![Logs do intervalo do incidente](evidencias/Atv3/loki-incident-logs.png)

## Correlação no teste funcional

O fluxo autenticado do staging produziu o trace
`6dc22e31ace24bf98e56ebed7ac287a8`, com **52 spans** entre Paperless, OCR e
Search. A consulta ao Loki pelo mesmo identificador encontrou 10 registros
do Paperless, 10 do OCR e 3 do Search. O [resultado da consulta](evidencias/Atv2/correlacao-trace.jsonl)
registra os valores observados. A captura anterior do Jaeger mostra outro
trace de diagnóstico, com 43 spans entre Paperless e Search.
