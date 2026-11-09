# Scrum - Week 6 Sprint Report

## 1. Overview & Objectives

During Week 6 (Nov 02 – Nov 08, 2026), the team operated across two coordinated fronts to complete both **Laboratory 6** (Search Database-per-Service with Semantic Search) and the **Capstone Mid Term** cumulative delivery:

1. **Laboratory 6 — Database-per-Service with Semantic Search PoC & Technology Decision (Rafael Macedo, André Figueira, and Eduardo Nascimento):** Adopted the **Database-per-Service** pattern to replace Paperless-ngx's embedded, file-locked Tantivy index with a dedicated search database backing the Search Microservice (port `8081`). The team evaluated and benchmarked **PostgreSQL 16 + `pgvector`** against **Elasticsearch 8.15** across 75 domain documents (`paperless/poc/lab6-search/`), produced a weighted decision matrix justifying the adoption of PostgreSQL 16 + `pgvector`, specified the API-first **OpenAPI 3.1.0** contract (`/search` and `/suggest`), designed the denormalized schema and asynchronous indexing pipeline (`Transactional Outbox` + `search_index_events`), and formalized CAP Theorem trade-offs and a 5-pillar data reconciliation plan.
2. **Capstone Mid Term Consolidation, CI/CD Automation & Architectural Alignment (Marcus Cabral and Allisia França):** Completed the cumulative **Capstone Mid Term** milestone across the `ocr`, `paperless`, and `wiki` repositories, including automated CI/CD verification pipelines (`.gitlab-ci.yml`), end-to-end integration test suites (`mock` and `tesseract` engines), alignment of the modernized C4 Level 2 (`C4-Nivel2-Modernizado.md`) and Upload Sequence (`Fluxo-Upload-Legado-vs-Moderno.md`) diagrams with the implemented runtime and Lab 6 database decision, and creation of the official release git tag `v1.0.0-partial` on `main`.

The primary sprint goals achieved were:

1. **Minimum Technology Evaluation & Dual-Engine Search PoC (Lab 6 - Tasks 1 & 2 — Rafael Macedo):** Evaluated **PostgreSQL 16 + `pgvector` (GIN + HNSW)** vs. **Elasticsearch 8.15 (Lucene BM25 + HNSW)** under the CAP Theorem and project requirements, and implemented a reproducible Docker Compose PoC (`poc/lab6-search/`) indexing 75 Paperless-ngx documents with 64-dimensional vectors and benchmarking 11 full-text, filtered, semantic vector, and hybrid RRF queries.
2. **Weighted Comparative Matrix & API-First OpenAPI 3.1.0 Specification (Lab 6 - Tasks 3 & 4 — André Figueira):** Formulated the weighted technology decision matrix (**4.60 / 5.00** for PostgreSQL + `pgvector` vs. **3.85 / 5.00** for Elasticsearch) and authored the complete OpenAPI 3.1.0 specification (`poc/lab6-search/openapi.yaml`) defining `GET /search` and `GET /suggest` with pagination, metadata/RBAC filters, `<mark>` highlighting, hybrid ranking, eventual-consistency headers (`index_version`, `indexed_at`), and RFC 9457 error schemas.
3. **Denormalized Search Modeling, Event Pipeline & CAP Reconciliation Plan (Lab 6 - Tasks 5 & 6 — Eduardo Nascimento):** Designed the query-oriented denormalized projection (`search_documents`), the asynchronous ingestion pipeline (`Transactional Outbox` → Valkey/Redis `search_index_events` → Embedding Worker → idempotent `UPSERT`), the conceptual handling of eventual consistency lag, and the 5-pillar CAP reconciliation strategy (`AP` read availability with monotonic versioning, retries + DLQ, anti-entropy checksum jobs, and zero-downtime atomic table swaps).
4. **Capstone Mid Term Delivery, CI/CD & Diagram Synchronization (Mid Term — Marcus Cabral & Allisia França):** Merged `develop` into `main` with release tag `v1.0.0-partial` across `ocr` and `paperless`, automated Docker/CI test runners for both standalone and integrated OCR flows, and synchronized the C4 Level 2 and Upload Flow diagrams with the real implementation and PostgreSQL 16 + `pgvector` search architecture.

---

## 2. Completed Activities & Deliverables

### 2.1 Activity 1 (Tasks 1 & 2): Minimum Technology Evaluation & Search PoC with Two Databases (Lab 6 — Rafael Macedo)

- **Trello Card:** [Lab S6 - Atividade 1 (Tarefas 1 e 2): Avaliação de Tecnologia e PoC de Busca Semântica (pgvector vs. Elasticsearch) (Rafael)](https://trello.com/c/7XIZX6pr)
- **Objective:** Adopt the Database-per-Service pattern for the Paperless-ngx Search Microservice (port `8081`), evaluate two candidate search database technologies under the CAP Theorem, and implement a working Proof of Concept (PoC) indexing 50–100 documents to benchmark full-text, filtered, semantic vector, and hybrid search queries.
- **Key Deliverables & Analysis:**
  - **Legacy Search Diagnosis & Database-per-Service Motivation:**
    - Documented four structural bottlenecks in the legacy embedded Tantivy index (`src/documents/search/_backend.py` and `_schema.py`): (1) write contention via exclusive disk `filelock` causing `SearchIndexLockError` under concurrent Celery OCR tasks, (2) stateful local filesystem coupling (`settings.INDEX_DIR`), (3) blocking full-index rebuilds on schema/language changes, and (4) purely lexical stem matching unable to retrieve conceptually related documents when exact terms differ.
  - **Task 1 — Minimum Technology Evaluation (`PostgreSQL 16 + pgvector` vs. `Elasticsearch 8.15`):**
    - Compared **PostgreSQL 16 + `pgvector`** (native Portuguese `tsvector`, `ts_rank_cd`, GIN inverted indexes, and HNSW cosine graphs) against **Elasticsearch 8.15** (Apache Lucene immutable segments, BM25, Brazilian analyzer, and HNSW `dense_vector`).
    - Analyzed both engines under the **CAP Theorem**: PostgreSQL 16 + `pgvector` operates as **CP** on its primary node with immediate read-after-write transactional visibility across text, metadata filters, RBAC arrays, and vectors; Elasticsearch 8.15 operates as **AP** by default with internal eventual consistency governed by its 1-second Lucene segment refresh cycle.
  - **Task 2 — Basic Proof of Concept (`paperless/poc/lab6-search/`):**
    - Created an isolated Docker Compose environment running `pgvector/pgvector:pg16` (port `5433`) and `elasticsearch:8.15.0` (port `9200`).
    - Built a deterministic dataset generator (`dataset/generate_dataset.py`) producing **75 realistic documents** (`dataset/documents_75.json`) across 15 domain categories (invoices, tax DARFs, NF-e, medical lab reports, legal contracts, HR records, banking PIX receipts, architecture ADRs, LGPD reports, etc.) with 64-dimensional normalized embeddings.
    - Executed automated benchmarks (`run_poc.py` and `tests/test_poc.py`) across **11 queries** (3 Full-Text Search, 3 Basic/Combined Metadata & RBAC Filters, 3 Semantic Vector Queries where strict lexical search returns 0 hits, and 2 Hybrid RRF Queries):
      - **Query Latency:** PostgreSQL + `pgvector` achieved **0.75 ms average latency** (`1.44 ms` max) vs. **12.61 ms average** (`21.51 ms` max) on Elasticsearch.
      - **Indexing Time:** **59.42 ms** (`0.79 ms/doc`) on PostgreSQL vs. **76.76 ms** (`1.02 ms/doc`) on Elasticsearch.
      - **Container Memory Footprint:** **39.11 MiB RAM** on PostgreSQL + `pgvector` vs. **1.08 GiB RAM** on Elasticsearch (~28x lower memory consumption).
      - **Semantic Recall:** Both engines achieved **100% top-3 agreement** on natural-language semantic queries (e.g., querying *"despesas com conta de luz e eletricidade residencial"* retrieved Enel kWh invoices with `0.9672` cosine similarity despite zero lexical overlap).
- **Documentation & Code:** Published in [`Laboratories/Lab6/Lab6-Atv1.md`](../../Laboratories/Lab6/Lab6-Atv1.md) and versioned in `poc/lab6-search/` in the `paperless` repository.

---

### 2.2 Activity 1 (Tasks 3 & 4): Comparative Decision Table & Preliminary API-First OpenAPI Specification (Lab 6 — André Figueira)

- **Trello Card:** [Lab S6 - Atividade 1 (Tarefas 3 e 4): Matriz Comparativa, Decisão Tecnológica e Contrato OpenAPI de Busca (André)](https://trello.com/c/l3axd1Kv)
- **Objective:** Formulate a clear comparative decision matrix justifying why one search database technology was selected over the other, and define the preliminary API-first OpenAPI specification for the `/search` and `/suggest` endpoints.
- **Key Deliverables & Specifications:**
  - **Task 3 — Weighted Comparative Matrix & Technology Justification:**
    - Evaluated both candidate technologies across 8 weighted criteria (1–5 scale): Full-text & hybrid quality (20%), Measured PoC performance (20%), Memory footprint & operational cost (15%), Semantic search & structured filters (15%), Team expertise & operations (10%), Horizontal scalability & HA (10%), Idempotency & reconciliation (5%), and Migration effort (5%).
    - **Final Weighted Score:** **PostgreSQL 16 + `pgvector` scored 4.60 / 5.00** vs. **3.85 / 5.00 for Elasticsearch 8.15**.
    - **Decision:** Adopted **PostgreSQL 16 + `pgvector`** as the dedicated database for the Search Microservice, delivering identical functional accuracy and semantic recall while consuming ~28x less RAM and ~16x lower query latency in containerized deployments, simplifying idempotent `INSERT ... ON CONFLICT DO UPDATE` consumers, and avoiding JVM operational overhead. Documented risk mitigations (HNSW tuning parameters `m`, `ef_construction`, `hnsw.ef_search`, Portuguese dictionary + `unaccent`, and SLO-driven re-evaluation triggers).
  - **Task 4 — Preliminary Search API Contract (API-First / OpenAPI 3.1.0):**
    - Authored and versioned [`poc/lab6-search/openapi.yaml`](https://gitlab.com/jala-university1/cohort-3/PT.CSSD-365.GA.T2.26.M2/SB/grupo2/paperless/-/blob/develop/poc/lab6-search/openapi.yaml) targeting `http://localhost:8081/api/v1` with automated contract validation tests in `poc/lab6-search/tests/test_poc.py`.
    - **`GET /search` Endpoint:** Supports `q` (1–500 chars), `mode` (`text`, `semantic`, `hybrid` via Reciprocal Rank Fusion), pagination (`page`, `page_size` up to 100), metadata filters (`document_type`, `correspondent`, repeatable `tags`, `created_from`, `created_to`), and XSS-safe `<mark>` snippet highlighting (`highlight=true`), enforcing pre-ranking JWT RBAC authorization (`owner_id` / `viewer_ids`).
    - **`GET /suggest` Endpoint:** Provides prefix autocomplete (`q` 2–100 chars, `field` in `all|title|correspondent|document_type|tag`, `limit`, `document_type`) strictly filtered by user permissions to prevent metadata leakage.
    - **Eventual Consistency & Error Taxonomy:** Exposes `index_version`, `indexed_at`, and `X-Search-Index-Version` on search responses so clients can observe projection freshness, and standardizes RFC 9457 Problem Details (`application/problem+json`) across `400`, `401`, `422`, `429` (`Retry-After`), and `503 Search Unavailable`.
- **Documentation & Code:** Published in [`Laboratories/Lab6/Lab6-Atv3.md`](../../Laboratories/Lab6/Lab6-Atv3.md) and [`Laboratories/Lab6/Lab6-Atv4.md`](../../Laboratories/Lab6/Lab6-Atv4.md), and versioned in `poc/lab6-search/openapi.yaml`.

---

### 2.3 Activity 1 (Tasks 5 & 6): Preliminary Modeling, Indexing Pipeline & CAP Consistency Trade-offs (Lab 6 — Eduardo Nascimento)

- **Trello Card:** [Lab S6 - Atividade 1 (Tarefas 5 e 6): Modelagem Denormalizada, Pipeline de Indexação e Reconciliação CAP (Eduardo)](https://trello.com/c/y9yXGgAG)
- **Objective:** Define the preliminary denormalized search mappings and asynchronous indexing pipeline, explain how eventual consistency is handled conceptually, and document the CAP Theorem consistency trade-offs and data reconciliation plan.
- **Key Deliverables & Architecture:**
  - **Task 5 — Preliminary Modeling, Indexing Pipeline & Eventual Consistency:**
    - **Query-Oriented Denormalization:** Transformed the normalized 3NF relational schema in the monolith (`documents_document`, `documents_correspondent`, `documents_documenttype`, `documents_tag`, `auth_user`) into a self-contained, single-table read projection (`search_documents`) in the dedicated PostgreSQL + `pgvector` instance, eliminating runtime `JOIN`s.
    - **Field Mappings & Index Structures:** Mapped every attribute to its specialized index: B-Tree on scalar filters (`id`, `document_type`, `correspondent`, `created`, `owner_id`), GIN inverted indexes on multi-valued arrays (`tags`, `viewer_ids`) and weighted Portuguese full-text column `search_tsv` (Weight `A` for `title`, `B` for `correspondent`/`document_type`, `C` for OCR `content`, `D` for `notes_text`), and HNSW cosine index (`m = 16, ef_construction = 100`) on `embedding vector(64)`.
    - **Asynchronous Indexing Pipeline:** Designed the end-to-end event flow: ACID persistence + `Transactional Outbox` in the monolith → asynchronous relay to Valkey/Redis `search_index_events` → *Search Ingestion Worker* generating normalized dense embeddings → idempotent `UPSERT` (`ON CONFLICT (id) DO UPDATE ... WHERE search_documents.modified <= EXCLUDED.modified`).
    - **Conceptual Lag Analysis:** Quantified total eventual consistency lag ($T_{\text{lag}} = T_{\text{queue}} + T_{\text{ml}} + T_{\text{index}} < 500\text{ ms}$ in steady state, $2\text{–}5\text{ s}$ under burst uploads) and detailed how direct primary-key reads (`GET /api/documents/{id}/`), `index_version` metadata, and UI status indicators keep the user experience seamless.
  - **Task 6 — Consistency Trade-offs (CAP) & Reconciliation Plan:**
    - **CAP Positioning:** Formalized the distributed Search Subsystem as an **AP architecture with Eventual Consistency** at the cross-service boundary—prioritizing continuous, sub-millisecond query availability (`/search` and `/suggest`) during monolith OCR spikes or message broker partitions over blocking two-phase commit (2PC) linearizability.
    - **5-Pillar Data Reconciliation & Self-Healing Plan:**
      1. *At-Least-Once Delivery via Transactional Outbox Pattern* (`outbox_events` committed atomically with `documents_document`).
      2. *Idempotent Consumer with Monotonic Version Guard* (`WHERE search_documents.modified <= EXCLUDED.modified`) preventing duplicate records and out-of-order event regression.
      3. *Operational Resilience with Exponential Backoff (1s, 5s, 30s) & Dead-Letter Queue (`search_index_events_dlq`)* isolating poison-pill payloads.
      4. *Periodic Anti-Entropy Reconciliation Job* comparing `(id, checksum, modified)` tuples between the monolith and search database to surgically repair missing, stale, or orphaned records.
      5. *Zero-Downtime Full Reindex via Shadow Table (`search_documents_v2`) & Atomic Rename Swap* supporting future embedding dimension upgrades without service interruption.
- **Documentation:** Published in [`Laboratories/Lab6/Lab6-Atv5.md`](../../Laboratories/Lab6/Lab6-Atv5.md) and [`Laboratories/Lab6/Lab6-Atv6.md`](../../Laboratories/Lab6/Lab6-Atv6.md).

---

### 2.4 Capstone Mid Term Delivery: Real OCR Integration, CI/CD & Architectural Alignment (Mid Term — Marcus Cabral & Allisia França)

- **Trello Cards:**
  - [S5 / Mid Term - Implementação do Motor OCR Real (OCRmyPDF/Tesseract), Contrato de Erros e Resiliência da ACL (Marcus)](https://trello.com/c/7014y0Ct)
  - [S5 / Mid Term - Consolidação Arquitetural (Semanas 01–05) e Reflexão de Padrões de Comunicação (Allisia)](https://trello.com/c/qjatEnju)
  - [S5 / Mid Term - Suíte de Validação Dual-Engine (Mock/Tesseract), Contratos OpenAPI e Fluxo E2E (André)](https://trello.com/c/kpKyJyOJ)
- **Objective:** Finalize the cumulative Weeks 01–06 technical deliverables, CI/CD automation, architectural diagram alignment, and official release tagging (`v1.0.0-partial`) for the **Capstone Mid Term** submission.
- **Key Deliverables & Implementation:**
  - **Architectural Diagram Alignment with Implemented Code & Lab 6 Decision (Marcus Cabral):**
    - Updated [`Diagrams/C4/C4-Nivel2-Modernizado.md`](../../Diagrams/C4/C4-Nivel2-Modernizado.md) and [`Diagrams/Flows/Fluxo-Upload-Legado-vs-Moderno.md`](../../Diagrams/Flows/Fluxo-Upload-Legado-vs-Moderno.md) (commit `7080b06`) to accurately reflect the implemented state vs. target architecture:
      - Documented that the standalone OCR service runs on Python's standard-library HTTP server with background worker threads exposing `/v1/ocr-jobs`, `/v1/ocr-jobs/{id}`, and `/v1/ocr-jobs/{id}/artifacts/{id}` directly over HTTP (removing the unused `ocr_jobs` broker edge).
      - Clarified that legacy parser fallback is decided prior to the ACL by `route_to_acl_if_eligible`, and upload staging uses local `SCRATCH_DIR`.
      - Updated the Search Microservice backing store in the C2 and sequence diagrams to **PostgreSQL 16 + `pgvector`**, aligning the global project architecture with the Lab 6 technology decision.
  - **CI/CD Automation, E2E Integration Harness & Release Tagging `v1.0.0-partial` (Allisia França):**
    - Configured automated GitLab CI pipelines (`.gitlab-ci.yml`, `docker/ci/Dockerfile`, `scripts/configure_runner_docker.py`, `scripts/ocr_test_support.py`, `scripts/ocr_integration_ci.py`) across both `ocr` and `paperless` repositories, adding comprehensive infrastructure and runner test suites (`test_ci_docker_executor.py`, `test_runners.py`, `test_ocr_infrastructure.py`).
    - Merged `develop` into `main` (MR `!5` in `ocr` and MR `!5` in `paperless`) and published the official Capstone Mid Term release tag **`v1.0.0-partial`** (`ac6e74c` in `ocr`, `0131e00` in `paperless`), consolidating all unit, contract, permission, rollback, and dual-engine (`mock` + `tesseract`) E2E evidence.

---

## 3. Team Members & Individual Contributions

| Member | Sprint Role | Primary Focus Area | Primary Activities | Trello Card | Status |
| :--- | :--- | :--- | :--- | :--- | :--- |
| **Allisia França** | Fullstack Developer | **Capstone Mid Term** & CI/CD | Cumulative Mid Term synthesis & reflection, GitLab CI/CD pipelines (`ocr` & `paperless`), MR `!5` merges & `v1.0.0-partial` release tags | [Card #46](https://trello.com/c/qjatEnju) | Complete |
| **André Figueira** | Fullstack Developer | **Lab 6 (Tasks 3 & 4)** & Mid Term | Weighted comparative decision matrix (PG + `pgvector` vs. ES), API-first OpenAPI 3.1.0 contract (`openapi.yaml`), Mid Term E2E validation | [Card #53](https://trello.com/c/l3axd1Kv) / [Card #45](https://trello.com/c/kpKyJyOJ) | Complete |
| **Eduardo Nascimento** | Fullstack Developer | **Lab 6 (Tasks 5 & 6)** | Denormalized search data model (`search_documents`), Outbox + `search_index_events` pipeline, CAP trade-offs & 5-pillar reconciliation plan | [Card #54](https://trello.com/c/y9yXGgAG) | Complete |
| **Marcus Cabral** | Fullstack Developer | **Capstone Mid Term** & Architecture | Phase 2 real OCR engine (`OCRmyPDF`/`Tesseract`), ACL backoff/retry resilience, C2 & To-Be Upload diagram alignment with code & `pgvector` | [Card #44](https://trello.com/c/7014y0Ct) | Complete |
| **Rafael Macedo** | Fullstack / Scrum Master | **Lab 6 (Tasks 1 & 2)** & Scrum Master | Technology evaluation (`pgvector` vs. ES), Docker Compose search PoC (75 docs, 11 queries), Sprint 6 Trello & Wiki management | [Card #52](https://trello.com/c/7XIZX6pr) | Complete |

### 3.1 Allisia França

- **Role:** Fullstack Developer (Capstone Mid Term & CI/CD Integration)
- **Sprint Contributions:**
  - Led the final integration, CI/CD automation, and release engineering for the **Capstone Mid Term** across the `ocr` and `paperless` repositories.
  - Implemented and validated `.gitlab-ci.yml`, `docker/ci/Dockerfile`, `scripts/ocr_test_support.py`, and `scripts/ocr_integration_ci.py` to automate contract and end-to-end verification in Dockerized runners.
  - Completed Merge Requests `!4` and `!5` merging `develop` into `main` and tagged **`v1.0.0-partial`** in both repositories, ensuring full reproducibility for the Mid Term evaluation.

### 3.2 André Figueira

- **Role:** Fullstack Developer (Lab 6 Tasks 3 & 4 Lead & Mid Term Validation)
- **Sprint Contributions:**
  - Authored **Laboratory 6 — Task 3** in [`Laboratories/Lab6/Lab6-Atv3.md`](../../Laboratories/Lab6/Lab6-Atv3.md), establishing the 8-criterion weighted decision matrix (**4.60 / 5.00** for PostgreSQL + `pgvector` vs. **3.85 / 5.00** for Elasticsearch), justifying the technology choice, and mapping operational risks and mitigations.
  - Authored **Laboratory 6 — Task 4** in [`Laboratories/Lab6/Lab6-Atv4.md`](../../Laboratories/Lab6/Lab6-Atv4.md) and implemented [`poc/lab6-search/openapi.yaml`](https://gitlab.com/jala-university1/cohort-3/PT.CSSD-365.GA.T2.26.M2/SB/grupo2/paperless/-/blob/develop/poc/lab6-search/openapi.yaml) along with OpenAPI contract unit tests in `poc/lab6-search/tests/test_poc.py` (commit `51f3840`), defining `/search` and `/suggest`, RBAC pre-filtering, RRF hybrid mode, `<mark>` highlighting, and RFC 9457 error responses.
  - Supported dual-engine (`mock` and `tesseract`) contract and E2E verification for the Capstone Mid Term delivery.

### 3.3 Eduardo Nascimento

- **Role:** Fullstack Developer (Lab 6 Tasks 5 & 6 Lead)
- **Sprint Contributions:**
  - Authored **Laboratory 6 — Task 5** in [`Laboratories/Lab6/Lab6-Atv5.md`](../../Laboratories/Lab6/Lab6-Atv5.md) (commit `4f35e1a`), designing the query-oriented denormalized projection (`search_documents`), mapping field weights (`A`–`D`) and index structures (GIN, B-Tree, HNSW), and modeling the asynchronous indexing pipeline (`Transactional Outbox` → Redis `search_index_events` → Embedding Worker → idempotent `UPSERT`).
  - Authored **Laboratory 6 — Task 6** in [`Laboratories/Lab6/Lab6-Atv6.md`](../../Laboratories/Lab6/Lab6-Atv6.md), formalizing the CAP Theorem `AP` consistency trade-offs for distributed search and designing the 5-pillar reconciliation architecture (Transactional Outbox, monotonic timestamp guard, exponential backoff + DLQ, nightly checksum anti-entropy job, and zero-downtime shadow-table swap).

### 3.4 Marcus Cabral

- **Role:** Fullstack Developer (Capstone Mid Term & OCR/Architecture Lead)
- **Sprint Contributions:**
  - Delivered the **Phase 2 Real OCR Engine** (`OCRmyPDF` + `Tesseract`), OpenAPI 3.1.0 error contract standardization, and ACL retry/exponential backoff resilience for the **Capstone Mid Term**.
  - Updated the official architectural diagrams in [`Diagrams/C4/C4-Nivel2-Modernizado.md`](../../Diagrams/C4/C4-Nivel2-Modernizado.md) and [`Diagrams/Flows/Fluxo-Upload-Legado-vs-Moderno.md`](../../Diagrams/Flows/Fluxo-Upload-Legado-vs-Moderno.md) (commit `7080b06`), aligning the C2 container diagram and To-Be upload sequence with the actual codebase implementation and incorporating **PostgreSQL 16 + `pgvector`** as the Search Microservice database.

### 3.5 Rafael Macedo

- **Role:** Fullstack / Scrum Master (Lab 6 Tasks 1 & 2 Lead)
- **Sprint Contributions:**
  - Authored **Laboratory 6 — Tasks 1 & 2** in [`Laboratories/Lab6/Lab6-Atv1.md`](../../Laboratories/Lab6/Lab6-Atv1.md) (commit `60c7f0d`), diagnosing the legacy Tantivy file-lock and state limitations and evaluating **PostgreSQL 16 + `pgvector`** vs. **Elasticsearch 8.15** under the CAP Theorem.
  - Implemented the complete **Search Database-per-Service PoC** in `paperless/poc/lab6-search/` (commit `9772b07`), including Docker Compose orchestration, the 75-document domain dataset (`documents_75.json`), SQL/Lucene index schemas, comparative benchmark runner (`run_poc.py`), and automated verification suite (`tests/test_poc.py`).
  - Managed Sprint 6 task tracking on the _Paperless - Grupo 2_ Trello board and synchronized the Week 6 Sprint Report and Sprint Directory in the GitLab Wiki.

---

## 4. Next Steps for Week 7

1. **Standalone Search Service Implementation (`US-01` & `US-02`):** Promote the `poc/lab6-search/` PostgreSQL 16 + `pgvector` prototype and `openapi.yaml` contract into the standalone Search Microservice container on port `8081`, wiring the asynchronous `search_index_events` consumer and `/api/v1/search` & `/api/v1/suggest` HTTP endpoints.
2. **Merge Lab 6 OpenAPI Contract Branch into `develop`:** Complete peer review and merge `feature/lab6-activity1-tasks3-4` (`openapi.yaml` and contract tests) into `develop` in the `paperless` repository.
3. **ACL Circuit Breaker & Observability (`US-03` & `US-04`):** Advance post-Mid Term backlog items covering fast-fail circuit breaking in `paperless-ocr-acl` and Prometheus metrics export (`/metrics`) across the extracted microservices.
