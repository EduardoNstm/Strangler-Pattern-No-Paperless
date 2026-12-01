# Lab 8 — Atividade 1 — Testes de Contrato e E2E (Playwright)

Para executar a suíte a partir deste repositório, siga o [guia de testes de contrato e Playwright](../../../paperless/prototype/tests/README.md). A [instrumentação de observabilidade dos testes](../../../paperless/prototype/tests/observability.py) também está disponível no checkout.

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

#### 4.1 O que é medido

Os testes fazem três tipos de chamada, e cada um é medido na origem:

| Tipo | O que é | Como é medido | Campos |
|------|---------|---------------|--------|
| `probe` | `docker compose exec` das sondas de contrato | Envolve `subprocess.run` | duração, código de saída |
| `http_browser` | Navegações e chamadas XHR/fetch do Chromium | Eventos `requestfinished` e `requestfailed` de todo contexto do navegador | status, tempo total, latência até o primeiro byte |
| `http_api` | `page.request.get/post` usados no polling e nas verificações | Envolve os métodos de `APIRequestContext` | status, tempo de resposta |

Decisões:

- **Erro** é chamada que falhou, sonda com código de saída diferente de zero ou HTTP 5xx. Respostas **4xx são contadas à parte**, porque os testes negativos esperam por elas.
- **Nada sensível vai para o log.** Query string, corpo, cabeçalho e linha de comando completa nunca são gravados. O alvo de uma sonda é reduzido a `compose exec paperless python3`. O campo `error` de um teste que falhou é o fim do traceback do próprio pytest, o mesmo texto que ele imprime no terminal.
- **Requisição cancelada pelo navegador não é erro.** Ao trocar de página o Chromium aborta chamadas pendentes; isso vira um evento `http_browser_aborted`, fora da contagem.
- **A observabilidade nunca derruba um teste.** Falha ao ler um evento do navegador vira um evento `observability_error` no log.

#### 4.2 Execução real e métricas

Executado em **22/11/2026** contra a stack Docker Compose completa (6 contêineres saudáveis: `paperless`, `ocr-mock` com `OCR_ENGINE=tesseract`, `search-service`, `search-backend` OpenSearch, `db` e `broker`; Paperless em modo `shadow`), em Docker Engine 29 no WSL (Ubuntu 24.04, Python 3.12.3, pytest 9.2.0, Chromium headless 159). Artefatos completos da execução: [`metrics.json`](evidencias/Atv1/metrics.json) e [`test-run.jsonl`](evidencias/Atv1/test-run.jsonl).

| Indicador | Valor |
|-----------|-------|
| Testes | 10 executados, 10 aprovados, 0 falhas |
| Duração da suíte | 46,36 s |
| Chamadas medidas | 110 (84 do navegador, 18 de API, 8 sondas) |
| Erros (falha, 5xx ou sonda com saída ≠ 0) | 0 |
| Respostas 4xx | 4, todas esperadas por testes negativos |
| Eventos no log estruturado | 133 |

Tempo por teste:

| Teste | Duração |
|-------|--------:|
| `test_ocr_service_health_contract` | 0,40 s |
| `test_ocr_service_rejects_unauthenticated_job_creation` | 0,38 s |
| `test_paperless_acl_routing_contract` | 3,88 s |
| `test_search_producer_contract_and_checksums` | 3,60 s |
| `test_search_service_http_contract_and_auth` | 0,48 s |
| `test_upload_and_ocr_processing_e2e` | 8,33 s |
| `test_upload_empty_file_error_handling_e2e` | 1,14 s |
| `test_search_indexed_document_and_clear_e2e` | 7,98 s |
| `test_search_no_results_state_e2e` | 2,81 s |
| `test_search_permission_isolation_e2e` | 8,31 s |

Tempo de resposta e latência nos fluxos críticos (ms):

| Fluxo | Alvo | Tipo | n | p50 | p95 | Latência p50 | Latência p95 |
|-------|------|------|--:|----:|----:|-------------:|-------------:|
| Upload | `POST /api/documents/post_document/` | navegador | 3 | 65,7 | 515,8 | 64,1 | 514,1 |
| OCR (polling da tarefa) | `GET /api/tasks/` | API | 12 | 32,0 | 46,3 | — | — |
| OCR (polling da tarefa) | `GET /api/tasks/` | navegador | 9 | 40,8 | 131,5 | 39,7 | 130,1 |
| Busca | `GET /api/documents/` | navegador | 5 | 90,9 | 246,9 | 89,7 | 245,7 |
| Busca | `GET /api/documents/` | API | 3 | 63,0 | 84,2 | — | — |
| Busca global | `GET /api/search/` | navegador | 1 | 50,7 | 50,7 | 49,6 | 49,6 |
| Detalhe do documento | `GET /api/documents/{id}/` | navegador | 1 | 335,3 | 335,3 | 272,0 | 272,0 |
| Login | `POST /accounts/login/` | navegador | 6 | 185,2 | 332,2 | 183,8 | 330,4 |
| Sonda Django | `compose exec paperless python3` | sonda | 4 | 3881,3 | 3922,7 | — | — |
| Sonda OCR | `compose exec ocr-mock python` | sonda | 2 | 381,2 | 401,0 | — | — |

Leituras:

- **A sonda Django é o item mais lento da suíte**, quase 4 s cada, por subir o `manage.py shell` dentro do contêiner. São quatro chamadas, cerca de um terço do tempo total. É o primeiro lugar a otimizar se a suíte precisar ficar mais rápida.
- **O primeiro upload custa 516 ms e os seguintes cerca de 66 ms.** O p95 alto vem da primeira chamada, não de instabilidade.
- **Latência e tempo total quase coincidem** nas chamadas do navegador à API: o tempo está no processamento do servidor, não na transferência.
- **As quatro respostas 4xx são as esperadas**: `403` no upload de arquivo vazio e, no teste de isolamento de permissão, `403` em `ui_settings` e `saved_views` para o usuário sem privilégio e `404` no documento privado.

Resumo impresso pelo pytest ao fim da execução, ordenado pelo p95 (primeiras linhas):

```text
=============== observabilidade: tempo de resposta por alvo (ms) ===============
tipo            n erros      p50      p95      max  alvo
probe           4     0   3881.3   3922.7   3922.7  compose exec paperless python3
http_browser    3     0     65.7    515.8    515.8  POST /api/documents/post_document/
http_browser    1     0    418.7    418.7    418.7  GET /api/documents/{id}/metadata/
probe           2     0    381.2    401.0    401.0  compose exec ocr-mock python
probe           1     0    352.6    352.6    352.6  compose exec paperless python
http_browser    3     0    244.1    337.7    337.7  GET /api/users/
http_browser    1     0    335.3    335.3    335.3  GET /api/documents/{id}/
http_browser    6     0    185.2    332.2    332.2  POST /accounts/login/
...
======================== 10 passed, 1 warning in 46.35s ========================
```

#### 4.3 Log estruturado

Todo evento tem `ts` (UTC), `run_id` da execução, `test` (id do teste em curso) e `event`. Trecho real do teste de upload e OCR, com o campo `test` abreviado para caber na página:

```json
{"ts": "2026-11-22T05:02:38.524+00:00", "run_id": "dbaf3ecfdd97", "test": "…::test_upload_and_ocr_processing_e2e[chromium]", "event": "test_start"}
{"ts": "2026-11-22T05:02:43.448+00:00", "run_id": "dbaf3ecfdd97", "test": "…", "event": "probe", "kind": "probe", "target": "compose exec paperless python3", "status": 0, "duration_ms": 3922.68}
{"ts": "2026-11-22T05:02:45.556+00:00", "run_id": "dbaf3ecfdd97", "test": "…", "event": "http_browser", "kind": "http_browser", "target": "POST /api/documents/post_document/", "status": 200, "duration_ms": 515.78, "ttfb_ms": 514.08}
{"ts": "2026-11-22T05:02:45.605+00:00", "run_id": "dbaf3ecfdd97", "test": "…", "event": "http_api", "kind": "http_api", "target": "GET /api/tasks/", "status": 200, "duration_ms": 48.68}
{"ts": "2026-11-22T05:02:47.140+00:00", "run_id": "dbaf3ecfdd97", "test": "…", "event": "http_api", "kind": "http_api", "target": "GET /api/tasks/", "status": 200, "duration_ms": 33.62}
{"ts": "2026-11-22T05:02:52.491+00:00", "run_id": "dbaf3ecfdd97", "test": "…", "event": "test_end", "outcome": "passed", "duration_ms": 8326.85}
```

Dá para ler o fluxo: a sonda cria o usuário, o navegador envia o documento, a API é consultada até a tarefa de OCR terminar e o teste fecha em 8,3 s.

#### 4.4 Depuração de uma falha real

Entre duas execuções o contêiner do Paperless parou, e a suíte seguinte terminou com 3 falhas e 5 erros. O log mostrou a causa sem precisar reexecutar nada:

```json
{"ts": "2026-11-22T05:00:41.491+00:00", "run_id": "9218477dfa95", "test": "contract/test_ocr_contract.py::test_paperless_acl_routing_contract", "event": "test_start"}
{"ts": "2026-11-22T05:00:41.636+00:00", "run_id": "9218477dfa95", "test": "…", "event": "probe", "kind": "probe", "target": "compose exec paperless python3", "status": 1, "duration_ms": 143.31}
{"ts": "2026-11-22T05:00:41.668+00:00", "run_id": "9218477dfa95", "test": "…", "event": "test_end", "outcome": "failed", "duration_ms": 144.88, "error": "… AssertionError: service \"paperless\" is not running …"}
```

A sonda saiu com código 1 em 143 ms, contra os 3,9 s normais, e o resumo acusou erro só nos alvos `compose exec paperless`, com as sondas do `ocr-mock` passando. Isso isolou o problema no contêiner do Paperless, e não nos testes nem no OCR. Subir a stack de novo resolveu.

Comandos usados:

```bash
grep 'test_paperless_acl_routing_contract' logs/test-run.jsonl    # tudo o que o teste fez
grep -E '"outcome": "failed"|"error"' logs/test-run.jsonl         # só o que deu errado
```

#### 4.5 O que a execução real corrigiu no plugin

A primeira execução contra a stack revelou dois defeitos, corrigidos no commit `e31100b`:

| Defeito | Correção |
|---------|----------|
| O rótulo de uma sonda carregava o valor de uma opção `-e VAR=valor` do `docker compose exec` | Opções e seus valores são descartados do rótulo |
| Requisições abortadas pelo navegador na troca de página contavam como erro | Viram evento próprio, fora da contagem de erros |

#### 4.6 Autoteste do plugin

O plugin tem autoteste em `prototype/tests/test_observability.py`, que não depende de Docker: sobe um servidor HTTP local, abre o Chromium real e confere o que foi medido e gravado.

| \# | Teste | O que valida |
|----|-------|--------------|
| O1 | `test_endpoint_drops_query_and_collapses_ids` | Query string descartada e ids agregados em `{id}` |
| O2 | `test_probe_target_never_exposes_arguments` | Senha e valores de `-e` na linha de comando não chegam ao log |
| O3 | `test_summary_counts_errors_and_percentiles` | Contagem de erros, 4xx à parte e percentis |
| O4 | `test_subprocess_is_timed_and_logged` | Sonda cronometrada e evento JSON com `run_id` e teste |
| O5 | `test_playwright_browser_and_api_calls_are_timed` | Requisição do navegador com latência e `page.request` com status, sem vazar a query |

```text
test_observability.py::test_endpoint_drops_query_and_collapses_ids PASSED [ 20%]
test_observability.py::test_probe_target_never_exposes_arguments PASSED  [ 40%]
test_observability.py::test_summary_counts_errors_and_percentiles PASSED [ 60%]
test_observability.py::test_subprocess_is_timed_and_logged PASSED        [ 80%]
test_observability.py::test_playwright_browser_and_api_calls_are_timed PASSED [100%]

======================== 5 passed, 1 warning in 1.95s =========================
```
