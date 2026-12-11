from __future__ import annotations

import uuid
from datetime import UTC, datetime
from enum import Enum
from typing import Annotated, Any, Literal

from pydantic import BaseModel, Field

ENVELOPE_MIME_TYPE = "application/vnd.contextos.envelope+json"
A2A_PROTOCOL_VERSION = "0.2.6"


class TaskState(str, Enum):
    """Standard Agent2Agent (A2A) Task lifecycle states."""

    SUBMITTED = "submitted"
    WORKING = "working"
    INPUT_REQUIRED = "input-required"
    COMPLETED = "completed"
    FAILED = "failed"
    REJECTED = "rejected"
    CANCELED = "canceled"


class TextPart(BaseModel):
    kind: Literal["text"] = "text"
    text: str
    metadata: dict[str, Any] = Field(default_factory=dict)


class DataPart(BaseModel):
    kind: Literal["data"] = "data"
    data: dict[str, Any]
    mimeType: str = "application/json"
    metadata: dict[str, Any] = Field(default_factory=dict)


Part = Annotated[TextPart | DataPart, Field(discriminator="kind")]


class A2AMessage(BaseModel):
    messageId: str = Field(default_factory=lambda: f"msg_{uuid.uuid4().hex[:12]}")
    role: Literal["user", "agent"] = "user"
    parts: list[Part] = Field(default_factory=list)
    contextId: str | None = None
    taskId: str | None = None
    metadata: dict[str, Any] = Field(default_factory=dict)


class Artifact(BaseModel):
    artifactId: str = Field(default_factory=lambda: f"art_{uuid.uuid4().hex[:12]}")
    name: str
    description: str | None = None
    parts: list[Part] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)


class TaskStatus(BaseModel):
    state: TaskState
    message: A2AMessage | None = None
    timestamp: str = Field(default_factory=lambda: datetime.now(UTC).isoformat())


class A2ATask(BaseModel):
    id: str = Field(default_factory=lambda: f"task_{uuid.uuid4().hex[:12]}")
    contextId: str
    status: TaskStatus
    history: list[A2AMessage] = Field(default_factory=list)
    artifacts: list[Artifact] = Field(default_factory=list)
    metadata: dict[str, Any] = Field(default_factory=dict)


class AgentProvider(BaseModel):
    organization: str
    url: str


class AgentCapabilities(BaseModel):
    streaming: bool = False
    pushNotifications: bool = False
    stateTransitionHistory: bool = True


class AgentSkill(BaseModel):
    id: str
    name: str
    description: str
    tags: list[str] = Field(default_factory=list)
    examples: list[str] = Field(default_factory=list)
    inputModes: list[str] = Field(
        default_factory=lambda: ["text/plain", "application/json"]
    )
    outputModes: list[str] = Field(
        default_factory=lambda: ["text/plain", "application/json"]
    )


class AgentInterface(BaseModel):
    url: str
    protocolBinding: str = "JSONRPC"


class AgentCard(BaseModel):
    name: str
    description: str
    url: str
    version: str
    protocolVersion: str = A2A_PROTOCOL_VERSION
    provider: AgentProvider
    supportedInterfaces: list[AgentInterface] = Field(default_factory=list)
    capabilities: AgentCapabilities = Field(default_factory=AgentCapabilities)
    defaultInputModes: list[str] = Field(
        default_factory=lambda: ["text/plain", "application/json", ENVELOPE_MIME_TYPE]
    )
    defaultOutputModes: list[str] = Field(
        default_factory=lambda: ["text/plain", "application/json", ENVELOPE_MIME_TYPE]
    )
    skills: list[AgentSkill] = Field(default_factory=list)


class JsonRpcRequest(BaseModel):
    jsonrpc: Literal["2.0"] = "2.0"
    id: str | int
    method: str
    params: dict[str, Any] = Field(default_factory=dict)


class JsonRpcError(BaseModel):
    code: int
    message: str
    data: Any | None = None


class JsonRpcResponse(BaseModel):
    jsonrpc: Literal["2.0"] = "2.0"
    id: str | int | None = None
    result: Any | None = None
    error: JsonRpcError | None = None
