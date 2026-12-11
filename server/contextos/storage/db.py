import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Generator, List, Optional

from contextos.config import settings
from contextos.models.agent import (
    Agent,
    AgentPermissions,
    AgentRole,
    AgentStatus,
    TokenUsage,
)
from contextos.models.analytics import (
    AnalyticsSummary,
    BreakdownItem,
    TokenRecord,
)
from contextos.models.approval import ApprovalRequest, RiskLevel
from contextos.models.event import EventEnvelope, EventType
from contextos.models.graph import (
    KGEdge,
    KGNode,
    KGNodeKind,
    KGNodeStatus,
    KGRelation,
    utc_now_iso,
)
from contextos.models.memory import (
    Checkpoint,
    DecisionRecord,
    MemoryItem,
    MemoryType,
    UniversalSessionEnvelope,
    UniversalTurn,
)


class ConcurrencyConflictError(ValueError):
    """Raised when a stale version write attempts to overwrite a newer ADR or checkpoint."""


class DatabaseManager:
    def __init__(self, db_path: Optional[Path] = None):
        self.db_path = db_path or settings.db_path
        self._decision_versions: dict[str, int] = {}
        self._init_db()

    @contextmanager
    def get_connection(self) -> Generator[sqlite3.Connection, None, None]:
        conn = sqlite3.connect(str(self.db_path))
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        try:
            yield conn
        finally:
            conn.close()

    def _init_db(self):
        with self.get_connection() as conn:
            conn.execute("PRAGMA journal_mode = WAL")
            cursor = conn.cursor()
            cursor.execute("""
            CREATE TABLE IF NOT EXISTS agents (
                id TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                role TEXT NOT NULL,
                provider TEXT NOT NULL,
                model TEXT NOT NULL,
                status TEXT NOT NULL,
                current_task TEXT,
                project_id TEXT,
                session_id TEXT,
                created_at TEXT,
                started_at TEXT,
                last_activity_at TEXT,
                context_budget INTEGER,
                token_usage TEXT,
                permissions TEXT,
                runtime_seconds INTEGER
            )
            """)

            cursor.execute("""
            CREATE TABLE IF NOT EXISTS events (
                id TEXT PRIMARY KEY,
                agent_id TEXT NOT NULL,
                session_id TEXT NOT NULL,
                type TEXT NOT NULL,
                timestamp TEXT NOT NULL,
                payload TEXT NOT NULL
            )
            """)

            cursor.execute("""
            CREATE TABLE IF NOT EXISTS approvals (
                id TEXT PRIMARY KEY,
                agent_id TEXT NOT NULL,
                session_id TEXT NOT NULL,
                action_type TEXT NOT NULL,
                action_name TEXT NOT NULL,
                command TEXT,
                arguments TEXT NOT NULL,
                risk_level TEXT NOT NULL,
                affected_resource TEXT NOT NULL,
                reason TEXT NOT NULL,
                timestamp TEXT NOT NULL,
                status TEXT NOT NULL
            )
            """)

            cursor.execute("""
            CREATE TABLE IF NOT EXISTS audit_logs (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                agent_id TEXT,
                action TEXT NOT NULL,
                status TEXT NOT NULL,
                details TEXT,
                timestamp TEXT NOT NULL
            )
            """)

            cursor.execute("""
            CREATE TABLE IF NOT EXISTS memories (
                id TEXT PRIMARY KEY,
                project_id TEXT NOT NULL,
                session_id TEXT NOT NULL,
                type TEXT NOT NULL,
                content TEXT NOT NULL,
                tags TEXT NOT NULL,
                metadata TEXT NOT NULL,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL,
                access_count INTEGER NOT NULL DEFAULT 0
            )
            """)

            cursor.execute("""
            CREATE TABLE IF NOT EXISTS decisions (
                id TEXT PRIMARY KEY,
                project_id TEXT NOT NULL,
                session_id TEXT NOT NULL,
                title TEXT NOT NULL,
                context TEXT NOT NULL,
                decision TEXT NOT NULL,
                consequences TEXT,
                status TEXT NOT NULL,
                alternatives_considered TEXT NOT NULL,
                created_at TEXT NOT NULL
            )
            """)

            cursor.execute("""
            CREATE TABLE IF NOT EXISTS checkpoints (
                id TEXT PRIMARY KEY,
                project_id TEXT NOT NULL,
                session_id TEXT NOT NULL,
                agent_id TEXT NOT NULL,
                timestamp TEXT NOT NULL,
                state_summary TEXT NOT NULL,
                active_task TEXT,
                modified_files TEXT NOT NULL,
                open_decisions TEXT NOT NULL,
                context_tokens_used INTEGER NOT NULL,
                metadata TEXT NOT NULL
            )
            """)

            cursor.execute("""
            CREATE TABLE IF NOT EXISTS session_envelopes (
                id TEXT PRIMARY KEY,
                session_id TEXT NOT NULL,
                source_agent TEXT NOT NULL,
                title TEXT NOT NULL,
                summary TEXT,
                turns TEXT NOT NULL,
                artifacts TEXT NOT NULL,
                decisions TEXT NOT NULL,
                created_at TEXT NOT NULL
            )
            """)

            try:
                cursor.execute("""
                CREATE VIRTUAL TABLE IF NOT EXISTS memories_fts USING fts5(
                    id UNINDEXED,
                    content,
                    tags,
                    tokenize = 'porter unicode61'
                )
                """)
            except Exception:
                pass

            cursor.execute("""
            CREATE TABLE IF NOT EXISTS token_records (
                id TEXT PRIMARY KEY,
                timestamp TEXT NOT NULL,
                project_id TEXT NOT NULL,
                session_id TEXT NOT NULL,
                agent_id TEXT,
                task_id TEXT,
                provider TEXT NOT NULL,
                model TEXT NOT NULL,
                candidate_tokens INTEGER NOT NULL,
                selected_tokens INTEGER NOT NULL,
                output_tokens INTEGER NOT NULL,
                tokens_avoided INTEGER NOT NULL,
                cache_hit_tokens INTEGER NOT NULL,
                cost_without_usd REAL NOT NULL,
                cost_with_usd REAL NOT NULL,
                cost_saved_usd REAL NOT NULL,
                bytes_avoided INTEGER NOT NULL,
                estimated INTEGER NOT NULL,
                metadata TEXT NOT NULL
            )
            """)

            cursor.execute(
                "CREATE INDEX IF NOT EXISTS idx_token_records_project ON token_records(project_id)"
            )
            cursor.execute(
                "CREATE INDEX IF NOT EXISTS idx_token_records_session ON token_records(session_id)"
            )
            cursor.execute(
                "CREATE INDEX IF NOT EXISTS idx_token_records_agent ON token_records(agent_id)"
            )
            cursor.execute(
                "CREATE INDEX IF NOT EXISTS idx_token_records_provider ON token_records(provider)"
            )
            cursor.execute(
                "CREATE INDEX IF NOT EXISTS idx_token_records_model ON token_records(model)"
            )
            cursor.execute(
                "CREATE INDEX IF NOT EXISTS idx_token_records_timestamp ON token_records(timestamp)"
            )

            # Bi-Temporal Knowledge Graph schema migration (backward-compatible)
            cursor.execute("""
            CREATE TABLE IF NOT EXISTS kg_nodes (
                id TEXT PRIMARY KEY,
                kind TEXT NOT NULL,
                canonical_ref TEXT NOT NULL UNIQUE,
                title TEXT NOT NULL,
                metadata_json TEXT NOT NULL,
                status TEXT NOT NULL DEFAULT 'active',
                version INTEGER NOT NULL DEFAULT 1,
                created_at TEXT NOT NULL,
                updated_at TEXT NOT NULL
            )
            """)

            cursor.execute("""
            CREATE TABLE IF NOT EXISTS kg_edges (
                id TEXT PRIMARY KEY,
                source_id TEXT NOT NULL REFERENCES kg_nodes(id),
                target_id TEXT NOT NULL REFERENCES kg_nodes(id),
                relation TEXT NOT NULL,
                valid_from TEXT NOT NULL,
                valid_to TEXT NULL,
                commit_sha TEXT NULL,
                weight REAL NOT NULL DEFAULT 1.0,
                version INTEGER NOT NULL DEFAULT 1
            )
            """)

            cursor.execute(
                "CREATE INDEX IF NOT EXISTS idx_kg_edges_source_valid ON kg_edges(source_id, valid_to)"
            )
            cursor.execute(
                "CREATE INDEX IF NOT EXISTS idx_kg_edges_target_valid ON kg_edges(target_id, valid_to)"
            )
            cursor.execute(
                "CREATE INDEX IF NOT EXISTS idx_kg_nodes_kind_status ON kg_nodes(kind, status)"
            )
            cursor.execute(
                "CREATE INDEX IF NOT EXISTS idx_kg_nodes_canonical_ref ON kg_nodes(canonical_ref)"
            )
            conn.commit()

        self._seed_canonical_fleet()

    def _seed_canonical_fleet(self):
        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT COUNT(*) FROM agents")
            count = cursor.fetchone()[0]
            if count == 0:
                now = datetime.now(timezone.utc)
                canonical_agents = [
                    Agent(
                        id="ag-planner-01",
                        name="Architecture Planner",
                        role=AgentRole.PLANNER,
                        provider="Antigravity (AGY)",
                        model="gemini-2.5-pro",
                        status=AgentStatus.COMPLETED,
                        current_task="Compiled Target Architecture blueprint & Open Source Software reuse plan",
                        created_at=now,
                        last_activity_at=now,
                        context_budget=8000,
                        token_usage=TokenUsage(
                            candidate_tokens=48000,
                            selected_tokens=6200,
                            excluded_tokens=41800,
                            estimated_tokens_avoided=41800,
                            cache_hits=8,
                            total_input_tokens=6200,
                            total_output_tokens=2400,
                        ),
                        permissions=AgentPermissions(
                            can_execute_shell=False,
                            can_edit_files=True,
                            can_git_commit=False,
                            can_network=False,
                        ),
                    ),
                    Agent(
                        id="ag-coder-01",
                        name="ContextOS Core Coder",
                        role=AgentRole.CODER,
                        provider="OpenAI / Codex",
                        model="gpt-4o",
                        status=AgentStatus.RUNNING,
                        current_task="Implementing ApprovalCard component with shadcn/ui and assistant-ui patterns",
                        created_at=now,
                        started_at=now,
                        last_activity_at=now,
                        context_budget=8000,
                        token_usage=TokenUsage(
                            candidate_tokens=34200,
                            selected_tokens=4150,
                            excluded_tokens=30050,
                            estimated_tokens_avoided=30050,
                            cache_hits=12,
                            total_input_tokens=4150,
                            total_output_tokens=1280,
                        ),
                        permissions=AgentPermissions(
                            can_execute_shell=True,
                            can_edit_files=True,
                            can_git_commit=True,
                            can_network=False,
                        ),
                    ),
                    Agent(
                        id="ag-reviewer-01",
                        name="Security & Diff Reviewer",
                        role=AgentRole.REVIEWER,
                        provider="OpenAI / Codex",
                        model="o3-mini",
                        status=AgentStatus.WAITING_APPROVAL,
                        current_task="Reviewing uncommitted git patch for path jailing and shell timeout policy",
                        created_at=now,
                        last_activity_at=now,
                        context_budget=8000,
                        token_usage=TokenUsage(
                            candidate_tokens=18500,
                            selected_tokens=3100,
                            excluded_tokens=15400,
                            estimated_tokens_avoided=15400,
                            cache_hits=4,
                            total_input_tokens=3100,
                            total_output_tokens=950,
                        ),
                        permissions=AgentPermissions(
                            can_execute_shell=False,
                            can_edit_files=False,
                            can_git_commit=False,
                            can_network=False,
                        ),
                    ),
                    Agent(
                        id="ag-researcher-01",
                        name="Documentation Researcher",
                        role=AgentRole.RESEARCHER,
                        provider="Antigravity (AGY)",
                        model="gemini-1.5-flash",
                        status=AgentStatus.IDLE,
                        current_task="Indexing MCP v2 specifications and streamable transport patterns",
                        created_at=now,
                        last_activity_at=now,
                        context_budget=8000,
                        token_usage=TokenUsage(
                            candidate_tokens=22000,
                            selected_tokens=3400,
                            excluded_tokens=18600,
                            estimated_tokens_avoided=18600,
                            cache_hits=6,
                            total_input_tokens=3400,
                            total_output_tokens=1100,
                        ),
                        permissions=AgentPermissions(
                            can_execute_shell=False,
                            can_edit_files=False,
                            can_git_commit=False,
                            can_network=True,
                        ),
                    ),
                    Agent(
                        id="ag-tester-01",
                        name="Test Automation Specialist",
                        role=AgentRole.TESTER,
                        provider="OpenAI / Codex",
                        model="gpt-4o-mini",
                        status=AgentStatus.IDLE,
                        current_task="Verifying 8-state transition machine and path jailing boundaries",
                        created_at=now,
                        last_activity_at=now,
                        context_budget=8000,
                        token_usage=TokenUsage(
                            candidate_tokens=16000,
                            selected_tokens=2800,
                            excluded_tokens=13200,
                            estimated_tokens_avoided=13200,
                            cache_hits=5,
                            total_input_tokens=2800,
                            total_output_tokens=850,
                        ),
                        permissions=AgentPermissions(
                            can_execute_shell=True,
                            can_edit_files=False,
                            can_git_commit=False,
                            can_network=False,
                        ),
                    ),
                ]
                for agent in canonical_agents:
                    self.save_agent(agent)

    # Agent Operations
    def save_agent(self, agent: Agent):
        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(
                """
            INSERT OR REPLACE INTO agents (
                id, name, role, provider, model, status, current_task,
                project_id, session_id, created_at, started_at, last_activity_at,
                context_budget, token_usage, permissions, runtime_seconds
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
                (
                    agent.id,
                    agent.name,
                    agent.role.value,
                    agent.provider,
                    agent.model,
                    agent.status.value,
                    agent.current_task,
                    agent.project_id,
                    agent.session_id,
                    agent.created_at.isoformat(),
                    agent.started_at.isoformat() if agent.started_at else None,
                    agent.last_activity_at.isoformat(),
                    agent.context_budget,
                    agent.token_usage.model_dump_json(),
                    agent.permissions.model_dump_json(),
                    agent.runtime_seconds,
                ),
            )
            conn.commit()

    def get_agent(self, agent_id: str) -> Optional[Agent]:
        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT * FROM agents WHERE id = ?", (agent_id,))
            row = cursor.fetchone()
            if not row:
                return None
            return self._row_to_agent(row)

    def list_agents(self) -> List[Agent]:
        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT * FROM agents ORDER BY last_activity_at DESC")
            rows = cursor.fetchall()
            return [self._row_to_agent(r) for r in rows]

    def _row_to_agent(self, row: sqlite3.Row) -> Agent:
        return Agent(
            id=row["id"],
            name=row["name"],
            role=AgentRole(row["role"]),
            provider=row["provider"],
            model=row["model"],
            status=AgentStatus(row["status"]),
            current_task=row["current_task"] or "",
            project_id=row["project_id"] or "contextos",
            session_id=row["session_id"] or "default_session",
            created_at=datetime.fromisoformat(row["created_at"]),
            started_at=datetime.fromisoformat(row["started_at"])
            if row["started_at"]
            else None,
            last_activity_at=datetime.fromisoformat(row["last_activity_at"]),
            context_budget=row["context_budget"] or 8000,
            token_usage=TokenUsage.model_validate_json(row["token_usage"])
            if row["token_usage"]
            else TokenUsage(),
            permissions=AgentPermissions.model_validate_json(row["permissions"])
            if row["permissions"]
            else AgentPermissions(),
            runtime_seconds=row["runtime_seconds"] or 0,
        )

    # Event Operations
    def save_event(self, event: EventEnvelope):
        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(
                """
            INSERT OR REPLACE INTO events (id, agent_id, session_id, type, timestamp, payload)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
                (
                    event.id,
                    event.agent_id,
                    event.session_id,
                    event.type.value,
                    event.timestamp.isoformat(),
                    json.dumps(event.payload),
                ),
            )
            conn.commit()

    def list_events(
        self, agent_id: Optional[str] = None, limit: int = 100
    ) -> List[EventEnvelope]:
        with self.get_connection() as conn:
            cursor = conn.cursor()
            if agent_id:
                cursor.execute(
                    "SELECT * FROM events WHERE agent_id = ? ORDER BY timestamp DESC LIMIT ?",
                    (agent_id, limit),
                )
            else:
                cursor.execute(
                    "SELECT * FROM events ORDER BY timestamp DESC LIMIT ?",
                    (limit,),
                )
            rows = cursor.fetchall()
            return [
                EventEnvelope(
                    id=r["id"],
                    agent_id=r["agent_id"],
                    session_id=r["session_id"],
                    type=EventType(r["type"]),
                    timestamp=datetime.fromisoformat(r["timestamp"]),
                    payload=json.loads(r["payload"]),
                )
                for r in rows
            ]

    # Approval Operations
    def save_approval(self, approval: ApprovalRequest):
        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(
                """
            INSERT OR REPLACE INTO approvals (
                id, agent_id, session_id, action_type, action_name,
                command, arguments, risk_level, affected_resource, reason, timestamp, status
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
                (
                    approval.id,
                    approval.agent_id,
                    approval.session_id,
                    approval.action_type,
                    approval.action_name,
                    approval.command,
                    json.dumps(approval.arguments),
                    approval.risk_level.value,
                    approval.affected_resource,
                    approval.reason,
                    approval.timestamp.isoformat(),
                    approval.status,
                ),
            )
            conn.commit()

    def update_approval(self, approval_id: str, status: str):
        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(
                "UPDATE approvals SET status = ? WHERE id = ?", (status, approval_id)
            )
            conn.commit()

    def get_approval(self, approval_id: str) -> Optional[ApprovalRequest]:
        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT * FROM approvals WHERE id = ?", (approval_id,))
            row = cursor.fetchone()
            if not row:
                return None
            return self._row_to_approval(row)

    def list_approvals(self, status: Optional[str] = None) -> List[ApprovalRequest]:
        with self.get_connection() as conn:
            cursor = conn.cursor()
            if status:
                cursor.execute(
                    "SELECT * FROM approvals WHERE status = ? ORDER BY timestamp DESC",
                    (status,),
                )
            else:
                cursor.execute("SELECT * FROM approvals ORDER BY timestamp DESC")
            rows = cursor.fetchall()
            return [self._row_to_approval(r) for r in rows]

    def _row_to_approval(self, row: sqlite3.Row) -> ApprovalRequest:
        return ApprovalRequest(
            id=row["id"],
            agent_id=row["agent_id"],
            session_id=row["session_id"],
            action_type=row["action_type"],
            action_name=row["action_name"],
            command=row["command"],
            arguments=json.loads(row["arguments"]),
            risk_level=RiskLevel(row["risk_level"]),
            affected_resource=row["affected_resource"],
            reason=row["reason"],
            timestamp=datetime.fromisoformat(row["timestamp"]),
            status=row["status"],
        )

    # Audit Logging
    def log_audit(
        self, agent_id: Optional[str], action: str, status: str, details: str
    ):
        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(
                """
            INSERT INTO audit_logs (agent_id, action, status, details, timestamp)
            VALUES (?, ?, ?, ?, ?)
            """,
                (
                    agent_id,
                    action,
                    status,
                    details,
                    datetime.now(timezone.utc).isoformat(),
                ),
            )
            conn.commit()

    # Memory Operations
    def save_memory(self, memory: MemoryItem):
        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(
                """
            INSERT OR REPLACE INTO memories (
                id, project_id, session_id, type, content, tags, metadata, created_at, updated_at, access_count
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
                (
                    memory.id,
                    memory.project_id,
                    memory.session_id,
                    memory.type.value,
                    memory.content,
                    json.dumps(memory.tags),
                    json.dumps(memory.metadata),
                    memory.created_at.isoformat(),
                    memory.updated_at.isoformat(),
                    memory.access_count,
                ),
            )
            try:
                cursor.execute("DELETE FROM memories_fts WHERE id = ?", (memory.id,))
                cursor.execute(
                    "INSERT INTO memories_fts (id, content, tags) VALUES (?, ?, ?)",
                    (memory.id, memory.content, " ".join(memory.tags)),
                )
            except Exception:
                pass
            conn.commit()

    def get_memory(self, memory_id: str) -> Optional[MemoryItem]:
        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(
                "UPDATE memories SET access_count = access_count + 1 WHERE id = ?",
                (memory_id,),
            )
            cursor.execute("SELECT * FROM memories WHERE id = ?", (memory_id,))
            row = cursor.fetchone()
            if not row:
                return None
            conn.commit()
            return self._row_to_memory(row)

    def delete_memory(self, memory_id: str) -> bool:
        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("DELETE FROM memories WHERE id = ?", (memory_id,))
            affected = cursor.rowcount
            try:
                cursor.execute("DELETE FROM memories_fts WHERE id = ?", (memory_id,))
            except Exception:
                pass
            conn.commit()
            return affected > 0

    def search_memories(
        self,
        query: Optional[str] = None,
        memory_type: Optional[MemoryType] = None,
        project_id: Optional[str] = None,
        session_id: Optional[str] = None,
        tags: Optional[List[str]] = None,
        limit: int = 50,
    ) -> List[MemoryItem]:
        with self.get_connection() as conn:
            cursor = conn.cursor()
            conditions = []
            params: list[object] = []

            if memory_type:
                conditions.append("m.type = ?")
                params.append(
                    memory_type.value
                    if hasattr(memory_type, "value")
                    else str(memory_type)
                )

            if project_id:
                conditions.append("m.project_id = ?")
                params.append(project_id)

            if session_id:
                conditions.append("m.session_id = ?")
                params.append(session_id)

            # Try FTS5 search first if query provided
            fts_rows = None
            if query and query.strip():
                try:
                    clean_q = "".join(
                        c for c in query if c.isalnum() or c in (" ", "_", "-")
                    ).strip()
                    if clean_q:
                        words = [w for w in clean_q.split() if len(w) > 1]
                        if words:
                            fts_expr = " OR ".join(f"{w}*" for w in words)
                            fts_sql = "SELECT id, rank FROM memories_fts WHERE memories_fts MATCH ? ORDER BY rank LIMIT ?"
                            cursor.execute(fts_sql, (fts_expr, limit))
                            fts_rows = {r["id"]: r["rank"] for r in cursor.fetchall()}
                except Exception:
                    fts_rows = None

            if fts_rows:
                placeholders = ",".join("?" for _ in fts_rows.keys())
                conditions.append(f"m.id IN ({placeholders})")
                params.extend(list(fts_rows.keys()))
                where_clause = "WHERE " + " AND ".join(conditions) if conditions else ""
                sql = f"SELECT * FROM memories m {where_clause}"
                cursor.execute(sql, params)
                results = [self._row_to_memory(r) for r in cursor.fetchall()]
                for res in results:
                    res.relevance_score = float(fts_rows.get(res.id, 0.0))
                results.sort(key=lambda x: x.relevance_score or 0.0)
            else:
                if query and query.strip():
                    conditions.append("(m.content LIKE ? OR m.tags LIKE ?)")
                    params.append(f"%{query.strip()}%")
                    params.append(f"%{query.strip()}%")

                where_clause = "WHERE " + " AND ".join(conditions) if conditions else ""
                sql = f"SELECT * FROM memories m {where_clause} ORDER BY m.created_at DESC LIMIT ?"
                params.append(limit)
                cursor.execute(sql, params)
                results = [self._row_to_memory(r) for r in cursor.fetchall()]

            # In-memory tag filtering if specified
            if tags:
                tag_set = set(t.lower() for t in tags)
                results = [
                    r
                    for r in results
                    if tag_set.intersection(set(t.lower() for t in r.tags))
                ]

            return results

    def _row_to_memory(self, row: sqlite3.Row) -> MemoryItem:
        return MemoryItem(
            id=row["id"],
            project_id=row["project_id"],
            session_id=row["session_id"],
            type=MemoryType(row["type"]),
            content=row["content"],
            tags=json.loads(row["tags"]),
            metadata=json.loads(row["metadata"]),
            created_at=datetime.fromisoformat(row["created_at"]),
            updated_at=datetime.fromisoformat(row["updated_at"]),
            access_count=row["access_count"],
        )

    # Decision (ADR) Operations
    def save_decision(self, decision: DecisionRecord):
        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT 1 FROM decisions WHERE id = ?", (decision.id,))
            existed = cursor.fetchone() is not None
            current_ver = self._decision_versions.get(decision.id, 1 if existed else 0)
            cursor.execute(
                """
            INSERT OR REPLACE INTO decisions (
                id, project_id, session_id, title, context, decision, consequences, status, alternatives_considered, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
                (
                    decision.id,
                    decision.project_id,
                    decision.session_id,
                    decision.title,
                    decision.context,
                    decision.decision,
                    decision.consequences,
                    decision.status,
                    json.dumps(decision.alternatives_considered),
                    decision.created_at.isoformat(),
                ),
            )
            conn.commit()
            self._decision_versions[decision.id] = current_ver + 1

    def get_decision_version(self, decision_id: str) -> int:
        if decision_id in self._decision_versions:
            return self._decision_versions[decision_id]
        return 1 if self.get_decision(decision_id) is not None else 0

    def save_decision_checked(
        self,
        decision: DecisionRecord,
        expected_version: Optional[int] = None,
        expected_created_at: Optional[datetime] = None,
    ) -> DecisionRecord:
        """Atomically persist an ADR only if the caller's version/timestamp is not stale."""
        with self.get_connection() as conn:
            conn.isolation_level = None
            cursor = conn.cursor()
            cursor.execute("BEGIN IMMEDIATE")
            try:
                cursor.execute(
                    "SELECT created_at FROM decisions WHERE id = ?", (decision.id,)
                )
                row = cursor.fetchone()
                current_ver = self._decision_versions.get(
                    decision.id, 1 if row is not None else 0
                )

                if expected_version is not None and expected_version != current_ver:
                    raise ConcurrencyConflictError(
                        f"Stale ADR write for '{decision.id}': expected version {expected_version}, "
                        f"current version is {current_ver}"
                    )

                if row is not None:
                    existing_created = datetime.fromisoformat(row["created_at"])
                    if (
                        expected_created_at is not None
                        and existing_created != expected_created_at
                    ):
                        raise ConcurrencyConflictError(
                            f"Stale ADR write for '{decision.id}': timestamp mismatch"
                        )
                    if decision.created_at < existing_created:
                        raise ConcurrencyConflictError(
                            f"Stale ADR write for '{decision.id}': incoming timestamp precedes stored record"
                        )

                cursor.execute(
                    """
                INSERT OR REPLACE INTO decisions (
                    id, project_id, session_id, title, context, decision, consequences, status, alternatives_considered, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                    (
                        decision.id,
                        decision.project_id,
                        decision.session_id,
                        decision.title,
                        decision.context,
                        decision.decision,
                        decision.consequences,
                        decision.status,
                        json.dumps(decision.alternatives_considered),
                        decision.created_at.isoformat(),
                    ),
                )
                cursor.execute("COMMIT")
                self._decision_versions[decision.id] = current_ver + 1
                return decision
            except Exception:
                cursor.execute("ROLLBACK")
                raise

    def get_decision(self, decision_id: str) -> Optional[DecisionRecord]:
        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT * FROM decisions WHERE id = ?", (decision_id,))
            row = cursor.fetchone()
            if not row:
                return None
            return self._row_to_decision(row)

    def list_decisions(
        self,
        project_id: Optional[str] = None,
        session_id: Optional[str] = None,
        limit: int = 50,
    ) -> List[DecisionRecord]:
        with self.get_connection() as conn:
            cursor = conn.cursor()
            conditions = []
            params: list[object] = []
            if project_id:
                conditions.append("project_id = ?")
                params.append(project_id)
            if session_id:
                conditions.append("session_id = ?")
                params.append(session_id)

            where_clause = "WHERE " + " AND ".join(conditions) if conditions else ""
            sql = f"SELECT * FROM decisions {where_clause} ORDER BY created_at DESC LIMIT ?"
            params.append(limit)
            cursor.execute(sql, params)
            return [self._row_to_decision(r) for r in cursor.fetchall()]

    def _row_to_decision(self, row: sqlite3.Row) -> DecisionRecord:
        return DecisionRecord(
            id=row["id"],
            project_id=row["project_id"],
            session_id=row["session_id"],
            title=row["title"],
            context=row["context"],
            decision=row["decision"],
            consequences=row["consequences"] or "",
            status=row["status"],
            alternatives_considered=json.loads(row["alternatives_considered"]),
            created_at=datetime.fromisoformat(row["created_at"]),
        )

    # Checkpoint Operations
    def save_checkpoint(self, checkpoint: Checkpoint):
        with self.get_connection() as conn:
            cursor = conn.cursor()
            if "version" not in checkpoint.metadata:
                cursor.execute(
                    "SELECT metadata FROM checkpoints WHERE id = ?", (checkpoint.id,)
                )
                row = cursor.fetchone()
                if row is not None:
                    prev_meta = json.loads(row["metadata"])
                    checkpoint.metadata["version"] = (
                        int(prev_meta.get("version", 1)) + 1
                    )
                else:
                    cursor.execute(
                        "SELECT metadata FROM checkpoints WHERE session_id = ? ORDER BY timestamp DESC LIMIT 1",
                        (checkpoint.session_id,),
                    )
                    latest = cursor.fetchone()
                    prev_ver = (
                        int(json.loads(latest["metadata"]).get("version", 1))
                        if latest is not None
                        else 0
                    )
                    checkpoint.metadata["version"] = prev_ver + 1

            cursor.execute(
                """
            INSERT OR REPLACE INTO checkpoints (
                id, project_id, session_id, agent_id, timestamp, state_summary,
                active_task, modified_files, open_decisions, context_tokens_used, metadata
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
                (
                    checkpoint.id,
                    checkpoint.project_id,
                    checkpoint.session_id,
                    checkpoint.agent_id,
                    checkpoint.timestamp.isoformat(),
                    checkpoint.state_summary,
                    checkpoint.active_task,
                    json.dumps(checkpoint.modified_files),
                    json.dumps(checkpoint.open_decisions),
                    checkpoint.context_tokens_used,
                    json.dumps(checkpoint.metadata),
                ),
            )
            conn.commit()

    def save_checkpoint_checked(
        self,
        checkpoint: Checkpoint,
        expected_version: Optional[int] = None,
    ) -> Checkpoint:
        """Atomically persist a checkpoint only if the caller's version/timestamp is not stale."""
        with self.get_connection() as conn:
            conn.isolation_level = None
            cursor = conn.cursor()
            cursor.execute("BEGIN IMMEDIATE")
            try:
                cursor.execute(
                    "SELECT timestamp, metadata FROM checkpoints WHERE id = ?",
                    (checkpoint.id,),
                )
                row = cursor.fetchone()
                if row is None:
                    cursor.execute(
                        "SELECT timestamp, metadata FROM checkpoints WHERE session_id = ? ORDER BY timestamp DESC LIMIT 1",
                        (checkpoint.session_id,),
                    )
                    latest_row = cursor.fetchone()
                else:
                    latest_row = row

                current_ver = (
                    int(json.loads(latest_row["metadata"]).get("version", 1))
                    if latest_row is not None
                    else 0
                )

                if expected_version is not None and expected_version != current_ver:
                    raise ConcurrencyConflictError(
                        f"Stale checkpoint write for session '{checkpoint.session_id}': "
                        f"expected version {expected_version}, current version is {current_ver}"
                    )

                if row is not None:
                    existing_ts = datetime.fromisoformat(row["timestamp"])
                    if checkpoint.timestamp < existing_ts:
                        raise ConcurrencyConflictError(
                            f"Stale checkpoint write for '{checkpoint.id}': "
                            "incoming timestamp precedes stored checkpoint"
                        )

                checkpoint.metadata["version"] = current_ver + 1
                cursor.execute(
                    """
                INSERT OR REPLACE INTO checkpoints (
                    id, project_id, session_id, agent_id, timestamp, state_summary,
                    active_task, modified_files, open_decisions, context_tokens_used, metadata
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                    (
                        checkpoint.id,
                        checkpoint.project_id,
                        checkpoint.session_id,
                        checkpoint.agent_id,
                        checkpoint.timestamp.isoformat(),
                        checkpoint.state_summary,
                        checkpoint.active_task,
                        json.dumps(checkpoint.modified_files),
                        json.dumps(checkpoint.open_decisions),
                        checkpoint.context_tokens_used,
                        json.dumps(checkpoint.metadata),
                    ),
                )
                cursor.execute("COMMIT")
                return checkpoint
            except Exception:
                cursor.execute("ROLLBACK")
                raise

    def get_checkpoint(self, checkpoint_id: str) -> Optional[Checkpoint]:
        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute("SELECT * FROM checkpoints WHERE id = ?", (checkpoint_id,))
            row = cursor.fetchone()
            if not row:
                return None
            return self._row_to_checkpoint(row)

    def list_checkpoints(
        self,
        project_id: Optional[str] = None,
        session_id: Optional[str] = None,
        limit: int = 20,
    ) -> List[Checkpoint]:
        with self.get_connection() as conn:
            cursor = conn.cursor()
            conditions = []
            params: list[object] = []
            if project_id:
                conditions.append("project_id = ?")
                params.append(project_id)
            if session_id:
                conditions.append("session_id = ?")
                params.append(session_id)

            where_clause = "WHERE " + " AND ".join(conditions) if conditions else ""
            sql = f"SELECT * FROM checkpoints {where_clause} ORDER BY timestamp DESC LIMIT ?"
            params.append(limit)
            cursor.execute(sql, params)
            return [self._row_to_checkpoint(r) for r in cursor.fetchall()]

    def _row_to_checkpoint(self, row: sqlite3.Row) -> Checkpoint:
        return Checkpoint(
            id=row["id"],
            project_id=row["project_id"],
            session_id=row["session_id"],
            agent_id=row["agent_id"],
            timestamp=datetime.fromisoformat(row["timestamp"]),
            state_summary=row["state_summary"],
            active_task=row["active_task"] or "",
            modified_files=json.loads(row["modified_files"]),
            open_decisions=json.loads(row["open_decisions"]),
            context_tokens_used=row["context_tokens_used"],
            metadata=json.loads(row["metadata"]),
        )

    # Session Envelope Operations
    def save_session_envelope(self, envelope: UniversalSessionEnvelope):
        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(
                """
            INSERT OR REPLACE INTO session_envelopes (
                id, session_id, source_agent, title, summary, turns, artifacts, decisions, created_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
                (
                    envelope.id,
                    envelope.session_id,
                    envelope.source_agent,
                    envelope.title,
                    envelope.summary,
                    json.dumps([t.model_dump(mode="json") for t in envelope.turns]),
                    json.dumps(envelope.artifacts),
                    json.dumps(envelope.decisions),
                    envelope.created_at.isoformat(),
                ),
            )
            conn.commit()

    def get_session_envelope(
        self, session_id: str
    ) -> Optional[UniversalSessionEnvelope]:
        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(
                "SELECT * FROM session_envelopes WHERE session_id = ? ORDER BY created_at DESC LIMIT 1",
                (session_id,),
            )
            row = cursor.fetchone()
            if not row:
                return None
            turns_data = json.loads(row["turns"])
            return UniversalSessionEnvelope(
                id=row["id"],
                session_id=row["session_id"],
                source_agent=row["source_agent"],
                title=row["title"],
                summary=row["summary"] or "",
                turns=[UniversalTurn.model_validate(t) for t in turns_data],
                artifacts=json.loads(row["artifacts"]),
                decisions=json.loads(row["decisions"]),
                created_at=datetime.fromisoformat(row["created_at"]),
            )

    # Token Records & Telemetry Operations
    def save_token_record(self, record: TokenRecord):
        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(
                """
            INSERT OR REPLACE INTO token_records (
                id, timestamp, project_id, session_id, agent_id, task_id,
                provider, model, candidate_tokens, selected_tokens, output_tokens,
                tokens_avoided, cache_hit_tokens, cost_without_usd, cost_with_usd,
                cost_saved_usd, bytes_avoided, estimated, metadata
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
                (
                    record.id,
                    record.timestamp.isoformat(),
                    record.project_id,
                    record.session_id,
                    record.agent_id,
                    record.task_id,
                    record.provider,
                    record.model,
                    record.candidate_tokens,
                    record.selected_tokens,
                    record.output_tokens,
                    record.tokens_avoided,
                    record.cache_hit_tokens,
                    record.cost_without_usd,
                    record.cost_with_usd,
                    record.cost_saved_usd,
                    record.bytes_avoided,
                    1 if record.estimated else 0,
                    json.dumps(record.metadata),
                ),
            )
            conn.commit()

    def _row_to_token_record(self, row: sqlite3.Row) -> TokenRecord:
        return TokenRecord(
            id=row["id"],
            timestamp=datetime.fromisoformat(row["timestamp"]),
            project_id=row["project_id"],
            session_id=row["session_id"],
            agent_id=row["agent_id"],
            task_id=row["task_id"],
            provider=row["provider"],
            model=row["model"],
            candidate_tokens=row["candidate_tokens"],
            selected_tokens=row["selected_tokens"],
            output_tokens=row["output_tokens"],
            tokens_avoided=row["tokens_avoided"],
            cache_hit_tokens=row["cache_hit_tokens"],
            cost_without_usd=row["cost_without_usd"],
            cost_with_usd=row["cost_with_usd"],
            cost_saved_usd=row["cost_saved_usd"],
            bytes_avoided=row["bytes_avoided"],
            estimated=bool(row["estimated"]),
            metadata=json.loads(row["metadata"]),
        )

    def list_token_records(
        self,
        project_id: Optional[str] = None,
        session_id: Optional[str] = None,
        agent_id: Optional[str] = None,
        limit: int = 100,
    ) -> List[TokenRecord]:
        with self.get_connection() as conn:
            cursor = conn.cursor()
            conditions = []
            params: list[object] = []
            if project_id:
                conditions.append("project_id = ?")
                params.append(project_id)
            if session_id:
                conditions.append("session_id = ?")
                params.append(session_id)
            if agent_id:
                conditions.append("agent_id = ?")
                params.append(agent_id)

            where_clause = f"WHERE {' AND '.join(conditions)}" if conditions else ""
            sql = f"SELECT * FROM token_records {where_clause} ORDER BY timestamp DESC LIMIT ?"
            params.append(limit)
            cursor.execute(sql, params)
            return [self._row_to_token_record(r) for r in cursor.fetchall()]

    def get_token_summary(
        self,
        project_id: Optional[str] = None,
        session_id: Optional[str] = None,
    ) -> AnalyticsSummary:
        with self.get_connection() as conn:
            cursor = conn.cursor()
            conditions = []
            params = []
            if project_id:
                conditions.append("project_id = ?")
                params.append(project_id)
            if session_id:
                conditions.append("session_id = ?")
                params.append(session_id)

            where_clause = f"WHERE {' AND '.join(conditions)}" if conditions else ""
            sql = f"""
            SELECT
                COUNT(*) as total_events,
                COALESCE(SUM(candidate_tokens), 0) as total_candidate,
                COALESCE(SUM(selected_tokens), 0) as total_selected,
                COALESCE(SUM(output_tokens), 0) as total_output,
                COALESCE(SUM(tokens_avoided), 0) as total_avoided,
                COALESCE(SUM(bytes_avoided), 0) as total_bytes,
                COALESCE(SUM(cost_without_usd), 0.0) as total_cost_without,
                COALESCE(SUM(cost_with_usd), 0.0) as total_cost_with,
                COALESCE(SUM(cost_saved_usd), 0.0) as total_cost_saved,
                COALESCE(SUM(cache_hit_tokens), 0) as total_cache_hits,
                COALESCE(SUM(CASE WHEN estimated = 1 THEN 1 ELSE 0 END), 0) as estimated_count,
                COALESCE(SUM(CASE WHEN estimated = 0 THEN 1 ELSE 0 END), 0) as reported_count
            FROM token_records {where_clause}
            """
            cursor.execute(sql, params)
            row = cursor.fetchone()
            if not row or row["total_events"] == 0:
                return AnalyticsSummary()

            total_events = row["total_events"]
            total_cand = row["total_candidate"]
            total_avoid = row["total_avoided"]
            est_count = row["estimated_count"]
            rep_count = row["reported_count"]
            ratio = (
                round((total_avoid / total_cand) * 100.0, 2) if total_cand > 0 else 0.0
            )
            est_pct = (
                round((est_count / total_events) * 100.0, 1)
                if total_events > 0
                else 100.0
            )

            return AnalyticsSummary(
                total_events=total_events,
                total_candidate_tokens=total_cand,
                total_selected_tokens=row["total_selected"],
                total_output_tokens=row["total_output"],
                total_tokens_avoided=total_avoid,
                overall_reduction_ratio=ratio,
                bytes_not_transmitted=row["total_bytes"],
                total_cost_without_usd=round(row["total_cost_without"], 4),
                total_cost_with_usd=round(row["total_cost_with"], 4),
                cost_saved_usd=round(row["total_cost_saved"], 4),
                cache_hits=row["total_cache_hits"],
                estimated_percentage=est_pct,
                provider_reported_events=rep_count,
                estimated_events=est_count,
            )

    def get_token_breakdown(
        self,
        dimension: str = "provider",
        project_id: Optional[str] = None,
    ) -> List[BreakdownItem]:
        valid_dimensions = {
            "provider": "provider",
            "model": "model",
            "agent": "agent_id",
            "project": "project_id",
            "session": "session_id",
        }
        col = valid_dimensions.get(dimension.lower(), "provider")

        with self.get_connection() as conn:
            cursor = conn.cursor()
            conditions = []
            params = []
            if project_id:
                conditions.append("project_id = ?")
                params.append(project_id)

            where_clause = f"WHERE {' AND '.join(conditions)}" if conditions else ""
            sql = f"""
            SELECT
                COALESCE({col}, 'unknown') as dim_key,
                COUNT(*) as event_count,
                COALESCE(SUM(candidate_tokens), 0) as cand,
                COALESCE(SUM(selected_tokens), 0) as sel,
                COALESCE(SUM(output_tokens), 0) as out_tok,
                COALESCE(SUM(tokens_avoided), 0) as avoided,
                COALESCE(SUM(cost_without_usd), 0.0) as cost_without,
                COALESCE(SUM(cost_with_usd), 0.0) as cost_with,
                COALESCE(SUM(cost_saved_usd), 0.0) as cost_saved
            FROM token_records {where_clause}
            GROUP BY {col}
            ORDER BY avoided DESC
            """
            cursor.execute(sql, params)
            rows = cursor.fetchall()
            items = []
            for r in rows:
                c = r["cand"]
                a = r["avoided"]
                ratio = round((a / c) * 100.0, 2) if c > 0 else 0.0
                items.append(
                    BreakdownItem(
                        dimension=dimension,
                        key=str(r["dim_key"]),
                        count=r["event_count"],
                        candidate_tokens=c,
                        selected_tokens=r["sel"],
                        output_tokens=r["out_tok"],
                        tokens_avoided=a,
                        reduction_ratio=ratio,
                        cost_without_usd=round(r["cost_without"], 4),
                        cost_with_usd=round(r["cost_with"], 4),
                        cost_saved_usd=round(r["cost_saved"], 4),
                    )
                )
            return items

    # Bi-Temporal Knowledge Graph Operations
    def _row_to_kg_node(self, row: sqlite3.Row) -> KGNode:
        return KGNode(
            id=row["id"],
            kind=KGNodeKind(row["kind"]),
            canonical_ref=row["canonical_ref"],
            title=row["title"],
            metadata=json.loads(row["metadata_json"]),
            status=KGNodeStatus(row["status"]),
            version=int(row["version"]),
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )

    def _row_to_kg_edge(self, row: sqlite3.Row) -> KGEdge:
        return KGEdge(
            id=row["id"],
            source_id=row["source_id"],
            target_id=row["target_id"],
            relation=KGRelation(row["relation"]),
            valid_from=row["valid_from"],
            valid_to=row["valid_to"],
            commit_sha=row["commit_sha"],
            weight=float(row["weight"]),
            version=int(row["version"]),
        )

    def upsert_kg_node(
        self, node: KGNode, expected_version: Optional[int] = None
    ) -> KGNode:
        """Atomically insert or update a kg_nodes row with monotonic optimistic version locking."""
        with self.get_connection() as conn:
            conn.isolation_level = None
            cursor = conn.cursor()
            cursor.execute("BEGIN IMMEDIATE")
            try:
                cursor.execute(
                    "SELECT * FROM kg_nodes WHERE id = ? OR canonical_ref = ?",
                    (node.id, node.canonical_ref),
                )
                existing = cursor.fetchone()
                now_iso = node.updated_at or utc_now_iso()

                if existing is not None:
                    current_version = int(existing["version"])
                    if (
                        expected_version is not None
                        and expected_version != current_version
                    ):
                        raise ConcurrencyConflictError(
                            f"Stale kg_node write for '{node.canonical_ref}': "
                            f"expected version {expected_version}, current version is {current_version}"
                        )
                    new_version = current_version + 1
                    stored_id = existing["id"]
                    stored_created = existing["created_at"]
                    cursor.execute(
                        """
                        UPDATE kg_nodes
                        SET kind = ?, canonical_ref = ?, title = ?, metadata_json = ?,
                            status = ?, version = ?, updated_at = ?
                        WHERE id = ?
                        """,
                        (
                            node.kind.value,
                            node.canonical_ref,
                            node.title,
                            json.dumps(node.metadata, sort_keys=True),
                            node.status.value,
                            new_version,
                            now_iso,
                            stored_id,
                        ),
                    )
                    cursor.execute("COMMIT")
                    return KGNode(
                        id=stored_id,
                        kind=node.kind,
                        canonical_ref=node.canonical_ref,
                        title=node.title,
                        metadata=node.metadata,
                        status=node.status,
                        version=new_version,
                        created_at=stored_created,
                        updated_at=now_iso,
                    )

                if expected_version is not None and expected_version != 0:
                    raise ConcurrencyConflictError(
                        f"Stale kg_node write for '{node.canonical_ref}': "
                        f"expected version {expected_version}, node does not exist"
                    )

                created_iso = node.created_at or now_iso
                cursor.execute(
                    """
                    INSERT INTO kg_nodes (
                        id, kind, canonical_ref, title, metadata_json, status, version, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        node.id,
                        node.kind.value,
                        node.canonical_ref,
                        node.title,
                        json.dumps(node.metadata, sort_keys=True),
                        node.status.value,
                        1,
                        created_iso,
                        now_iso,
                    ),
                )
                cursor.execute("COMMIT")
                return node.model_copy(
                    update={
                        "version": 1,
                        "created_at": created_iso,
                        "updated_at": now_iso,
                    }
                )
            except Exception:
                cursor.execute("ROLLBACK")
                raise

    def get_kg_node(self, node_id_or_ref: str) -> Optional[KGNode]:
        with self.get_connection() as conn:
            cursor = conn.cursor()
            cursor.execute(
                "SELECT * FROM kg_nodes WHERE id = ? OR canonical_ref = ? LIMIT 1",
                (node_id_or_ref, node_id_or_ref),
            )
            row = cursor.fetchone()
            return self._row_to_kg_node(row) if row is not None else None

    def list_kg_nodes(
        self,
        kind: Optional[KGNodeKind] = None,
        status: Optional[KGNodeStatus] = None,
        limit: int = 500,
    ) -> List[KGNode]:
        with self.get_connection() as conn:
            cursor = conn.cursor()
            conditions: List[str] = []
            params: List[object] = []
            if kind is not None:
                conditions.append("kind = ?")
                params.append(kind.value)
            if status is not None:
                conditions.append("status = ?")
                params.append(status.value)
            where_clause = f"WHERE {' AND '.join(conditions)}" if conditions else ""
            params.append(limit)
            cursor.execute(
                f"SELECT * FROM kg_nodes {where_clause} ORDER BY canonical_ref ASC LIMIT ?",
                params,
            )
            return [self._row_to_kg_node(r) for r in cursor.fetchall()]

    def upsert_kg_edge(
        self, edge: KGEdge, expected_version: Optional[int] = None
    ) -> KGEdge:
        """Atomically insert or update a kg_edges row with monotonic optimistic version locking."""
        with self.get_connection() as conn:
            conn.isolation_level = None
            cursor = conn.cursor()
            cursor.execute("BEGIN IMMEDIATE")
            try:
                cursor.execute("SELECT * FROM kg_edges WHERE id = ?", (edge.id,))
                existing = cursor.fetchone()
                if existing is None and edge.valid_to is None:
                    cursor.execute(
                        """
                        SELECT * FROM kg_edges
                        WHERE source_id = ? AND target_id = ? AND relation = ? AND valid_to IS NULL
                        LIMIT 1
                        """,
                        (edge.source_id, edge.target_id, edge.relation.value),
                    )
                    existing = cursor.fetchone()

                if existing is not None:
                    current_version = int(existing["version"])
                    if (
                        expected_version is not None
                        and expected_version != current_version
                    ):
                        raise ConcurrencyConflictError(
                            f"Stale kg_edge write for '{existing['id']}': "
                            f"expected version {expected_version}, current version is {current_version}"
                        )
                    new_version = current_version + 1
                    cursor.execute(
                        """
                        UPDATE kg_edges
                        SET valid_to = ?, commit_sha = ?, weight = ?, version = ?
                        WHERE id = ?
                        """,
                        (
                            edge.valid_to,
                            edge.commit_sha
                            if edge.commit_sha is not None
                            else existing["commit_sha"],
                            edge.weight,
                            new_version,
                            existing["id"],
                        ),
                    )
                    cursor.execute("COMMIT")
                    return KGEdge(
                        id=existing["id"],
                        source_id=existing["source_id"],
                        target_id=existing["target_id"],
                        relation=KGRelation(existing["relation"]),
                        valid_from=existing["valid_from"],
                        valid_to=edge.valid_to,
                        commit_sha=edge.commit_sha
                        if edge.commit_sha is not None
                        else existing["commit_sha"],
                        weight=edge.weight,
                        version=new_version,
                    )

                if expected_version is not None and expected_version != 0:
                    raise ConcurrencyConflictError(
                        f"Stale kg_edge write for '{edge.id}': "
                        f"expected version {expected_version}, edge does not exist"
                    )

                cursor.execute(
                    """
                    INSERT INTO kg_edges (
                        id, source_id, target_id, relation, valid_from, valid_to, commit_sha, weight, version
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        edge.id,
                        edge.source_id,
                        edge.target_id,
                        edge.relation.value,
                        edge.valid_from,
                        edge.valid_to,
                        edge.commit_sha,
                        edge.weight,
                        1,
                    ),
                )
                cursor.execute("COMMIT")
                return edge.model_copy(update={"version": 1})
            except Exception:
                cursor.execute("ROLLBACK")
                raise

    def close_kg_edge(
        self,
        edge_id: str,
        valid_to: Optional[str] = None,
        expected_version: Optional[int] = None,
    ) -> KGEdge:
        """Close an active kg_edge by setting valid_to with optimistic version locking."""
        closed_at = valid_to or utc_now_iso()
        with self.get_connection() as conn:
            conn.isolation_level = None
            cursor = conn.cursor()
            cursor.execute("BEGIN IMMEDIATE")
            try:
                cursor.execute("SELECT * FROM kg_edges WHERE id = ?", (edge_id,))
                row = cursor.fetchone()
                if row is None:
                    raise ValueError(f"Edge '{edge_id}' not found")
                current_version = int(row["version"])
                if expected_version is not None and expected_version != current_version:
                    raise ConcurrencyConflictError(
                        f"Stale kg_edge invalidation for '{edge_id}': "
                        f"expected version {expected_version}, current version is {current_version}"
                    )
                new_version = current_version + 1
                cursor.execute(
                    "UPDATE kg_edges SET valid_to = ?, version = ? WHERE id = ?",
                    (closed_at, new_version, edge_id),
                )
                cursor.execute("COMMIT")
                return KGEdge(
                    id=row["id"],
                    source_id=row["source_id"],
                    target_id=row["target_id"],
                    relation=KGRelation(row["relation"]),
                    valid_from=row["valid_from"],
                    valid_to=closed_at,
                    commit_sha=row["commit_sha"],
                    weight=float(row["weight"]),
                    version=new_version,
                )
            except Exception:
                cursor.execute("ROLLBACK")
                raise

    def list_kg_edges(
        self,
        source_id: Optional[str] = None,
        target_id: Optional[str] = None,
        relation: Optional[KGRelation] = None,
        active_only: bool = False,
        limit: int = 1000,
    ) -> List[KGEdge]:
        with self.get_connection() as conn:
            cursor = conn.cursor()
            conditions: List[str] = []
            params: List[object] = []
            if source_id is not None:
                conditions.append("source_id = ?")
                params.append(source_id)
            if target_id is not None:
                conditions.append("target_id = ?")
                params.append(target_id)
            if relation is not None:
                conditions.append("relation = ?")
                params.append(relation.value)
            if active_only:
                conditions.append("valid_to IS NULL")
            where_clause = f"WHERE {' AND '.join(conditions)}" if conditions else ""
            params.append(limit)
            cursor.execute(
                f"SELECT * FROM kg_edges {where_clause} ORDER BY valid_from ASC, id ASC LIMIT ?",
                params,
            )
            return [self._row_to_kg_edge(r) for r in cursor.fetchall()]

    def supersede_kg_node_atomic(
        self,
        old_id_or_ref: str,
        new_node: KGNode,
        timestamp: Optional[str] = None,
        commit_sha: Optional[str] = None,
        transfer_governs: bool = True,
    ) -> tuple[KGNode, KGNode, List[KGEdge]]:
        """
        Atomically supersede an old node with a new node:
        - Marks old node status='superseded' (version++)
        - Closes old node's active governs edges with valid_to=now
        - Upserts new_node
        - Optionally creates new_node --governs--> old targets with valid_from=now
        - Adds new_node --supersedes--> old_node edge
        """
        now_iso = timestamp or utc_now_iso()
        with self.get_connection() as conn:
            conn.isolation_level = None
            cursor = conn.cursor()
            cursor.execute("BEGIN IMMEDIATE")
            try:
                cursor.execute(
                    "SELECT * FROM kg_nodes WHERE id = ? OR canonical_ref = ? LIMIT 1",
                    (old_id_or_ref, old_id_or_ref),
                )
                old_row = cursor.fetchone()
                if old_row is None:
                    raise ValueError(
                        f"Node '{old_id_or_ref}' not found for superseding"
                    )

                old_id = old_row["id"]
                old_new_ver = int(old_row["version"]) + 1
                cursor.execute(
                    "UPDATE kg_nodes SET status = ?, version = ?, updated_at = ? WHERE id = ?",
                    (KGNodeStatus.SUPERSEDED.value, old_new_ver, now_iso, old_id),
                )

                # Close all active governs edges from old_node
                cursor.execute(
                    """
                    SELECT * FROM kg_edges
                    WHERE source_id = ? AND relation = ? AND valid_to IS NULL
                    """,
                    (old_id, KGRelation.GOVERNS.value),
                )
                old_governs_rows = cursor.fetchall()
                for er in old_governs_rows:
                    cursor.execute(
                        "UPDATE kg_edges SET valid_to = ?, version = version + 1 WHERE id = ?",
                        (now_iso, er["id"]),
                    )

                # Upsert new_node
                cursor.execute(
                    "SELECT * FROM kg_nodes WHERE id = ? OR canonical_ref = ? LIMIT 1",
                    (new_node.id, new_node.canonical_ref),
                )
                existing_new = cursor.fetchone()
                if existing_new is not None:
                    new_id = existing_new["id"]
                    new_ver = int(existing_new["version"]) + 1
                    new_created = existing_new["created_at"]
                    cursor.execute(
                        """
                        UPDATE kg_nodes
                        SET kind = ?, canonical_ref = ?, title = ?, metadata_json = ?,
                            status = ?, version = ?, updated_at = ?
                        WHERE id = ?
                        """,
                        (
                            new_node.kind.value,
                            new_node.canonical_ref,
                            new_node.title,
                            json.dumps(new_node.metadata, sort_keys=True),
                            new_node.status.value,
                            new_ver,
                            now_iso,
                            new_id,
                        ),
                    )
                else:
                    new_id = new_node.id
                    new_ver = 1
                    new_created = new_node.created_at or now_iso
                    cursor.execute(
                        """
                        INSERT INTO kg_nodes (
                            id, kind, canonical_ref, title, metadata_json, status, version, created_at, updated_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            new_id,
                            new_node.kind.value,
                            new_node.canonical_ref,
                            new_node.title,
                            json.dumps(new_node.metadata, sort_keys=True),
                            new_node.status.value,
                            1,
                            new_created,
                            now_iso,
                        ),
                    )

                created_edges: List[KGEdge] = []
                # Add new_node --supersedes--> old_node
                sup_edge = KGEdge(
                    source_id=new_id,
                    target_id=old_id,
                    relation=KGRelation.SUPERSEDES,
                    valid_from=now_iso,
                    valid_to=None,
                    commit_sha=commit_sha,
                    weight=1.0,
                    version=1,
                )
                cursor.execute(
                    """
                    INSERT INTO kg_edges (
                        id, source_id, target_id, relation, valid_from, valid_to, commit_sha, weight, version
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        sup_edge.id,
                        sup_edge.source_id,
                        sup_edge.target_id,
                        sup_edge.relation.value,
                        sup_edge.valid_from,
                        sup_edge.valid_to,
                        sup_edge.commit_sha,
                        sup_edge.weight,
                        1,
                    ),
                )
                created_edges.append(sup_edge)

                if transfer_governs:
                    for er in old_governs_rows:
                        gov_edge = KGEdge(
                            source_id=new_id,
                            target_id=er["target_id"],
                            relation=KGRelation.GOVERNS,
                            valid_from=now_iso,
                            valid_to=None,
                            commit_sha=commit_sha,
                            weight=float(er["weight"]),
                            version=1,
                        )
                        cursor.execute(
                            """
                            INSERT INTO kg_edges (
                                id, source_id, target_id, relation, valid_from, valid_to, commit_sha, weight, version
                            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                            """,
                            (
                                gov_edge.id,
                                gov_edge.source_id,
                                gov_edge.target_id,
                                gov_edge.relation.value,
                                gov_edge.valid_from,
                                gov_edge.valid_to,
                                gov_edge.commit_sha,
                                gov_edge.weight,
                                1,
                            ),
                        )
                        created_edges.append(gov_edge)

                cursor.execute("SELECT * FROM kg_nodes WHERE id = ?", (old_id,))
                updated_old = self._row_to_kg_node(cursor.fetchone())
                cursor.execute("SELECT * FROM kg_nodes WHERE id = ?", (new_id,))
                saved_new = self._row_to_kg_node(cursor.fetchone())
                cursor.execute("COMMIT")
                return updated_old, saved_new, created_edges
            except Exception:
                cursor.execute("ROLLBACK")
                raise

    def query_kg_neighborhood_cte(
        self,
        anchor_refs: List[str],
        max_hops: int = 2,
        active_only: bool = True,
        as_of: Optional[str] = None,
    ) -> tuple[List[KGNode], List[KGEdge], dict[str, int], dict[str, str]]:
        """
        Cycle-safe 1-3 hop neighborhood traversal using a SQLite WITH RECURSIVE CTE.
        Returns (nodes, edges, hop_by_node_id, best_relation_by_node_id).
        """
        clamped_hops = max(0, min(max_hops, 3))
        if not anchor_refs:
            return [], [], {}, {}

        with self.get_connection() as conn:
            cursor = conn.cursor()
            placeholders = ",".join("?" for _ in anchor_refs)

            if as_of is not None:
                edge_time_clause = (
                    "e.valid_from <= ? AND (e.valid_to IS NULL OR e.valid_to > ?)"
                )
                node_time_clause = "n.created_at <= ?"
                edge_params: List[object] = [as_of, as_of]
                node_params: List[object] = [as_of]
            elif active_only:
                edge_time_clause = "e.valid_to IS NULL"
                node_time_clause = "n.status NOT IN ('superseded', 'archived')"
                edge_params = []
                node_params = []
            else:
                edge_time_clause = "1=1"
                node_time_clause = "1=1"
                edge_params = []
                node_params = []

            cte_sql = f"""
            WITH RECURSIVE walk(node_id, hop, via_relation, path) AS (
                SELECT n.id, 0, '', '/' || n.id || '/'
                FROM kg_nodes n
                WHERE (n.canonical_ref IN ({placeholders}) OR n.id IN ({placeholders}))
                  AND ({node_time_clause})

                UNION ALL

                SELECT
                    CASE WHEN e.source_id = w.node_id THEN e.target_id ELSE e.source_id END AS next_id,
                    w.hop + 1,
                    e.relation,
                    w.path || (CASE WHEN e.source_id = w.node_id THEN e.target_id ELSE e.source_id END) || '/'
                FROM walk w
                JOIN kg_edges e
                  ON (e.source_id = w.node_id OR e.target_id = w.node_id)
                JOIN kg_nodes n
                  ON n.id = (CASE WHEN e.source_id = w.node_id THEN e.target_id ELSE e.source_id END)
                WHERE w.hop < ?
                  AND ({edge_time_clause})
                  AND ({node_time_clause})
                  AND instr(w.path, '/' || (CASE WHEN e.source_id = w.node_id THEN e.target_id ELSE e.source_id END) || '/') = 0
            )
            SELECT node_id, hop, via_relation
            FROM walk
            ORDER BY hop ASC, via_relation ASC, node_id ASC
            """

            params: List[object] = (
                list(anchor_refs)
                + list(anchor_refs)
                + node_params
                + [clamped_hops]
                + edge_params
                + node_params
            )
            cursor.execute(cte_sql, params)
            walk_rows = cursor.fetchall()
            if not walk_rows:
                return [], [], {}, {}

            hop_by_id: dict[str, int] = {}
            rel_by_id: dict[str, str] = {}
            for r in walk_rows:
                nid = str(r["node_id"])
                hop = int(r["hop"])
                rel = str(r["via_relation"])
                if nid not in hop_by_id or hop < hop_by_id[nid]:
                    hop_by_id[nid] = hop
                    rel_by_id[nid] = rel

            node_ids = sorted(hop_by_id.keys())
            id_placeholders = ",".join("?" for _ in node_ids)
            cursor.execute(
                f"SELECT * FROM kg_nodes WHERE id IN ({id_placeholders})",
                node_ids,
            )
            nodes = [self._row_to_kg_node(r) for r in cursor.fetchall()]

            edge_sql = f"""
            SELECT * FROM kg_edges e
            WHERE e.source_id IN ({id_placeholders})
              AND e.target_id IN ({id_placeholders})
              AND ({edge_time_clause})
            ORDER BY e.valid_from ASC, e.id ASC
            """
            cursor.execute(edge_sql, node_ids + node_ids + edge_params)
            edges = [self._row_to_kg_edge(r) for r in cursor.fetchall()]

            return nodes, edges, hop_by_id, rel_by_id


class DatabaseProxy:
    def __init__(self, target: DatabaseManager):
        self._target = target

    def set_target(self, target: DatabaseManager):
        self._target = target

    def get_target(self) -> DatabaseManager:
        return self._target

    def __getattr__(self, name: str):
        return getattr(self._target, name)


_default_db = DatabaseManager()
db = DatabaseProxy(_default_db)
