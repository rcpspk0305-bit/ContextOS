from __future__ import annotations

import re
from datetime import datetime
from typing import Any

import contextos.storage.db as db_mod
from contextos.a2a.models import (
    ENVELOPE_MIME_TYPE,
    A2AMessage,
    Artifact,
    DataPart,
    TextPart,
)
from contextos.analytics.engine import analytics_engine
from contextos.config import settings
from contextos.context.compiler import context_compiler
from contextos.memory.engine import memory_engine
from contextos.models.analytics import TokenRecord
from contextos.models.context import ContextBundle
from contextos.models.memory import (
    Checkpoint,
    DecisionRecord,
    MemoryItem,
    MemoryType,
    UniversalSessionEnvelope,
)

REDACTED = "[REDACTED]"

# Patterns for common API keys, bearer tokens, and key=value secret assignments
_SECRET_VALUE_PATTERNS: tuple[re.Pattern[str], ...] = (
    # OpenAI / Anthropic / Stripe-like sk-... tokens
    re.compile(r"\bsk-(?:proj-|ant-|live-|test-)?[A-Za-z0-9_\-]{12,}\b"),
    # Google API keys
    re.compile(r"\bAIza[0-9A-Za-z_\-]{20,}\b"),
    # GitHub personal/OAuth tokens
    re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{16,}\b"),
    re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b"),
    # Slack tokens
    re.compile(r"\bxox[baprs]-[0-9A-Za-z\-]{10,}\b"),
    # AWS Access Key IDs
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    # Bearer tokens
    re.compile(r"(?i)(Bearer\s+)[A-Za-z0-9\-._~+/]+=*"),
)

_SENSITIVE_ASSIGNMENT_RE = re.compile(
    r"(?i)(\b[A-Z0-9_]*(?:"
    + "|".join(re.escape(p) for p in settings.SENSITIVE_KEY_PATTERNS)
    + r")[A-Z0-9_]*\b\s*[:=]\s*)(['\"]?)([^\s'\",;}{]+)\2"
)


def _is_sensitive_key(key: str) -> bool:
    upper = key.upper()
    return any(pattern in upper for pattern in settings.SENSITIVE_KEY_PATTERNS)


def redact_secrets(text: str) -> str:
    """Sanitize untrusted text by removing NUL bytes and redacting secret patterns."""
    cleaned = text.replace("\x00", "")
    # Redact key=value / key: value assignments matching sensitive key patterns
    cleaned = _SENSITIVE_ASSIGNMENT_RE.sub(
        lambda m: f"{m.group(1)}{m.group(2)}{REDACTED}{m.group(2)}", cleaned
    )
    for pattern in _SECRET_VALUE_PATTERNS:
        if pattern.groups:
            cleaned = pattern.sub(lambda m: f"{m.group(1)}{REDACTED}", cleaned)
        else:
            cleaned = pattern.sub(REDACTED, cleaned)
    return cleaned


def redact_data(value: Any) -> Any:
    """Recursively sanitize and redact secrets inside structured A2A payloads."""
    if isinstance(value, str):
        return redact_secrets(value)
    if isinstance(value, list):
        return [redact_data(item) for item in value]
    if isinstance(value, dict):
        sanitized: dict[str, Any] = {}
        for k, v in value.items():
            key_str = str(k)
            if _is_sensitive_key(key_str) and not isinstance(v, (dict, list)):
                sanitized[key_str] = REDACTED
            else:
                sanitized[key_str] = redact_data(v)
        return sanitized
    return value


class A2ASessionBridge:
    """
    Bridges A2A protocol contextIds, Messages, and Artifacts to ContextOS
    sessions, checkpoints, deterministic context compilation, and analytics.
    """

    def map_context_to_session(self, context_id: str) -> str:
        """Map A2A contextId 1:1 to a ContextOS session_id."""
        cleaned = redact_secrets(context_id).strip()
        if not cleaned:
            raise ValueError("A2A contextId must be a non-empty string")
        return cleaned

    def extract_text(self, message: A2AMessage) -> str:
        """Extract and sanitize all TextPart contents from an incoming A2A message."""
        chunks = [
            redact_secrets(part.text)
            for part in message.parts
            if isinstance(part, TextPart)
        ]
        return "\n".join(c for c in chunks if c).strip()

    def extract_envelope_payload(self, message: A2AMessage) -> dict[str, Any] | None:
        """Extract and sanitize the first Universal Session Envelope / checkpoint DataPart."""
        for part in message.parts:
            if isinstance(part, DataPart):
                data = redact_data(part.data)
                if not isinstance(data, dict):
                    continue
                if part.mimeType == ENVELOPE_MIME_TYPE or any(
                    k in data
                    for k in (
                        "envelope",
                        "checkpoint_id",
                        "session_id",
                        "universal_envelope",
                    )
                ):
                    return data
        return None

    async def ingest_external_message(
        self,
        context_id: str,
        message: A2AMessage,
        project_id: str = "contextos",
    ) -> MemoryItem | None:
        """
        Treat incoming external A2A messages as untrusted input:
        redact secrets and sanitize before persisting to SQLite memory/.
        """
        session_id = self.map_context_to_session(context_id)
        text = self.extract_text(message)
        if not text:
            return None

        sanitized_meta = redact_data(
            {
                "protocol": "a2a",
                "a2a_message_id": message.messageId,
                "a2a_role": message.role,
                **message.metadata,
            }
        )
        return await memory_engine.remember(
            content=text,
            memory_type=MemoryType.EPISODIC,
            project_id=project_id,
            session_id=session_id,
            tags=["a2a", "external"],
            metadata=sanitized_meta if isinstance(sanitized_meta, dict) else {},
        )

    def build_handoff_artifact(
        self,
        session_id: str,
        checkpoint: Checkpoint | None = None,
        envelope: UniversalSessionEnvelope | None = None,
        name: str = "contextos-session-envelope",
    ) -> Artifact:
        """
        Build an outgoing A2A Artifact carrying a compact pass-by-reference
        Universal Session Envelope / Checkpoint (zero raw chat transcript replay).
        """
        resolved_chk = checkpoint
        if resolved_chk is None:
            checkpoints = db_mod.db.list_checkpoints(session_id=session_id, limit=1)
            if checkpoints:
                resolved_chk = checkpoints[0]

        resolved_env = envelope or db_mod.db.get_session_envelope(session_id)
        if resolved_env is None:
            resolved_env = UniversalSessionEnvelope(
                session_id=session_id,
                source_agent="a2a",
                title=(
                    resolved_chk.active_task
                    if resolved_chk and resolved_chk.active_task
                    else f"Session {session_id}"
                ),
                summary=redact_secrets(resolved_chk.state_summary)
                if resolved_chk
                else "",
                turns=[],  # Pass-by-reference invariant: never attach raw chat replays
                artifacts=list(resolved_chk.modified_files) if resolved_chk else [],
                decisions=list(resolved_chk.open_decisions) if resolved_chk else [],
            )
            db_mod.db.save_session_envelope(resolved_env)
        else:
            # Ensure pass-by-reference invariant on outgoing artifacts (strip raw turns)
            resolved_env = resolved_env.model_copy(
                update={
                    "summary": redact_secrets(resolved_env.summary),
                    "turns": [],
                }
            )

        payload: dict[str, Any] = {
            "mime_type": ENVELOPE_MIME_TYPE,
            "session_id": session_id,
            "checkpoint_id": resolved_chk.id if resolved_chk else None,
            "version": int(resolved_chk.metadata.get("version", 1))
            if resolved_chk
            else 1,
            "envelope": resolved_env.model_dump(mode="json"),
        }
        if resolved_chk is not None:
            payload["checkpoint"] = {
                "id": resolved_chk.id,
                "session_id": resolved_chk.session_id,
                "agent_id": resolved_chk.agent_id,
                "active_task": redact_secrets(resolved_chk.active_task),
                "state_summary": redact_secrets(resolved_chk.state_summary),
                "modified_files": resolved_chk.modified_files,
                "open_decisions": resolved_chk.open_decisions,
                "context_tokens_used": resolved_chk.context_tokens_used,
                "version": int(resolved_chk.metadata.get("version", 1)),
            }

        return Artifact(
            name=name,
            description="Compact ContextOS Universal Session Envelope & Checkpoint pointer (pass-by-reference).",
            parts=[
                DataPart(
                    kind="data",
                    mimeType=ENVELOPE_MIME_TYPE,
                    data=payload,
                    metadata={"pass_by_reference": True},
                )
            ],
            metadata={
                "session_id": session_id,
                "checkpoint_id": resolved_chk.id if resolved_chk else None,
            },
        )

    async def resolve_incoming_handoff(
        self,
        context_id: str,
        envelope_payload: dict[str, Any],
        intent: str,
        task_id: str,
        agent_id: str | None = None,
        budget: int = 8000,
        project_id: str = "contextos",
        provider: str = "A2A",
        model: str = "gpt-4o",
    ) -> tuple[ContextBundle, TokenRecord, dict[str, Any] | None]:
        """
        Resolve an incoming A2A envelope/checkpoint pointer through memory/ and the
        4-tier deterministic context compiler, and record candidate vs. dispatched tokens
        in analytics/.
        """
        session_id = self.map_context_to_session(context_id)
        sanitized_payload = redact_data(envelope_payload)
        if not isinstance(sanitized_payload, dict):
            sanitized_payload = {}

        resumption: dict[str, Any] | None = None
        checkpoint_id = sanitized_payload.get("checkpoint_id")
        if not checkpoint_id and isinstance(sanitized_payload.get("checkpoint"), dict):
            checkpoint_id = sanitized_payload["checkpoint"].get("id")

        source_session_id = sanitized_payload.get("session_id")
        if not source_session_id and isinstance(
            sanitized_payload.get("envelope"), dict
        ):
            source_session_id = sanitized_payload["envelope"].get("session_id")

        # 1. Resolve checkpoint pointer via memory_engine (pass-by-reference)
        if checkpoint_id:
            try:
                resumption = memory_engine.resume(str(checkpoint_id))
            except ValueError:
                resumption = None
        elif source_session_id:
            try:
                resumption = memory_engine.resume(str(source_session_id))
            except ValueError:
                resumption = None

        # 2. Persist sanitized envelope reference if provided
        raw_env = sanitized_payload.get("envelope")
        if isinstance(raw_env, dict):
            env_obj = UniversalSessionEnvelope(
                session_id=session_id,
                source_agent=str(raw_env.get("source_agent", "a2a")),
                title=redact_secrets(
                    str(raw_env.get("title", f"A2A Handoff {session_id}"))
                ),
                summary=redact_secrets(str(raw_env.get("summary", ""))),
                turns=[],
                artifacts=[str(a) for a in raw_env.get("artifacts", [])],
                decisions=[str(d) for d in raw_env.get("decisions", [])],
            )
            db_mod.db.save_session_envelope(env_obj)

        # 3. Compile 4-tier deterministic context bundle
        active_task = (
            resumption["resumed_task"]
            if resumption and resumption.get("resumed_task")
            else redact_secrets(intent)
        )
        compile_session = (
            resumption["checkpoint"].session_id
            if resumption and resumption.get("checkpoint")
            else session_id
        )
        # Collect graph anchor refs if present in envelope payload or checkpoint modified_files
        anchor_refs: list[str] = []
        raw_anchors = sanitized_payload.get("anchor_refs")
        if isinstance(raw_anchors, list):
            anchor_refs.extend(str(a) for a in raw_anchors if a)
        if resumption and resumption.get("checkpoint"):
            for mf in resumption["checkpoint"].modified_files:
                if mf and mf not in anchor_refs:
                    anchor_refs.append(str(mf))
        if isinstance(raw_env, dict):
            for art in raw_env.get("artifacts", []):
                if art and str(art) not in anchor_refs:
                    anchor_refs.append(str(art))

        bundle = await context_compiler.compile(
            intent=redact_secrets(intent) or active_task,
            active_task=active_task,
            session_id=compile_session,
            budget=budget,
            anchor_refs=anchor_refs or None,
        )

        # 4. Record auditable candidate_tokens vs. dispatched_tokens in analytics/
        token_record = analytics_engine.record_event(
            project_id=project_id,
            session_id=session_id,
            agent_id=agent_id,
            task_id=task_id,
            provider=provider,
            model=model,
            candidate_tokens=bundle.candidate_tokens,
            selected_tokens=bundle.total_tokens,
            output_tokens=0,
            estimated=True,
            metadata={
                "protocol": "a2a",
                "a2a_task_id": task_id,
                "context_id": context_id,
                "checkpoint_id": checkpoint_id,
                "bundle_id": bundle.id,
                "dispatched_tokens": bundle.total_tokens,
            },
        )

        return bundle, token_record, resumption

    def save_checkpoint_versioned(
        self,
        checkpoint: Checkpoint,
        expected_version: int | None = None,
    ) -> Checkpoint:
        """Sanitize and atomically save a checkpoint with optimistic version checking."""
        sanitized = checkpoint.model_copy(
            update={
                "state_summary": redact_secrets(checkpoint.state_summary),
                "active_task": redact_secrets(checkpoint.active_task),
                "metadata": redact_data(checkpoint.metadata),
            }
        )
        return db_mod.db.save_checkpoint_checked(
            sanitized, expected_version=expected_version
        )

    def save_decision_versioned(
        self,
        decision: DecisionRecord,
        expected_version: int | None = None,
        expected_created_at: datetime | None = None,
    ) -> DecisionRecord:
        """Sanitize and atomically save an ADR with optimistic version checking."""
        sanitized = decision.model_copy(
            update={
                "title": redact_secrets(decision.title),
                "context": redact_secrets(decision.context),
                "decision": redact_secrets(decision.decision),
                "consequences": redact_secrets(decision.consequences),
                "alternatives_considered": [
                    redact_secrets(a) for a in decision.alternatives_considered
                ],
            }
        )
        return db_mod.db.save_decision_checked(
            sanitized,
            expected_version=expected_version,
            expected_created_at=expected_created_at,
        )


a2a_bridge = A2ASessionBridge()
