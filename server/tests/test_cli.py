from __future__ import annotations

import os
import signal
import socket
import subprocess
import sys
import time
from pathlib import Path

import httpx
import pytest

from contextos.cli import main as cli_main

SERVER_DIR = Path(__file__).resolve().parents[1]


@pytest.fixture(autouse=True)
def _restore_global_state(monkeypatch: pytest.MonkeyPatch):
    import contextos.memory.code_graph as cg_mod
    import contextos.storage.db as db_mod
    from contextos.config import settings

    orig_db_target = db_mod.db.get_target()
    monkeypatch.setattr(settings, "PROJECT_ROOT", settings.PROJECT_ROOT)
    monkeypatch.setattr(settings, "DATA_DIR", settings.DATA_DIR)
    monkeypatch.setattr(
        cg_mod.code_graph_indexer,
        "workspace_root",
        cg_mod.code_graph_indexer.workspace_root,
    )
    monkeypatch.delenv("CONTEXTOS_PROJECT_ROOT", raising=False)
    monkeypatch.delenv("CONTEXTOS_DATA_DIR", raising=False)
    yield
    db_mod.db.set_target(orig_db_target)


def _get_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def test_cli_doctor_valid_and_invalid_workspace(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    port = _get_free_port()
    rc_ok = cli_main(["doctor", "--workspace", str(tmp_path), "--port", str(port)])
    out_ok = capsys.readouterr().out
    assert rc_ok == 0
    assert "[OK] Workspace & path jail" in out_ok
    assert "[OK] SQLite FTS5 & WAL" in out_ok

    missing = tmp_path / "does_not_exist_xyz"
    rc_bad = cli_main(["doctor", "--workspace", str(missing), "--port", str(port)])
    out_bad = capsys.readouterr().out
    assert rc_bad != 0
    assert "[FAIL] Workspace & path jail" in out_bad
    assert "Remediation:" in out_bad


def test_cli_index_incremental_deterministic_counts(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    src = tmp_path / "app.py"
    src.write_text(
        "def greet(name: str) -> str:\n    return f'hi {name}'\n",
        encoding="utf-8",
    )

    rc1 = cli_main(["index", "--workspace", str(tmp_path)])
    out1 = capsys.readouterr().out
    assert rc1 == 0
    assert "scanned=1" in out1
    assert "indexed=1" in out1
    assert "skipped=0" in out1

    # Second run over unchanged workspace must deterministically skip unchanged files
    rc2 = cli_main(["index", "--workspace", str(tmp_path)])
    out2 = capsys.readouterr().out
    assert rc2 == 0
    assert "scanned=1" in out2
    assert "indexed=0" in out2
    assert "skipped=1" in out2


def test_cli_up_health_and_clean_signal_shutdown(tmp_path: Path) -> None:
    port = _get_free_port()
    cmd = [
        sys.executable,
        "-m",
        "contextos.cli",
        "up",
        "--workspace",
        str(tmp_path),
        "--host",
        "127.0.0.1",
        "--port",
        str(port),
        "--no-web",
    ]
    kwargs: dict[str, object] = {}
    if os.name == "nt":
        kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP

    proc = subprocess.Popen(
        cmd,
        cwd=str(SERVER_DIR),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        **kwargs,  # type: ignore[arg-type]
    )

    try:
        health_url = f"http://127.0.0.1:{port}/api/health"
        healthy = False
        deadline = time.monotonic() + 15.0
        while time.monotonic() < deadline:
            if proc.poll() is not None:
                break
            try:
                resp = httpx.get(health_url, timeout=1.0)
                if resp.status_code == 200 and resp.json().get("status") == "healthy":
                    healthy = True
                    break
            except Exception:
                time.sleep(0.2)

        assert healthy, f"Daemon failed to become healthy (exit={proc.poll()})"

        if os.name == "nt":
            proc.send_signal(signal.CTRL_BREAK_EVENT)
        else:
            proc.send_signal(signal.SIGTERM)

        exit_code = proc.wait(timeout=15.0)
        assert exit_code == 0
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5.0)

    db_file = tmp_path / ".contextos" / "contextos.db"
    assert db_file.exists()
    wal_file = tmp_path / ".contextos" / "contextos.db-wal"
    # Either removed or truncated to 0 bytes after clean WAL checkpoint
    assert not wal_file.exists() or wal_file.stat().st_size == 0


def test_import_linter_contracts_pass() -> None:
    from importlinter import cli as importlinter_cli

    exit_code = importlinter_cli.lint_imports(
        config_filename=str(SERVER_DIR / "pyproject.toml")
    )
    assert exit_code == 0
