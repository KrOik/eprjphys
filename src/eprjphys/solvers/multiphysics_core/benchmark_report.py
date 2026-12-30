"""Structured Markdown & JSON formatter for multiphysics benchmark suite reports."""

from __future__ import annotations

import json
from typing import Any


def format_benchmark_markdown(report: dict[str, Any]) -> str:
    """Format a ``run_multiphysics_benchmark_suite()`` dict as a Markdown table."""
    total = int(report["total"])
    passed = int(report["passed"])
    entries = report["entries"]
    total_ms = sum(float(e["latency_ms"]) for e in entries)
    lines = [
        f"# EprjPhys 多物理场基准验证报告（{passed}/{total} 通过，总耗时 {total_ms:.1f} ms）",
        "",
        "| 方向 | 求解器 | 状态 | 关键误差/指标 | 耗时 (ms) | 可信度 |",
        "| --- | --- | --- | --- | ---: | --- |",
    ]
    for e in entries:
        badge = "PASS" if e["passed"] else "FAIL"
        lines.append(
            f"| `{e['direction']}` | `{e['solver']}` | **{badge}** | "
            f"`{e['metric']}` | {e['latency_ms']:.2f} | `{e['confidence']}` |"
        )
    return "\n".join(lines) + "\n"


def format_benchmark_json(report: dict[str, Any]) -> str:
    """Serialize a benchmark report dict as canonical formatted JSON."""
    return json.dumps(report, ensure_ascii=False, indent=2)
