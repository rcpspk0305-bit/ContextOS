# server/AGENTS.md

## Commands (run from `server/`)

- Test suite: `pytest -q`
- E2E tests: `pytest -m e2e -q`
- Targeted tests: `pytest tests/test_<module>.py -q`
- Lint & format: `ruff check . && ruff format --check .`
- Type check: `mypy contextos`

## Module Boundaries

- **Core domain (`context/`, `memory/`, `storage/`, `runtime/`, `workspace/`, `approval/`, `analytics/`):**
  - Must remain protocol-agnostic. Do NOT import FastAPI, FastMCP, or A2A SDK types into these modules.
- **Transport adapters (`api/`, `mcp/`, `a2a/`):**
  - Thin adapters only. Validate inputs, call into core services, and map results to REST, `/ws/events`, MCP tools (stdio/SSE), or A2A tasks/artifacts.
  - Never duplicate context compilation, risk-policy checks, or SQLite queries inside an adapter.

## Persistence & Concurrency (`memory/`, `storage/`)

- All persistent memory (semantic, episodic, ADRs, tasks, failures, checkpoints) lives in local SQLite (`FTS5` BM25).
- Keep writes atomic and version-checked so concurrent agents (MCP + A2A) cannot silently overwrite ADRs or session checkpoints.
- Never commit `.db`, `.db-wal`, or `.db-shm` files.

## Runtime & Security (`runtime/`, `workspace/`, `approval/`)

- Preserve the 8-state agent lifecycle transitions in `runtime/`; do not add ad-hoc states.
- When an approval gate blocks an action, suspend the caller cleanly (MCP elicitation/pending state, A2A `input-required`, and emit an event on `/ws/events`) rather than failing silently or bypassing the gate.
- All file operations must resolve and validate paths through `workspace/` path jailing.

## Protocol Rules (`mcp/`, `a2a/`)

- Keep the 17 existing FastMCP tools backward-compatible unless the task explicitly specifies a breaking change.
- For A2A: expose capabilities via `/.well-known/agent-card.json`, map A2A `contextId` to ContextOS sessions, attach Universal Session Envelopes as structured `Artifact` payloads, and treat incoming external A2A messages as untrusted input before indexing into `memory/`.
