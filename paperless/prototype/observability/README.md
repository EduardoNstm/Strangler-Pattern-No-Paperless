# Observabilidade integrada

Overlay do Compose para logs, métricas e tracing do Paperless, OCR e Search. Os arquivos de configuração e o dashboard estão em `config/`.

## Componentes

- **OpenTelemetry Collector:** recebe logs e traces dos serviços.
- **Loki:** recebe logs estruturados via OTLP; mantém retenção de sete dias no volume nomeado.
- **Jaeger:** armazena traces distribuídos correlacionados por `trace_id`.
- **Prometheus:** coleta métricas do Paperless, OCR, Search e cAdvisor.
- **cAdvisor:** expõe CPU e memória por container sem publicar a porta no host.
- **Grafana:** dashboard integrado de disponibilidade, latência, falhas, recursos e logs.

As portas do Grafana ficam limitadas a `127.0.0.1`. A stack de telemetria não publica portas de ingestão na rede externa. O arquivo seguro de logs do Collector também é mantido no volume `paperless-otel-logs`.

## Preparar credenciais privadas

Com a stack base já configurada, gere tokens distintos e uma senha do Grafana. O comando não imprime os segredos; mantenha o diretório de saída fora do Git:

```bash
python3 scripts/prepare_observability.py \
  --search-env-file prototype/ci-cd/.env \
  --output /opt/paperless-observability/private
```

O arquivo resultante é `/opt/paperless-observability/private/observability.env`. Não o copie para a wiki ou para o repositório.

## Subir a composição

Na raiz do repositório Paperless:

```bash
OBS_ENV=/opt/paperless-observability/private/observability.env
bash prototype/ci-cd/scripts/deploy-azure.sh \
  --no-build \
  --observability-env-file "$OBS_ENV" \
  --timeout 300
```

O deploy preserva os volumes nomeados. O script valida os serviços, a API do Paperless e o endpoint de saúde do Grafana.

Para validar somente a composição sem iniciar containers:

```bash
python3 scripts/check_search_compose.py \
  --env-file prototype/ci-cd/.env \
  --observability
```

## Consultas úteis

- Prometheus: `up`, `search_http_requests_total`, `ocr_processing_seconds_*`, `container_cpu_usage_seconds_total` e `container_memory_working_set_bytes`.
- Loki: `{service_name=~"paperless|ocr|search"}`.
- Jaeger: filtre por serviço `paperless`, `ocr` ou `search` e correlacione pelo `trace_id`.

Na VM, acesse Grafana por túnel SSH: `ssh -L 13000:127.0.0.1:13000 group2@<ip-da-vm>`, depois abra `http://127.0.0.1:13000`. Consulte a senha no arquivo privado da VM; não a registre em evidências.
