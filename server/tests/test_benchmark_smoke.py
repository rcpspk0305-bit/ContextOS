from __future__ import annotations

import asyncio
import json
from pathlib import Path

from benchmarks.benchmark_token_savings import render_markdown_report, run_benchmark


def test_benchmark_token_savings_smoke(tmp_path: Path):
    """Verify deterministic token benchmark runs cleanly, beats baseline, and has 100% hash determinism."""
    report = asyncio.run(run_benchmark(iterations=2))

    assert report["repo_files"] == 50
    assert report["all_hashes_deterministic"] is True
    assert report["average_reduction_vs_baseline_pct"] > 50.0
    assert len(report["tasks"]) == 3

    for task in report["tasks"]:
        assert task["dispatched_tokens"] < task["baseline_tokens"]
        assert task["dispatched_tokens"] <= task["budget"]
        assert task["hash_deterministic"] is True
        assert task["payload_hash"]

    # Verify JSON and Markdown serialization
    md = render_markdown_report(report)
    assert "# ContextOS Deterministic Token-Savings Benchmark" in md
    json_path = tmp_path / "bench.json"
    json_path.write_text(json.dumps(report), encoding="utf-8")
    assert json.loads(json_path.read_text(encoding="utf-8"))["repo_files"] == 50
