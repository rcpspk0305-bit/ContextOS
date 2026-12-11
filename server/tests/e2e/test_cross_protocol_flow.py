from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from fastapi.testclient import TestClient

from contextos.a2a.models import ENVELOPE_MIME_TYPE, TaskState
from contextos.context.compiler import context_compiler
from contextos.memory.knowledge_graph import REDACTED, knowledge_graph
from contextos.models.approval import ApprovalDecision
from contextos.models.graph import KGNodeKind, KGRelation
from tests.e2e.conftest import E2EEnvironment

pytestmark = pytest.mark.e2e


# ---------------------------------------------------------------------------
# 1. MCP -> A2A Pass-by-Reference Handoff
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_mcp_to_a2a_pass_by_reference_handoff(e2e_env: E2EEnvironment):
    """
    Agent A (real FastMCP ClientSession) indexes workspace, records an ADR, links it to a symbol,
    and creates a checkpoint. Agent B (real HTTP/JSON-RPC A2A) resumes via Universal Session
    Envelope DataPart (no raw file dumps) and receives Tier-0 ADR + Tier-2 AST signatures within
    budget while analytics records candidate_tokens vs. dispatched_tokens.
    """
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=e2e_env.app), base_url="http://testserver"
    ) as client:
        # 1. Trigger workspace code-graph reindex
        reindex_resp = await client.post("/api/graph/reindex", json={})
        assert reindex_resp.status_code == 200
        reindex_stats = reindex_resp.json()
        assert reindex_stats["files_indexed"] >= 4

        # 2. Agent A (MCP) records ADR, links it to auth/jwt_validator.py::verify_jwt, and checkpoints
        adr_res = await e2e_env.call_mcp(
            "memory_decision_add",
            {
                "title": "ADR-JWT-01: Enforce clock skew leeway",
                "context": "Distributed nodes have up to 30s clock drift.",
                "decision": "verify_jwt must allow 30 seconds clock-skew leeway.",
            },
        )
        assert adr_res["id"]

        link_res = await e2e_env.call_mcp(
            "contextos_link_memory",
            {
                "source_ref": "ADR-JWT-01",
                "target_ref": "auth/jwt_validator.py::verify_jwt",
                "relation": "governs",
                "source_kind": "adr",
                "source_title": "ADR-JWT-01: Enforce clock skew leeway",
                "status": "active",
                "metadata": {
                    "decision": "verify_jwt must allow 30 seconds clock-skew leeway."
                },
            },
        )
        assert link_res["node"]["canonical_ref"] == "ADR-JWT-01"

        session_id = "sess-e2e-handoff-01"
        chk_res = await e2e_env.call_mcp(
            "session_checkpoint",
            {
                "session_id": session_id,
                "agent_id": "agent-mcp-a",
                "state_summary": "Audited JWT verification; ready for Agent B review.",
                "active_task": "Review verify_jwt clock skew handling",
                "modified_files": ["auth/jwt_validator.py::verify_jwt"],
            },
        )
        checkpoint_id = chk_res["id"]

        # 3. Agent B (A2A) sends task referencing contextId + compact Envelope DataPart (no raw files)
        budget = 3500
        rpc_resp = await client.post(
            "/a2a",
            json={
                "jsonrpc": "2.0",
                "id": "e2e-handoff-1",
                "method": "message/send",
                "params": {
                    "message": {
                        "role": "user",
                        "contextId": session_id,
                        "parts": [
                            {
                                "kind": "text",
                                "text": "Continue JWT verification audit from handoff checkpoint",
                            },
                            {
                                "kind": "data",
                                "mimeType": ENVELOPE_MIME_TYPE,
                                "data": {
                                    "session_id": session_id,
                                    "checkpoint_id": checkpoint_id,
                                    "anchor_refs": [
                                        "auth/jwt_validator.py::verify_jwt"
                                    ],
                                },
                            },
                        ],
                    },
                    "metadata": {
                        "budget": budget,
                        "provider": "A2A",
                        "model": "gpt-4o",
                    },
                },
            },
        )
        assert rpc_resp.status_code == 200
        rpc_body = rpc_resp.json()
        assert rpc_body["error"] is None
        task = rpc_body["result"]
        assert task["status"]["state"] == TaskState.COMPLETED.value

        artifacts = {a["name"]: a for a in task["artifacts"]}
        assert "contextos-session-envelope" in artifacts
        assert "compiled-context-bundle" in artifacts

        env_data = artifacts["contextos-session-envelope"]["parts"][0]["data"]
        assert env_data["envelope"]["turns"] == []  # pass-by-reference invariant

        bundle_data = artifacts["compiled-context-bundle"]["parts"][0]["data"]
        assert bundle_data["resumed_checkpoint_id"] == checkpoint_id
        assert bundle_data["dispatched_tokens"] <= budget
        assert bundle_data["candidate_tokens"] >= bundle_data["dispatched_tokens"]

        prompt = bundle_data["compiled_prompt"]
        assert "ADR-JWT-01" in prompt
        assert "verify_jwt" in prompt

        # Verify analytics/ persisted candidate_tokens vs dispatched_tokens
        records = e2e_env.db.list_token_records(session_id=session_id, limit=10)
        assert len(records) >= 1
        assert any(
            r.selected_tokens == bundle_data["dispatched_tokens"]
            and r.candidate_tokens == bundle_data["candidate_tokens"]
            for r in records
        )


# ---------------------------------------------------------------------------
# 2. Cross-Protocol Human Approval Gate Round-Trip (Approve + Reject)
# ---------------------------------------------------------------------------
def test_cross_protocol_approval_gate_approve_and_reject(e2e_env: E2EEnvironment):
    """
    Agent B (A2A) triggers a policy-gated shell action -> Task enters `input-required` and
    `tool.approval_required` arrives on `/ws/events`.
    - Approving via REST resumes the A2A Task to `completed`.
    - Rejecting via REST transitions a second A2A Task cleanly to `rejected` without execution.
    """
    client = TestClient(e2e_env.app)

    # Path A: Approve
    with client.websocket_connect("/ws/events") as ws:
        resp = client.post(
            "/a2a",
            json={
                "jsonrpc": "2.0",
                "id": "e2e-appr-approve",
                "method": "message/send",
                "params": {
                    "message": {
                        "role": "user",
                        "contextId": "sess-e2e-approval-ok",
                        "parts": [{"kind": "text", "text": "run echo E2E_APPROVED_OK"}],
                    }
                },
            },
        )
        assert resp.status_code == 200
        task = resp.json()["result"]
        assert task["status"]["state"] == TaskState.INPUT_REQUIRED.value
        task_id = task["id"]
        approval_id = task["metadata"]["approval_id"]

        seen_approval_evt = False
        for _ in range(12):
            evt = json.loads(ws.receive_text())
            if (
                evt.get("type") == "tool.approval_required"
                and evt.get("payload", {}).get("id") == approval_id
            ):
                seen_approval_evt = True
                break
        assert seen_approval_evt

        approve_resp = client.post(
            f"/api/approvals/{approval_id}/resolve",
            json={"decision": ApprovalDecision.APPROVE_ONCE.value},
        )
        assert approve_resp.status_code == 200
        assert approve_resp.json()["status"] == "approved_and_executed"

    get_ok = client.post(
        "/a2a",
        json={
            "jsonrpc": "2.0",
            "id": "get-ok",
            "method": "tasks/get",
            "params": {"id": task_id},
        },
    )
    assert get_ok.json()["result"]["status"]["state"] == TaskState.COMPLETED.value

    # Path B: Reject
    resp_rej = client.post(
        "/a2a",
        json={
            "jsonrpc": "2.0",
            "id": "e2e-appr-reject",
            "method": "message/send",
            "params": {
                "message": {
                    "role": "user",
                    "contextId": "sess-e2e-approval-rej",
                    "parts": [{"kind": "text", "text": "run rm -rf /should_never_run"}],
                }
            },
        },
    )
    assert resp_rej.status_code == 200
    rej_task = resp_rej.json()["result"]
    assert rej_task["status"]["state"] == TaskState.INPUT_REQUIRED.value
    rej_task_id = rej_task["id"]
    rej_approval_id = rej_task["metadata"]["approval_id"]

    reject_resp = client.post(
        f"/api/approvals/{rej_approval_id}/resolve",
        json={"decision": ApprovalDecision.REJECT.value},
    )
    assert reject_resp.status_code == 200
    assert reject_resp.json()["status"] == "rejected"

    get_rej = client.post(
        "/a2a",
        json={
            "jsonrpc": "2.0",
            "id": "get-rej",
            "method": "tasks/get",
            "params": {"id": rej_task_id},
        },
    )
    assert get_rej.json()["result"]["status"]["state"] == TaskState.REJECTED.value


# ---------------------------------------------------------------------------
# 3. Failure -> Consolidator -> Human Promotion -> Tier-0 Loop
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_failure_consolidator_promotion_tier0_loop(e2e_env: E2EEnvironment):
    """
    Record recurring failures across Agent A (MCP) and Agent B (A2A) on the same symbol ->
    POST /api/graph/consolidate creates 1 proposed rule (excluded from Tier 0) ->
    POST /api/graph/rules/{id}/approve emits graph.rule_promoted on /ws/events ->
    next compilation deterministically includes the rule in Tier 0.
    """
    client = TestClient(e2e_env.app)
    assert client.post("/api/graph/reindex", json={}).status_code == 200
    target_sym = "auth/jwt_validator.py::verify_jwt"

    # Failure 1 via Agent A (MCP)
    await e2e_env.call_mcp(
        "contextos_link_memory",
        {
            "source_ref": "FAIL-E2E-MCP-1",
            "target_ref": target_sym,
            "relation": "failed_on",
            "source_kind": "failure",
            "source_title": "JWT rejected on valid skew",
            "status": "active",
            "metadata": {
                "failure_category": "jwt_clock_skew",
                "error_fingerprint": "jwt_skew_failure",
                "session_id": "sess-mcp-fail",
            },
        },
    )
    # Failure 2 via Agent B (A2A session context recorded into graph)
    knowledge_graph.link_failure(
        failure_ref="FAIL-E2E-A2A-2",
        title="JWT rejected on valid skew",
        target_refs=[target_sym],
        metadata={
            "failure_category": "jwt_clock_skew",
            "error_fingerprint": "jwt_skew_failure",
            "session_id": "sess-a2a-fail",
        },
    )

    # Consolidate via REST
    cons_resp = client.post(
        "/api/graph/consolidate",
        json={"min_occurrences": 2, "window_days": 30, "dry_run": False},
    )
    assert cons_resp.status_code == 200
    cons_body = cons_resp.json()
    assert cons_body["created_count"] == 1
    rule_id = cons_body["created_rule_ids"][0]
    rule_ref = cons_body["rules"][0]["canonical_ref"]

    # Proposed rule MUST be excluded from Tier 0
    bundle_before = await context_compiler.compile(
        intent="Audit JWT validator",
        budget=4000,
        anchor_refs=[target_sym],
        session_id="sess-e2e-tier0",
    )
    assert rule_ref not in bundle_before.compiled_prompt

    # Promote via REST while listening on /ws/events
    with client.websocket_connect("/ws/events") as ws:
        rule_node = knowledge_graph.get_node(rule_id)
        assert rule_node is not None
        approve_resp = client.post(
            f"/api/graph/rules/{rule_id}/approve",
            json={
                "expected_version": rule_node.version,
                "approver": "operator-e2e",
                "rationale": "Confirmed across MCP and A2A sessions",
            },
        )
        assert approve_resp.status_code == 200
        assert approve_resp.json()["status"] == "active"

        promoted_evt_seen = False
        for _ in range(10):
            evt = json.loads(ws.receive_text())
            if (
                evt.get("type") == "graph.rule_promoted"
                and evt.get("payload", {}).get("rule_id") == rule_id
            ):
                promoted_evt_seen = True
                break
        assert promoted_evt_seen

    # Next compilation MUST include promoted rule in Tier 0 deterministically
    bundle_after_1 = await context_compiler.compile(
        intent="Audit JWT validator",
        budget=4000,
        anchor_refs=[target_sym],
        session_id="sess-e2e-tier0",
    )
    bundle_after_2 = await context_compiler.compile(
        intent="Audit JWT validator",
        budget=4000,
        anchor_refs=[target_sym],
        session_id="sess-e2e-tier0",
    )
    assert rule_ref in bundle_after_1.compiled_prompt
    assert "[TIER0:RULE]" in bundle_after_1.compiled_prompt
    assert bundle_after_1.payload_hash == bundle_after_2.payload_hash


# ---------------------------------------------------------------------------
# 4. Bi-Temporal Superseding & Secret Redaction
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_bitemporal_superseding_and_secret_redaction(e2e_env: E2EEnvironment):
    """
    Supersede ADR-001 with ADR-002 -> active compilation only gets ADR-002 while
    GET /api/graph?as_of=<t1>&active_only=false reconstructs ADR-001.
    Send A2A payload with synthetic API key -> zero unredacted secret bytes in SQLite,
    /ws/events, or compiled context packets.
    """
    client = TestClient(e2e_env.app)
    assert client.post("/api/graph/reindex", json={}).status_code == 200
    target_sym = "auth/jwt_validator.py::verify_jwt"

    base_ts = datetime.now(UTC)
    t0 = (base_ts + timedelta(seconds=1)).isoformat()
    t_mid = (base_ts + timedelta(seconds=2)).isoformat()
    t_now = (base_ts + timedelta(seconds=3)).isoformat()

    adr1 = knowledge_graph.upsert_node(
        kind=KGNodeKind.ADR,
        canonical_ref="ADR-001",
        title="Use HS256 symmetric signing",
        metadata={"decision": "Sign JWT tokens with HS256"},
        created_at=t0,
        updated_at=t0,
    )
    knowledge_graph.link_nodes(
        source_ref_or_id=adr1.id,
        target_ref_or_id=target_sym,
        relation=KGRelation.GOVERNS,
        valid_from=t0,
    )
    knowledge_graph.supersede_node(
        old_ref_or_id="ADR-001",
        new_canonical_ref="ADR-002",
        new_title="Migrate JWT signing to RS256 asymmetric keys",
        kind=KGNodeKind.ADR,
        metadata={"decision": "Sign JWT tokens with RS256 public/private keypairs"},
        timestamp=t_now,
        transfer_governs=True,
    )

    # Active compilation only receives ADR-002
    active_bundle = await context_compiler.compile(
        intent="Check JWT signing algorithm",
        budget=4000,
        anchor_refs=[target_sym],
        session_id="sess-bitemporal",
    )
    assert "ADR-002" in active_bundle.compiled_prompt
    assert "ADR-001" not in active_bundle.compiled_prompt

    # Historical as_of query reconstructs ADR-001
    hist_resp = client.get(
        "/api/graph",
        params={
            "anchor": target_sym,
            "hops": 1,
            "active_only": "false",
            "as_of": t_mid,
        },
    )
    assert hist_resp.status_code == 200
    hist_refs = {n["canonical_ref"] for n in hist_resp.json()["nodes"]}
    assert "ADR-001" in hist_refs
    assert "ADR-002" not in hist_refs

    # Secret redaction across SQLite, /ws/events, and compiled context
    synthetic_secret = "sk-proj-E2ESyntheticLeakKey9876543210abcd"
    with client.websocket_connect("/ws/events") as ws:
        sec_resp = client.post(
            "/a2a",
            json={
                "jsonrpc": "2.0",
                "id": "e2e-secret-1",
                "method": "message/send",
                "params": {
                    "message": {
                        "role": "user",
                        "contextId": "sess-e2e-secret",
                        "parts": [
                            {
                                "kind": "text",
                                "text": f"Debug auth with API_KEY={synthetic_secret}",
                            }
                        ],
                    }
                },
            },
        )
        assert sec_resp.status_code == 200
        task = sec_resp.json()["result"]
        assert synthetic_secret not in json.dumps(task)
        assert REDACTED in json.dumps(task)

        # Check persisted SQLite memories & events contain zero raw secret bytes
        memories = e2e_env.db.search_memories(session_id="sess-e2e-secret", limit=20)
        assert memories
        for m in memories:
            assert synthetic_secret not in m.content
            assert synthetic_secret not in json.dumps(m.metadata)

        events = e2e_env.db.list_events(limit=50)
        for e in events:
            assert synthetic_secret not in json.dumps(e.payload)

        # Drain at least one event from live WS and verify no raw secret leaked
        ws_raw = ws.receive_text()
        assert synthetic_secret not in ws_raw


# ---------------------------------------------------------------------------
# 5. Concurrent Write Protection
# ---------------------------------------------------------------------------
@pytest.mark.asyncio
async def test_concurrent_stale_write_protection(e2e_env: E2EEnvironment):
    """
    Agent A (MCP) and Agent B (A2A) race on the same ADR/checkpoint;
    optimistic version locking rejects the stale write cleanly with JSON-RPC conflict (-32009)
    and leaves SQLite WAL intact.
    """
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=e2e_env.app), base_url="http://testserver"
    ) as client:
        # Agent A creates initial ADR via MCP
        adr = await e2e_env.call_mcp(
            "memory_decision_add",
            {
                "title": "ADR-CONC-01: Initial pooling strategy",
                "context": "Need safe WAL access",
                "decision": "Single writer queue v1",
            },
        )
        adr_id = adr["id"]
        v1 = e2e_env.db.get_decision_version(adr_id)

        # Agent B commits v2 via A2A versioned write
        ok_resp = await client.post(
            "/a2a",
            json={
                "jsonrpc": "2.0",
                "id": "conc-ok",
                "method": "message/send",
                "params": {
                    "message": {
                        "role": "user",
                        "contextId": "sess-e2e-conc",
                        "parts": [
                            {
                                "kind": "data",
                                "data": {
                                    "write_decision": {
                                        "id": adr_id,
                                        "title": "ADR-CONC-01: Updated pooling strategy v2",
                                        "context": "Need safe WAL access",
                                        "decision": "Single writer queue v2",
                                        "expected_version": v1,
                                    }
                                },
                            }
                        ],
                    }
                },
            },
        )
        assert ok_resp.status_code == 200
        assert ok_resp.json()["error"] is None

        # Stale writer attempting to overwrite with expected_version=v1 MUST be rejected (-32009)
        stale_resp = await client.post(
            "/a2a",
            json={
                "jsonrpc": "2.0",
                "id": "conc-stale",
                "method": "message/send",
                "params": {
                    "message": {
                        "role": "user",
                        "contextId": "sess-e2e-conc",
                        "parts": [
                            {
                                "kind": "data",
                                "data": {
                                    "write_decision": {
                                        "id": adr_id,
                                        "title": "ADR-CONC-01: Stale overwrite",
                                        "context": "Stale writer",
                                        "decision": "Stale v1.5",
                                        "expected_version": v1,
                                    }
                                },
                            }
                        ],
                    }
                },
            },
        )
        assert stale_resp.status_code == 200
        stale_body = stale_resp.json()
        assert stale_body["error"] is not None
        assert stale_body["error"]["code"] == -32009
        assert stale_body["error"]["data"]["conflict"] is True

        # Verify SQLite WAL still holds v2 intact
        stored = e2e_env.db.get_decision(adr_id)
        assert stored is not None
        assert stored.decision == "Single writer queue v2"
