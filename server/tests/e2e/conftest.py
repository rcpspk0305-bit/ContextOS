from __future__ import annotations

import json
import socket
import threading
import time
from collections.abc import Generator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx
import pytest
import uvicorn
from fastapi import FastAPI
from mcp.shared.memory import create_connected_server_and_client_session

import contextos.analytics.engine as ana_mod
import contextos.api.routes as routes_mod
import contextos.memory.code_graph as cg_mod
import contextos.memory.engine as mem_mod
import contextos.runtime.supervisor as sup_mod
import contextos.storage.db as db_mod
from contextos.api.app import create_app
from contextos.config import settings
from contextos.mcp.server import create_mcp_server
from contextos.storage.db import DatabaseManager
from contextos.workspace.file_editor_tool import FileEditorTool
from contextos.workspace.local import LocalWorkspace
from contextos.workspace.terminal_tool import TerminalTool


def populate_fixture_workspace(root: Path) -> None:
    """Populate a realistic multi-file Python + TypeScript fixture repo inside `root`."""
    (root / "auth").mkdir(parents=True, exist_ok=True)
    (root / "api").mkdir(parents=True, exist_ok=True)
    (root / "web").mkdir(parents=True, exist_ok=True)

    (root / "auth" / "__init__.py").write_text("", encoding="utf-8")
    (root / "auth" / "token_store.py").write_text(
        '''"""Public key and revocation store for JWT verification."""

from __future__ import annotations


def load_public_key(key_id: str) -> str:
    """Load PEM-encoded public key by key_id."""
    return f"-----BEGIN PUBLIC KEY-----\\n{key_id}\\n-----END PUBLIC KEY-----"


def is_revoked(token_id: str) -> bool:
    """Check whether a token identifier has been revoked."""
    return token_id.startswith("rev_")
''',
        encoding="utf-8",
    )

    (root / "auth" / "jwt_validator.py").write_text(
        '''"""JWT signature and expiration verification."""

from __future__ import annotations

from auth.token_store import is_revoked, load_public_key


def verify_jwt(token: str, leeway_seconds: int = 30) -> dict[str, str]:
    """Verify JWT signature, revocation status, and clock-skew leeway."""
    key = load_public_key("primary")
    if not token or is_revoked(token):
        raise ValueError("Token is invalid or revoked")
    return {"sub": "user_1", "key_loaded": str(bool(key)), "leeway": str(leeway_seconds)}


def rotate_signing_key(new_key_id: str) -> str:
    """Rotate active verification key."""
    return load_public_key(new_key_id)
''',
        encoding="utf-8",
    )

    (root / "api" / "__init__.py").write_text("", encoding="utf-8")
    (root / "api" / "middleware.py").write_text(
        '''"""HTTP authentication middleware."""

from __future__ import annotations

from auth.jwt_validator import verify_jwt


def authenticate_request(auth_header: str) -> dict[str, str]:
    """Extract bearer token and delegate to verify_jwt."""
    token = auth_header.replace("Bearer ", "").strip()
    return verify_jwt(token)
''',
        encoding="utf-8",
    )

    (root / "web" / "authClient.ts").write_text(
        """export interface AuthSession {
  userId: string;
  expiresAt: string;
}

export function validateSessionToken(token: string): boolean {
  return token.length > 10;
}

export async function refreshAccessToken(session: AuthSession): Promise<string> {
  return `refreshed_${session.userId}`;
}
""",
        encoding="utf-8",
    )

    (root / "web" / "apiClient.ts").write_text(
        """import { AuthSession, validateSessionToken } from './authClient';

export async function fetchProtectedResource(token: string, session: AuthSession): Promise<string> {
  if (!validateSessionToken(token)) {
    throw new Error('Invalid token');
  }
  return `ok:${session.userId}`;
}
""",
        encoding="utf-8",
    )


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


@dataclass
class E2EEnvironment:
    workspace_root: Path
    db: DatabaseManager
    app: FastAPI
    mcp_server: Any

    async def call_mcp(
        self, tool_name: str, arguments: dict[str, Any] | None = None
    ) -> Any:
        """Invoke a ContextOS MCP tool over a real in-memory MCP ClientSession."""
        async with create_connected_server_and_client_session(
            self.mcp_server._mcp_server
        ) as session:
            result = await session.call_tool(tool_name, arguments or {})
            assert not result.isError, (
                f"MCP tool '{tool_name}' failed: {result.content}"
            )
            if result.content:
                raw_text = getattr(result.content[0], "text", "")
                if raw_text:
                    try:
                        return json.loads(raw_text)
                    except json.JSONDecodeError:
                        return raw_text
            return None

    async def list_mcp_tools(self) -> list[Any]:
        """List all registered MCP tools and input schemas through a real MCP ClientSession."""
        async with create_connected_server_and_client_session(
            self.mcp_server._mcp_server
        ) as session:
            resp = await session.list_tools()
            return list(resp.tools)


@pytest.fixture
def e2e_env(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> Generator[E2EEnvironment, None, None]:
    """
    Isolated per-test temp workspace + temp SQLite WAL DB + real FastAPI app + real FastMCP server.
    Restores all global singletons cleanly on teardown so no stray .db/.db-wal files remain.
    """
    ws_root = (tmp_path / "workspace").resolve()
    ws_root.mkdir(parents=True, exist_ok=True)
    populate_fixture_workspace(ws_root)

    db_file = tmp_path / "e2e_contextos.db"
    test_db = DatabaseManager(db_path=str(db_file))

    orig_target = db_mod.db.get_target()
    orig_sup_db = getattr(sup_mod, "db", None)
    orig_routes_db = getattr(routes_mod, "db", None)
    orig_mem_db = getattr(mem_mod, "db", None)
    orig_ana_db = getattr(ana_mod, "db", None)

    orig_ws_root = cg_mod.code_graph_indexer.workspace_root
    orig_rt_ws = sup_mod.agent_runtime.workspace
    orig_rt_fe = sup_mod.agent_runtime.file_editor
    orig_rt_term = sup_mod.agent_runtime.terminal

    # Redirect DB proxy and module references
    db_mod.db.set_target(test_db)
    sup_mod.db = test_db
    routes_mod.db = test_db
    mem_mod.db = test_db
    ana_mod.db = test_db

    # Redirect jailed workspace root across config, code graph indexer, and runtime
    monkeypatch.setattr(settings, "PROJECT_ROOT", ws_root)
    cg_mod.code_graph_indexer.workspace_root = ws_root
    jailed_ws = LocalWorkspace(root_path=ws_root)
    sup_mod.agent_runtime.workspace = jailed_ws
    sup_mod.agent_runtime.file_editor = FileEditorTool(jailed_ws)
    sup_mod.agent_runtime.terminal = TerminalTool(jailed_ws.root_path)

    app = create_app()
    mcp_srv = create_mcp_server()

    try:
        yield E2EEnvironment(
            workspace_root=ws_root,
            db=test_db,
            app=app,
            mcp_server=mcp_srv,
        )
    finally:
        db_mod.db.set_target(orig_target)
        if orig_sup_db is not None:
            sup_mod.db = orig_sup_db
        if orig_routes_db is not None:
            routes_mod.db = orig_routes_db
        if orig_mem_db is not None:
            mem_mod.db = orig_mem_db
        if orig_ana_db is not None:
            ana_mod.db = orig_ana_db

        cg_mod.code_graph_indexer.workspace_root = orig_ws_root
        sup_mod.agent_runtime.workspace = orig_rt_ws
        sup_mod.agent_runtime.file_editor = orig_rt_fe
        sup_mod.agent_runtime.terminal = orig_rt_term


@dataclass
class LiveServerHandle:
    host: str
    port: int
    base_url: str
    ws_url: str
    env: E2EEnvironment


@pytest.fixture
def live_server(
    e2e_env: E2EEnvironment, monkeypatch: pytest.MonkeyPatch
) -> Generator[LiveServerHandle, None, None]:
    """Boot a real Uvicorn daemon on an ephemeral port backed by `e2e_env`."""
    port = _find_free_port()
    host = "127.0.0.1"
    monkeypatch.setattr(settings, "HOST", host)
    monkeypatch.setattr(settings, "PORT", port)

    config = uvicorn.Config(
        e2e_env.app,
        host=host,
        port=port,
        log_level="error",
        ws="websockets",
    )
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()

    base_url = f"http://{host}:{port}"
    ws_url = f"ws://{host}:{port}/ws/events"

    # Wait until daemon responds to /api/health
    deadline = time.monotonic() + 10.0
    ready = False
    while time.monotonic() < deadline:
        try:
            resp = httpx.get(f"{base_url}/api/health", timeout=0.5)
            if resp.status_code == 200:
                ready = True
                break
        except httpx.HTTPError:
            time.sleep(0.05)
            continue

    if not ready:
        server.should_exit = True
        thread.join(timeout=3.0)
        raise RuntimeError(f"Live ContextOS daemon failed to start on {base_url}")

    try:
        yield LiveServerHandle(
            host=host,
            port=port,
            base_url=base_url,
            ws_url=ws_url,
            env=e2e_env,
        )
    finally:
        server.should_exit = True
        thread.join(timeout=5.0)
