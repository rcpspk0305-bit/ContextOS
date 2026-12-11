from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

import contextos.storage.db as db_mod
from contextos.a2a.bridge import a2a_bridge, redact_data, redact_secrets
from contextos.a2a.models import (
    A2AMessage,
    A2ATask,
    Artifact,
    DataPart,
    TaskState,
    TaskStatus,
    TextPart,
)
from contextos.models.agent import AgentRole, AgentStatus
from contextos.models.event import EventEnvelope, EventType
from contextos.models.memory import Checkpoint, DecisionRecord
from contextos.runtime.event_bus import event_bus
from contextos.runtime.supervisor import agent_runtime

_AGENT_STATUS_TO_TASK_STATE: dict[AgentStatus, TaskState] = {
    AgentStatus.IDLE: TaskState.SUBMITTED,
    AgentStatus.STARTING: TaskState.SUBMITTED,
    AgentStatus.RUNNING: TaskState.WORKING,
    AgentStatus.WAITING_APPROVAL: TaskState.INPUT_REQUIRED,
    AgentStatus.PAUSED: TaskState.INPUT_REQUIRED,
    AgentStatus.COMPLETED: TaskState.COMPLETED,
    AgentStatus.FAILED: TaskState.FAILED,
    AgentStatus.STOPPED: TaskState.CANCELED,
}


def map_agent_status_to_task_state(status: AgentStatus) -> TaskState:
    """Map ContextOS's 8-state AgentStatus lifecycle to standard A2A TaskState values."""
    return _AGENT_STATUS_TO_TASK_STATE[status]


def _extract_structured_data(message: A2AMessage) -> dict[str, Any] | None:
    for part in message.parts:
        if isinstance(part, DataPart):
            sanitized = redact_data(part.data)
            if isinstance(sanitized, dict):
                return sanitized
    return None


def _is_shell_intent(text: str) -> bool:
    lower = text.lower().strip()
    return lower.startswith("$") or "run " in lower or "execute " in lower


class A2ATaskExecutor:
    """
    Thin A2A task execution adapter bridging A2A tasks to ContextOS AgentRuntime,
    ApprovalPolicy, MemoryEngine, ContextCompiler, and EventBus.
    """

    def __init__(self) -> None:
        self._tasks: dict[str, A2ATask] = {}
        self._agent_to_task: dict[str, str] = {}
        self._approval_to_task: dict[str, str] = {}
        event_bus.subscribe(self._on_runtime_event)

    def _on_runtime_event(self, event: EventEnvelope) -> None:
        """
        React to runtime lifecycle and approval resolution events so A2A tasks
        suspended in input-required resume or fail cleanly once a human decides.
        """
        task_id = self._agent_to_task.get(event.agent_id)
        if not task_id:
            return
        task = self._tasks.get(task_id)
        if not task:
            return

        if (
            event.type == EventType.TOOL_COMPLETED
            and task.status.state == TaskState.INPUT_REQUIRED
        ):
            rejected = bool(event.payload.get("rejected"))
            error = event.payload.get("error")
            now_iso = datetime.now(UTC).isoformat()

            if rejected or error:
                reason = str(
                    event.payload.get("message")
                    or error
                    or "Action rejected by operator."
                )
                task.status = TaskStatus(
                    state=TaskState.REJECTED if rejected else TaskState.FAILED,
                    message=A2AMessage(
                        role="agent",
                        contextId=task.contextId,
                        taskId=task.id,
                        parts=[TextPart(text=redact_secrets(reason))],
                    ),
                    timestamp=now_iso,
                )
                agent = agent_runtime.get_agent(event.agent_id)
                if agent:
                    agent.status = AgentStatus.FAILED
                    db_mod.db.save_agent(agent)
            else:
                sanitized_result = redact_data(event.payload.get("result"))
                task.artifacts.append(
                    Artifact(
                        name="supervised-execution-result",
                        description="Output from approval-gated workspace execution.",
                        parts=[
                            DataPart(
                                kind="data",
                                data={
                                    "tool": event.payload.get("tool"),
                                    "result": sanitized_result,
                                },
                            )
                        ],
                    )
                )
                task.artifacts.append(
                    a2a_bridge.build_handoff_artifact(session_id=task.contextId)
                )
                task.status = TaskStatus(
                    state=TaskState.COMPLETED,
                    message=A2AMessage(
                        role="agent",
                        contextId=task.contextId,
                        taskId=task.id,
                        parts=[
                            TextPart(
                                text="Approved action executed and task completed."
                            )
                        ],
                    ),
                    timestamp=now_iso,
                )
                agent = agent_runtime.get_agent(event.agent_id)
                if agent:
                    agent.status = AgentStatus.COMPLETED
                    db_mod.db.save_agent(agent)

        elif event.type == EventType.AGENT_FAILED and task.status.state not in (
            TaskState.COMPLETED,
            TaskState.FAILED,
            TaskState.CANCELED,
        ):
            task.status = TaskStatus(
                state=TaskState.FAILED,
                message=A2AMessage(
                    role="agent",
                    contextId=task.contextId,
                    taskId=task.id,
                    parts=[TextPart(text="Linked ContextOS agent failed.")],
                ),
                timestamp=datetime.now(UTC).isoformat(),
            )

    async def send_message(
        self,
        message: A2AMessage,
        task_id: str | None = None,
        metadata: dict[str, Any] | None = None,
    ) -> A2ATask:
        """Accept an incoming A2A message and execute it through ContextOS core services."""
        context_id = message.contextId or f"a2a_session_{uuid.uuid4().hex[:10]}"
        session_id = a2a_bridge.map_context_to_session(context_id)
        resolved_task_id = task_id or message.taskId or f"task_{uuid.uuid4().hex[:12]}"
        req_meta = redact_data(metadata or {})
        if not isinstance(req_meta, dict):
            req_meta = {}

        sanitized_text = a2a_bridge.extract_text(message)
        structured_data = _extract_structured_data(message)
        envelope_payload = a2a_bridge.extract_envelope_payload(message)

        # Build sanitized incoming message for task history
        sanitized_parts: list[Any] = []
        if sanitized_text:
            sanitized_parts.append(TextPart(text=sanitized_text))
        if structured_data is not None:
            sanitized_parts.append(DataPart(data=structured_data))

        history_msg = A2AMessage(
            messageId=message.messageId,
            role=message.role,
            parts=sanitized_parts,
            contextId=session_id,
            taskId=resolved_task_id,
            metadata=redact_data(message.metadata)
            if isinstance(message.metadata, dict)
            else {},
        )

        # Persist untrusted external text (redacted) into SQLite memory/
        ingested_memory = await a2a_bridge.ingest_external_message(
            context_id=session_id,
            message=message,
            project_id=str(req_meta.get("project_id", "contextos")),
        )

        # Handle explicit version-checked ADR / Checkpoint writes before spawning runtime agent
        if structured_data and (
            "write_decision" in structured_data or "write_checkpoint" in structured_data
        ):
            return self._handle_versioned_write(
                task_id=resolved_task_id,
                session_id=session_id,
                history_msg=history_msg,
                structured_data=structured_data,
                metadata=req_meta,
            )

        # Create and start a supervised ContextOS agent bound 1:1 to this session_id
        agent = agent_runtime.create_agent(
            name=str(req_meta.get("agent_name", f"A2A Worker ({session_id[:16]})")),
            role=AgentRole.CODER,
            provider=str(req_meta.get("provider", "A2A")),
            model=str(req_meta.get("model", "gpt-4o")),
            current_task=sanitized_text or "A2A delegated task",
            context_budget=int(req_meta.get("budget", 8000)),
        )
        agent.session_id = session_id
        db_mod.db.save_agent(agent)
        await agent_runtime.start_agent(agent.id)

        task = A2ATask(
            id=resolved_task_id,
            contextId=session_id,
            status=TaskStatus(
                state=map_agent_status_to_task_state(AgentStatus.RUNNING)
            ),
            history=[history_msg],
            artifacts=[],
            metadata={
                "agent_id": agent.id,
                "session_id": session_id,
                "memory_id": ingested_memory.id if ingested_memory else None,
                **req_meta,
            },
        )
        self._tasks[task.id] = task
        self._agent_to_task[agent.id] = task.id

        # Route 1: Explicit structured tool execution or shell command intent (approval-gated)
        if (structured_data and "action_name" in structured_data) or _is_shell_intent(
            sanitized_text
        ):
            if structured_data and "action_name" in structured_data:
                action_name = str(structured_data["action_name"])
                action_type = str(structured_data.get("action_type", action_name))
                arguments = structured_data.get("arguments", {})
                if not isinstance(arguments, dict):
                    arguments = {}
                affected_resource = str(
                    structured_data.get("affected_resource", "workspace")
                )
                reason = str(
                    structured_data.get(
                        "reason", f"A2A task {task.id} requested {action_name}"
                    )
                )
                exec_res = await agent_runtime.request_tool_execution(
                    agent_id=agent.id,
                    action_name=action_name,
                    action_type=action_type,
                    arguments=arguments,
                    affected_resource=affected_resource,
                    reason=reason,
                )
            else:
                exec_res = await agent_runtime.send_message(agent.id, sanitized_text)

            if exec_res.get("status") == "waiting_approval":
                approval_id = str(exec_res["approval_id"])
                self._approval_to_task[approval_id] = task.id
                task.metadata["approval_id"] = approval_id
                task.metadata["risk_level"] = exec_res.get("risk_level")
                task.status = TaskStatus(
                    state=map_agent_status_to_task_state(AgentStatus.WAITING_APPROVAL),
                    message=A2AMessage(
                        role="agent",
                        contextId=session_id,
                        taskId=task.id,
                        parts=[
                            TextPart(
                                text=str(
                                    exec_res.get(
                                        "message", "Action requires human approval."
                                    )
                                )
                            ),
                            DataPart(
                                data={
                                    "approval_id": approval_id,
                                    "risk_level": exec_res.get("risk_level"),
                                    "status": "PENDING",
                                }
                            ),
                        ],
                    ),
                )
                return task

            # Tool executed directly without requiring approval
            task.artifacts.append(
                Artifact(
                    name="execution-result",
                    parts=[DataPart(data=redact_data(exec_res))],
                )
            )
            task.artifacts.append(
                a2a_bridge.build_handoff_artifact(session_id=session_id)
            )
            agent.status = AgentStatus.COMPLETED
            db_mod.db.save_agent(agent)
            task.status = TaskStatus(
                state=map_agent_status_to_task_state(AgentStatus.COMPLETED),
                message=A2AMessage(
                    role="agent",
                    contextId=session_id,
                    taskId=task.id,
                    parts=[TextPart(text="Action completed.")],
                ),
            )
            return task

        # Route 2: Pass-by-reference handoff / 4-tier context compilation
        budget = int(req_meta.get("budget", 8000))
        bundle, token_record, resumption = await a2a_bridge.resolve_incoming_handoff(
            context_id=session_id,
            envelope_payload=envelope_payload or {"session_id": session_id},
            intent=sanitized_text or "Compile session handoff context",
            task_id=task.id,
            agent_id=agent.id,
            budget=budget,
            project_id=str(req_meta.get("project_id", "contextos")),
            provider=str(req_meta.get("provider", "A2A")),
            model=str(req_meta.get("model", "gpt-4o")),
        )

        # Attach pass-by-reference Universal Session Envelope artifact + compiled bundle metrics
        resumed_chk = resumption["checkpoint"] if resumption else None
        task.artifacts.append(
            a2a_bridge.build_handoff_artifact(
                session_id=session_id,
                checkpoint=resumed_chk,
            )
        )
        task.artifacts.append(
            Artifact(
                name="compiled-context-bundle",
                description="4-tier deterministic token-budgeted context compilation summary.",
                parts=[
                    DataPart(
                        data={
                            "bundle_id": bundle.id,
                            "session_id": session_id,
                            "candidate_tokens": bundle.candidate_tokens,
                            "dispatched_tokens": bundle.total_tokens,
                            "tokens_avoided": bundle.tokens_avoided,
                            "reduction_ratio": bundle.reduction_ratio,
                            "tier_token_counts": bundle.tier_token_counts,
                            "token_record_id": token_record.id,
                            "resumed_checkpoint_id": resumed_chk.id
                            if resumed_chk
                            else None,
                            "compiled_prompt": bundle.compiled_prompt,
                        }
                    )
                ],
            )
        )

        agent.status = AgentStatus.COMPLETED
        db_mod.db.save_agent(agent)
        task.status = TaskStatus(
            state=map_agent_status_to_task_state(AgentStatus.COMPLETED),
            message=A2AMessage(
                role="agent",
                contextId=session_id,
                taskId=task.id,
                parts=[
                    TextPart(
                        text=(
                            f"Compiled deterministic context bundle {bundle.id} "
                            f"({bundle.total_tokens}/{bundle.candidate_tokens} tokens dispatched)."
                        )
                    )
                ],
            ),
        )
        return task

    def _handle_versioned_write(
        self,
        task_id: str,
        session_id: str,
        history_msg: A2AMessage,
        structured_data: dict[str, Any],
        metadata: dict[str, Any],
    ) -> A2ATask:
        artifacts: list[Artifact] = []

        if "write_decision" in structured_data:
            raw_dec = structured_data["write_decision"]
            expected_ver = raw_dec.get("expected_version")
            expected_ts_raw = raw_dec.get("expected_created_at")
            expected_ts = (
                datetime.fromisoformat(expected_ts_raw) if expected_ts_raw else None
            )
            dec_kwargs: dict[str, Any] = {
                "project_id": raw_dec.get("project_id", "contextos"),
                "session_id": raw_dec.get("session_id", session_id),
                "title": str(raw_dec["title"]),
                "context": str(raw_dec["context"]),
                "decision": str(raw_dec["decision"]),
                "consequences": str(raw_dec.get("consequences", "")),
                "status": str(raw_dec.get("status", "accepted")),
                "alternatives_considered": list(
                    raw_dec.get("alternatives_considered", [])
                ),
            }
            if raw_dec.get("id"):
                dec_kwargs["id"] = str(raw_dec["id"])
            if raw_dec.get("created_at"):
                dec_kwargs["created_at"] = datetime.fromisoformat(
                    str(raw_dec["created_at"])
                )

            saved_dec = a2a_bridge.save_decision_versioned(
                DecisionRecord(**dec_kwargs),
                expected_version=int(expected_ver)
                if expected_ver is not None
                else None,
                expected_created_at=expected_ts,
            )
            artifacts.append(
                Artifact(
                    name="decision-record",
                    parts=[DataPart(data=saved_dec.model_dump(mode="json"))],
                )
            )

        if "write_checkpoint" in structured_data:
            raw_chk = structured_data["write_checkpoint"]
            expected_ver = raw_chk.get("expected_version")
            chk_kwargs: dict[str, Any] = {
                "project_id": raw_chk.get("project_id", "contextos"),
                "session_id": raw_chk.get("session_id", session_id),
                "agent_id": str(raw_chk.get("agent_id", "a2a_agent")),
                "state_summary": str(raw_chk["state_summary"]),
                "active_task": str(raw_chk.get("active_task", "")),
                "modified_files": list(raw_chk.get("modified_files", [])),
                "open_decisions": list(raw_chk.get("open_decisions", [])),
                "context_tokens_used": int(raw_chk.get("context_tokens_used", 0)),
                "metadata": dict(raw_chk.get("metadata", {})),
            }
            if raw_chk.get("id"):
                chk_kwargs["id"] = str(raw_chk["id"])
            if raw_chk.get("timestamp"):
                chk_kwargs["timestamp"] = datetime.fromisoformat(
                    str(raw_chk["timestamp"])
                )

            saved_chk = a2a_bridge.save_checkpoint_versioned(
                Checkpoint(**chk_kwargs),
                expected_version=int(expected_ver)
                if expected_ver is not None
                else None,
            )
            artifacts.append(
                a2a_bridge.build_handoff_artifact(
                    session_id=saved_chk.session_id,
                    checkpoint=saved_chk,
                )
            )

        task = A2ATask(
            id=task_id,
            contextId=session_id,
            status=TaskStatus(
                state=TaskState.COMPLETED,
                message=A2AMessage(
                    role="agent",
                    contextId=session_id,
                    taskId=task_id,
                    parts=[TextPart(text="Versioned write committed atomically.")],
                ),
            ),
            history=[history_msg],
            artifacts=artifacts,
            metadata={"session_id": session_id, **metadata},
        )
        self._tasks[task.id] = task
        return task

    def get_task(self, task_id: str) -> A2ATask | None:
        return self._tasks.get(task_id)

    async def cancel_task(self, task_id: str) -> A2ATask:
        task = self._tasks.get(task_id)
        if not task:
            raise KeyError(f"A2A task '{task_id}' not found")

        agent_id = task.metadata.get("agent_id")
        if agent_id:
            try:
                await agent_runtime.stop_agent(str(agent_id))
            except ValueError:
                pass

        task.status = TaskStatus(
            state=map_agent_status_to_task_state(AgentStatus.STOPPED),
            message=A2AMessage(
                role="agent",
                contextId=task.contextId,
                taskId=task.id,
                parts=[TextPart(text="Task canceled.")],
            ),
        )
        return task


a2a_executor = A2ATaskExecutor()
