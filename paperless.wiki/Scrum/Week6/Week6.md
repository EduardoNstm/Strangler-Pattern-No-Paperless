# Scrum — Week 6 (Nov 02–08, 2026)

**Sprint goal:** Complete the Search Database-per-Service PoC and technology decision (Lab 6) and ship the Capstone Mid Term release (`v1.0.0-partial`).

## Deliverables

| Member | Deliverables | Card | Docs |
| :--- | :--- | :--- | :--- |
| **Allisia França** | GitLab CI/CD pipelines (`ocr` & `paperless`), MR `!5` merges, and `v1.0.0-partial` Mid Term release tags | [#46](https://trello.com/c/qjatEnju) | — |
| **André Figueira** | Weighted decision matrix (`pgvector` vs. ES), API-first OpenAPI 3.1 contract (`poc/lab6-search/openapi.yaml`), and Mid Term E2E validation | [#53](https://trello.com/c/l3axd1Kv), [#45](https://trello.com/c/kpKyJyOJ) | [Lab6-Atv3](../../Laboratories/Lab6/Lab6-Atv3.md), [Lab6-Atv4](../../Laboratories/Lab6/Lab6-Atv4.md) |
| **Eduardo Nascimento** | Denormalized `search_documents` model, Outbox + `search_index_events` pipeline, and 5-pillar CAP reconciliation plan | [#54](https://trello.com/c/y9yXGgAG) | [Lab6-Atv5](../../Laboratories/Lab6/Lab6-Atv5.md), [Lab6-Atv6](../../Laboratories/Lab6/Lab6-Atv6.md) |
| **Marcus Cabral** | Real OCR Mid Term consolidation; aligned C2 and Upload Flow diagrams with implemented code and `pgvector` decision | [#44](https://trello.com/c/7014y0Ct) | [C4-Nivel2](../../Diagrams/C4/C4-Nivel2-Modernizado.md), [Fluxo-Upload](../../Diagrams/Flows/Fluxo-Upload-Legado-vs-Moderno.md) |
| **Rafael Macedo** | `pgvector` vs. Elasticsearch CAP evaluation, Docker Compose PoC (75 docs, 11 benchmark queries), and Sprint 6 Trello/Wiki management | [#52](https://trello.com/c/7XIZX6pr) | [Lab6-Atv1](../../Laboratories/Lab6/Lab6-Atv1.md) |

## Key Outcomes & Decisions

- **Search DB Decision:** Selected **PostgreSQL 16 + `pgvector`** (4.60/5.00) over Elasticsearch 8.15 (3.85/5.00) — matching 100% top-3 semantic recall with ~16x lower query latency (0.75 ms vs. 12.61 ms) and ~28x lower RAM (39 MiB vs. 1.08 GiB).
- **Consistency & Reconciliation:** Modeled the Search boundary as AP with eventual consistency (<500 ms steady-state lag), backed by Transactional Outbox, monotonic `UPSERT`, DLQ, anti-entropy checksums, and atomic shadow-table swaps.
- **Mid Term Release:** Tagged `v1.0.0-partial` on `main` across `ocr` and `paperless` with automated Docker CI runners.

## Next Sprint (Week 7)

- Promote the Search PoC and OpenAPI contract into the standalone Search microservice (`US-01`, `US-02`).
- Merge `feature/lab6-activity1-tasks3-4` (`openapi.yaml` and contract tests) into `develop`.
- Advance ACL Circuit Breaker (`US-03`) and Prometheus observability (`US-04`).
