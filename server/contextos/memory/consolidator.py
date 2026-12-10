from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import contextos.storage.db as db_mod
from contextos.memory.knowledge_graph import (
    knowledge_graph,
    redact_metadata,
    redact_text,
)
from contextos.models.graph import (
    ConsolidationReport,
    ConsolidationRuleSummary,
    KGNode,
    KGNodeKind,
    KGNodeStatus,
    KGRelation,
    utc_now_iso,
)
from contextos.models.memory import MemoryType

_UUID_RE = re.compile(
    r"\b[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\b", re.IGNORECASE
)
_HEX_RE = re.compile(r"\b0x[0-9a-f]+\b|\b[0-9a-f]{12,}\b", re.IGNORECASE)
_ISO_TS_RE = re.compile(
    r"\b\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:\.\d+)?(?:Z|[+-]\d{2}:?\d{2})?\b"
)
_LINE_COL_RE = re.compile(r"\bline\s+\d+(?:,\s*col(?:umn)?\s+\d+)?\b", re.IGNORECASE)
_NUM_RE = re.compile(r"\b\d+\b")
_WS_RE = re.compile(r"\s+")


@dataclass(frozen=True)
class _FailureEvidence:
    evidence_id: str
    source_kind: str  # "kg_failure" | "rejected_approval" | "episodic_memory"
    target_ref: str
    target_node_id: str | None
    kg_failure_node_id: str | None
    fingerprint: str
    category: str
    summary: str
    session_id: str
    observed_at: str


def _parse_iso_utc(raw: str | datetime) -> datetime:
    if isinstance(raw, datetime):
        dt = raw
    else:
        normalized = raw.strip()
        if normalized.endswith("Z"):
            normalized = normalized[:-1] + "+00:00"
        dt = datetime.fromisoformat(normalized)
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def _normalize_target_ref(raw: str) -> str:
    cleaned = raw.strip().replace("\\", "/")
    return cleaned or "workspace"


def _normalize_fingerprint(raw: str) -> str:
    """Deterministically normalize a failure signature or error message into a stable fingerprint."""
    redacted = redact_text(raw)
    lowered = redacted.lower()
    lowered = _ISO_TS_RE.sub("<ts>", lowered)
    lowered = _UUID_RE.sub("<uuid>", lowered)
    lowered = _HEX_RE.sub("<hex>", lowered)
    lowered = _LINE_COL_RE.sub("line <n>", lowered)
    lowered = _NUM_RE.sub("<n>", lowered)
    lowered = re.sub(r"[^a-z0-9_.:/\-<> ]+", " ", lowered)
    lowered = _WS_RE.sub(" ", lowered).strip()
    return lowered[:160] or "unknown_failure"


def compute_rule_canonical_ref(target_ref: str, fingerprint: str) -> str:
    """Compute deterministic canonical_ref for a consolidated procedural rule."""
    norm_target = _normalize_target_ref(target_ref)
    norm_fp = _normalize_fingerprint(fingerprint)
    digest = hashlib.sha256(f"{norm_target}|{norm_fp}".encode()).hexdigest()[:12]
    return f"rule::{digest}"


def _build_imperative_rule(
    target_ref: str,
    category: str,
    representative_summary: str,
    source_kinds: set[str],
) -> tuple[str, str]:
    """Deterministically synthesize a concise imperative rule title and body without LLM calls."""
    clean_summary = redact_text(representative_summary).strip()
    if len(clean_summary) > 180:
        clean_summary = clean_summary[:177].rstrip() + "..."

    if "rejected_approval" in source_kinds and len(source_kinds) == 1:
        title = f"Require pre-check before {category} on {target_ref}"
        rule_text = (
            f"Do not execute rejected action '{category}' against `{target_ref}` "
            f"without operator approval and prior verification ({clean_summary})."
        )
    else:
        title = f"Guard {target_ref} against {category}"
        rule_text = (
            f"Before modifying or invoking `{target_ref}`, validate preconditions to prevent "
            f"recurring failure ({category}): {clean_summary}."
        )
    return redact_text(title), redact_text(rule_text)


def _compute_confidence(occurrence_count: int, distinct_sessions: int) -> float:
    score = 0.45 + (0.15 * min(occurrence_count, 5)) + (0.1 * min(distinct_sessions, 3))
    return round(min(0.99, max(0.1, score)), 2)


class ProceduralConsolidator:
    """
    Deterministic procedural memory consolidator operating strictly over local SQLite WAL.
    Clusters recurring cross-session failures and rejected approvals into deduplicated
    `kind='rule', status='proposed'` nodes awaiting explicit human approval.
    """

    def consolidate(
        self,
        min_occurrences: int = 2,
        window_days: int = 30,
        dry_run: bool = False,
        now: datetime | None = None,
    ) -> ConsolidationReport:
        if min_occurrences < 1:
            raise ValueError("min_occurrences must be >= 1")
        if window_days < 1:
            raise ValueError("window_days must be >= 1")

        reference_now = now.astimezone(UTC) if now is not None else datetime.now(UTC)
        cutoff = reference_now - timedelta(days=window_days)

        evidence_items = self._collect_evidence(cutoff=cutoff)

        # Group deterministically by (normalized target_ref, normalized fingerprint)
        clusters: dict[tuple[str, str], list[_FailureEvidence]] = {}
        for item in evidence_items:
            key = (item.target_ref, item.fingerprint)
            clusters.setdefault(key, []).append(item)

        created_ids: list[str] = []
        updated_ids: list[str] = []
        attached_ids: list[str] = []
        summaries: list[ConsolidationRuleSummary] = []

        # Sort keys deterministically so output order and hashes never drift
        for target_ref, fingerprint in sorted(clusters.keys()):
            items = sorted(
                clusters[(target_ref, fingerprint)],
                key=lambda x: (x.observed_at, x.evidence_id),
            )
            if len(items) < min_occurrences:
                continue

            canonical_ref = compute_rule_canonical_ref(target_ref, fingerprint)
            distinct_sessions = sorted({it.session_id for it in items if it.session_id})
            evidence_ids = sorted({it.evidence_id for it in items})
            last_seen_at = max(it.observed_at for it in items)
            occurrence_count = len(evidence_ids)
            confidence_score = _compute_confidence(
                occurrence_count=occurrence_count,
                distinct_sessions=len(distinct_sessions),
            )
            category = items[0].category
            representative_summary = items[0].summary
            source_kinds = {it.source_kind for it in items}
            title, rule_text = _build_imperative_rule(
                target_ref=target_ref,
                category=category,
                representative_summary=representative_summary,
                source_kinds=source_kinds,
            )

            existing = db_mod.db.get_kg_node(canonical_ref)
            kg_failure_ids = sorted(
                {
                    it.kg_failure_node_id
                    for it in items
                    if it.kg_failure_node_id is not None
                }
            )
            target_node_ids = sorted(
                {it.target_node_id for it in items if it.target_node_id is not None}
            )

            if existing is not None:
                prev_evidence_ids = {
                    str(e) for e in (existing.metadata.get("evidence_ids") or []) if e
                }
                merged_evidence_ids = sorted(prev_evidence_ids.union(evidence_ids))
                prev_sessions = {
                    str(s) for s in (existing.metadata.get("sessions") or []) if s
                }
                merged_sessions = sorted(prev_sessions.union(distinct_sessions))
                merged_occurrences = max(
                    int(existing.metadata.get("occurrence_count", 0) or 0),
                    len(merged_evidence_ids),
                )
                merged_last_seen = max(
                    str(existing.metadata.get("last_seen_at") or ""),
                    last_seen_at,
                )
                merged_confidence = _compute_confidence(
                    occurrence_count=merged_occurrences,
                    distinct_sessions=len(merged_sessions),
                )

                if existing.status in (KGNodeStatus.ACTIVE, KGNodeStatus.ARCHIVED):
                    action_label = "would_attach" if dry_run else "attached"
                    if not dry_run:
                        new_evidence_present = (
                            set(merged_evidence_ids) != prev_evidence_ids
                        )
                        if new_evidence_present or merged_occurrences != int(
                            existing.metadata.get("occurrence_count", 0) or 0
                        ):
                            merged_meta = redact_metadata(
                                {
                                    **existing.metadata,
                                    "evidence_ids": merged_evidence_ids,
                                    "occurrence_count": merged_occurrences,
                                    "distinct_sessions": len(merged_sessions),
                                    "sessions": merged_sessions,
                                    "last_seen_at": merged_last_seen,
                                    "confidence_score": merged_confidence,
                                }
                            )
                            knowledge_graph.upsert_node(
                                kind=KGNodeKind.RULE,
                                canonical_ref=existing.canonical_ref,
                                title=existing.title,
                                metadata=merged_meta
                                if isinstance(merged_meta, dict)
                                else {},
                                status=existing.status,
                                expected_version=existing.version,
                                updated_at=utc_now_iso(),
                            )
                        self._attach_evidence_edges(
                            rule_node=existing,
                            kg_failure_ids=kg_failure_ids,
                            target_node_ids=[],
                        )
                        attached_ids.append(existing.id)

                    summaries.append(
                        ConsolidationRuleSummary(
                            action=action_label,
                            rule_id=existing.id,
                            canonical_ref=existing.canonical_ref,
                            status=existing.status,
                            title=existing.title,
                            rule_text=str(existing.metadata.get("rule") or rule_text),
                            target_refs=sorted(
                                {
                                    target_ref,
                                    *(
                                        str(r)
                                        for r in (
                                            existing.metadata.get("target_refs") or []
                                        )
                                    ),
                                }
                            ),
                            evidence_ids=merged_evidence_ids,
                            occurrence_count=merged_occurrences,
                            distinct_sessions=len(merged_sessions),
                            confidence_score=merged_confidence,
                            last_seen_at=merged_last_seen,
                        )
                    )
                    continue

                # Existing PROPOSED (or SUPERSEDED) rule: update in place with optimistic version lock
                action_label = "would_update" if dry_run else "updated"
                if not dry_run:
                    changed = (
                        set(merged_evidence_ids) != prev_evidence_ids
                        or merged_last_seen
                        != str(existing.metadata.get("last_seen_at") or "")
                        or merged_occurrences
                        != int(existing.metadata.get("occurrence_count", 0) or 0)
                    )
                    if changed:
                        merged_meta = redact_metadata(
                            {
                                **existing.metadata,
                                "rule": rule_text,
                                "fingerprint": fingerprint,
                                "failure_category": category,
                                "target_refs": sorted(
                                    {
                                        target_ref,
                                        *(
                                            str(r)
                                            for r in (
                                                existing.metadata.get("target_refs")
                                                or []
                                            )
                                        ),
                                    }
                                ),
                                "evidence_ids": merged_evidence_ids,
                                "occurrence_count": merged_occurrences,
                                "distinct_sessions": len(merged_sessions),
                                "sessions": merged_sessions,
                                "confidence_score": merged_confidence,
                                "last_seen_at": merged_last_seen,
                            }
                        )
                        knowledge_graph.upsert_node(
                            kind=KGNodeKind.RULE,
                            canonical_ref=existing.canonical_ref,
                            title=existing.title,
                            metadata=merged_meta
                            if isinstance(merged_meta, dict)
                            else {},
                            status=KGNodeStatus.PROPOSED,
                            expected_version=existing.version,
                            updated_at=utc_now_iso(),
                        )
                    self._attach_evidence_edges(
                        rule_node=existing,
                        kg_failure_ids=kg_failure_ids,
                        target_node_ids=target_node_ids,
                    )
                    updated_ids.append(existing.id)

                summaries.append(
                    ConsolidationRuleSummary(
                        action=action_label,
                        rule_id=existing.id,
                        canonical_ref=existing.canonical_ref,
                        status=existing.status,
                        title=existing.title,
                        rule_text=rule_text,
                        target_refs=sorted(
                            {
                                target_ref,
                                *(
                                    str(r)
                                    for r in (
                                        existing.metadata.get("target_refs") or []
                                    )
                                ),
                            }
                        ),
                        evidence_ids=merged_evidence_ids,
                        occurrence_count=merged_occurrences,
                        distinct_sessions=len(merged_sessions),
                        confidence_score=merged_confidence,
                        last_seen_at=merged_last_seen,
                    )
                )
                continue

            # New proposed rule
            action_label = "would_create" if dry_run else "created"
            created_node: KGNode | None = None
            if not dry_run:
                now_iso = utc_now_iso()
                meta = redact_metadata(
                    {
                        "rule": rule_text,
                        "fingerprint": fingerprint,
                        "failure_category": category,
                        "target_refs": [target_ref],
                        "evidence_ids": evidence_ids,
                        "occurrence_count": occurrence_count,
                        "distinct_sessions": len(distinct_sessions),
                        "sessions": distinct_sessions,
                        "confidence_score": confidence_score,
                        "last_seen_at": last_seen_at,
                        "source_kinds": sorted(source_kinds),
                    }
                )
                created_node = knowledge_graph.upsert_node(
                    kind=KGNodeKind.RULE,
                    canonical_ref=canonical_ref,
                    title=title,
                    metadata=meta if isinstance(meta, dict) else {},
                    status=KGNodeStatus.PROPOSED,
                    created_at=now_iso,
                    updated_at=now_iso,
                )
                self._attach_evidence_edges(
                    rule_node=created_node,
                    kg_failure_ids=kg_failure_ids,
                    target_node_ids=target_node_ids,
                )
                created_ids.append(created_node.id)

            summaries.append(
                ConsolidationRuleSummary(
                    action=action_label,
                    rule_id=created_node.id if created_node is not None else None,
                    canonical_ref=canonical_ref,
                    status=KGNodeStatus.PROPOSED,
                    title=title,
                    rule_text=rule_text,
                    target_refs=[target_ref],
                    evidence_ids=evidence_ids,
                    occurrence_count=occurrence_count,
                    distinct_sessions=len(distinct_sessions),
                    confidence_score=confidence_score,
                    last_seen_at=last_seen_at,
                )
            )

        return ConsolidationReport(
            dry_run=dry_run,
            min_occurrences=min_occurrences,
            window_days=window_days,
            clusters_evaluated=len(clusters),
            created_count=len(created_ids)
            if not dry_run
            else sum(1 for s in summaries if s.action == "would_create"),
            updated_count=len(updated_ids)
            if not dry_run
            else sum(1 for s in summaries if s.action == "would_update"),
            attached_count=len(attached_ids)
            if not dry_run
            else sum(1 for s in summaries if s.action == "would_attach"),
            created_rule_ids=created_ids,
            updated_rule_ids=updated_ids,
            attached_rule_ids=attached_ids,
            rules=summaries,
        )

    def _collect_evidence(self, cutoff: datetime) -> list[_FailureEvidence]:
        evidence: list[_FailureEvidence] = []

        # 1. Active failure nodes in kg_nodes + failed_on edges
        failure_nodes = db_mod.db.list_kg_nodes(
            kind=KGNodeKind.FAILURE,
            status=KGNodeStatus.ACTIVE,
            limit=1000,
        )
        for node in failure_nodes:
            observed_dt = _parse_iso_utc(node.updated_at or node.created_at)
            if observed_dt < cutoff:
                continue

            raw_sig = str(
                node.metadata.get("error_fingerprint")
                or node.metadata.get("failure_category")
                or node.metadata.get("error")
                or node.title
            )
            category = str(
                node.metadata.get("failure_category")
                or node.metadata.get("error_type")
                or _normalize_fingerprint(raw_sig)[:48]
            )
            fingerprint = _normalize_fingerprint(raw_sig)
            summary = str(
                node.metadata.get("details") or node.metadata.get("error") or node.title
            )
            session_id = str(node.metadata.get("session_id") or "default_session")

            failed_edges = db_mod.db.list_kg_edges(
                source_id=node.id,
                relation=KGRelation.FAILED_ON,
                active_only=True,
                limit=50,
            )
            if failed_edges:
                for edge in failed_edges:
                    target_node = db_mod.db.get_kg_node(edge.target_id)
                    if target_node is None:
                        continue
                    evidence.append(
                        _FailureEvidence(
                            evidence_id=node.id,
                            source_kind="kg_failure",
                            target_ref=_normalize_target_ref(target_node.canonical_ref),
                            target_node_id=target_node.id,
                            kg_failure_node_id=node.id,
                            fingerprint=fingerprint,
                            category=redact_text(category),
                            summary=redact_text(summary),
                            session_id=session_id,
                            observed_at=observed_dt.isoformat(),
                        )
                    )
            else:
                fallback_target = str(node.metadata.get("target_ref") or "workspace")
                evidence.append(
                    _FailureEvidence(
                        evidence_id=node.id,
                        source_kind="kg_failure",
                        target_ref=_normalize_target_ref(fallback_target),
                        target_node_id=None,
                        kg_failure_node_id=node.id,
                        fingerprint=fingerprint,
                        category=redact_text(category),
                        summary=redact_text(summary),
                        session_id=session_id,
                        observed_at=observed_dt.isoformat(),
                    )
                )

        # 2. Rejected approval-gate actions
        rejected_approvals = db_mod.db.list_approvals(status="REJECTED")
        for req in rejected_approvals:
            observed_dt = _parse_iso_utc(req.timestamp)
            if observed_dt < cutoff:
                continue
            target_ref = _normalize_target_ref(req.affected_resource or "workspace")
            target_node = db_mod.db.get_kg_node(target_ref)
            raw_sig = f"{req.action_name}:{req.reason}"
            evidence.append(
                _FailureEvidence(
                    evidence_id=req.id,
                    source_kind="rejected_approval",
                    target_ref=target_ref,
                    target_node_id=target_node.id if target_node is not None else None,
                    kg_failure_node_id=None,
                    fingerprint=_normalize_fingerprint(raw_sig),
                    category=redact_text(req.action_name),
                    summary=redact_text(req.reason or req.command or req.action_name),
                    session_id=req.session_id or "default_session",
                    observed_at=observed_dt.isoformat(),
                )
            )

        # 3. Episodic failure memories
        failure_memories = db_mod.db.search_memories(
            memory_type=MemoryType.FAILURE,
            limit=500,
        )
        for mem in failure_memories:
            observed_dt = _parse_iso_utc(mem.created_at)
            if observed_dt < cutoff:
                continue
            raw_target = str(
                mem.metadata.get("target_ref")
                or mem.metadata.get("file_path")
                or "workspace"
            )
            target_ref = _normalize_target_ref(raw_target)
            target_node = db_mod.db.get_kg_node(target_ref)
            raw_sig = str(
                mem.metadata.get("error_fingerprint")
                or mem.metadata.get("failure_category")
                or mem.content
            )
            category = str(
                mem.metadata.get("failure_category")
                or _normalize_fingerprint(raw_sig)[:48]
            )
            evidence.append(
                _FailureEvidence(
                    evidence_id=mem.id,
                    source_kind="episodic_memory",
                    target_ref=target_ref,
                    target_node_id=target_node.id if target_node is not None else None,
                    kg_failure_node_id=None,
                    fingerprint=_normalize_fingerprint(raw_sig),
                    category=redact_text(category),
                    summary=redact_text(mem.content),
                    session_id=mem.session_id or "default_session",
                    observed_at=observed_dt.isoformat(),
                )
            )

        return evidence

    def _attach_evidence_edges(
        self,
        rule_node: KGNode,
        kg_failure_ids: list[str],
        target_node_ids: list[str],
    ) -> None:
        """Link rule --governs--> target_node and failure --resolved_by--> rule idempotently."""
        existing_governs = {
            e.target_id
            for e in db_mod.db.list_kg_edges(
                source_id=rule_node.id,
                relation=KGRelation.GOVERNS,
                active_only=True,
                limit=200,
            )
        }
        for target_id in target_node_ids:
            if target_id not in existing_governs:
                knowledge_graph.link_nodes(
                    source_ref_or_id=rule_node.id,
                    target_ref_or_id=target_id,
                    relation=KGRelation.GOVERNS,
                )

        existing_resolved = {
            e.source_id
            for e in db_mod.db.list_kg_edges(
                target_id=rule_node.id,
                relation=KGRelation.RESOLVED_BY,
                active_only=False,
                limit=500,
            )
        }
        for fail_id in kg_failure_ids:
            if fail_id not in existing_resolved:
                knowledge_graph.link_nodes(
                    source_ref_or_id=fail_id,
                    target_ref_or_id=rule_node.id,
                    relation=KGRelation.RESOLVED_BY,
                )


procedural_consolidator = ProceduralConsolidator()
