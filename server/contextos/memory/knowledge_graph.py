from __future__ import annotations

import re
from typing import Any

import contextos.storage.db as db_mod
from contextos.config import settings
from contextos.models.graph import (
    EDGE_RELATION_PRIORITY,
    KGEdge,
    KGNeighborhoodResult,
    KGNode,
    KGNodeKind,
    KGNodeStatus,
    KGRelation,
    utc_now_iso,
)

REDACTED = "[REDACTED]"

_SECRET_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"\bsk-(?:proj-|ant-|live-|test-)?[A-Za-z0-9_\-]{12,}\b"),
    re.compile(r"\bAIza[0-9A-Za-z_\-]{20,}\b"),
    re.compile(r"\b(?:ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{16,}\b"),
    re.compile(r"\bgithub_pat_[A-Za-z0-9_]{20,}\b"),
    re.compile(r"\bxox[baprs]-[0-9A-Za-z\-]{10,}\b"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"(?i)(Bearer\s+)[A-Za-z0-9\-._~+/]+=*"),
)

_ASSIGNMENT_RE = re.compile(
    r"(?i)(\b[A-Z0-9_]*(?:"
    + "|".join(re.escape(p) for p in settings.SENSITIVE_KEY_PATTERNS)
    + r")[A-Z0-9_]*\b\s*[:=]\s*)(['\"]?)([^\s'\",;}{]+)\2"
)


def _is_sensitive_key(key: str) -> bool:
    upper = key.upper()
    return any(pattern in upper for pattern in settings.SENSITIVE_KEY_PATTERNS)


def redact_text(text: str) -> str:
    """Redact API keys, tokens, and sensitive key=value assignments from text."""
    cleaned = text.replace("\x00", "")
    cleaned = _ASSIGNMENT_RE.sub(
        lambda m: f"{m.group(1)}{m.group(2)}{REDACTED}{m.group(2)}",
        cleaned,
    )
    for pattern in _SECRET_PATTERNS:
        if pattern.groups:
            cleaned = pattern.sub(lambda m: f"{m.group(1)}{REDACTED}", cleaned)
        else:
            cleaned = pattern.sub(REDACTED, cleaned)
    return cleaned


def redact_metadata(value: Any) -> Any:
    """Recursively redact secrets from node metadata structures before SQLite persistence."""
    if isinstance(value, str):
        return redact_text(value)
    if isinstance(value, list):
        return [redact_metadata(item) for item in value]
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for k, v in value.items():
            key_str = str(k)
            if _is_sensitive_key(key_str) and not isinstance(v, (dict, list)):
                out[key_str] = REDACTED
            else:
                out[key_str] = redact_metadata(v)
        return out
    return value


class KnowledgeGraphService:
    """
    Bi-Temporal Knowledge Graph service backed by local SQLite WAL (`kg_nodes`, `kg_edges`).
    Supports cycle-safe recursive CTE traversal, bi-temporal superseding, failure/rule linking,
    optimistic version locking, and mandatory secret redaction.
    """

    def upsert_node(
        self,
        kind: KGNodeKind,
        canonical_ref: str,
        title: str,
        metadata: dict[str, Any] | None = None,
        status: KGNodeStatus = KGNodeStatus.ACTIVE,
        expected_version: int | None = None,
        created_at: str | None = None,
        updated_at: str | None = None,
    ) -> KGNode:
        sanitized_title = redact_text(title)
        sanitized_meta = redact_metadata(metadata or {})
        now_iso = updated_at or utc_now_iso()
        node = KGNode(
            kind=kind,
            canonical_ref=canonical_ref,
            title=sanitized_title,
            metadata=sanitized_meta if isinstance(sanitized_meta, dict) else {},
            status=status,
            created_at=created_at or now_iso,
            updated_at=now_iso,
        )
        return db_mod.db.upsert_kg_node(node, expected_version=expected_version)

    def get_node(self, node_id_or_ref: str) -> KGNode | None:
        return db_mod.db.get_kg_node(node_id_or_ref)

    def link_nodes(
        self,
        source_ref_or_id: str,
        target_ref_or_id: str,
        relation: KGRelation,
        valid_from: str | None = None,
        valid_to: str | None = None,
        commit_sha: str | None = None,
        weight: float = 1.0,
        expected_version: int | None = None,
    ) -> KGEdge:
        src = db_mod.db.get_kg_node(source_ref_or_id)
        if src is None:
            raise ValueError(f"Source node '{source_ref_or_id}' not found")
        tgt = db_mod.db.get_kg_node(target_ref_or_id)
        if tgt is None:
            raise ValueError(f"Target node '{target_ref_or_id}' not found")

        edge = KGEdge(
            source_id=src.id,
            target_id=tgt.id,
            relation=relation,
            valid_from=valid_from or utc_now_iso(),
            valid_to=valid_to,
            commit_sha=commit_sha,
            weight=weight,
        )
        return db_mod.db.upsert_kg_edge(edge, expected_version=expected_version)

    def invalidate_edge(
        self,
        edge_id: str,
        valid_to: str | None = None,
        expected_version: int | None = None,
    ) -> KGEdge:
        """Close an active edge bi-temporally by setting valid_to (never hard-deleting)."""
        return db_mod.db.close_kg_edge(
            edge_id=edge_id,
            valid_to=valid_to or utc_now_iso(),
            expected_version=expected_version,
        )

    def supersede_node(
        self,
        old_ref_or_id: str,
        new_canonical_ref: str,
        new_title: str,
        kind: KGNodeKind = KGNodeKind.ADR,
        metadata: dict[str, Any] | None = None,
        timestamp: str | None = None,
        commit_sha: str | None = None,
        transfer_governs: bool = True,
    ) -> tuple[KGNode, KGNode, list[KGEdge]]:
        """
        Atomically supersede an older node (e.g. ADR-001) with a newer one (ADR-002):
        - Closes old active governs edges with valid_to = timestamp
        - Sets old node status = 'superseded'
        - Adds new_node --supersedes--> old_node
        - Optionally transfers governs edges to new_node starting at timestamp
        """
        now_iso = timestamp or utc_now_iso()
        sanitized_meta = redact_metadata(metadata or {})
        new_node = KGNode(
            kind=kind,
            canonical_ref=new_canonical_ref,
            title=redact_text(new_title),
            metadata=sanitized_meta if isinstance(sanitized_meta, dict) else {},
            status=KGNodeStatus.ACTIVE,
            created_at=now_iso,
            updated_at=now_iso,
        )
        return db_mod.db.supersede_kg_node_atomic(
            old_id_or_ref=old_ref_or_id,
            new_node=new_node,
            timestamp=now_iso,
            commit_sha=commit_sha,
            transfer_governs=transfer_governs,
        )

    def link_failure(
        self,
        failure_ref: str,
        title: str,
        target_refs: list[str],
        metadata: dict[str, Any] | None = None,
        commit_sha: str | None = None,
        timestamp: str | None = None,
    ) -> tuple[KGNode, list[KGEdge]]:
        """Record an episodic failure node and link it via failed_on edges to affected code nodes."""
        now_iso = timestamp or utc_now_iso()
        failure_node = self.upsert_node(
            kind=KGNodeKind.FAILURE,
            canonical_ref=failure_ref,
            title=title,
            metadata=metadata,
            status=KGNodeStatus.ACTIVE,
            created_at=now_iso,
            updated_at=now_iso,
        )
        edges: list[KGEdge] = []
        for target_ref in target_refs:
            edges.append(
                self.link_nodes(
                    source_ref_or_id=failure_node.id,
                    target_ref_or_id=target_ref,
                    relation=KGRelation.FAILED_ON,
                    valid_from=now_iso,
                    commit_sha=commit_sha,
                )
            )
        return failure_node, edges

    def propose_rule(
        self,
        rule_ref: str,
        title: str,
        target_refs: list[str],
        metadata: dict[str, Any] | None = None,
        timestamp: str | None = None,
    ) -> tuple[KGNode, list[KGEdge]]:
        """
        Store a candidate distilled rule with status='proposed'.
        Proposed rules are excluded from Tier 0 until explicitly promoted via approve_rule().
        """
        now_iso = timestamp or utc_now_iso()
        rule_node = self.upsert_node(
            kind=KGNodeKind.RULE,
            canonical_ref=rule_ref,
            title=title,
            metadata=metadata,
            status=KGNodeStatus.PROPOSED,
            created_at=now_iso,
            updated_at=now_iso,
        )
        edges: list[KGEdge] = []
        for target_ref in target_refs:
            edges.append(
                self.link_nodes(
                    source_ref_or_id=rule_node.id,
                    target_ref_or_id=target_ref,
                    relation=KGRelation.GOVERNS,
                    valid_from=now_iso,
                )
            )
        return rule_node, edges

    def approve_rule(
        self,
        rule_ref_or_id: str,
        expected_version: int | None = None,
    ) -> KGNode:
        """Promote a proposed rule to status='active' after human approval."""
        existing = db_mod.db.get_kg_node(rule_ref_or_id)
        if existing is None:
            raise ValueError(f"Rule '{rule_ref_or_id}' not found")
        if existing.kind != KGNodeKind.RULE:
            raise ValueError(f"Node '{rule_ref_or_id}' is not a rule node")
        return self.upsert_node(
            kind=KGNodeKind.RULE,
            canonical_ref=existing.canonical_ref,
            title=existing.title,
            metadata={**existing.metadata, "approved": True},
            status=KGNodeStatus.ACTIVE,
            expected_version=expected_version
            if expected_version is not None
            else existing.version,
        )

    def get_neighborhood(
        self,
        anchor_refs: list[str],
        max_hops: int = 2,
        active_only: bool = True,
        as_of: str | None = None,
    ) -> KGNeighborhoodResult:
        """
        Cycle-safe, deterministic 1-3 hop neighborhood traversal using SQLite recursive CTEs.
        Sorts results strictly by (hop_distance, edge_relation_priority, canonical_ref).
        """
        nodes, edges, hop_by_id, rel_by_id = db_mod.db.query_kg_neighborhood_cte(
            anchor_refs=anchor_refs,
            max_hops=max_hops,
            active_only=active_only,
            as_of=as_of,
        )

        # Deterministic sort by (hop_distance, edge_relation_priority, canonical_ref)
        def _node_sort_key(node: KGNode) -> tuple[int, int, str]:
            hop = hop_by_id.get(node.id, 99)
            rel = rel_by_id.get(node.id, "")
            rel_prio = -1 if hop == 0 else EDGE_RELATION_PRIORITY.get(rel, 99)
            return (hop, rel_prio, node.canonical_ref)

        sorted_nodes = sorted(nodes, key=_node_sort_key)
        sorted_edges = sorted(
            edges,
            key=lambda e: (
                EDGE_RELATION_PRIORITY.get(e.relation.value, 99),
                e.source_id,
                e.target_id,
                e.valid_from,
                e.id,
            ),
        )

        kind_counts: dict[str, int] = {}
        for n in sorted_nodes:
            kind_counts[n.kind.value] = kind_counts.get(n.kind.value, 0) + 1

        return KGNeighborhoodResult(
            nodes=sorted_nodes,
            edges=sorted_edges,
            hop_distances={n.id: hop_by_id.get(n.id, 0) for n in sorted_nodes},
            stats={
                "total_nodes": len(sorted_nodes),
                "total_edges": len(sorted_edges),
                "max_hops": max(0, min(max_hops, 3)),
                "active_only": active_only,
                "as_of": as_of,
                "by_kind": kind_counts,
            },
        )


knowledge_graph = KnowledgeGraphService()
