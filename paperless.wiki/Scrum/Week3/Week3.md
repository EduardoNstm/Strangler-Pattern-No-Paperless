# Scrum - Week 3 Sprint Report

## 1. Overview & Objectives

During Week 3 (Oct 12 – Oct 18, 2026), the team achieved a critical architectural milestone in the Capstone modernization roadmap: the decomposition and planned extraction of the Paperless-ngx OCR ingestion pipeline. Guided by the **Strangler Fig Pattern** (*Martin Fowler*) and an **Anti-Corruption Layer (ACL)**, the sprint combined in-depth legacy reverse engineering, hands-on proof-of-concept (PoC) implementation, automated end-to-end testing, and formal interface contract design.

The primary sprint goals achieved were:
1. **Mapping Ingestion & OCR Integration Boundaries (Activity 1):** Reverse engineered the legacy codebase (`documents/consumer.py`, `documents/tasks.py`, `paperless/parsers/`) to produce a canonical inventory of 16 interaction points (`I-01` to `I-16`), an end-to-end sequence diagram, and an extraction boundary matrix evaluating impact and decoupling effort.
2. **Developing and Validating the ACL Proof of Concept (Activity 2):** Implemented an isolated, standalone ACL Python package (`packages/paperless-ocr-acl/`) and an independent OCR mock microservice (`services/ocr-mock/`). Integrated the ACL into the monolith via a 13-line adapter in `src/documents/consumer.py` gated behind a feature flag, and validated the complete flow with an automated suite of 13 pytest cases (including end-to-end HTTP upload, Celery execution, and Tantivy search indexing).
3. **Formalizing Migration Planning, Interfaces & Contracts (Activity 3):** Standardized the REST / OpenAPI 3.1.0 contract, asynchronous job lifecycle, error response taxonomy, and security boundaries. Outlined an incremental 6-phase Strangler Fig migration roadmap with defined milestones, observability SLIs/SLOs, and multi-level emergency rollback procedures.
4. **Scaffolding Microservices Infrastructure:** Established the standalone repository and directory structures for the decoupled `ocr` and `search` services, ensuring clean container bases and healthcheck endpoints.
5. **Agile Sprint Tracking:** Tracked backlog items, peer reviews, and deliverables on the team Trello board and synchronized all technical documentation in the GitLab Wiki.

---

## 2. Completed Activities & Deliverables

### 2.1 Activity 1: Mapping Integration Points and OCR Boundaries (Group)

- **Objective:** Obtain a rigorous understanding of how the OCR module is integrated into Paperless-ngx, identifying logical, data, filesystem, and authentication boundaries.
- **Key Deliverables & Analysis:**
  - **Canonical Interaction Inventory (`I-01` to `I-16`):** Documented every step of the ingestion pipeline from upload (`PostDocumentView`), Celery enqueueing (`ConsumableDocument` with scratch filesystem path), worker execution (`ConsumerPlugin`), parser selection via score in `ParserRegistry`, persistence transaction (`transaction.atomic`), Django signal emissions (`document_consumption_finished`), to Tantivy search indexing.
  - **End-to-End Sequence Diagram:** Traced the complete lifecycle, identifying that Celery tasks pass file paths rather than binary payloads, and that persistence spans non-atomic boundaries across PostgreSQL, disk storage, and the Tantivy search index.
  - **Extraction Boundary Matrix:** Evaluated decoupling impact (Low/Medium/High) and effort (PP–XGG), establishing that the parser dispatch in `ConsumerPlugin` is the optimal seam for introducing the Anti-Corruption Layer.
- **Documentation:** Published in the official wiki and the OCR repository documentation (`docs/specs/ocr-extraction/01-research.md`, `02-integrations.md`, `03-boundaries.md`).

---

### 2.2 Activity 2: Proof of Concept (PoC) – Anti-Corruption Layer (Group)

- **Objective:** Formalize the ACL architectural design and implement a working proof of concept to validate contract compatibility and verify that decoupling avoids leaking internal monolith domain models.
- **Architecture & Implementation:**
  - **Formal C4 Level 2 Container Diagram:** Updated and documented in [`Diagrams/C4/C4-Nivel2-OCR-ACL.md`](../../Diagrams/C4/C4-Nivel2-OCR-ACL.md), explicitly representing the Paperless-ngx monolith, worker components, the in-process ACL, the standalone OCR Mock container, and segregated authentication flows.
  - **Standalone Package (`packages/paperless-ocr-acl`):** Implements Paperless-ngx's `ParserProtocol` (`parse()`, `get_text()`, `get_archive_path()`), translating internal method calls into HTTP REST v1 multipart requests with `Idempotency-Key` and `X-Correlation-ID` headers.
  - **Standalone OCR Mock Service (`services/ocr-mock`):** Built with Python standard library HTTP, run in a read-only Docker container with healthcheck (`/health`), deterministic OCR text, and synthetic searchable PDF artifacts.
  - **Monolith Integration:** Clean 13-line adapter in `src/documents/consumer.py` that intercepts only the Tesseract winner when `PAPERLESS_OCR_ACL_ENABLED=true` and `allow_remote=true`, leaving Azure Document Intelligence (`RemoteDocumentParser`) and other parsers completely untouched.
- **Verification & Execution Results:**
  - Automated test runner (`scripts/test-ocr-acl.sh`) executed on Linux with isolated Docker Compose (`docker-compose.ocr-poc-integration.yml`).
  - **13 of 13 tests passed in 8.30s:** 7 ACL unit/routing tests, 5 Mock contract tests, and 1 full end-to-end integration test (`tests/integration/test_ocr_acl_e2e.py`).
  - Validated that an HTTP upload generated Celery task `54b242ff-c1b9-4663-b10c-89e8de97f050`, the ACL forwarded the same correlation ID to the OCR mock, the mock accepted the job, and the resulting text and searchable PDF were persisted into PostgreSQL and indexed for search.
  - Standalone contract demonstration script (`scripts/demo-ocr-contract.py`) tested independently on Windows, validating cross-platform compatibility and identifying minor HTTP error code divergences.
- **Documentation:** Detailed findings, technical decisions (D1–D10), discovered limitations, and risk mitigations (R1–R10) documented in [`Laboratories/Lab3/Lab3-Atv2.md`](../../Laboratories/Lab3/Lab3-Atv2.md).

---

### 2.3 Activity 3: Safe and Incremental Migration Planning, Interfaces & Contracts (Group)

- **Objective:** Formalize the integration interfaces and contracts between the monolith, ACL, and OCR microservice, and elaborate an incremental migration roadmap applying the Strangler Fig pattern.
- **Key Deliverables & Specifications:**
  - **OpenAPI 3.1.0 Contract:** Formalized endpoints for job submission (`POST /v1/ocr-jobs`), asynchronous status polling (`GET /v1/ocr-jobs/{operation_id}`), and binary artifact retrieval with SHA-256 Digest validation (`GET /v1/ocr-jobs/{operation_id}/artifacts/{id}`).
  - **Proposed Candidate Endpoints:** Specified `DELETE /v1/ocr-jobs/{operation_id}` for idempotent emergency cancellation and `POST /v1/shadow-comparisons` for asynchronous validation without persistence.
  - **Error Schema & Taxonomy:** Standardized JSON error response `{ code, message, retryable, request_id, correlation_id }` and HTTP status mapping (202, 400, 401, 409, 413, 415, 422, 500, 504), resolving PoC discrepancies.
  - **Workload Security Boundaries:** Strict isolation ensuring end-user IAM (Django session/token) stays inside the monolith, while the ACL communicates with the microservice using service credentials (Bearer token / mTLS). Zero leak of user data, ORM objects, or internal paths.
  - **6-Phase Migration Roadmap:**
    1. *Baseline Reproducible & Legacy Contract*
    2. *In-Process ACL (LOCAL Mode)*
    3. *Independent Tested Service (PoC Completed)*
    4. *Shadow Mode (Silent Validation)*
    5. *Canary Rollout (10% → 25% → 50% → 100%)*
    6. *Conditional Legacy Decommissioning*
  - **Phase 1 Scope Definition:** Constrained to PDF, PNG, and JPEG documents in `AUTO` OCR mode under 10 MiB where Tesseract was elected, preserving legacy Azure precedence.
  - **Operational Rollback Protocol:** 3-tier emergency procedure: (1) global admission stop via feature flag, (2) in-flight Celery task compare-and-set execution override (`execution_override=LOCAL`), and (3) idempotent cancellation of accepted remote jobs.
- **Documentation:** Published in [`Laboratories/Lab3/Lab3-Atv3.md`](../../Laboratories/Lab3/Lab3-Atv3.md).

---

### 2.4 Sprint Tracking, Backlog Management & Repository Sync

- **Trello Kanban Board:** Maintained the *Paperless - Grupo 2* board, managing Sprint 3 cards across Backlog, A Fazer, Em Revisão, and Concluído.
- **GitLab Repository Integration:**
  - Merged MR !2 (`feat(lab3): integrate external OCR ACL with legacy document processing`) into `develop` in `paperless`.
  - Maintained branch `feature/lab3-ocr-acl-poc` in `ocr` with clean separation of packages, services, and documentation.
  - Synchronized documentation, C4 diagrams, and sprint reports in `paperless.wiki`.

---

## 3. Team Members & Individual Contributions

| Member | Sprint Role | Primary Activities | Status |
| :--- | :--- | :--- | :--- |
| **Allisia França** | Fullstack Developer | Incremental extraction strategy (Strangler Fig & ACL), risk analysis | Complete |
| **André Figueira** | Fullstack Developer | Activity 2 leadership, C4 Level 2 update, contract demo & Windows testing | Complete |
| **Eduardo Nascimento** | Fullstack Developer | Activity 1 reverse engineering, ACL package, mock service, E2E runner | Complete |
| **Marcus Cabral** | Fullstack Developer | Microservices base infrastructure, Docker scaffolding, healthchecks | Complete |
| **Rafael Macedo** | Fullstack / Scrum Master | Scrum facilitation, Activity 3 leadership, MR !2 integration, E2E review | Complete |

### 3.1 Allisia França
- **Role:** Fullstack Developer
- **Sprint Contributions:**
  - Authored the incremental migration planning report (`Tarefa S3: Planejamento de Extração Incremental do Módulo OCR (Strangler Fig & ACL)`), detailing how the transition progresses without downtime.
  - Analyzed technical risk factors: data inconsistency across non-atomic persistence boundaries, network latency overhead, authentication segregation, and failure recovery.
  - Evaluated dependency boundaries between the ingestion pipeline and downstream search indexing.
  - Participated in sprint planning and maintained card tracking on the Trello board.

### 3.2 André Figueira (Andre Gomes)
- **Role:** Fullstack Developer
- **Sprint Contributions:**
  - Led the formalization and documentation of Lab 3 Activity 2 in [`Laboratories/Lab3/Lab3-Atv2.md`](../../Laboratories/Lab3/Lab3-Atv2.md).
  - Designed and authored the formal C4 Level 2 Container Diagram in [`Diagrams/C4/C4-Nivel2-OCR-ACL.md`](../../Diagrams/C4/C4-Nivel2-OCR-ACL.md), documenting container responsibilities, data flows, and authentication boundaries.
  - Developed `scripts/demo-ocr-contract.py`, enabling lightweight demonstration of the OCR contract without Docker dependency.
  - Executed contract test validations in Windows environments, uncovering HTTP error code divergences (400 vs 415) and error payload differences that directly fed into Activity 3's contract refinement.

### 3.3 Eduardo Nascimento
- **Role:** Fullstack Developer
- **Sprint Contributions:**
  - Led the legacy codebase reverse engineering for Activity 1, mapping 16 technical interactions (`I-01` to `I-16`) and defining the decoupling boundary matrix.
  - Implemented the standalone `packages/paperless-ocr-acl` package adhering to `ParserProtocol`.
  - Built the standalone `services/ocr-mock` microservice with Docker containerization and OpenAPI specification.
  - Authored the automated integration test suite (`scripts/test-ocr-acl.sh`), executing 13 pytest cases in an isolated Docker Compose environment with full pass verification.
  - Documented Software Design Documents (SDD), research notes, and architectural decision records (ADR-001) in the OCR repository.

### 3.4 Marcus Cabral
- **Role:** Fullstack Developer
- **Sprint Contributions:**
  - Established the foundational scaffolding and directory structure for the standalone microservices (`ocr` and `search`), ensuring clean isolation from the Paperless monólito.
  - Configured base Dockerfiles, `.dockerignore`, `.env.example`, and container startup scripts.
  - Implemented initial healthcheck routes (`/health`) and validated agnostic runtime compatibility prior to final architecture decisions.
  - Reviewed C4 container boundaries and ensured alignment between service templates and project compliance requirements.

### 3.5 Rafael Macedo
- **Role:** Fullstack / Scrum Master
- **Sprint Contributions:**
  - Facilitated agile operations for Sprint 3, leading coordination meetings, tracking deliverables against canvas deadlines, and managing card movements on Trello.
  - Led and authored the formalization of Lab 3 Activity 3 in [`Laboratories/Lab3/Lab3-Atv3.md`](../../Laboratories/Lab3/Lab3-Atv3.md), specifying OpenAPI 3.1.0 endpoints, data formats, error taxonomy, and the 6-phase migration roadmap.
  - Integrated the external OCR ACL into the Paperless-ngx monólito, reviewing and merging Merge Request !2 (`feat(lab3): integrate external OCR ACL with legacy document processing`) into the `develop` branch.
  - Validated the end-to-end integration test harness (`tests/integration/test_ocr_acl_e2e.py`) and verified Docker Compose isolation.
  - Coordinated team package consolidation and synchronized wiki references.

---

## 4. Next Steps for Week 4

1. **Shadow Mode Implementation (Phase 4):** Develop the asynchronous comparator to run the external OCR service concurrently with local Tesseract processing, evaluating text accuracy on real documents without altering persistent state.
2. **OCR Mock & Service Contract Alignment:** Refactor the OCR mock to strictly return HTTP 415 for unsupported media types, HTTP 413 for oversized payloads, and simulate intermediate processing delays (`queued` and `running` states).
3. **Artifact Streaming Optimization:** Implement chunked streaming for uploads and artifact downloads to eliminate in-memory buffering for documents larger than 10 MiB.
4. **Search Module Decoupling Inception:** Begin architectural boundary analysis and C4 Level 2 modeling for extracting Tantivy search indexing into an independent microservice.
