# Scrum — Week 3 (Oct 12–18, 2026)

**Sprint goal:** Map Paperless-ngx OCR ingestion boundaries, deliver a working Anti-Corruption Layer (ACL) PoC, and formalize the OpenAPI 3.1 contract and Strangler Fig migration roadmap.

## Deliverables

| Member | Deliverables | Docs |
| :--- | :--- | :--- |
| **Allisia França** | Incremental OCR extraction strategy (Strangler Fig & ACL) and technical risk analysis | — |
| **André Figueira** | Lab 3 Activity 2 lead; C4 Level 2 OCR-ACL diagram; standalone contract demo & Windows validation | [Lab3-Atv2](../../Laboratories/Lab3/Lab3-Atv2.md), [C4-Nivel2-OCR-ACL](../../Diagrams/C4/C4-Nivel2-OCR-ACL.md) |
| **Eduardo Nascimento** | Legacy ingestion reverse engineering (16 interaction points `I-01`–`I-16`); `paperless-ocr-acl` package, `ocr-mock` service, and 13-test E2E suite | [Lab3-Atv2](../../Laboratories/Lab3/Lab3-Atv2.md) |
| **Marcus Cabral** | Standalone `ocr` and `search` microservice scaffolding (Dockerfiles, `.env.example`, `/health`) | — |
| **Rafael Macedo** | Scrum & Trello management; Lab 3 Activity 3 lead (OpenAPI 3.1 contract & 6-phase roadmap); merged MR !2 into `paperless` (`develop`) | [Lab3-Atv3](../../Laboratories/Lab3/Lab3-Atv3.md) |

## Key Outcomes & Decisions

- **Ingestion Seam:** `ConsumerPlugin` parser dispatch selected as the ACL boundary, isolating Tesseract behind `PAPERLESS_OCR_ACL_ENABLED` without touching Azure Document Intelligence or other parsers.
- **ACL PoC Verified:** `13/13` pytest cases (unit, contract, and full Docker Compose E2E) passed in 8.30s; Windows contract testing surfaced `400` vs. `415` error divergences that fed into the OpenAPI 3.1 spec.
- **Security & Rollback:** End-user IAM stays in Django; ACL uses service Bearer/mTLS credentials. Defined a 6-phase Strangler Fig roadmap and a 3-tier emergency rollback protocol.

## Next Sprint (Week 4)

- Implement Shadow Mode comparator for external vs. local OCR accuracy.
- Align `ocr-mock` HTTP error codes (`413`, `415`) and async job states (`queued`/`running`).
- Optimize artifact upload/download with chunked streaming for files > 10 MiB.
- Start architectural boundary analysis for extracting the Search (Tantivy) module.
