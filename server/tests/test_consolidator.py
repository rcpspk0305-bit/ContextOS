from __future__ import annotations

import asyncio
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

import contextos.analytics.engine as ana_mod
import contextos.storage.db as db_mod
from contextos.a2a.card import build_agent_card
from contextos.api.app import app
from contextos.context.compiler import context_compiler
from contextos.mcp.server import create_mcp_server
from contextos.memory.consolidator import (
    compute_rule_canonical_ref,
    procedural_consolidator,
)
from contextos.memory.knowledge_graph import REDACTED, knowledge_graph
from contextos.models.approval import ApprovalRequest, RiskLevel
from contextos.models.event import EventEnvelope, EventType
from contextos.models.graph import KGNodeKind, KGNodeStatus, KGRelation
from contextos.runtime.event_bus import event_bus
from contextos.storage.db import ConcurrencyConflictError, DatabaseManager


@pytest.fixture
def isolated_consolidator_db(tmp_path: Path):
    """Fresh SQLite WAL DB per test for strict isolation."""
    db_file = tmp_path / "consolidator_test.db"
    test_db = DatabaseManager(db_path=str(db_file))
    orig_target = db_mod.db.get_target()
    orig_ana_db = ana_mod.db
    db_mod.db.set_target(test_db)
    ana_mod.db = test_db
    try:
        yield test_db
    finally:
        db_mod.db.set_target(orig_target)
        ana_mod.db = orig_ana_db


def _seed_jwt_failures(count: int = 3) -> str:
    """Seed a symbol node `auth.py::verify_jwt` and `count` matching failure nodes across 2 sessions."""
    sym = knowledge_graph.upsert_node(
        kind=KGNodeKind.SYMBOL,
        canonical_ref="auth.py::verify_jwt",
        title="verify_jwt",
        metadata={"signature": "def verify_jwt(token: str) -> dict:"},
    )
    for i in range(count):
        session_id = "sess-mcp-1" if i < 2 else "sess-a2a-2"
        knowledge_graph.link_failure(
            failure_ref=f"FAIL-JWT-{i + 1}",
            title="JWT signature expired without clock skew leeway",
            target_refs=[sym.canonical_ref],
            metadata={
                "failure_category": "jwt_clock_skew",
                "error_fingerprint": "jwt_expired_no_leeway",
                "details": f"verify_jwt raised ExpiredSignatureError at line {10 + i}",
                "session_id": session_id,
            },
        )
    return sym.canonical_ref


# ---------------------------------------------------------------------------
# 1. Deterministic Clustering & Idempotency
# ---------------------------------------------------------------------------
def test_deterministic_clustering_and_idempotency(
    isolated_consolidator_db: DatabaseManager,
):
    target_ref = _seed_jwt_failures(count=3)
    expected_ref = compute_rule_canonical_ref(target_ref, "jwt_expired_no_leeway")

    report1 = procedural_consolidator.consolidate(min_occurrences=2, window_days=30)
    assert report1.created_count == 1
    assert report1.updated_count == 0
    assert len(report1.rules) == 1

    rule_summary = report1.rules[0]
    assert rule_summary.canonical_ref == expected_ref
    assert rule_summary.status == KGNodeStatus.PROPOSED
    assert rule_summary.occurrence_count == 3
    assert rule_summary.distinct_sessions == 2
    assert rule_summary.target_refs == [target_ref]

    # Verify DB edges: rule --governs--> symbol and 3 failures --resolved_by--> rule
    rule_node = knowledge_graph.get_node(expected_ref)
    assert rule_node is not None
    assert rule_node.status == KGNodeStatus.PROPOSED
    governs_edges = isolated_consolidator_db.list_kg_edges(
        source_id=rule_node.id, relation=KGRelation.GOVERNS, active_only=True
    )
    resolved_edges = isolated_consolidator_db.list_kg_edges(
        target_id=rule_node.id, relation=KGRelation.RESOLVED_BY
    )
    assert len(governs_edges) == 1
    assert len(resolved_edges) == 3

    # Re-running consolidate() must create 0 duplicates and keep identical canonical_ref
    report2 = procedural_consolidator.consolidate(min_occurrences=2, window_days=30)
    assert report2.created_count == 0
    all_rules = isolated_consolidator_db.list_kg_nodes(kind=KGNodeKind.RULE)
    assert len(all_rules) == 1
    assert all_rules[0].canonical_ref == expected_ref

    # Promote to active, add 4th matching failure, re-run consolidate -> attaches without duplicate
    promoted = knowledge_graph.promote_rule(
        rule_id=rule_node.id,
        expected_version=rule_node.version,
        approver="alice",
        rationale="Confirmed recurring bug",
    )
    knowledge_graph.link_failure(
        failure_ref="FAIL-JWT-4",
        title="JWT signature expired without clock skew leeway",
        target_refs=[target_ref],
        metadata={
            "failure_category": "jwt_clock_skew",
            "error_fingerprint": "jwt_expired_no_leeway",
            "session_id": "sess-a2a-3",
        },
    )
    report3 = procedural_consolidator.consolidate(min_occurrences=2, window_days=30)
    assert report3.created_count == 0
    assert report3.attached_count == 1
    all_rules_after = isolated_consolidator_db.list_kg_nodes(kind=KGNodeKind.RULE)
    assert len(all_rules_after) == 1
    assert all_rules_after[0].status == KGNodeStatus.ACTIVE
    assert all_rules_after[0].metadata["occurrence_count"] == 4
    assert all_rules_after[0].version == promoted.version + 1


# ---------------------------------------------------------------------------
# 2. Threshold & Dry-Run
# ---------------------------------------------------------------------------
def test_threshold_and_dry_run(isolated_consolidator_db: DatabaseManager):
    # Only 1 failure -> below min_occurrences=2 -> no rule created
    _seed_jwt_failures(count=1)
    below_report = procedural_consolidator.consolidate(
        min_occurrences=2, window_days=30
    )
    assert below_report.created_count == 0
    assert below_report.rules == []
    assert isolated_consolidator_db.list_kg_nodes(kind=KGNodeKind.RULE) == []

    # Add a second matching failure and run dry_run=True -> reports creation without mutating SQLite
    knowledge_graph.link_failure(
        failure_ref="FAIL-JWT-2",
        title="JWT signature expired without clock skew leeway",
        target_refs=["auth.py::verify_jwt"],
        metadata={
            "failure_category": "jwt_clock_skew",
            "error_fingerprint": "jwt_expired_no_leeway",
            "session_id": "sess-2",
        },
    )
    nodes_before = len(isolated_consolidator_db.list_kg_nodes())
    edges_before = len(isolated_consolidator_db.list_kg_edges())

    dry_report = procedural_consolidator.consolidate(
        min_occurrences=2, window_days=30, dry_run=True
    )
    assert dry_report.dry_run is True
    assert dry_report.created_count == 1
    assert dry_report.rules[0].action == "would_create"
    assert dry_report.rules[0].rule_id is None

    # Confirm zero SQLite mutations during dry_run
    assert len(isolated_consolidator_db.list_kg_nodes()) == nodes_before
    assert len(isolated_consolidator_db.list_kg_edges()) == edges_before
    assert isolated_consolidator_db.list_kg_nodes(kind=KGNodeKind.RULE) == []


# ---------------------------------------------------------------------------
# 3. Human-Gated Tier-0 Promotion & Archival
# ---------------------------------------------------------------------------
def test_human_gated_tier0_promotion_and_archival(
    isolated_consolidator_db: DatabaseManager,
):
    target_ref = _seed_jwt_failures(count=2)
    report = procedural_consolidator.consolidate(min_occurrences=2, window_days=30)
    assert report.created_count == 1
    rule_id = report.created_rule_ids[0]
    rule_ref = report.rules[0].canonical_ref

    # Proposed rule MUST be excluded from Tier 0
    bundle_proposed = asyncio.run(
        context_compiler.compile(
            intent="Fix JWT verification",
            budget=4000,
            anchor_refs=[target_ref],
            session_id="sess-tier0",
        )
    )
    assert rule_ref not in bundle_proposed.compiled_prompt

    # Promote via human approval -> included deterministically in Tier 0
    rule_node = knowledge_graph.get_node(rule_id)
    assert rule_node is not None
    promoted = knowledge_graph.promote_rule(
        rule_id=rule_node.id,
        expected_version=rule_node.version,
        approver="operator-jane",
        rationale="Enforce clock skew leeway across all auth checks",
    )
    assert promoted.status == KGNodeStatus.ACTIVE
    assert promoted.metadata["approved_by"] == "operator-jane"
    assert "approved_at" in promoted.metadata
    assert (
        promoted.metadata["rationale"]
        == "Enforce clock skew leeway across all auth checks"
    )

    bundle_active_1 = asyncio.run(
        context_compiler.compile(
            intent="Fix JWT verification",
            budget=4000,
            anchor_refs=[target_ref],
            session_id="sess-tier0",
        )
    )
    bundle_active_2 = asyncio.run(
        context_compiler.compile(
            intent="Fix JWT verification",
            budget=4000,
            anchor_refs=[target_ref],
            session_id="sess-tier0",
        )
    )
    assert rule_ref in bundle_active_1.compiled_prompt
    assert "[TIER0:RULE]" in bundle_active_1.compiled_prompt
    assert bundle_active_1.payload_hash == bundle_active_2.payload_hash
    assert bundle_active_1.total_tokens <= 4000

    # Verify analytics recorded candidate_tokens vs dispatched_tokens
    records = isolated_consolidator_db.list_token_records(limit=10)
    assert len(records) >= 2
    assert records[0].candidate_tokens >= records[0].selected_tokens

    # Read-only AGENTS.md suggestion helper formats imperative bullet
    suggestion = knowledge_graph.render_agents_md_suggestion(promoted.id)
    assert suggestion.startswith(f"- **{rule_ref}**:")
    assert target_ref in suggestion

    # Archive rule -> closes governs edges with valid_to and excludes from Tier 0 again
    archived = knowledge_graph.archive_rule(
        rule_id=promoted.id,
        expected_version=promoted.version,
        actor="operator-jane",
        rationale="Replaced by upstream library upgrade",
    )
    assert archived.status == KGNodeStatus.ARCHIVED
    governs_edges = isolated_consolidator_db.list_kg_edges(
        source_id=archived.id, relation=KGRelation.GOVERNS, active_only=False
    )
    assert len(governs_edges) == 1
    assert governs_edges[0].valid_to is not None

    bundle_archived = asyncio.run(
        context_compiler.compile(
            intent="Fix JWT verification",
            budget=4000,
            anchor_refs=[target_ref],
            session_id="sess-tier0",
        )
    )
    assert rule_ref not in bundle_archived.compiled_prompt

    # Invalid state transition: cannot promote an archived rule directly
    with pytest.raises(ValueError, match="only 'proposed' rules can be promoted"):
        knowledge_graph.promote_rule(
            rule_id=archived.id,
            expected_version=archived.version,
            approver="operator-jane",
        )


# ---------------------------------------------------------------------------
# 4. Concurrency, Secret Redaction & Non-Self-Approval (MCP / A2A)
# ---------------------------------------------------------------------------
def test_concurrency_secret_redaction_and_non_self_approval(
    isolated_consolidator_db: DatabaseManager,
):
    sym = knowledge_graph.upsert_node(
        kind=KGNodeKind.SYMBOL,
        canonical_ref="payments/stripe.py::charge",
        title="charge",
    )
    secret_key = "sk-ant-supersecretkey9876543210"
    # Seed 2 rejected approvals containing a secret to verify approval clustering + redaction
    for i in range(2):
        isolated_consolidator_db.save_approval(
            ApprovalRequest(
                id=f"apr-rej-{i + 1}",
                agent_id="coder-1",
                session_id=f"sess-sec-{i + 1}",
                action_type="shell",
                action_name="terminal.execute",
                command=f"curl -H 'Authorization: Bearer {secret_key}' https://api.stripe.com",
                risk_level=RiskLevel.HIGH,
                affected_resource=sym.canonical_ref,
                reason=f"Rejected secret leak API_KEY={secret_key}",
                status="REJECTED",
            )
        )

    report = procedural_consolidator.consolidate(min_occurrences=2, window_days=30)
    assert report.created_count == 1
    rule_node = knowledge_graph.get_node(report.created_rule_ids[0])
    assert rule_node is not None
    assert secret_key not in rule_node.title
    assert secret_key not in str(rule_node.metadata)
    assert REDACTED in str(rule_node.metadata)

    # Stale expected_version raises ConcurrencyConflictError
    with pytest.raises(ConcurrencyConflictError):
        knowledge_graph.promote_rule(
            rule_id=rule_node.id,
            expected_version=999,
            approver="operator-bob",
        )

    # Stale expected_version via HTTP API returns 409 Conflict
    client = TestClient(app)
    resp_409 = client.post(
        f"/api/graph/rules/{rule_node.id}/approve",
        json={"expected_version": 999, "approver": "operator-bob"},
    )
    assert resp_409.status_code == 409

    # MCP cannot self-approve a rule even when passing status="active"
    mcp = create_mcp_server()
    tools = mcp._tool_manager._tools
    assert "contextos_list_proposed_rules" in tools
    assert not any("approve_rule" in name or "promote_rule" in name for name in tools)

    link_res = asyncio.run(
        tools["contextos_link_memory"].fn(
            source_ref="rule::agent_attempt",
            target_ref=sym.canonical_ref,
            relation="governs",
            source_kind="rule",
            source_title="Agent trying to self-approve",
            status="active",
        )
    )
    assert link_res["node"]["status"] == "proposed"

    listed = asyncio.run(tools["contextos_list_proposed_rules"].fn(limit=50))
    assert listed["total"] >= 2
    assert all(r["status"] == "proposed" for r in listed["rules"])

    # A2A AgentCard exposes no rule self-approval skill
    card = build_agent_card()
    assert not any("approve" in s.id or "promote" in s.id for s in card.skills)


# ---------------------------------------------------------------------------
# 5. API Endpoints & /ws/events Event Bus Notifications
# ---------------------------------------------------------------------------
def test_api_endpoints_and_event_bus_notifications(
    isolated_consolidator_db: DatabaseManager,
):
    _seed_jwt_failures(count=3)
    client = TestClient(app)

    emitted: list[EventEnvelope] = []

    async def _capture(evt: EventEnvelope) -> None:
        emitted.append(evt)

    event_bus.subscribe(_capture)
    try:
        # POST /api/graph/consolidate
        resp_cons = client.post(
            "/api/graph/consolidate",
            json={"min_occurrences": 2, "window_days": 30, "dry_run": False},
        )
        assert resp_cons.status_code == 200
        cons_data = resp_cons.json()
        assert cons_data["created_count"] == 1
        rule_id = cons_data["created_rule_ids"][0]

        # GET /api/graph/rules?status=proposed
        resp_list = client.get("/api/graph/rules", params={"status": "proposed"})
        assert resp_list.status_code == 200
        list_data = resp_list.json()
        assert list_data["total"] == 1
        assert list_data["rules"][0]["id"] == rule_id
        assert list_data["rules"][0]["evidence_count"] == 3
        assert "auth.py::verify_jwt" in list_data["rules"][0]["target_refs"]
        rule_version = list_data["rules"][0]["version"]

        # POST /api/graph/rules/{id}/approve
        resp_approve = client.post(
            f"/api/graph/rules/{rule_id}/approve",
            json={
                "expected_version": rule_version,
                "approver": "alice",
                "rationale": "Looks solid",
            },
        )
        assert resp_approve.status_code == 200
        approved_data = resp_approve.json()
        assert approved_data["status"] == "active"
        assert approved_data["version"] == rule_version + 1

        # POST /api/graph/rules/{id}/archive
        resp_archive = client.post(
            f"/api/graph/rules/{rule_id}/archive",
            json={
                "expected_version": approved_data["version"],
                "actor": "alice",
                "rationale": "No longer needed",
            },
        )
        assert resp_archive.status_code == 200
        archived_data = resp_archive.json()
        assert archived_data["status"] == "archived"

        emitted_types = [e.type for e in emitted]
        assert EventType.GRAPH_CONSOLIDATION_COMPLETED in emitted_types
        assert EventType.GRAPH_RULE_PROMOTED in emitted_types
        assert EventType.GRAPH_RULE_ARCHIVED in emitted_types
    finally:
        event_bus.unsubscribe(_capture)
