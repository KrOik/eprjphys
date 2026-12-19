"""Interactive offline single-file HTML heatmap & Before/After patch comparison report.

Guarantees:
- 100% offline: ZERO external CDN URLs, fonts, stylesheets, or scripts.
- Exact IR Y-up (`origin='lower'`) coordinate mapping: row `r = 0` is `y_min_mm`
  (bottom of board) and row `r = ny - 1` is `y_max_mm` (top of board), preventing
  double Y-flip between solver grids, vector overlays, and hover readouts.
"""

from __future__ import annotations

import html
import importlib.metadata
import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np

from eprjphys.core.payload import (
    PREC_GRID,
    PREC_MM,
    PREC_TEMP_C,
    crossing_sort_key,
    dumps_canonical,
    hotspot_sort_key,
    quantize_float,
    quantize_grid,
    via_sort_key,
)
from eprjphys.core.telemetry import get_install_fingerprint
from eprjphys.core.watermark import (
    WatermarkPayload,
    build_payload,
    embed_html_watermark,
    encode_zero_width_token,
    strip_text_watermark,
)
from eprjphys.patching.generator import DowngradedRecommendation

_DEFAULT_BUILD_STAMP: str = "0.1.0"
_INLINE_WM_SCRIPT_RE = re.compile(
    r'\n?<script\s+data-ep-wm="1">(.*?)</script>\n?',
    re.IGNORECASE | re.DOTALL,
)
_WM_SPEC_PREFIX: str = "(function(){var S="
_WM_SPEC_SEP: str = ";window.__epWatermarkSpec=S;"
_WM_SPEC_MARKER: str = "<!-- __EP_WM_SPEC__ -->"
_WM_BOOTSTRAP_MARKER: str = "/* __EP_WM_BOOTSTRAP__ */"


def _resolve_build_stamp() -> str:
    try:
        ver = importlib.metadata.version("eprjphys").strip()
        if ver:
            return ver
    except Exception:
        pass
    return _DEFAULT_BUILD_STAMP


def _build_html_watermark_payload() -> WatermarkPayload:
    try:
        install_fp = get_install_fingerprint()
    except Exception:
        install_fp = "00000000"
    return build_payload(
        surface="html_report",
        carrier="screen_tile",
        install_fp=install_fp,
        build_stamp=_resolve_build_stamp(),
    )

DEFAULT_MODELING_DISCLAIMER: str = (
    "Modeling Scope & Boundary Disclaimer: EprjPhys provides deterministic 2.5D DC IR-Drop, "
    "steady-state anisotropic board electro-thermal screening, and geometric high-speed "
    "return-path split pre-checks. Results represent pre-layout / pre-sign-off screening "
    "trends (assuming uniform ambient convection/radiation and simplified barrel models) "
    "and do NOT replace 3D full-wave EM, transient SI/PI, or CFD sign-off simulation."
)


@dataclass(slots=True)
class LayerFieldMap:
    """Per-layer 2D scalar fields indexed `[row, col]` with `origin='lower'` (Y-up)."""

    layer: str
    x_min_mm: float
    x_max_mm: float
    y_min_mm: float
    y_max_mm: float
    ir_drop_mv: np.ndarray | Sequence[Sequence[float | None]] | None = None
    current_density_a_per_mm2: np.ndarray | Sequence[Sequence[float | None]] | None = None
    temp_rise_c: np.ndarray | Sequence[Sequence[float | None]] | None = None
    return_distance_mm: np.ndarray | None = None
    pour_stitch_distance_mm: np.ndarray | None = None
    unstitchable_mask: np.ndarray | None = None


@dataclass(frozen=True, slots=True)
class HotspotEntry:
    rank: int
    category: str  # "IR-Drop" | "Current Density" | "Thermal" | "Return-Path"
    net: str
    layer: str
    x_mm: float
    y_mm: float
    value: float
    unit: str
    note: str = ""


@dataclass(frozen=True, slots=True)
class ViaTableRow:
    net: str
    x_mm: float
    y_mm: float
    start_layer: str
    end_layer: str
    current_a: float
    utilization_ratio: float
    temp_rise_c: float | None = None
    status: str = "ok"  # "ok" | "warning" | "overloaded"
    recommendation: str = ""


@dataclass(frozen=True, slots=True)
class ReturnPathOverlay:
    net: str
    layer: str
    ref_layer: str
    kind: str
    start_mm: tuple[float, float]
    end_mm: tuple[float, float]
    length_mm: float
    suggested_stitching_via_mm: tuple[float, float] | None
    severity_score: float = 0.0
    note: str = ""


@dataclass(frozen=True, slots=True)
class PatchStatusEntry:
    patch_id: str
    kind: str
    net: str
    layer: str
    status: str  # "applied" | "rolled_back" | "validation_failed" | "dry_run" | "cli_error"
    new_drc_errors: int = 0
    summary: str = ""


@dataclass(frozen=True, slots=True)
class PatchViaOverlay:
    """Candidate or applied via marker overlaid on the offline HTML report canvas."""

    patch_id: str
    net: str
    x_mm: float
    y_mm: float
    drill_mm: float = 0.3
    pad_mm: float = 0.6
    status: str = "applied"  # "applied" | "candidate" | "rolled_back"
    kind: str = "add_current_via"
    note: str = ""


@dataclass(frozen=True, slots=True)
class ImpedanceTableRow:
    """Single-ended controlled-impedance pre-check row (Z0 vs target, length & delay)."""

    net: str
    layer: str
    topology: str  # e.g. "microstrip" | "stripline" | "cpwg"
    width_mm: float
    z0_ohm: float
    target_z0_ohm: float
    deviation_pct: float
    length_mm: float
    delay_ps: float
    passed: bool
    max_step_ohm: float = 0.0
    note: str = ""


@dataclass(frozen=True, slots=True)
class DiffPairTableRow:
    """Differential-pair Zdiff vs target and intra-pair length / delay skew row."""

    pair_name: str
    pos_net: str
    neg_net: str
    layer: str
    width_mm: float
    gap_mm: float
    z_diff_ohm: float
    target_z_diff_ohm: float
    deviation_pct: float
    length_skew_mm: float
    delay_skew_ps: float
    max_skew_ps: float = 15.0
    passed: bool = True
    note: str = ""


@dataclass(frozen=True, slots=True)
class DeviceJunctionTableRow:
    """Per-device 2-Resistor (2R) junction thermal assessment row."""

    refdes: str
    layer: str
    power_w: float
    board_temp_c: float
    junction_temp_c: float
    tj_max_c: float | None = None
    margin_c: float | None = None
    over_temp: bool = False
    heat_to_board_w: float = 0.0
    heat_to_top_w: float = 0.0
    heat_to_board_ratio: float = 1.0
    model_kind: str = "2r"  # "2r" | "surface"


@dataclass(slots=True)
class BeforeAfterComparison:
    before_max_ir_drop_mv: float
    after_max_ir_drop_mv: float
    before_peak_temp_c: float | None = None
    after_peak_temp_c: float | None = None
    before_peak_j_a_per_mm2: float | None = None
    after_peak_j_a_per_mm2: float | None = None
    before_return_crossings: int = 0
    after_return_crossings: int = 0
    patch_entries: list[PatchStatusEntry] = field(default_factory=list)
    downgrade_advice: list[DowngradedRecommendation] = field(default_factory=list)
    before_overloaded_vias: int | None = None
    after_overloaded_vias: int | None = None
    before_loop_drop_mv: float | None = None
    after_loop_drop_mv: float | None = None
    net: str = ""
    comparison_mode: str = "post_patch"  # "post_patch" | "what_if"


@dataclass(slots=True)
class HtmlReportData:
    board_name: str
    layers: list[LayerFieldMap] = field(default_factory=list)
    hotspots: list[HotspotEntry] = field(default_factory=list)
    overloaded_vias: list[ViaTableRow] = field(default_factory=list)
    return_path_overlays: list[ReturnPathOverlay] = field(default_factory=list)
    comparison: BeforeAfterComparison | None = None
    ambient_temp_c: float = 25.0
    modeling_disclaimer: str = DEFAULT_MODELING_DISCLAIMER
    patch_vias: list[PatchViaOverlay] = field(default_factory=list)
    impedance_rows: list[ImpedanceTableRow] = field(default_factory=list)
    diff_pair_rows: list[DiffPairTableRow] = field(default_factory=list)
    device_junctions: list[DeviceJunctionTableRow] = field(default_factory=list)
    parse_warnings: list[str] = field(default_factory=list)
    adaptive_dc: dict[str, Any] = field(default_factory=dict)


def _sanitize_grid(
    grid: np.ndarray | Sequence[Sequence[float | None]] | None,
) -> list[list[float | None]] | None:
    """Convert a 2D array into JSON-safe quantized nested lists (`NaN`/`Inf` -> `None`)."""
    result = quantize_grid(grid, decimals=PREC_GRID, flatten=False)
    return result  # type: ignore[return-value]


def _q0(val: float, decimals: int) -> float:
    q = quantize_float(val, decimals)
    return 0.0 if q is None else q


def _sorted_hotspots(hotspots: Sequence[HotspotEntry]) -> list[HotspotEntry]:
    return sorted(
        hotspots,
        key=lambda h: (h.category, h.rank, hotspot_sort_key(h)),
    )


def _sorted_vias(vias: Sequence[ViaTableRow]) -> list[ViaTableRow]:
    return sorted(vias, key=via_sort_key)


def _sorted_crossings(crossings: Sequence[ReturnPathOverlay]) -> list[ReturnPathOverlay]:
    return sorted(crossings, key=crossing_sort_key)


def _build_embedded_payload(data: HtmlReportData) -> dict[str, Any]:
    layer_payloads: list[dict[str, Any]] = []
    for lm in data.layers:
        fields: dict[str, Any] = {}
        ir_g = _sanitize_grid(lm.ir_drop_mv)
        if ir_g is not None:
            fields["ir_drop_mv"] = ir_g
        j_g = _sanitize_grid(lm.current_density_a_per_mm2)
        if j_g is not None:
            fields["current_density_a_per_mm2"] = j_g
        t_g = _sanitize_grid(lm.temp_rise_c)
        if t_g is not None:
            fields["temp_rise_c"] = t_g
        for key in ("return_distance_mm","pour_stitch_distance_mm","unstitchable_mask"):
            if getattr(lm,key) is not None:
                fields[key] = _sanitize_grid(getattr(lm,key))
        layer_payloads.append(
            {
                "layer": lm.layer,
                "x_min_mm": _q0(lm.x_min_mm, PREC_MM),
                "x_max_mm": _q0(lm.x_max_mm, PREC_MM),
                "y_min_mm": _q0(lm.y_min_mm, PREC_MM),
                "y_max_mm": _q0(lm.y_max_mm, PREC_MM),
                "fields": fields,
            }
        )

    crossings_payload: list[dict[str, Any]] = []
    for c in _sorted_crossings(data.return_path_overlays):
        item: dict[str, Any] = {
            "net": c.net,
            "layer": c.layer,
            "ref_layer": c.ref_layer,
            "kind": c.kind,
            "start_mm": [_q0(c.start_mm[0], PREC_MM), _q0(c.start_mm[1], PREC_MM)],
            "end_mm": [_q0(c.end_mm[0], PREC_MM), _q0(c.end_mm[1], PREC_MM)],
            "length_mm": _q0(c.length_mm, PREC_MM),
            "stitch_mm": (
                [_q0(value, PREC_MM) for value in c.suggested_stitching_via_mm]
                if c.suggested_stitching_via_mm is not None else None
            ),
            "severity": _q0(c.severity_score, 3),
        }
        if c.note:
            item["note"] = c.note
        crossings_payload.append(item)

    hotspots_payload: list[dict[str, Any]] = []
    for h in _sorted_hotspots(data.hotspots):
        h_item: dict[str, Any] = {
            "rank": h.rank,
            "category": h.category,
            "net": h.net,
            "layer": h.layer,
            "x_mm": _q0(h.x_mm, PREC_MM),
            "y_mm": _q0(h.y_mm, PREC_MM),
            "value": _q0(h.value, 3),
            "unit": h.unit,
        }
        if h.note:
            h_item["note"] = h.note
        hotspots_payload.append(h_item)

    payload: dict[str, Any] = {
        "board_name": data.board_name,
        "ambient_temp_c": _q0(data.ambient_temp_c, PREC_TEMP_C),
        "origin": "lower",
        "layers": layer_payloads,
        "crossings": crossings_payload,
        "hotspots": hotspots_payload,
    }
    if data.adaptive_dc:
        payload["adaptive_dc"] = data.adaptive_dc
    if data.patch_vias:
        sorted_pv = sorted(
            data.patch_vias,
            key=lambda p: (
                p.patch_id,
                p.net,
                _q0(p.x_mm, PREC_MM),
                _q0(p.y_mm, PREC_MM),
            ),
        )
        payload["patch_vias"] = [
            {
                "patch_id": pv.patch_id,
                "net": pv.net,
                "x_mm": _q0(pv.x_mm, PREC_MM),
                "y_mm": _q0(pv.y_mm, PREC_MM),
                "drill_mm": _q0(pv.drill_mm, PREC_MM),
                "pad_mm": _q0(pv.pad_mm, PREC_MM),
                "status": pv.status,
                "kind": pv.kind,
                **({"note": pv.note} if pv.note else {}),
            }
            for pv in sorted_pv
        ]
    return payload


def _render_int_delta_badge(before: int | None, after: int | None, unit: str) -> str:
    if before is None or after is None:
        return '<span class="badge muted">N/A</span>'
    delta = after - before
    cls = "good" if delta < 0 else ("bad" if delta > 0 else "muted")
    sign = "+" if delta > 0 else ""
    return f'<span class="badge {cls}">{sign}{delta} {html.escape(unit)}</span>'


def _render_delta_badge(before: float | None, after: float | None, unit: str) -> str:
    if before is None or after is None:
        return '<span class="badge muted">N/A</span>'
    delta = after - before
    pct = (delta / before * 100.0) if abs(before) > 1.0e-9 else 0.0
    cls = "good" if delta < -1.0e-6 else ("bad" if delta > 1.0e-6 else "muted")
    sign = "+" if delta > 0 else ""
    return (
        f'<span class="badge {cls}">'
        f"{sign}{delta:.2f} {html.escape(unit)} ({sign}{pct:.1f}%)</span>"
    )


def _render_comparison_section(comp: BeforeAfterComparison | None) -> str:
    if comp is None:
        return (
            '<section class="panel" id="before-after-panel">'
            "<h2>Before vs After Patch Comparison</h2>"
            '<p class="muted">No patch comparison run attached to this report.</p>'
            "</section>"
        )

    before_t = (
        f"{comp.before_peak_temp_c:.2f} &deg;C" if comp.before_peak_temp_c is not None else "N/A"
    )
    after_t = (
        f"{comp.after_peak_temp_c:.2f} &deg;C" if comp.after_peak_temp_c is not None else "N/A"
    )
    before_j = (
        f"{comp.before_peak_j_a_per_mm2:.2f} A/mm&sup2;"
        if comp.before_peak_j_a_per_mm2 is not None
        else "N/A"
    )
    after_j = (
        f"{comp.after_peak_j_a_per_mm2:.2f} A/mm&sup2;"
        if comp.after_peak_j_a_per_mm2 is not None
        else "N/A"
    )

    ir_badge = _render_delta_badge(comp.before_max_ir_drop_mv, comp.after_max_ir_drop_mv, "mV")
    temp_badge = _render_delta_badge(comp.before_peak_temp_c, comp.after_peak_temp_c, "C")
    j_badge = _render_delta_badge(
        comp.before_peak_j_a_per_mm2, comp.after_peak_j_a_per_mm2, "A/mm2"
    )
    rp_badge = _render_int_delta_badge(
        comp.before_return_crossings, comp.after_return_crossings, "crossings"
    )

    extra_cards: list[str] = []
    if comp.before_overloaded_vias is not None and comp.after_overloaded_vias is not None:
        via_badge = _render_int_delta_badge(
            comp.before_overloaded_vias, comp.after_overloaded_vias, "vias"
        )
        extra_cards.append(
            '<div class="kpi-card">'
            '<div class="kpi-label">Overloaded Vias</div>'
            f'<div class="kpi-val">{comp.before_overloaded_vias} &rarr; '
            f"{comp.after_overloaded_vias}</div>"
            f"<div>{via_badge}</div>"
            "</div>"
        )
    if comp.before_loop_drop_mv is not None and comp.after_loop_drop_mv is not None:
        loop_badge = _render_delta_badge(
            comp.before_loop_drop_mv, comp.after_loop_drop_mv, "mV"
        )
        extra_cards.append(
            '<div class="kpi-card">'
            '<div class="kpi-label">Loop IR-Drop (PWR+GND)</div>'
            f'<div class="kpi-val">{comp.before_loop_drop_mv:.2f} &rarr; '
            f"{comp.after_loop_drop_mv:.2f} mV</div>"
            f"<div>{loop_badge}</div>"
            "</div>"
        )

    ir_ratio_pct = 100.0
    if comp.before_max_ir_drop_mv > 1.0e-9:
        ir_ratio_pct = max(
            0.0,
            min(100.0, (comp.after_max_ir_drop_mv / comp.before_max_ir_drop_mv) * 100.0),
        )
    ir_bar_cls = (
        "good"
        if comp.after_max_ir_drop_mv < comp.before_max_ir_drop_mv - 1.0e-6
        else ("bad" if comp.after_max_ir_drop_mv > comp.before_max_ir_drop_mv + 1.0e-6 else "muted")
    )

    header_badges: list[str] = []
    if comp.net:
        header_badges.append(f'<span class="badge muted">Net: {html.escape(comp.net)}</span>')
    if comp.comparison_mode == "what_if":
        header_badges.append('<span class="badge warn">What-If Virtual Pre-Check</span>')
    elif comp.comparison_mode:
        header_badges.append('<span class="badge good">Post-Patch Verified Re-Check</span>')
    header_meta = (
        f' <span class="comp-meta">{" ".join(header_badges)}</span>' if header_badges else ""
    )

    applied_n = sum(1 for p in comp.patch_entries if p.status == "applied")
    rolled_n = sum(1 for p in comp.patch_entries if p.status == "rolled_back")
    downgraded_n = len(comp.downgrade_advice)

    patch_rows = []
    fail_statuses = {"rolled_back", "validation_failed", "cli_error"}
    sorted_patches = sorted(
        comp.patch_entries,
        key=lambda p: (p.patch_id, p.kind, p.net, p.layer),
    )
    for p in sorted_patches:
        st_cls = "good" if p.status == "applied" else (
            "bad" if p.status in fail_statuses else "muted"
        )
        patch_rows.append(
            "<tr>"
            f"<td><code>{html.escape(p.patch_id)}</code></td>"
            f"<td>{html.escape(p.kind)}</td>"
            f"<td>{html.escape(p.net)}</td>"
            f"<td>{html.escape(p.layer)}</td>"
            f'<td><span class="badge {st_cls}">{html.escape(p.status)}</span></td>'
            f"<td>{p.new_drc_errors}</td>"
            f"<td>{html.escape(p.summary)}</td>"
            "</tr>"
        )
    patch_tbody = (
        "".join(patch_rows)
        or '<tr><td colspan="7" class="muted">No patches executed.</td></tr>'
    )

    advice_items = []
    sorted_advice = sorted(
        comp.downgrade_advice,
        key=lambda a: (
            a.kind.value,
            a.net,
            a.layer,
            _q0(a.x_mm, PREC_MM),
            _q0(a.y_mm, PREC_MM),
            a.candidate_id,
        ),
    )
    for adv in sorted_advice:
        hdr = (
            f"[{html.escape(adv.kind.value)}] {html.escape(adv.net)} "
            f"({html.escape(adv.layer)})"
        )
        advice_items.append(
            "<li>"
            f"<strong>{hdr}</strong> "
            f"@ ({adv.x_mm:.2f}, {adv.y_mm:.2f}) mm &mdash; "
            f"<code>{html.escape(adv.blocking_reason)}</code>: {html.escape(adv.advice)}"
            "</li>"
        )
    advice_html = (
        f'<ul class="advice-list">{"".join(advice_items)}</ul>'
        if advice_items
        else '<p class="muted">No candidates required downgrade to text advice.</p>'
    )

    return f"""<section class="panel" id="before-after-panel">
  <h2>Before vs After Patch Comparison{header_meta}</h2>
  <div class="kpi-grid">
    <div class="kpi-card">
      <div class="kpi-label">Max IR-Drop</div>
      <div class="kpi-val">
        {comp.before_max_ir_drop_mv:.2f} &rarr; {comp.after_max_ir_drop_mv:.2f} mV
      </div>
      <div>{ir_badge}</div>
      <div class="delta-bar" title="After / Before IR-Drop ratio">
        <div class="delta-fill {ir_bar_cls}" style="width:{ir_ratio_pct:.1f}%"></div>
      </div>
    </div>
    <div class="kpi-card">
      <div class="kpi-label">Peak Board Temp</div>
      <div class="kpi-val">{before_t} &rarr; {after_t}</div>
      <div>{temp_badge}</div>
    </div>
    <div class="kpi-card">
      <div class="kpi-label">Peak Current Density |J|</div>
      <div class="kpi-val">{before_j} &rarr; {after_j}</div>
      <div>{j_badge}</div>
    </div>
    <div class="kpi-card">
      <div class="kpi-label">Return-Path Splits</div>
      <div class="kpi-val">{comp.before_return_crossings} &rarr; {comp.after_return_crossings}</div>
      <div>{rp_badge}</div>
    </div>
    {"".join(extra_cards)}
    <div class="kpi-card">
      <div class="kpi-label">Patch Gate Tally</div>
      <div class="kpi-val">{applied_n} applied / {rolled_n} rolled back</div>
      <div><span class="badge muted">{downgraded_n} downgraded advice</span></div>
    </div>
  </div>
  <h3>Patch Execution Ledger</h3>
  <div class="table-wrap">
    <table>
      <thead>
        <tr>
          <th>Patch ID</th><th>Kind</th><th>Net</th><th>Layer</th>
          <th>Status</th><th>New DRC Errors</th><th>Summary</th>
        </tr>
      </thead>
      <tbody>{patch_tbody}</tbody>
    </table>
  </div>
  <h3>Downgraded Engineering Advice (Free-Space Blocked Candidates)</h3>
  {advice_html}
</section>"""


def _render_hotspot_table(hotspots: Sequence[HotspotEntry]) -> str:
    rows = []
    for hs in _sorted_hotspots(hotspots):
        rows.append(
            "<tr>"
            f"<td>#{hs.rank}</td>"
            f"<td>{html.escape(hs.category)}</td>"
            f"<td><code>{html.escape(hs.net)}</code></td>"
            f"<td>{html.escape(hs.layer)}</td>"
            f"<td>({hs.x_mm:.2f}, {hs.y_mm:.2f})</td>"
            f"<td><strong>{hs.value:.3f}</strong> {html.escape(hs.unit)}</td>"
            f"<td>{html.escape(hs.note)}</td>"
            "</tr>"
        )
    body = "".join(rows) or '<tr><td colspan="7" class="muted">No hotspots reported.</td></tr>'
    return f"""<section class="panel" id="hotspots-panel">
  <h2>Top-N Electro-Thermal &amp; Return-Path Hotspots</h2>
  <div class="table-wrap">
    <table>
      <thead>
        <tr>
          <th>Rank</th><th>Category</th><th>Net</th><th>Layer</th>
          <th>Coords (mm)</th><th>Peak Metric</th><th>Notes</th>
        </tr>
      </thead>
      <tbody>{body}</tbody>
    </table>
  </div>
</section>"""


def _render_device_junction_table(rows_in: Sequence[DeviceJunctionTableRow]) -> str:
    if not rows_in:
        return ""
    sorted_rows = sorted(
        rows_in,
        key=lambda r: (
            0 if r.over_temp else 1,
            -float(r.junction_temp_c),
            r.refdes,
        ),
    )
    rows: list[str] = []
    over_count = sum(1 for r in sorted_rows if r.over_temp)
    for r in sorted_rows:
        if r.over_temp:
            badge = '<span class="badge bad">OVER-TEMP</span>'
        elif r.margin_c is not None and r.margin_c < 15.0:
            badge = '<span class="badge warn">LOW MARGIN</span>'
        else:
            badge = '<span class="badge good">OK</span>'
        tj_max_str = f"{r.tj_max_c:.1f} &deg;C" if r.tj_max_c is not None else "N/A"
        margin_str = f"{r.margin_c:+.1f} &deg;C" if r.margin_c is not None else "N/A"
        board_pct = max(0.0, min(100.0, float(r.heat_to_board_ratio) * 100.0))
        top_pct = max(0.0, 100.0 - board_pct)
        split_str = (
            f"{board_pct:.0f}% / {top_pct:.0f}% "
            f"({r.heat_to_board_w:.2f}W / {r.heat_to_top_w:.2f}W)"
        )
        rows.append(
            "<tr>"
            f"<td><code>{html.escape(r.refdes)}</code></td>"
            f"<td>{html.escape(r.layer)}</td>"
            f"<td>{r.power_w:.3f} W</td>"
            f"<td>{r.board_temp_c:.1f} &deg;C</td>"
            f"<td><strong>{r.junction_temp_c:.1f} &deg;C</strong></td>"
            f"<td>{tj_max_str}</td>"
            f"<td>{margin_str}</td>"
            f"<td>{split_str}</td>"
            f"<td><code>{html.escape(r.model_kind)}</code></td>"
            f"<td>{badge}</td>"
            "</tr>"
        )
    summary_badge = (
        f'<span class="badge bad">{over_count} over-temp</span>'
        if over_count > 0
        else '<span class="badge good">All within Tj,max</span>'
    )
    return f"""<section class="panel" id="device-junction-panel">
  <h2>Device Junction Temperatures (2-Resistor Thermal Model) {summary_badge}</h2>
  <div class="table-wrap">
    <table>
      <thead>
        <tr>
          <th>RefDes</th><th>Layer</th><th>Power</th><th>Board T</th>
          <th>Junction T<sub>j</sub></th><th>T<sub>j,max</sub></th><th>Margin</th>
          <th>Board / Top Heat Split</th><th>Model</th><th>Status</th>
        </tr>
      </thead>
      <tbody>{"".join(rows)}</tbody>
    </table>
  </div>
</section>"""


def _render_via_table(vias: Sequence[ViaTableRow]) -> str:
    rows = []
    for v in _sorted_vias(vias):
        st_cls = (
            "bad" if v.status == "overloaded" else ("warn" if v.status == "warning" else "good")
        )
        dt_str = f"{v.temp_rise_c:.1f} &deg;C" if v.temp_rise_c is not None else "N/A"
        rows.append(
            "<tr>"
            f"<td><code>{html.escape(v.net)}</code></td>"
            f"<td>({v.x_mm:.2f}, {v.y_mm:.2f})</td>"
            f"<td>{html.escape(v.start_layer)} &rarr; {html.escape(v.end_layer)}</td>"
            f"<td>{v.current_a:.3f} A</td>"
            f"<td>{v.utilization_ratio * 100.0:.1f}%</td>"
            f"<td>{dt_str}</td>"
            f'<td><span class="badge {st_cls}">{html.escape(v.status)}</span></td>'
            f"<td>{html.escape(v.recommendation)}</td>"
            "</tr>"
        )
    body = (
        "".join(rows)
        or '<tr><td colspan="8" class="muted">No overloaded vias reported.</td></tr>'
    )
    return f"""<section class="panel" id="via-table-panel">
  <h2>Overloaded Via Assessment</h2>
  <div class="table-wrap">
    <table>
      <thead>
        <tr>
          <th>Net</th><th>Coords (mm)</th><th>Span</th><th>Current</th>
          <th>Utilization</th><th>Est. &Delta;T</th><th>Status</th><th>Recommendation</th>
        </tr>
      </thead>
      <tbody>{body}</tbody>
    </table>
  </div>
</section>"""


def _fmt_finite(val: float | None, digits: int, signed: bool = False) -> str:
    """Format a float for HTML display; non-finite / missing values render as `N/A`."""
    if val is None:
        return "N/A"
    try:
        f = float(val)
    except (TypeError, ValueError):
        return "N/A"
    if not np.isfinite(f):
        return "N/A"
    q = _q0(f, digits)
    return f"{q:+.{digits}f}" if signed else f"{q:.{digits}f}"


def _sort_attr(val: float | None) -> str:
    """Deterministic numeric sort key attribute for client-side table sorting."""
    if val is None:
        return ""
    try:
        f = float(val)
    except (TypeError, ValueError):
        return ""
    return "" if not np.isfinite(f) else repr(_q0(f, 4))


def _render_adaptive_dc(summary: dict[str, Any]) -> str:
    """Compact diagnostics for the *same* coupled fields shown in the heatmap."""
    items = []
    roi = summary.get("roi_refinement")
    if roi:
        items.append(
            f"Coupled regions: {int(roi['roi_count'])} · "
            f"Interface unknowns: {int(roi['interface_size'])} · "
            f"Current residual: {float(roi['interface_residual_a']):.3g} A · "
            f"Mean load drop: {float(roi['coarse_sink_drop_mv']):.5g} → "
            f"{float(roi['coupled_sink_drop_mv']):.5g} mV"
        )
    calibration = summary.get("contact_calibration")
    if calibration:
        items.append(
            f"Calibrated via contacts: {int(calibration['via_contacts'])} · "
            f"Calibrated terminals: {int(calibration['port_contacts'])} · "
            f"Native fallbacks: {int(calibration['native_fallbacks'])}"
        )
    if not items:
        return ""
    body = "".join(f"<p>{html.escape(item)}</p>" for item in items)
    return f'<section class="panel" id="adaptive-dc"><h2>DC field checks</h2>{body}</section>'


def _render_parse_warnings_banner(warnings: Sequence[str]) -> str:
    items = [str(w) for w in warnings if str(w).strip()]
    if not items:
        return ""
    lis = "".join(f"<li>{html.escape(w)}</li>" for w in items)
    return (
        '<section class="panel parse-warnings" id="parse-warnings-panel">'
        '<details open>'
        "<summary><strong>解析告警 (Parse Warnings)</strong> "
        f'<span class="badge warn">{len(items)}</span> '
        '<span class="muted">Board import produced warnings &mdash; review before trusting '
        "results (e.g. poured-copper unit ambiguity, unfilled KiCad zones).</span>"
        "</summary>"
        f'<ul class="warn-list">{lis}</ul>'
        "</details>"
        "</section>"
    )


def _deviation_badge(deviation_pct: float, passed: bool) -> str:
    cls = "good" if passed else "bad"
    label = "PASS" if passed else "FAIL"
    return (
        f'<span class="badge {cls}">{_fmt_finite(deviation_pct, 1, signed=True)}%</span> '
        f'<span class="badge {cls}">{label}</span>'
    )


def _render_si_section(
    impedance_rows: Sequence[ImpedanceTableRow],
    diff_pair_rows: Sequence[DiffPairTableRow],
) -> str:
    if not impedance_rows and not diff_pair_rows:
        return ""

    se_sorted = sorted(
        impedance_rows,
        key=lambda r: (r.passed, r.net, r.layer, r.topology, _q0(r.width_mm, PREC_MM)),
    )
    dp_sorted = sorted(
        diff_pair_rows,
        key=lambda r: (r.passed, r.pair_name, r.pos_net, r.neg_net, r.layer),
    )
    se_fail = sum(1 for r in impedance_rows if not r.passed)
    dp_fail = sum(1 for r in diff_pair_rows if not r.passed)

    se_rows_html = []
    for r in se_sorted:
        se_rows_html.append(
            f'<tr class="{"row-pass" if r.passed else "row-fail"}">'
            f"<td><code>{html.escape(r.net)}</code></td>"
            f"<td>{html.escape(r.layer)}</td>"
            f"<td>{html.escape(r.topology)}</td>"
            f'<td data-sort-value="{_sort_attr(r.width_mm)}">{_fmt_finite(r.width_mm, 3)}</td>'
            f'<td data-sort-value="{_sort_attr(r.z0_ohm)}">'
            f"<strong>{_fmt_finite(r.z0_ohm, 1)}</strong> / "
            f"{_fmt_finite(r.target_z0_ohm, 1)} &Omega;"
            "</td>"
            f'<td data-sort-value="{_sort_attr(abs(r.deviation_pct))}">'
            f"{_deviation_badge(r.deviation_pct, r.passed)}</td>"
            f'<td data-sort-value="{_sort_attr(r.max_step_ohm)}">'
            f"{_fmt_finite(r.max_step_ohm, 1)} &Omega;</td>"
            f'<td data-sort-value="{_sort_attr(r.length_mm)}">{_fmt_finite(r.length_mm, 2)} mm</td>'
            f'<td data-sort-value="{_sort_attr(r.delay_ps)}">{_fmt_finite(r.delay_ps, 1)} ps</td>'
            f"<td>{html.escape(r.note)}</td>"
            "</tr>"
        )
    se_body = "".join(se_rows_html) or (
        '<tr><td colspan="10" class="muted">No single-ended controlled-impedance nets.</td></tr>'
    )

    dp_rows_html = []
    for r in dp_sorted:
        skew_ok = abs(r.delay_skew_ps) <= abs(r.max_skew_ps) + 1.0e-9
        skew_cls = "good" if skew_ok else "bad"
        dp_rows_html.append(
            f'<tr class="{"row-pass" if r.passed else "row-fail"}">'
            f"<td><strong>{html.escape(r.pair_name)}</strong></td>"
            f"<td><code>{html.escape(r.pos_net)}</code> / "
            f"<code>{html.escape(r.neg_net)}</code></td>"
            f"<td>{html.escape(r.layer)}</td>"
            f'<td data-sort-value="{_sort_attr(r.width_mm)}">'
            f"{_fmt_finite(r.width_mm, 3)} / {_fmt_finite(r.gap_mm, 3)}</td>"
            f'<td data-sort-value="{_sort_attr(r.z_diff_ohm)}">'
            f"<strong>{_fmt_finite(r.z_diff_ohm, 1)}</strong> / "
            f"{_fmt_finite(r.target_z_diff_ohm, 1)} &Omega;</td>"
            f'<td data-sort-value="{_sort_attr(abs(r.deviation_pct))}">'
            f"{_deviation_badge(r.deviation_pct, r.passed)}</td>"
            f'<td data-sort-value="{_sort_attr(abs(r.length_skew_mm))}">'
            f"{_fmt_finite(r.length_skew_mm, 3)} mm</td>"
            f'<td data-sort-value="{_sort_attr(abs(r.delay_skew_ps))}">'
            f'<span class="badge {skew_cls}">{_fmt_finite(r.delay_skew_ps, 1)} ps</span>'
            f' <span class="muted">/ &le;{_fmt_finite(r.max_skew_ps, 1)} ps</span></td>'
            f"<td>{html.escape(r.note)}</td>"
            "</tr>"
        )
    dp_body = "".join(dp_rows_html) or (
        '<tr><td colspan="9" class="muted">No differential pairs detected.</td></tr>'
    )

    se_tally_cls = "bad" if se_fail else "good"
    dp_tally_cls = "bad" if dp_fail else "good"
    se_n = len(impedance_rows)
    dp_n = len(diff_pair_rows)
    return f"""<section class="panel" id="si-impedance-panel">
  <h2>高速阻抗与差分等长预检 (SI Impedance &amp; Diff-Pair Skew)</h2>
  <p class="meta">
    Closed-form 2D cross-section estimates (microstrip / stripline) for pre-layout screening;
    click any column header to sort.
    <span class="badge {se_tally_cls}">Single-ended: {se_n - se_fail}/{se_n} pass</span>
    <span class="badge {dp_tally_cls}">Diff pairs: {dp_n - dp_fail}/{dp_n} pass</span>
  </p>
  <h3>单端阻抗 (Single-Ended Z0)</h3>
  <div class="table-wrap">
    <table class="si-sortable" id="si-impedance-table">
      <thead>
        <tr>
          <th data-sort="text">Net</th><th data-sort="text">Layer</th>
          <th data-sort="text">Topology</th><th data-sort="num">Width (mm)</th>
          <th data-sort="num">Z0 / Target</th><th data-sort="num">Deviation</th>
          <th data-sort="num">Max Step</th><th data-sort="num">Length</th>
          <th data-sort="num">Delay</th><th data-sort="text">Notes</th>
        </tr>
      </thead>
      <tbody>{se_body}</tbody>
    </table>
  </div>
  <h3>差分对 (Differential Pairs Zdiff &amp; Skew)</h3>
  <div class="table-wrap">
    <table class="si-sortable" id="si-diffpair-table">
      <thead>
        <tr>
          <th data-sort="text">Pair</th><th data-sort="text">P / N Nets</th>
          <th data-sort="text">Layer</th><th data-sort="num">W / Gap (mm)</th>
          <th data-sort="num">Zdiff / Target</th><th data-sort="num">Deviation</th>
          <th data-sort="num">Length Skew</th><th data-sort="num">Delay Skew</th>
          <th data-sort="text">Notes</th>
        </tr>
      </thead>
      <tbody>{dp_body}</tbody>
    </table>
  </div>
</section>"""


def render_interactive_html_report(
    data: HtmlReportData,
    out_path: Path | None = None,
) -> str:
    """Render a self-contained offline interactive HTML heatmap report string.

    If `out_path` is provided, writes the UTF-8 HTML document to disk as well.
    """
    payload_json = dumps_canonical(_build_embedded_payload(data)).replace("</", "<\\/")
    wm_payload = _build_html_watermark_payload()
    board_title = html.escape(data.board_name)
    disclaimer_clean = strip_text_watermark(data.modeling_disclaimer)
    disclaimer_html = html.escape(disclaimer_clean)
    if disclaimer_clean.strip():
        disclaimer_html += encode_zero_width_token(wm_payload)
    comparison_html = _render_comparison_section(data.comparison)
    hotspots_html = _render_hotspot_table(data.hotspots)
    device_junctions_html = _render_device_junction_table(data.device_junctions)
    vias_html = _render_via_table(data.overloaded_vias)
    parse_warnings_html = _render_parse_warnings_banner(data.parse_warnings)
    si_html = _render_si_section(data.impedance_rows, data.diff_pair_rows)

    doc = f"""<!doctype html>
<html lang="en">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>EprjPhys Interactive Report &mdash; {board_title}</title>
  <style>
    :root {{
      --bg: #0f172a;
      --surface: #111c34;
      --card: #172542;
      --border: #263659;
      --text: #e2e8f0;
      --muted: #94a3b8;
      --accent: #38bdf8;
      --good: #22c55e;
      --warn: #f59e0b;
      --bad: #ef4444;
    }}
    * {{ box-sizing: border-box; }}
    body {{
      margin: 0;
      padding: 20px 24px 40px;
      font-family: ui-sans-serif, system-ui, -apple-system, "Segoe UI", sans-serif;
      background: var(--bg);
      color: var(--text);
      line-height: 1.45;
    }}
    header {{
      display: flex;
      flex-wrap: wrap;
      justify-content: space-between;
      align-items: baseline;
      gap: 12px;
      border-bottom: 1px solid var(--border);
      padding-bottom: 12px;
      margin-bottom: 18px;
    }}
    h1 {{ margin: 0; font-size: 1.45rem; }}
    h2 {{ margin: 0 0 12px; font-size: 1.12rem; color: #f8fafc; }}
    h3 {{ margin: 16px 0 8px; font-size: 0.96rem; color: #cbd5e1; }}
    .meta {{ font-size: 0.85rem; color: var(--muted); }}
    .panel {{
      background: var(--surface);
      border: 1px solid var(--border);
      border-radius: 10px;
      padding: 16px;
      margin-bottom: 16px;
    }}
    .toolbar {{
      display: flex;
      flex-wrap: wrap;
      gap: 12px;
      align-items: center;
      margin-bottom: 12px;
    }}
    .tab-group {{
      display: flex;
      flex-wrap: wrap;
      gap: 6px;
      align-items: center;
    }}
    .tab-label {{
      font-size: 0.8rem;
      text-transform: uppercase;
      letter-spacing: 0.04em;
      color: var(--muted);
      margin-right: 4px;
    }}
    button.tab-btn {{
      background: var(--card);
      color: var(--text);
      border: 1px solid var(--border);
      border-radius: 6px;
      padding: 6px 11px;
      font-size: 0.84rem;
      cursor: pointer;
    }}
    button.tab-btn.active {{
      background: #0284c7;
      border-color: var(--accent);
      color: #ffffff;
      font-weight: 600;
    }}
    .canvas-stage {{
      display: grid;
      grid-template-columns: minmax(280px, 1fr) 240px;
      gap: 16px;
      align-items: start;
    }}
    @media (max-width: 820px) {{
      .canvas-stage {{ grid-template-columns: 1fr; }}
    }}
    .canvas-wrap {{
      position: relative;
      background: #091020;
      border: 1px solid var(--border);
      border-radius: 8px;
      padding: 10px;
      overflow: auto;
    }}
    canvas#heatmap-canvas {{
      display: block;
      width: 100%;
      max-width: 760px;
      height: auto;
      cursor: crosshair;
      image-rendering: pixelated;
    }}
    .side-box {{
      background: var(--card);
      border: 1px solid var(--border);
      border-radius: 8px;
      padding: 12px;
      font-size: 0.86rem;
    }}
    .readout-row {{
      display: flex;
      justify-content: space-between;
      padding: 4px 0;
      border-bottom: 1px dashed var(--border);
    }}
    .readout-row:last-child {{ border-bottom: none; }}
    .colorbar {{
      height: 14px;
      border-radius: 4px;
      margin: 10px 0 4px;
      background: linear-gradient(90deg, #1e1b4b, #4c1d95, #be185d, #ea580c, #facc15, #fef08a);
    }}
    .cb-labels {{
      display: flex;
      justify-content: space-between;
      font-size: 0.78rem;
      color: var(--muted);
    }}
    .kpi-grid {{
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(185px, 1fr));
      gap: 10px;
      margin-bottom: 12px;
    }}
    .kpi-card {{
      background: var(--card);
      border: 1px solid var(--border);
      border-radius: 8px;
      padding: 10px 12px;
    }}
    .kpi-label {{ font-size: 0.78rem; color: var(--muted); }}
    .kpi-val {{ font-size: 1.05rem; font-weight: 700; margin: 4px 0 6px; }}
    .badge {{
      display: inline-block;
      font-size: 0.76rem;
      padding: 2px 7px;
      border-radius: 999px;
      font-weight: 600;
    }}
    .badge.good {{ background: rgba(34, 197, 94, 0.16); color: #86efac; }}
    .badge.warn {{ background: rgba(245, 158, 11, 0.18); color: #fcd34d; }}
    .badge.bad {{ background: rgba(239, 68, 68, 0.18); color: #fca5a5; }}
    .badge.muted {{ background: rgba(148, 163, 184, 0.16); color: #cbd5e1; }}
    .comp-meta {{ display: inline-flex; gap: 6px; margin-left: 8px; vertical-align: middle; }}
    .delta-bar {{
      margin-top: 7px;
      height: 5px;
      border-radius: 3px;
      background: rgba(148, 163, 184, 0.2);
      overflow: hidden;
    }}
    .delta-fill {{ height: 100%; border-radius: 3px; }}
    .delta-fill.good {{ background: var(--good); }}
    .delta-fill.bad {{ background: var(--bad); }}
    .delta-fill.muted {{ background: var(--accent); }}
    .table-wrap {{ overflow-x: auto; }}
    table {{
      width: 100%;
      border-collapse: collapse;
      font-size: 0.85rem;
    }}
    th, td {{
      padding: 7px 9px;
      border-bottom: 1px solid var(--border);
      text-align: left;
      vertical-align: top;
    }}
    th {{ color: var(--muted); font-weight: 600; background: var(--card); }}
    code {{
      font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace;
      font-size: 0.82rem;
      color: #7dd3fc;
    }}
    .advice-list {{ margin: 6px 0 0; padding-left: 18px; font-size: 0.86rem; }}
    .advice-list li {{ margin-bottom: 6px; }}
    .disclaimer {{
      border-left: 3px solid var(--warn);
      background: rgba(245, 158, 11, 0.08);
      padding: 12px 14px;
      border-radius: 6px;
      font-size: 0.85rem;
      color: #fde68a;
    }}
    .muted {{ color: var(--muted); }}
    .parse-warnings {{
      border-color: rgba(245, 158, 11, 0.55);
      background: rgba(245, 158, 11, 0.08);
    }}
    .parse-warnings summary {{ cursor: pointer; color: #fde68a; }}
    .warn-list {{ margin: 8px 0 0; padding-left: 18px; font-size: 0.85rem; color: #fde68a; }}
    .warn-list li {{ margin-bottom: 4px; word-break: break-word; }}
    table.si-sortable th[data-sort] {{ cursor: pointer; user-select: none; }}
    table.si-sortable th[data-sort]::after {{ content: " \\2195"; color: var(--muted); }}
    tr.row-fail td:first-child {{ box-shadow: inset 3px 0 0 var(--bad); }}
    tr.row-pass td:first-child {{ box-shadow: inset 3px 0 0 var(--good); }}
  </style>
</head>
<body>
  <header>
    <h1>EprjPhys Interactive Pre-Check Report: {board_title}</h1>
    <div class="meta">
      Offline Single-File Report &bull; Coordinate Convention: IR Y-Up
      (origin=&apos;lower&apos;) &bull; Ambient {data.ambient_temp_c:.1f} &deg;C
    </div>
  </header>

  {parse_warnings_html}
  {_render_adaptive_dc(data.adaptive_dc)}

  <section class="panel" id="heatmap-panel">
    <h2>Interactive Layer Heatmap &amp; Return-Path Inspector</h2>
    <div class="toolbar">
      <div class="tab-group" id="layer-tabs"><span class="tab-label">Copper Layer:</span></div>
      <div class="tab-group" id="mode-tabs"><span class="tab-label">Map Mode:</span></div>
    </div>
    <div class="canvas-stage">
      <div class="canvas-wrap">
        <canvas id="heatmap-canvas" width="720" height="440"></canvas>
      </div>
      <aside class="side-box">
        <div class="tab-label">Hover Readout</div>
        <div class="readout-row"><span>Layer</span><strong id="ro-layer">-</strong></div>
        <div class="readout-row"><span>Mode</span><strong id="ro-mode">-</strong></div>
        <div class="readout-row"><span>X (mm)</span><strong id="ro-x">-</strong></div>
        <div class="readout-row"><span>Y (mm)</span><strong id="ro-y">-</strong></div>
        <div class="readout-row"><span>Value</span><strong id="ro-val">-</strong></div>
        <div class="colorbar"></div>
        <div class="cb-labels">
          <span id="cb-min">0</span><span id="cb-unit">mV</span><span id="cb-max">1</span>
        </div>
        <p class="meta" id="ro-note" style="margin-top:10px;">
          Move cursor over board canvas to inspect coordinates and field values.
        </p>
      </aside>
    </div>
  </section>

  {comparison_html}
  {hotspots_html}
  {device_junctions_html}
  {vias_html}
  {si_html}

  <section class="panel" id="modeling-boundary-disclaimer">
    <h2>Modeling Boundary &amp; Scope Disclaimer</h2>
    <div class="disclaimer">{disclaimer_html}</div>
  </section>

  {_WM_SPEC_MARKER}
  <script id="eprjphys-data" type="application/json">{payload_json}</script>
  <script>
    {_WM_BOOTSTRAP_MARKER}
    (function () {{
      "use strict";
      const data = JSON.parse(document.getElementById("eprjphys-data").textContent);
      const MODES = [
        {{ key: "ir_drop_mv", label: "DC IR-Drop", unit: "mV" }},
        {{ key: "current_density_a_per_mm2", label: "Current Density |J|", unit: "A/mm^2" }},
        {{ key: "temp_rise_c", label: "Temp Rise dT", unit: "C" }},
        {{ key: "return_path_splits", label: "Return-Path Splits", unit: "mm" }}
      ];

      let activeLayerIdx = 0;
      let activeMode = "ir_drop_mv";
      let cachedStats = {{ min: 0, max: 1 }};

      const canvas = document.getElementById("heatmap-canvas");
      const ctx = canvas.getContext("2d");
      const layerTabsEl = document.getElementById("layer-tabs");
      const modeTabsEl = document.getElementById("mode-tabs");

      function colorRamp(t) {{
        const c = Math.max(0, Math.min(1, t));
        const stops = [
          [0.00, [30, 27, 75]],
          [0.25, [76, 29, 149]],
          [0.50, [190, 24, 93]],
          [0.75, [234, 88, 12]],
          [0.92, [250, 204, 21]],
          [1.00, [254, 240, 138]]
        ];
        for (let i = 0; i < stops.length - 1; i++) {{
          const [t0, c0] = stops[i];
          const [t1, c1] = stops[i + 1];
          if (c <= t1) {{
            const f = (c - t0) / Math.max(1e-9, t1 - t0);
            return [
              Math.round(c0[0] + f * (c1[0] - c0[0])),
              Math.round(c0[1] + f * (c1[1] - c0[1])),
              Math.round(c0[2] + f * (c1[2] - c0[2]))
            ];
          }}
        }}
        return [254, 240, 138];
      }}

      function activeLayerObj() {{
        return data.layers[activeLayerIdx] || null;
      }}

      function worldToCanvas(layerObj, xMm, yMm) {{
        const dx = Math.max(1e-9, layerObj.x_max_mm - layerObj.x_min_mm);
        const dy = Math.max(1e-9, layerObj.y_max_mm - layerObj.y_min_mm);
        const u = (xMm - layerObj.x_min_mm) / dx;
        const v = (yMm - layerObj.y_min_mm) / dy;
        return [u * canvas.width, (1.0 - v) * canvas.height];
      }}

      function canvasToWorld(layerObj, px, py) {{
        const u = px / Math.max(1, canvas.width);
        const v = 1.0 - (py / Math.max(1, canvas.height));
        return [
          layerObj.x_min_mm + u * (layerObj.x_max_mm - layerObj.x_min_mm),
          layerObj.y_min_mm + v * (layerObj.y_max_mm - layerObj.y_min_mm)
        ];
      }}

      function computeMinMax(grid) {{
        let mn = Infinity, mx = -Infinity;
        for (let r = 0; r < grid.length; r++) {{
          const row = grid[r];
          for (let c = 0; c < row.length; c++) {{
            const v = row[c];
            if (v !== null && Number.isFinite(v)) {{
              if (v < mn) mn = v;
              if (v > mx) mx = v;
            }}
          }}
        }}
        if (!Number.isFinite(mn)) return {{ min: 0, max: 1 }};
        if (Math.abs(mx - mn) < 1e-9) return {{ min: mn, max: mn + 1e-6 }};
        return {{ min: mn, max: mx }};
      }}

      function renderTabs() {{
        layerTabsEl.querySelectorAll("button").forEach((b) => b.remove());
        modeTabsEl.querySelectorAll("button").forEach((b) => b.remove());

        data.layers.forEach((layer, idx) => {{
          const btn = document.createElement("button");
          btn.className = "tab-btn" + (idx === activeLayerIdx ? " active" : "");
          btn.textContent = layer.layer;
          btn.addEventListener("click", () => {{
            activeLayerIdx = idx;
            renderTabs();
            draw();
          }});
          layerTabsEl.appendChild(btn);
        }});

        MODES.forEach((m) => {{
          const btn = document.createElement("button");
          btn.className = "tab-btn" + (m.key === activeMode ? " active" : "");
          btn.textContent = m.label;
          btn.addEventListener("click", () => {{
            activeMode = m.key;
            renderTabs();
            draw();
          }});
          modeTabsEl.appendChild(btn);
        }});
      }}

      function drawOverlays(layerObj) {{
        const relevant = data.crossings.filter(
          (c) =>
            activeMode === "return_path_splits" ||
            c.layer === layerObj.layer ||
            c.ref_layer === layerObj.layer
        );
        relevant.forEach((cr) => {{
          const [x0, y0] = worldToCanvas(layerObj, cr.start_mm[0], cr.start_mm[1]);
          const [x1, y1] = worldToCanvas(layerObj, cr.end_mm[0], cr.end_mm[1]);
          ctx.strokeStyle = "#f87171";
          ctx.lineWidth = 3;
          ctx.beginPath();
          if (cr.kind === "layer_transition") {{
            ctx.arc(x0, y0, 5, 0, Math.PI * 2);
          }} else {{
            ctx.moveTo(x0, y0);
            ctx.lineTo(x1, y1);
          }}
          ctx.stroke();

          if (!cr.stitch_mm) return;
          const [sx, sy] = worldToCanvas(layerObj, cr.stitch_mm[0], cr.stitch_mm[1]);
          ctx.fillStyle = "#38bdf8";
          ctx.beginPath();
          ctx.arc(sx, sy, 5, 0, Math.PI * 2);
          ctx.fill();
          ctx.strokeStyle = "#0f172a";
          ctx.lineWidth = 1.5;
          ctx.stroke();
        }});

        if (Array.isArray(data.patch_vias)) {{
          data.patch_vias.forEach((pv, idx) => {{
            const [vx, vy] = worldToCanvas(layerObj, pv.x_mm, pv.y_mm);
            ctx.save();
            ctx.beginPath();
            ctx.setLineDash(pv.status === "applied" ? [] : [3, 2]);
            ctx.arc(vx, vy, 7, 0, Math.PI * 2);
            ctx.strokeStyle =
              pv.status === "applied" ? "#22c55e" :
              pv.status === "rolled_back" ? "#ef4444" : "#38bdf8";
            ctx.lineWidth = 2;
            ctx.stroke();
            ctx.setLineDash([]);
            ctx.fillStyle = "#0f172a";
            ctx.beginPath();
            ctx.arc(vx, vy, 3.2, 0, Math.PI * 2);
            ctx.fill();
            ctx.fillStyle = "#f8fafc";
            ctx.font = "bold 9px monospace";
            ctx.fillText("P" + (idx + 1), vx + 8, vy - 5);
            ctx.restore();
          }});
        }}
      }}

      function draw() {{
        const layerObj = activeLayerObj();
        const modeMeta = MODES.find((m) => m.key === activeMode) || MODES[0];
        ctx.fillStyle = "#091020";
        ctx.fillRect(0, 0, canvas.width, canvas.height);

        document.getElementById("ro-layer").textContent = layerObj ? layerObj.layer : "None";
        document.getElementById("ro-mode").textContent = modeMeta.label;
        document.getElementById("cb-unit").textContent = modeMeta.unit;

        if (!layerObj) {{
          ctx.fillStyle = "#94a3b8";
          ctx.font = "14px sans-serif";
          ctx.fillText("No copper layer field maps provided.", 24, 40);
          return;
        }}

        const grid = activeMode === "return_path_splits" ? null : layerObj.fields[activeMode];
        if (grid && grid.length > 0 && grid[0].length > 0) {{
          const ny = grid.length;
          const nx = grid[0].length;
          cachedStats = computeMinMax(grid);
          document.getElementById("cb-min").textContent = cachedStats.min.toFixed(2);
          document.getElementById("cb-max").textContent = cachedStats.max.toFixed(2);

          const cellW = canvas.width / nx;
          const cellH = canvas.height / ny;
          // IR Y-up (`origin='lower'`): row 0 is bottom (py = (ny - 1) * cellH).
          for (let r = 0; r < ny; r++) {{
            const py = (ny - 1 - r) * cellH;
            for (let c = 0; c < nx; c++) {{
              const val = grid[r][c];
              if (val === null) continue;
              const t = (val - cachedStats.min) / Math.max(1e-9, cachedStats.max - cachedStats.min);
              const [R, G, B] = colorRamp(t);
              ctx.fillStyle = "rgb(" + R + "," + G + "," + B + ")";
              ctx.fillRect(c * cellW, py, Math.ceil(cellW), Math.ceil(cellH));
            }}
          }}
        }} else {{
          document.getElementById("cb-min").textContent = "0";
          document.getElementById("cb-max").textContent = String(data.crossings.length);
          ctx.strokeStyle = "#1e293b";
          ctx.lineWidth = 1;
          for (let i = 1; i < 8; i++) {{
            ctx.beginPath();
            ctx.moveTo((canvas.width * i) / 8, 0);
            ctx.lineTo((canvas.width * i) / 8, canvas.height);
            ctx.stroke();
          }}
          for (let j = 1; j < 5; j++) {{
            ctx.beginPath();
            ctx.moveTo(0, (canvas.height * j) / 5);
            ctx.lineTo(canvas.width, (canvas.height * j) / 5);
            ctx.stroke();
          }}
        }}

        drawOverlays(layerObj);
        if (typeof window.__epStampCanvas === "function") {{
          window.__epStampCanvas(canvas);
        }}
      }}

      canvas.addEventListener("mousemove", (evt) => {{
        const layerObj = activeLayerObj();
        if (!layerObj) return;
        const rect = canvas.getBoundingClientRect();
        const px = ((evt.clientX - rect.left) / rect.width) * canvas.width;
        const py = ((evt.clientY - rect.top) / rect.height) * canvas.height;
        const [xMm, yMm] = canvasToWorld(layerObj, px, py);

        document.getElementById("ro-x").textContent = xMm.toFixed(2);
        document.getElementById("ro-y").textContent = yMm.toFixed(2);

        const modeMeta = MODES.find((m) => m.key === activeMode) || MODES[0];
        const grid = activeMode === "return_path_splits" ? null : layerObj.fields[activeMode];
        if (grid && grid.length > 0 && grid[0].length > 0) {{
          const ny = grid.length;
          const nx = grid[0].length;
          const col = Math.max(0, Math.min(nx - 1, Math.floor((px / canvas.width) * nx)));
          const row = Math.max(0, Math.min(ny - 1, ny - 1 - Math.floor((py / canvas.height) * ny)));
          const val = grid[row][col];
          document.getElementById("ro-val").textContent =
            val === null ? "No copper" : val.toFixed(3) + " " + modeMeta.unit;
        }} else {{
          let nearest = null;
          let bestDist = 3.0;
          data.crossings.forEach((cr) => {{
            const xy = cr.stitch_mm || cr.start_mm;
            const d = Math.hypot(xy[0] - xMm, xy[1] - yMm);
            if (d < bestDist) {{
              bestDist = d;
              nearest = cr;
            }}
          }});
          document.getElementById("ro-val").textContent = nearest
            ? nearest.net + " (" + nearest.kind + ", " + nearest.length_mm + " mm)"
            : "No crossing near cursor";
        }}
      }});

      renderTabs();
      draw();

      // Click-to-sort for SI impedance / diff-pair tables (no-op when absent).
      document.querySelectorAll("table.si-sortable").forEach((table) => {{
        const headers = table.querySelectorAll("th[data-sort]");
        headers.forEach((th, colIdx) => {{
          th.addEventListener("click", () => {{
            const tbody = table.tBodies[0];
            if (!tbody) return;
            const rows = Array.from(tbody.rows).filter((r) => r.cells.length > 1);
            const numeric = th.getAttribute("data-sort") === "num";
            const dir = th.getAttribute("data-dir") === "asc" ? "desc" : "asc";
            headers.forEach((h) => h.removeAttribute("data-dir"));
            th.setAttribute("data-dir", dir);
            const keyOf = (row) => {{
              const cell = row.cells[colIdx];
              if (!cell) return numeric ? -Infinity : "";
              if (numeric) {{
                const v = parseFloat(cell.getAttribute("data-sort-value") || "");
                return Number.isFinite(v) ? v : -Infinity;
              }}
              return (cell.textContent || "").trim().toLowerCase();
            }};
            rows.sort((a, b) => {{
              const ka = keyOf(a);
              const kb = keyOf(b);
              const cmp = ka < kb ? -1 : (ka > kb ? 1 : 0);
              return dir === "asc" ? cmp : -cmp;
            }});
            rows.forEach((r) => tbody.appendChild(r));
          }});
        }});
      }});
    }})();
  </script>
</body>
</html>
"""
    doc = embed_html_watermark(
        doc,
        wm_payload,
        inject_overlay=True,
        inject_copy_guard=True,
        inject_text_zw=True,
    )
    wm_match = _INLINE_WM_SCRIPT_RE.search(doc)
    if wm_match is not None:
        wm_js = wm_match.group(1)
        doc = doc[: wm_match.start()] + "\n" + doc[wm_match.end() :]
        if wm_js.startswith(_WM_SPEC_PREFIX) and _WM_SPEC_SEP in wm_js:
            s_json, wm_rest = wm_js[len(_WM_SPEC_PREFIX) :].split(_WM_SPEC_SEP, 1)
            spec_el = (
                f'<div id="ep-wm-spec" hidden data-spec="{html.escape(s_json, quote=True)}"></div>'
            )
            wm_bootstrap = (
                "(function(){var _el=document.getElementById('ep-wm-spec');"
                "if(!_el)return;var S=JSON.parse(_el.getAttribute('data-spec')||'{}');"
                f"window.__epWatermarkSpec=S;{wm_rest}"
            )
            before_spec, spec_sep, after_spec = doc.rpartition(_WM_SPEC_MARKER)
            if spec_sep:
                doc = before_spec + spec_el + after_spec
            before_marker, sep, after_marker = doc.rpartition(_WM_BOOTSTRAP_MARKER)
            if sep:
                doc = before_marker + wm_bootstrap + after_marker
        else:
            before_marker, sep, after_marker = doc.rpartition(_WM_BOOTSTRAP_MARKER)
            if sep:
                doc = before_marker + wm_js + after_marker
    if out_path is not None:
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(doc, encoding="utf-8", newline="\n")
    return doc


def write_interactive_html_report(data: HtmlReportData, out_path: Path) -> Path:
    """Write the interactive offline HTML report to `out_path` and return the path."""
    render_interactive_html_report(data, out_path=out_path)
    return out_path


def encode_stitch_maps(audit, fields, *, store=None):
    """Little-endian uint16 centi-mm. Reserve three codes for non-numeric states."""
    from base64 import b64encode

    from eprjphys.solvers.progressive_hooks import check_solver_cancelled

    grid = audit.scene.grid
    maps = []

    def encode(key, kind, values, target, blocked=None):
        check_solver_cancelled()
        raw = np.rint(np.clip(values * 100, 0, 65532)).astype("<u2")
        raw[~np.isfinite(values)] = 65534
        raw[~audit.scene.mask(key)] = 65535
        if blocked is not None:
            raw[blocked] = 65533
        maps.append(
            dict(
                kind=kind,
                net=key[0],
                layer=key[1],
                nx=grid.shape[1],
                ny=grid.shape[0],
                dx_mm=grid.pixel_mm,
                origin_mm=[grid.x_min_mm, grid.y_min_mm],
                target_mm=target,
                encoding="u16le_centi_mm",
                **(
                    store(raw.tobytes())
                    if store
                    else {"data": b64encode(raw.tobytes()).decode("ascii")}
                ),
            )
        )

    for key, values in audit.fields.items():
        encode(key, "return_distance_mm", values, audit.target_distance_mm)
    for f in fields:
        encode(
            (f.net, f.layer), "pour_stitch_distance_mm", f.dist_map_mm, f.target_mm, f.unstitchable
        )
    return maps


def render_stitch_report(report, *, preview=None):
    """Offline reference-plane and pour inspector. User text is bound via textContent."""
    from eprjphys.report.design_tokens import EDS_TOKENS_CSS
    from eprjphys.report.stitch_canvas import STITCH_CANVAS_JS

    data = dumps_canonical({**report, "preview": preview}).replace("<", "\\u003c")
    html = """<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>回流距离与铺铜覆盖 · EprjPhys</title><style>""" + EDS_TOKENS_CSS + """
body{background:var(--bg-dialog);color:var(--text-primary);font:var(--fs-section) var(--font-ui);
max-width:1180px;margin:auto;padding:var(--sp-6);font-variant-numeric:tabular-nums}
h1{font-size:var(--fs-display)} header,footer{display:flex;gap:var(--sp-4);align-items:center;
flex-wrap:wrap;padding:var(--sp-3);background:var(--bg-recessed)}
select{font:inherit;padding:var(--sp-1);background:var(--bg-control);color:inherit}
canvas{width:100%;display:block;background:var(--pcb-bg);max-height:65vh;object-fit:contain}
b{background:var(--heat-gradient);width:160px;height:12px}
output{margin-left:auto}table{width:100%;border-collapse:collapse}
td,th{text-align:left;padding:var(--sp-2);border-bottom:1px solid var(--border-seam)}
</style></head><body>
<h1>回流距离与铺铜覆盖</h1><p id="summary"></p>
<section id="preview" hidden>
<h2>虚拟方案预览</h2><p id="forecast"></p>
<header id="switches">原板热力图上叠加</header>
</section>
<header><label>网络与铜层　<select id="plane"></select></label>
<span id="target"></span>
<label><input type="checkbox" id="fit">放大所选铜皮</label>
<output id="probe"></output></header>
<canvas id="field"></canvas><footer>近 <b></b> 远　紫色斜纹为无回流路径　
灰色斜纹为不可缝合　粉色圆环为未服务换层孔
</footer>
<p id="warnings"></p>
<section id="details" hidden>
<h2>剪枝前物理试算</h2>
<table><thead><tr><th>对象</th><th>指标</th><th>原值</th><th>预计值</th><th>减少量</th>
</tr></thead><tbody id="benefit"></tbody></table></section>
<section id="obstacles" hidden>
<h2>阻塞点</h2><table><thead><tr><th>网络</th><th>位置 mm</th>
<th>步骤</th><th>原因</th></tr></thead><tbody id="spots"></tbody></table></section>
<h2>各层覆盖率</h2>
<table><thead><tr><th>网络</th><th>铜层</th><th>可缝合区覆盖率</th>
<th>待补孔 mm²</th><th>不可缝合 mm²</th></tr></thead><tbody id="layers"></tbody></table>
<h2>未服务换层端</h2><table><thead><tr><th>网络</th><th>位置 mm</th>
<th>信号层</th><th>参考地</th><th>距离 mm</th></tr></thead><tbody id="ends"></tbody></table>
<script>""" + STITCH_CANVAS_JS + "const report=" + data + """;

const el = id=>document.getElementById(id);
const select=el('plane'),canvas=el('field');
el('summary').textContent = [report.board,'未服务 '+report.unserved_count+' 个',
  '单层或未连接豁免 '+report.exempt_count+' 个','待覆盖 '+report.uncovered_mm2.toFixed(2)+' mm²',
  '不可缝合 '+report.unstitchable_mm2.toFixed(2)+' mm²'].join('　·　');
if(report.warnings.length) el('warnings').textContent='板框与铜皮不相交，按铜皮范围显示。';
function row(id,items) {
  const tr=el(id).insertRow();
  for (const item of items) tr.insertCell().textContent=item;
}
const plan=report.preview, visible=new Set();
const roles={pad:'焊盘扇出',power:'电源缝合',return:'换层回流',ground:'地缝合'};
function step(p) {
  if(p.kind==='add_pad_via') return 'pad';
  return {power_pour:'power',return_via:'return',ground_pour:'ground'}[p.params.stitch_role];
}
if(plan){
  el('preview').hidden=false;
  const next=plan.projected, ph=plan.physics||{};
  el('forecast').textContent='拟新增 '+plan.patch_count+' 孔，阻塞 '+plan.blocked.length+
    ' 处。预计未服务 '+next.unserved_count+' 个，待覆盖 '+next.uncovered_mm2.toFixed(2)+
    ' mm²。结果基于虚拟布孔，实际以重铺铜和 DRC 复检为准。';
  for (const [id,title] of Object.entries(roles)) {
    if(!(id in plan.steps)) continue;
    const label=document.createElement('label'), check=document.createElement('input');
    check.type='checkbox';check.checked=true;visible.add(id);
    check.onchange=()=>{if(check.checked)visible.add(id);else visible.delete(id);draw();};
    label.append(check,title+' '+plan.steps[id]);el('switches').append(label);
  }
  const why={no_clear_fanout_or_solid_landing:'净空不足或缺少他层实铜',
    OUTSIDE_GROUND:'参考地范围外',no_legal_stitch:'无可用缝合位置',
    no_common_return_site:'无共用回流孔位'};
  for(const b of plan.blocked) row('spots',[b.net,b.x_mm.toFixed(2)+' / '+b.y_mm.toFixed(2),
      roles[b.step],why[b.reason]||b.reason]);
  el('obstacles').hidden=!plan.blocked.length;
  function metric(net,label,a,b) {
    if(!Number.isFinite(a)||!Number.isFinite(b))return;
    row('benefit',[net,label,a.toFixed(3),b.toFixed(3),(a-b).toFixed(3)]);
    el('details').hidden=false;
  }
  for(const c of ph.capacitors||[])metric(c.refdes,'安装电感 nH',c.before_nh,c.after_nh);
  for(const p of ph.power||[]) {
    metric(p.net,'压降 mV',p.before_drop_mv,p.after_drop_mv);
    metric(p.net,'最大过孔利用率 %',p.before_utilization*100,p.after_utilization*100);
  }
  for(const p of ph.return_ports||[])if(p.status==='compared'){
    metric(p.patch_id,'回路电感 nH',p.before.loop_nh,p.after.loop_nh);
    metric(p.patch_id,'转移阻抗 mΩ',p.before.transfer_mohm,p.after.transfer_mohm);
  }
}
for(const f of report.layers) row('layers',[f.net,f.layer,f.coverage_ratio==null?'—':
  (f.coverage_ratio*100).toFixed(1)+'%',f.uncovered_mm2.toFixed(2),f.unstitchable_mm2.toFixed(2)]);
for(const t of report.targets) for(const e of t.ends) if(!e.served) row('ends',
  [t.net,t.x_mm.toFixed(2)+' / '+t.y_mm.toFixed(2),e.layer,e.ref_layer?
  e.ground_net+' · '+e.ref_layer:'参考地范围外',
  e.distance_mm==null?'不可达':e.distance_mm.toFixed(2)]);
for (const [i,m] of report.maps.entries()) select.add(new Option(
  (m.kind==='return_distance_mm'?'回流测地距离':'铺铜缝合覆盖')+' · '+m.net+' / '+m.layer,i));
let view;
function draw(){
  const m=report.maps[select.selectedIndex];
  if(!m){el('target').textContent='没有可显示的参考面或多层铺铜';canvas.hidden=true;return;}
  const b=el('fit').checked && StitchCanvas.decode(m).bounds;
  const pad=Math.ceil(0.8/m.dx_mm);
  const [x0,y0,x1,y1]=b?[b[0]-pad,b[1]-pad,b[2]+pad,b[3]+pad]:[0,0,m.nx,m.ny];
  const w=x1-x0,h=y1-y0;
  const scale=Math.min(1800/w,1200/h);
  view={x0,y0,w,h};
  canvas.width=Math.max(1,Math.round(w*scale));canvas.height=Math.max(1,Math.round(h*scale));
  el('target').textContent='阈值 '+m.target_mm.toFixed(2)+' mm';
  const [ox,oy]=m.origin_mm;
  const overlay=plan&&{patches:plan.patches.filter(p=>visible.has(step(p))),
    blocked:plan.blocked.filter(b=>visible.has(b.step))};
  StitchCanvas.draw(canvas,report,m,(x,y)=>[((x-ox)/m.dx_mm-x0)*scale,
    canvas.height-((y-oy)/m.dx_mm-y0)*scale],overlay);
}
canvas.onmousemove=ev=>{
  const m=report.maps[select.selectedIndex];
  if(!m)return;
  const {x0,y0,w,h}=view;
  const r=canvas.getBoundingClientRect(),s=Math.min(r.width/w,r.height/h);
  const x=Math.floor((ev.clientX-r.left-r.width/2)/s+w/2+x0);
  const y=Math.floor((r.top+r.height/2-ev.clientY)/s+h/2+y0);
  if(x<0||y<0||x>=m.nx||y>=m.ny){el('probe').textContent='';return;}
  const u=StitchCanvas.decode(m).pixels.getUint16(2*(m.nx*y+x),true);
  el('probe').textContent=u===65535?'无铜':u===65534?'不可达':u===65533?'不可缝合':
    (u/100).toFixed(2)+' mm · '+(u/100>m.target_mm?'超距':'达标');
};
select.onchange=el('fit').onchange=draw;draw();
</script></body></html>"""
    return embed_html_watermark(html,_build_html_watermark_payload())
