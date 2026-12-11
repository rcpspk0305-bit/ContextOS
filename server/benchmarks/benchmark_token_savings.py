#!/usr/bin/env python3
"""
Deterministic Token-Savings & Compilation Latency Benchmark Suite.

Compares naive full-repo + raw chat transcript prompting against ContextOS's
4-tier deterministic + Knowledge-Graph-routed context compiler over a synthetic
50-file repository fixture with zero LLM API calls.

Usage:
    python benchmarks/benchmark_token_savings.py
    python benchmarks/benchmark_token_savings.py --output-json report.json --output-md report.md
"""

from __future__ import annotations

import argparse
import asyncio
import json
import shutil
import statistics
import sys
import tempfile
import time
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

# Ensure `server/` is on sys.path when invoked directly
SERVER_DIR = Path(__file__).resolve().parents[1]
if str(SERVER_DIR) not in sys.path:
    sys.path.insert(0, str(SERVER_DIR))

import contextos.analytics.engine as ana_mod
import contextos.memory.code_graph as cg_mod
import contextos.memory.engine as mem_mod
import contextos.storage.db as db_mod
from contextos.config import settings
from contextos.context.compiler import context_compiler
from contextos.context.tokenizer import count_tokens
from contextos.memory.engine import memory_engine
from contextos.memory.knowledge_graph import knowledge_graph
from contextos.models.graph import KGNodeKind, KGNodeStatus, KGRelation
from contextos.storage.db import DatabaseManager


@dataclass
class TaskBenchmarkResult:
    name: str
    anchor_refs: list[str]
    budget: int
    baseline_tokens: int
    candidate_tokens: int
    dispatched_tokens: int
    pruned_tokens: int
    reduction_vs_baseline_pct: float
    reduction_vs_candidate_pct: float
    p50_latency_ms: float
    p95_latency_ms: float
    payload_hash: str
    hash_deterministic: bool


def _generate_synthetic_repo(root: Path, file_count: int = 50) -> list[Path]:
    """Create a deterministic 50-file Python + TypeScript repository with realistic imports & call chains."""
    created: list[Path] = []
    domains = ["auth", "billing", "orders", "inventory", "notifications"]
    for d in domains:
        (root / d).mkdir(parents=True, exist_ok=True)
        init_file = root / d / "__init__.py"
        init_file.write_text(f'"""Domain package: {d}."""\n', encoding="utf-8")

    # Core interconnected Python modules (40 files)
    for idx in range(40):
        domain = domains[idx % len(domains)]
        prev_domain = domains[(idx - 1) % len(domains)]
        mod_path = root / domain / f"service_{idx:02d}.py"
        import_line = (
            f"from {prev_domain}.service_{idx - 1:02d} import process_record_{idx - 1:02d}\n"
            if idx > 0
            else ""
        )
        call_line = (
            f"    upstream = process_record_{idx - 1:02d}(payload)\n"
            if idx > 0
            else "    upstream = payload\n"
        )
        body = (
            f'"""Module {domain}.service_{idx:02d} — deterministic benchmark fixture."""\n\n'
            f"from __future__ import annotations\n\n"
            f"{import_line}\n"
            f"DEFAULT_RETRY_LIMIT_{idx:02d} = 3\n"
            f"DEFAULT_TIMEOUT_MS_{idx:02d} = 1500\n\n\n"
            f"class {domain.capitalize()}Handler{idx:02d}:\n"
            f'    """Handles {domain} operations for partition {idx:02d}."""\n\n'
            f"    def __init__(self, tenant_id: str, max_retries: int = DEFAULT_RETRY_LIMIT_{idx:02d}) -> None:\n"
            f"        self.tenant_id = tenant_id\n"
            f"        self.max_retries = max_retries\n\n"
            f"    def validate_request(self, payload: dict[str, str]) -> bool:\n"
            f"        if not payload or 'id' not in payload:\n"
            f"            raise ValueError('Missing required payload id')\n"
            f"        return len(payload['id']) > 2 and bool(self.tenant_id)\n\n"
            f"    def execute_partition(self, payload: dict[str, str]) -> dict[str, str]:\n"
            f"        self.validate_request(payload)\n"
            f"        return {{'tenant': self.tenant_id, 'partition': '{idx:02d}', 'status': 'ok'}}\n\n\n"
            f"def process_record_{idx:02d}(payload: dict[str, str]) -> dict[str, str]:\n"
            f'    """Entry point for {domain} service_{idx:02d} with structured validation."""\n'
            f"{call_line}"
            f"    handler = {domain.capitalize()}Handler{idx:02d}(tenant_id=upstream.get('tenant', 'default'))\n"
            f"    result = handler.execute_partition(upstream)\n"
            f"    result['step'] = '{idx:02d}'\n"
            f"    return result\n"
        )
        mod_path.write_text(body, encoding="utf-8")
        created.append(mod_path)

    # TypeScript client modules (10 files) -> total 50 source files
    ts_dir = root / "web_client"
    ts_dir.mkdir(parents=True, exist_ok=True)
    for idx in range(10):
        ts_path = ts_dir / f"client_{idx:02d}.ts"
        imp = (
            f"import {{ fetchEntity{idx - 1:02d} }} from './client_{idx - 1:02d}';\n"
            if idx > 0
            else ""
        )
        body = (
            f"{imp}\n"
            f"export interface EntityPayload{idx:02d} {{\n"
            f"  id: string;\n"
            f"  tenant: string;\n"
            f"  revision: number;\n"
            f"}}\n\n"
            f"export async function fetchEntity{idx:02d}(payload: EntityPayload{idx:02d}): Promise<string> {{\n"
            f"  if (!payload.id) {{\n"
            f"    throw new Error('Missing entity id in client_{idx:02d}');\n"
            f"  }}\n"
            f"  return `${{payload.tenant}}:${{payload.id}}:r${{payload.revision}}`;\n"
            f"}}\n"
        )
        ts_path.write_text(body, encoding="utf-8")
        created.append(ts_path)

    assert len(created) == file_count
    return created


def _build_raw_transcript_replay(turns: int = 12) -> str:
    """Synthetic multi-turn raw chat transcript representing naive prompt replay."""
    blocks: list[str] = []
    for i in range(turns):
        blocks.append(
            f"[Turn {i + 1} - USER] Please inspect auth/service_00.py, billing/service_01.py, "
            f"orders/service_02.py, and web_client/client_00.ts to ensure idempotent retry handling "
            f"and clock skew tolerance across partition {i:02d}.\n"
            f"[Turn {i + 1} - ASSISTANT] I reviewed the handlers, validated tenant propagation, "
            f"checked retry limits, and traced downstream calls through service_{i:02d}.py. "
            f"Next we should verify failure telemetry and session checkpoint invariants.\n"
        )
    return "\n".join(blocks)


def _percentile(values: list[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    k = (len(ordered) - 1) * (pct / 100.0)
    low = int(k)
    high = min(low + 1, len(ordered) - 1)
    if low == high:
        return round(ordered[low], 2)
    return round(ordered[low] + (ordered[high] - ordered[low]) * (k - low), 2)


async def run_benchmark(iterations: int = 5) -> dict[str, Any]:
    """Execute the deterministic 50-file token-savings benchmark in an isolated temp workspace."""
    tmp_dir = Path(tempfile.mkdtemp(prefix="contextos_bench_"))
    ws_root = (tmp_dir / "repo").resolve()
    ws_root.mkdir(parents=True, exist_ok=True)
    db_file = tmp_dir / "benchmark.db"

    orig_target = db_mod.db.get_target()
    orig_ana_db = getattr(ana_mod, "db", None)
    orig_mem_db = getattr(mem_mod, "db", None)
    orig_ws_root = cg_mod.code_graph_indexer.workspace_root
    orig_proj_root = settings.PROJECT_ROOT

    test_db = DatabaseManager(db_path=str(db_file))
    db_mod.db.set_target(test_db)
    ana_mod.db = test_db
    mem_mod.db = test_db
    settings.PROJECT_ROOT = ws_root
    cg_mod.code_graph_indexer.workspace_root = ws_root

    try:
        files = _generate_synthetic_repo(ws_root, file_count=50)
        full_repo_text = "\n\n".join(f.read_text(encoding="utf-8") for f in files)
        raw_transcript = _build_raw_transcript_replay(turns=12)
        baseline_tokens = count_tokens(full_repo_text) + count_tokens(raw_transcript)

        # Index workspace deterministically into SQLite WAL code graph
        index_stats = cg_mod.code_graph_indexer.index_workspace()

        # Seed governing ADR, approved Tier-0 rule, episodic failure, and checkpoint
        adr = knowledge_graph.upsert_node(
            kind=KGNodeKind.ADR,
            canonical_ref="ADR-BENCH-01",
            title="Enforce strict tenant validation across service partitions",
            metadata={
                "decision": "Every service_XX entry point must validate tenant_id before writes."
            },
            status=KGNodeStatus.ACTIVE,
        )
        knowledge_graph.link_nodes(
            source_ref_or_id=adr.id,
            target_ref_or_id="auth/service_00.py::process_record_00",
            relation=KGRelation.GOVERNS,
        )
        rule, _ = knowledge_graph.propose_rule(
            rule_ref="rule::bench_retry_guard",
            title="Guard billing retries against duplicate charges",
            target_refs=["billing/service_01.py::process_record_01"],
            metadata={
                "rule": "Always pass idempotency keys before retrying billing/service_01.py."
            },
        )
        knowledge_graph.promote_rule(
            rule_id=rule.id,
            expected_version=rule.version,
            approver="benchmark-harness",
            rationale="Approved invariant for benchmark",
        )
        knowledge_graph.link_failure(
            failure_ref="FAIL-BENCH-01",
            title="Duplicate charge triggered during retry without idempotency key",
            target_refs=["billing/service_01.py::process_record_01"],
            metadata={
                "session_id": "bench-sess-1",
                "failure_category": "missing_idempotency",
            },
        )
        memory_engine.checkpoint(
            session_id="bench-handoff-session",
            agent_id="bench-agent-a",
            state_summary="Refactored auth/service_00.py and verified billing/service_01.py retries.",
            active_task="Complete cross-agent review of orders/service_02.py",
            modified_files=["orders/service_02.py::process_record_02"],
        )

        tasks = [
            (
                "refactor_symbol",
                "Refactor process_record_00 tenant validation while preserving ADR-BENCH-01",
                ["auth/service_00.py::process_record_00"],
                "bench-refactor-session",
                2500,
            ),
            (
                "debug_failure",
                "Debug recurring duplicate charge failure in billing/service_01.py",
                ["billing/service_01.py::process_record_01"],
                "bench-debug-session",
                2500,
            ),
            (
                "cross_agent_handoff",
                "Resume cross-agent handoff for orders/service_02.py",
                ["orders/service_02.py::process_record_02"],
                "bench-handoff-session",
                2500,
            ),
        ]

        results: list[TaskBenchmarkResult] = []
        for name, intent, anchors, sess_id, budget in tasks:
            latencies: list[float] = []
            hashes: set[str] = set()
            last_bundle = None
            for _ in range(max(2, iterations)):
                t0 = time.perf_counter()
                bundle = await context_compiler.compile(
                    intent=intent,
                    budget=budget,
                    session_id=sess_id,
                    anchor_refs=anchors,
                )
                elapsed_ms = (time.perf_counter() - t0) * 1000.0
                latencies.append(elapsed_ms)
                hashes.add(bundle.payload_hash)
                last_bundle = bundle

            assert last_bundle is not None
            dispatched = last_bundle.total_tokens
            candidate = last_bundle.candidate_tokens
            pruned = max(0, baseline_tokens - dispatched)
            red_base = round(
                ((baseline_tokens - dispatched) / baseline_tokens) * 100.0, 2
            )
            red_cand = (
                round(((candidate - dispatched) / candidate) * 100.0, 2)
                if candidate > 0
                else 0.0
            )
            results.append(
                TaskBenchmarkResult(
                    name=name,
                    anchor_refs=anchors,
                    budget=budget,
                    baseline_tokens=baseline_tokens,
                    candidate_tokens=candidate,
                    dispatched_tokens=dispatched,
                    pruned_tokens=pruned,
                    reduction_vs_baseline_pct=red_base,
                    reduction_vs_candidate_pct=red_cand,
                    p50_latency_ms=round(statistics.median(latencies), 2),
                    p95_latency_ms=_percentile(latencies, 95.0),
                    payload_hash=last_bundle.payload_hash,
                    hash_deterministic=(len(hashes) == 1),
                )
            )

        avg_reduction = round(
            sum(r.reduction_vs_baseline_pct for r in results) / len(results), 2
        )
        max_p95 = max(r.p95_latency_ms for r in results)
        all_deterministic = all(r.hash_deterministic for r in results)

        return {
            "repo_files": len(files),
            "index_stats": index_stats,
            "baseline_tokens": baseline_tokens,
            "iterations_per_task": max(2, iterations),
            "average_reduction_vs_baseline_pct": avg_reduction,
            "max_p95_latency_ms": max_p95,
            "all_hashes_deterministic": all_deterministic,
            "tasks": [asdict(r) for r in results],
        }
    finally:
        db_mod.db.set_target(orig_target)
        if orig_ana_db is not None:
            ana_mod.db = orig_ana_db
        if orig_mem_db is not None:
            mem_mod.db = orig_mem_db
        cg_mod.code_graph_indexer.workspace_root = orig_ws_root
        settings.PROJECT_ROOT = orig_proj_root
        shutil.rmtree(tmp_dir, ignore_errors=True)


def render_markdown_report(report: dict[str, Any]) -> str:
    lines = [
        "# ContextOS Deterministic Token-Savings Benchmark",
        "",
        f"- **Fixture Repo:** {report['repo_files']} synthetic Python/TypeScript files",
        f"- **Naive Baseline (Full Repo + 12-Turn Replay):** {report['baseline_tokens']:,} tokens",
        f"- **Average Token Reduction vs. Baseline:** {report['average_reduction_vs_baseline_pct']}%",
        f"- **Max p95 Compilation Latency:** {report['max_p95_latency_ms']} ms",
        f"- **100% Deterministic Payload Hashes:** {report['all_hashes_deterministic']}",
        "",
        "| Task | Baseline | Candidate | Dispatched | Pruned vs. Baseline | Reduction | p50 (ms) | p95 (ms) | Deterministic |",
        "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | :---: |",
    ]
    for t in report["tasks"]:
        lines.append(
            f"| `{t['name']}` | {t['baseline_tokens']:,} | {t['candidate_tokens']:,} | "
            f"{t['dispatched_tokens']:,} | {t['pruned_tokens']:,} | "
            f"{t['reduction_vs_baseline_pct']}% | {t['p50_latency_ms']} | "
            f"{t['p95_latency_ms']} | {'PASS' if t['hash_deterministic'] else 'FAIL'} |"
        )
    lines.append("")
    return "\n".join(lines)


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Run ContextOS deterministic token benchmark."
    )
    parser.add_argument(
        "--iterations", type=int, default=5, help="Iterations per task (default: 5)"
    )
    parser.add_argument(
        "--output-json", default="", help="Optional path to write JSON report"
    )
    parser.add_argument(
        "--output-md", default="", help="Optional path to write Markdown report"
    )
    args = parser.parse_args()

    report = asyncio.run(run_benchmark(iterations=args.iterations))
    md = render_markdown_report(report)

    if args.output_json:
        out_json = Path(args.output_json)
        out_json.parent.mkdir(parents=True, exist_ok=True)
        out_json.write_text(json.dumps(report, indent=2), encoding="utf-8")
    if args.output_md:
        out_md = Path(args.output_md)
        out_md.parent.mkdir(parents=True, exist_ok=True)
        out_md.write_text(md, encoding="utf-8")

    print(md)
    return 0 if report["all_hashes_deterministic"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
