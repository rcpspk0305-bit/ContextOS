from __future__ import annotations

import json
import tempfile
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest

import contextos.storage.db as db_mod
from contextos.api.app import create_app
from contextos.context.compiler import ContextCompiler
from contextos.mcp.server import create_mcp_server
from contextos.memory.code_graph import CodeGraphIndexer
from contextos.memory.knowledge_graph import knowledge_graph
from contextos.models.graph import KGNodeKind, KGNodeStatus, KGRelation
from contextos.storage.db import ConcurrencyConflictError, DatabaseManager


@pytest.fixture
def isolated_kg_db():
    """Provide a fresh isolated SQLite WAL database for each knowledge graph test."""
    import contextos.analytics.engine as ana_eng

    with tempfile.TemporaryDirectory() as tmp_dir:
        test_db = DatabaseManager(Path(tmp_dir) / "kg_test.db")
        old_target = db_mod.db.get_target()
        old_ana_db = ana_eng.db
        db_mod.db.set_target(test_db)
        ana_eng.db = test_db
        try:
            yield test_db, Path(tmp_dir)
        finally:
            db_mod.db.set_target(old_target)
            ana_eng.db = old_ana_db


def test_incremental_code_graph_indexing_and_bitemporal_removal(isolated_kg_db):
    """
    1. Incremental Code Graph: Indexing a temp repo creates file/symbol nodes and
       defines/imports edges; removing a function closes valid_to instead of hard-deleting.
    """
    test_db, tmp_dir = isolated_kg_db
    repo_root = tmp_dir / "repo"
    repo_root.mkdir()

    (repo_root / "utils.py").write_text(
        "def helper(x: int) -> int:\n    return x + 1\n",
        encoding="utf-8",
    )
    (repo_root / "service.py").write_text(
        "import utils\n\n"
        "def keep_fn(a: int) -> int:\n    return utils.helper(a)\n\n"
        "def obsolete_fn() -> str:\n    return 'bye'\n",
        encoding="utf-8",
    )
    # Ignored directory must be skipped
    ignored = repo_root / "node_modules"
    ignored.mkdir()
    (ignored / "skip.js").write_text("export function ignoredFn() {}", encoding="utf-8")

    indexer = CodeGraphIndexer(workspace_root=repo_root)
    res1 = indexer.index_workspace(commit_sha="sha-1")
    assert res1["files_indexed"] == 2
    assert res1["files_skipped_unchanged"] == 0

    # Re-indexing unchanged files skips them via SHA-256 hash
    res2 = indexer.index_workspace(commit_sha="sha-1")
    assert res2["files_indexed"] == 0
    assert res2["files_skipped_unchanged"] == 2

    svc_node = knowledge_graph.get_node("service.py")
    obs_node = knowledge_graph.get_node("service.py::obsolete_fn")
    utils_node = knowledge_graph.get_node("utils.py")
    assert svc_node is not None
    assert obs_node is not None
    assert utils_node is not None
    assert knowledge_graph.get_node("node_modules/skip.js") is None

    defines_edges = test_db.list_kg_edges(
        source_id=svc_node.id, relation=KGRelation.DEFINES, active_only=True
    )
    assert any(e.target_id == obs_node.id for e in defines_edges)

    imports_edges = test_db.list_kg_edges(
        source_id=svc_node.id, relation=KGRelation.IMPORTS, active_only=True
    )
    assert any(e.target_id == utils_node.id for e in imports_edges)

    # Remove obsolete_fn in a newer revision -> valid_to must be closed, NOT hard-deleted
    (repo_root / "service.py").write_text(
        "import utils\n\ndef keep_fn(a: int) -> int:\n    return utils.helper(a)\n",
        encoding="utf-8",
    )
    res3 = indexer.index_workspace(commit_sha="sha-2")
    assert res3["files_indexed"] == 1
    assert res3["edges_closed"] >= 1

    all_defines = test_db.list_kg_edges(
        source_id=svc_node.id, relation=KGRelation.DEFINES, active_only=False
    )
    closed_obs = [e for e in all_defines if e.target_id == obs_node.id]
    assert len(closed_obs) == 1
    assert closed_obs[0].valid_to is not None
    archived_obs = knowledge_graph.get_node("service.py::obsolete_fn")
    assert archived_obs is not None
    assert archived_obs.status == KGNodeStatus.ARCHIVED


def test_bitemporal_superseding_and_as_of_queries(isolated_kg_db):
    """
    2. Bi-Temporal Queries: Superseding ADR-001 with ADR-002 excludes ADR-001 when
       active_only=True, and returns ADR-001 when querying with an earlier as_of timestamp.
    """
    t0 = datetime(2026, 1, 1, 10, 0, 0, tzinfo=UTC)
    t1 = t0 + timedelta(hours=1)
    t2 = t0 + timedelta(hours=2)

    sym = knowledge_graph.upsert_node(
        kind=KGNodeKind.SYMBOL,
        canonical_ref="server/contextos/storage/db.py::get_connection",
        title="get_connection",
        created_at=t0.isoformat(),
        updated_at=t0.isoformat(),
    )
    adr1 = knowledge_graph.upsert_node(
        kind=KGNodeKind.ADR,
        canonical_ref="ADR-001",
        title="Use DELETE journal mode",
        metadata={"decision": "Default SQLite journal mode"},
        created_at=t0.isoformat(),
        updated_at=t0.isoformat(),
    )
    knowledge_graph.link_nodes(
        source_ref_or_id=adr1.id,
        target_ref_or_id=sym.id,
        relation=KGRelation.GOVERNS,
        valid_from=t0.isoformat(),
    )

    # Supersede ADR-001 with ADR-002 at t2
    old_adr, new_adr, created_edges = knowledge_graph.supersede_node(
        old_ref_or_id="ADR-001",
        new_canonical_ref="ADR-002",
        new_title="Use WAL journal mode",
        kind=KGNodeKind.ADR,
        metadata={"decision": "Enable SQLite WAL mode for concurrent reads/writes"},
        timestamp=t2.isoformat(),
    )
    assert old_adr.status == KGNodeStatus.SUPERSEDED
    assert new_adr.status == KGNodeStatus.ACTIVE
    assert any(e.relation == KGRelation.SUPERSEDES for e in created_edges)

    # Current active_only=True query excludes ADR-001 and includes ADR-002
    active_nb = knowledge_graph.get_neighborhood(
        anchor_refs=[sym.canonical_ref], max_hops=2, active_only=True
    )
    active_refs = {n.canonical_ref for n in active_nb.nodes}
    assert "ADR-002" in active_refs
    assert "ADR-001" not in active_refs

    # Historical as_of=t1 query returns ADR-001 and excludes ADR-002
    hist_nb = knowledge_graph.get_neighborhood(
        anchor_refs=[sym.canonical_ref],
        max_hops=2,
        active_only=True,
        as_of=t1.isoformat(),
    )
    hist_refs = {n.canonical_ref for n in hist_nb.nodes}
    assert "ADR-001" in hist_refs
    assert "ADR-002" not in hist_refs


def test_cycle_safe_recursive_cte_with_deterministic_ordering(isolated_kg_db):
    """
    3. Cycle-Safe Recursive CTE: Cyclic imports (A -> B -> A) terminate cleanly
       within max_hops with deterministic ordering.
    """
    node_a = knowledge_graph.upsert_node(KGNodeKind.FILE, "mod_a.py", "mod_a.py")
    node_b = knowledge_graph.upsert_node(KGNodeKind.FILE, "mod_b.py", "mod_b.py")
    node_c = knowledge_graph.upsert_node(KGNodeKind.FILE, "mod_c.py", "mod_c.py")

    knowledge_graph.link_nodes(node_a.id, node_b.id, KGRelation.IMPORTS)
    knowledge_graph.link_nodes(node_b.id, node_a.id, KGRelation.IMPORTS)
    knowledge_graph.link_nodes(node_b.id, node_c.id, KGRelation.IMPORTS)

    res1 = knowledge_graph.get_neighborhood(anchor_refs=["mod_a.py"], max_hops=3)
    res2 = knowledge_graph.get_neighborhood(anchor_refs=["mod_a.py"], max_hops=3)

    refs1 = [n.canonical_ref for n in res1.nodes]
    refs2 = [n.canonical_ref for n in res2.nodes]
    assert refs1 == refs2
    assert refs1 == ["mod_a.py", "mod_b.py", "mod_c.py"]
    assert res1.hop_distances[node_a.id] == 0
    assert res1.hop_distances[node_b.id] == 1
    assert res1.hop_distances[node_c.id] == 2


@pytest.mark.asyncio
async def test_4_tier_compiler_graph_routing_determinism_and_analytics(isolated_kg_db):
    """
    4. 4-Tier Compiler Graph Routing:
       - Governing active ADR in Tier 0
       - 1-hop AST signatures in Tier 2
       - Past failures in Tier 3
       - Excludes status='proposed' rules from Tier 0
       - Logs token metrics in analytics/
       - Produces identical payload hashes across runs
    """
    test_db, tmp_dir = isolated_kg_db
    ws_root = tmp_dir / "ws"
    ws_root.mkdir()

    (ws_root / "auth.py").write_text(
        "def verify_token(token: str) -> bool:\n"
        "    return helper_check(token)\n\n"
        "def helper_check(token: str) -> bool:\n"
        "    return bool(token)\n",
        encoding="utf-8",
    )

    indexer = CodeGraphIndexer(workspace_root=ws_root)
    indexer.index_workspace()

    target_sym = "auth.py::verify_token"
    adr = knowledge_graph.upsert_node(
        kind=KGNodeKind.ADR,
        canonical_ref="ADR-AUTH-01",
        title="Strict token validation",
        metadata={"decision": "Reject empty or unsigned tokens"},
        status=KGNodeStatus.ACTIVE,
    )
    knowledge_graph.link_nodes(adr.id, target_sym, KGRelation.GOVERNS)

    # Proposed rule MUST NOT enter Tier 0 until approved
    knowledge_graph.propose_rule(
        rule_ref="RULE-PROPOSED-01",
        title="Unapproved candidate rule",
        target_refs=[target_sym],
        metadata={"rule": "Should never appear in Tier 0 while proposed"},
    )

    # Link historical failure to target symbol
    knowledge_graph.link_failure(
        failure_ref="FAIL-AUTH-99",
        title="Null byte crash in verify_token",
        target_refs=[target_sym],
        metadata={"details": "Token with NUL byte raised ValueError"},
    )

    compiler = ContextCompiler(workspace_root=ws_root)
    session_id = "sess_kg_compile"

    bundle1 = await compiler.compile(
        intent="Harden verify_token against malformed inputs",
        active_task="Audit auth.py::verify_token",
        session_id=session_id,
        budget=4000,
        workspace_root=ws_root,
        anchor_refs=[target_sym],
        max_hops=2,
    )
    bundle2 = await compiler.compile(
        intent="Harden verify_token against malformed inputs",
        active_task="Audit auth.py::verify_token",
        session_id=session_id,
        budget=4000,
        workspace_root=ws_root,
        anchor_refs=[target_sym],
        max_hops=2,
    )

    # Strict budget and determinism
    assert bundle1.total_tokens <= 4000
    assert bundle1.payload_hash != ""
    assert bundle1.payload_hash == bundle2.payload_hash
    assert bundle1.compiled_prompt == bundle2.compiled_prompt

    # Tier 0: active ADR included, proposed rule excluded
    tier0_sources = {
        it.source for it in bundle1.items if it.metadata.get("graph_tier") == 0
    }
    assert "ADR-AUTH-01" in tier0_sources
    assert "RULE-PROPOSED-01" not in tier0_sources
    assert "RULE-PROPOSED-01" not in bundle1.compiled_prompt

    # Tier 2: 1-hop AST signatures included and ordered by hop distance
    tier2_items = [it for it in bundle1.items if it.metadata.get("graph_tier") == 2]
    tier2_sources = [it.source for it in tier2_items]
    assert target_sym in tier2_sources
    assert "auth.py::helper_check" in tier2_sources
    hops = [int(it.metadata.get("hop", 0)) for it in tier2_items]
    assert hops == sorted(hops)

    # Tier 3: past failure attached to symbol included
    tier3_sources = {
        it.source for it in bundle1.items if it.metadata.get("graph_tier") == 3
    }
    assert "FAIL-AUTH-99" in tier3_sources

    # Analytics recorded candidate_tokens vs. dispatched_tokens
    records = test_db.list_token_records(session_id=session_id, limit=10)
    assert len(records) >= 2
    assert records[0].candidate_tokens == bundle2.candidate_tokens
    assert records[0].selected_tokens == bundle2.total_tokens
    assert records[0].metadata["dispatched_tokens"] == bundle2.total_tokens


def test_security_redaction_optimistic_locking_and_path_jailing(isolated_kg_db):
    """
    5. Security & Concurrency:
       - Stale version write raises ConcurrencyConflictError
       - Mock API key in node metadata is redacted before SQLite write
       - Path outside workspace jail is rejected by the indexer
    """
    _, tmp_dir = isolated_kg_db
    mock_secret = "sk-proj-GraphSecretKey9876543210abcd"

    node_v1 = knowledge_graph.upsert_node(
        kind=KGNodeKind.ADR,
        canonical_ref="ADR-SEC-01",
        title=f"Secret test {mock_secret}",
        metadata={"api_key": mock_secret, "notes": f"OPENAI_API_KEY={mock_secret}"},
    )
    assert node_v1.version == 1

    # Verify secret was redacted before SQLite write
    stored = knowledge_graph.get_node("ADR-SEC-01")
    assert stored is not None
    assert mock_secret not in stored.title
    assert mock_secret not in json.dumps(stored.metadata)
    assert "[REDACTED]" in stored.title
    assert "[REDACTED]" in json.dumps(stored.metadata)

    # Advance to v2, then attempt stale write with expected_version=1
    node_v2 = knowledge_graph.upsert_node(
        kind=KGNodeKind.ADR,
        canonical_ref="ADR-SEC-01",
        title="Updated title v2",
        expected_version=1,
    )
    assert node_v2.version == 2

    with pytest.raises(ConcurrencyConflictError):
        knowledge_graph.upsert_node(
            kind=KGNodeKind.ADR,
            canonical_ref="ADR-SEC-01",
            title="Stale overwrite",
            expected_version=1,
        )

    # Path outside workspace jail must be rejected
    jailed_root = tmp_dir / "jailed_ws"
    jailed_root.mkdir()
    outside_file = tmp_dir / "outside_secret.py"
    outside_file.write_text("SECRET = 1\n", encoding="utf-8")

    indexer = CodeGraphIndexer(workspace_root=jailed_root)
    with pytest.raises(PermissionError):
        indexer.index_file(outside_file)
    with pytest.raises(PermissionError):
        indexer.index_workspace(target_path="../outside_secret.py")


@pytest.mark.asyncio
async def test_graph_api_and_mcp_tools(isolated_kg_db):
    """
    6. API & MCP Exposure: GET /api/graph returns valid {nodes, edges, stats} JSON,
       POST /api/graph/reindex rejects path escapes, and thin MCP tools work alongside existing tools.
    """
    knowledge_graph.upsert_node(KGNodeKind.FILE, "api_demo.py", "api_demo.py")
    knowledge_graph.upsert_node(KGNodeKind.ADR, "ADR-API-01", "API Graph Contract")
    knowledge_graph.link_nodes("ADR-API-01", "api_demo.py", KGRelation.GOVERNS)

    app = create_app()
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://testserver"
    ) as client:
        res = await client.get(
            "/api/graph", params={"anchor": "api_demo.py", "hops": 2}
        )
        assert res.status_code == 200
        data = res.json()
        assert "nodes" in data and "edges" in data and "stats" in data
        refs = {n["canonical_ref"] for n in data["nodes"]}
        assert "api_demo.py" in refs
        assert "ADR-API-01" in refs

        # Path traversal attempt on reindex must return 403
        escape_res = await client.post(
            "/api/graph/reindex", json={"target_path": "../../outside_path"}
        )
        assert escape_res.status_code == 403

    # Verify new MCP tools work without breaking existing ones
    mcp = create_mcp_server()
    nb_tool = mcp._tool_manager.get_tool("contextos_graph_neighbors")
    link_tool = mcp._tool_manager.get_tool("contextos_link_memory")
    assert nb_tool is not None
    assert link_tool is not None
    assert mcp._tool_manager.get_tool("project_get") is not None

    nb_res = await nb_tool.fn(anchor_refs=["api_demo.py"], max_hops=2)
    assert nb_res["stats"]["total_nodes"] >= 2

    link_res = await link_tool.fn(
        source_ref="FAIL-API-01",
        target_ref="api_demo.py",
        relation="failed_on",
        source_kind="failure",
        source_title="Demo failure",
    )
    assert link_res["node"]["canonical_ref"] == "FAIL-API-01"
    assert link_res["edge"]["relation"] == "failed_on"
