#!/usr/bin/env python3
"""
Local runner for executing the official A2A Technology Compatibility Kit (TCK)
against a live ephemeral ContextOS daemon backed by an isolated temp workspace.

Usage:
    A2A_TCK_DIR=/path/to/a2a-tck python scripts/run_a2a_tck.py --level must
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
from pathlib import Path

import httpx
import uvicorn

# Ensure `server/` is importable when run directly
SERVER_DIR = Path(__file__).resolve().parents[1]
if str(SERVER_DIR) not in sys.path:
    sys.path.insert(0, str(SERVER_DIR))

import contextos.analytics.engine as ana_mod
import contextos.api.routes as routes_mod
import contextos.memory.code_graph as cg_mod
import contextos.memory.engine as mem_mod
import contextos.runtime.supervisor as sup_mod
import contextos.storage.db as db_mod
from contextos.api.app import create_app
from contextos.config import settings
from contextos.storage.db import DatabaseManager
from contextos.workspace.file_editor_tool import FileEditorTool
from contextos.workspace.local import LocalWorkspace
from contextos.workspace.terminal_tool import TerminalTool


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _wait_for_health(base_url: str, timeout_s: float = 10.0) -> bool:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        try:
            resp = httpx.get(f"{base_url}/api/health", timeout=0.5)
            if resp.status_code == 200:
                return True
        except httpx.HTTPError:
            time.sleep(0.05)
            continue
    return False


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Run A2A TCK against a live ContextOS daemon."
    )
    parser.add_argument(
        "--level",
        default="must",
        choices=["must", "should", "all"],
        help="A2A TCK conformance level (default: must)",
    )
    parser.add_argument(
        "--output",
        default=str(SERVER_DIR / ".contextos" / "tck" / "compatibility.json"),
        help="Path to write compatibility.json summary",
    )
    parser.add_argument(
        "--tck-dir",
        default=os.environ.get("A2A_TCK_DIR", ""),
        help="Path to local a2a-tck checkout (or set A2A_TCK_DIR env var)",
    )
    args = parser.parse_args()

    tck_dir = Path(args.tck_dir).resolve() if args.tck_dir else None
    tck_script = (tck_dir / "run_tck.py") if tck_dir else None
    if tck_script is None or not tck_script.exists():
        print(
            "[A2A TCK] A2A_TCK_DIR is not configured or run_tck.py was not found. "
            "Set A2A_TCK_DIR=/path/to/a2a-tck to execute the official TCK.",
            file=sys.stderr,
        )
        return 2

    output_path = Path(args.output).resolve()
    output_path.parent.mkdir(parents=True, exist_ok=True)

    tmp_dir = Path(tempfile.mkdtemp(prefix="contextos_a2a_tck_"))
    ws_root = tmp_dir / "workspace"
    ws_root.mkdir(parents=True, exist_ok=True)
    db_file = tmp_dir / "tck.db"

    port = _find_free_port()
    host = "127.0.0.1"
    base_url = f"http://{host}:{port}"

    test_db = DatabaseManager(db_path=str(db_file))
    db_mod.db.set_target(test_db)
    sup_mod.db = test_db
    routes_mod.db = test_db
    mem_mod.db = test_db
    ana_mod.db = test_db

    settings.HOST = host
    settings.PORT = port
    settings.PROJECT_ROOT = ws_root
    cg_mod.code_graph_indexer.workspace_root = ws_root
    jailed_ws = LocalWorkspace(root_path=ws_root)
    sup_mod.agent_runtime.workspace = jailed_ws
    sup_mod.agent_runtime.file_editor = FileEditorTool(jailed_ws)
    sup_mod.agent_runtime.terminal = TerminalTool(jailed_ws.root_path)

    app = create_app()
    config = uvicorn.Config(app, host=host, port=port, log_level="warning")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()

    try:
        if not _wait_for_health(base_url):
            print(
                f"[A2A TCK] ContextOS daemon failed to start at {base_url}",
                file=sys.stderr,
            )
            return 1

        cmd = [
            sys.executable,
            str(tck_script),
            "--sut-host",
            base_url,
            "--level",
            args.level,
        ]
        print(f"[A2A TCK] Running: {' '.join(cmd)}")
        proc = subprocess.run(
            cmd,
            cwd=str(tck_dir),
            capture_output=True,
            text=True,
            check=False,
        )
        print(proc.stdout)
        if proc.stderr:
            print(proc.stderr, file=sys.stderr)

        report = {
            "sut_host": base_url,
            "level": args.level,
            "exit_code": proc.returncode,
            "passed": proc.returncode == 0,
            "stdout_tail": proc.stdout[-4000:],
            "stderr_tail": proc.stderr[-2000:],
        }
        output_path.write_text(json.dumps(report, indent=2), encoding="utf-8")
        print(f"[A2A TCK] Saved report to {output_path}")
        return proc.returncode
    finally:
        server.should_exit = True
        thread.join(timeout=5.0)
        shutil.rmtree(tmp_dir, ignore_errors=True)


if __name__ == "__main__":
    raise SystemExit(main())
