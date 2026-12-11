"""Cross-platform thin CLI for ContextOS (`up`, `doctor`, `index`, `mcp`, `bench`)."""

from __future__ import annotations

import argparse
import importlib
import importlib.util
import json
import os
import signal
import socket
import sqlite3
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Sequence

from contextos.config import settings
from contextos.workspace.local import LocalWorkspace


def _resolve_workspace(workspace_arg: str | None) -> Path:
    raw = Path(workspace_arg).expanduser() if workspace_arg else Path.cwd()
    if not raw.exists():
        raise FileNotFoundError(f"Workspace path does not exist: {raw}")
    if not raw.is_dir():
        raise NotADirectoryError(f"Workspace path is not a directory: {raw}")
    resolved = raw.resolve()
    # Validate path-jailing boundary via LocalWorkspace
    ws = LocalWorkspace(root_path=resolved)
    ws.validate_path(".")
    return ws.root_path


def _bind_workspace(workspace_root: Path) -> None:
    """Point settings, storage DB, and code graph indexer at the target workspace."""
    import contextos.memory.code_graph as cg_mod
    import contextos.storage.db as db_mod

    settings.PROJECT_ROOT = workspace_root
    settings.DATA_DIR = workspace_root / ".contextos"
    os.environ["CONTEXTOS_PROJECT_ROOT"] = str(workspace_root)
    os.environ["CONTEXTOS_DATA_DIR"] = str(settings.DATA_DIR)

    db_mod.db.set_target(db_mod.DatabaseManager(db_path=settings.db_path))
    cg_mod.code_graph_indexer.workspace_root = workspace_root


def _checkpoint_sqlite(db_path: Path) -> None:
    """Flush and truncate SQLite WAL journal on shutdown so no lock files remain."""
    if not db_path.exists():
        return
    conn = sqlite3.connect(str(db_path))
    try:
        conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    finally:
        conn.close()


def _check_sqlite_capabilities(workspace_root: Path) -> tuple[bool, str]:
    """Verify SQLite WAL mode and FTS5 extension support."""
    try:
        mem = sqlite3.connect(":memory:")
        try:
            mem.execute("CREATE VIRTUAL TABLE _fts_probe USING fts5(content)")
            mem.execute("DROP TABLE _fts_probe")
        finally:
            mem.close()
    except sqlite3.Error as exc:
        return False, f"SQLite FTS5 unavailable: {exc}"

    try:
        with tempfile.TemporaryDirectory(dir=workspace_root) as tmp_dir:
            probe_db = Path(tmp_dir) / "wal_probe.db"
            conn = sqlite3.connect(str(probe_db))
            try:
                mode = str(conn.execute("PRAGMA journal_mode = WAL").fetchone()[0])
                conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
            finally:
                conn.close()
            if mode.lower() != "wal":
                return False, f"SQLite WAL mode unsupported (got '{mode}')"
    except OSError as exc:
        return False, f"Workspace not writable for SQLite WAL check: {exc}"
    except sqlite3.Error as exc:
        return False, f"SQLite WAL check failed: {exc}"

    return True, f"SQLite {sqlite3.sqlite_version} (FTS5 + WAL enabled)"


def _check_port_available(host: str, port: int) -> tuple[bool, str]:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind((host, port))
            return True, f"{host}:{port} available"
        except OSError as exc:
            return False, f"{host}:{port} unavailable ({exc})"


def cmd_doctor(args: argparse.Namespace) -> int:
    checks: list[tuple[str, bool, str, str]] = []

    py_ok = sys.version_info >= (3, 11)
    checks.append(
        (
            "Python version",
            py_ok,
            f"Python {sys.version.split()[0]}",
            "Install Python 3.11 or newer.",
        )
    )

    ws_root: Path | None = None
    try:
        ws_root = _resolve_workspace(args.workspace)
        ws_ok, ws_detail = True, str(ws_root)
    except (FileNotFoundError, NotADirectoryError, PermissionError, OSError) as exc:
        ws_ok, ws_detail = False, str(exc)
    checks.append(
        (
            "Workspace & path jail",
            ws_ok,
            ws_detail,
            "Pass a valid, existing directory via --workspace <path>.",
        )
    )

    if ws_root is not None:
        sq_ok, sq_detail = _check_sqlite_capabilities(ws_root)
    else:
        sq_ok, sq_detail = False, "Skipped (workspace invalid)"
    checks.append(
        (
            "SQLite FTS5 & WAL",
            sq_ok,
            sq_detail,
            "Ensure Python's sqlite3 is compiled with FTS5 and the workspace is writable.",
        )
    )

    port_ok, port_detail = _check_port_available(args.host, args.port)
    checks.append(
        (
            "Daemon port",
            port_ok,
            port_detail,
            f"Free port {args.port} or start with --port <other-port>.",
        )
    )

    for label, mod_name in (
        ("REST/WS adapter (FastAPI + Uvicorn)", "fastapi"),
        ("MCP adapter (FastMCP)", "mcp"),
        ("A2A adapter (contextos.a2a)", "contextos.a2a.router"),
    ):
        found = importlib.util.find_spec(mod_name) is not None
        checks.append(
            (
                label,
                found,
                "installed" if found else f"missing module '{mod_name}'",
                f"Run `pip install -e server` to install '{mod_name}'.",
            )
        )

    all_ok = True
    for name, ok, detail, fix in checks:
        status = "OK" if ok else "FAIL"
        print(f"[{status}] {name}: {detail}")
        if not ok:
            all_ok = False
            print(f"       Remediation: {fix}")

    return 0 if all_ok else 1


def cmd_up(args: argparse.Namespace) -> int:
    try:
        ws_root = _resolve_workspace(args.workspace)
    except (FileNotFoundError, NotADirectoryError, PermissionError, OSError) as exc:
        print(f"[ContextOS] Invalid workspace: {exc}", file=sys.stderr)
        return 1

    sq_ok, sq_detail = _check_sqlite_capabilities(ws_root)
    if not sq_ok:
        print(f"[ContextOS] SQLite preflight failed: {sq_detail}", file=sys.stderr)
        return 1

    _bind_workspace(ws_root)

    import uvicorn

    from contextos.api.app import create_app

    app = create_app(serve_web=not args.no_web)
    config = uvicorn.Config(
        app=app,
        host=args.host,
        port=args.port,
        log_level="info",
    )
    server = uvicorn.Server(config)

    # Handle Windows SIGBREAK alongside SIGINT/SIGTERM for clean teardown
    def _handle_shutdown(signum: int, _frame: Any) -> None:
        server.should_exit = True

    signal.signal(signal.SIGINT, _handle_shutdown)
    if hasattr(signal, "SIGTERM"):
        signal.signal(signal.SIGTERM, _handle_shutdown)
    if hasattr(signal, "SIGBREAK"):
        signal.signal(signal.SIGBREAK, _handle_shutdown)

    print(
        f"[ContextOS] Daemon listening on http://{args.host}:{args.port} "
        f"(workspace={ws_root})"
    )
    try:
        server.run()
    finally:
        _checkpoint_sqlite(settings.db_path)

    return 0


def cmd_index(args: argparse.Namespace) -> int:
    try:
        ws_root = _resolve_workspace(args.workspace)
    except (FileNotFoundError, NotADirectoryError, PermissionError, OSError) as exc:
        print(f"[ContextOS] Invalid workspace: {exc}", file=sys.stderr)
        return 1

    _bind_workspace(ws_root)

    from contextos.memory.code_graph import CodeGraphIndexer

    t0 = time.perf_counter()
    indexer = CodeGraphIndexer(workspace_root=ws_root)
    stats = indexer.index_workspace()
    elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
    _checkpoint_sqlite(settings.db_path)

    print(
        f"[ContextOS Index] workspace={stats['workspace_root']} "
        f"scanned={stats['files_scanned']} indexed={stats['files_indexed']} "
        f"skipped={stats['files_skipped_unchanged']} "
        f"symbols={stats['symbols_upserted']} edges_closed={stats['edges_closed']} "
        f"elapsed_ms={elapsed_ms}"
    )
    return 0


def cmd_mcp(args: argparse.Namespace) -> int:
    try:
        ws_root = _resolve_workspace(args.workspace)
    except (FileNotFoundError, NotADirectoryError, PermissionError, OSError) as exc:
        print(f"[ContextOS] Invalid workspace: {exc}", file=sys.stderr)
        return 1

    _bind_workspace(ws_root)

    from contextos.mcp.server import mcp_server

    try:
        mcp_server.run(transport="stdio")
    finally:
        _checkpoint_sqlite(settings.db_path)
    return 0


def cmd_bench(args: argparse.Namespace) -> int:
    import asyncio

    server_dir = Path(__file__).resolve().parents[1]
    bench_file = server_dir / "benchmarks" / "benchmark_token_savings.py"
    if not bench_file.is_file():
        print(
            f"[ContextOS Bench] Benchmark script not found at {bench_file}",
            file=sys.stderr,
        )
        return 1

    if str(server_dir) not in sys.path:
        sys.path.insert(0, str(server_dir))

    bench_mod = importlib.import_module("benchmarks.benchmark_token_savings")
    report: dict[str, Any] = asyncio.run(
        bench_mod.run_benchmark(iterations=args.iterations)
    )
    markdown: str = bench_mod.render_markdown_report(report)

    if args.output_json:
        out_json = Path(args.output_json)
        out_json.parent.mkdir(parents=True, exist_ok=True)
        out_json.write_text(json.dumps(report, indent=2), encoding="utf-8")

    if args.output_md:
        out_md = Path(args.output_md)
        out_md.parent.mkdir(parents=True, exist_ok=True)
        out_md.write_text(markdown, encoding="utf-8")

    print(markdown)
    return 0 if report.get("all_hashes_deterministic") else 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="contextos",
        description="ContextOS — Local-first AI Operating Layer & Context Broker",
    )
    sub = parser.add_subparsers(dest="command", required=True)

    p_up = sub.add_parser("up", help="Start the local ContextOS daemon")
    p_up.add_argument("--workspace", default=None, help="Target workspace directory")
    p_up.add_argument(
        "--host", default="127.0.0.1", help="Bind host (default: 127.0.0.1)"
    )
    p_up.add_argument(
        "--port", type=int, default=8765, help="Bind port (default: 8765)"
    )
    p_up.add_argument(
        "--no-web",
        action="store_true",
        help="Disable serving built web/dist static assets",
    )
    p_up.set_defaults(func=cmd_up)

    p_doc = sub.add_parser(
        "doctor", help="Verify local environment and workspace health"
    )
    p_doc.add_argument("--workspace", default=None, help="Target workspace directory")
    p_doc.add_argument("--host", default="127.0.0.1", help="Host to probe")
    p_doc.add_argument("--port", type=int, default=8765, help="Port to probe")
    p_doc.set_defaults(func=cmd_doctor)

    p_idx = sub.add_parser("index", help="Run incremental code-graph indexing")
    p_idx.add_argument("--workspace", default=None, help="Target workspace directory")
    p_idx.set_defaults(func=cmd_index)

    p_mcp = sub.add_parser(
        "mcp", help="Launch FastMCP stdio server for IDE/agent clients"
    )
    p_mcp.add_argument("--workspace", default=None, help="Target workspace directory")
    p_mcp.set_defaults(func=cmd_mcp)

    p_bench = sub.add_parser("bench", help="Run deterministic token-savings benchmark")
    p_bench.add_argument(
        "--iterations", type=int, default=5, help="Iterations per task (default: 5)"
    )
    p_bench.add_argument(
        "--output-json", default="", help="Optional path to write JSON report"
    )
    p_bench.add_argument(
        "--output-md", default="", help="Optional path to write Markdown report"
    )
    p_bench.set_defaults(func=cmd_bench)

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return int(args.func(args))


if __name__ == "__main__":
    raise SystemExit(main())
