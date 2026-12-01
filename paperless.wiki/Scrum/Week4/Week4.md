# Scrum — Week 4 (Oct 19–25, 2026)

**Sprint goal:** Diagnose Paperless-ngx (OCR & Search) under the Twelve-Factor App methodology, update C1/C2 diagrams, and produce C3 component specs for Phase 1 (OCR).

## Deliverables

| Member | Deliverables | Docs |
| :--- | :--- | :--- |
| **Allisia França** | Lab 4 Activity 1 (Part 1) lead: 12-Factor App legacy diagnosis for OCR and Tantivy Search | [Lab4-Atv1](../../Laboratories/Lab4/Lab4-Atv1.md) |
| **André Figueira** | Lab 4 Activity 2 (Task 2) lead: C4 Level 3 component/class diagrams for Phase 1 OCR (4 containers) & 14-pattern matrix | [Lab4-Atv2](../../Laboratories/Lab4/Lab4-Atv2.md), [C4-Nivel3-Fase1-OCR](../../Diagrams/C4/C4-Nivel3-Fase1-OCR.md) |
| **Eduardo Nascimento** | Lab 4 Activity 1 (Part 2) lead: 12-Factor adoption plans, prioritization matrices, and 4-phase modernization roadmap | [Lab4-Atv1](../../Laboratories/Lab4/Lab4-Atv1.md) |
| **Marcus Cabral** | `ocr` repository maintenance, Docker build context optimization, and layout standardization for Phase 2 | — |
| **Rafael Macedo** | Scrum & Wiki management; Lab 4 Activity 2 (Task 1) lead: updated C1 Context & C2 Modernized Container diagrams and security boundaries | [Lab4-Atv2](../../Laboratories/Lab4/Lab4-Atv2.md), [C4-Nivel1](../../Diagrams/C4/C4-Nivel1-Contexto.md), [C4-Nivel2](../../Diagrams/C4/C4-Nivel2-Modernizado.md) |

## Key Outcomes & Decisions

- **12-Factor Priorities:** Prioritized externalized config (F3), stateless workers (F6), dedicated concurrency/queues (F8), and port binding (F7 — OCR `:8080`, Search `:8081`) to eliminate CPU contention and Tantivy `WriteBatch` file-lock bottlenecks.
- **Updated C1/C2 Architecture:** Incorporated S3/MinIO object storage, pluggable cloud OCR, standalone OCR/Search services, and segregated Valkey queues (`ocr_jobs`, `search_index_events`, `default_tasks`).
- **C3 Phase 1 Scope:** Scoped component/class specs to Ingestion Worker, ACL package, OCR Service, and Web/API; excluded pre-compiled SPA (`src-ui`) and unmanaged backing services.

## Next Sprint (Week 5)

- Transition the OCR service from mock to real processing (`OCRmyPDF` + `Tesseract`) preserving the OpenAPI 3.1 contract.
- Build the asynchronous Shadow Mode comparison pipeline.
- Scaffold the standalone Search service on port `8081` from `services/_template`.
- Prototype S3/MinIO abstraction for document binary storage.
