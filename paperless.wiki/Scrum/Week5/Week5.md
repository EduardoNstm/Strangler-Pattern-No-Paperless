# Scrum - Week 5 Sprint Report

## 1. Overview & Objectives

During Week 5 (Oct 26 – Nov 01, 2026), the team operated on two coordinated fronts:

1. **Laboratory 5 — Legacy Integration & Modern Communication Patterns (Led by Eduardo Nascimento and Rafael Macedo):** Analyzed and documented the coexistence of **Orchestration** and **Choreography** across the legacy Paperless-ngx monolith and the modernized microservices architecture, producing formal service interaction and sequence diagrams for document uploads in both `As-Is` and `To-Be` contexts.
2. **Phase 2 Real OCR Engine Evolution & Capstone Mid Term Preparation (Led by Marcus Cabral, André Figueira, and Allisia França):** Advanced the decoupled `ocr` repository from a deterministic mock to a **pluggable real OCR engine (`OCRmyPDF` + `Tesseract`)**, hardened the **OpenAPI 3.1.0 error contract** and **ACL retry/backoff resilience**, validated end-to-end integration flows between the frontend/monolith and containerized OCR microservice, and structured the cumulative technical deliverables and architectural reflection for the **Capstone Mid Term**.

The primary sprint goals achieved were:

1. **Orchestration vs. Choreography Architectural Analysis (Lab 5 - Activity 1):** Mapped every integration boundary in Paperless-ngx (`ConsumerPlugin`, `ParserRegistry`, `paperless-ocr-acl`, `PostDocumentView`, Django Signals, `search_index_events`, and Web Search queries), justifying the architectural drivers behind each coordination pattern.
2. **Legacy (`As-Is`) and Modernized (`To-Be`) Upload Interaction & Sequence Diagrams (Lab 5 - Activity 1):** Created Saga-inspired service interaction diagrams and full UML Sequence Diagrams illustrating all actors, queues, backing services, and legacy/modern components involved when a user uploads a document, publishing them in both [`Laboratories/Lab5/Lab5-Atv1.md`](../../Laboratories/Lab5/Lab5-Atv1.md) and [`Diagrams/Flows/Fluxo-Upload-Legado-vs-Moderno.md`](../../Diagrams/Flows/Fluxo-Upload-Legado-vs-Moderno.md).
3. **Real OCR Engine Implementation & Pluggable Strategy (Phase 2 OCR):** Implemented real optical character recognition using `OCRmyPDF`, `Tesseract`, `Ghostscript`, and `pdftotext` inside the containerized OCR microservice (`services/ocr-mock/engine.py`), supporting build-time engine selection (`OCR_ENGINE=mock|tesseract`), background asynchronous job execution (`202 Accepted`), and RGBA alpha-channel flattening via Pillow (`PIL`).
4. **OpenAPI 3.1.0 Error Taxonomy & ACL Resilience:** Standardized the `Error` schema (`code`, `message`, `retryable`, `request_id`, `correlation_id`) across all 8 error status codes (`400`, `401`, `404`, `409`, `413`, `415`, `500`, `503`, `504`) in `openapi.json`, separated request vs. operation timeouts in `paperless-ocr-acl`, and implemented exponential backoff polling (`100ms` to `2s`, honoring `Retry-After`) and automatic transient-failure retries with `Idempotency-Key` preservation.
5. **Capstone Mid Term Cumulative Integration & Reflection:** Validated contract and E2E scripts (`scripts/testar-ocr.sh`, `scripts/ocr-arquivo.sh`, `scripts/test-ocr-acl.sh`), consolidated the cumulative Weeks 01–05 architecture artifacts (Docker Compose monolith deploy, ACL PoC, C1–C3 C4 diagrams, OpenAPI 3.1.0 specs, sequence diagrams, and frontend-to-microservice integration), and formulated the group reflection comparing REST, Event-Driven, and Hybrid communication patterns for OCR and Search.

---

## 2. Completed Activities & Deliverables

### 2.1 Activity 1: Legacy Integration – Modern & Communication Patterns (Lab 5 — Eduardo & Rafael)

- **Objective:** Identify and justify the use of orchestration and choreography across the Capstone project, analyze the document upload lifecycle in both legacy (`As-Is`) and modernized (`To-Be`) architectures, and visually represent service interactions and sequence flows in the official project documentation.
- **Key Deliverables & Analysis:**
  - **Architectural Coordination Diagnosis:**
    - Evaluated the four core architectural questions against the Paperless-ngx codebase:
      1. _Is there a single service controlling everything?_ At the document ingestion level, `ConsumerPlugin` (`src/documents/consumer.py:80-220`) acts as a sequential process manager (_Saga Orchestrator_) governing preflight checks, sandbox allocation, parser dispatch via `ParserRegistry`, ACID database persistence (`transaction.atomic`), file archival, and post-consumption signal emission. Globally, however, no universal controller exists across web nodes, Celery workers, and extracted microservices.
      2. _Do services call each other directly?_ Point-to-point calls occur where immediate responses or transactional dependencies exist (`paperless-ocr-acl` → OCR Service via HTTP REST v1; `Web/API` → Search Service on port `8081`). Conversely, upload entrypoints (`PostDocumentView`, folder consumer, IMAP mail importer) never call workers directly.
      3. _Are there events or queues?_ Infrastructure-level Valkey/Redis queues (`default_tasks`, `ocr_jobs`, `search_index_events`) decouple heavy workloads, while in-process Django Signals (`document_consumption_finished`) trigger reactive handlers.
      4. _Who decides the flow?_ Hierarchically shared between `ConsumerPlugin` (document state machine and rollback), `ParserRegistry` (MIME/score routing and `PAPERLESS_OCR_ACL_ENABLED` toggle), and the Celery/Valkey broker (worker distribution).
  - **Canonical Comparative Matrix (Orchestration vs. Choreography):**
    - Documented why `ConsumerPlugin`, `paperless-ocr-acl`, and interactive Web Search queries require **Orchestration** (transactional integrity, deterministic error handling/fallback, and synchronous RBAC-filtered responses), whereas Upload Entrypoints and Search Indexing (`search_index_events`) require **Choreography** (non-blocking HTTP reception and _Single-Writer_ index updates without file-lock contention).
  - **Legacy (`As-Is`) and Modernized (`To-Be`) Interaction & Sequence Diagrams:**
    - Produced Saga-inspired service interaction diagrams and complete UML Sequence Diagrams (`sequenceDiagram`) covering every actor, queue, database, object storage, and service boundary.
    - Included a structured Scrum simulation guide covering _Sprint Review_ (live demo script), _Sprint Retrospective_, and _Sprint Refinement_.
- **Documentation:** Published in [`Laboratories/Lab5/Lab5-Atv1.md`](../../Laboratories/Lab5/Lab5-Atv1.md) and [`Diagrams/Flows/Fluxo-Upload-Legado-vs-Moderno.md`](../../Diagrams/Flows/Fluxo-Upload-Legado-vs-Moderno.md).

---

### 2.2 Phase 2 Real OCR Engine, OpenAPI Error Contract & ACL Resilience (Project & OCR — Marcus)

- **Objective:** Advance the standalone OCR microservice to Phase 2 by integrating real optical character recognition (`OCRmyPDF` + `Tesseract`), resolving contract/resilience issues (`#1`, `#2`, `#4`, `#5`, and partial `#3`), and proving that the OpenAPI 3.1.0 contract remains invariant across engine implementations.
- **Key Deliverables & Implementation (`ocr` Repository):**
  - **Pluggable Real OCR Engine (`services/ocr-mock/engine.py` & `Dockerfile`):**
    - Implemented two interchangeable engines behind a unified interface selected at build time (`OCR_ENGINE=mock|tesseract`):
      - `mock`: deterministic text extraction without native binaries (`177 MB` image).
      - `tesseract`: real OCR processing via `OCRmyPDF`, `Tesseract`, `Ghostscript`, and `pdftotext` (`584 MB` image), operating completely offline (`--network none`) without external paid APIs.
    - Refactored `POST /v1/ocr-jobs` to execute OCR asynchronously in background worker threads so the endpoint returns `202 Accepted` (`status: "running"`) immediately and transitions to `completed` or `failed` with per-job PDF and text artifacts.
    - Implemented automatic RGBA alpha-channel flattening over a white background using `Pillow==11.1.0` so PNG screenshots with transparency are processed cleanly instead of failing with `OCRmyPDF` exit code 2 (`input_invalid`).
  - **OpenAPI 3.1.0 Error Contract Standardization (Issue `#1`):**
    - Formalized the `Error` schema (`code`, `message`, `retryable`, `request_id`, `correlation_id`) across all 8 error responses in `services/ocr-mock/openapi.json`, including `415 Unsupported Media Type`, `500 INTERNAL`, `503 ENGINE_UNAVAILABLE` (retryable), and `504 DEADLINE_EXCEEDED` (retryable).
    - Updated `paperless-ocr-acl` to parse structured error codes directly from the JSON response body.
  - **ACL Retry Policy, Exponential Backoff & Timeout Separation (Issues `#2`, `#4`, `#5`):**
    - Separated total operation deadline (`PAPERLESS_OCR_ACL_TIMEOUT_SECONDS`) from individual HTTP request timeout (`PAPERLESS_OCR_ACL_REQUEST_TIMEOUT_SECONDS`).
    - Implemented automatic retries for transient network errors and `502`/`503`/`504` statuses (`PAPERLESS_OCR_ACL_MAX_RETRIES`), reopening the file stream on each attempt while preserving the same `Idempotency-Key` so duplicate jobs are never created.
    - Replaced fixed `100ms` polling with exponential backoff (`100ms` doubling up to `2s`, honoring `Retry-After`), cutting polling overhead on a 30-second job from \~300 requests down to \~18.
    - Added `.gitattributes` enforcing LF line endings on shell scripts (`scripts/*.sh`) across Windows and Linux environments.

---

### 2.3 Capstone Mid Term Verification: Dual-Engine Harness, E2E Flows & Sequence Validation (Project & OCR — André)

- **Objective:** Validate the OCR microservice contract and end-to-end integration across both `mock` and `tesseract` engines, align sequence diagrams with the OpenAPI 3.1.0 specification, and prepare the technical demonstration artifacts required for the **Capstone Mid Term**.
- **Key Deliverables & Validation:**
  - **Dual-Engine Contract & Document Testing Suite (`scripts/testar-ocr.sh` & `scripts/ocr-arquivo.py`):**
    - Validated the expanded 8-test contract suite (`services/ocr-mock/tests/test_server.py`) against both the `mock` and `tesseract` container images, confirming contract invariance and verifying that synthetic rasterized PDFs and RGBA PNGs are accurately read by the real OCR engine (achieving 98.6% word accuracy on scanned test fixtures).
    - Verified CLI document testing workflows (`scripts/ocr-arquivo.sh` with `--escanear` rasterization mode) to demonstrate real PDF/PNG/JPG ingestion, searchable PDF generation, and `SHA-256 Digest` validation during the Mid Term presentation.
  - **Sequence Diagrams & Frontend/Monolith Integration Alignment:**
    - Reviewed and aligned the end-to-end communication sequence diagrams (Frontend SPA → Django Web/API → Celery Worker → `paperless-ocr-acl` → Standalone OCR Container → PostgreSQL & Tantivy Search) to fulfill Mid Term Rubric Criteria 3, 4, and 5 (_Design Arquitetural_, _Comunicação e Contratos_, and _Integração_).

---

### 2.4 Cumulative Architectural Synthesis & Communication Pattern Reflection (Project & Mid Term — Allisia)

- **Objective:** Consolidate the architectural progression from Weeks 01 to 05 (Monolith analysis, 12-Factor App diagnosis, Strangler Fig & ACL, C4 models) and formulate the group's critical reflection on communication patterns (REST vs. Events vs. Hybrid) for the **Capstone Mid Term**.
- **Key Deliverables & Analysis:**
  - **Mid Term Architectural Synthesis (Weeks 01–05):**
    - Structured the analytical narrative connecting the Week 1–2 legacy monolith deployment and bottlenecks, Week 3 ACL PoC and 16 ingestion interaction points, Week 4 12-Factor App prioritization and C1–C3 diagrams, and Week 5 orchestration/choreography integration.
  - **Group Reflection — REST vs. Asynchronous Events vs. Hybrid Model:**
    - Formulated the comparative trade-off justification demonstrating why a **Hybrid Architecture** is optimal for Paperless-ngx:
      - _OCR Module:_ Uses **Choreography at the upload boundary** (Celery queue decoupling the web server) combined with **Asynchronous REST Orchestration inside the ACL** (`POST /v1/ocr-jobs` returning `202 Accepted`, exponential backoff polling, `Idempotency-Key`, and `SHA-256 Digest` verification) so `ConsumerPlugin` preserves ACID transactional guarantees in PostgreSQL.
      - _Search Module:_ Uses **Event-Driven Choreography for writes** (`search_index_events` queue consumed by a _Single-Writer_ Tantivy indexer to eliminate file-lock contention) combined with **Synchronous REST Orchestration for reads** (`GET` on port `8081` as _Multi-Reader_ with RBAC permission filtering in the monolith).

---

## 3. Team Members & Individual Contributions

| Member | Sprint Role | Primary Focus Area | Primary Activities | Status |
|--------|-------------|--------------------|--------------------|--------|
| **Allisia França** | Fullstack Developer | General Project / Mid Term & OCR | Cumulative Weeks 01–05 architectural synthesis, REST vs. Events vs. Hybrid reflection, Mid Term script & rubric alignment | Complete |
| **André Figueira** | Fullstack Developer | General Project / Mid Term & OCR | Dual-engine contract & E2E verification (`mock` & `tesseract`), OpenAPI & sequence diagram alignment for Mid Term demo | Complete |
| **Eduardo Nascimento** | Fullstack Developer | **Laboratory 5 Lead** | Lab 5 Activity 1 core analysis (4 guiding questions, orchestration vs. choreography mapping, legacy/modern interaction diagrams) | Complete |
| **Marcus Cabral** | Fullstack Developer | General Project / Phase 2 OCR & Mid Term | Real OCR engine (`OCRmyPDF` + `Tesseract`), RGBA alpha channel fix, OpenAPI 3.1 error schema, ACL retry & exponential backoff | Complete |
| **Rafael Macedo** | Fullstack / Scrum Master | **Laboratory 5 Lead** & Scrum Master | Lab 5 modernized sequence diagram, official flow docs (`Diagrams/Flows/`), Scrum simulation guide, Sprint 5 Trello & Wiki management | Complete |

### 3.1 Allisia França

- **Role:** Fullstack Developer (General Project & Capstone Mid Term)
- **Sprint Contributions:**
  - Consolidated the cumulative architectural review across Weeks 01–05 to prepare the group's **Capstone Mid Term** presentation (covering monolith deployment analysis, 12-Factor App applicability, Strangler Fig & ACL protection, and C4 architectural progression).
  - Formulated the technical justification for the **Capstone Mid Term Reflection (Item 5)** and Lab 5 Section 10, evaluating synchronous REST, asynchronous event messaging (Valkey/Redis/RabbitMQ), and hybrid communication patterns for the OCR and Search microservices.
  - Verified alignment between all Mid Term evaluation criteria (Deploy & Analysis, PoC ACL, Architectural Design, Communication & Contracts, Integration, and Reflection) and the repository/Wiki artifacts.

### 3.2 André Figueira

- **Role:** Fullstack Developer (General Project, OCR Validation & Capstone Mid Term)
- **Sprint Contributions:**
  - Validated the standalone OCR microservice contract test suite (expanded from 5 to 8 contract cases) and dual-engine execution scripts (`scripts/testar-ocr.sh`, `scripts/ocr-arquivo.sh`) across containerized environments.
  - Verified end-to-end integration flows between the Paperless-ngx frontend/backend, the `paperless-ocr-acl` package, and the containerized OCR service to ensure a reproducible live demonstration for the **Capstone Mid Term**.
  - Reviewed and cross-checked the OpenAPI 3.1.0 specification (`services/ocr-mock/openapi.json`) and sequence diagrams to ensure full consistency between documented contracts and runtime HTTP responses.

### 3.3 Eduardo Nascimento

- **Role:** Fullstack Developer (**Laboratory 5 Co-Lead**)
- **Sprint Contributions:**
  - Led the investigation and authoring of **Laboratory 5 — Activity 1** in [`Laboratories/Lab5/Lab5-Atv1.md`](../../Laboratories/Lab5/Lab5-Atv1.md).
  - Analyzed the four foundational coordination questions in Paperless-ngx, tracing exact source-code locations across `ConsumerPlugin` (`src/documents/consumer.py`), `ParserRegistry` (`src/paperless/parsers/registry.py`), `PostDocumentView` (`src/documents/views.py`), and Django Signals (`src/documents/signals/handlers.py`).
  - Constructed the canonical comparative table mapping system components to Orchestration vs. Choreography patterns and authored the Legacy (`As-Is`) sequence diagram and Modernized (`To-Be`) architectural interaction diagram.
  - Formulated the critical comparison evaluating coupling, horizontal scalability, and flow clarity between the legacy and modernized systems.

### 3.4 Marcus Cabral

- **Role:** Fullstack Developer (Phase 2 OCR Engine Lead & Capstone Mid Term)
- **Sprint Contributions:**
  - Implemented the **Phase 2 Real OCR Engine** (`services/ocr-mock/engine.py` and multi-stage `Dockerfile`) on branch `feature/motor-ocr-real`, integrating `OCRmyPDF`, `Tesseract`, `Ghostscript`, and `pdftotext` behind a pluggable interface (`OCR_ENGINE=mock|tesseract`) while keeping the OpenAPI 3.1.0 HTTP contract untouched.
  - Fixed RGBA PNG screenshot ingestion by flattening alpha transparency onto a white background via `Pillow` before invoking `OCRmyPDF`, adding dedicated regression tests.
  - Standardized the OpenAPI 3.1.0 `Error` response schema (`code`, `message`, `retryable`, `request_id`, `correlation_id`) across all 8 error status codes (resolving Issue `#1`) and removed dead host port bindings on internal Docker networks (resolving Issue `#2`).
  - Hardened `paperless-ocr-acl` with separated request vs. operation timeouts (Issue `#5`), exponential backoff polling (`100ms` → `2s` with `Retry-After`), and transient-error retries preserving `Idempotency-Key` (Issue `#4`).
  - Created `scripts/testar-ocr.sh` and `scripts/ocr-arquivo.py` / `scripts/ocr-arquivo.sh` for automated dual-engine verification and real document OCR benchmarking.

### 3.5 Rafael Macedo

- **Role:** Fullstack / Scrum Master (**Laboratory 5 Co-Lead**)
- **Sprint Contributions:**
  - Co-led **Laboratory 5 — Activity 1**, authoring the official project flow and sequence documentation in [`Diagrams/Flows/Fluxo-Upload-Legado-vs-Moderno.md`](../../Diagrams/Flows/Fluxo-Upload-Legado-vs-Moderno.md) and completing the Modernized (`To-Be`) UML Sequence Diagram and Team Reflections in [`Laboratories/Lab5/Lab5-Atv1.md`](../../Laboratories/Lab5/Lab5-Atv1.md).
  - Structured the practical Scrum simulation guide (Sprint Review live demo roadmap, Sprint Retrospective, and Sprint Refinement) in Section 8 of Lab 5.
  - Managed Sprint 5 agile planning on the _Paperless - Grupo 2_ Trello board and synchronized the Week 5 Sprint Report and Sprint Directory in the GitLab Wiki.

---

## 4. Sprint Retrospective

### What went well

![image.png](uploads/2f9c85c299aea0b25c174287a0e8e4fe/image.png){width="469" height="244"}

### What didn't go well

![image.png](uploads/9a611bc34a5df247970b4dae92141866/image.png){width="468" height="246"}

### What we should start doing

![image.png](uploads/5bbe207d24cb16105dc1a4f83ee7591d/image.png){width="466" height="351"}

---

## 5. Sprint Refinement & Product Backlog Preparation

During the Week 5 cadence, the team conducted a formal **Sprint Refinement** session to clarify, decompose, and prepare the upcoming product backlog items for the post-Mid Term iterations (Phase 2 modernization: Search microservice extraction, asynchronous event indexing, advanced ACL resilience, structured observability, and shadow validation).

> [!NOTE]
> **Refinement vs. Sprint Planning:** As defined in agile best practices, this Refinement session focuses on achieving a solid *Definition of Ready* (DoR)—clarifying business value, addressing developer technical questions, detailing acceptance criteria, estimating effort via Story Points, and reviewing priorities—without definitively committing or locking items into a specific sprint backlog.
>
> The team's active backlog is officially tracked in the **Backlog** column of the [Paperless - Grupo 2 Trello Board](https://trello.com/b/mqV1TeTh/paperless-grupo-2).

### 5.1 Refined User Stories

#### US-01: Extração e Desacoplamento do Microsserviço de Busca (Porta 8081)
* **Trello Card:** [[US-01] Extração e Desacoplamento do Microsserviço de Busca (Porta 8081)](https://trello.com/c/qRmrdWfZ)
* **História de Usuário:**
  > **Como** usuário/operador do Paperless-ngx,  
  > **eu quero** que as consultas de busca textual sejam executadas por um microsserviço independente (porta `8081`),  
  > **para que** buscas complexas não degradem o servidor web do monólito e tenham escalabilidade desacoplada.
* **Apresentação do PO (Valor de Negócio):** Eliminar o gargalo de concorrência no monólito. Atualmente, quando múltiplos usuários realizam buscas simultâneas na interface SPA, a CPU e o acesso ao índice Tantivy concorrem diretamente com os workers Celery de ingestão de documentos.
* **Esclarecimentos Técnicos (Developers):**
  - O índice Tantivy é migrado para um volume dedicado do novo contêiner de busca, operando em modelo *Multi-Reader* para consultas.
  - O monólito Django preserva as regras de autorização RBAC (`django-guardian`) e repassa apenas os IDs permitidos como filtro para a query no microsserviço.
* **Critérios de Aceitação:**
  - [ ] O microsserviço de busca é inicializado em contêiner Docker dedicado expondo a porta `8081` (`docker-compose.yml`).
  - [ ] Endpoint `GET /v1/search?q={query}&document_ids={ids}` retorna lista paginada de IDs e scores de relevância em JSON.
  - [ ] Especificação OpenAPI 3.1.0 documentada e versionada no repositório.
  - [ ] Fallback transparente implementado no monólito caso o serviço de busca esteja temporariamente inacessível.
* **Estimativa de Esforço:** **8 Story Points** (Fibonacci — Complexidade alta: scaffolding, containerização e contrato de busca).
* **Prioridade (MoSCoW):** **Must Have** (Próximo pilar arquitetural da Fase 2).
* **Responsável Sugerido:** Marcus Cabral

---

#### US-02: Indexação Assíncrona via Fila de Eventos (*Single-Writer*)
* **Trello Card:** [[US-02] Indexação Assíncrona via Fila de Eventos (Single-Writer)](https://trello.com/c/Pgal4gyv)
* **História de Usuário:**
  > **Como** arquiteto de sistemas,  
  > **eu quero** que a atualização do índice de busca ocorra via consumo assíncrono da fila de eventos `search_index_events`,  
  > **para que** seja eliminado o risco de corrupção ou travamento de arquivo (*file locks*) do Tantivy durante uploads concorrentes.
* **Apresentação do PO (Valor de Negócio):** Garante integridade transacional e desacoplamento total. O upload e consumo do documento concluem rapidamente sem reter o worker aguardando a indexação em disco.
* **Esclarecimentos Técnicos (Developers):**
  - Coreografia via mensageria na fila `search_index_events` (Valkey/Redis), disparada pelo sinal Django `document_consumption_finished`.
  - Worker dedicado consome eventos sequencialmente como *Single-Writer*, erradicando disputas de lock no índice Tantivy.
* **Critérios de Aceitação:**
  - [ ] Finalização de upload no monólito gera evento em `search_index_events` em menos de `50ms`.
  - [ ] Worker de busca consome o evento e indexa o texto completo sem bloquear o monólito.
  - [ ] Eventos com falhas persistentes são direcionados para *Dead Letter Queue* (DLQ) após 3 tentativas.
  - [ ] Teste de carga com 10 uploads simultâneos comprova zero ocorrências de `LockError` no índice Tantivy.
* **Estimativa de Esforço:** **5 Story Points** (Complexidade média-alta: mensageria, eventos e garantia de concorrência).
* **Prioridade (MoSCoW):** **Must Have**.
* **Responsável Sugerido:** André Figueira

---

#### US-03: Resiliência da ACL com Circuit Breaker e Quarentena
* **Trello Card:** [[US-03] Resiliência da ACL com Circuit Breaker e Quarentena](https://trello.com/c/UONmKPbT)
* **História de Usuário:**
  > **Como** operador de infraestrutura,  
  > **eu quero** que a Camada Anticorrupção (`paperless-ocr-acl`) implemente o padrão Circuit Breaker,  
  > **para que** falhas repetidas ou lentidão extrema no contêiner de OCR não travem a fila de workers Celery do monólito.
* **Apresentação do PO (Valor de Negócio):** Resiliência operacional (*fail-fast*). Caso o contêiner de OCR entre em indisponibilidade ou esgotamento de memória, o sistema rejeita chamadas externas rapidamente e protege a capacidade dos workers.
* **Esclarecimentos Técnicos (Developers):**
  - Três estados formais: `CLOSED` (operação normal), `OPEN` (bloqueia requisições remotas por `N` segundos após 5 falhas consecutivas) e `HALF-OPEN` (dispara 1 requisição canário de teste).
  - Quando em estado `OPEN`, rejeita chamadas em `< 5ms` com código tipado `CIRCUIT_OPEN` e ativa a política de fallback ou quarentena configurada.
* **Critérios de Aceitação:**
  - [ ] O circuito transiciona para `OPEN` após 5 falhas de rede consecutivas ou timeouts `504`.
  - [ ] Com circuito aberto, chamadas subsequentes falham em `< 5ms` sem emitir tráfego HTTP para a rede.
  - [ ] Após janela de resfriamento (ex.: `60s`), o circuito transiciona para `HALF-OPEN` e processa 1 job de validação.
  - [ ] Estado do circuito e contadores de falha são exportados em logs estruturados com `correlation_id`.
* **Estimativa de Esforço:** **5 Story Points** (Complexidade média: máquina de estados concorrente e injeção de falhas).
* **Prioridade (MoSCoW):** **Should Have**.
* **Responsável Sugerido:** Eduardo Nascimento

---

#### US-04: Observabilidade e Métricas de OCR e Ingestão (Prometheus)
* **Trello Card:** [[US-04] Observabilidade e Métricas de OCR e Ingestão (Prometheus)](https://trello.com/c/6vQ9RtXi)
* **História de Usuário:**
  > **Como** engenheiro SRE / DevOps,  
  > **eu quero** endpoints de métricas (`/metrics`) e verificação de saúde (`/health`) nos microsserviços,  
  > **para que** possamos monitorar a taxa de sucesso, tempo médio por página e uso de recursos em tempo real.
* **Apresentação do PO (Valor de Negócio):** Cumprimento dos 12 Fatores e diretrizes acadêmicas do Capstone (telemetria e monitoramento contínuo). Permite avaliar o desempenho real do motor Tesseract e fundamentar decisões de auto-scaling.
* **Esclarecimentos Técnicos (Developers):**
  - Métricas expostas: `ocr_processing_duration_seconds` (por formato e número de páginas), `ocr_jobs_total` (por status) e `ocr_memory_usage_bytes`.
  - Implementação via `prometheus-client` no FastAPI e logging sem dados sensíveis de documentos.
* **Critérios de Aceitação:**
  - [ ] `GET /health` responde status de prontidão e motor ativo (`tesseract` ou `mock`) em `< 10ms`.
  - [ ] `GET /metrics` exporta métricas Prometheus válidas e compatíveis com ferramentas de monitoramento.
  - [ ] Logs estruturados incluem `duration_ms`, `pages_count`, `mime_type` e `correlation_id` sem vazar texto extraído.
* **Estimativa de Esforço:** **3 Story Points** (Complexidade baixa-média: instrumentação e exportação de métricas).
* **Prioridade (MoSCoW):** **Should Have**.
* **Responsável Sugerido:** Rafael Macedo

---

#### US-05: Validação em Modo Shadow e Comparação de Acurácia de OCR
* **Trello Card:** [[US-05] Validação em Modo Shadow e Comparação de Acurácia de OCR](https://trello.com/c/LuGbjHwB)
* **História de Usuário:**
  > **Como** Product Owner / Administrador,  
  > **eu quero** uma rotina de execução em modo *Shadow* (espelho assíncrono sem persistência),  
  > **para que** possamos comparar a acurácia de texto extraído do microsserviço Tesseract contra o parser legado antes da substituição definitiva.
* **Apresentação do PO (Valor de Negócio):** Segurança arquitetural na transição via *Strangler Fig*. Permite validar o comportamento do novo serviço com documentos reais de produção com risco zero de inconsistência de dados.
* **Esclarecimentos Técnicos (Developers):**
  - O monólito processa o documento localmente (caminho seguro primário) e dispara cópia assíncrona em background para o microsserviço.
  - O resultado remoto é comparado em memória (similaridade textual Levenshtein) e descartado com limpeza imediata de arquivos temporários.
* **Critérios de Aceitação:**
  - [ ] Flag `PAPERLESS_OCR_SHADOW_MODE=true` ativa o envio em espelho sem degradar o tempo de resposta do monólito.
  - [ ] Nenhuma persistência em banco ou filesystem é realizada pelo resultado shadow.
  - [ ] Log técnico registra taxa de similaridade textual entre o motor legado e o microsserviço remoto.
  - [ ] Falha ou timeout no serviço shadow não afeta a conclusão da ingestão primária local.
* **Estimativa de Esforço:** **5 Story Points** (Complexidade média: comparador em memória e isolamento assíncrono).
* **Prioridade (MoSCoW):** **Could Have**.
* **Responsável Sugerido:** Allisia França

---

### 5.2 Resumo do Product Backlog Refinado

| ID | Título da História de Usuário | Responsável Sugerido | SP | Prioridade | Link no Trello |
| :--- | :--- | :--- | :---: | :---: | :--- |
| **US-01** | Extração e Desacoplamento do Microsserviço de Busca (Porta 8081) | Marcus Cabral | **8** | **Must Have** | [Card #47](https://trello.com/c/qRmrdWfZ) |
| **US-02** | Indexação Assíncrona via Fila de Eventos (*Single-Writer*) | André Figueira | **5** | **Must Have** | [Card #48](https://trello.com/c/Pgal4gyv) |
| **US-03** | Resiliência da ACL com Circuit Breaker e Quarentena | Eduardo Nascimento | **5** | **Should Have** | [Card #49](https://trello.com/c/UONmKPbT) |
| **US-04** | Observabilidade e Métricas de OCR e Ingestão (Prometheus) | Rafael Macedo | **3** | **Should Have** | [Card #50](https://trello.com/c/6vQ9RtXi) |
| **US-05** | Validação em Modo Shadow e Comparação de Acurácia de OCR | Allisia França | **5** | **Could Have** | [Card #51](https://trello.com/c/LuGbjHwB) |
| **Total** | | | **26 SP** | | |

---

## 6. Next Steps for Week 6 & Capstone Mid Term Delivery

1. **Capstone Mid Term Video & Repository Tagging (Due Nov 08, 2026):** Record the cumulative 15-minute group demonstration video covering (1) Paperless-ngx monolith Docker Compose deployment and legacy analysis, (2) Anti-Corruption Layer PoC and boundary protection, (3) C4 Context/Container/Component diagrams for OCR and Search, (4) Containerized OCR endpoint demonstration (`mock` and `tesseract` engines), OpenAPI 3.1.0 specification, sequence diagrams, and partial frontend integration, (5) Group reflection on communication patterns, and (6) Creation of the official release git tag in the repository.
2. **Merge Real OCR Engine into `develop` / `main`:** Complete peer review and merge `feature/motor-ocr-real` into `develop`, enabling optional E2E execution against the real Tesseract engine alongside the deterministic mock.
3. **Search Service Extraction (Phase 2 Inception):** Scaffold the standalone Search microservice on port `8081` using `services/_template`, implementing the `search_index_events` consumer (_Single-Writer_) and synchronous query endpoint (_Multi-Reader_).