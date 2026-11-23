# Scrum - Week 8 Sprint Report

## 1. Overview & Objectives

During Week 8 (Nov 16 – Nov 22, 2026), the recorded deliverables cover the standalone **Search Microservice** and its operational integration with **Paperless-ngx**, together with the **Laboratory 8** contract and End-to-End (Playwright) test suite and the migration feature flags:

1. **Search Microservice & Paperless Operational Integration (Allisia França):** Delivered the standalone `search` microservice (FastAPI + OpenSearch, OpenAPI 3.1 contract, M2M Bearer authentication, embeddings/vector search, index lifecycle & benchmarks) and completed its full integration into `paperless` (`documents/search/remote/`, routing/shadow/cutover commands, Docker Compose stacks, CI automation, and integration/UI test suites).
2. **Laboratory 8 — Activity 1: Contract & Playwright E2E Tests (Rafael Macedo):** Implemented the `prototype/tests/` suite (`contract/` and `e2e/`) covering both **OCR** (Upload → Tesseract OCR → Details) and **Search** (Producer/Service contracts, Search UI, empty state, and user permission isolation), verified end-to-end against the 6-container Docker Compose stack.
3. **Laboratory 8 - Activity 2: Migration Feature Flags (Marcus Cabral):** Collected the migration switches that were scattered across `os.getenv`, Django settings and the search runtime state into one registry (`src/paperless/feature_flags.py` and `prototype/toggles/`), published the frontend-scoped ones through `/api/ui_settings/`, and made the OCR ACL flag env-driven in Compose instead of hardcoded.

---

## 2. Completed Activities & Deliverables

### 2.1 Search Microservice, Paperless Integration & Operational Readiness (Allisia França)

- **Trello Card:** [S8 - Microsserviço Search, Integração com o Paperless e Prontidão Operacional (Allisia)](https://trello.com/c/i2INqWFU)
- **Status:** Complete
- **Key Deliverables & Implementation:**
  - **Standalone Search Microservice (`search` repository, commits `ae50d4c` → `b4a367b` on `develop`):**
    - Implemented the FastAPI service structure, OpenAPI 3.1 specification (`openapi.json` / `docs/openapi.json`), M2M Bearer token security, telemetry/metrics, and `/health/ready` + `/internal/v1/capabilities` endpoints.
    - Built the OpenSearch indexing and query engine (`src/search_service/infrastructure/opensearch/`) with highlights, advanced queries, embeddings/vector search, index lifecycle management (`rebuild`, `inventory`, `discovery`), canonical `sha256-canonical-json-v1` checksums, and public query compatibility.
    - Added comprehensive unit, integration, contract, security, and latency/load benchmark suites (`tests/`, `benchmarks/`).
  - **Paperless-ngx Integration (`paperless` repository, commits `9471622` → `03d89cc` on `develop`):**
    - Implemented the remote Search client, mapper, authorization scope, routing (`legacy` / `shadow` / `external`), asynchronous sync, and reconciliation commands (`search_rebuild`, `search_cutover`, `search_index_audit`, `search_retry`) under `src/documents/search/remote/`.
    - Delivered the Docker Compose integration (`docker-compose.search-integration.yml`, `docker-compose.search-build.yml`, `docker-compose.search-tls.yml`), CI workflows, and integration/UI test harnesses (`tests/integration/test_search_e2e.py`, `tests/ui/`).

---

### 2.2 Laboratory 8 — Activity 1: Contract & Playwright E2E Tests (Rafael Macedo)

- **Trello Card:** [Lab S8 - Atividade 1: Testes de Contrato e E2E (Playwright) — OCR e Search (Rafael)](https://trello.com/c/OzpM2Oig)
- **Status:** Complete
- **Key Deliverables & Implementation:**
  - **Test Provisioning & Compose Harness (`paperless/prototype/tests/`, branch `feature/lab8-activity1-ocr-tests`, commits `b2b8e7a` and `da2e725`):**
    - Configured `conftest.py` to support both `.env.ocr-poc` (`docker-compose.ocr-poc-integration.yml`) and `.env.search-integration` (`docker-compose.search-integration.yml`), provisioning isolated E2E users (`e2e_ocr_user` and `e2e_search_viewer`) and container probes.
  - **Contract Tests (`prototype/tests/contract/`):**
    - `test_ocr_contract.py`: Validates `/health`, Bearer token enforcement (`401`/`403`) on `POST /v1/ocr-jobs`, and `RasterisedDocumentParser` ↔ `paperless-ocr-acl` routing.
    - `test_search_contract.py`: Validates `DocumentPayload`, `SearchRequest`, `SearchAuthorizationScope`, `extra="forbid"`, `search_mode()`, and all `sha256-canonical-json-v1` vectors in `search-producer-contract-1.0.json`, plus live `search-service` `/health/ready`, `/internal/v1/capabilities`, and unauthenticated `401`/`403` guards.
  - **Playwright E2E Tests (`prototype/tests/e2e/`):**
    - `test_ocr_e2e_playwright.py`: Covers UI login → file upload → Tesseract OCR processing → UI verification and `4xx` empty-file error handling.
    - `test_search_e2e_playwright.py`: Covers upload/OCR → indexing → search & clear in `pngx-filter-editor`, empty-result state (`0 documents`), and multi-user permission isolation (`e2e_ocr_user` vs. `e2e_search_viewer`).
  - **Verification:** `10 passed in 43.26s` against the live 6-container stack (`paperless`, `ocr-mock`, `search-service`, `search-backend`, `db`, `broker`).
- **Documentation & Code:** Documented in [`Laboratories/Lab8/Lab8-Atv1.md`](../../Laboratories/Lab8/Lab8-Atv1.md).

---

### 2.3 Laboratory 8 - Activity 2: Migration Feature Flags (Marcus Cabral)

- **Trello Card:** [Lab S8 - Atividade 2: Feature Flags de Migração e Rollback (Marcus)](https://trello.com/c/UBmjzFXk)
- **Status:** Complete
- **Key Deliverables & Implementation:**
  - **Flag Registry (`paperless` repository, branch `feature/lab8-feature-flags`, commit `b3a13ad`):**
    - Declared the five migration flags (`ocr_acl`, `ocr_shadow`, `search_mode`, `search_external_indexing`, `search_legacy_index_writes`) in `src/paperless/feature_flags.py`, each with default, accepted values, scope and rollback procedure. Resolution order is runtime override in the database, then environment variable, then declared default; a value outside the registry fails instead of silently falling back.
  - **Operational Tooling (`prototype/toggles/`):**
    - `flags.yml` mirrors the registry for operations and for Compose, `toggles.py` reports the effective state and generates the Compose environment block without booting Django, and `rollback.sh` runs the rollback drill against the live stack.
  - **Backend & Frontend Wiring:**
    - `src/documents/consumer.py` no longer reads `PAPERLESS_OCR_ACL_ENABLED` on its own and calls `feature_flags.habilitado("ocr_acl")`; the frontend-scoped flags are published in `settings.feature_flags` of `/api/ui_settings/`, the payload the SPA already consumes on load.
    - `docker-compose.ocr-poc-integration.yml`: `PAPERLESS_OCR_ACL_ENABLED` changed from the hardcoded `"true"` to `${PAPERLESS_OCR_ACL_ENABLED:-true}`.
  - **Verification:** `20 passed` in `src/paperless/tests/test_feature_flags.py`, covering resolution precedence, rejection of invalid values, the rollback drill back to `legacy`, the `ui_settings` payload, and a guard that fails if `flags.yml` and the Python registry diverge.
- **Documentation & Code:** Documented in [`Laboratories/Lab8/Lab8-Atv2.md`](../../Laboratories/Lab8/Lab8-Atv2.md).

---

### 2.4 Laboratory 8 — Test Observability & Performance Metrics (André Filgueira)

- **Trello Card:** [Lab S8 - Atividade 1: Observabilidade de Testes e Métricas de Performance (André)](https://trello.com/c/0rD8QSTq)
- **Status:** Complete
- **Key Deliverables & Implementation:**
  - **Observability Plugin (`prototype/tests/observability.py`, branch `feature/lab8-test-observability`):**
    - Built a non-intrusive pytest plugin generating structured logs (`logs/test-run.jsonl`), aggregated metrics (`reports/metrics.json`) and JUnit reports (`reports/junit.xml`).
    - Measures execution times, p50/p95 latency percentiles across browser, API, and container probe targets, with sanitization preventing secret leakage and 5 automated self-tests passing.
- **Documentation & Code:** Documented in [`Laboratories/Lab8/Lab8-Atv1.md`](../../Laboratories/Lab8/Lab8-Atv1.md).

---

### 2.5 Laboratory 8 - Activity 2: Hybrid Integration Retrospective & Critical Learning Report (Eduardo Nascimento)

- **Trello Card:** [Lab S8 - Atividade 2: Retrospectiva Híbrida e Relatório de Aprendizado Crítico (Eduardo)](https://trello.com/c/xkTigzxI)
- **Status:** Complete
- **Key Deliverables & Implementation:**
  - **Hybrid Integration Retrospective:**
    - Documented root-cause analysis and architectural mitigations for the three critical distributed issues: session/JWT M2M token expiration during long OCR jobs, indexed data eventual consistency lag & out-of-order race conditions, and distributed latency overhead across Docker bridge networks (cold-start 515.8 ms p95 vs. 65.7 ms p50).
  - **Critical Learning & AI Reflection Report:**
    - Synthesized operational trade-offs of the Strangler Fig pattern, defensive rollback drills, metric-driven observability, and ethical/critical evaluation of AI tool usage during development.
- **Documentation & Code:** Documented in [`Laboratories/Lab8/Lab8-Atv2.md`](../../Laboratories/Lab8/Lab8-Atv2.md).

---

## 3. Team Members & Individual Contributions

| Member | Sprint Role | Primary Focus Area | Primary Activities | Trello Card | Status |
|--------|-------------|--------------------|--------------------|-------------|--------|
| **Allisia França** | Fullstack Developer | **Search Microservice & Paperless Integration** | Standalone FastAPI + OpenSearch service (`search`), OpenAPI 3.1 contracts, `documents/search/remote/` client, sync/reconciliation/cutover, Docker Compose & CI integration | [Card #61](https://trello.com/c/i2INqWFU) | Complete |
| **Rafael Macedo** | Fullstack / Scrum Master | **Lab 8 - Activity 1 (Tests)** & Scrum Master | Contract tests (`test_ocr_contract.py`, `test_search_contract.py`) & Playwright E2E tests (`test_ocr_e2e_playwright.py`, `test_search_e2e_playwright.py`) in `prototype/tests/`, Week 8 Trello & Wiki updates | [Card #60](https://trello.com/c/OzpM2Oig) | Complete |
| **Marcus Cabral** | Fullstack Developer | **Lab 8 - Activity 2 (Feature Flags)** | Central registry for the five migration flags (`src/paperless/feature_flags.py`), operational tooling and rollback drill in `prototype/toggles/`, flags published to the SPA through `/api/ui_settings/`, OCR ACL flag made env-driven in Compose | [Card #62](https://trello.com/c/UBmjzFXk) | Complete |
| **André Filgueira** | Fullstack Developer | **Lab 8 - Activity 1 (Observability)** | Pytest observability plugin (`prototype/tests/observability.py`), structured JSONL logging, p50/p95 latency metrics collection, failure diagnosis and 5 self-tests | [Card #63](https://trello.com/c/0rD8QSTq) | Complete |
| **Eduardo Nascimento** | Fullstack Developer | **Lab 8 - Activity 2 (Retrospective & Learning Report)** | Hybrid integration retrospective (JWT session expiration, search consistency lag, distributed network latency), mitigation strategies, and critical learning reflection report | [Card #64](https://trello.com/c/xkTigzxI) | Complete |

