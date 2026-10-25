# Scrum - Week 4 Sprint Report

## 1. Overview & Objectives

During Week 4 (Oct 19 – Oct 25, 2026), the team advanced to the next crucial phase of the Capstone modernization roadmap: evaluating the legacy Paperless-ngx system under the Twelve-Factor App methodology and upgrading the C4 architecture model from high-level containers to deep component-level specifications (C3) for Phase 1 (OCR Extraction).

The primary sprint goals achieved were:
1. **12-Factor App Legacy Diagnosis (Activity 1 - Part 1):** Evaluated both the OCR ingestion pipeline and the Tantivy Search module across all 12 dimensions of the Twelve-Factor App methodology, identifying architectural constraints, resource contention, and concrete modernization opportunities.
2. **Adoption Planning, Factor Prioritization & Modernization Roadmap (Activity 1 - Part 2):** Developed prioritized adoption matrices for OCR and Search, establishing four strategic execution phases (Initiation, Extraction, Deployment/Observability, Continuous Evolution) and formalizing core architectural decisions (Strangler Fig, ACL, hybrid sync/async communication, and strict data isolation).
3. **Evolution of System Context (C1) and Container (C2) Architecture (Activity 2 - Task 1):** Updated the formal C4 Level 1 (Context) and Level 2 (Container) diagrams, incorporating external object storage (S3/MinIO), pluggable cloud OCR, independent microservices for OCR (port 8080) and Search (port 8081), segregated Valkey broker queues (`ocr_jobs`, `search_index_events`, `default_tasks`), and formal security/trust boundaries.
4. **High-Level C3 Component Design for Core Containers (Activity 2 - Task 2):** Designed exhaustive C4 Level 3 Component and Class diagrams for all containers carrying code and schema decisions in Phase 1: Ingestion Worker, Anti-Corruption Layer package, Standalone OCR Service, and Web/API backend. Mapped 14 consolidated architectural design patterns and documented the corresponding codebase folder structures across the `paperless` and `ocr` repositories.
5. **Agile Sprint Tracking & Knowledge Base Synchronization:** Managed sprint tasks, aligned technical dependencies, and synchronized all architectural diagrams, analytical tables, and reports within the project GitLab Wiki.

---

## 2. Completed Activities & Deliverables

### 2.1 Activity 1: Applying the 12-Factor App Model to Modernize Paperless-ngx (Group)

- **Objective:** Evaluate the legacy Paperless-ngx system (specifically the OCR ingestion pipeline and Tantivy Search engine) using the Twelve-Factor App methodology, identifying current operational limitations and defining an actionable, prioritized roadmap for microservices decomposition.
- **Key Deliverables & Analysis:**
  - **12-Factor Legacy System Diagnosis (Part 1):**
    - *OCR Processing:* Identified critical limitations including tight codebase coupling within the monolithic Django repository (Factor 1), heavy native binary dependencies (Tesseract, OCRmyPDF, Ghostscript, ImageMagick) inflating the Docker image (Factor 2), configuration precedence ambiguities between files and database (Factor 3), execution tightly coupled to local shared filesystem paths in Celery workers (Factor 6), absence of dedicated network port binding (Factor 7), severe CPU/memory contention between OCR and general web/ingestion tasks (Factor 8), and risk of inconsistent state during ungraceful worker termination (Factor 9).
    - *Tantivy Search Engine:* Identified monolithic codebase coupling (Factor 1), compiled native Rust bindings in the main image (Factor 2), implicit coupling between OCR language and search index language causing accidental rebuilds (Factor 3), index persisted directly on local host volume requiring file locks (Factor 4), non-stateless web processes reading disk directly (Factor 6), and severe file locking contention (`WriteBatch` lock contention) during concurrent index writes under high ingestion volume (Factor 8).
  - **Adoption Planning & Factor Prioritization (Part 2):**
    - *OCR Module Prioritization:* Designated Config (Factor 3), Stateless Processes (Factor 6), Concurrency via dedicated worker pools (Factor 8), Port Binding via REST API on port 8080 (Factor 7), and Codebase isolation with an in-process ACL (Factor 1) as **High Priority**. Assigned Medium Priority to Docker image isolation (Factor 2), Graceful Disposability with idempotency (Factor 9), Structured JSON logging with correlation IDs (Factor 11), independent CI/CD build/release/run pipelines (Factor 5), and Dev/Prod parity (Factor 10). Low Priority assigned to Admin one-off tasks (Factor 12) and pluggable cloud backing services (Factor 4).
    - *Search Module Prioritization:* Designated Config decoupling (Factor 3) and Concurrency separation (Factor 8) via an asynchronous Single-Writer index event queue as **High Priority** to immediately eradicate file-lock bottlenecks. Prioritized stateless web query clients (Factor 6), independent Port Binding on port 8081 (Factor 7), and Codebase boundary definition (Factor 1) as High/Medium.
  - **Strategic Architecture Recommendations & Roadmap:**
    - Structured a 4-phase incremental modernization roadmap:
      1. *Phase 1 (Initiation & Foundations):* Configuration externalization (`.env`), broker queue partitioning, and Single-Writer index pipeline isolation.
      2. *Phase 2 (Development & Extraction):* Standalone OCR and Search microservices with stable REST contracts and ACL adapters.
      3. *Phase 3 (Deployment & Observability):* Dedicated CI/CD pipelines, structured JSON logging, distributed tracing (`correlation_id`), and active `/health` endpoints.
      4. *Phase 4 (Continuous Evolution):* Pluggable cloud backing services and isolated one-off admin tasks.
    - Formalized architectural decisions: Strangler Fig & ACL, hybrid communication model (asynchronous queues for heavy ingestion and indexing vs. synchronous HTTP for user queries and health checks), strict database isolation (Database-per-Service / Bounded Context), and graceful disposability with idempotency keys.
- **Documentation:** Published in [`Laboratories/Lab4/Lab4-Atv1.md`](../../Laboratories/Lab4/Lab4-Atv1.md).

---

### 2.2 Activity 2: High-Level Architecture of Core Containers (C3) in Modernized System (Group)

- **Objective:** Update system context (C1) and container (C2) models to reflect 12-Factor architectural enhancements, and produce high-level C3 component and class specifications for all containers where code or schema decisions reside during Phase 1 (OCR Extraction).
- **Key Deliverables & Analysis:**
  - **Task 1: System Context (C1) and Container (C2) Evolution:**
    - *C1 Context Diagram:* Formally updated in [`Diagrams/C4/C4-Nivel1-Contexto.md`](../../Diagrams/C4/C4-Nivel1-Contexto.md). Encapsulates the modernized Paperless-ngx platform interacting with human users (SPA / REST), automated entrypoints (scanners via SMB/webhooks, mail servers via IMAPS), S3-compatible Object Storage (MinIO / AWS S3) replacing local host disk coupling, and optional Cloud OCR providers (Azure Vision / AWS Textract) treated as pluggable backing services.
    - *C2 Container Diagram:* Formally updated in [`Diagrams/C4/C4-Nivel2-Modernizado.md`](../../Diagrams/C4/C4-Nivel2-Modernizado.md). Depicts the modular monolith (Web/API container and Celery Ingestion Worker container hosting the `ConsumerPlugin`, `paperless-ocr-acl`, `Search Adapter`, and legacy Tesseract fallback), standalone OCR Microservice (FastAPI + Tesseract/OCRmyPDF, port 8080), standalone Search Microservice (Python/Rust + Tantivy, port 8081), segregated message broker channels (`ocr_jobs`, `search_index_events`, `default_tasks`), PostgreSQL, and Object Storage.
    - *Flow and Security Boundaries:* Mapped complete data flows, trust boundaries, and credential segregation (end-user IAM remains isolated inside Django; microservices communicate via internal network Bearer tokens with zero leakage of user credentials or database schemas). Documented a comprehensive comparative matrix evaluating changes from Lab 1/3 to Lab 4.
  - **Task 2: High-Level C3 Component Specifications for Phase 1 (OCR):**
    - *Scope Definition:* Included Ingestion Worker (Backend), Anti-Corruption Layer, Standalone OCR Service, and Web/API (Backend). Formally justified the exclusion of the SPA Frontend (the team does not version `src-ui`; it is pre-compiled in the base image) and unmanaged backing services.
    - *Ingestion Worker Component Diagram:* Visualized the Celery `consume_file` pipeline (`ConsumeTaskPlugin` chain: Preflight, AsnCheck, Collate, Barcode, WorkflowTrigger, ConsumerPlugin), `ParserRegistry` (Registry + Strategy pattern), `ParserProtocol` structural interface, Feature Toggle routing (`route_to_acl_if_eligible`), Unit of Work persistence (`ConsumerPlugin._store`), and Observer signals (`document_consumption_finished`) triggering Tantivy index updates.
    - *Anti-Corruption Layer Class Diagram:* Modeled `ACLDocumentParser` implementing `ParserProtocol`, `OCRACLConfig` (12-Factor environment variable loader), `OCRACLParseError` (classified error taxonomy extending `ParseError` without silent fallbacks), HTTP client communication, pre-flight input validation, and artifact integrity verification (SHA-256 digest, byte count, `%PDF-` magic header).
    - *OCR Service Component Diagram:* Detailed the container architecture using Python standard library `ThreadingHTTPServer`, REST routing (`/health`, `/openapi.json`, `/v1/ocr-jobs`), HMAC-based Bearer token authorization, input validation, fingerprint-based idempotency store, in-memory `JobStore` with TTL, pluggable Strategy engine, artifact reference retrieval with `Digest` headers, and hardened container parameters (read-only filesystem, non-root user UID 10001, dropped capabilities, internal network).
    - *Web / API Component Diagram:* Mapped layered DRF architecture (Views, Serializers, Models), object-level RBAC (`django-guardian` / `PaperlessObjectPermissions`), asynchronous command publishing via Celery, and separated read model for Tantivy search queries.
    - *Consolidated Design Patterns Matrix:* Cataloged 14 applied architectural patterns across the 4 core containers (Pipeline/Chain, Registry + Strategy, Protocol/Adapter, ACL, Feature Toggle, 12-Factor Config, Async Job + Artifact by Reference, Idempotency by `task_id`, Classified Errors without silent fallback, Unit of Work, Observer, Object-level RBAC, Separated Read Model, and Minimal Hardened Container).
    - *Codebase Folder Structures:* Documented clean directory layouts across `paperless` (monolith adapter, compose, e2e test) and `ocr` (`packages/paperless-ocr-acl`, `services/ocr-mock`, `services/_template`, scripts, and architecture specs).
- **Documentation:** Published in [`Laboratories/Lab4/Lab4-Atv2.md`](../../Laboratories/Lab4/Lab4-Atv2.md) and [`Diagrams/C4/C4-Nivel3-Fase1-OCR.md`](../../Diagrams/C4/C4-Nivel3-Fase1-OCR.md).

---

## 3. Team Members & Individual Contributions

| Member | Sprint Role | Primary Activities | Status |
| :--- | :--- | :--- | :--- |
| **Allisia França** | Fullstack Developer | Activity 1 Part 1 leadership (12FA OCR & Search diagnosis), sprint alignment | Complete |
| **André Figueira** | Fullstack Developer | Activity 2 Task 2 leadership (C3 Level 3 Phase 1 OCR diagrams & patterns matrix) | Complete |
| **Eduardo Nascimento** | Fullstack Developer | Activity 1 Part 2 leadership (12FA adoption plans, prioritization & roadmap) | Complete |
| **Marcus Cabral** | Fullstack Developer | OCR repository maintenance, structural organization & issue resolution | Complete |
| **Rafael Macedo** | Fullstack / Scrum Master | Scrum facilitation, Activity 2 Task 1 leadership (12FA applicability, C1 & C2 updates) | Complete |

### 3.1 Allisia França
- **Role:** Fullstack Developer
- **Sprint Contributions:**
  - Led the execution and formalization of **Activity 1 Part 1** in [`Laboratories/Lab4/Lab4-Atv1.md`](../../Laboratories/Lab4/Lab4-Atv1.md).
  - Authored the comprehensive **12-Factor App Diagnosis for the OCR Module**, evaluating the current monolithic implementation, identifying operational limitations (bloated Docker image, heavy native binaries, lack of port binding, in-process Celery task execution, resource contention on CPU/memory, shared temporary directories), and outlining opportunities for microservice extraction.
  - Authored the **12-Factor App Diagnosis for the Search Module**, analyzing the embedded Tantivy engine, disk-based index storage, file-locking contention during writes, and lack of standalone observability.
  - Participated in sprint planning and agile coordination meetings.

### 3.2 André Figueira
- **Role:** Fullstack Developer
- **Sprint Contributions:**
  - Led the execution and formalization of **Activity 2 Task 2** in [`Diagrams/C4/C4-Nivel3-Fase1-OCR.md`](../../Diagrams/C4/C4-Nivel3-Fase1-OCR.md) and contributed Section 2 to [`Laboratories/Lab4/Lab4-Atv2.md`](../../Laboratories/Lab4/Lab4-Atv2.md).
  - Authored detailed C4 Level 3 Component and Class diagrams for the Phase 1 OCR extraction scope:
    - Ingestion Worker component diagram (plugin pipeline, `ParserRegistry`, structural typing via `ParserProtocol`, feature toggle routing, and Unit of Work persistence).
    - Anti-Corruption Layer class diagram (`ACLDocumentParser`, `OCRACLConfig`, classified error taxonomy `OCRACLParseError`, and HTTP client).
    - Standalone OCR Service component diagram (standard library HTTP server, Bearer authorization, input validation, fingerprint idempotency, in-memory JobStore with TTL, Strategy engine, and hardened container design).
    - Web / API component diagram (layered DRF views, serializers, models, object-level RBAC via `django-guardian`, and separate search read model).
  - Synthesized the **Consolidated Architectural Patterns Matrix**, mapping 14 patterns across the 4 core containers, and documented the relevant directory structures for `paperless` and `ocr`.

### 3.3 Eduardo Nascimento
- **Role:** Fullstack Developer
- **Sprint Contributions:**
  - Led the execution and formalization of **Activity 1 Part 2** in [`Laboratories/Lab4/Lab4-Atv1.md`](../../Laboratories/Lab4/Lab4-Atv1.md).
  - Formulated the **OCR Adoption and Factor Prioritization Plan** for Phase 1, categorizing actions by adoption phase (Initiation, Development, Deployment, Future), concrete interventions, technical justifications, and priorities (High, Medium, Low).
  - Formulated the **Search Adoption and Factor Prioritization Plan**, defining the strategy to decouple Tantivy through Single-Writer event queues and Multi-Reader HTTP queries to eliminate file locking.
  - Designed the strategic modernization architecture diagram and established the **4-Phase Incremental Modernization Roadmap** (Initiation, Extraction, Deployment/Observability, Continuous Evolution).
  - Formulated key architectural decisions: Strangler Fig & ACL, hybrid communication models, strict database isolation (Database-per-Service / Bounded Context), and disposability/idempotency.

### 3.4 Marcus Cabral
- **Role:** Fullstack Developer
- **Sprint Contributions:**
  - Led structural organization, maintenance, and issue resolution within the standalone `ocr` repository.
  - Resolved configuration, Docker build, and environment discrepancies across service templates, container definitions, and execution scripts.
  - Optimized build contexts and file exclusions (`.dockerignore`) to ensure clean container builds and reproducible development environments.
  - Standardized repository directory layouts across `services/`, `packages/`, `docker/`, and testing harnesses to support the upcoming Phase 2 real OCR engine extraction.

### 3.5 Rafael Macedo
- **Role:** Fullstack / Scrum Master
- **Sprint Contributions:**
  - Facilitated agile sprint operations for Week 4, leading coordination meetings, aligning task deliverables against Canvas requirements, and managing group progress.
  - Led the execution and formalization of **Activity 2 Task 1** in [`Laboratories/Lab4/Lab4-Atv2.md`](../../Laboratories/Lab4/Lab4-Atv2.md).
  - Conducted the 12-Factor applicability and motivation analysis, articulating the architectural drivers for upgrading the C1 and C2 diagrams.
  - Designed and documented the updated **C4 Level 1 System Context Diagram** in [`Diagrams/C4/C4-Nivel1-Contexto.md`](../../Diagrams/C4/C4-Nivel1-Contexto.md), incorporating S3-compatible object storage and pluggable cloud OCR backing services.
  - Designed and documented the updated **C4 Level 2 Container Diagram** in [`Diagrams/C4/C4-Nivel2-Modernizado.md`](../../Diagrams/C4/C4-Nivel2-Modernizado.md), detailing the standalone OCR and Search microservices, segregated broker queues, and worker adapters.
  - Formulated data flows, authentication flows, security trust boundaries, and the consolidated comparative matrix (Lab 1/3 vs. Lab 4).

---

## 4. Next Steps for Week 5

1. **OCR Real Engine Integration (Phase 2):** Transition the standalone OCR microservice from the deterministic mock to actual OCR processing using OCRmyPDF and Tesseract, preserving the existing OpenAPI 3.1.0 contract and isolated container environment.
2. **Shadow Comparison Pipeline:** Develop the asynchronous comparator to run external OCR processing in parallel with local legacy Tesseract, comparing output accuracy and text extraction quality without altering persistent application state.
3. **Search Service Extraction Prototyping:** Implement the initial standalone Search Service scaffolding based on the `services/_template` structure, establishing independent port binding (port 8081) and health check endpoints.
4. **Object Storage Integration:** Prototype S3/MinIO abstraction for document binary storage, decoupling media persistence from container host filesystems.
