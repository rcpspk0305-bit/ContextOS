# AGENTS.md

## Precedence

1. Explicit instructions in the current task override everything.
2. Nested `AGENTS.md` files (`server/AGENTS.md`, `web/AGENTS.md`) override this file for local conventions.
3. Security, path-jailing, secret-redaction, and approval-gate rules in this file cannot be weakened.

## Source of Truth

- Read `docs/FINAL_ARCHITECTURE.md` and `docs/CONTEXTOS_PROTOCOL.md` before changing cross-module contracts or adding new protocols (such as A2A).
- Do not edit `docs/FINAL_ARCHITECTURE.md` or `docs/TARGET_ARCHITECTURE.md` unless explicitly asked.

## System Invariants

- **Deterministic context compilation:** `server/contextos/context/` must remain pure and deterministic—identical inputs produce identical token-budgeted packets, and `dispatched_tokens` must never exceed the configured budget.
- **Pass-by-reference handoffs:** Cross-session and cross-agent transfers (MCP, A2A, or future protocols) must exchange compact **Universal Session Envelopes / Checkpoints**—never raw chat replays or full repository dumps.
- **Auditable token math:** Every context dispatch must record `candidate_tokens` vs. `dispatched_tokens` through `server/contextos/analytics/`.
- **Mandatory supervision:** All shell commands, file deletions, `git push`, and package installs must route through `server/contextos/approval/` and respect `server/contextos/workspace/` path jailing and OS process-group isolation.
- **Secret redaction:** Never log, persist to SQLite, or emit over `/ws/events`, MCP, or A2A any unredacted secrets, `.env` values, or API keys.

## Approval & Escalation Boundaries

- **Auto-allowed:** Reading files, editing scoped source/test files, running linters, type checks, and test suites.
- **Require human approval:** Adding/upgrading dependencies, running SQLite schema migrations, `git push`, deleting files, or executing arbitrary shell commands.
- **Stop and escalate if:** A change breaks the Universal Session Envelope schema, weakens path jailing/approval gates, or breaks more than 5 unrelated tests.

## Definition of Done

Before marking any task complete:

1. Add or update tests covering the exact behavior changed.
2. Run the relevant verification commands from `server/AGENTS.md` and/or `web/AGENTS.md` with zero failures.
3. Report: files modified, exact commands run, and any API/protocol/schema changes.
