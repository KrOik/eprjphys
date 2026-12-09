"""100% offline interactive 2D Visual PCB Diff Workbench renderer.

Generates a single-file, zero-external-URL HTML5 + CSS3 + Canvas2D + inline SVG workbench
for inspecting hardware semantic diffs, per-layer copper geometry changes (Overlay, Swipe,
Blink, and Side-by-Side modes), BOM/Placement/Netlist deltas, Physics-Attributed
regressions, and historical QoR trend sparklines.

Layering: imports ONLY stdlib + `eprjphys.vcs.semantic_diff` (for ECN CSV export).
Never imports `server`, `mcp`, or `cli`.
"""

from __future__ import annotations

import html
import json
import math
from collections.abc import Mapping, Sequence
from typing import Any

from eprjphys.vcs.semantic_diff import render_ecn_csv

__all__ = [
    "render_qor_sparklines_svg",
    "render_visual_diff_html",
]

_LEDGER_SKIP_KEYS: frozenset[str] = frozenset(
    {
        "exit_code",
        "duration_ms",
        "elapsed_ms",
        "timestamp",
        "timestamp_utc",
        "commit_id",
        "branch",
        "target",
        "status",
    }
)

_METRIC_LABELS: dict[str, tuple[str, str]] = {
    "worst_ir_drop_mv": ("Worst IR Drop", "mV"),
    "worst_max_drop_mv": ("Worst IR Drop", "mV"),
    "max_drop_mv": ("Max IR Drop", "mV"),
    "worst_temp_rise_c": ("Worst Temp Rise", "°C"),
    "peak_temp_c": ("Peak Temp", "°C"),
    "worst_peak_temp_c": ("Peak Temp", "°C"),
    "return_path_crossings": ("Return Splits", ""),
    "impedance_violations": ("Impedance Viol.", ""),
    "total_overloaded_vias": ("Overloaded Vias", ""),
    "critical_ecns": ("Critical ECNs", ""),
    "total_changes": ("Total Changes", ""),
}


def _safe_json_for_script(obj: Any) -> str:
    """Serialize JSON safely for embedding inside an HTML `<script>` element."""
    raw = json.dumps(obj, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    return (
        raw.replace("</", "<\\/")
        .replace("<!--", "<\\!--")
        .replace("\u2028", "\\u2028")
        .replace("\u2029", "\\u2029")
    )


def _extract_ledger_series(
    history_ledger: Sequence[Mapping[str, Any]] | None,
) -> list[dict[str, Any]]:
    """Extract ordered numeric QoR metric time-series from a VCS/CI ledger."""
    if not history_ledger:
        return []
    series_map: dict[str, list[tuple[str, float]]] = {}
    for idx, entry in enumerate(history_ledger):
        if not isinstance(entry, Mapping):
            continue
        label = str(
            entry.get("commit_id")
            or entry.get("rev")
            or entry.get("label")
            or f"#{idx + 1}"
        )[:10]
        sources: list[Mapping[str, Any]] = []
        nested = entry.get("metrics")
        if isinstance(nested, Mapping):
            sources.append(nested)
        sources.append(entry)
        seen_in_row: set[str] = set()
        for src in sources:
            for key, val in src.items():
                if key in _LEDGER_SKIP_KEYS or key in seen_in_row:
                    continue
                if isinstance(val, bool) or not isinstance(val, (int, float)):
                    continue
                fval = float(val)
                if not math.isfinite(fval):
                    continue
                seen_in_row.add(key)
                series_map.setdefault(str(key), []).append((label, fval))

    out: list[dict[str, Any]] = []
    priority = list(_METRIC_LABELS.keys())
    ordered_keys = sorted(
        series_map.keys(),
        key=lambda k: (priority.index(k) if k in priority else 999, k),
    )
    for key in ordered_keys:
        pts = series_map[key]
        if not pts:
            continue
        title, unit = _METRIC_LABELS.get(key, (key.replace("_", " ").title(), ""))
        vals = [v for _, v in pts]
        latest = vals[-1]
        prev = vals[-2] if len(vals) >= 2 else latest
        delta = latest - prev
        out.append(
            {
                "key": key,
                "label": title,
                "unit": unit,
                "points": [{"rev": lbl, "value": round(v, 3)} for lbl, v in pts],
                "min": round(min(vals), 3),
                "max": round(max(vals), 3),
                "latest": round(latest, 3),
                "delta": round(delta, 3),
            }
        )
    return out


def render_qor_sparklines_svg(
    history_ledger: Sequence[Mapping[str, Any]] | None,
) -> str:
    """Render compact, zero-URL inline SVG QoR trend sparkline cards for the Physics tab."""
    series_list = _extract_ledger_series(history_ledger)
    if not series_list:
        return ""

    cards: list[str] = ['<div class="sparkline-grid">']
    width = 240.0
    height = 48.0
    pad_x = 6.0
    pad_y = 6.0

    for item in series_list[:8]:
        pts = item["points"]
        vals = [float(p["value"]) for p in pts]
        lo = min(vals)
        hi = max(vals)
        span = hi - lo if (hi - lo) > 1e-9 else 1.0
        n = len(vals)

        coords: list[tuple[float, float]] = []
        for idx, val in enumerate(vals):
            x = (
                pad_x + (width - 2.0 * pad_x) * (idx / (n - 1))
                if n > 1
                else width * 0.5
            )
            norm = (val - lo) / span if (hi - lo) > 1e-9 else 0.5
            y = height - pad_y - norm * (height - 2.0 * pad_y)
            coords.append((round(x, 2), round(y, 2)))

        poly_pts = " ".join(f"{x},{y}" for x, y in coords)
        area_pts = (
            f"{coords[0][0]},{height - 2:.1f} {poly_pts} "
            f"{coords[-1][0]},{height - 2:.1f}"
        )
        delta = float(item["delta"])
        if delta > 1e-6:
            stroke = "#ef4444"
            fill = "rgba(239,68,68,0.16)"
            delta_cls = "trend-up"
            delta_txt = f"+{delta:g}"
        elif delta < -1e-6:
            stroke = "#22c55e"
            fill = "rgba(34,197,94,0.16)"
            delta_cls = "trend-down"
            delta_txt = f"{delta:g}"
        else:
            stroke = "#38bdf8"
            fill = "rgba(56,189,248,0.14)"
            delta_cls = "trend-flat"
            delta_txt = "0"

        unit_suffix = f" {html.escape(item['unit'])}" if item["unit"] else ""
        dots = "".join(
            f'<circle cx="{x}" cy="{y}" r="2.2" fill="{stroke}">'
            f"<title>{html.escape(pts[i]['rev'])}: {pts[i]['value']}{unit_suffix}</title>"
            "</circle>"
            for i, (x, y) in enumerate(coords)
        )
        cards.append(
            '<div class="spark-card">'
            '<div class="spark-head">'
            f'<span class="spark-title">{html.escape(item["label"])}</span>'
            f'<span class="spark-val">{item["latest"]:g}{unit_suffix} '
            f'<em class="{delta_cls}">({delta_txt})</em></span>'
            "</div>"
            f'<svg class="qor-sparkline" viewBox="0 0 {int(width)} {int(height)}" '
            'preserveAspectRatio="none" role="img" '
            f'aria-label="{html.escape(item["label"])} trend">'
            f'<polygon points="{area_pts}" fill="{fill}" />'
            f'<polyline points="{poly_pts}" fill="none" stroke="{stroke}" '
            'stroke-width="1.8" stroke-linejoin="round" stroke-linecap="round" />'
            f"{dots}"
            "</svg>"
            '<div class="spark-foot">'
            f'<span>min {item["min"]:g}</span>'
            f'<span>{len(pts)} pts</span>'
            f'<span>max {item["max"]:g}</span>'
            "</div>"
            "</div>"
        )
    cards.append("</div>")
    return "\n".join(cards)


def _strip_external_urls(text: str) -> str:
    """Sanitize display text so no accidental `http://` or `https://` leaks into offline HTML."""
    return text.replace("https://", "").replace("http://", "")


def _prepare_viewer_data(
    diff_result: Mapping[str, Any],
    *,
    base_label: str,
    head_label: str,
    history_ledger: Sequence[Mapping[str, Any]] | None,
) -> dict[str, Any]:
    return {
        "schema_version": diff_result.get("schema_version", "eprjphys/vcs-diff/v1"),
        "base_label": base_label,
        "head_label": head_label,
        "summary": diff_result.get("summary") or {},
        "base_meta": diff_result.get("base_meta") or {},
        "head_meta": diff_result.get("head_meta") or {},
        "bom_diff": diff_result.get("bom_diff") or {"added": [], "removed": [], "modified": []},
        "placement_diff": diff_result.get("placement_diff") or [],
        "netlist_diff": diff_result.get("netlist_diff")
        or {"added_nets": [], "removed_nets": [], "pin_reassignments": []},
        "stackup_diff": diff_result.get("stackup_diff") or {},
        "layer_diff": diff_result.get("layer_diff") or {},
        "ecn_items": diff_result.get("ecn_items") or [],
        "physics_attribution": diff_result.get("physics_attribution") or [],
        "physics_verdict": diff_result.get("physics_verdict") or "",
        "base_geometry": diff_result.get("base_geometry") or {},
        "head_geometry": diff_result.get("head_geometry") or {},
        "ecn_csv": render_ecn_csv(diff_result),
        "qor_series": _extract_ledger_series(history_ledger),
    }


def render_visual_diff_html(
    diff_result: Mapping[str, Any],
    *,
    title: str = "EprjPhys Visual PCB Diff",
    base_label: str = "Base",
    head_label: str = "Head",
    history_ledger: Sequence[Mapping[str, Any]] | None = None,
) -> str:
    """Render a 100% offline, single-file interactive 2D Visual PCB Diff Workbench HTML."""
    safe_title = html.escape(_strip_external_urls(title))
    safe_base = html.escape(_strip_external_urls(base_label))
    safe_head = html.escape(_strip_external_urls(head_label))

    summary = diff_result.get("summary") or {}
    risks = summary.get("risk_counts") or {}
    c_crit = int(risks.get("critical", 0))
    c_high = int(risks.get("high", 0))
    c_med = int(risks.get("medium", 0))
    c_low = int(risks.get("low", 0))

    physics_attr = list(diff_result.get("physics_attribution") or [])
    regressed_cnt = sum(1 for a in physics_attr if a.get("status") == "regressed")
    improved_cnt = sum(1 for a in physics_attr if a.get("status") == "improved")
    if regressed_cnt > 0:
        phys_badge_cls = "badge-phys-fail"
        phys_badge_txt = f"Physics: {regressed_cnt} Regressed"
    elif improved_cnt > 0:
        phys_badge_cls = "badge-phys-pass"
        phys_badge_txt = f"Physics: {improved_cnt} Improved"
    elif physics_attr:
        phys_badge_cls = "badge-phys-ok"
        phys_badge_txt = "Physics: Stable"
    else:
        phys_badge_cls = "badge-phys-none"
        phys_badge_txt = "Physics: N/A"

    base_meta = diff_result.get("base_meta") or {}
    head_meta = diff_result.get("head_meta") or {}
    base_sha = str(base_meta.get("canonical_sha256") or "")[:8]
    head_sha = str(head_meta.get("canonical_sha256") or "")[:8]
    base_rev_txt = f"{safe_base} ({base_sha})" if base_sha else safe_base
    head_rev_txt = f"{safe_head} ({head_sha})" if head_sha else safe_head

    sparklines_html = render_qor_sparklines_svg(history_ledger)
    viewer_data = _prepare_viewer_data(
        diff_result,
        base_label=base_label,
        head_label=head_label,
        history_ledger=history_ledger,
    )
    embedded_json = _safe_json_for_script(viewer_data)

    return _HTML_TEMPLATE.format(
        title=safe_title,
        base_rev=base_rev_txt,
        head_rev=head_rev_txt,
        c_crit=c_crit,
        c_high=c_high,
        c_med=c_med,
        c_low=c_low,
        phys_badge_cls=phys_badge_cls,
        phys_badge_txt=html.escape(phys_badge_txt),
        sparklines_html=sparklines_html,
        embedded_json=embedded_json,
        css=_WORKBENCH_CSS,
        js=_WORKBENCH_JS,
    )


_WORKBENCH_CSS = """
:root {
  --bg-deep: #0b1120;
  --bg-panel: #0f172a;
  --bg-card: #131c31;
  --bg-hover: #1a2642;
  --border: #1e293b;
  --border-hi: #334155;
  --text: #e2e8f0;
  --text-dim: #94a3b8;
  --text-muted: #64748b;
  --added: #22c55e;
  --removed: #ef4444;
  --modified: #f59e0b;
  --unchanged: #64748b;
  --accent: #38bdf8;
  --crit: #f43f5e;
  --high: #f97316;
  --med: #eab308;
  --low: #38bdf8;
  --mono: "JetBrains Mono", "Cascadia Code", ui-monospace, Consolas, monospace;
  --sans: -apple-system, BlinkMacSystemFont, "Segoe UI", "Inter", system-ui, sans-serif;
}
* { box-sizing: border-box; margin: 0; padding: 0; }
html, body {
  width: 100%; height: 100%; overflow: hidden;
  background: var(--bg-deep); color: var(--text);
  font-family: var(--sans); font-size: 13px;
}
.app-shell {
  display: flex; flex-direction: column; width: 100vw; height: 100vh;
}
.topbar {
  height: 52px; flex: 0 0 52px;
  display: flex; align-items: center; justify-content: space-between; gap: 12px;
  padding: 0 14px; background: var(--bg-panel);
  border-bottom: 1px solid var(--border);
}
.brand-group { display: flex; align-items: center; gap: 10px; min-width: 0; }
.brand-icon { width: 26px; height: 26px; flex: 0 0 26px; }
.brand-title { font-size: 14px; font-weight: 700; letter-spacing: 0.01em; white-space: nowrap; }
.rev-pair {
  display: flex; align-items: center; gap: 6px;
  font-family: var(--mono); font-size: 11px;
}
.rev-pill {
  padding: 3px 8px; border-radius: 6px; border: 1px solid var(--border-hi);
  background: var(--bg-card); color: var(--text);
}
.rev-arrow { color: var(--text-muted); font-weight: 700; }
.header-pills { display: flex; align-items: center; gap: 6px; flex-wrap: nowrap; }
.risk-pill {
  display: inline-flex; align-items: center; gap: 5px;
  padding: 4px 9px; border-radius: 999px; border: 1px solid transparent;
  font-size: 11px; font-weight: 600; cursor: pointer; background: var(--bg-card);
  color: var(--text); transition: transform 0.1s, border-color 0.15s;
}
.risk-pill:hover { transform: translateY(-1px); border-color: var(--border-hi); }
.pill-crit { border-color: rgba(244,63,94,0.45); color: #fda4af; background: rgba(244,63,94,0.12); }
.pill-high {
  border-color: rgba(249,115,22,0.45); color: #fdba74; background: rgba(249,115,22,0.12);
}
.pill-med { border-color: rgba(234,179,8,0.4); color: #fde047; background: rgba(234,179,8,0.1); }
.pill-low { border-color: rgba(56,189,248,0.4); color: #7dd3fc; background: rgba(56,189,248,0.1); }
.badge-phys {
  padding: 4px 10px; border-radius: 999px; font-size: 11px; font-weight: 600;
  cursor: pointer; border: 1px solid var(--border-hi);
}
.badge-phys-fail {
  background: rgba(239,68,68,0.16); color: #fca5a5; border-color: rgba(239,68,68,0.5);
}
.badge-phys-pass {
  background: rgba(34,197,94,0.16); color: #86efac; border-color: rgba(34,197,94,0.5);
}
.badge-phys-ok {
  background: rgba(56,189,248,0.14); color: #7dd3fc; border-color: rgba(56,189,248,0.4);
}
.badge-phys-none { background: var(--bg-card); color: var(--text-muted); }
.header-actions { display: flex; align-items: center; gap: 6px; }
.btn {
  padding: 5px 10px; border-radius: 6px; border: 1px solid var(--border-hi);
  background: var(--bg-card); color: var(--text); font-size: 11.5px; font-weight: 600;
  cursor: pointer; transition: background 0.12s, border-color 0.12s;
}
.btn:hover { background: var(--bg-hover); border-color: var(--accent); }
.btn.active {
  background: rgba(56,189,248,0.18); border-color: var(--accent); color: #e0f2fe;
}
.workspace {
  flex: 1 1 auto; min-height: 0;
  display: grid; grid-template-columns: 230px 1fr 400px;
}
.sidebar {
  background: var(--bg-panel); border-right: 1px solid var(--border);
  display: flex; flex-direction: column; min-height: 0; overflow-y: auto;
  padding: 10px; gap: 12px;
}
.side-section { display: flex; flex-direction: column; gap: 6px; }
.side-hdr {
  display: flex; align-items: center; justify-content: space-between;
  font-size: 10.5px; font-weight: 700; text-transform: uppercase;
  letter-spacing: 0.08em; color: var(--text-dim);
}
.mini-links { display: flex; gap: 6px; }
.mini-link {
  background: none; border: none; color: var(--accent); font-size: 10.5px;
  cursor: pointer; padding: 0;
}
.mini-link:hover { text-decoration: underline; }
.chk-list { display: flex; flex-direction: column; gap: 4px; }
.chk-row {
  display: flex; align-items: center; justify-content: space-between; gap: 6px;
  padding: 4px 6px; border-radius: 5px; cursor: pointer;
  background: rgba(19,28,49,0.55); border: 1px solid transparent;
}
.chk-row:hover { border-color: var(--border-hi); background: var(--bg-card); }
.chk-left { display: flex; align-items: center; gap: 7px; min-width: 0; }
.chk-row input { accent-color: var(--accent); cursor: pointer; }
.swatch { width: 9px; height: 9px; border-radius: 2px; flex: 0 0 9px; }
.chk-name { font-size: 12px; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
.layer-delta { font-family: var(--mono); font-size: 10px; color: var(--text-dim); }
.legend-box {
  background: var(--bg-card); border: 1px solid var(--border); border-radius: 8px;
  padding: 8px 10px; display: grid; grid-template-columns: 1fr 1fr; gap: 6px;
  font-size: 11px; color: var(--text-dim);
}
.legend-item { display: flex; align-items: center; gap: 6px; }
.dot { width: 8px; height: 8px; border-radius: 50%; }
.viewport-col {
  display: flex; flex-direction: column; min-width: 0; min-height: 0;
  background: var(--bg-deep); position: relative;
}
.vp-toolbar {
  height: 42px; flex: 0 0 42px;
  display: flex; align-items: center; justify-content: space-between; gap: 8px;
  padding: 0 10px; background: rgba(15,23,42,0.92);
  border-bottom: 1px solid var(--border);
}
.mode-group {
  display: inline-flex; background: var(--bg-deep); border: 1px solid var(--border-hi);
  border-radius: 7px; padding: 2px; gap: 2px;
}
.mode-btn {
  padding: 4px 10px; border: none; border-radius: 5px; background: transparent;
  color: var(--text-dim); font-size: 11.5px; font-weight: 600; cursor: pointer;
}
.mode-btn.active { background: var(--accent); color: #082f49; }
.vp-controls { display: flex; align-items: center; gap: 6px; }
.blink-bar {
  display: none; align-items: center; gap: 8px;
  padding: 2px 8px; border-radius: 6px; background: var(--bg-card);
  border: 1px solid var(--border-hi); font-size: 11px;
}
.blink-bar.visible { display: inline-flex; }
.blink-bar input[type="range"] { width: 76px; accent-color: var(--accent); }
.blink-side {
  font-family: var(--mono); font-size: 10.5px; font-weight: 700;
  padding: 2px 6px; border-radius: 4px; background: rgba(56,189,248,0.16); color: #7dd3fc;
}
.canvas-stage {
  flex: 1 1 auto; position: relative; min-height: 0; overflow: hidden;
  cursor: grab; user-select: none;
}
.canvas-stage.dragging { cursor: grabbing; }
.canvas-single, .canvas-dual {
  position: absolute; inset: 0; width: 100%; height: 100%;
}
.canvas-dual { display: none; grid-template-columns: 1fr 1fr; gap: 2px; background: var(--border); }
.canvas-dual.active { display: grid; }
.dual-pane { position: relative; background: var(--bg-deep); overflow: hidden; }
.pane-tag {
  position: absolute; top: 10px; left: 10px; z-index: 5;
  padding: 3px 8px; border-radius: 5px; font-family: var(--mono); font-size: 11px;
  font-weight: 700; background: rgba(15,23,42,0.86); border: 1px solid var(--border-hi);
  pointer-events: none;
}
canvas { display: block; width: 100%; height: 100%; }
.swipe-handle {
  display: none; position: absolute; top: 0; bottom: 0; width: 2px;
  background: var(--accent); z-index: 12; cursor: ew-resize;
  box-shadow: 0 0 12px rgba(56,189,248,0.75);
}
.swipe-handle.visible { display: block; }
.swipe-knob {
  position: absolute; top: 50%; left: 50%; transform: translate(-50%, -50%);
  width: 28px; height: 42px; border-radius: 14px;
  background: var(--bg-panel); border: 2px solid var(--accent);
  display: flex; align-items: center; justify-content: center;
  color: var(--accent); font-weight: 800; font-size: 11px;
  box-shadow: 0 4px 16px rgba(0,0,0,0.5);
}
.swipe-tags {
  display: none; position: absolute; top: 10px; left: 10px; right: 10px;
  justify-content: space-between; pointer-events: none; z-index: 6;
}
.swipe-tags.visible { display: flex; }
.swipe-tags .pane-tag { position: static; }
.hover-hud {
  display: none; position: absolute; pointer-events: none; z-index: 20;
  background: rgba(15,23,42,0.95); border: 1px solid var(--accent);
  border-radius: 6px; padding: 6px 9px; font-size: 11px; max-width: 260px;
  box-shadow: 0 8px 24px rgba(0,0,0,0.5);
}
.hover-hud.visible { display: block; }
.vp-statusbar {
  height: 28px; flex: 0 0 28px;
  display: flex; align-items: center; justify-content: space-between;
  padding: 0 12px; background: var(--bg-panel); border-top: 1px solid var(--border);
  font-family: var(--mono); font-size: 11px; color: var(--text-dim);
}
.drawer {
  background: var(--bg-panel); border-left: 1px solid var(--border);
  display: flex; flex-direction: column; min-height: 0;
}
.drawer-tabs {
  display: grid; grid-template-columns: repeat(4, 1fr);
  border-bottom: 1px solid var(--border); background: var(--bg-deep);
}
.tab-btn {
  padding: 10px 6px; border: none; border-bottom: 2px solid transparent;
  background: transparent; color: var(--text-dim); font-size: 11.5px; font-weight: 600;
  cursor: pointer; white-space: nowrap;
}
.tab-btn.active {
  color: var(--accent); border-bottom-color: var(--accent); background: var(--bg-panel);
}
.drawer-body { flex: 1 1 auto; min-height: 0; overflow-y: auto; padding: 10px; }
.tab-pane { display: none; flex-direction: column; gap: 8px; }
.tab-pane.active { display: flex; }
.filter-row { display: flex; flex-direction: column; gap: 6px; }
.search-box {
  width: 100%; padding: 6px 9px; border-radius: 6px;
  border: 1px solid var(--border-hi); background: var(--bg-deep);
  color: var(--text); font-size: 12px; outline: none;
}
.search-box:focus { border-color: var(--accent); }
.chip-row { display: flex; flex-wrap: wrap; gap: 4px; }
.chip {
  padding: 3px 8px; border-radius: 999px; border: 1px solid var(--border-hi);
  background: var(--bg-card); color: var(--text-dim); font-size: 10.5px; font-weight: 600;
  cursor: pointer;
}
.chip.active { background: rgba(56,189,248,0.18); border-color: var(--accent); color: #e0f2fe; }
.ecn-card {
  background: var(--bg-card); border: 1px solid var(--border); border-left: 3px solid var(--accent);
  border-radius: 7px; padding: 8px 10px; cursor: pointer;
  display: flex; flex-direction: column; gap: 4px;
  transition: border-color 0.12s, background 0.12s;
}
.ecn-card:hover { background: var(--bg-hover); border-color: var(--border-hi); }
.ecn-card.sev-critical { border-left-color: var(--crit); }
.ecn-card.sev-high { border-left-color: var(--high); }
.ecn-card.sev-medium { border-left-color: var(--med); }
.ecn-card.sev-low { border-left-color: var(--low); }
.ecn-top { display: flex; align-items: center; justify-content: space-between; gap: 6px; }
.ecn-id { font-family: var(--mono); font-size: 10.5px; color: var(--text-dim); font-weight: 700; }
.sev-tag {
  font-size: 9.5px; font-weight: 800; text-transform: uppercase;
  padding: 2px 6px; border-radius: 4px;
}
.sev-tag.critical { background: rgba(244,63,94,0.2); color: #fda4af; }
.sev-tag.high { background: rgba(249,115,22,0.2); color: #fdba74; }
.sev-tag.medium { background: rgba(234,179,8,0.18); color: #fde047; }
.sev-tag.low { background: rgba(56,189,248,0.18); color: #7dd3fc; }
.ecn-title { font-size: 12px; font-weight: 600; color: var(--text); }
.ecn-detail { font-size: 11px; color: var(--text-dim); line-height: 1.4; }
.ecn-meta {
  display: flex; flex-wrap: wrap; gap: 6px; font-family: var(--mono);
  font-size: 10px; color: var(--text-muted);
}
.data-table { width: 100%; border-collapse: collapse; font-size: 11.5px; }
.data-table th {
  text-align: left; padding: 6px 6px; border-bottom: 1px solid var(--border-hi);
  color: var(--text-dim); font-size: 10.5px; font-weight: 700; text-transform: uppercase;
  position: sticky; top: 0; background: var(--bg-panel);
}
.data-table td {
  padding: 6px 6px; border-bottom: 1px solid var(--border);
  vertical-align: top; color: var(--text);
}
.data-table tr.clickable { cursor: pointer; }
.data-table tr.clickable:hover td { background: var(--bg-hover); }
.st-badge {
  display: inline-block; padding: 1px 6px; border-radius: 4px;
  font-size: 10px; font-weight: 700; text-transform: uppercase;
}
.st-added { background: rgba(34,197,94,0.18); color: #86efac; }
.st-removed { background: rgba(239,68,68,0.18); color: #fca5a5; }
.st-modified { background: rgba(245,158,11,0.18); color: #fcd34d; }
.st-moved { background: rgba(56,189,248,0.18); color: #7dd3fc; }
.st-regressed { background: rgba(239,68,68,0.2); color: #fca5a5; }
.st-improved { background: rgba(34,197,94,0.2); color: #86efac; }
.st-unchanged { background: rgba(100,116,139,0.2); color: #cbd5e1; }
.phys-card {
  background: var(--bg-card); border: 1px solid var(--border); border-radius: 8px;
  padding: 9px 10px; display: flex; flex-direction: column; gap: 6px; cursor: pointer;
}
.phys-card:hover { border-color: var(--accent); }
.phys-head { display: flex; align-items: center; justify-content: space-between; gap: 6px; }
.phys-target { font-family: var(--mono); font-size: 12px; font-weight: 700; }
.phys-vals { font-family: var(--mono); font-size: 11.5px; color: var(--text-dim); }
.cause-list { display: flex; flex-wrap: wrap; gap: 4px; }
.cause-chip {
  padding: 2px 7px; border-radius: 4px; font-size: 10.5px;
  background: rgba(56,189,248,0.12); border: 1px solid rgba(56,189,248,0.35);
  color: #bae6fd; cursor: pointer;
}
.cause-chip:hover { background: rgba(56,189,248,0.25); }
.sparkline-grid { display: grid; grid-template-columns: 1fr; gap: 8px; margin-top: 6px; }
.spark-card {
  background: var(--bg-card); border: 1px solid var(--border);
  border-radius: 8px; padding: 8px 10px;
}
.spark-head {
  display: flex; justify-content: space-between; align-items: baseline;
  margin-bottom: 4px;
}
.spark-title { font-size: 11px; font-weight: 700; color: var(--text-dim); }
.spark-val { font-family: var(--mono); font-size: 11.5px; font-weight: 700; }
.trend-up { color: #fca5a5; font-style: normal; }
.trend-down { color: #86efac; font-style: normal; }
.trend-flat { color: #7dd3fc; font-style: normal; }
.qor-sparkline { width: 100%; height: 48px; display: block; }
.spark-foot {
  display: flex; justify-content: space-between; margin-top: 3px;
  font-family: var(--mono); font-size: 10px; color: var(--text-muted);
}
.empty-note {
  padding: 18px 10px; text-align: center; color: var(--text-muted);
  font-size: 12px; border: 1px dashed var(--border-hi); border-radius: 8px;
}
.section-sub {
  font-size: 11px; font-weight: 700; text-transform: uppercase;
  letter-spacing: 0.06em; color: var(--text-dim); margin-top: 4px;
}
.net-pill-wrap { display: flex; flex-wrap: wrap; gap: 5px; }
"""

_WORKBENCH_JS = r"""
(function() {
  "use strict";
  const rawEl = document.getElementById("eprjphys-diff-data");
  const DATA = JSON.parse(rawEl.textContent || "{}");

  const COLORS = {
    added: "#22c55e",
    removed: "#ef4444",
    modified: "#f59e0b",
    unchanged: "#475569",
    outline: "#94a3b8",
    keepout: "#f43f5e",
    comp: "#64748b",
    focus: "#38bdf8",
    grid: "#162036",
    gridMajor: "#1e293b",
  };
  const LAYER_PALETTE = [
    "#38bdf8", "#a78bfa", "#34d399", "#fbbf24",
    "#f472b6", "#2dd4bf", "#fb923c", "#818cf8"
  ];

  const state = {
    mode: "overlay", // overlay | swipe | blink | side-by-side
    swipeFrac: 0.5,
    blinkHz: 1.5,
    blinkPlaying: true,
    blinkShowHead: true,
    showGrid: true,
    diffOnly: false,
    showLabels: true,
    visibleLayers: new Set(),
    visibleKinds: new Set([
      "traces", "vias", "pads", "pours", "components", "outline", "keepouts"
    ]),
    cam: { scale: 6, ox: 40, oy: 40 },
    targetCam: null,
    focusBox: null,
    focusUntil: 0,
    cursorWorld: null,
    dragging: false,
    swipeDragging: false,
    dragStart: { x: 0, y: 0, ox: 0, oy: 0 },
    ecnSeverity: "all",
    ecnQuery: "",
    bomFilter: "all",
    bomQuery: "",
    hoverItem: null,
  };

  const singleCanvas = document.getElementById("cv-main");
  const baseCanvas = document.getElementById("cv-base");
  const headCanvas = document.getElementById("cv-head");
  const stage = document.getElementById("canvas-stage");
  const dualWrap = document.getElementById("canvas-dual");
  const swipeHandle = document.getElementById("swipe-handle");
  const swipeTags = document.getElementById("swipe-tags");
  const blinkBar = document.getElementById("blink-bar");
  const blinkSideEl = document.getElementById("blink-side");
  const hoverHud = document.getElementById("hover-hud");
  const statusCoord = document.getElementById("status-coord");
  const statusZoom = document.getElementById("status-zoom");
  const statusMode = document.getElementById("status-mode");

  function collectLayers() {
    const set = new Set(Object.keys(DATA.layer_diff || {}));
    for (const g of [DATA.base_geometry, DATA.head_geometry]) {
      if (!g) continue;
      for (const k of ["traces", "vias", "pads", "pours", "keepouts", "components"]) {
        for (const it of (g[k] || [])) {
          if (it && it.layer) set.add(it.layer);
        }
      }
    }
    if (set.size === 0) set.add("TopLayer");
    return Array.from(set).sort();
  }

  const ALL_LAYERS = collectLayers();
  ALL_LAYERS.forEach(l => state.visibleLayers.add(l));

  function computeBoardBbox() {
    let x0 = Infinity, y0 = Infinity, x1 = -Infinity, y1 = -Infinity;
    function acc(b) {
      if (!b || b.length !== 4) return;
      if (b[0] < x0) x0 = b[0];
      if (b[1] < y0) y0 = b[1];
      if (b[2] > x1) x1 = b[2];
      if (b[3] > y1) y1 = b[3];
    }
    acc((DATA.base_meta || {}).bbox_mm);
    acc((DATA.head_meta || {}).bbox_mm);
    for (const g of [DATA.base_geometry, DATA.head_geometry]) {
      if (!g) continue;
      for (const ring of (g.outline || [])) {
        for (const p of ring) acc([p[0], p[1], p[0], p[1]]);
      }
      for (const k of ["traces", "vias", "pads", "pours", "keepouts", "components"]) {
        for (const it of (g[k] || [])) acc(it.bbox_mm);
      }
    }
    if (!isFinite(x0) || x1 <= x0 || y1 <= y0) return [0, 0, 50, 50];
    return [x0, y0, x1, y1];
  }
  const BOARD_BBOX = computeBoardBbox();

  function activeCanvasRect() {
    const cv = state.mode === "side-by-side" ? baseCanvas : singleCanvas;
    return cv.getBoundingClientRect();
  }

  function fitBbox(bbox, animate) {
    const rect = activeCanvasRect();
    const w = Math.max(rect.width, 120);
    const h = Math.max(rect.height, 120);
    const bw = Math.max(bbox[2] - bbox[0], 1.5);
    const bh = Math.max(bbox[3] - bbox[1], 1.5);
    const pad = 0.14;
    const scale = Math.min((w * (1 - 2 * pad)) / bw, (h * (1 - 2 * pad)) / bh);
    const cx = 0.5 * (bbox[0] + bbox[2]);
    const cy = 0.5 * (bbox[1] + bbox[3]);
    const next = {
      scale: Math.max(0.5, Math.min(scale, 180)),
      ox: w * 0.5 - cx * scale,
      oy: h * 0.5 - cy * scale,
    };
    if (animate) {
      state.targetCam = next;
    } else {
      state.cam = next;
      state.targetCam = null;
    }
  }

  function focusBbox(bbox) {
    if (!bbox || bbox.length !== 4) {
      fitBbox(BOARD_BBOX, true);
      return;
    }
    const pad = Math.max(2.0, 0.35 * Math.max(bbox[2] - bbox[0], bbox[3] - bbox[1]));
    fitBbox([bbox[0] - pad, bbox[1] - pad, bbox[2] + pad, bbox[3] + pad], true);
    state.focusBox = bbox;
    state.focusUntil = performance.now() + 4500;
  }

  function worldToScreen(wx, wy, h) {
    return [
      wx * state.cam.scale + state.cam.ox,
      h - (wy * state.cam.scale + state.cam.oy),
    ];
  }

  function screenToWorld(sx, sy, h) {
    return [
      (sx - state.cam.ox) / state.cam.scale,
      ((h - sy) - state.cam.oy) / state.cam.scale,
    ];
  }

  function drawGrid(ctx, w, h) {
    if (!state.showGrid) return;
    let step = 1;
    if (state.cam.scale < 2.5) step = 10;
    else if (state.cam.scale < 7) step = 5;
    else if (state.cam.scale > 28) step = 0.5;
    const [wx0, wy1] = screenToWorld(0, 0, h);
    const [wx1, wy0] = screenToWorld(w, h, h);
    const startX = Math.floor(wx0 / step) * step;
    const startY = Math.floor(wy0 / step) * step;
    ctx.lineWidth = 1;
    for (let x = startX; x <= wx1; x += step) {
      const [sx] = worldToScreen(x, 0, h);
      const major = Math.abs(Math.round(x / (step * 5)) * step * 5 - x) < 1e-4;
      ctx.strokeStyle = major ? COLORS.gridMajor : COLORS.grid;
      ctx.beginPath();
      ctx.moveTo(sx, 0);
      ctx.lineTo(sx, h);
      ctx.stroke();
    }
    for (let y = startY; y <= wy1; y += step) {
      const [, sy] = worldToScreen(0, y, h);
      const major = Math.abs(Math.round(y / (step * 5)) * step * 5 - y) < 1e-4;
      ctx.strokeStyle = major ? COLORS.gridMajor : COLORS.grid;
      ctx.beginPath();
      ctx.moveTo(0, sy);
      ctx.lineTo(w, sy);
      ctx.stroke();
    }
  }

  function drawPoly(ctx, pts, h, stroke, fill, lineW, dash) {
    if (!pts || pts.length < 2) return;
    ctx.save();
    if (dash) ctx.setLineDash(dash);
    ctx.beginPath();
    pts.forEach((p, idx) => {
      const [sx, sy] = worldToScreen(p[0], p[1], h);
      if (idx === 0) ctx.moveTo(sx, sy);
      else ctx.lineTo(sx, sy);
    });
    ctx.closePath();
    if (fill) { ctx.fillStyle = fill; ctx.fill(); }
    if (stroke) { ctx.strokeStyle = stroke; ctx.lineWidth = lineW || 1.2; ctx.stroke(); }
    ctx.restore();
  }

  function drawTrace(ctx, tr, h, color, alpha) {
    const pts = tr.points || [];
    if (pts.length < 2) return;
    ctx.save();
    ctx.globalAlpha = alpha;
    ctx.strokeStyle = color;
    ctx.lineCap = "round";
    ctx.lineJoin = "round";
    ctx.lineWidth = Math.max(1.4, (tr.width_mm || 0.2) * state.cam.scale);
    ctx.beginPath();
    pts.forEach((p, idx) => {
      const [sx, sy] = worldToScreen(p[0], p[1], h);
      if (idx === 0) ctx.moveTo(sx, sy);
      else ctx.lineTo(sx, sy);
    });
    ctx.stroke();
    ctx.restore();
  }

  function drawVia(ctx, via, h, color, alpha) {
    const [sx, sy] = worldToScreen(via.x_mm, via.y_mm, h);
    const rOuter = Math.max(2.6, (via.outer_mm || 0.6) * 0.5 * state.cam.scale);
    const rDrill = Math.max(1.1, (via.drill_mm || 0.3) * 0.5 * state.cam.scale);
    ctx.save();
    ctx.globalAlpha = alpha;
    ctx.fillStyle = color;
    ctx.beginPath();
    ctx.arc(sx, sy, rOuter, 0, Math.PI * 2);
    ctx.fill();
    ctx.fillStyle = "#0b1120";
    ctx.beginPath();
    ctx.arc(sx, sy, rDrill, 0, Math.PI * 2);
    ctx.fill();
    ctx.restore();
  }

  function drawPad(ctx, pad, h, color, alpha) {
    const [sx, sy] = worldToScreen(pad.x_mm, pad.y_mm, h);
    const pw = Math.max(2.5, (pad.w_mm || 0.5) * state.cam.scale);
    const ph = Math.max(2.5, (pad.h_mm || 0.5) * state.cam.scale);
    ctx.save();
    ctx.globalAlpha = alpha;
    ctx.fillStyle = color;
    ctx.fillRect(sx - pw * 0.5, sy - ph * 0.5, pw, ph);
    ctx.restore();
  }

  function drawComponent(ctx, comp, h, color, alpha) {
    const bb = comp.bbox_mm;
    if (!bb || bb.length !== 4) return;
    const [x0, y1] = worldToScreen(bb[0], bb[3], h);
    const [x1, y0] = worldToScreen(bb[2], bb[1], h);
    ctx.save();
    ctx.globalAlpha = alpha;
    ctx.strokeStyle = color;
    ctx.lineWidth = 1.2;
    ctx.strokeRect(x0, y1, Math.max(x1 - x0, 3), Math.max(y0 - y1, 3));
    if (state.showLabels && state.cam.scale >= 3.0) {
      ctx.fillStyle = color;
      ctx.font = "600 10px " + getComputedStyle(document.documentElement)
        .getPropertyValue("--mono");
      ctx.fillText(comp.refdes || "", x0 + 2, y1 - 3);
    }
    ctx.restore();
  }

  function renderSnapshotGeom(ctx, geom, w, h, tintColor, alphaBoost) {
    if (!geom) return;
    if (state.visibleKinds.has("outline")) {
      for (const ring of (geom.outline || [])) {
        drawPoly(ctx, ring, h, tintColor || COLORS.outline, "rgba(148,163,184,0.03)", 1.6);
      }
    }
    if (state.visibleKinds.has("pours")) {
      for (const pr of (geom.pours || [])) {
        if (!state.visibleLayers.has(pr.layer)) continue;
        const c = tintColor || "#334155";
        drawPoly(ctx, pr.points, h, c, c + "26", 1.0);
      }
    }
    if (state.visibleKinds.has("keepouts")) {
      for (const ko of (geom.keepouts || [])) {
        if (!state.visibleLayers.has(ko.layer)) continue;
        drawPoly(ctx, ko.points, h, COLORS.keepout, "rgba(244,63,94,0.09)", 1.2, [4, 3]);
      }
    }
    if (state.visibleKinds.has("traces")) {
      for (const tr of (geom.traces || [])) {
        if (!state.visibleLayers.has(tr.layer)) continue;
        drawTrace(ctx, tr, h, tintColor || "#64748b", alphaBoost);
      }
    }
    if (state.visibleKinds.has("pads")) {
      for (const pd of (geom.pads || [])) {
        if (!state.visibleLayers.has(pd.layer)) continue;
        drawPad(ctx, pd, h, tintColor || "#94a3b8", alphaBoost);
      }
    }
    if (state.visibleKinds.has("vias")) {
      for (const v of (geom.vias || [])) {
        if (!state.visibleLayers.has(v.layer)) continue;
        drawVia(ctx, v, h, tintColor || "#cbd5e1", alphaBoost);
      }
    }
    if (state.visibleKinds.has("components")) {
      for (const c of (geom.components || [])) {
        if (c.layer && !state.visibleLayers.has(c.layer)) continue;
        drawComponent(ctx, c, h, tintColor || COLORS.comp, alphaBoost * 0.9);
      }
    }
  }

  function renderDiffOverlay(ctx, w, h) {
    if (!state.diffOnly) {
      renderSnapshotGeom(ctx, DATA.base_geometry, w, h, COLORS.unchanged, 0.34);
    } else if (state.visibleKinds.has("outline")) {
      for (const ring of ((DATA.head_geometry || {}).outline || [])) {
        drawPoly(ctx, ring, h, COLORS.outline, null, 1.3);
      }
    }

    const ldiff = DATA.layer_diff || {};
    for (const [layer, cats] of Object.entries(ldiff)) {
      if (!state.visibleLayers.has(layer)) continue;
      if (state.visibleKinds.has("pours")) {
        for (const p of (cats.pours.removed || [])) {
          drawPoly(ctx, p.points, h, COLORS.removed, "rgba(239,68,68,0.18)", 1.5, [4, 2]);
        }
        for (const p of (cats.pours.added || [])) {
          drawPoly(ctx, p.points, h, COLORS.added, "rgba(34,197,94,0.18)", 1.5);
        }
        for (const m of (cats.pours.modified || [])) {
          drawPoly(ctx, m.base.points, h, COLORS.removed, "rgba(239,68,68,0.08)", 1.0, [3, 3]);
          drawPoly(ctx, m.head.points, h, COLORS.modified, "rgba(245,158,11,0.2)", 1.6);
        }
      }
      if (state.visibleKinds.has("keepouts")) {
        for (const k of (cats.keepouts.removed || [])) {
          drawPoly(ctx, k.points, h, COLORS.removed, "rgba(239,68,68,0.16)", 1.6, [5, 3]);
        }
        for (const k of (cats.keepouts.added || [])) {
          drawPoly(ctx, k.points, h, COLORS.added, "rgba(34,197,94,0.16)", 1.6, [5, 3]);
        }
        for (const m of (cats.keepouts.modified || [])) {
          drawPoly(ctx, m.head.points, h, COLORS.modified, "rgba(245,158,11,0.18)", 1.6, [5, 3]);
        }
      }
      if (state.visibleKinds.has("traces")) {
        for (const t of (cats.traces.removed || [])) drawTrace(ctx, t, h, COLORS.removed, 0.92);
        for (const t of (cats.traces.added || [])) drawTrace(ctx, t, h, COLORS.added, 0.95);
        for (const m of (cats.traces.modified || [])) {
          drawTrace(ctx, m.base, h, COLORS.removed, 0.45);
          drawTrace(ctx, m.head, h, COLORS.modified, 0.95);
        }
      }
      if (state.visibleKinds.has("pads")) {
        for (const p of (cats.pads.removed || [])) drawPad(ctx, p, h, COLORS.removed, 0.9);
        for (const p of (cats.pads.added || [])) drawPad(ctx, p, h, COLORS.added, 0.95);
        for (const m of (cats.pads.modified || [])) drawPad(ctx, m.head, h, COLORS.modified, 0.95);
      }
      if (state.visibleKinds.has("vias")) {
        for (const v of (cats.vias.removed || [])) drawVia(ctx, v, h, COLORS.removed, 0.92);
        for (const v of (cats.vias.added || [])) drawVia(ctx, v, h, COLORS.added, 0.95);
        for (const m of (cats.vias.modified || [])) drawVia(ctx, m.head, h, COLORS.modified, 0.95);
      }
    }

    if (state.visibleKinds.has("components")) {
      const bdiff = DATA.bom_diff || {};
      for (const c of (bdiff.removed || [])) drawComponent(ctx, c, h, COLORS.removed, 0.95);
      for (const c of (bdiff.added || [])) drawComponent(ctx, c, h, COLORS.added, 0.95);
      for (const m of (bdiff.modified || [])) {
        drawComponent(ctx, { refdes: m.refdes, bbox_mm: m.bbox_mm }, h, COLORS.modified, 0.95);
      }
      for (const mv of (DATA.placement_diff || [])) {
        drawComponent(ctx, { refdes: mv.refdes, bbox_mm: mv.bbox_mm }, h, COLORS.modified, 0.95);
      }
    }
  }

  function drawFocusRing(ctx, h, now) {
    if (!state.focusBox || now > state.focusUntil) return;
    const bb = state.focusBox;
    const [x0, y1] = worldToScreen(bb[0], bb[3], h);
    const [x1, y0] = worldToScreen(bb[2], bb[1], h);
    const pulse = 0.5 + 0.5 * Math.sin(now * 0.008);
    ctx.save();
    ctx.strokeStyle = COLORS.focus;
    ctx.lineWidth = 2.2;
    ctx.setLineDash([6, 4]);
    ctx.globalAlpha = 0.55 + 0.45 * pulse;
    ctx.strokeRect(x0 - 5, y1 - 5, Math.max(x1 - x0, 6) + 10, Math.max(y0 - y1, 6) + 10);
    ctx.restore();
  }

  function drawCrosshair(ctx, w, h) {
    if (!state.cursorWorld) return;
    const [sx, sy] = worldToScreen(state.cursorWorld[0], state.cursorWorld[1], h);
    ctx.save();
    ctx.strokeStyle = "rgba(56,189,248,0.28)";
    ctx.lineWidth = 1;
    ctx.beginPath();
    ctx.moveTo(sx, 0); ctx.lineTo(sx, h);
    ctx.moveTo(0, sy); ctx.lineTo(w, sy);
    ctx.stroke();
    ctx.restore();
  }

  function resizeCanvas(cv) {
    const dpr = window.devicePixelRatio || 1;
    const rect = cv.getBoundingClientRect();
    const tw = Math.max(1, Math.floor(rect.width * dpr));
    const th = Math.max(1, Math.floor(rect.height * dpr));
    if (cv.width !== tw || cv.height !== th) {
      cv.width = tw;
      cv.height = th;
    }
    const ctx = cv.getContext("2d");
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    return { ctx, w: rect.width, h: rect.height };
  }

  function drawFrame(now) {
    if (state.targetCam) {
      const k = 0.22;
      state.cam.scale += (state.targetCam.scale - state.cam.scale) * k;
      state.cam.ox += (state.targetCam.ox - state.cam.ox) * k;
      state.cam.oy += (state.targetCam.oy - state.cam.oy) * k;
      if (
        Math.abs(state.cam.scale - state.targetCam.scale) < 0.02 &&
        Math.abs(state.cam.ox - state.targetCam.ox) < 0.5 &&
        Math.abs(state.cam.oy - state.targetCam.oy) < 0.5
      ) {
        state.cam = { ...state.targetCam };
        state.targetCam = null;
      }
    }

    if (state.mode === "side-by-side") {
      const b = resizeCanvas(baseCanvas);
      const hd = resizeCanvas(headCanvas);
      b.ctx.fillStyle = "#0b1120"; b.ctx.fillRect(0, 0, b.w, b.h);
      hd.ctx.fillStyle = "#0b1120"; hd.ctx.fillRect(0, 0, hd.w, hd.h);
      drawGrid(b.ctx, b.w, b.h);
      drawGrid(hd.ctx, hd.w, hd.h);
      renderSnapshotGeom(b.ctx, DATA.base_geometry, b.w, b.h, null, 0.9);
      renderSnapshotGeom(hd.ctx, DATA.head_geometry, hd.w, hd.h, null, 0.9);
      drawFocusRing(b.ctx, b.h, now);
      drawFocusRing(hd.ctx, hd.h, now);
      drawCrosshair(b.ctx, b.w, b.h);
      drawCrosshair(hd.ctx, hd.w, hd.h);
    } else {
      const { ctx, w, h } = resizeCanvas(singleCanvas);
      ctx.fillStyle = "#0b1120";
      ctx.fillRect(0, 0, w, h);
      drawGrid(ctx, w, h);
      if (state.mode === "overlay") {
        renderDiffOverlay(ctx, w, h);
      } else if (state.mode === "swipe") {
        const splitX = Math.round(w * state.swipeFrac);
        swipeHandle.style.left = splitX + "px";
        ctx.save();
        ctx.beginPath(); ctx.rect(0, 0, splitX, h); ctx.clip();
        renderSnapshotGeom(ctx, DATA.base_geometry, w, h, "#f87171", 0.85);
        ctx.restore();
        ctx.save();
        ctx.beginPath(); ctx.rect(splitX, 0, w - splitX, h); ctx.clip();
        renderSnapshotGeom(ctx, DATA.head_geometry, w, h, "#4ade80", 0.88);
        ctx.restore();
      } else if (state.mode === "blink") {
        if (state.blinkShowHead) {
          renderSnapshotGeom(ctx, DATA.head_geometry, w, h, "#4ade80", 0.9);
        } else {
          renderSnapshotGeom(ctx, DATA.base_geometry, w, h, "#f87171", 0.9);
        }
      }
      drawFocusRing(ctx, h, now);
      drawCrosshair(ctx, w, h);
    }

    statusZoom.textContent = "Zoom: " + Math.round((state.cam.scale / 6) * 100) + "%";
    requestAnimationFrame(drawFrame);
  }

  // Blink timer
  let lastBlinkTick = performance.now();
  setInterval(() => {
    if (state.mode !== "blink" || !state.blinkPlaying) return;
    const now = performance.now();
    const intervalMs = 500 / Math.max(0.25, state.blinkHz);
    if (now - lastBlinkTick >= intervalMs) {
      lastBlinkTick = now;
      state.blinkShowHead = !state.blinkShowHead;
      blinkSideEl.textContent = state.blinkShowHead ? "HEAD" : "BASE";
    }
  }, 50);

  function hitTest(wx, wy) {
    const tol = 8 / Math.max(state.cam.scale, 1);
    for (const ecn of (DATA.ecn_items || [])) {
      const bb = ecn.bbox_mm;
      if (!bb || bb.length !== 4) continue;
      if (wx >= bb[0] - tol && wx <= bb[2] + tol && wy >= bb[1] - tol && wy <= bb[3] + tol) {
        return {
          title: ecn.id + " · " + ecn.title,
          sub: ecn.severity.toUpperCase() + " · " + ecn.detail,
        };
      }
    }
    for (const c of ((DATA.head_geometry || {}).components || [])) {
      const bb = c.bbox_mm;
      if (!bb) continue;
      if (wx >= bb[0] && wx <= bb[2] && wy >= bb[1] && wy <= bb[3]) {
        return {
          title: c.refdes + " (" + (c.value || "-") + ")",
          sub: (c.footprint || "") + " · " + c.layer,
        };
      }
    }
    return null;
  }

  function bindCanvasEvents(cv) {
    cv.addEventListener("mousedown", (ev) => {
      if (ev.button !== 0 && ev.button !== 1) return;
      state.dragging = true;
      state.targetCam = null;
      stage.classList.add("dragging");
      state.dragStart = { x: ev.clientX, y: ev.clientY, ox: state.cam.ox, oy: state.cam.oy };
    });
    cv.addEventListener("mousemove", (ev) => {
      const rect = cv.getBoundingClientRect();
      const sx = ev.clientX - rect.left;
      const sy = ev.clientY - rect.top;
      if (state.dragging) {
        state.cam.ox = state.dragStart.ox + (ev.clientX - state.dragStart.x);
        state.cam.oy = state.dragStart.oy - (ev.clientY - state.dragStart.y);
      }
      const [wx, wy] = screenToWorld(sx, sy, rect.height);
      state.cursorWorld = [wx, wy];
      statusCoord.textContent = "X: " + wx.toFixed(3) + " mm  Y: " + wy.toFixed(3) + " mm";
      const hit = hitTest(wx, wy);
      if (hit && !state.dragging) {
        hoverHud.innerHTML =
          "<strong>" + esc(hit.title) + "</strong>" +
          "<div style='color:#94a3b8;margin-top:2px'>" + esc(hit.sub) + "</div>";
        hoverHud.style.left = Math.min(rect.width - 260, sx + 14) + "px";
        hoverHud.style.top = Math.max(8, sy - 10) + "px";
        hoverHud.classList.add("visible");
      } else {
        hoverHud.classList.remove("visible");
      }
    });
    cv.addEventListener("mouseleave", () => { hoverHud.classList.remove("visible"); });
    cv.addEventListener("wheel", (ev) => {
      ev.preventDefault();
      state.targetCam = null;
      const rect = cv.getBoundingClientRect();
      const sx = ev.clientX - rect.left;
      const sy = ev.clientY - rect.top;
      const [wx, wy] = screenToWorld(sx, sy, rect.height);
      const factor = ev.deltaY < 0 ? 1.16 : 1 / 1.16;
      const nextScale = Math.max(0.4, Math.min(260, state.cam.scale * factor));
      state.cam.scale = nextScale;
      state.cam.ox = sx - wx * nextScale;
      state.cam.oy = (rect.height - sy) - wy * nextScale;
    }, { passive: false });
  }

  [singleCanvas, baseCanvas, headCanvas].forEach(bindCanvasEvents);
  window.addEventListener("mouseup", () => {
    state.dragging = false;
    state.swipeDragging = false;
    stage.classList.remove("dragging");
  });

  swipeHandle.addEventListener("mousedown", (ev) => {
    ev.stopPropagation();
    state.swipeDragging = true;
  });
  window.addEventListener("mousemove", (ev) => {
    if (!state.swipeDragging) return;
    const rect = stage.getBoundingClientRect();
    state.swipeFrac = Math.max(0.03, Math.min(0.97, (ev.clientX - rect.left) / rect.width));
  });

  function setMode(mode) {
    state.mode = mode;
    document.querySelectorAll(".mode-btn").forEach(b => {
      b.classList.toggle("active", b.dataset.mode === mode);
    });
    dualWrap.classList.toggle("active", mode === "side-by-side");
    singleCanvas.style.display = mode === "side-by-side" ? "none" : "block";
    swipeHandle.classList.toggle("visible", mode === "swipe");
    swipeTags.classList.toggle("visible", mode === "swipe");
    blinkBar.classList.toggle("visible", mode === "blink");
    statusMode.textContent = "Mode: " + mode.toUpperCase();
    setTimeout(() => fitBbox(BOARD_BBOX, false), 0);
  }

  document.querySelectorAll(".mode-btn").forEach(b => {
    b.addEventListener("click", () => setMode(b.dataset.mode));
  });

  document.getElementById("btn-fit").addEventListener("click", () => fitBbox(BOARD_BBOX, true));
  document.getElementById("btn-grid").addEventListener("click", (ev) => {
    state.showGrid = !state.showGrid;
    ev.currentTarget.classList.toggle("active", state.showGrid);
  });
  document.getElementById("btn-diff-only").addEventListener("click", (ev) => {
    state.diffOnly = !state.diffOnly;
    ev.currentTarget.classList.toggle("active", state.diffOnly);
  });
  document.getElementById("btn-labels").addEventListener("click", (ev) => {
    state.showLabels = !state.showLabels;
    ev.currentTarget.classList.toggle("active", state.showLabels);
  });
  document.getElementById("blink-speed").addEventListener("input", (ev) => {
    state.blinkHz = parseFloat(ev.target.value);
    document.getElementById("blink-hz-val").textContent = state.blinkHz.toFixed(1) + " Hz";
  });
  document.getElementById("blink-toggle").addEventListener("click", (ev) => {
    state.blinkPlaying = !state.blinkPlaying;
    ev.currentTarget.textContent = state.blinkPlaying ? "Pause" : "Play";
  });

  function esc(s) {
    return String(s == null ? "" : s)
      .replace(/&/g, "&amp;").replace(/</g, "&lt;")
      .replace(/>/g, "&gt;").replace(/"/g, "&quot;");
  }

  // Build Sidebar Layer Toggles
  function buildLayerSidebar() {
    const list = document.getElementById("layer-list");
    list.innerHTML = "";
    ALL_LAYERS.forEach((lyr, idx) => {
      const ld = (DATA.layer_diff || {})[lyr] || {};
      let addC = 0, remC = 0, modC = 0;
      for (const k of ["traces", "vias", "pads", "pours", "keepouts"]) {
        if (ld[k]) {
          addC += (ld[k].added || []).length;
          remC += (ld[k].removed || []).length;
          modC += (ld[k].modified || []).length;
        }
      }
      const row = document.createElement("label");
      row.className = "chk-row";
      const swatch = LAYER_PALETTE[idx % LAYER_PALETTE.length];
      const deltaTxt = (addC || remC || modC) ? ("+" + addC + "/-" + remC + "/~" + modC) : "0";
      row.innerHTML =
        '<span class="chk-left">' +
        '<input type="checkbox" checked data-layer="' + esc(lyr) + '">' +
        '<span class="swatch" style="background:' + swatch + '"></span>' +
        '<span class="chk-name">' + esc(lyr) + "</span>" +
        '</span><span class="layer-delta">' + deltaTxt + "</span>";
      row.querySelector("input").addEventListener("change", (ev) => {
        if (ev.target.checked) state.visibleLayers.add(lyr);
        else state.visibleLayers.delete(lyr);
      });
      list.appendChild(row);
    });
  }

  document.getElementById("layers-all").addEventListener("click", () => {
    ALL_LAYERS.forEach(l => state.visibleLayers.add(l));
    document.querySelectorAll("#layer-list input").forEach(i => { i.checked = true; });
  });
  document.getElementById("layers-none").addEventListener("click", () => {
    state.visibleLayers.clear();
    document.querySelectorAll("#layer-list input").forEach(i => { i.checked = false; });
  });

  document.querySelectorAll("#kind-list input").forEach(inp => {
    inp.addEventListener("change", (ev) => {
      const k = ev.target.dataset.kind;
      if (ev.target.checked) state.visibleKinds.add(k);
      else state.visibleKinds.delete(k);
    });
  });

  // Drawer tabs
  function selectTab(tabId) {
    document.querySelectorAll(".tab-btn").forEach(b => {
      b.classList.toggle("active", b.dataset.tab === tabId);
    });
    document.querySelectorAll(".tab-pane").forEach(p => {
      p.classList.toggle("active", p.id === "tab-" + tabId);
    });
  }
  document.querySelectorAll(".tab-btn").forEach(b => {
    b.addEventListener("click", () => selectTab(b.dataset.tab));
  });
  document.querySelectorAll(".risk-pill").forEach(p => {
    p.addEventListener("click", () => {
      state.ecnSeverity = p.dataset.sev;
      selectTab("ecn");
      syncEcnChips();
      renderEcnList();
    });
  });
  document.getElementById("hdr-phys-badge").addEventListener("click", () => selectTab("physics"));

  function syncEcnChips() {
    document.querySelectorAll("#ecn-chips .chip").forEach(c => {
      c.classList.toggle("active", c.dataset.sev === state.ecnSeverity);
    });
  }

  function renderEcnList() {
    const wrap = document.getElementById("ecn-list");
    const q = state.ecnQuery.toLowerCase();
    const items = (DATA.ecn_items || []).filter(e => {
      if (state.ecnSeverity !== "all" && e.severity !== state.ecnSeverity) return false;
      if (!q) return true;
      const hay = [
        e.id, e.title, e.detail, e.refdes, e.net, e.layer, e.category,
      ].join(" ").toLowerCase();
      return hay.includes(q);
    });
    if (!items.length) {
      wrap.innerHTML = '<div class="empty-note">No ECN items match current filter.</div>';
      return;
    }
    wrap.innerHTML = "";
    items.forEach(item => {
      const card = document.createElement("div");
      card.className = "ecn-card sev-" + item.severity;
      const bbTxt = item.bbox_mm
        ? "[" + item.bbox_mm.map(v => Number(v).toFixed(1)).join(", ") + "] mm"
        : "";
      card.innerHTML =
        '<div class="ecn-top">' +
        '<span class="ecn-id">' + esc(item.id) + " · " + esc(item.category) + "</span>" +
        '<span class="sev-tag ' + esc(item.severity) + '">' + esc(item.severity) + "</span>" +
        "</div>" +
        '<div class="ecn-title">' + esc(item.title) + "</div>" +
        '<div class="ecn-detail">' + esc(item.detail) + "</div>" +
        '<div class="ecn-meta">' +
        (item.refdes ? "<span>Ref: " + esc(item.refdes) + "</span>" : "") +
        (item.net ? "<span>Net: " + esc(item.net) + "</span>" : "") +
        (item.layer ? "<span>Layer: " + esc(item.layer) + "</span>" : "") +
        (bbTxt ? "<span>" + esc(bbTxt) + "</span>" : "") +
        "</div>";
      card.addEventListener("click", () => focusBbox(item.bbox_mm));
      wrap.appendChild(card);
    });
  }

  document.querySelectorAll("#ecn-chips .chip").forEach(c => {
    c.addEventListener("click", () => {
      state.ecnSeverity = c.dataset.sev;
      syncEcnChips();
      renderEcnList();
    });
  });
  document.getElementById("ecn-search").addEventListener("input", (ev) => {
    state.ecnQuery = ev.target.value;
    renderEcnList();
  });

  function renderBomTable() {
    const tbody = document.getElementById("bom-tbody");
    const rows = [];
    const bd = DATA.bom_diff || {};
    (bd.added || []).forEach(c => rows.push({
      ref: c.refdes, kind: "added",
      desc: (c.value || "-") + " / " + (c.footprint || "-") +
        (c.lcsc_part ? " / " + c.lcsc_part : ""),
      move: c.layer || "-", bbox: c.bbox_mm,
    }));
    (bd.removed || []).forEach(c => rows.push({
      ref: c.refdes, kind: "removed",
      desc: (c.value || "-") + " / " + (c.footprint || "-") +
        (c.lcsc_part ? " / " + c.lcsc_part : ""),
      move: c.layer || "-", bbox: c.bbox_mm,
    }));
    (bd.modified || []).forEach(m => {
      const f = Object.entries(m.fields || {})
        .map(([k, v]) => k + ": " + v.base + " -> " + v.head).join("; ");
      rows.push({ ref: m.refdes, kind: "modified", desc: f, move: "-", bbox: m.bbox_mm });
    });
    (DATA.placement_diff || []).forEach(mv => rows.push({
      ref: mv.refdes, kind: "moved",
      desc: mv.side_flipped
        ? ("Side flip: " + mv.base_layer + " -> " + mv.head_layer)
        : "Placement shift",
      move: "dX=" + mv.dx_mm + " dY=" + mv.dy_mm + " dR=" + mv.drot_deg,
      bbox: mv.bbox_mm,
    }));

    const q = state.bomQuery.toLowerCase();
    const filtered = rows.filter(r => {
      if (state.bomFilter !== "all" && r.kind !== state.bomFilter) return false;
      if (!q) return true;
      return (r.ref + " " + r.desc + " " + r.move).toLowerCase().includes(q);
    });
    if (!filtered.length) {
      tbody.innerHTML =
        '<tr><td colspan="4" class="empty-note">No BOM or placement changes.</td></tr>';
      return;
    }
    tbody.innerHTML = "";
    filtered.forEach(r => {
      const tr = document.createElement("tr");
      tr.className = "clickable";
      tr.innerHTML =
        "<td><strong>" + esc(r.ref) + "</strong></td>" +
        '<td><span class="st-badge st-' + r.kind + '">' + r.kind + "</span></td>" +
        "<td>" + esc(r.desc) + "</td>" +
        '<td style="font-family:var(--mono);font-size:10.5px">' + esc(r.move) + "</td>";
      tr.addEventListener("click", () => focusBbox(r.bbox));
      tbody.appendChild(tr);
    });
  }

  document.querySelectorAll("#bom-chips .chip").forEach(c => {
    c.addEventListener("click", () => {
      state.bomFilter = c.dataset.kind;
      document.querySelectorAll("#bom-chips .chip").forEach(x => {
        x.classList.toggle("active", x.dataset.kind === state.bomFilter);
      });
      renderBomTable();
    });
  });
  document.getElementById("bom-search").addEventListener("input", (ev) => {
    state.bomQuery = ev.target.value;
    renderBomTable();
  });

  function renderNetlistTab() {
    const nd = DATA.netlist_diff || {};
    const addBox = document.getElementById("net-added-pills");
    const remBox = document.getElementById("net-removed-pills");
    addBox.innerHTML = (nd.added_nets || []).length
      ? nd.added_nets.map(n => '<span class="st-badge st-added">+' + esc(n) + "</span>").join("")
      : '<span style="color:var(--text-muted);font-size:11px">None</span>';
    remBox.innerHTML = (nd.removed_nets || []).length
      ? nd.removed_nets.map(n =>
          '<span class="st-badge st-removed">-' + esc(n) + "</span>"
        ).join("")
      : '<span style="color:var(--text-muted);font-size:11px">None</span>';

    const tbody = document.getElementById("net-tbody");
    const pins = nd.pin_reassignments || [];
    if (!pins.length) {
      tbody.innerHTML = '<tr><td colspan="3" class="empty-note">No pin reassignments.</td></tr>';
      return;
    }
    tbody.innerHTML = "";
    pins.forEach(p => {
      const tr = document.createElement("tr");
      tr.innerHTML =
        '<td style="font-family:var(--mono)">' + esc(p.pin_ref) + "</td>" +
        '<td style="font-family:var(--mono);font-size:11px">' +
        esc(p.base_net || "NC") + " -&gt; " + esc(p.head_net || "NC") + "</td>" +
        '<td><span class="sev-tag ' + esc(p.risk) + '">' + esc(p.risk) + "</span></td>";
      tbody.appendChild(tr);
    });
  }

  function renderPhysicsTab() {
    const wrap = document.getElementById("physics-cards");
    const items = DATA.physics_attribution || [];
    if (!items.length) {
      wrap.innerHTML =
        '<div class="empty-note">No physics diff attached to this revision comparison.</div>';
      return;
    }
    wrap.innerHTML = "";
    items.forEach(a => {
      const card = document.createElement("div");
      card.className = "phys-card";
      const unit = a.unit && a.unit !== "count" ? (" " + a.unit) : "";
      const deltaSign = (typeof a.delta === "number" && a.delta > 0) ? "+" : "";
      const causesHtml = (a.suspected_causes || []).map(c =>
        '<button class="cause-chip" data-ecn="' + esc(c.ecn_id) + '">' +
        esc(c.ecn_id) + ": " + esc(c.title) + "</button>"
      ).join("");
      card.innerHTML =
        '<div class="phys-head">' +
        '<span class="phys-target">' + esc(a.target) + " · " + esc(a.metric) + "</span>" +
        '<span class="st-badge st-' + esc(a.status) + '">' + esc(a.status) + "</span>" +
        "</div>" +
        '<div class="phys-vals">' +
        esc(a.base_value) + " -&gt; " + esc(a.head_value) + esc(unit) +
        " (" + deltaSign + esc(a.delta) + esc(unit) + ")</div>" +
        (causesHtml ? '<div class="cause-list">' + causesHtml + "</div>" : "");
      card.addEventListener("click", () => focusBbox(a.bbox_mm));
      card.querySelectorAll(".cause-chip").forEach((btn, idx) => {
        btn.addEventListener("click", (ev) => {
          ev.stopPropagation();
          const c = (a.suspected_causes || [])[idx];
          focusBbox((c && c.bbox_mm) || a.bbox_mm);
        });
      });
      wrap.appendChild(card);
    });
  }

  function triggerDownload(filename, content, mime) {
    const blob = new Blob([content], { type: mime });
    const url = URL.createObjectURL(blob);
    const a = document.createElement("a");
    a.href = url;
    a.download = filename;
    document.body.appendChild(a);
    a.click();
    document.body.removeChild(a);
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  }

  document.getElementById("btn-export-csv").addEventListener("click", () => {
    triggerDownload("eprjphys-ecn-diff.csv", DATA.ecn_csv || "", "text/csv;charset=utf-8");
  });
  document.getElementById("btn-export-json").addEventListener("click", () => {
    triggerDownload(
      "eprjphys-semantic-diff.json",
      JSON.stringify(DATA, null, 2),
      "application/json;charset=utf-8"
    );
  });

  buildLayerSidebar();
  renderEcnList();
  renderBomTable();
  renderNetlistTab();
  renderPhysicsTab();
  fitBbox(BOARD_BBOX, false);
  requestAnimationFrame(drawFrame);
})();
"""

_HTML_TEMPLATE = """<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1.0">
<title>{title}</title>
<style>{css}</style>
</head>
<body>
<div class="app-shell">
  <header class="topbar">
    <div class="brand-group">
      <svg class="brand-icon" viewBox="0 0 28 28" aria-hidden="true">
        <rect x="2" y="2" width="24" height="24" rx="6"
          fill="#0f172a" stroke="#38bdf8" stroke-width="1.8"/>
        <path d="M7 19 L12 14 L16 14 L21 9" fill="none"
          stroke="#22c55e" stroke-width="2" stroke-linecap="round"/>
        <circle cx="7" cy="19" r="2.2" fill="#38bdf8"/>
        <circle cx="21" cy="9" r="2.2" fill="#22c55e"/>
        <circle cx="20" cy="19" r="2" fill="#f59e0b"/>
      </svg>
      <span class="brand-title">{title}</span>
      <div class="rev-pair">
        <span class="rev-pill">{base_rev}</span>
        <span class="rev-arrow">-&gt;</span>
        <span class="rev-pill">{head_rev}</span>
      </div>
    </div>
    <div class="header-pills">
      <button class="risk-pill pill-crit" data-sev="critical">
        Critical <strong>{c_crit}</strong>
      </button>
      <button class="risk-pill pill-high" data-sev="high">High <strong>{c_high}</strong></button>
      <button class="risk-pill pill-med" data-sev="medium">Med <strong>{c_med}</strong></button>
      <button class="risk-pill pill-low" data-sev="low">Low <strong>{c_low}</strong></button>
      <button id="hdr-phys-badge" class="badge-phys {phys_badge_cls}">{phys_badge_txt}</button>
    </div>
    <div class="header-actions">
      <button id="btn-export-csv" class="btn">Export ECN CSV</button>
      <button id="btn-export-json" class="btn">Export JSON</button>
    </div>
  </header>

  <main class="workspace">
    <aside class="sidebar">
      <div class="side-section">
        <div class="side-hdr">
          <span>Layers</span>
          <span class="mini-links">
            <button id="layers-all" class="mini-link">All</button>
            <button id="layers-none" class="mini-link">None</button>
          </span>
        </div>
        <div id="layer-list" class="chk-list"></div>
      </div>

      <div class="side-section">
        <div class="side-hdr"><span>Objects</span></div>
        <div id="kind-list" class="chk-list">
          <label class="chk-row"><span class="chk-left">
            <input type="checkbox" checked data-kind="traces">
            <span class="chk-name">Traces</span>
          </span></label>
          <label class="chk-row"><span class="chk-left">
            <input type="checkbox" checked data-kind="vias">
            <span class="chk-name">Vias</span>
          </span></label>
          <label class="chk-row"><span class="chk-left">
            <input type="checkbox" checked data-kind="pads">
            <span class="chk-name">Pads</span>
          </span></label>
          <label class="chk-row"><span class="chk-left">
            <input type="checkbox" checked data-kind="pours">
            <span class="chk-name">Copper Pours</span>
          </span></label>
          <label class="chk-row"><span class="chk-left">
            <input type="checkbox" checked data-kind="components">
            <span class="chk-name">Components</span>
          </span></label>
          <label class="chk-row"><span class="chk-left">
            <input type="checkbox" checked data-kind="outline">
            <span class="chk-name">Board Outline</span>
          </span></label>
          <label class="chk-row"><span class="chk-left">
            <input type="checkbox" checked data-kind="keepouts">
            <span class="chk-name">Keepouts</span>
          </span></label>
        </div>
      </div>

      <div class="side-section">
        <div class="side-hdr"><span>Legend</span></div>
        <div class="legend-box">
          <span class="legend-item">
            <span class="dot" style="background:#22c55e"></span>Added
          </span>
          <span class="legend-item">
            <span class="dot" style="background:#ef4444"></span>Removed
          </span>
          <span class="legend-item">
            <span class="dot" style="background:#f59e0b"></span>Modified
          </span>
          <span class="legend-item">
            <span class="dot" style="background:#64748b"></span>Unchanged
          </span>
        </div>
      </div>
    </aside>

    <section class="viewport-col">
      <div class="vp-toolbar">
        <div class="mode-group" role="tablist" aria-label="Inspection Mode">
          <button class="mode-btn active" data-mode="overlay">Overlay</button>
          <button class="mode-btn" data-mode="swipe">Swipe</button>
          <button class="mode-btn" data-mode="blink">Blink</button>
          <button class="mode-btn" data-mode="side-by-side">Side-by-Side</button>
        </div>
        <div id="blink-bar" class="blink-bar">
          <button id="blink-toggle" class="btn">Pause</button>
          <input id="blink-speed" type="range" min="0.5" max="4.0" step="0.5" value="1.5">
          <span id="blink-hz-val">1.5 Hz</span>
          <span id="blink-side" class="blink-side">HEAD</span>
        </div>
        <div class="vp-controls">
          <button id="btn-fit" class="btn">Fit View</button>
          <button id="btn-grid" class="btn active">Grid</button>
          <button id="btn-diff-only" class="btn">Diff Only</button>
          <button id="btn-labels" class="btn active">Labels</button>
        </div>
      </div>

      <div id="canvas-stage" class="canvas-stage">
        <canvas id="cv-main" class="canvas-single"></canvas>
        <div id="canvas-dual" class="canvas-dual">
          <div class="dual-pane">
            <span class="pane-tag">BASE · {base_rev}</span>
            <canvas id="cv-base"></canvas>
          </div>
          <div class="dual-pane">
            <span class="pane-tag">HEAD · {head_rev}</span>
            <canvas id="cv-head"></canvas>
          </div>
        </div>
        <div id="swipe-tags" class="swipe-tags">
          <span class="pane-tag">BASE (LEFT)</span>
          <span class="pane-tag">HEAD (RIGHT)</span>
        </div>
        <div id="swipe-handle" class="swipe-handle" title="Drag to swipe Base vs Head">
          <div class="swipe-knob">&lt;&gt;</div>
        </div>
        <div id="hover-hud" class="hover-hud"></div>
      </div>

      <div class="vp-statusbar">
        <span id="status-coord">X: 0.000 mm  Y: 0.000 mm</span>
        <span id="status-mode">Mode: OVERLAY</span>
        <span id="status-zoom">Zoom: 100%</span>
      </div>
    </section>

    <aside class="drawer">
      <div class="drawer-tabs">
        <button class="tab-btn active" data-tab="ecn">ECN Risks</button>
        <button class="tab-btn" data-tab="bom">BOM &amp; Place</button>
        <button class="tab-btn" data-tab="netlist">Netlist</button>
        <button class="tab-btn" data-tab="physics">Physics &amp; QoR</button>
      </div>
      <div class="drawer-body">
        <div id="tab-ecn" class="tab-pane active">
          <div class="filter-row">
            <input id="ecn-search" class="search-box" type="search"
              placeholder="Filter ECN by refdes, net, title...">
            <div id="ecn-chips" class="chip-row">
              <button class="chip active" data-sev="all">All</button>
              <button class="chip" data-sev="critical">Critical</button>
              <button class="chip" data-sev="high">High</button>
              <button class="chip" data-sev="medium">Medium</button>
              <button class="chip" data-sev="low">Low</button>
            </div>
          </div>
          <div id="ecn-list"></div>
        </div>

        <div id="tab-bom" class="tab-pane">
          <div class="filter-row">
            <input id="bom-search" class="search-box" type="search"
              placeholder="Filter BOM / placement...">
            <div id="bom-chips" class="chip-row">
              <button class="chip active" data-kind="all">All</button>
              <button class="chip" data-kind="added">Added</button>
              <button class="chip" data-kind="removed">Removed</button>
              <button class="chip" data-kind="modified">Modified</button>
              <button class="chip" data-kind="moved">Moved</button>
            </div>
          </div>
          <table class="data-table">
            <thead><tr><th>RefDes</th><th>Change</th><th>Detail</th><th>Delta</th></tr></thead>
            <tbody id="bom-tbody"></tbody>
          </table>
        </div>

        <div id="tab-netlist" class="tab-pane">
          <div class="section-sub">Added Nets</div>
          <div id="net-added-pills" class="net-pill-wrap"></div>
          <div class="section-sub">Removed Nets</div>
          <div id="net-removed-pills" class="net-pill-wrap"></div>
          <div class="section-sub">Pin Reassignments</div>
          <table class="data-table">
            <thead><tr><th>Pin</th><th>Base -&gt; Head</th><th>Risk</th></tr></thead>
            <tbody id="net-tbody"></tbody>
          </table>
        </div>

        <div id="tab-physics" class="tab-pane">
          <div class="section-sub">Physics-Attributed Deltas</div>
          <div id="physics-cards"></div>
          <div class="section-sub">Historical QoR Trends</div>
          <div id="qor-sparklines">{sparklines_html}</div>
        </div>
      </div>
    </aside>
  </main>
</div>

<script id="eprjphys-diff-data" type="application/json">{embedded_json}</script>
<script>{js}</script>
</body>
</html>
"""
