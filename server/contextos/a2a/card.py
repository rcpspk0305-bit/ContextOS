from __future__ import annotations

from contextos.a2a.models import (
    ENVELOPE_MIME_TYPE,
    AgentCapabilities,
    AgentCard,
    AgentInterface,
    AgentProvider,
    AgentSkill,
)
from contextos.config import settings


def build_agent_card() -> AgentCard:
    """Build an A2A AgentCard dynamically aligned with the daemon host, port, and skills."""
    base_url = f"http://{settings.HOST}:{settings.PORT}"
    return AgentCard(
        name="ContextOS AI Operating Layer",
        description=(
            "Local-first AI supervisor, deterministic 4-tier context broker, and "
            "pass-by-reference session handoff daemon."
        ),
        url=f"{base_url}/a2a",
        version="0.1.0",
        provider=AgentProvider(
            organization="ContextOS",
            url=base_url,
        ),
        supportedInterfaces=[
            AgentInterface(
                url=f"{base_url}/a2a",
                protocolBinding="JSONRPC",
            )
        ],
        capabilities=AgentCapabilities(
            streaming=False,
            pushNotifications=False,
            stateTransitionHistory=True,
        ),
        defaultInputModes=["text/plain", "application/json", ENVELOPE_MIME_TYPE],
        defaultOutputModes=["text/plain", "application/json", ENVELOPE_MIME_TYPE],
        skills=[
            AgentSkill(
                id="context-compilation",
                name="Deterministic Context Compilation",
                description=(
                    "Compile a 4-tier token-budgeted context bundle (System, Task, Memory/ADRs, "
                    "AST-compressed Source) with auditable candidate vs. dispatched token telemetry."
                ),
                tags=["context", "ast-compression", "token-budget", "analytics"],
                examples=[
                    "Compile context for reviewing database pooling changes within 8000 tokens",
                ],
                inputModes=["text/plain", "application/json", ENVELOPE_MIME_TYPE],
                outputModes=["application/json", ENVELOPE_MIME_TYPE],
            ),
            AgentSkill(
                id="checkpoint-handoff",
                name="Pass-by-Reference Checkpoint Handoffs",
                description=(
                    "Create and resume compact Universal Session Envelopes and checkpoints across "
                    "agents without raw chat transcript replays."
                ),
                tags=["handoff", "checkpoint", "memory", "adr", "envelope"],
                examples=[
                    "Resume session from checkpoint pointer and compile targeted context",
                ],
                inputModes=["application/json", ENVELOPE_MIME_TYPE],
                outputModes=["application/json", ENVELOPE_MIME_TYPE],
            ),
            AgentSkill(
                id="supervised-execution",
                name="Supervised Tool & Command Execution",
                description=(
                    "Execute workspace operations under path jailing, OS process-group isolation, "
                    "and human-in-the-loop approval gates that suspend tasks in input-required."
                ),
                tags=["runtime", "approval-gate", "sandbox", "supervision"],
                examples=[
                    "run pytest -q",
                    "run git push origin main",
                ],
                inputModes=["text/plain", "application/json"],
                outputModes=["text/plain", "application/json"],
            ),
        ],
    )
