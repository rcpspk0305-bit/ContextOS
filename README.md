# ContextOS

ContextOS is a local-first persistent intelligence layer and operating daemon that enables coding agents to continue development across sessions and models using only the minimum relevant context required for each task.

## Key Capabilities
- **AIOS Web Control Center:** Desktop-first management dashboard for agent fleets, tasks, diffs, context budgets, and a 3D knowledge graph view.
- **Token-Aware Context Engine:** Strict 4-tier context hierarchy and deterministic token budgeting preventing context bloat.
- **Persistent Project & Graph Memory:** Semantic, episodic, architectural decision records (ADRs), knowledge/code graph memory with consolidation, and universal handoff envelopes.
- **Human Approval Gate:** Explicit controls for shell commands, file deletions, git pushes, and package management.
- **Model Context Protocol (MCP) & A2A Gateway:** Native MCP tools/resources for Antigravity (AGY), Codex, and external clients, plus an A2A protocol gateway (`/.well-known/agent-card.json`) for cross-agent handoffs.
- **Auditable Token Mathematics:** Provable metrics measuring candidate context vs. dispatched tokens, backed by a benchmark suite.

## Quick Start

### Server (`server/`)
```bash
cd server
pip install -e ".[test]"
uvicorn contextos.main:app --reload
```
Run server tests:
```bash
pytest -q
```

### Web Control Center (`web/`)
```bash
cd web
npm install
npm run dev
```
Run web tests and build:
```bash
npm test
npm run build
```

See [Local Setup](docs/LOCAL_SETUP.md) and [MCP Setup](docs/MCP_SETUP.md) for detailed configuration.

## Documentation
- [Final Architecture](docs/FINAL_ARCHITECTURE.md)
- [ContextOS Protocol](docs/CONTEXTOS_PROTOCOL.md)
- [Agent Integration](docs/AGENT_INTEGRATION.md)
- [Local Setup](docs/LOCAL_SETUP.md)
- [MCP Setup](docs/MCP_SETUP.md)
- [Security](docs/SECURITY.md)
- [Token Metrics](docs/TOKEN_METRICS.md)
- [Agent Guidelines](AGENTS.md)
- [Third-Party Open-Source Register](THIRD_PARTY_REUSE.md)

## License
ContextOS is open-source software licensed under the [Apache 2.0 License](LICENSE).

