from __future__ import annotations

import uuid
from datetime import UTC, datetime
from enum import Enum
from typing import Any

from pydantic import BaseModel, Field


class KGNodeKind(str, Enum):
    FILE = "file"
    SYMBOL = "symbol"
    ADR = "adr"
    TASK = "task"
    FAILURE = "failure"
    ENVELOPE = "envelope"
    RULE = "rule"


class KGNodeStatus(str, Enum):
    ACTIVE = "active"
    PROPOSED = "proposed"
    SUPERSEDED = "superseded"
    ARCHIVED = "archived"


class KGRelation(str, Enum):
    DEFINES = "defines"
    IMPORTS = "imports"
    CALLS = "calls"
    GOVERNS = "governs"
    SUPERSEDES = "supersedes"
    FAILED_ON = "failed_on"
    RESOLVED_BY = "resolved_by"
    TOUCHES = "touches"


EDGE_RELATION_PRIORITY: dict[str, int] = {
    KGRelation.GOVERNS.value: 0,
    KGRelation.DEFINES.value: 1,
    KGRelation.CALLS.value: 2,
    KGRelation.IMPORTS.value: 3,
    KGRelation.FAILED_ON.value: 4,
    KGRelation.RESOLVED_BY.value: 5,
    KGRelation.TOUCHES.value: 6,
    KGRelation.SUPERSEDES.value: 7,
}


def utc_now_iso() -> str:
    return datetime.now(UTC).isoformat()


class KGNode(BaseModel):
    id: str = Field(default_factory=lambda: f"kgn_{uuid.uuid4().hex[:12]}")
    kind: KGNodeKind
    canonical_ref: str
    title: str
    metadata: dict[str, Any] = Field(default_factory=dict)
    status: KGNodeStatus = KGNodeStatus.ACTIVE
    version: int = 1
    created_at: str = Field(default_factory=utc_now_iso)
    updated_at: str = Field(default_factory=utc_now_iso)


class KGEdge(BaseModel):
    id: str = Field(default_factory=lambda: f"kge_{uuid.uuid4().hex[:12]}")
    source_id: str
    target_id: str
    relation: KGRelation
    valid_from: str = Field(default_factory=utc_now_iso)
    valid_to: str | None = None
    commit_sha: str | None = None
    weight: float = 1.0
    version: int = 1


class KGNeighborhoodResult(BaseModel):
    nodes: list[KGNode] = Field(default_factory=list)
    edges: list[KGEdge] = Field(default_factory=list)
    hop_distances: dict[str, int] = Field(default_factory=dict)
    stats: dict[str, Any] = Field(default_factory=dict)
