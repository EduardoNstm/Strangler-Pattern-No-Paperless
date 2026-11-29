# Relatório de troubleshooting — Laboratório 9

> Preencher após a simulação controlada na VM. Não registrar credenciais, conteúdo de documentos ou tokens.

## Simulação controlada

Execute apenas na stack de laboratório/staging, com usuários avisados: a etapa interrompe temporariamente o serviço Search.

```bash
docker compose \
  --env-file prototype/ci-cd/.env \
  --env-file /opt/paperless-observability/private/observability.env \
  -f docker/compose/docker-compose.ocr-poc-integration.yml \
  -f docker/compose/docker-compose.search-integration.yml \
  -f docker/compose/docker-compose.search-build.yml \
  -f prototype/ci-cd/docker-compose.override.yml \
  -f prototype/observability/docker-compose.yml \
  stop search-service
```

Aguarde pelo menos 75 segundos para a regra `ServiceUnavailable` (scrape a cada 15 s, `for: 1m`) e observe no Grafana o alvo `search` como indisponível. No Explore do Loki, consulte `{service_name="search"}` para inspecionar os eventos anteriores à parada; confira também `docker compose ps` e a regra de alerta. Recupere o serviço com o mesmo comando Compose, substituindo `stop` por `start search-service`, e confirme que `up{job="search"}` volta a 1 e o alerta limpa. Registre o resultado real abaixo.

## Registro da ocorrência

- Data/hora (UTC): **pendente**
- Serviço/cenário: **Search indisponível de forma controlada**
- Ambiente/revisão: **pendente**
- Impacto observado: **pendente**

## Diagnóstico

- Sintoma reproduzido: **pendente**
- Métrica/alerta Prometheus: **pendente**
- Logs Loki (serviço e intervalo): **pendente**
- Trace Jaeger (`trace_id`, se aplicável): **pendente**
- Causa raiz: **pendente**

## Correção e recuperação

- Ação tomada: **pendente**
- Comando/alteração: **pendente; registrar sem segredos**
- Healthchecks depois da recuperação: **pendente**
- Resultado final: **pendente**

## Evidências

- Captura Grafana: **pendente**
- Captura Logs/Explore Loki: **pendente**
- Captura ou saída dos healthchecks: **pendente**

Não marcar a ocorrência como concluída até reproduzir e recuperar a falha na VM. Não inventar métricas ou capturas para completar este relatório.
