from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta

import httpx
import pytest
from fastapi.testclient import TestClient

import contextos.storage.db as db_mod
from contextos.a2a.bridge import a2a_bridge
from contextos.a2a.executor import map_agent_status_to_task_state
from contextos.a2a.models import ENVELOPE_MIME_TYPE, AgentCard, TaskState
from contextos.api.app import create_app
from contextos.config import settings
from contextos.memory.engine import memory_engine
from contextos.models.agent import AgentStatus
from contextos.models.approval import ApprovalDecision


@pytest.mark.asyncio
async def test_agent_card_discovery_and_dynamic_host_port(monkeypatch):
    """1. GET /.well-known/agent-card.json returns a valid dynamic AgentCard schema."""
    monkeypatch.setattr(settings, "HOST", "127.0.0.1")
    monkeypatch.setattr(settings, "PORT", 8123)

    app = create_app()
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://testserver"
    ) as client:
        res = await client.get("/.well-known/agent-card.json")
        assert res.status_code == 200
        payload = res.json()

    card = AgentCard.model_validate(payload)
    assert card.url == "http://127.0.0.1:8123/a2a"
    assert card.provider.url == "http://127.0.0.1:8123"
    assert ENVELOPE_MIME_TYPE in card.defaultInputModes
    assert ENVELOPE_MIME_TYPE in card.defaultOutputModes

    skill_ids = {s.id for s in card.skills}
    assert {
        "context-compilation",
        "checkpoint-handoff",
        "supervised-execution",
    }.issubset(skill_ids)


@pytest.mark.asyncio
async def test_round_trip_pass_by_reference_handoff_and_analytics():
    """
    2. Agent A creates a checkpoint -> sends A2A task with Universal Session Envelope ->
       Agent B resolves context via context/ -> analytics/ logs candidate_tokens vs. dispatched_tokens.
    """
    session_a = "session_a2a_handoff_alpha"
    adr = memory_engine.record_decision(
        title="ADR-A2A-01: Pass-by-reference handoffs",
        context="Raw chat replays bloat context windows.",
        decision="Exchange compact Universal Session Envelopes via A2A DataPart.",
        project_id="contextos",
        session_id=session_a,
    )
    chk_a = memory_engine.checkpoint(
        session_id=session_a,
        agent_id="ag_a2a_sender",
        state_summary="Implemented A2A bridge and verified token budgeting.",
        active_task="Verify A2A pass-by-reference handoff",
        modified_files=["server/contextos/a2a/bridge.py"],
        open_decisions=[adr.id],
        context_tokens_used=1200,
        project_id="contextos",
    )

    # Agent A builds outgoing A2A handoff Artifact (pass-by-reference, zero raw turns)
    handoff_artifact = a2a_bridge.build_handoff_artifact(
        session_id=session_a, checkpoint=chk_a
    )
    assert len(handoff_artifact.parts) == 1
    env_part = handoff_artifact.parts[0]
    assert env_part.kind == "data"
    assert env_part.mimeType == ENVELOPE_MIME_TYPE
    assert env_part.data["checkpoint_id"] == chk_a.id
    assert env_part.data["envelope"]["turns"] == []

    # Agent B receives A2A task carrying the Universal Session Envelope
    session_b = "session_a2a_handoff_beta"
    app = create_app()
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://testserver"
    ) as client:
        rpc_res = await client.post(
            "/a2a",
            json={
                "jsonrpc": "2.0",
                "id": "req-handoff-1",
                "method": "message/send",
                "params": {
                    "message": {
                        "role": "user",
                        "contextId": session_b,
                        "parts": [
                            {
                                "kind": "text",
                                "text": "Review A2A bridge changes and verify ADR compliance",
                            },
                            {
                                "kind": "data",
                                "mimeType": ENVELOPE_MIME_TYPE,
                                "data": env_part.data,
                            },
                        ],
                    },
                    "metadata": {"budget": 4000, "provider": "A2A", "model": "gpt-4o"},
                },
            },
        )
        assert rpc_res.status_code == 200
        body = rpc_res.json()
        assert body["error"] is None
        task = body["result"]

    assert task["contextId"] == session_b
    assert task["status"]["state"] == TaskState.COMPLETED.value

    # Verify outgoing artifacts contain both pass-by-reference envelope and compiled context bundle
    artifacts_by_name = {a["name"]: a for a in task["artifacts"]}
    assert "contextos-session-envelope" in artifacts_by_name
    assert "compiled-context-bundle" in artifacts_by_name

    out_env_data = artifacts_by_name["contextos-session-envelope"]["parts"][0]["data"]
    assert out_env_data["envelope"]["turns"] == []

    bundle_data = artifacts_by_name["compiled-context-bundle"]["parts"][0]["data"]
    assert bundle_data["resumed_checkpoint_id"] == chk_a.id
    assert bundle_data["dispatched_tokens"] <= 4000
    assert bundle_data["candidate_tokens"] >= bundle_data["dispatched_tokens"]

    # Verify analytics/ recorded candidate_tokens vs. dispatched_tokens
    records = db_mod.db.list_token_records(session_id=session_b, limit=10)
    assert len(records) >= 1
    rec = records[0]
    assert rec.task_id == task["id"]
    assert rec.candidate_tokens == bundle_data["candidate_tokens"]
    assert rec.selected_tokens == bundle_data["dispatched_tokens"]
    assert rec.metadata["dispatched_tokens"] == bundle_data["dispatched_tokens"]
    assert rec.metadata["protocol"] == "a2a"


def test_approval_gate_suspends_to_input_required_emits_ws_and_resumes():
    """
    3. A gated action transitions the A2A Task to input-required and emits a /ws/events
       notification; approving resumes the task to completed.
    """
    app = create_app()
    client = TestClient(app)

    with client.websocket_connect("/ws/events") as ws:
        # Submit a gated shell command via A2A
        rpc_res = client.post(
            "/a2a",
            json={
                "jsonrpc": "2.0",
                "id": "req-appr-1",
                "method": "message/send",
                "params": {
                    "message": {
                        "role": "user",
                        "contextId": "session_a2a_approval_gate",
                        "parts": [
                            {"kind": "text", "text": "run echo ContextOS-A2A-Approved"},
                        ],
                    }
                },
            },
        )
        assert rpc_res.status_code == 200
        body = rpc_res.json()
        assert body["error"] is None
        task = body["result"]

        # Task must suspend in input-required
        assert task["status"]["state"] == TaskState.INPUT_REQUIRED.value
        task_id = task["id"]
        approval_id = task["metadata"]["approval_id"]
        assert approval_id is not None

        # Drain WebSocket events and verify tool.approval_required was broadcast on /ws/events
        received_events = []
        for _ in range(10):
            raw = ws.receive_text()
            evt = json.loads(raw)
            received_events.append(evt)
            if (
                evt.get("type") == "tool.approval_required"
                and evt.get("payload", {}).get("id") == approval_id
            ):
                break

        assert any(
            e.get("type") == "tool.approval_required"
            and e.get("payload", {}).get("id") == approval_id
            for e in received_events
        )

        # Operator approves via existing REST endpoint
        resolve_res = client.post(
            f"/api/approvals/{approval_id}/resolve",
            json={"decision": ApprovalDecision.APPROVE_ONCE.value},
        )
        assert resolve_res.status_code == 200
        assert resolve_res.json()["status"] == "approved_and_executed"

    # Poll A2A task status: must have resumed and transitioned cleanly to completed
    get_res = client.post(
        "/a2a",
        json={
            "jsonrpc": "2.0",
            "id": "req-appr-get",
            "method": "tasks/get",
            "params": {"id": task_id},
        },
    )
    assert get_res.status_code == 200
    updated_task = get_res.json()["result"]
    assert updated_task["status"]["state"] == TaskState.COMPLETED.value
    assert any(
        a["name"] == "supervised-execution-result" for a in updated_task["artifacts"]
    )


@pytest.mark.asyncio
async def test_secret_redaction_before_sqlite_memory_persistence():
    """
    4. An incoming A2A payload containing mock API keys/tokens is redacted before hitting SQLite memory/.
    """
    mock_openai_key = "sk-proj-MockSecretKey1234567890abcdef"
    mock_github_token = "ghp_MockGitHubSecretToken1234567890"
    session_id = "session_a2a_secret_redaction"

    app = create_app()
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://testserver"
    ) as client:
        res = await client.post(
            "/a2a",
            json={
                "jsonrpc": "2.0",
                "id": "req-secret-1",
                "method": "message/send",
                "params": {
                    "message": {
                        "role": "user",
                        "contextId": session_id,
                        "parts": [
                            {
                                "kind": "text",
                                "text": (
                                    f"Configure deployment with OPENAI_API_KEY={mock_openai_key} "
                                    f"and token {mock_github_token}"
                                ),
                            }
                        ],
                        "metadata": {"api_key": mock_openai_key},
                    }
                },
            },
        )
        assert res.status_code == 200
        assert res.json()["error"] is None

    # Inspect persisted SQLite memory rows directly
    memories = db_mod.db.search_memories(session_id=session_id, limit=20)
    assert len(memories) >= 1
    for mem in memories:
        assert mock_openai_key not in mem.content
        assert mock_github_token not in mem.content
        assert "[REDACTED]" in mem.content
        serialized_meta = json.dumps(mem.metadata)
        assert mock_openai_key not in serialized_meta
        assert mock_github_token not in serialized_meta


@pytest.mark.asyncio
async def test_stale_version_writes_do_not_overwrite_newer_adrs_or_checkpoints():
    """
    5. Concurrency check: Stale version writes from an A2A task do not silently overwrite
       newer ADRs or checkpoints.
    """
    session_id = "session_a2a_concurrency"

    # Seed v1 ADR and advance it to v2
    adr_v1 = memory_engine.record_decision(
        title="ADR-CONC-01",
        context="Initial context",
        decision="Use WAL mode (v1)",
        session_id=session_id,
    )
    adr_v2 = adr_v1.model_copy(
        update={
            "decision": "Use WAL mode with busy_timeout=5000 (v2)",
            "created_at": adr_v1.created_at + timedelta(seconds=10),
        }
    )
    db_mod.db.save_decision(adr_v2)

    # Seed v1 Checkpoint and advance it to v2
    chk_v1 = memory_engine.checkpoint(
        session_id=session_id,
        agent_id="ag_primary",
        state_summary="Checkpoint v1",
        active_task="Task v1",
    )
    chk_v2 = chk_v1.model_copy(
        update={
            "state_summary": "Checkpoint v2 (newer)",
            "timestamp": chk_v1.timestamp + timedelta(seconds=10),
            "metadata": {"version": 2},
        }
    )
    db_mod.db.save_checkpoint(chk_v2)

    app = create_app()
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app), base_url="http://testserver"
    ) as client:
        # Stale ADR write with expected_version=1 (current is 2)
        stale_adr_res = await client.post(
            "/a2a",
            json={
                "jsonrpc": "2.0",
                "id": "req-stale-adr",
                "method": "message/send",
                "params": {
                    "message": {
                        "role": "user",
                        "contextId": session_id,
                        "parts": [
                            {
                                "kind": "data",
                                "data": {
                                    "write_decision": {
                                        "id": adr_v1.id,
                                        "session_id": session_id,
                                        "title": "ADR-CONC-01",
                                        "context": "Stale context",
                                        "decision": "STALE OVERWRITE ATTEMPT",
                                        "expected_version": 1,
                                        "created_at": datetime.now(UTC).isoformat(),
                                    }
                                },
                            }
                        ],
                    }
                },
            },
        )
        assert stale_adr_res.status_code == 200
        adr_body = stale_adr_res.json()
        assert adr_body["error"] is not None
        assert adr_body["error"]["code"] == -32009

        # Stale Checkpoint write with expected_version=1 (current is 2)
        stale_chk_res = await client.post(
            "/a2a",
            json={
                "jsonrpc": "2.0",
                "id": "req-stale-chk",
                "method": "message/send",
                "params": {
                    "message": {
                        "role": "user",
                        "contextId": session_id,
                        "parts": [
                            {
                                "kind": "data",
                                "data": {
                                    "write_checkpoint": {
                                        "id": chk_v1.id,
                                        "session_id": session_id,
                                        "agent_id": "ag_stale_a2a",
                                        "state_summary": "STALE CHECKPOINT OVERWRITE",
                                        "expected_version": 1,
                                    }
                                },
                            }
                        ],
                    }
                },
            },
        )
        assert stale_chk_res.status_code == 200
        chk_body = stale_chk_res.json()
        assert chk_body["error"] is not None
        assert chk_body["error"]["code"] == -32009

    # Verify newer ADR and Checkpoint were NOT overwritten
    stored_adr = db_mod.db.get_decision(adr_v1.id)
    assert stored_adr is not None
    assert stored_adr.decision == "Use WAL mode with busy_timeout=5000 (v2)"

    stored_chk = db_mod.db.get_checkpoint(chk_v1.id)
    assert stored_chk is not None
    assert stored_chk.state_summary == "Checkpoint v2 (newer)"


def test_eight_state_lifecycle_mapping():
    """Verify all 8 ContextOS AgentStatus values map cleanly to standard A2A TaskState values."""
    expected = {
        AgentStatus.IDLE: TaskState.SUBMITTED,
        AgentStatus.STARTING: TaskState.SUBMITTED,
        AgentStatus.RUNNING: TaskState.WORKING,
        AgentStatus.WAITING_APPROVAL: TaskState.INPUT_REQUIRED,
        AgentStatus.PAUSED: TaskState.INPUT_REQUIRED,
        AgentStatus.COMPLETED: TaskState.COMPLETED,
        AgentStatus.FAILED: TaskState.FAILED,
        AgentStatus.STOPPED: TaskState.CANCELED,
    }
    assert set(AgentStatus) == set(expected.keys())
    for status, expected_state in expected.items():
        assert map_agent_status_to_task_state(status) == expected_state
