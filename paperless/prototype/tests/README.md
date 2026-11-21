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
