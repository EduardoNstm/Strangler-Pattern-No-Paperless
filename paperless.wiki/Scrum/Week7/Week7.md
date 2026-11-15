# Scrum - Week 7 Sprint Report

## 1. Overview & Objectives

During Week 7 (Nov 09 – Nov 15, 2026), the team focused on **Laboratory 7** (Cross-Boundary Integration Testing and Zero-Downtime Data Migration Strategy) and **Assignment 7.4** (BFF/API Aggregation, Hybrid Security with JWT/mTLS, and Data Migration Research) across three coordinated tracks:

1. **Laboratory 7 — Activity 1: Cross-Boundary Integration & Contract Testing (André Figueira, Rafael Macedo, and Marcus Cabral):** Designed and implemented a 30-test cross-boundary integration test suite split across three 10-test increments (5 Frontend ↔ Backend tests and 5 Modern Backend ↔ ACL tests per member):
   - **Frontend ↔ Backend Contract Suite (`paperless/src/documents/tests/test_api_frontend_contract.py`):** Validates HTTP status codes `200`, `201`, `204`, `400`, `401`, `404`, and `500` across the REST API endpoints consumed by the Angular SPA (`/api/documents/`, `/api/tags/`, `/api/correspondents/`, `/api/document_types/`, upload, search, and tasks), enforcing strict automatic JSON Schema (`Draft202012Validator`) verification (`additionalProperties: False`) on every success and error response.
   - **Modern Backend ↔ ACL Contract & Resilience Suite (`ocr/packages/paperless-ocr-acl/tests/test_acl_schema_mapping.py`):** Validates HTTP requests, polling events, bidirectional schema/payload translation between the legacy Paperless `DocumentParser` interface and the standalone OCR Microservice OpenAPI 3.1.0 contract (`services/ocr-mock/openapi.json`), and induced failure scenarios (engine unavailable `503`, internal failure `500`, job failed, `409` idempotency conflict, corrupted artifact SHA-256 digest, transient polling `503` retry/backoff, and payload/MIME rejections).
2. **Laboratory 7 — Activity 2: Data Migration Strategy, Risk & Rollback Plan (Eduardo Nascimento):** Formulated the zero-downtime data migration strategy combining **Expand–Migrate–Contract (EMC)** and **Dual-Write + Backfill** to transition legacy document and search data safely to the modernized architecture, defining scope, operational risks, step-by-step runbook, maintenance windows, rollback triggers, temporary staging tables/indexes, idempotent backfill jobs, and consistency verification checks (both sample-based and totalizer/aggregate validation).
3. **Assignment 7.4 — BFF/API Aggregation, Hybrid Security (JWT/mTLS) & Data Migration Research (Allisia França):** Specified the Backend-for-Frontend (BFF) composition layer unifying the Monolith, OCR Microservice, and Search Microservice (`/bff/search`, `/bff/documents/{id}`, `/bff/upload`) with OpenAPI contracts, timeout/retry/degraded fallback policies, distributed observability (`correlation-id`, structured logging, upstream latency/error metrics, and health/readiness probes), hybrid security architecture (JWT/OAuth2 least-privilege scopes, service-to-service mTLS, secret rotation, and token-safe logging), and comparative research on EMC vs. Dual-Write + Backfill.

The primary sprint goals were:

1. **Lab 7 Activity 1 — Part 1: Baseline Schema Validation, Documents/Tags CRUD & ACL Fault Injection (André Figueira — Complete):** Implemented the JSON Schema validation harness and the first 10 integration tests (`F1`–`F5` in `paperless` and `A1`–`A5` in `ocr`).
2. **Lab 7 Activity 1 — Part 2: Correspondents/Document Types CRUD, `PATCH` Contract Discovery & ACL Idempotency/Integrity/Retry (Rafael Macedo — Complete):** Implemented 10 additional integration tests (`F6`–`F10` in `paperless` and `A6`–`A10` in `ocr`), bringing the automated cross-boundary suite to 20 integration tests (plus 283 existing ACL unit/integration tests, totaling 293 passing tests in `ocr`).
3. **Lab 7 Activity 1 — Part 3: Document Upload/Search/Tasks Endpoints & ACL Boundary/Routing Guards (Marcus Cabral — In Progress):** Assigned the remaining 10 integration tests (`F11`–`F15` and `A11`–`A15`) to complete the 30-test Lab 7 target without overlapping prior test cases.
4. **Lab 7 Activity 2 — Data Migration Strategy, Runbook, Consistency Checks & Rollback (Eduardo Nascimento — In Progress):** Structuring the formal migration runbook, risk matrix, backfill architecture, and sample/totalizer verification queries.
5. **Assignment 7.4 — BFF Composition, Hybrid Security & Migration Research (Allisia França — Complete):** Delivered the BFF architectural proposal, OpenAPI contract, resilience/observability specifications, JWT/mTLS security design, and migration strategy comparison.

---

## 2. Completed & Ongoing Activities & Deliverables

### 2.1 Laboratory 7 — Activity 1 (Part 1): Frontend ↔ Backend & ACL ↔ OCR Integration Tests (André Figueira)

- **Trello Card:** [Lab S7 - Atividade 1 (Parte 1): Testes de Integração Frontend ↔ Backend e ACL ↔ OCR (André)](https://trello.com/c/wGB6KOpR)
- **Status:** Complete
- **Objective:** Establish the automatic JSON Schema validation infrastructure for both boundaries and implement the first 10 integration tests (5 Frontend ↔ Backend and 5 Modern Backend ↔ ACL).
- **Key Deliverables & Implementation:**
  - **Frontend ↔ Backend Contract Tests (`F1`–`F5` in `paperless/src/documents/tests/test_api_frontend_contract.py`):**
    - Built the `Draft202012Validator` contract assertions (`PAGINATED_LIST`, `DOCUMENT_LIST_ITEM`, `DOCUMENT_DETAIL`, `TAG`, `FIELD_ERRORS`, `DETAIL_ERROR`, `SERVER_ERROR`) with `additionalProperties: False` to catch any undocumented field drift.
    - **`F1` (`HTTP 200`):** `test_200_list_and_retrieve_documents_and_tags_match_schemas` — Validates `GET /api/documents/`, `GET /api/documents/{id}/`, and `GET /api/tags/` against pagination and item schemas.
    - **`F2` (`HTTP 201`):** `test_201_create_tag_returns_created_resource_matching_schema` — Validates `POST /api/tags/` creation payload, defaults, and `TAG` schema compliance.
    - **`F3` (`HTTP 204`):** `test_204_delete_document_and_tag_return_empty_body_and_remove_resource` — Validates `DELETE /api/documents/{id}/` and `DELETE /api/tags/{id}/` empty-body contract and subsequent `404 DETAIL_ERROR` on `GET`.
    - **`F4` (`HTTP 400`, `401`, `404`):** `test_400_401_404_error_contracts_on_documents_and_tags` — Validates invalid payloads, duplicate constraints, unauthenticated requests, and missing IDs against `FIELD_ERRORS` and `DETAIL_ERROR` across 6 subtests.
    - **`F5` (`HTTP 500`):** `test_500_internal_error_returns_sanitized_json_schema` — Simulates an unhandled `RuntimeError` in `DocumentViewSet.list` and verifies a sanitized `500` JSON response without stack traces or internal paths.
  - **Modern Backend ↔ ACL Contract Tests (`A1`–`A5` in `ocr/packages/paperless-ocr-acl/tests/test_acl_schema_mapping.py`):**
    - Built the `_SchemaValidatingTransport` wrapper that intercepts every HTTP call between `PaperlessOCRACLParser` and the standalone OCR service and validates requests/responses directly against `services/ocr-mock/openapi.json`.
    - **`A1` (Outbound Mapping):** `test_outbound_legacy_parse_maps_to_valid_openapi_request_and_headers` — Verifies translation from `parse(document_path, mime_type, file_name)` + Django settings to multipart `POST /v1/ocr-jobs` (`file`, `options` matching `OcrRequest`, `X-Correlation-Id`, and `Idempotency-Key`) and `202 AcceptedJob`.
    - **`A2` (Inbound Mapping):** `test_inbound_modern_result_maps_to_legacy_document_parser_contract` — Verifies translation from `GET /v1/ocr-jobs/{job_id}` (`200 OcrResult`) and artifact download (`application/pdf` + `ETag`) to `get_text()`, `get_archive_path()`, `get_date()`, and `get_page_count()`.
    - **`A3` (Induced `503`):** `test_induced_503_engine_unavailable_matches_error_schema_and_maps_to_transient_error` — Validates `503 ENGINE_UNAVAILABLE` against OpenAPI `Error` schema and raises `OCRACLTransientError` with `retryable=True`.
    - **`A4` (Induced `500`):** `test_induced_500_internal_failure_matches_error_schema_and_maps_to_transient_error` — Validates `500 INTERNAL_ERROR` against OpenAPI `Error` schema and raises `OCRACLTransientError`.
    - **`A5` (Induced Job Failed):** `test_induced_failed_job_state_matches_schema_and_maps_to_parse_error` — Validates `200 OcrResult(status="failed")` and raises non-retryable `OCRACLParseError(code="engine_processing_error")`.
- **Documentation & Code:** Documented in [`Laboratories/Lab7/Lab7-Atv1.md`](../../Laboratories/Lab7/Lab7-Atv1.md) (`## Parte do André`).

---

### 2.2 Laboratory 7 — Activity 1 (Part 2): Correspondents/Document Types CRUD, `PATCH` Schema Discovery & ACL Resilience (Rafael Macedo)

- **Trello Card:** [Lab S7 - Atividade 1 (Parte 2): Testes de Integração de Correspondentes, Tipos, PATCH e Resiliência ACL (Rafael)](https://trello.com/c/qFOfJPoS)
- **Status:** Complete
- **Objective:** Expand the cross-boundary integration test suite with 10 additional tests (`F6`–`F10` for Frontend ↔ Backend and `A6`–`A10` for Modern Backend ↔ ACL), covering Correspondents, Document Types, partial updates (`PATCH`), and advanced ACL failure/resilience scenarios.
- **Key Deliverables & Implementation:**
  - **Frontend ↔ Backend Contract Tests (`F6`–`F10` in `paperless/src/documents/tests/test_api_frontend_contract.py`, commit `85e319a` on `feature/lab7-integration-tests`):**
    - Added strict JSON Schemas `CORRESPONDENT`, `DOCUMENT_TYPE`, and `PERMISSIONS`, and discovered/documented a real contract difference in `DocumentSerializer`: `GET /api/documents/{id}/` returns `user_can_change: boolean`, whereas `PATCH`/`PUT /api/documents/{id}/` sets `full_perms = True` in `OwnedObjectSerializer` and replaces `user_can_change` with `permissions: {view: {users, groups}, change: {users, groups}}` (modeled via `oneOf` in `DOCUMENT_DETAIL`).
    - **`F6` (`HTTP 201` & `200`):** `test_201_create_correspondent_and_document_type_match_schemas` — Validates `POST` (`201`) and `GET` (`200` paginated list) for `/api/correspondents/` and `/api/document_types/` against `CORRESPONDENT` and `DOCUMENT_TYPE` schemas.
    - **`F7` (`HTTP 200 PATCH`):** `test_200_patch_document_updates_metadata_and_matches_schema` — Validates `PATCH /api/documents/{id}/` linking `title`, `correspondent`, `document_type`, `tags`, and `archive_serial_number`, asserting `DOCUMENT_DETAIL` compliance and database persistence.
    - **`F8` (`HTTP 204 DELETE` + FK Set-Null):** `test_204_delete_correspondent_removes_entity_and_clears_document_fk` — Validates `DELETE /api/correspondents/{id}/` (`204` empty body), `404 DETAIL_ERROR` on subsequent lookup, and automatic `correspondent: null` update on linked documents via `GET /api/documents/{id}/`.
    - **`F9` (`HTTP 400`, `401`, `404`):** `test_400_401_404_on_correspondents_document_types_and_document_patch` — Validates 6 error subtests (`400` invalid regex with `matching_algorithm=MATCH_REGEX`, `400` non-existent FK on `PATCH`, `401` unauthenticated `PATCH`/`POST`, and `404` non-existent correspondent/document_type IDs).
    - **`F10` (`HTTP 500` on `PATCH`):** `test_500_unexpected_failure_on_document_patch_does_not_leak_internals` — Injects an unexpected `RuntimeError` containing sensitive credentials/paths into `DocumentViewSet.perform_update`, verifying a sanitized `500 SERVER_ERROR` response and confirming the original document title remains intact.
  - **Modern Backend ↔ ACL Contract Tests (`A6`–`A10` in `ocr/packages/paperless-ocr-acl/tests/test_acl_schema_mapping.py`, commit `1237583` on `feature/lab7-acl-schema-tests`):**
    - **`A6` (Outbound/Inbound without Archive):** `test_outbound_and_inbound_without_archive_maps_empty_artifacts_schema` — Exercises `image/png` with `produce_archive=False` and `ocr_language="por+eng"`, verifying `OcrRequest`, `AcceptedJob`, and `OcrResult` with `artifacts: []` and confirming `get_archive_path() is None` with zero artifact download calls.
    - **`A7` (`GET /health` Schema Contract):** `test_health_endpoint_matches_openapi_schema_for_ready_and_unavailable_states` — Validates `GET /health` in both healthy (`200 {"status": "ready"}`) and degraded (`503 {"status": "engine_unavailable"}`) states against the `/health` response schemas in `openapi.json`.
    - **`A8` (Induced `409` Idempotency Conflict):** `test_induced_idempotency_conflict_returns_409_error_schema_and_maps_to_parse_error` — Reuses the same `Idempotency-Key` with a different payload/checksum, validating `409 IDEMPOTENCY_CONFLICT` against the OpenAPI `Error` schema and mapping to non-retryable `OCRACLParseError(code="idempotency_conflict")`.
    - **`A9` (Induced Corrupted Artifact SHA-256):** `test_induced_corrupted_artifact_digest_fails_integrity_check_and_cleans_scratch` — Tampers with the downloaded PDF bytes after a valid `OcrResult` metadata check, verifying that the ACL SHA-256 integrity guard raises `OCRACLParseError(code="invalid_artifact")` and deletes the partial `.part` file from scratch storage.
    - **`A10` (Induced Transient `503` on Polling with Retry):** `test_transient_503_on_poll_retries_and_completes_with_valid_schemas` — Injects a `503 ENGINE_UNAVAILABLE` (`retryable=True`) on the first `GET /v1/ocr-jobs/{job_id}` poll, verifying automatic backoff retry without re-submitting `POST /v1/ocr-jobs` and successful completion on the subsequent poll.
- **Documentation & Code:** Documented in [`Laboratories/Lab7/Lab7-Atv1.md`](../../Laboratories/Lab7/Lab7-Atv1.md) (`## Parte do Rafael`, commit `7dce9e4`).

---

### 2.3 Laboratory 7 — Activity 1 (Part 3): Upload, Search, Tasks & ACL Boundary/Routing Integration Tests (Marcus Cabral)

- **Trello Card:** [Lab S7 - Atividade 1 (Parte 3): Testes de Integração de Upload, Busca, Tarefas e Limites/Flags da ACL (Marcus)](https://trello.com/c/XmdzjuSx)
- **Status:** In Progress
- **Objective:** Complete the remaining 10 integration tests (`F11`–`F15` for Frontend ↔ Backend and `A11`–`A15` for Modern Backend ↔ ACL) to reach the 30-test group target for Laboratory 7 Activity 1.
- **Planned Scope & Non-Overlapping Test Cases:**
  - **Frontend ↔ Backend (`F11`–`F15` in `test_api_frontend_contract.py`):**
    - Cover document upload (`POST /api/documents/post_document/`), bulk edit (`POST /api/documents/bulk_edit/`), search/autocomplete (`/api/search/autocomplete/`), asynchronous task polling (`/api/tasks/`), and saved views/storage paths across HTTP `200`, `201`, `204`, `400`, `401`, `404`, and `500` with JSON Schema validation.
  - **Modern Backend ↔ ACL (`A11`–`A15` in `test_acl_schema_mapping.py`):**
    - Cover `413 PAYLOAD_TOO_LARGE` (exceeding `max_upload_bytes`), `415 UNSUPPORTED_MEDIA_TYPE`, `400 INVALID_REQUEST` (malformed multipart/options), polling timeout exhaustion (`OCRACLTimeoutError`), and feature-flag routing fallback (`route_to_acl_if_eligible` / `PAPERLESS_OCR_ACL_ENABLED`).

---

### 2.4 Laboratory 7 — Activity 2: Data Migration Strategy, Risk Analysis & Rollback Plan (Eduardo Nascimento)

- **Trello Card:** [Lab S7 - Atividade 2: Estratégia de Migração de Dados (EMC / Dual-Write + Backfill), Risco e Rollback (Eduardo)](https://trello.com/c/U6xGVvb0)
- **Status:** In Progress
- **Objective:** Select and specify the primary data migration strategy (**Expand–Migrate–Contract (EMC)** combined with **Dual-Write + Backfill**) to migrate Paperless-ngx metadata, OCR state, and search projections without service downtime or data loss.
- **Planned Scope & Deliverables:**
  - **Migration Strategy & Runbook:** Define the 3-phase Expand–Migrate–Contract lifecycle, execution windows, step-by-step operator runbook, and instant rollback procedures via feature flags and shadow-table retention.
  - **Temporary Schemas, Backfill Jobs & Idempotency:** Specify temporary staging structures/indexes, checkpointed batch backfill jobs (`INSERT ... ON CONFLICT DO UPDATE` with monotonic timestamp guards), and rate-limiting controls to avoid database lock contention.
  - **Consistency Verification Plan:** Detail automated post-backfill and pre-cutover verification using both **totalizer/aggregate checks** (`COUNT(*)`, status breakdowns, sum of page counts) and **stratified sample checks** (SHA-256 content/checksum comparison and vector similarity parity).

---

### 2.5 Assignment 7.4: BFF/API Aggregation, Hybrid Security (JWT/mTLS) & Data Migration Research (Allisia França)

- **Trello Card:** [S7 - Tarefa 7.4: BFF/API Aggregation, Segurança no Ambiente Híbrido (JWT/mTLS) e Migração de Dados (Allisia)](https://trello.com/c/Ww9Uwhdr)
- **Status:** Complete
- **Objective:** Design the Backend-for-Frontend (BFF) composition and observability layer for the modernized Paperless-ngx ecosystem, define end-to-end hybrid security controls (JWT/OAuth2 + mTLS), and research data migration patterns (Expand–Migrate–Contract and Dual-Write + Backfill).
- **Key Deliverables & Specifications:**
  - **1. BFF / API Aggregation (Composition & Observability):**
    - Designed the BFF layer composing responses across the **Monolith** (`paperless`), **OCR Microservice** (`ocr`), and **Search Microservice** (`search`) across three core endpoints:
      - `GET /bff/search`: Aggregates hybrid semantic/lexical search results from the Search Microservice with live permission/metadata enrichment from the Monolith.
      - `GET /bff/documents/{id}`: Composes document metadata from the Monolith, real-time OCR job status/artifacts from the OCR service, and semantic index freshness (`index_version`).
      - `POST /bff/upload`: Coordinates document ingestion, OCR job dispatch with `Idempotency-Key`, and asynchronous search indexing notification.
    - Specified the **OpenAPI contract** for the BFF endpoints, upstream **timeouts**, **retries with exponential backoff + jitter**, and **degraded fallback** behavior (e.g., falling back to monolith database filtering if the Search Microservice is temporarily unavailable, returning a `degraded: true` warning header/field).
    - Defined the observability stack: end-to-end `X-Correlation-Id` propagation, structured JSON logging, per-upstream latency (`p50`/`p95`/`p99`) and error rate metrics, and `/health` (liveness) + `/ready` (upstream readiness) endpoints.
  - **2. Security in the Hybrid Environment (Tokens & mTLS):**
    - Specified the **JWT / OAuth2** authentication and authorization flow at the BFF edge and internal microservices using least-privilege scopes (`documents:read`, `documents:write`, `search:query`, `ocr:submit`, `ocr:read`).
    - Designed **mutual TLS (mTLS)** for service-to-service communication between the BFF, Monolith, OCR Microservice, and Search Microservice with automated certificate/secret rotation and zero-trust identity verification.
    - Established **secure logging practices** (redacting `Authorization` headers, JWT bearer tokens, pre-signed URLs, and PII before emitting structured logs).
  - **3. Data Migration Research (EMC & Dual-Write + Backfill):**
    - Investigated and compared **Expand–Migrate–Contract (EMC)** and **Dual-Write + Backfill**, documenting scope, dual-write partial failure risks (solved via Transactional Outbox), execution plans, checkpointing, and idempotent replay guarantees to directly support Laboratory 7 Activity 2.

---

## 3. Team Members & Individual Contributions

| Member | Sprint Role | Primary Focus Area | Primary Activities | Trello Card | Status |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **Allisia França** | Fullstack Developer | **Assignment 7.4** (BFF, Security & Migration Research) | BFF API aggregation (`/bff/search`, `/bff/documents/{id}`, `/bff/upload`) & OpenAPI contract, resilience & observability (`correlation-id`, metrics, degraded fallback), hybrid JWT/mTLS security, EMC & Dual-Write research | [Card #59](https://trello.com/c/Ww9Uwhdr) | Complete |
| **André Figueira** | Fullstack Developer | **Lab 7 - Activity 1 (Part 1)** | JSON Schema contract test harness (`Draft202012Validator`), 5 Frontend ↔ Backend tests (`F1`–`F5`) & 5 Modern Backend ↔ ACL tests (`A1`–`A5`) | [Card #55](https://trello.com/c/wGB6KOpR) | Complete |
| **Eduardo Nascimento** | Fullstack Developer | **Lab 7 - Activity 2** | Data migration strategy (Expand–Migrate–Contract & Dual-Write + Backfill), risk & rollback plan, operational runbook, sample & totalizer consistency checks | [Card #58](https://trello.com/c/U6xGVvb0) | In Progress |
| **Marcus Cabral** | Fullstack Developer | **Lab 7 - Activity 1 (Part 3)** | Remaining 10 integration tests: 5 Frontend ↔ Backend (`F11`–`F15`: upload, search, tasks, bulk edit) & 5 Modern Backend ↔ ACL (`A11`–`A15`: `413`/`415`/`400`, timeout, feature-flag routing) | [Card #57](https://trello.com/c/XmdzjuSx) | In Progress |
| **Rafael Macedo** | Fullstack / Scrum Master | **Lab 7 - Activity 1 (Part 2)** & Scrum Master | 10 integration tests: 5 Frontend ↔ Backend (`F6`–`F10`: Correspondents, Document Types, `PATCH` schema, FK `SET_NULL`, sanitized `500`) & 5 Modern Backend ↔ ACL (`A6`–`A10`: no-archive, `/health`, `409` idempotency, SHA-256 corruption, transient `503` retry), Sprint 7 Trello & Wiki management | [Card #56](https://trello.com/c/qFOfJPoS) | Complete |

### 3.1 Allisia França

- **Role:** Fullstack Developer (Assignment 7.4 Lead — BFF, Hybrid Security & Migration Research)
- **Sprint Contributions:**
  - Completed **Assignment 7.4**, designing the BFF/API Aggregation architecture and OpenAPI specification for `/bff/search`, `/bff/documents/{id}`, and `/bff/upload` across the Monolith, OCR, and Search services.
  - Specified resilience policies (per-upstream timeouts, exponential backoff retries, and degraded search fallback) and observability standards (`X-Correlation-Id` propagation, structured JSON logs, upstream latency/error histograms, and `/health` & `/ready` probes).
  - Defined the hybrid security architecture combining OAuth2/JWT least-privilege scopes, internal service-to-service mTLS, automated secret rotation, and token-redacted logging, along with comparative research on Expand–Migrate–Contract and Dual-Write + Backfill.

### 3.2 André Figueira

- **Role:** Fullstack Developer (Lab 7 Activity 1 Part 1 Lead)
- **Sprint Contributions:**
  - Authored the baseline cross-boundary JSON Schema test infrastructure and implemented the first **10 integration tests** for **Laboratory 7 — Activity 1**:
    - 5 Frontend ↔ Backend tests (`F1`–`F5`) in `paperless/src/documents/tests/test_api_frontend_contract.py` validating `200`, `201`, `204`, `400`, `401`, `404`, and `500` on `/api/documents/` and `/api/tags/`.
    - 5 Modern Backend ↔ ACL tests (`A1`–`A5`) in `ocr/packages/paperless-ocr-acl/tests/test_acl_schema_mapping.py` validating outbound/inbound payload mapping against `services/ocr-mock/openapi.json` and induced `503`, `500`, and failed-job states.
  - Documented the Part 1 architecture, schemas, and test matrix in [`Laboratories/Lab7/Lab7-Atv1.md`](../../Laboratories/Lab7/Lab7-Atv1.md).

### 3.3 Eduardo Nascimento

- **Role:** Fullstack Developer (Lab 7 Activity 2 Lead)
- **Sprint Contributions:**
  - Leading **Laboratory 7 — Activity 2** (Data Migration + Risk & Rollback), defining the **Expand–Migrate–Contract (EMC)** and **Dual-Write + Backfill** migration plan for Paperless-ngx.
  - Specifying temporary staging schemas/indexes, idempotent backfill batch jobs, maintenance windows, rollback triggers, and automated consistency verification (totalizers and stratified sample checksums).

### 3.4 Marcus Cabral

- **Role:** Fullstack Developer (Lab 7 Activity 1 Part 3 Lead)
- **Sprint Contributions:**
  - Implementing the third increment of **10 integration tests** (`F11`–`F15` and `A11`–`A15`) for **Laboratory 7 — Activity 1**, covering document upload (`post_document`), bulk operations, search autocomplete, task status endpoints, and ACL boundary limits (`413`, `415`, `400`, polling timeouts, and feature-flag fallback).

### 3.5 Rafael Macedo

- **Role:** Fullstack / Scrum Master (Lab 7 Activity 1 Part 2 Lead)
- **Sprint Contributions:**
  - Implemented the second increment of **10 integration tests** for **Laboratory 7 — Activity 1**:
    - 5 Frontend ↔ Backend tests (`F6`–`F10`) in `paperless/src/documents/tests/test_api_frontend_contract.py` (commit `85e319a` on `feature/lab7-integration-tests`), covering `/api/correspondents/`, `/api/document_types/`, `PATCH /api/documents/{id}/` (resolving the `user_can_change` vs. `permissions` serializer contract asymmetry), `DELETE` with FK `SET_NULL` verification, and induced `500` sanitization on `PATCH`.
    - 5 Modern Backend ↔ ACL tests (`A6`–`A10`) in `ocr/packages/paperless-ocr-acl/tests/test_acl_schema_mapping.py` (commit `1237583` on `feature/lab7-acl-schema-tests`), covering `produce_archive=False` (`image/png`), `/health` `200`/`503` OpenAPI validation, `409 IDEMPOTENCY_CONFLICT`, corrupted artifact SHA-256 detection with `.part` file cleanup, and transient `503` polling retry/backoff.
  - Updated [`Laboratories/Lab7/Lab7-Atv1.md`](../../Laboratories/Lab7/Lab7-Atv1.md) (commit `7dce9e4`), organized Sprint 7 cards (`#55`–`#59`) on the _Paperless - Grupo 2_ Trello board, and published the Week 7 Scrum documentation.

---

## 4. Next Steps for Week 8

1. **Finalize Lab 7 Activity 1 (Part 3 — Marcus Cabral) & Activity 2 (Eduardo Nascimento):** Complete and merge Marcus's 10 integration tests (`F11`–`F15` and `A11`–`A15`) to reach all 30 integration tests, and publish Eduardo's complete Data Migration, Risk & Rollback document (`Lab7-Atv2.md`).
2. **Merge Lab 7 Integration Test Branches into `develop`:** Open and merge the Merge Requests for `feature/lab7-integration-tests` in `paperless` and `feature/lab7-acl-schema-tests` in `ocr` into `develop` after Part 3 completion.
3. **BFF Prototype & Hybrid Security Integration:** Apply the Assignment 7.4 BFF composition, `X-Correlation-Id` observability, and JWT/mTLS security specifications to the integrated microservices environment in preparation for the final Capstone milestones.
