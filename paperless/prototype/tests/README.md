# Testes de Contrato e E2E (Playwright) — OCR (Lab Semana 8)

Estrutura criada para a **Atividade #1** do Laboratório da Semana 8, cobrindo o fluxo de **Upload -> Processamento OCR -> Visualização** (sem busca).

## Estrutura

```text
prototype/tests/
├── contract/
│   ├── probes/
│   │   ├── acl_routing_probe.py
│   │   ├── ocr_auth_probe.py
│   │   └── ocr_health_probe.py
│   └── test_ocr_contract.py          # Testes de contrato entre Paperless (ACL) e microsserviço OCR
├── e2e/
│   └── test_ocr_e2e_playwright.py    # Testes E2E com Playwright (Python) na UI do Paperless
├── conftest.py
└── pyproject.toml
```

## 1. Provisionamento (Docker Compose)

Na raiz de `paperless/`:

```bash
cp .env.ocr-poc.example .env.ocr-poc
# Preencha OCR_REPO, senhas e token no .env.ocr-poc

docker compose --env-file .env.ocr-poc -f docker/compose/docker-compose.ocr-poc-integration.yml build
docker compose --env-file .env.ocr-poc -f docker/compose/docker-compose.ocr-poc-integration.yml up --detach --wait --wait-timeout 300
```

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
# Executar apenas testes de contrato
.venv/bin/pytest contract/

# Executar apenas testes E2E com Playwright (headless)
.venv/bin/pytest e2e/

# Executar toda a suíte (Contrato + E2E)
.venv/bin/pytest
```
