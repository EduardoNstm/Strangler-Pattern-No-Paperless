# Deploy e observabilidade — Laboratório 9

## Pré-requisitos

- Repositórios Paperless, OCR e Search na VM, nas revisões previstas pelo deploy.
- Docker Engine e Docker Compose v2 funcionando.
- Arquivo `prototype/ci-cd/.env` preenchido com credenciais privadas geradas pelo script de deploy.
- Para observabilidade, ambiente privado gerado por `scripts/prepare_observability.py` e armazenado fora do repositório.

Não coloque tokens, senhas, arquivos `.env`, documentos de teste ou logs brutos na wiki ou nas evidências.

O ambiente de deploy usa busca `legacy` por padrão para não habilitar um índice externo sem reconciliação. Antes de ativar `PAPERLESS_SEARCH_MODE=external`, siga o [runbook de ativação da busca externa](../../paperless.wiki/Operations/Cutover-da-Busca-Externa.md) no ambiente: execute backfill, auditoria recente, obtenha a geração e valide uma consulta autorizada com usuário real. Não defina `PAPERLESS_SEARCH_EXPECTED_GENERATION`; o runbook registra que isso quebra consultas no cliente atual.

## Diagramas

```mermaid
flowchart LR
  V[Validate] --> B[Build Paperless, OCR, Search]
  B --> T[Unit, contract, integration, E2E]
  T --> P[Push versioned images]
  P --> D[Azure deploy]
  D --> H[Healthchecks]
```

```mermaid
flowchart LR
  P[Paperless] -->|OTLP logs and traces| C[OpenTelemetry Collector]
  O[OCR] -->|OTLP logs and traces| C
  S[Search] -->|OTLP logs and traces| C
  C --> L[Loki]
  C --> J[Jaeger]
  P -->|metrics| M[Prometheus]
  O -->|metrics| M
  S -->|metrics| M
  A[cAdvisor] -->|container CPU and memory| M
  M --> G[Grafana]
  L --> G
  J --> G
```

## Deploy integrado

No runner Azure, configure `PAPERLESS_PERSISTENT_ENV_FILE` e
`PAPERLESS_PERSISTENT_OBS_ENV_FILE` com os caminhos dos arquivos privados
disponíveis no executor Docker. O script reaproveita esses arquivos quando
o checkout do job é limpo, preservando as credenciais dos volumes existentes.

Na raiz do Paperless, confira primeiro o estado da stack atual e a branch/revisão. O deploy atualiza os containers sem remover volumes:

```bash
git status --short --branch
bash prototype/ci-cd/scripts/deploy-azure.sh --timeout 300
```

Para incluir Prometheus, Grafana, Loki, Jaeger e cAdvisor:

```bash
bash prototype/ci-cd/scripts/deploy-azure.sh \
  --no-build \
  --observability-env-file /opt/paperless-observability/private/observability.env \
  --timeout 300
```

O segundo comando usa as imagens locais já preparadas. Para atualizar código, publique/aplique a revisão aprovada e faça o build explicitamente; não substitua as credenciais persistidas da VM.

## Healthchecks

```bash
bash prototype/ci-cd/scripts/healthcheck.sh --timeout 120
bash prototype/ci-cd/scripts/healthcheck.sh \
  --env-file prototype/ci-cd/.env \
  --observability-env-file /opt/paperless-observability/private/observability.env \
  --timeout 120
```

O script espera HTTP 200 em OCR, Search e Grafana. Para o endpoint da API Paperless, 200, 401 ou 403 são respostas válidas, pois a rota pode exigir autenticação.

## Acesso ao Grafana pela sessão SSH

Mantenha a porta do Grafana em loopback na VM. Em um terminal local com SSH, abra um túnel:

```bash
ssh -L 13000:127.0.0.1:13000 group2@<ip-da-vm>
```

Abra `http://127.0.0.1:13000` no navegador local. A senha administrativa fica no arquivo privado `observability.env` da VM. Não abra a porta 13000 no NSG.

## Diagnóstico rápido

1. Verifique containers e healthchecks com o script acima.
2. Consulte `up` no Prometheus e confirme os jobs `paperless`, `ocr`, `search` e `cadvisor`.
3. No Grafana, use o dashboard **Ingestion, OCR, indexing and query** para latência, falhas, CPU e memória.
4. No Explore do Loki, consulte `{service_name=~"paperless|ocr|search"}`.
5. No Jaeger, busque o trace correlacionado com o `trace_id` registrado nos logs estruturados.
6. Guarde horário, serviço afetado, causa, sinais observados, correção e resultado dos healthchecks no relatório de troubleshooting.

## Reversão

Reaplique a revisão estável anterior e os respectivos tags de imagem. Não execute `docker compose down -v`, `docker volume prune` nem apague os volumes de dados. Para encerrar apenas os containers da stack sem apagar dados:

```bash
bash prototype/ci-cd/scripts/stop-stack.sh
```

## Evidências para o PDF

- Pipeline GitLab integrado com os estágios validate, build, test, push e deploy concluídos.
- Dashboard Grafana com métricas de Paperless, OCR, Search e recursos dos containers.
- Logs centralizados no Loki e um trace correspondente no Jaeger.
- Saída dos healthchecks após deploy e recuperação.
- Relatório de troubleshooting preenchido com uma falha reproduzida na VM.

Use capturas reais, sem mostrar segredos, tokens, documentos pessoais ou conteúdo sensível.

## Execução do Laboratório 9

O pipeline `#3129787440` de `develop` aprovou os cinco estágios e reportou
1.662 testes na execução do merge `6a5b45b3`. Depois da implantação,
Paperless, OCR e Search foram inspecionados na VM usando a tag `6a5b45b3`.

O Collector envia logs OTLP ao Loki e mantém uma cópia rotacionada no volume
Docker `paperless-otel-logs`. No staging, o nome resolvido é
`capstone-azure-staging-v1-paperless-otel-logs`.

O ensaio de indisponibilidade e recuperação está em
[troubleshooting-lab9.md](troubleshooting-lab9.md). As páginas e capturas
da execução estão em `Laboratories/Lab9` na Wiki.
