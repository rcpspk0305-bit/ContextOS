from __future__ import annotations

from typing import Any

from fastapi import APIRouter
from pydantic import ValidationError

from contextos.a2a.card import build_agent_card
from contextos.a2a.executor import a2a_executor
from contextos.a2a.models import (
    A2AMessage,
    AgentCard,
    JsonRpcError,
    JsonRpcRequest,
    JsonRpcResponse,
)
from contextos.storage.db import ConcurrencyConflictError

router = APIRouter(tags=["a2a"])


@router.get("/.well-known/agent-card.json", response_model=AgentCard)
def get_agent_card() -> AgentCard:
    """Serve the dynamic A2A AgentCard describing ContextOS capabilities and skills."""
    return build_agent_card()


@router.post("/a2a", response_model=JsonRpcResponse)
async def handle_a2a_rpc(req: JsonRpcRequest) -> JsonRpcResponse:
    """JSON-RPC 2.0 A2A protocol endpoint (message/send, tasks/send, tasks/get, tasks/cancel)."""
    method = req.method
    params: dict[str, Any] = req.params

    try:
        if method in ("message/send", "tasks/send"):
            raw_message = params.get("message")
            if not isinstance(raw_message, dict):
                return JsonRpcResponse(
                    id=req.id,
                    error=JsonRpcError(
                        code=-32602,
                        message="Invalid params: 'message' object is required",
                    ),
                )
            message = A2AMessage.model_validate(raw_message)
            task = await a2a_executor.send_message(
                message=message,
                task_id=params.get("id") or params.get("taskId"),
                metadata=params.get("metadata"),
            )
            return JsonRpcResponse(id=req.id, result=task.model_dump(mode="json"))

        if method == "tasks/get":
            task_id = params.get("id") or params.get("taskId")
            if not task_id:
                return JsonRpcResponse(
                    id=req.id,
                    error=JsonRpcError(
                        code=-32602, message="Invalid params: 'id' is required"
                    ),
                )
            found_task = a2a_executor.get_task(str(task_id))
            if not found_task:
                return JsonRpcResponse(
                    id=req.id,
                    error=JsonRpcError(
                        code=-32001, message=f"Task '{task_id}' not found"
                    ),
                )
            return JsonRpcResponse(id=req.id, result=found_task.model_dump(mode="json"))

        if method == "tasks/cancel":
            task_id = params.get("id") or params.get("taskId")
            if not task_id:
                return JsonRpcResponse(
                    id=req.id,
                    error=JsonRpcError(
                        code=-32602, message="Invalid params: 'id' is required"
                    ),
                )
            try:
                task = await a2a_executor.cancel_task(str(task_id))
            except KeyError as exc:
                return JsonRpcResponse(
                    id=req.id,
                    error=JsonRpcError(code=-32001, message=str(exc)),
                )
            return JsonRpcResponse(id=req.id, result=task.model_dump(mode="json"))

        return JsonRpcResponse(
            id=req.id,
            error=JsonRpcError(code=-32601, message=f"Method not found: '{method}'"),
        )

    except ConcurrencyConflictError as exc:
        return JsonRpcResponse(
            id=req.id,
            error=JsonRpcError(
                code=-32009,
                message=str(exc),
                data={"conflict": True},
            ),
        )
    except ValidationError as exc:
        return JsonRpcResponse(
            id=req.id,
            error=JsonRpcError(
                code=-32602,
                message="Invalid A2A payload",
                data=exc.errors(),
            ),
        )
    except ValueError as exc:
        return JsonRpcResponse(
            id=req.id,
            error=JsonRpcError(code=-32602, message=str(exc)),
        )
