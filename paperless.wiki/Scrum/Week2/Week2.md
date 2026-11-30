# Scrum — Week 2 (Oct 06–11, 2026)

**Sprint goal:** Benchmark AI coding assistants, define the team's AI guidelines for the Capstone, and deliver individual Webinar REST APIs.

## Deliverables

| Member | Deliverables | Docs |
| :--- | :--- | :--- |
| **Allisia França** | Antigravity (Gemini Pro High) benchmark & evidence formatting; AI Guidelines input; Trello MCP & Wiki sync; Webinar API (individual) | [Lab2-Atv1](../../Laboratories/Lab2/Lab2-Atv1.md) |
| **André Figueira** | OpenAI Codex benchmark; Git branch workflow; Webinar API (individual) | [Lab2-Atv1](../../Laboratories/Lab2/Lab2-Atv1.md) |
| **Eduardo Nascimento** | Spec-Driven Development setup (`SPEC.md`, `AGENTS.md`) & `node:test` edge-case evaluation; Webinar API (individual) | [Lab2-Atv1](../../Laboratories/Lab2/Lab2-Atv1.md) |
| **Marcus Cabral** | C4/AI Guidelines alignment review; prompt consistency validation; Webinar API (individual) | [Lab2-Atv1](../../Laboratories/Lab2/Lab2-Atv1.md) |
| **Rafael Macedo** | Scrum & Trello management; `AI-Guidelines.md` lead; Activity 1 evaluation; Webinar API (individual) | [Lab2-Atv2](../../Laboratories/Lab2/Lab2-Atv2.md) |

## Key Outcomes & Decisions

- **AI Benchmark (Activity 1):** Both Codex (~35s) and Antigravity (~1m35s) passed 100% of the SDD test suite vs. ~12m45s manual baseline; human review remains mandatory.
- **AI Guidelines (Activity 2):** Adopted Gemini for planning/docs/test design and Codex for coding/refactoring/debugging, with explicit disclosure and human accountability rules.
- **Webinar REST API (Activity 3):** All 5 members delivered individual Node.js/TypeScript APIs with scoped `api-key` auth (`standard`/`admin`), DB persistence, and automated tests.

## Next Sprint (Week 3)

- Map Paperless-ngx OCR ingestion flow (`documents/consumer.py`, Celery tasks, parser couplings).
- Select the OCR microservice stack (ADR 0001).
- Map legacy IAM (Django sessions/REST tokens) for the OCR authorization bridge.
