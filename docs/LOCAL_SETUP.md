# ContextOS — Local Installation & Operator Runbook

This guide covers bootstrapping the ContextOS AI operating daemon, running automated test suites, launching the Model Context Protocol (MCP) server, and mounting the Web Control Center.

---

## 1. Prerequisites

- **Python:** 3.10 or higher (Tested and certified on Python 3.14).
- **Node.js:** v18.0.0 or higher (Tested on Node.js v24.19.0).
- **Package Managers:** `pip` and `npm`.
- **Operating System:** Windows 10/11, macOS, or Linux.

---

## 2. Repository Layout

```text
ContextOS/
├── server/                 # Python Backend (Daemon, MCP Server, Runtime, Memory)
│   ├── contextos/          # Core package
│   │   ├── api/            # FastAPI REST & WebSocket endpoints
│   │   ├── approval/       # Human-in-the-loop risk policy engine
│   │   ├── context/        # 4-tier token budgeted context compiler & AST compressor
│   │   ├── mcp/            # FastMCP server exposing 17 core tools
│   │   ├── memory/         # Persistent memory engine with SQLite FTS5 BM25
│   │   ├── models/         # Pydantic v2 schemas
│   │   ├── runtime/        # Process supervisor and event bus
│   │   └── storage/        # Database manager & migrations
│   ├── tests/              # 35 automated pytest unit & integration tests
│   └── scripts/            # Cross-agent simulation and bench tools
├── web/                    # Desktop-first React 19 + Vite Web Control Center
│   ├── src/                # UI components, pages, hooks, and types
│   └── scripts/            # Playwright screenshot automation
├── docs/                   # Architecture, Security, Protocol, and Setup specs
├── reports/                # Handoff verification and performance reports
└── artifacts/              # E2E test screenshots and run artifacts
```

---

## 3. Backend Daemon & `contextos` CLI Setup

### 3.1 Install Editable Package & CLI

**Windows PowerShell:**
```powershell
cd server
python -m pip install -e ".[test,dev]"
```

**macOS / Linux:**
```bash
cd server
python3 -m pip install -e ".[test,dev]"
```

### 3.2 Verify Environment (`contextos doctor`)

**Windows PowerShell:**
```powershell
contextos doctor --workspace .
```

**macOS / Linux:**
```bash
contextos doctor --workspace .
```

### 3.3 Launch the Local Daemon (`contextos up`)

Starts the FastAPI REST API, `/ws/events`, `/a2a` & `/.well-known/agent-card.json`, and serves `web/dist` when built (pass `--no-web` for API-only mode). Press `Ctrl+C` for clean shutdown and SQLite WAL checkpointing.

**Windows PowerShell:**
```powershell
contextos up --workspace . --host 127.0.0.1 --port 8765
```

**macOS / Linux:**
```bash
contextos up --workspace . --host 127.0.0.1 --port 8765
```

### 3.4 Launch MCP Server in Stdio Mode (`contextos mcp`)

Connect Antigravity (AGY), Codex, Cursor, or Claude Desktop directly to the workspace:

**Windows PowerShell:**
```powershell
contextos mcp --workspace C:\path\to\your\repo
```

**macOS / Linux:**
```bash
contextos mcp --workspace /path/to/your/repo
```

### 3.5 Index Workspace & Run Benchmarks
```bash
contextos index --workspace .
contextos bench --output-json benchmark-report.json --output-md benchmark-report.md
```

### 3.6 Run Automated Backend Quality & Tests
```bash
cd server
ruff check . && ruff format --check . && mypy contextos && lint-imports && pytest -q
```

---

## 4. Web Control Center Setup

### 4.1 Install Node Dependencies
```bash
cd web
npm install
```

### 4.2 Start Development Server
```bash
npm run dev
# Server mounts at http://127.0.0.1:3000
```

### 4.3 Build for Production & Preview
```bash
npm run build
npm run preview -- --port 3000 --host 127.0.0.1
```

---

## 5. Running Cross-Agent Handoff Verification

To run the end-to-end simulation testing cross-agent handoff between Codex (Session A) and Antigravity (Session B) with zero turn replay:

```bash
cd server
python -m scripts.run_handoff_test
```
Reports and token telemetry will be generated in `reports/handoff-test/`.
