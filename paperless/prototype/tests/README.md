# Testes de Contrato e E2E (Playwright) — OCR e Search (Lab Semana 8)

Estrutura criada para a **Atividade #1** do Laboratório da Semana 8 (parte de testes), cobrindo:
- **Upload -> Processamento OCR -> Visualização**
- **Busca de documentos -> Serviço de busca -> Exibição de resultados & Isolamento de permissões**

## Estrutura

```text
prototype/tests/
├── contract/
│   ├── probes/
│   │   ├── acl_routing_probe.py
│   │   ├── ocr_auth_probe.py
│   │   ├── ocr_health_probe.py
│   │   ├── search_contract_probe.py
│   │   └── search_service_probe.py
│   ├── test_ocr_contract.py          # Contrato entre Paperless (ACL) e microsserviço OCR
│   └── test_search_contract.py       # Contrato entre Paperless e microsserviço Search
├── e2e/
│   ├── test_ocr_e2e_playwright.py    # E2E Playwright: Upload -> OCR -> Detalhes
│   └── test_search_e2e_playwright.py # E2E Playwright: Busca -> Resultados -> Permissões
├── conftest.py
└── pyproject.toml
```

## 1. Provisionamento (Docker Compose)

Na raiz de `paperless/`:

```bash
cp .env.ocr-poc.example .env.ocr-poc
# Preencha OCR_REPO, senhas e token no .env.ocr-poc

docker compose --env-file .env.ocr-poc -f docker/compose/docker-compose.ocr-poc-integration.yml up --detach --wait --wait-timeout 300
```

Se desejar incluir também o microsserviço `search-service` + OpenSearch (`docker-compose.search-integration.yml`), configure `.env.search-integration` e suba ambos os arquivos Compose juntos (o `conftest.py` detecta `.env.search-integration` automaticamente).

## 2. Ambiente Python + Playwright

Dentro de `prototype/tests/`:

```bash
uv venv .venv
uv pip install --python .venv/bin/python pytest pytest-playwright playwright httpx pillow
.venv/bin/playwright install chromium
```

## 3. Execução dos Testes

Dentro de `prototype/tests/`:

```bash
# Executar apenas testes de contrato (OCR + Search)
.venv/bin/pytest contract/

# Executar apenas testes E2E com Playwright (OCR + Search)
.venv/bin/pytest e2e/

# Executar toda a suíte (Contrato + E2E)
.venv/bin/pytest
```

## 4. Observabilidade dos Testes

O plugin `observability.py` é carregado pelo `conftest.py` e mede toda execução, sem mudança nos testes. A cada `pytest` ele gera:

| Arquivo | Conteúdo |
| --- | --- |
| `logs/test-run.jsonl` | Log estruturado, um evento JSON por linha: `session_start`, `test_start`, `probe`, `http_browser`, `http_api`, `test_end`, `session_end` |
| `reports/metrics.json` | Por alvo: quantidade, erros, respostas 4xx, tempo de resposta p50/p95/máximo e latência até o primeiro byte |
| `reports/junit.xml` | Resultado por teste no formato JUnit, lido pelo GitLab CI |

O que é medido:

- `probe`: cada `docker compose exec` das sondas de contrato, com duração e código de saída.
- `http_browser`: cada navegação e chamada XHR/fetch do Chromium, com status, tempo total e latência.
- `http_api`: cada `page.request.get/post`, com status e tempo de resposta.

Erro conta quando a chamada falha, a sonda sai com código diferente de zero ou o HTTP devolve 5xx. Respostas 4xx são contadas à parte, porque testes negativos esperam por elas. O log nunca grava query string, corpo, cabeçalho nem a linha de comando completa.

Depurar uma falha:

```bash
# tudo o que um teste fez, em ordem
grep 'test_search_permission_isolation_e2e' logs/test-run.jsonl

# só o que deu errado
grep -E '"outcome": "failed"|"error"' logs/test-run.jsonl
```

O plugin tem autoteste próprio, que não precisa de Docker:

```bash
.venv/bin/pytest test_observability.py
```
