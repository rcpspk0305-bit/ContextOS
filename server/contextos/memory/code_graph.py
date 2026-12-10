from __future__ import annotations

import ast
import hashlib
import os
import re
from pathlib import Path
from typing import Any

import contextos.storage.db as db_mod
from contextos.config import settings
from contextos.context.compressor import ast_compressor
from contextos.memory.knowledge_graph import knowledge_graph
from contextos.models.graph import (
    KGNode,
    KGNodeKind,
    KGNodeStatus,
    KGRelation,
    utc_now_iso,
)
from contextos.workspace.local import LocalWorkspace

IGNORED_DIRS: frozenset[str] = frozenset(
    {
        ".git",
        "node_modules",
        ".venv",
        "venv",
        "__pycache__",
        "dist",
        "build",
        ".pytest_cache",
        ".mypy_cache",
        ".gemini",
    }
)

SUPPORTED_EXTENSIONS: frozenset[str] = frozenset({".py", ".ts", ".tsx", ".js", ".jsx"})

_TS_IMPORT_RE = re.compile(
    r"""(?:import\s+.*?\s+from\s+|import\s+|require\s*\(\s*)['"]([^'"]+)['"]"""
)
_TS_SYMBOL_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("interface", re.compile(r"export\s+interface\s+(\w+)")),
    ("type", re.compile(r"export\s+type\s+(\w+)")),
    ("class", re.compile(r"(?:export\s+)?(?:default\s+)?class\s+(\w+)")),
    (
        "function",
        re.compile(r"(?:export\s+)?(?:async\s+)?function\s+(\w+)\s*\(([^)]*)\)"),
    ),
    (
        "function",
        re.compile(
            r"export\s+const\s+(\w+)\s*(?::\s*[^=]+)?=\s*(?:async\s*)?\(([^)]*)\)\s*(?::\s*[^=]+)?=>"
        ),
    ),
)


class CodeGraphIndexer:
    """
    Deterministic AST / symbol code graph indexer.
    - Zero LLM calls: uses Python `ast` + TypeScript/JS structural extraction.
    - Enforces `workspace/` path jailing via `LocalWorkspace.validate_path`.
    - Incremental indexing keyed by SHA-256 content hash.
    - Bi-temporal diffing: removed symbols/imports close prior edges with `valid_to = now`
      (never hard-deleted) so historical ADRs and failures remain auditable.
    """

    def __init__(self, workspace_root: Path | None = None) -> None:
        self.workspace_root = (workspace_root or settings.workspace_root).resolve()

    def index_workspace(
        self,
        target_path: Path | str | None = None,
        commit_sha: str | None = None,
    ) -> dict[str, Any]:
        """Incrementally index all supported source files within the jailed workspace."""
        ws = LocalWorkspace(root_path=self.workspace_root)
        scan_root = (
            ws.validate_path(target_path) if target_path is not None else ws.root_path
        )

        discovered: list[Path] = []
        if scan_root.is_file():
            if scan_root.suffix.lower() in SUPPORTED_EXTENSIONS:
                discovered.append(scan_root)
        elif scan_root.is_dir():
            for root, dirs, files in os.walk(scan_root):
                dirs[:] = sorted(
                    d for d in dirs if d not in IGNORED_DIRS and not d.startswith(".")
                )
                for fname in sorted(files):
                    fpath = Path(root) / fname
                    if fpath.suffix.lower() in SUPPORTED_EXTENSIONS:
                        discovered.append(fpath)

        indexed_files = 0
        skipped_unchanged = 0
        symbols_upserted = 0
        edges_closed = 0

        for fpath in discovered:
            res = self.index_file(fpath, workspace=ws, commit_sha=commit_sha)
            if res["skipped"]:
                skipped_unchanged += 1
            else:
                indexed_files += 1
                symbols_upserted += int(res["symbols_upserted"])
                edges_closed += int(res["edges_closed"])

        return {
            "workspace_root": str(ws.root_path),
            "files_scanned": len(discovered),
            "files_indexed": indexed_files,
            "files_skipped_unchanged": skipped_unchanged,
            "symbols_upserted": symbols_upserted,
            "edges_closed": edges_closed,
        }

    def index_file(
        self,
        file_path: Path | str,
        workspace: LocalWorkspace | None = None,
        commit_sha: str | None = None,
    ) -> dict[str, Any]:
        """Index a single file inside the workspace jail with incremental content-hash skipping."""
        ws = workspace or LocalWorkspace(root_path=self.workspace_root)
        safe_path = ws.validate_path(file_path)
        if not safe_path.exists() or not safe_path.is_file():
            raise FileNotFoundError(f"Source file not found: {file_path}")

        rel_path = str(safe_path.relative_to(ws.root_path)).replace("\\", "/")
        content = safe_path.read_text(encoding="utf-8", errors="replace")
        content_hash = hashlib.sha256(content.encode("utf-8")).hexdigest()

        existing_file = knowledge_graph.get_node(rel_path)
        if (
            existing_file is not None
            and existing_file.metadata.get("content_hash") == content_hash
        ):
            return {
                "file": rel_path,
                "skipped": True,
                "symbols_upserted": 0,
                "edges_closed": 0,
            }

        now_iso = utc_now_iso()
        compressed_sig = ast_compressor.compress(rel_path, content)
        file_node = knowledge_graph.upsert_node(
            kind=KGNodeKind.FILE,
            canonical_ref=rel_path,
            title=safe_path.name,
            metadata={
                "path": rel_path,
                "content_hash": content_hash,
                "extension": safe_path.suffix.lower(),
                "signature": compressed_sig,
            },
            status=KGNodeStatus.ACTIVE,
            updated_at=now_iso,
        )

        if safe_path.suffix.lower() == ".py":
            parsed = self._parse_python(rel_path, content, ws.root_path)
        else:
            parsed = self._parse_typescript(rel_path, content, ws.root_path)

        symbols_info: list[dict[str, str]] = parsed["symbols"]
        imports_info: list[str] = parsed["imports"]
        calls_info: list[tuple[str, str]] = parsed["calls"]

        # 1. Upsert symbol nodes and DEFINES edges
        active_symbol_ids: set[str] = set()
        symbol_ref_to_node: dict[str, KGNode] = {}
        short_name_to_node: dict[str, KGNode] = {}

        for sym in symbols_info:
            sym_ref = f"{rel_path}::{sym['name']}"
            sym_node = knowledge_graph.upsert_node(
                kind=KGNodeKind.SYMBOL,
                canonical_ref=sym_ref,
                title=sym["name"],
                metadata={
                    "file_path": rel_path,
                    "symbol_type": sym["kind"],
                    "signature": sym["signature"],
                },
                status=KGNodeStatus.ACTIVE,
                updated_at=now_iso,
            )
            active_symbol_ids.add(sym_node.id)
            symbol_ref_to_node[sym_ref] = sym_node
            short_name_to_node[sym["name"]] = sym_node
            knowledge_graph.link_nodes(
                source_ref_or_id=file_node.id,
                target_ref_or_id=sym_node.id,
                relation=KGRelation.DEFINES,
                valid_from=now_iso,
                commit_sha=commit_sha,
            )

        # 2. Upsert IMPORTS target file nodes and edges
        active_import_ids: set[str] = set()
        for imp_ref in sorted(set(imports_info)):
            imp_node = knowledge_graph.get_node(imp_ref)
            if imp_node is None:
                imp_node = knowledge_graph.upsert_node(
                    kind=KGNodeKind.FILE,
                    canonical_ref=imp_ref,
                    title=Path(imp_ref).name,
                    metadata={"path": imp_ref, "placeholder": True},
                    status=KGNodeStatus.ACTIVE,
                    updated_at=now_iso,
                )
            active_import_ids.add(imp_node.id)
            knowledge_graph.link_nodes(
                source_ref_or_id=file_node.id,
                target_ref_or_id=imp_node.id,
                relation=KGRelation.IMPORTS,
                valid_from=now_iso,
                commit_sha=commit_sha,
            )

        # 3. Upsert intra-file / known CALLS edges
        active_call_pairs: set[tuple[str, str]] = set()
        for caller_name, callee_name in sorted(set(calls_info)):
            caller_node = short_name_to_node.get(caller_name)
            callee_node = short_name_to_node.get(callee_name)
            if (
                caller_node is not None
                and callee_node is not None
                and caller_node.id != callee_node.id
            ):
                active_call_pairs.add((caller_node.id, callee_node.id))
                knowledge_graph.link_nodes(
                    source_ref_or_id=caller_node.id,
                    target_ref_or_id=callee_node.id,
                    relation=KGRelation.CALLS,
                    valid_from=now_iso,
                    commit_sha=commit_sha,
                )

        # 4. Bi-temporal diff: close removed DEFINES, IMPORTS, and CALLS edges (never hard-delete)
        edges_closed = 0
        prior_defines = db_mod.db.list_kg_edges(
            source_id=file_node.id,
            relation=KGRelation.DEFINES,
            active_only=True,
        )
        for edge in prior_defines:
            if edge.target_id not in active_symbol_ids:
                knowledge_graph.invalidate_edge(edge.id, valid_to=now_iso)
                edges_closed += 1
                old_sym = knowledge_graph.get_node(edge.target_id)
                if old_sym is not None and old_sym.status != KGNodeStatus.ARCHIVED:
                    knowledge_graph.upsert_node(
                        kind=old_sym.kind,
                        canonical_ref=old_sym.canonical_ref,
                        title=old_sym.title,
                        metadata=old_sym.metadata,
                        status=KGNodeStatus.ARCHIVED,
                        updated_at=now_iso,
                    )

        prior_imports = db_mod.db.list_kg_edges(
            source_id=file_node.id,
            relation=KGRelation.IMPORTS,
            active_only=True,
        )
        for edge in prior_imports:
            if edge.target_id not in active_import_ids:
                knowledge_graph.invalidate_edge(edge.id, valid_to=now_iso)
                edges_closed += 1

        for sym_node in symbol_ref_to_node.values():
            prior_calls = db_mod.db.list_kg_edges(
                source_id=sym_node.id,
                relation=KGRelation.CALLS,
                active_only=True,
            )
            for edge in prior_calls:
                if (edge.source_id, edge.target_id) not in active_call_pairs:
                    knowledge_graph.invalidate_edge(edge.id, valid_to=now_iso)
                    edges_closed += 1

        return {
            "file": rel_path,
            "skipped": False,
            "symbols_upserted": len(symbols_info),
            "edges_closed": edges_closed,
        }

    def _parse_python(
        self, rel_path: str, content: str, ws_root: Path
    ) -> dict[str, Any]:
        symbols: list[dict[str, str]] = []
        imports: list[str] = []
        calls: list[tuple[str, str]] = []

        try:
            tree = ast.parse(content)
        except SyntaxError:
            return {"symbols": symbols, "imports": imports, "calls": calls}

        current_dir = Path(rel_path).parent

        def _resolve_py_import(module_name: str, level: int = 0) -> str:
            parts = [p for p in module_name.split(".") if p]
            if level > 0:
                base = current_dir
                for _ in range(level - 1):
                    base = base.parent
                candidate_py = (ws_root / base / Path(*parts)).with_suffix(".py")
                if candidate_py.exists():
                    return str(candidate_py.relative_to(ws_root)).replace("\\", "/")
            if parts:
                candidate_py = (ws_root / Path(*parts)).with_suffix(".py")
                if candidate_py.exists():
                    return str(candidate_py.relative_to(ws_root)).replace("\\", "/")
                candidate_pkg = ws_root / Path(*parts) / "__init__.py"
                if candidate_pkg.exists():
                    return str(candidate_pkg.relative_to(ws_root)).replace("\\", "/")
                local_py = (ws_root / current_dir / Path(*parts)).with_suffix(".py")
                if local_py.exists():
                    return str(local_py.relative_to(ws_root)).replace("\\", "/")
            return module_name

        def _collect_calls(fn_node: ast.AST, caller_name: str) -> None:
            for sub in ast.walk(fn_node):
                if isinstance(sub, ast.Call):
                    if isinstance(sub.func, ast.Name):
                        calls.append((caller_name, sub.func.id))
                    elif isinstance(sub.func, ast.Attribute):
                        calls.append((caller_name, sub.func.attr))

        for node in tree.body:
            if isinstance(node, ast.Import):
                for alias in node.names:
                    imports.append(_resolve_py_import(alias.name))
            elif isinstance(node, ast.ImportFrom):
                mod = node.module or ""
                if mod:
                    imports.append(_resolve_py_import(mod, level=node.level))
                else:
                    for alias in node.names:
                        imports.append(_resolve_py_import(alias.name, level=node.level))
            elif isinstance(node, ast.ClassDef):
                bases = [ast.unparse(b) for b in node.bases]
                base_str = f"({', '.join(bases)})" if bases else ""
                symbols.append(
                    {
                        "name": node.name,
                        "kind": "class",
                        "signature": f"class {node.name}{base_str}:",
                    }
                )
                for item in node.body:
                    if isinstance(item, (ast.FunctionDef, ast.AsyncFunctionDef)):
                        method_name = f"{node.name}.{item.name}"
                        sig = ast_compressor._format_py_function(item, indent="")
                        symbols.append(
                            {
                                "name": method_name,
                                "kind": "method",
                                "signature": sig,
                            }
                        )
                        _collect_calls(item, method_name)
            elif isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
                sig = ast_compressor._format_py_function(node, indent="")
                symbols.append(
                    {
                        "name": node.name,
                        "kind": "function",
                        "signature": sig,
                    }
                )
                _collect_calls(node, node.name)

        return {"symbols": symbols, "imports": imports, "calls": calls}

    def _parse_typescript(
        self, rel_path: str, content: str, ws_root: Path
    ) -> dict[str, Any]:
        symbols: list[dict[str, str]] = []
        imports: list[str] = []
        current_dir = Path(rel_path).parent

        for match in _TS_IMPORT_RE.finditer(content):
            spec = match.group(1)
            if spec.startswith("."):
                resolved_ref = spec
                for ext in (".ts", ".tsx", ".js", ".jsx"):
                    cand = (ws_root / current_dir / spec).with_suffix(ext).resolve()
                    try:
                        if cand.exists() and cand.is_relative_to(ws_root):
                            resolved_ref = str(cand.relative_to(ws_root)).replace(
                                "\\", "/"
                            )
                            break
                    except ValueError:
                        pass
                imports.append(resolved_ref)
            else:
                imports.append(spec)

        seen_names: set[str] = set()
        for sym_kind, pattern in _TS_SYMBOL_PATTERNS:
            for m in pattern.finditer(content):
                name = m.group(1)
                if name in seen_names:
                    continue
                seen_names.add(name)
                symbols.append(
                    {
                        "name": name,
                        "kind": sym_kind,
                        "signature": m.group(0).strip(),
                    }
                )

        return {"symbols": symbols, "imports": imports, "calls": []}


code_graph_indexer = CodeGraphIndexer()
