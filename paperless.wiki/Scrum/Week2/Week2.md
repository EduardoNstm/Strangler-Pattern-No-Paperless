# Scrum - Week 2 Sprint Report

## 1. Overview & Objectives

During Week 2, the team focused on evaluating artificial intelligence tools to accelerate the Capstone project, establishing formal AI guidelines for future development phases, and implementing individual backend microservices with authenticated API access.

The main sprint goals achieved were:
1. Conducting a controlled empirical comparison between AI coding assistants (OpenAI Codex with GPT-6 Luna vs. Google Antigravity with Gemini Pro High) and a manual baseline implementation, applying Spec-Driven Development (SDD).
2. Establishing ethical, safe, and operational AI Guidelines (`AI-Guidelines.md`) integrated into the Paperless-ngx modernization workflow (specifically targeting OCR and Search module extractions).
3. Developing individual Webinar Management APIs in Node.js, Express, and TypeScript with API key header authentication, scoped authorization (`standard` and `admin`), database persistence, and automated testing.
4. Managing the sprint backlog and tracking deliveries through the project Trello board and versioning all artifacts in the GitLab Wiki.

---

## 2. Completed Activities & Deliverables

### 2.1 Activity 1: Comparative Analysis of AI Assistants in Software Development (Group)

- **Objective:** Evaluate the effectiveness, velocity, code clarity, and reliability of AI agents integrated directly into developer environments versus traditional manual development.
- **Test Subject:** Implementation of the `formatTicket(eventName, date)` module in Node.js with strict date validation (including leap year rules and ISO format validation).
- **Methodology (Spec-Driven Development):**
  - Prepared `SPEC.md` containing formal functional contracts, input/output schemas, error boundaries, and 15 validation test cases.
  - Prepared `AGENTS.md` enforcing behavioral guardrails, filesystem boundaries, and testing commands.
  - Executed identical 3-stage prompts across tools: Prompt 1 (Code Generation), Prompt 2 (Automated Testing with native `node:test` / `node:assert/strict`), and Prompt 3 (Documentation `README.md`).
- **Results Summary:**
  - **OpenAI Codex (GPT-6 Luna):** Completed in ~35 seconds. Produced concise, unified functions without superfluous abstractions; 100% quota retained.
  - **Google Antigravity (Gemini Pro High):** Completed in ~1 minute 35 seconds. Produced modular code with explicit helper functions and inline technical comments; 97% availability retained.
  - **Manual Baseline:** Took ~12 minutes 45 seconds. Identified human typo friction and demonstrated how AI reduces boilerplate while emphasizing that human review is essential.
  - Both AI solutions successfully passed 100% of the unit and edge-case tests.
- **Deliverable:** Fully documented in [`Laboratories/Lab2/Lab2-Atv1.md`](../../Laboratories/Lab2/Lab2-Atv1.md) with visual evidence under `Laboratories/Lab2/evidencias/`.

---

### 2.2 Activity 2: AI Integration Guidelines for Capstone (`AI-Guidelines.md`) (Group)

- **Objective:** Define where and how AI tools may be used across the Capstone lifecycle to accelerate modernization of Paperless-ngx without compromising critical thinking, security, or academic integrity.
- **Core Guidelines Established:**
  - **Selected Tools:** Gemini / Gemini CLI (planning, architectural mapping, documentation, test case design) and Codex (coding, refactoring, test suites, debugging).
  - **Phase Mapping:**
    - *Planning:* Supported legacy analysis, dependency discovery, and backlog grooming. Architectural decisions remain exclusively human-driven.
    - *Coding:* Assisted endpoint drafting, legacy module decomposition, and refactoring. Strict requirement: 100% human comprehension and code review before merging.
    - *Testing:* Test generation, edge case identification, synthetic fixture creation. Tests must be executed and validated against real code.
    - *Documentation:* Draft generation for READMEs, C4 descriptions, and ADRs. All content must be verified against actual implementation.
  - **Ethical Safeguards:** Transparent disclosure of AI usage, prevention of unauthorized data leaks, zero tolerance for fabricated data, and human accountability for all committed code.
- **Deliverable:** Fully documented in [`Laboratories/Lab2/Lab2-Atv2.md`](../../Laboratories/Lab2/Lab2-Atv2.md) and tracked on the repository.

---

### 2.3 Activity 3: Individual Webinar Management REST API (Individual)

- **Objective:** Build a robust, container-ready backend API in Node.js/TypeScript to manage webinar sessions and API keys, supporting role-based authorization via custom header tokens.
- **Specification:**
  - **Base URL:** `/webinar`
  - **Authentication:** Mandatory `api-key` header with two permission scopes:
    - `standard`: Read-only access to webinar sessions.
    - `admin`: Full administrative access to create, list, and delete sessions, and generate API keys.
  - **Endpoints:**
    1. `GET /health` — Service health and readiness check (public).
    2. `GET /sessions?accessToken=<token>` — Retrieve specific session details by token (`standard` or `admin`).
    3. `POST /sessions` — Create a new webinar session (`admin`).
    4. `GET /sessions` — List all sessions (`admin`).
    5. `DELETE /sessions/:sessionId` — Remove a session by ID (`admin`).
    6. `POST /apikeys` — Generate a new API key with defined scope (`admin`).
  - **Data Schema (`SessionData`):** Mandatory fields (`sessionId`, `accessCode`, `description`, `url`) and optional streaming/scene metadata (`video.hmsToken`, `scene.glb`, `scene.videoPanels`, `netcode.url`, `netcode.room`, `netcode.accessToken`).
  - **Requirements:** TypeScript configuration, linting (ESLint, Prettier), database connection (Cosmos DB or local MongoDB), `.env` handling (`PORT=3005`, `DB_URL`), concise `README.md`, and automated integration/unit tests.
- **Deliverables:** Each member independently delivered an end-to-end working repository with full test suites.

---

### 2.4 Sprint Tracking & Delivery Consolidation

- **Trello Board Management:** Maintained the *Paperless - Grupo 2* Kanban board, tracking cards across Backlog, A Fazer - Lab Semana 2, Em Andamento, Em Revisão, and Concluído.
- **Canvas Package Consolidation:** Consolidated group artifacts (Activity 1 report and evidence, Activity 2 AI guidelines, Activity 3 individual submissions, repository and Trello board links) for institutional submission.

---

## 3. Team Members & Individual Contributions

| Member | Sprint Role | Primary Activities | Status |
| :--- | :--- | :--- | :--- |
| **Allisia França** | Fullstack Developer | Antigravity/Gemini benchmarking, Wiki & Trello integration, Activity 3 API | Complete |
| **André Figueira** | Fullstack Developer | Git workflow management, Activity 1 Codex testing, Activity 3 API | Complete |
| **Eduardo Nascimento** | Fullstack Developer | Activity 1 SDD architecture, test harness coordination, Activity 3 API | Complete |
| **Marcus Cabral** | Fullstack Developer | Architectural compliance, Activity 1 validation, Activity 3 API | Complete |
| **Rafael Macedo** | Fullstack / Scrum Master | Scrum facilitation, Activity 2 leadership, Activity 1 evaluation, Activity 3 API | Complete |

### 3.1 Allisia França
- **Role:** Fullstack Developer
- **Sprint Contributions:**
  - Executed the benchmark tests for Google Antigravity (Gemini Pro High) in Activity 1, capturing prompt traces, execution times, and resource utilization metrics.
  - Formatted and organized evidence figures and markdown documentation in [`Laboratories/Lab2/Lab2-Atv1.md`](../../Laboratories/Lab2/Lab2-Atv1.md).
  - Participated in the formulation of the Capstone AI Guidelines (Activity 2).
  - Implemented the individual Activity 3 Webinar API with TypeScript, scoped authorization handlers, configuration loading via `.env`, and automated tests.
  - Integrated Trello MCP tooling and synchronized documentation across the GitLab Wiki.

### 3.2 André Figueira (Andre Gomes)
- **Role:** Fullstack Developer
- **Sprint Contributions:**
  - Maintained branch strategies and repository alignment on GitLab.
  - Conducted experimental testing for Activity 1 using OpenAI Codex in VS Code, analyzing execution speed and simplicity in date parsing logic.
  - Contributed to the comparative review of resource consumption and personal learning reflections.
  - Developed and verified the individual Activity 3 Webinar API, including session CRUD endpoints, scoped token authentication, and integration tests.

### 3.3 Eduardo Nascimento
- **Role:** Fullstack Developer
- **Sprint Contributions:**
  - Coordinated the Spec-Driven Development (SDD) approach for Activity 1, helping establish `SPEC.md` and `AGENTS.md` rules.
  - Evaluated native test automation using `node:test` and `node:assert/strict`, reviewing edge-case behavior (e.g., leap years and invalid calendar boundaries).
  - Authored reflections on balancing Clean Code principles versus over-engineering in AI-generated solutions.
  - Implemented the individual Activity 3 Webinar API with Node.js, Express, TypeScript, database persistence, and automated test execution.

### 3.4 Marcus Cabral
- **Role:** Fullstack Developer
- **Sprint Contributions:**
  - Reviewed architectural alignment between the Capstone C4 container model and AI usage guidelines for future microservices (OCR and Search).
  - Participated in Activity 1 test validation, analyzing prompt sensitivity and consistency of generated outputs.
  - Documented personal reflections on prompt precision and automated test verification.
  - Implemented the individual Activity 3 Webinar API, featuring endpoint routing, header-based security, database collections, and test scenarios.

### 3.5 Rafael Macedo
- **Role:** Fullstack / Scrum Master
- **Sprint Contributions:**
  - Led agile coordination for Week 2, managing deadlines and reviewing card transitions on Trello.
  - Spearheaded the structure and synthesis of Activity 2 (`AI-Guidelines.md`), defining guidelines for ethical use, risk control, and phase-by-phase application in the Capstone.
  - Participated in the Activity 1 evaluation session, analyzing prompt effectiveness and documenting personal reflections on AI-assisted testing.
  - Implemented the individual Activity 3 Webinar API in TypeScript/Express with MongoDB integration, API key authentication middleware, and automated route testing.

---

## 4. Next Steps for Week 3

1. **OCR Module Ingestion Flow Mapping:** Deep-dive analysis of `documents/consumer.py`, Celery tasks, and parser couplings in the legacy Paperless-ngx codebase.
2. **OCR Microservice Stack Selection (ADR 0001):** Comparative analysis of potential microservice stacks (e.g., Python/FastAPI vs. Node.js vs. Go) based on OCR engine compatibility (Tesseract, OCRmyPDF).
3. **IAM Architectural Mapping:** Map current Django session and REST token authentication to design the authorization bridge for the extracted OCR service.
