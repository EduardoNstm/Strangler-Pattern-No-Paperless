# Software Development Agent Instructions

## Workspace
- Work exclusively within the current workspace directory.
- Use the local `SPEC.md` as the single source of technical requirements.
- Do not access other implementations or directories outside the workspace.

## Development Standards
- Follow the architecture, interfaces, contracts, and acceptance criteria defined in `SPEC.md`.
- Write clean, readable, maintainable, and modular code.
- Avoid unnecessary abstractions and dependencies.
- Do not modify `SPEC.md` or `AGENTS.md`.

## Execution Rules
- Execute only the task explicitly requested in the current prompt.
- Do not anticipate subsequent development stages.
- Do not execute destructive commands.
- Do not perform Git commits, pushes, or branch operations.
- Do not modify files outside the current workspace.

## Validation and Reporting
- Validate the implementation against the specification.
- Execute automated tests only when requested or required by the current task.
- Report actual execution results, errors, fixes, and limitations.
- Never claim successful execution without verification.