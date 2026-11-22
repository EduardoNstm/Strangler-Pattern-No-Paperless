# Lab 8 — Atividade 1 — Testes de Contrato e E2E (Playwright)

### Objetivo

Garantir a integração consistente entre o monólito (**Paperless-ngx**) e os microsserviços (**OCR** e **Search**) por meio de **testes de contrato** e **testes End-to-End (E2E)** automatizados com **Playwright (Python)** executando contra os contêineres reais via Docker Compose.

### Estrutura Implementada

Código em [`prototype/tests/`](https://gitlab.com/jala-university1/cohort-3/PT.CSSD-365.GA.T2.26.M2/SB/grupo2/paperless/-/tree/feature/lab8-activity1-ocr-tests/prototype/tests), branch `feature/lab8-activity1-ocr-tests` do repositório `paperless` (commits `b2b8e7a` e `da2e725`):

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
├── pyproject.toml
└── README.md
```

---

### 1. Testes de Contrato (`contract/`)

| \# | Teste | Serviço / Fronteira | O que valida |
|----|-------|---------------------|--------------|
| C1 | `test_ocr_service_health_contract` | `ocr-mock` (`GET /health`) | Schema obrigatório (`status`, `ready`, `engine`, `engine_version`, `contract_version == "1"`). |
| C2 | `test_ocr_service_rejects_unauthenticated_job_creation` | `ocr-mock` (`POST /v1/ocr-jobs`) | Rejeição `401`/`403` sem Bearer token conforme contrato OpenAPI. |
| C3 | `test_paperless_acl_routing_contract` | `paperless` :left_right_arrow: `paperless-ocr-acl` | Decisão de roteamento para `application/pdf`, `image/png` e `image/jpeg` apontando para `Paperless OCR ACL PoC`. |
| C4 | `test_search_producer_contract_and_checksums` | `paperless` :left_right_arrow: `search-producer-contract-1.0.json` | Validação de `DocumentPayload`, `SearchRequest`, `SearchAuthorizationScope`, rejeição `extra="forbid"`, `search_mode()` e todos os vetores `sha256-canonical-json-v1`. |
| C5 | `test_search_service_http_contract_and_auth` | `search-service` (`:8000`) | `/health/ready` (`200`), `/internal/v1/capabilities` (`contract_version`, `schema_version`, `index_generation`, `checksum_algorithm` e capabilities) e bloqueio `401`/`403` sem Bearer token. |

---

### 2. Testes End-to-End com Playwright (`e2e/`)

| \# | Teste | Fluxo coberto | Validações principais |
|----|-------|---------------|-----------------------|
| E1 | `test_upload_and_ocr_processing_e2e` | Login UI → Upload UI → OCR (Tesseract) → Detalhes | Upload via `input[type="file"]` (`200`), polling `/api/tasks/`, extração OCR na API e renderização na UI (`/documents/{id}/details`). |
| E2 | `test_upload_empty_file_error_handling_e2e` | Upload inválido | Envio de arquivo vazio retorna `4xx` sem quebrar a sessão autenticada. |
| E3 | `test_search_indexed_document_and_clear_e2e` | Upload/OCR → Indexação → Busca UI → Limpar busca | Aguarda visibilidade na busca, pesquisa no `pngx-filter-editor` (`count == 1`), valida ausência de alertas de erro e testa `Clear search`. |
| E4 | `test_search_no_results_state_e2e` | Busca sem resultados | Pesquisa termo inexistente, valida `count == 0`, texto `0 documents` e ausência de alertas. |
| E5 | `test_search_permission_isolation_e2e` | Isolamento de acesso na busca | Upload privado por `e2e_ocr_user` e verificação com `e2e_search_viewer` (`is_superuser=False`) via busca global (`No results`), `/api/documents/?query=...` (`count == 0`) e `/api/documents/{id}/` (`403`/`404`). |

---

### 3. Matriz de Execução e Evidências

Executado em **21/11/2026** contra a stack Docker Compose completa (6 contêineres saudáveis: `paperless`, `ocr-mock` com `OCR_ENGINE=tesseract`, `search-service`, `search-backend` OpenSearch, `db` PostgreSQL e `broker` Valkey; Paperless em modo `shadow` com indexação externa ativa):

```text
platform linux -- Python 3.12.16, pytest-9.2.0, pluggy-1.7.0
plugins: playwright-0.10.0, anyio-4.16.0
collected 10 items

contract/test_ocr_contract.py::test_ocr_service_health_contract PASSED            [ 10%]
contract/test_ocr_contract.py::test_ocr_service_rejects_unauthenticated_job_creation PASSED [ 20%]
contract/test_ocr_contract.py::test_paperless_acl_routing_contract PASSED         [ 30%]
contract/test_search_contract.py::test_search_producer_contract_and_checksums PASSED [ 40%]
contract/test_search_contract.py::test_search_service_http_contract_and_auth PASSED [ 50%]
e2e/test_ocr_e2e_playwright.py::test_upload_and_ocr_processing_e2e[chromium] PASSED [ 60%]
e2e/test_ocr_e2e_playwright.py::test_upload_empty_file_error_handling_e2e[chromium] PASSED [ 70%]
e2e/test_search_e2e_playwright.py::test_search_indexed_document_and_clear_e2e[chromium] PASSED [ 80%]
e2e/test_search_e2e_playwright.py::test_search_no_results_state_e2e[chromium] PASSED [ 90%]
e2e/test_search_e2e_playwright.py::test_search_permission_isolation_e2e[chromium] PASSED [100%]

======================== 10 passed, 1 warning in 43.26s ========================
```

### Como Reproduzir

1. Na raiz de `paperless/`, subir os contêineres com `.env.ocr-poc` e `.env.search-integration`:

```bash
docker compose --env-file .env.ocr-poc --env-file .env.search-integration \
  -f docker/compose/docker-compose.ocr-poc-integration.yml \
  -f docker/compose/docker-compose.search-integration.yml \
  -f docker/compose/docker-compose.search-build.yml \
  up --build --detach --wait --wait-timeout 300
```

2. Em `paperless/prototype/tests/`, executar a suíte:

```bash
.venv/bin/pytest -v
```
---

### 4. Observabilidade dos Testes (André)

Código: [`prototype/tests/observability.py`](https://gitlab.com/jala-university1/cohort-3/PT.CSSD-365.GA.T2.26.M2/SB/grupo2/paperless/-/blob/feature/lab8-test-observability/prototype/tests/observability.py), branch `feature/lab8-test-observability` do repositório `paperless`.

A observabilidade é um plugin de pytest carregado pelo `conftest.py`. Ele mede a execução inteira sem alterar nenhum dos 10 testes de contrato e E2E. A cada `pytest` são gerados três artefatos em `prototype/tests/`:

| Artefato | Conteúdo | Para que serve |
|----------|----------|----------------|
| `logs/test-run.jsonl` | Log estruturado, um evento JSON por linha | Depurar: reconstruir, em ordem, tudo o que um teste fez |
| `reports/metrics.json` | Métricas agregadas por alvo | Tempo de resposta, latência e erros |
| `reports/junit.xml` | Resultado por teste em JUnit | Relatório de testes no GitLab CI |

#### 4.1 Métricas registradas

Os testes fazem três tipos de chamada, e cada um é medido na origem:

| Tipo | O que é | Como é medido | Campos |
|------|---------|---------------|--------|
| `probe` | `docker compose exec` das sondas de contrato | Envolve `subprocess.run` | duração, código de saída |
| `http_browser` | Navegações e chamadas XHR/fetch do Chromium | Eventos `requestfinished` e `requestfailed` de todo contexto do navegador | status, tempo total, latência até o primeiro byte |
| `http_api` | `page.request.get/post` usados no polling e nas verificações | Envolve os métodos de `APIRequestContext` | status, tempo de resposta |

Para cada alvo, por exemplo `GET /api/documents/{id}/`, o `metrics.json` traz quantidade, erros, respostas 4xx, p50, p95 e máximo do tempo de resposta e p50/p95 da latência. Os identificadores numéricos viram `{id}` para as chamadas agregarem.

Decisões:

- **Erro** é chamada que falhou, sonda com código de saída diferente de zero ou HTTP 5xx. Respostas **4xx são contadas à parte**, porque os testes negativos (upload vazio, isolamento de permissão) esperam por elas.
- **Nada sensível vai para o log.** Query string, corpo, cabeçalho e linha de comando completa nunca são gravados. A linha de comando do `ensure_e2e_user` contém a senha do usuário de teste, então o alvo de uma sonda é reduzido a `compose exec paperless python3`.
- **A observabilidade nunca derruba um teste.** Falha ao ler um evento do navegador vira um evento `observability_error` no log.

#### 4.2 Log estruturado

Todo evento tem `ts` (UTC), `run_id` da execução, `test` (id do teste em curso) e `event`. Trecho real:

```json
{"ts": "2026-11-22T04:31:39.979+00:00", "run_id": "3883cf1ed82d", "test": "test_observability.py::test_playwright_browser_and_api_calls_are_timed", "event": "test_start"}
{"ts": "2026-11-22T04:31:40.959+00:00", "run_id": "3883cf1ed82d", "test": "test_observability.py::test_playwright_browser_and_api_calls_are_timed", "event": "http_browser", "kind": "http_browser", "target": "GET /documents", "status": 200, "duration_ms": 5.41, "ttfb_ms": 0.54}
{"ts": "2026-11-22T04:31:40.967+00:00", "run_id": "3883cf1ed82d", "test": "test_observability.py::test_playwright_browser_and_api_calls_are_timed", "event": "http_api", "kind": "http_api", "target": "GET /api/documents/{id}/", "status": 404, "duration_ms": 7.85}
{"ts": "2026-11-22T04:31:40.972+00:00", "run_id": "3883cf1ed82d", "test": "test_observability.py::test_playwright_browser_and_api_calls_are_timed", "event": "test_end", "outcome": "passed", "duration_ms": 985.66}
{"ts": "2026-11-22T04:31:41.739+00:00", "run_id": "3883cf1ed82d", "test": null, "event": "session_end", "exitstatus": 0, "total": 5, "passed": 5, "failed": 0, "skipped": 0}
```

Quando um teste falha, o `test_end` leva o campo `error` com o fim do traceback. Para depurar:

```bash
grep 'test_search_permission_isolation_e2e' logs/test-run.jsonl   # tudo o que o teste fez
grep -E '"outcome": "failed"|"error"' logs/test-run.jsonl         # só o que deu errado
```

#### 4.3 Resumo no terminal

Ao fim de cada execução o pytest imprime a tabela de tempos, ordenada pelo p95:

```text
============== observabilidade: tempo de resposta por alvo (ms) ===============
tipo            n erros      p50      p95      max  alvo
probe           1     1     75.4     75.4     75.4  python.exe
http_api        1     0      7.8      7.8      7.8  GET /api/documents/{id}/
http_browser    1     0      5.4      5.4      5.4  GET /documents
```

#### 4.4 Validação

O plugin tem autoteste em `prototype/tests/test_observability.py`, que não depende de Docker: sobe um servidor HTTP local, abre o Chromium real pelo Playwright e confere o que foi medido e gravado.

| \# | Teste | O que valida |
|----|-------|--------------|
| O1 | `test_endpoint_drops_query_and_collapses_ids` | Query string descartada e ids agregados em `{id}` |
| O2 | `test_probe_target_never_exposes_arguments` | Senha na linha de comando não chega ao log |
| O3 | `test_summary_counts_errors_and_percentiles` | Contagem de erros, 4xx à parte e percentis |
| O4 | `test_subprocess_is_timed_and_logged` | Sonda cronometrada e evento JSON com `run_id` e teste |
| O5 | `test_playwright_browser_and_api_calls_are_timed` | Requisição do navegador com latência e `page.request` com status, sem vazar a query |

Executado em **22/11/2026** (Windows, Python 3.12.3, pytest 9.2.0, pytest-playwright 0.10.0, Chromium headless 159):

```text
test_observability.py::test_endpoint_drops_query_and_collapses_ids PASSED [ 20%]
test_observability.py::test_probe_target_never_exposes_arguments PASSED  [ 40%]
test_observability.py::test_summary_counts_errors_and_percentiles PASSED [ 60%]
test_observability.py::test_subprocess_is_timed_and_logged PASSED        [ 80%]
test_observability.py::test_playwright_browser_and_api_calls_are_timed PASSED [100%]

======================== 5 passed, 1 warning in 1.87s =========================
```

Com o plugin ativo, a suíte de contrato e E2E continua sendo coletada inteira (`10 tests collected`).

**Pendente:** os números acima são do autoteste, contra um servidor local. As métricas reais de OCR e busca (tempo de upload, polling de `/api/tasks/`, consulta ao serviço de busca) saem na próxima execução da suíte completa contra a stack Docker Compose. Basta rodar `.venv/bin/pytest` na branch e anexar `reports/metrics.json` e a tabela do terminal.
