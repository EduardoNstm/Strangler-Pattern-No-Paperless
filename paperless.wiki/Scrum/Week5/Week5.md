# Scrum — Week 5 (Oct 26 – Nov 01, 2026)

**Sprint goal:** Document orchestration vs. choreography patterns (Lab 5), deliver the Phase 2 real OCR engine with ACL resilience, and prepare the Capstone Mid Term deliverables.

## Deliverables

| Member | Deliverables | Docs |
| :--- | :--- | :--- |
| **Allisia França** | Cumulative Weeks 01–05 architectural synthesis, REST vs. Events vs. Hybrid reflection, and Mid Term rubric alignment | [Lab5-Atv1](../../Laboratories/Lab5/Lab5-Atv1.md) |
| **André Figueira** | Dual-engine (`mock` & `tesseract`) contract/E2E verification (8 cases, 98.6% accuracy on fixtures) and sequence diagram alignment | — |
| **Eduardo Nascimento** | Lab 5 Activity 1 co-lead: orchestration vs. choreography mapping, legacy (`As-Is`) sequence & modernized (`To-Be`) interaction diagrams | [Lab5-Atv1](../../Laboratories/Lab5/Lab5-Atv1.md) |
| **Marcus Cabral** | Pluggable real OCR engine (`OCRmyPDF` + `Tesseract`), RGBA PNG alpha fix, OpenAPI 3.1 `Error` schema (#1), and ACL retry/exponential backoff (#2, #4, #5) | — |
| **Rafael Macedo** | Lab 5 Activity 1 co-lead (`To-Be` UML sequence diagram, official flow docs, Scrum simulation guide); Sprint 5 Trello & Wiki management | [Lab5-Atv1](../../Laboratories/Lab5/Lab5-Atv1.md), [Fluxo-Upload](../../Diagrams/Flows/Fluxo-Upload-Legado-vs-Moderno.md) |

## Key Outcomes & Decisions

- **Hybrid Communication Model:** Confirmed choreography at upload/indexing boundaries (Celery & `search_index_events` single-writer) paired with orchestrated REST for OCR ACL (`202 Accepted` + backoff polling) and RBAC-filtered Search queries.
- **Phase 2 Real OCR:** `OCR_ENGINE=mock|tesseract` runs fully offline with identical OpenAPI 3.1 contracts; ACL exponential backoff cut polling overhead on 30s jobs from ~300 to ~18 requests.

## Sprint Retrospective

### What went well
![image.png](../../uploads/2f9c85c299aea0b25c174287a0e8e4fe/image.png){width="469" height="244"}

### What didn't go well
![image.png](../../uploads/9a611bc34a5df247970b4dae92141866/image.png){width="468" height="246"}

### What we should start doing
![image.png](../../uploads/5bbe207d24cb16105dc1a4f83ee7591d/image.png){width="466" height="351"}

## Sprint Refinement (Post-Mid Term Backlog)

| ID | User Story | Owner | SP | Priority | Card |
| :--- | :--- | :--- | :---: | :---: | :--- |
| **US-01** | Extração e Desacoplamento do Microsserviço de Busca (Porta 8081) | Marcus Cabral | 8 | Must Have | [#47](https://trello.com/c/qRmrdWfZ) |
| **US-02** | Indexação Assíncrona via Fila de Eventos (_Single-Writer_) | André Figueira | 5 | Must Have | [#48](https://trello.com/c/Pgal4gyv) |
| **US-03** | Resiliência da ACL com Circuit Breaker e Quarentena | Eduardo Nascimento | 5 | Should Have | [#49](https://trello.com/c/UONmKPbT) |
| **US-04** | Observabilidade e Métricas de OCR e Ingestão (Prometheus) | Rafael Macedo | 3 | Should Have | [#50](https://trello.com/c/6vQ9RtXi) |
| **US-05** | Validação em Modo Shadow e Comparação de Acurácia de OCR | Allisia França | 5 | Could Have | [#51](https://trello.com/c/LuGbjHwB) |
| **Total** | | | **26** | | |

## Next Sprint (Week 6)

- Record the 15-minute Capstone Mid Term demo video and tag the official release in `ocr` and `paperless`.
- Merge `feature/motor-ocr-real` into `develop`/`main`.
- Begin Search microservice extraction (Database-per-Service PoC and contract).
