# Lab 9 — Atividade 2 — Observabilidade e Monitoramento

A versão publicada inclui a [composição de observabilidade](../../../paperless/prototype/observability/docker-compose.yml), a [configuração do OpenTelemetry Collector](../../../paperless/prototype/observability/config/collector.yml) e as [regras de alerta do Prometheus](../../../paperless/prototype/observability/config/alerts.yml).

### Objetivo

Acompanhar o comportamento do Paperless, OCR e Search no staging e demonstrar como métricas, logs e traces ajudam a localizar uma falha. O ensaio consistiu em parar o Search, observar o alerta e verificar a recuperação.

Para abrir o Grafana da demonstração, siga o [passo a passo de acesso à VM](Lab9-Atv3.md#acesso-para-o-professor-e-os-colegas).

### Estrutura Implementada

A composição está em [`prototype/observability/`](https://gitlab.com/jala-university1/cohort-3/PT.CSSD-365.GA.T2.26.M2/SB/grupo2/paperless/-/tree/6a5b45b3/prototype/observability) no repositório Paperless.

| Arquivo | Finalidade |
|---|---|
| `docker-compose.yml` | Adiciona OpenTelemetry Collector, Loki, Jaeger, Prometheus, Grafana e cAdvisor à composição integrada. |
| `config/bridge.py` e `config/collector.yml` | Encaminham sinais de telemetria e exportam logs estruturados via OTLP para Loki e traces para Jaeger. |
| `config/loki.yml` | Configura o armazenamento dos logs. O Collector também grava uma cópia rotacionada em `paperless-otel-logs`. |
| `config/prometheus.yml` e `config/alerts.yml` | Coletam amostras a cada 15 segundos e definem alertas de indisponibilidade, atraso de indexação e quarentena. |
| `config/integration.json` | Define o painel **Ingestion, OCR, indexing and query**, com sinais da aplicação e CPU e memória dos contêineres. |

### 1. Fluxo da Telemetria

A stack integrada no Azure envia eventos de Paperless, OCR e Search ao OpenTelemetry Collector. O Collector envia os logs estruturados ao Loki e mantém uma cópia rotacionada no volume `paperless-otel-logs`. Os traces seguem para o Jaeger. O Prometheus coleta métricas da aplicação, e o cAdvisor coleta CPU e memória dos contêineres. O Grafana reúne as visualizações.

```mermaid
flowchart LR
  A["Paperless, OCR e Search"] -->|"logs e traces OTLP"| O["OpenTelemetry Collector"]
  O -->|"logs estruturados"| L["Loki"]
  O -->|"traces distribuídos"| J["Jaeger"]
  O -->|"cópia rotacionada"| V[("paperless-otel-logs")]
  A -->|"métricas de aplicação"| P["Prometheus"]
  C["cAdvisor"] -->|"CPU e memória"| P
  L --> G["Grafana"]
  J --> G
  P --> G
```

OCR e Search emitem eventos estruturados em JSON. O bridge encaminha os campos de operação, status e duração quando estão presentes. O Loki identifica o serviço em `service_name` e mantém o `trace_id` dos eventos associados a um trace. No ambiente de laboratório, o nome do volume é `capstone-azure-staging-v1-paperless-otel-logs` e o arquivo rotacionado fica em `/var/lib/otel/safe-logs.jsonl`.

| O que acompanhar | Painel ou sinal |
|---|---|
| Disponibilidade de Paperless, OCR, Search e cAdvisor | **Availability**, consulta `up`. |
| Processamento e latência do OCR | **OCR jobs** e **OCR latency**, que usa o tempo total e a contagem das operações. |
| Resposta do Paperless e do Search | **Application latency (ms)**, **SEARCH requests** e **Query latency (seconds)**. |
| Uso de recursos | **Container CPU usage (cores)** e **Container memory working set (bytes)**, via cAdvisor. |
| Indexação externa | **Indexing pending**, **Indexing lag** e **Quarantine**. |

### 2. Matriz de Execução e Evidências

A validação foi feita no staging Azure na noite de **29/11/2026**, no horário de Recife.

| Sinal | Resultado observado |
|---|---|
| Disponibilidade | Paperless, OCR, Search e cAdvisor em `UP` antes da parada e após a recuperação. |
| Painel integrado | Séries de processamento e latência do OCR, requisições do Search, indexação, falhas, CPU e memória. |
| Logs no Loki | O ID do teste funcional encontrou 10 registros do Paperless, 10 do OCR e 3 do Search. |
| Traces no Jaeger | O mesmo ID, `6dc22e31ace24bf98e56ebed7ac287a8`, reuniu **52 spans** dos três serviços. |

**Alvos do Prometheus e métricas no Grafana**

![Quatro alvos disponíveis no Prometheus](evidencias/Atv2/prometheus-targets.png)

![Disponibilidade, indexação e processamento OCR no Grafana](evidencias/Atv2/grafana-dashboard-top.png)

[Dashboard completo com requisições do Search, CPU e memória](evidencias/Atv2/grafana-dashboard-full.png)

**Logs centralizados e tracing distribuído**

No Explore do Grafana, a consulta ao Loki reúne registros dos serviços por `service_name`. A captura do Jaeger mostra uma operação do Paperless com chamadas ao Search, distribuídas em 43 spans ao longo de 2,14 s. Esse tempo descreve uma execução do laboratório.

![Logs centralizados no Loki](evidencias/Atv2/grafana-loki-explore.png)

![Trace distribuído entre Paperless e Search](evidencias/Atv2/jaeger-trace.png)

**Correlação no teste funcional**

No [fluxo autenticado da Atividade 3](Lab9-Atv3.md#2-fluxo-funcional-em-staging), usamos o mesmo identificador para consultar o Jaeger e filtrar os eventos no Loki. Esse segundo trace cobre Paperless, OCR e Search. O [resultado da consulta de correlação](evidencias/Atv2/correlacao-trace.jsonl) registra o ID, a contagem dos 52 spans e os eventos encontrados por serviço.

### 3. Troubleshooting do Search

Ao parar o Search, a métrica `up{job="search"}` caiu para zero, enquanto os outros três alvos permaneceram disponíveis. O Prometheus registrou `ServiceUnavailable` em `firing` após a janela de um minuto da regra. Os logs no Loki registraram a atividade do Paperless no intervalo, incluindo eventos HTTP e de tarefas. A causa do incidente foi a parada planejada do contêiner.

| Horário (UTC, 30/11/2026) | Observação |
|---|---|
| 01:06:52 | Parada do contêiner do Search. |
| 01:07:32 | Início do estado ativo da regra para o alvo Search. |
| 01:17:37 | Search em `up = 0` e alerta em `firing`. Os outros três alvos continuavam em `up = 1`. |
| 01:17:38 | O mesmo contêiner foi iniciado novamente. |
| 01:18:35 | Prontidão do Search em HTTP 200, quatro alvos em `up = 1` e alerta encerrado. |

O Search voltou a responder após iniciarmos o mesmo contêiner, com os volumes preservados. Às **01:18:35 UTC**, **57 segundos** após o comando, o Prometheus confirmou os quatro alvos em `UP` e o alerta encerrado. As sondas estão no [registro da recuperação](evidencias/Atv3/recuperacao.jsonl).

**Queda de disponibilidade e alerta**

![Série do Search cai para zero no Grafana](evidencias/Atv3/grafana-incident-availability.png)

![Alerta ServiceUnavailable em firing](evidencias/Atv3/prometheus-alert-firing.png)

![Logs do intervalo do incidente](evidencias/Atv3/loki-incident-logs.png)

### Como Reproduzir

**Validar métricas, logs e traces no Grafana**

1. Abra o Grafana pelo [túnel SSH da Atividade 3](Lab9-Atv3.md#acesso-para-o-professor-e-os-colegas). Em **Dashboards**, selecione **Ingestion, OCR, indexing and query**. No painel **Availability**, confira se as quatro séries aparecem em `1`.
2. Em **Explore**, selecione **Prometheus** e execute `up{job=~"paperless|ocr|search|cadvisor"}`. Selecione **Loki** e execute `{service_name=~"paperless|ocr|search"}` para ver os logs dos três serviços.
3. Para consultar a correlação registrada no laboratório, escolha o intervalo de **29/11/2026, 22:23, no horário de Recife** (30/11/2026, 01:23 UTC) e filtre no Loki pelo ID abaixo. No **Explore**, selecione **Jaeger** e consulte o mesmo ID. As capturas e o registro estruturado acima preservam a conferência histórica.

```logql
{service_name=~"paperless|ocr|search"} | trace_id="6dc22e31ace24bf98e56ebed7ac287a8"
```

**Repetir a investigação do incidente**

Em uma janela combinada com o grupo, acesse a VM por SSH e pare somente o contêiner Search da composição do laboratório. Confirme no terminal que o estado mudou.

```bash
docker stop capstone-azure-staging-search-service-1
docker ps -a --filter name=capstone-azure-staging-search-service-1
```

Acompanhe `up{job="search"}` e aguarde `ServiceUnavailable` entrar em `firing`. O estado pode ser consultado em Explore com a fonte Prometheus e a expressão `ALERTS{alertname="ServiceUnavailable",job="search",alertstate="firing"}`. Na fonte Loki, use o mesmo intervalo para investigar quais serviços continuaram emitindo eventos. Depois, inicie o mesmo contêiner.

```bash
docker start capstone-azure-staging-search-service-1
curl -sS -o /dev/null -w 'Search: %{http_code}\n' http://127.0.0.1:18081/health/ready
```

Confirme o retorno da prontidão, da coleta e o encerramento do alerta.

[Atividade 1 — CI/CD](Lab9-Atv1.md) · [Atividade 3 — Deploy funcional](Lab9-Atv3.md)
