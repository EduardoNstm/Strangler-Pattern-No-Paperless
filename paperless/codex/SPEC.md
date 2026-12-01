# Ticket Formatter — Software Specification

**Version:** 1.0.0  
**Methodology:** Spec-Driven Development (SDD)  
**Status:** Ready for Implementation

## 1. Overview

Ticket Formatter is a lightweight JavaScript module responsible for generating standardized ticket descriptions from event names and dates.

The implementation must prioritize correctness, input validation, predictable behavior, readability, and separation of responsibilities.

The application operates locally and does not require a web server, database, or external API.

## 2. Technology Stack

| Component | Specification |
|---|---|
| Language | JavaScript (ES2022) |
| Runtime | Node.js 20+ |
| Module system | CommonJS |
| Testing | node:test + node:assert/strict |
| Package manager | npm |
| External dependencies | None |

## 3. Project Architecture

The implementation must follow this directory structure:

```text
workspace/
├── AGENTS.md
├── SPEC.md
├── package.json
├── src/
│   ├── ticket.js
│   └── validators.js
├── tests/
│   └── ticket.test.js
└── README.md
```

### 3.1 Module Responsibilities

**src/ticket.js**

Contains the public `formatTicket()` function.

Responsibilities:
- Coordinate input validation.
- Receive normalized values from validators.
- Construct the final formatted string.
- Propagate validation errors without modification.

**src/validators.js**

Contains independent input validation functions.

Responsibilities:
- Validate event names.
- Normalize valid event names.
- Validate date formats.
- Verify calendar-valid dates.
- Return validated values or throw defined errors.

**tests/ticket.test.js**

Contains automated tests covering the public function and its expected behavior.

**package.json**

Provides project metadata and an npm script for test execution.

**README.md**

Contains a short project description, installation requirements, execution instructions, and testing instructions.

## 4. Functional Requirements

### FR-001 — Ticket Formatting

**Function:** `formatTicket(eventName, date)`

Parameters:
- `eventName`: string
- `date`: string in ISO-like `YYYY-MM-DD` format

Return type: `string`

Expected output:

`Ticket: <eventName> | Date: <date>`

The function must:
1. Validate the event name.
2. Validate the event date.
3. Format the validated values.
4. Return the resulting string.

Validation must occur in that order. If both arguments are invalid, the event name error takes precedence.

### FR-002 — Event Name Validation

**Function:** `validateEventName(value)`

Rules:
- Accept only string values.
- Remove leading and trailing whitespace using `trim()`.
- Reject empty or whitespace-only strings.
- Preserve original capitalization.
- Preserve whitespace between words.
- Return the normalized string.

Errors:

| Condition | Error |
|---|---|
| Non-string value | `TypeError("Event name must be a string")` |
| Empty or whitespace-only value | `Error("Event name cannot be empty")` |

### FR-003 — Event Date Validation

**Function:** `validateEventDate(value)`

Rules:
- Accept only string values.
- Require exactly the `YYYY-MM-DD` format.
- Reject missing or additional characters.
- Accept years from `0001` through `9999`.
- Validate the actual number of days in each month.
- Support leap years according to the Gregorian calendar.
- Reject impossible calendar dates.
- Do not automatically correct invalid dates.
- Return the original validated date string.

Leap-year rules:
- Years divisible by 400 are leap years.
- Years divisible by 100 but not 400 are not leap years.
- Other years divisible by 4 are leap years.

Errors:

| Condition | Error |
|---|---|
| Non-string value | `TypeError("Event date must be a string")` |
| Incorrect format | `Error("Event date must follow YYYY-MM-DD")` |
| Impossible date or out-of-range year | `Error("Event date is invalid")` |

## 5. Public and Internal Interfaces

### Public Interface

`formatTicket(eventName, date): string`

Location: `src/ticket.js`

Export using CommonJS:

`module.exports = { formatTicket };`

### Validation Interfaces

`validateEventName(value): string`

`validateEventDate(value): string`

Location: `src/validators.js`

Export using CommonJS:

`module.exports = { validateEventName, validateEventDate };`

The formatting module must import the validation functions from the validators module.

## 6. Behavioral Examples

| ID | Input | Expected result |
|---|---|---|
| AC-01 | `"Rock Festival", "2026-11-20"` | `Ticket: Rock Festival \| Date: 2026-11-20` |
| AC-02 | `"  Tech Conference  ", "2026-10-10"` | `Ticket: Tech Conference \| Date: 2026-10-10` |
| AC-03 | `"", "2026-11-20"` | Event name empty error |
| AC-04 | `"   ", "2026-11-20"` | Event name empty error |
| AC-05 | `123, "2026-11-20"` | Event name type error |
| AC-06 | `"Concert", "20/11/2026"` | Date format error |
| AC-07 | `"Concert", "2026-02-30"` | Invalid date error |
| AC-08 | `"Concert", "2024-02-29"` | Valid formatted ticket |
| AC-09 | `"Concert", "2025-02-29"` | Invalid date error |
| AC-10 | `"Concert", null` | Date type error |
| AC-11 | `"Concert", "0000-01-01"` | Invalid date error |
| AC-12 | `"Concert", "2000-02-29"` | Valid formatted ticket |
| AC-13 | `"Concert", "1900-02-29"` | Invalid date error |

For invalid cases, the thrown error type and message must match Section 4.

These acceptance criteria define the expected behavior. They do not require one automated test per scenario.

## 7. Non-Functional Requirements

### NFR-001 — Maintainability

- Follow the Single Responsibility Principle.
- Use descriptive function and variable names.
- Avoid unnecessary abstractions.
- Keep validation logic separate from formatting logic.

### NFR-002 — Reliability

- Invalid inputs must produce predictable errors.
- The implementation must not silently convert input types.
- Date validation must not depend on the system's local timezone.

### NFR-003 — Determinism

The same inputs must always produce the same result or error.

Functions must not depend on external mutable state.

### NFR-004 — Compatibility

The project must execute on Node.js 20 or later without third-party libraries.

### NFR-005 — Testability

- Public behavior must be verifiable through automated tests.
- Tests must run using `npm test`.
- Tests must not depend on network access, external APIs, or databases.

## 8. Package Configuration

The `package.json` must:

- Define a project name and version.
- Use CommonJS.
- Specify Node.js 20 or later.
- Provide the command `"test": "node --test"`.
- Contain no external dependencies or development dependencies.

## 9. Documentation Requirements

The `README.md` must contain:

- Project description.
- Prerequisites and installation instructions.
- Instructions to execute or invoke the function.
- Instructions to execute automated tests.

Documentation must be brief and technically accurate.

## 10. Implementation Constraints

- Do not implement an HTTP API.
- Do not implement a graphical interface.
- Do not create a database.
- Do not use external dependencies.
- Do not introduce unrelated functionality.
- Do not modify the specification.
- Do not access or modify files outside the current workspace.
- Do not perform Git commits or pushes.

## 11. Acceptance Criteria

An implementation is considered compliant when:

1. The project follows the prescribed architecture.
2. Public function signatures match the specification.
3. Output formatting matches the required contract.
4. Input validation handles valid and invalid scenarios correctly.
5. Error types and messages match the defined contracts.
6. Automated tests execute successfully.
7. The project runs without external dependencies.
8. Documentation describes the actual implementation.
9. No unrelated features have been introduced.

## 12. Development Stages

The implementation process is divided into three independent stages.

**Stage 1 — Implementation**

Create the application source code and required package configuration according to this specification.

**Stage 2 — Automated Testing**

Create automated tests using the Node.js native testing framework. At minimum, cover one valid and one invalid case.

**Stage 3 — Documentation**

Create the README using the implementation and commands available in the current workspace.

Each stage must begin only when explicitly requested by the corresponding development prompt.

## 13. Specification Governance

This document is the authoritative source for implementation requirements.

Any inconsistencies between generated code and this specification must be identified and reported.

The specification must remain identical across all AI-assisted implementations to ensure a controlled comparison.

**End of Specification — v1.0.0**