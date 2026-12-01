# Scrum & Agile Management

Agile sprint tracking and coordination for the Paperless-ngx modernization capstone.

- **Trello Board:** [Paperless - Group 2](https://trello.com/b/mqV1TeTh/paperless-grupo-2)

## Team Members

| Member | Role |
| :--- | :--- |
| **Allisia França** | Fullstack Developer |
| **André Figueira** | Fullstack Developer |
| **Eduardo Nascimento** | Fullstack Developer |
| **Marcus Cabral** | Fullstack Developer |
| **Rafael Macedo** | Fullstack / Scrum Master |

## Sprint History

| Sprint | Dates | Focus | Report |
| :--- | :--- | :--- | :--- |
| **Week 1** | Sep 28 – Oct 05, 2026 | Legacy analysis, local Docker Compose deploy, C4 diagrams | [Lab 1](../Laboratories/Lab1/Lab1-Atv1.md) |
| **Week 2** | Oct 06 – Oct 11, 2026 | AI assistant benchmark, AI Guidelines, Webinar REST APIs | [Week 2](Week2/Week2.md) |
| **Week 3** | Oct 12 – Oct 18, 2026 | OCR ingestion mapping, ACL PoC & E2E, OpenAPI 3.1 & Strangler Fig roadmap | [Week 3](Week3/Week3.md) |
| **Week 4** | Oct 19 – Oct 25, 2026 | 12-Factor App diagnosis (OCR & Search), C1/C2 updates, Phase 1 OCR C3 diagrams | [Week 4](Week4/Week4.md) |
| **Week 5** | Oct 26 – Nov 01, 2026 | Orchestration vs. choreography (Lab 5), real OCR engine, ACL resilience, Retro & Refinement | [Week 5](Week5/Week5.md) |
| **Week 6** | Nov 02 – Nov 08, 2026 | Search DB-per-Service PoC (`pgvector` vs. ES), Search OpenAPI, CAP plan, Mid Term (`v1.0.0-partial`) | [Week 6](Week6/Week6.md) |
| **Week 7** | Nov 09 – Nov 15, 2026 | Cross-boundary JSON Schema/OpenAPI tests, data migration plan, BFF & JWT/mTLS design | [Week 7](Week7/Week7.md) |
| **Week 8** | Nov 16 – Nov 22, 2026 | Standalone Search service & Paperless integration, Playwright E2E, observability, feature flags | [Week 8](Week8/Week8.md) |
| **Week 9** | Nov 23 – Nov 29, 2026 | GitLab CI/CD, Azure staging, observability and incident recovery | [Week 9](Week9/Week9.md) |

## Agile Process & Ceremonies

The team ran **1-week sprints** aligned with the Capstone laboratory milestones, using **Trello** for backlog and task tracking, **GitLab** for MRs/issues/CI, and this **Wiki** for sprint records and architectural evidence.

| Ceremony | Cadence & Format | Purpose & Artifacts |
| :--- | :--- | :--- |
| **Sprint Planning** | Start of each week (~30 min, sync) | Define the weekly **Sprint Goal**, break down lab/capstone deliverables into Trello cards, estimate effort (Story Points in refinement), and assign owners. |
| **Daily Meetings** | Daily async check-ins (team chat) + quick syncs when blocked | Share progress, flag cross-service dependencies (e.g., Paperless ↔ OCR ↔ Search contracts), and unblock open decisions early. |
| **Sprint Review** | End of each week (~20–30 min, sync + live demo) | Validate completed deliverables against acceptance criteria, run contract/E2E suites, record **Key Outcomes & Decisions**, and update `WeekX.md` reports. |
| **Sprint Retrospective** | Milestone checkpoints (e.g., [Week 5 Retro](Week5/Week5.md#sprint-retrospective)) + continuous feedback | Reflect on *What went well*, *What didn't go well*, and *What we should start doing*, converting insights into tracked **Action Items**. |

### Backlog & Task Tracking Workflow

- **Backlog Organization:** Epics and User Stories prioritized with MoSCoW (*Must / Should / Could Have*) and Story Points (e.g., [Post-Mid Term Refinement](Week5/Week5.md#sprint-refinement-post-mid-term-backlog)).
- **Board Flow:** Cards move across `Backlog` → `To Do` → `In Progress` → `Review` → `Done` on [Trello](https://trello.com/b/mqV1TeTh/paperless-grupo-2), cross-linked to GitLab MRs and Wiki docs in each sprint report.

## Retrospective Action Items & Follow-Through

Derived from the [Week 5 Retrospective](Week5/Week5.md#sprint-retrospective) board (*What we should start doing*) and tracked across Weeks 6–8:

| ID | Action Item | Origin | Status | Evidence / Follow-Through |
| :--- | :--- | :--- | :---: | :--- |
| **AI-01** | Start task planning and breakdown early for the Search module | Eduardo | Done | Post-Mid Term User Stories (`US-01`–`US-05`) refined in [Week 5](Week5/Week5.md#sprint-refinement-post-mid-term-backlog), Search PoC in [Week 6](Week6/Week6.md), and standalone integration delivered in [Week 8](Week8/Week8.md) (`#61`). |
| **AI-02** | Update documentation and diagrams in the same MR as code changes | Marcus, André | Done | C2 and Upload Flow diagrams aligned with implemented OCR/Search code in [Week 6](Week6/Week6.md) (`#44`); OpenAPI specs and runbooks updated alongside MRs in Weeks 7–8. |
| **AI-03** | Start testing earlier and test with diverse/external fixtures (not only self-made files) | André, Marcus | Done | 30 cross-boundary JSON Schema/OpenAPI contract tests (`F1`–`F15`, `A1`–`A15`) built in [Week 7](Week7/Week7.md) and full 6-container Playwright E2E + rollback drills in [Week 8](Week8/Week8.md) (`#60`, `#62`). |
| **AI-04** | Review completed tasks more frequently and time-box open technical decisions | Rafael, Marcus | Done | Explicit per-card status tracking and MR reviews (`!5`, release `v1.0.0-partial`), plus weighted decision matrix for `pgvector` vs. Elasticsearch in [Week 6](Week6/Week6.md) (`#53`). |
| **AI-05** | Gather requirements and contracts upfront to avoid mid-sprint surprises | Allisia | Done | API-first OpenAPI 3.1 contract defined before Search implementation ([Lab6-Atv4](../Laboratories/Lab6/Lab6-Atv4.md)) and upfront BFF/migration specs in [Week 7](Week7/Week7.md) (`#58`, `#59`). |
