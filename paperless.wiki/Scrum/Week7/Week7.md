# Scrum — Week 7 (Nov 09–15, 2026)

**Sprint goal:** Build the 30-test cross-boundary JSON Schema/OpenAPI integration suite (Lab 7 Atv 1), define the zero-downtime data migration plan (Lab 7 Atv 2), and specify BFF + hybrid security (Task 7.4).

## Deliverables

| Member | Deliverables | Card | Status | Docs |
| :--- | :--- | :--- | :--- | :--- |
| **Allisia França** | Assignment 7.4: BFF aggregation (`/bff/search`, `/bff/documents/{id}`, `/bff/upload`), resilience/observability, JWT/mTLS security, and EMC vs. Dual-Write research | [#59](https://trello.com/c/Ww9Uwhdr) | Complete | — |
| **André Figueira** | Lab 7 Atv 1 (Part 1): `Draft202012Validator` & OpenAPI transport harnesses + 10 tests (`F1`–`F5` Frontend↔Backend, `A1`–`A5` Backend↔ACL) | [#55](https://trello.com/c/wGB6KOpR) | Complete | [Lab7-Atv1](../../Laboratories/Lab7/Lab7-Atv1.md) |
| **Eduardo Nascimento** | Lab 7 Atv 2: Data migration strategy (EMC + Dual-Write/Backfill), runbook, rollback triggers, and sample/totalizer consistency checks | [#58](https://trello.com/c/U6xGVvb0) | In Progress | — |
| **Marcus Cabral** | Lab 7 Atv 1 (Part 3): Remaining 10 tests (`F11`–`F15` upload/search/tasks/bulk edit, `A11`–`A15` `413`/`415`/`400`, timeout, feature-flag routing) | [#57](https://trello.com/c/XmdzjuSx) | In Progress | — |
| **Rafael Macedo** | Lab 7 Atv 1 (Part 2): 10 tests (`F6`–`F10` Correspondents/DocTypes/`PATCH`/FK `SET_NULL`/`500`, `A6`–`A10` no-archive/`/health`/`409`/SHA-256/`503` retry) & Sprint 7 Scrum | [#56](https://trello.com/c/qFOfJPoS) | Complete | [Lab7-Atv1](../../Laboratories/Lab7/Lab7-Atv1.md) |

## Key Outcomes & Decisions

- **Contract Suite Progress:** 20 of 30 cross-boundary integration tests completed (`F1`–`F10` in `paperless`, `A1`–`A10` in `ocr`, bringing `ocr` to 293 passing tests total).
- **Serializer Contract Discovery:** Uncovered that `GET /api/documents/{id}/` returns `user_can_change` while `PATCH`/`PUT` returns `permissions` (`full_perms = True`); modeled explicitly via `oneOf` in `DOCUMENT_DETAIL`.
- **BFF & Hybrid Security:** Standardized OAuth2/JWT least-privilege scopes at the BFF edge, internal mTLS between services, token-redacted logging, and degraded monolith fallback on Search outages.

## Next Sprint (Week 8)

- Finish Lab 7 Atv 1 Part 3 (`F11`–`F15`, `A11`–`A15`) and Lab 7 Atv 2 migration runbook.
- Deliver the standalone Search microservice and integrate it into Paperless-ngx.
- Implement Lab 8 E2E (Playwright) tests, observability plugin, and centralized migration feature flags.
