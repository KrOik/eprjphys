"""Compact Top-N summaries (Agent-budget-friendly) and offline HTML report writer."""

from __future__ import annotations

import html
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any


@dataclass(slots=True)
class HotspotSummary:
    board_name: str
    max_ir_drop_mv: float
    steady_temp_c: float | None = None
    island_cell_count: int = 0
    return_path_crossings: int = 0
    top_findings: list[str] = field(default_factory=list)
    modeling_scope_note: str = (
        "Pre-check screening only (2D/2.5D DC IR-Drop, steady electro-thermal trend, "
        "geometric return-path split). Not a 3D full-wave EM sign-off solver."
    )

    def to_compact_dict(self, max_findings: int = 10) -> dict[str, Any]:
        payload = asdict(self)
        payload["top_findings"] = self.top_findings[:max_findings]
        return payload


def render_offline_html_summary(summary: HotspotSummary, out_path: Path) -> Path:
    """Write a self-contained offline HTML report with zero external CDN dependencies."""
    items = "".join(f"<li>{html.escape(f)}</li>" for f in summary.top_findings) or (
        "<li>No hotspots flagged.</li>"
    )
    temp_str = f"{summary.steady_temp_c:.2f} °C" if summary.steady_temp_c is not None else "N/A"
    doc = f"""<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8" />
  <title>EprjPhys Summary - {html.escape(summary.board_name)}</title>
  <style>
    body {{ font-family: system-ui, -apple-system, sans-serif; margin: 2rem; color: #1f2937; }}
    .grid {{
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(180px, 1fr));
      gap: 1rem;
    }}
    .card {{ border: 1px solid #d1d5db; border-radius: 8px; padding: 1rem; background: #f9fafb; }}
    .val {{ font-size: 1.4rem; font-weight: 700; margin-top: 0.25rem; }}
    .note {{ margin-top: 1.5rem; font-size: 0.9rem; color: #4b5563; }}
  </style>
</head>
<body>
  <h1>EprjPhys Pre-Check Summary: {html.escape(summary.board_name)}</h1>
  <div class="grid">
    <div class="card">
      <div>Max IR Drop</div><div class="val">{summary.max_ir_drop_mv:.2f} mV</div>
    </div>
    <div class="card">
      <div>Steady Temp</div><div class="val">{temp_str}</div>
    </div>
    <div class="card">
      <div>Copper Islands</div><div class="val">{summary.island_cell_count}</div>
    </div>
    <div class="card">
      <div>Return-Path Splits</div><div class="val">{summary.return_path_crossings}</div>
    </div>
  </div>
  <h2>Top Findings</h2>
  <ul>{items}</ul>
  <p class="note">{html.escape(summary.modeling_scope_note)}</p>
</body>
</html>
"""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(doc, encoding="utf-8")
    return out_path
