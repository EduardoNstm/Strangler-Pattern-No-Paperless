# Scrum — Week 8 (Nov 16–22, 2026)

**Sprint goal:** Deliver the standalone Search microservice integrated with Paperless-ngx, cover OCR + Search with contract and Playwright E2E tests, and centralize migration feature flags and rollback drills.

## Deliverables

| Member | Deliverables | Card | Docs |
| :--- | :--- | :--- | :--- |
| **Allisia França** | Standalone Search microservice (FastAPI + OpenSearch, OpenAPI 3.1, M2M Bearer, vector search, benchmarks) & Paperless integration (`documents/search/remote/`, cutover/reconciliation, Compose, CI) | [#61](https://trello.com/c/i2INqWFU) | — |
| **André Filgueira** | Pytest observability plugin (`prototype/tests/observability.py`): structured JSONL logs, p50/p95 latency metrics, secret sanitization, and 5 self-tests | [#63](https://trello.com/c/0rD8QSTq) | [Lab8-Atv1](../../Laboratories/Lab8/Lab8-Atv1.md) |
| **Eduardo Nascimento** | Hybrid integration retrospective (JWT expiration, eventual consistency lag, Docker bridge latency) & critical learning/AI reflection report | [#64](https://trello.com/c/xkTigzxI) | [Lab8-Atv2](../../Laboratories/Lab8/Lab8-Atv2.md) |
| **Marcus Cabral** | Centralized 5-flag migration registry (`src/paperless/feature_flags.py`), `prototype/toggles/` rollback drill, `/api/ui_settings/` SPA wiring, and env-driven OCR ACL flag (20/20 tests) | [#62](https://trello.com/c/UBmjzFXk) | [Lab8-Atv2](../../Laboratories/Lab8/Lab8-Atv2.md) |
| **Rafael Macedo** | Contract & Playwright E2E suite (`prototype/tests/`) for OCR and Search verified against the 6-container stack (10/10 passed in 43.26s); Week 8 Trello & Wiki updates | [#60](https://trello.com/c/OzpM2Oig) | [Lab8-Atv1](../../Laboratories/Lab8/Lab8-Atv1.md) |

## Key Outcomes & Decisions

- **Search Operational Integration:** Standalone `search` service runs alongside `paperless` with `legacy` / `shadow` / `external` routing, async sync, and reconciliation commands (`search_rebuild`, `search_cutover`, `search_index_audit`, `search_retry`).
- **Migration Toggles & Rollback:** All 5 migration switches resolved via DB override → env var → default (failing fast on invalid values) and validated with a live rollback drill back to `legacy`.
- **Distributed Latency & Reliability:** Observability metrics measured 65.7 ms p50 vs. 515.8 ms p95 cold-start across Docker bridge networks; mitigations for JWT expiry and indexing lag were documented in Lab 8 Atv 2.
