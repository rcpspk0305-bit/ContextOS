from __future__ import annotations

import httpx
import pytest

from contextos.a2a.models import AgentCard, TaskState
from tests.e2e.conftest import E2EEnvironment, LiveServerHandle

pytestmark = pytest.mark.e2e

# Expected backward-compatible FastMCP tool surface (17 original + 3 knowledge-graph tools)
EXPECTED_MCP_TOOLS: frozenset[str] = frozenset(
    {
        "project_get",
        "project_status",
        "context_build",
        "context_search",
        "memory_search",
        "memory_remember",
        "memory_decision_add",
        "session_checkpoint",
        "session_resume",
        "session_import",
        "agent_list",
        "agent_status",
        "agent_delegate",
        "task_get",
        "task_update",
        "git_diff_summary",
        "token_metrics",
        "contextos_graph_neighbors",
        "contextos_link_memory",
        "contextos_list_proposed_rules",
    }
)


def test_agent_card_v1_required_fields_on_live_server(live_server: LiveServerHandle):
    """
    Validate GET /.well-known/agent-card.json over a real TCP socket against A2A v1.0
    required fields (name, description, version, skills, supportedInterfaces, url).
    """
    resp = httpx.get(f"{live_server.base_url}/.well-known/agent-card.json", timeout=5.0)
    assert resp.status_code == 200
    payload = resp.json()

    # Validate strict Pydantic schema
    card = AgentCard.model_validate(payload)
    assert card.name
    assert card.description
    assert card.version
    assert card.url == f"{live_server.base_url}/a2a"
    assert len(card.skills) >= 3
    assert len(card.supportedInterfaces) >= 1
    assert card.supportedInterfaces[0].url == f"{live_server.base_url}/a2a"
    assert card.supportedInterfaces[0].protocolBinding == "JSONRPC"


def test_a2a_task_outcome_states_across_send_get_cancel(live_server: LiveServerHandle):
    """
    Explicitly inspect `task.status.state` (not just HTTP 200) across:
    - message/send -> completed
    - message/send (gated) -> input-required -> tasks/get -> tasks/cancel -> canceled
    - tasks/get on unknown id -> JSON-RPC error -32001
    """
    a2a_url = f"{live_server.base_url}/a2a"

    # 1. Completed outcome
    r_comp = httpx.post(
        a2a_url,
        json={
            "jsonrpc": "2.0",
            "id": "conf-1",
            "method": "message/send",
            "params": {
                "message": {
                    "role": "user",
                    "contextId": "sess-conf-complete",
                    "parts": [
                        {"kind": "text", "text": "Compile context for auth review"}
                    ],
                }
            },
        },
        timeout=10.0,
    )
    assert r_comp.status_code == 200
    comp_body = r_comp.json()
    assert comp_body["error"] is None
    assert comp_body["result"]["status"]["state"] == TaskState.COMPLETED.value

    # 2. Input-required -> GetTask -> CancelTask -> Canceled
    r_gate = httpx.post(
        a2a_url,
        json={
            "jsonrpc": "2.0",
            "id": "conf-2",
            "method": "message/send",
            "params": {
                "message": {
                    "role": "user",
                    "contextId": "sess-conf-cancel",
                    "parts": [{"kind": "text", "text": "run echo pending_cancel"}],
                }
            },
        },
        timeout=10.0,
    )
    assert r_gate.status_code == 200
    gate_task = r_gate.json()["result"]
    assert gate_task["status"]["state"] == TaskState.INPUT_REQUIRED.value
    task_id = gate_task["id"]

    r_get = httpx.post(
        a2a_url,
        json={
            "jsonrpc": "2.0",
            "id": "conf-3",
            "method": "tasks/get",
            "params": {"id": task_id},
        },
        timeout=5.0,
    )
    assert r_get.status_code == 200
    assert r_get.json()["result"]["status"]["state"] == TaskState.INPUT_REQUIRED.value

    r_cancel = httpx.post(
        a2a_url,
        json={
            "jsonrpc": "2.0",
            "id": "conf-4",
            "method": "tasks/cancel",
            "params": {"id": task_id},
        },
        timeout=5.0,
    )
    assert r_cancel.status_code == 200
    assert r_cancel.json()["result"]["status"]["state"] == TaskState.CANCELED.value

    # 3. Unknown task returns standard JSON-RPC error -32001
    r_missing = httpx.post(
        a2a_url,
        json={
            "jsonrpc": "2.0",
            "id": "conf-5",
            "method": "tasks/get",
            "params": {"id": "task_does_not_exist"},
        },
        timeout=5.0,
    )
    assert r_missing.status_code == 200
    assert r_missing.json()["error"]["code"] == -32001


@pytest.mark.asyncio
async def test_fastmcp_tool_surface_and_schema_snapshot(e2e_env: E2EEnvironment):
    """
    Snapshot-verify all registered FastMCP tools and their JSON input schemas through a real
    MCP ClientSession so no backward-breaking drift slips into the tool contract.
    """
    tools = await e2e_env.list_mcp_tools()
    tool_map = {t.name: t for t in tools}

    # All 20 expected tools must exist without regressions
    missing = EXPECTED_MCP_TOOLS - set(tool_map.keys())
    assert not missing, f"Missing expected MCP tools: {sorted(missing)}"

    # Every tool must have a valid JSON Schema object and non-empty description
    for name in EXPECTED_MCP_TOOLS:
        tool = tool_map[name]
        assert tool.description and tool.description.strip(), (
            f"Tool '{name}' missing description"
        )
        schema = tool.inputSchema
        assert isinstance(schema, dict) and schema.get("type") == "object"

    # Spot-check critical required fields on core handoff & graph tools
    assert "intent" in tool_map["context_build"].inputSchema["properties"]
    assert "session_id" in tool_map["session_checkpoint"].inputSchema["properties"]
    assert (
        "anchor_refs" in tool_map["contextos_graph_neighbors"].inputSchema["properties"]
    )
    assert "source_ref" in tool_map["contextos_link_memory"].inputSchema["properties"]
    assert (
        "limit" in tool_map["contextos_list_proposed_rules"].inputSchema["properties"]
    )
