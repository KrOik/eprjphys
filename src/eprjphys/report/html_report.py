"""Interactive offline single-file HTML heatmap & Before/After patch comparison report.

Guarantees:
- 100% offline: ZERO external CDN URLs, fonts, stylesheets, or scripts.
- Exact IR Y-up (`origin='lower'`) coordinate mapping: row `r = 0` is `y_min_mm`
  (bottom of board) and row `r = ny - 1` is `y_max_mm` (top of board), preventing
  double Y-flip between solver grids, vector overlays, and hover readouts.
- Clear 3-tier visual hierarchy:
  Tier 1 Executive Summary -> Tier 2 Interactive Issue Localization -> Tier 3 Drill-Down Details.
"""

from __future__ import annotations

import html
import re
from collections.abc import Mapping, Sequence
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
    build_auto_watermark_payload,
    build_payload,
    embed_html_watermark,
    encode_zero_width_token,
    is_clipboard_watermark_enabled,
    maybe_embed_html_watermark,
    strip_text_watermark,
)
from eprjphys.patching.generator import DowngradedRecommendation
from eprjphys.report.html_assets import HTML_REPORT_APP_JS, HTML_REPORT_CSS
from eprjphys.report.provenance_copy import NON_CERTIFICATION_DISCLAIMER_ZH
from eprjphys.report.summary import (
    PATCH_KIND_LABELS,
    RETURN_PATH_KIND_LABELS,
    build_executive_summary,
    translate_blocking_reason,
)
from eprjphys.version import __version__

_INLINE_WM_SCRIPT_RE = re.compile(
    r'\n?<script\s+data-ep-wm="1">(.*?)</script>\n?',
    re.IGNORECASE | re.DOTALL,
)
_WM_SPEC_PREFIX: str = "(function(){var S="
_WM_SPEC_SEP: str = ";window.__epWatermarkSpec=S;"
_WM_SPEC_MARKER: str = "<!-- __EP_WM_SPEC__ -->"
_WM_BOOTSTRAP_MARKER: str = "/* __EP_WM_BOOTSTRAP__ */"


def _build_html_watermark_payload() -> WatermarkPayload:
    try:
        install_fp = get_install_fingerprint()
    except Exception:
        install_fp = "00000000"
    return build_payload(
        surface="html_report",
        carrier="screen_tile",
        install_fp=install_fp,
        build_stamp=__version__,
    )


DEFAULT_MODELING_DISCLAIMER: str = (
    f"{NON_CERTIFICATION_DISCLAIMER_ZH}"
    "本报告基于确定性 2.5D 直流压降、稳态各向异性板级电热耦合与高速回流路径几何预检模型"
    "（假设均匀环境对流/辐射及简化过孔筒壁模型），仅用于布线与投板前趋势筛查，"
    "不替代三维全波电磁、瞬态 SI/PI 或 CFD 仿真。"
)

_EXTRA_PATCH_KIND_LABELS: dict[str, str] = {
    "add_pad_via": "焊盘扇出过孔",
    "fit_mlcc": "补配去耦电容",
    "meander_trace": "蛇形绕线等长",
    "move_stitching_via": "调整回流缝合孔",
    "add_keepout_region": "添加禁布区",
    "split_esd_bypass": "分离 ESD 旁路",
    "add_teardrop_pour": "添加泪滴铺铜",
    "route_anchor_span": "重布锚点线段",
    "stitch_via": "地回流缝合孔",
}

_PATCH_STATUS_LABELS: dict[str, str] = {
    "applied": "已应用",
    "rolled_back": "已回滚",
    "validation_failed": "校验失败",
    "dry_run": "预演模式",
    "cli_error": "执行出错",
    "candidate": "待应用候选",
    "skipped": "已跳过",
}

_HOTSPOT_CATEGORY_LABELS: dict[str, str] = {
    "ir-drop": "直流压降",
    "ir_drop": "直流压降",
    "current density": "电流密度",
    "current_density": "电流密度",
    "thermal": "温升热点",
    "temperature": "温升热点",
    "return-path": "回流路径",
    "return_path": "回流路径",
}

_DEVICE_MODEL_KIND_LABELS: dict[str, str] = {
    "2r": "双热阻（2R）",
    "2r_jedec": "双热阻（JEDEC 2R）",
    "surface": "板面近似",
}

_VIA_STATUS_LABELS: dict[str, str] = {
    "ok": "正常",
    "warning": "警告",
    "warn": "警告",
    "overloaded": "过载",
    "overload": "过载",
}

_TOPOLOGY_LABELS: dict[str, str] = {
    "microstrip": "微带线",
    "coated_microstrip": "涂覆微带线",
    "stripline": "带状线",
    "asymmetric_stripline": "非对称带状线",
    "cpwg": "共面波导 (CPWG)",
    "embedded_cpwg": "嵌入式共面波导",
}


def _label_from_map(value: str, mapping: Mapping[str, str], fallback: str) -> str:
    raw = (value or "").strip()
    if not raw:
        return fallback
    return mapping.get(raw) or mapping.get(raw.lower()) or fallback


def _patch_kind_label(kind: str) -> str:
    raw = (kind or "").strip()
    if not raw:
        return "版图优化补丁"
    low = raw.lower()
    return (
        PATCH_KIND_LABELS.get(raw)
        or PATCH_KIND_LABELS.get(low)
        or _EXTRA_PATCH_KIND_LABELS.get(raw)
        or _EXTRA_PATCH_KIND_LABELS.get(low)
        or "版图优化补丁"
    )


def _patch_status_label(status: str) -> str:
    return _label_from_map(status, _PATCH_STATUS_LABELS, "未知状态")


def _hotspot_category_label(category: str) -> str:
    return _label_from_map(category, _HOTSPOT_CATEGORY_LABELS, "其他热点")


_NETWORK_TOPOLOGY_LABELS: dict[str, str] = {
    "epad_leads": "多节点 EPAD+引脚 (epad_leads)",
    "bga": "多节点 BGA 焊球 (bga)",
    "leaded": "多节点引脚封装 (leaded)",
    "legacy_2r": "双热阻 (legacy_2r)",
    "surface": "表面模型 (surface)",
}


def _device_model_label(model_kind: str, network_topology: str | None = None) -> str:
    if (
        network_topology
        and network_topology in _NETWORK_TOPOLOGY_LABELS
        and (network_topology in {"epad_leads", "bga", "leaded"} or model_kind == "2r")
    ):
        return _NETWORK_TOPOLOGY_LABELS[network_topology]
    return _label_from_map(model_kind, _DEVICE_MODEL_KIND_LABELS, "其他热模型")


def _via_status_label(status: str) -> str:
    return _label_from_map(status, _VIA_STATUS_LABELS, "未知状态")


def _return_path_kind_label(kind: str) -> str:
    return _label_from_map(kind, RETURN_PATH_KIND_LABELS, "回流路径不连续")


def _topology_label(topology: str) -> str:
    raw = (topology or "").strip()
    return _label_from_map(raw, _TOPOLOGY_LABELS, raw or "未知拓扑")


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
    """Per-device 2-Resistor (2R) / multi-node junction thermal assessment row."""

    refdes: str
    layer: str
    power_w: float
    board_temp_c: float
    junction_temp_c: float | None
    tj_max_c: float | None = None
    margin_c: float | None = None
    over_temp: bool = False
    heat_to_board_w: float = 0.0
    heat_to_top_w: float = 0.0
    heat_to_board_ratio: float = 1.0
    model_kind: str = "2r"  # "2r" | "surface"
    network_topology: str = "legacy_2r"
    case_top_temp_c: float | None = None
    heat_to_epad_w: float | None = None
    heat_to_leads_w: float | None = None
    heat_to_balls_inner_w: float | None = None
    heat_to_balls_outer_w: float | None = None
    psi_jt_implied_c_per_w: float | None = None
    psi_jb_implied_c_per_w: float | None = None
    psi_jt_spec_c_per_w: float | None = None
    psi_jb_spec_c_per_w: float | None = None
    energy_balance_rel_err: float | None = None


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
        key=lambda h: (
            h.category,
            (0, h.rank) if isinstance(h.rank, (int, float)) else (1, str(h.rank)),
            hotspot_sort_key(h),
        ),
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
        for key in ("return_distance_mm", "pour_stitch_distance_mm", "unstitchable_mask"):
            if getattr(lm, key) is not None:
                fields[key] = _sanitize_grid(getattr(lm, key))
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
            "kind_label": _return_path_kind_label(c.kind),
            "start_mm": [_q0(c.start_mm[0], PREC_MM), _q0(c.start_mm[1], PREC_MM)],
            "end_mm": [_q0(c.end_mm[0], PREC_MM), _q0(c.end_mm[1], PREC_MM)],
            "length_mm": _q0(c.length_mm, PREC_MM),
            "stitch_mm": (
                [_q0(value, PREC_MM) for value in c.suggested_stitching_via_mm]
                if c.suggested_stitching_via_mm is not None
                else None
            ),
            "severity": _q0(c.severity_score, 3),
        }
        if c.note:
            item["note"] = c.note
        crossings_payload.append(item)

    hotspots_payload: list[dict[str, Any]] = []
    for h in _sorted_hotspots(data.hotspots):
        h_item: dict[str, Any] = {
            "rank": int(h.rank),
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
        from eprjphys.core.payload import json_sanitize

        payload["adaptive_dc"] = json_sanitize(data.adaptive_dc)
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


def _render_executive_summary(data: HtmlReportData) -> tuple[str, str]:
    """Render Tier 1 Executive Summary panel and sticky quick-jump navigation bar."""
    ov_cnt = sum(1 for v in data.overloaded_vias if v.status == "overloaded")
    warn_via_cnt = sum(1 for v in data.overloaded_vias if v.status == "warning")
    se_fail = sum(1 for r in data.impedance_rows if not r.passed)
    dp_fail = sum(1 for r in data.diff_pair_rows if not r.passed)
    over_temp = sum(1 for j in data.device_junctions if j.over_temp)
    clean_warns = [str(w) for w in data.parse_warnings if str(w).strip()]

    max_drop_mv: float | None = None
    peak_temp_c: float | None = None
    for lm in data.layers:
        for grid, is_temp in ((lm.ir_drop_mv, False), (lm.temp_rise_c, True)):
            if grid is None:
                continue
            arr = np.asarray(grid, dtype=np.float64)
            finite = arr[np.isfinite(arr)]
            if finite.size == 0:
                continue
            hi = float(np.max(finite))
            if is_temp:
                cand_t = hi + float(data.ambient_temp_c)
                peak_temp_c = cand_t if peak_temp_c is None else max(peak_temp_c, cand_t)
            else:
                max_drop_mv = hi if max_drop_mv is None else max(max_drop_mv, hi)

    summary = build_executive_summary(
        board_name=data.board_name,
        hotspot_count=len(data.hotspots),
        overloaded_via_count=ov_cnt,
        warning_via_count=warn_via_cnt,
        return_path_count=len(data.return_path_overlays),
        si_fail_count=se_fail,
        si_total_count=len(data.impedance_rows),
        diff_fail_count=dp_fail,
        diff_total_count=len(data.diff_pair_rows),
        over_temp_junction_count=over_temp,
        junction_total_count=len(data.device_junctions),
        parse_warning_count=len(clean_warns),
        max_ir_drop_mv=max_drop_mv,
        peak_temp_c=peak_temp_c,
    )

    hs_meta = f"峰值 {max_drop_mv:.2f} mV" if max_drop_mv is not None else "点击行定位"
    via_accent = "accent-bad" if ov_cnt else ("accent-warn" if warn_via_cnt else "accent-good")
    cards: list[str] = [
        '<div class="kpi-card">'
        '<div class="kpi-label">铜层物理场图</div>'
        f'<div class="kpi-val">{len(data.layers)} 层</div>'
        f'<div class="meta">环境温度 {data.ambient_temp_c:.1f} &deg;C</div>'
        "</div>",
        f'<div class="kpi-card {"accent-warn" if data.hotspots else "accent-good"}">'
        '<div class="kpi-label">局部热点</div>'
        f'<div class="kpi-val">{len(data.hotspots)}</div>'
        f'<div class="meta">{hs_meta}</div>'
        "</div>",
        f'<div class="kpi-card {via_accent}">'
        '<div class="kpi-label">过孔载流检查</div>'
        f'<div class="kpi-val">{ov_cnt} 过载 / {warn_via_cnt} 警告</div>'
        f'<div class="meta">共评估 {len(data.overloaded_vias)} 个过孔</div>'
        "</div>",
        f'<div class="kpi-card {"accent-warn" if data.return_path_overlays else "accent-good"}">'
        '<div class="kpi-label">回流路径跨分割</div>'
        f'<div class="kpi-val">{len(data.return_path_overlays)}</div>'
        '<div class="meta">高速参考平面缺口</div>'
        "</div>",
    ]

    if data.device_junctions:
        j_cls = "accent-bad" if over_temp else "accent-good"
        j_meta = f"峰值 {peak_temp_c:.1f} &deg;C" if peak_temp_c is not None else "热分析检查"
        cards.append(
            f'<div class="kpi-card {j_cls}">'
            '<div class="kpi-label">器件结温（2R 模型）</div>'
            f'<div class="kpi-val">{over_temp} 超温 / {len(data.device_junctions)}</div>'
            f'<div class="meta">{j_meta}</div>'
            "</div>"
        )

    if data.impedance_rows or data.diff_pair_rows:
        si_bad = se_fail + dp_fail
        si_tot = len(data.impedance_rows) + len(data.diff_pair_rows)
        si_cls = "accent-bad" if si_bad else "accent-good"
        cards.append(
            f'<div class="kpi-card {si_cls}">'
            '<div class="kpi-label">阻抗与差分筛查</div>'
            f'<div class="kpi-val">{si_tot - si_bad}/{si_tot} 达标</div>'
            f'<div class="meta">{si_bad} 项超差</div>'
            "</div>"
        )

    nav_links: list[str] = [
        '<a href="#executive-summary-panel">执行摘要</a>',
        '<a href="#heatmap-panel">热力图</a>',
    ]
    if data.comparison is not None:
        nav_links.append('<a href="#before-after-panel">优化对比</a>')
    nav_links.append(f'<a href="#hotspots-panel">热点 ({len(data.hotspots)})</a>')
    if data.device_junctions:
        j_cnt = len(data.device_junctions)
        nav_links.append(f'<a href="#device-junction-panel">器件结温 ({j_cnt})</a>')
    nav_links.append(f'<a href="#via-table-panel">过孔 ({len(data.overloaded_vias)})</a>')
    if data.impedance_rows or data.diff_pair_rows:
        si_n = len(data.impedance_rows) + len(data.diff_pair_rows)
        nav_links.append(f'<a href="#si-impedance-panel">阻抗与差分 ({si_n})</a>')
    nav_links.append('<a href="#modeling-boundary-disclaimer">建模边界</a>')

    highlights_html = (
        f'<div class="meta">{" &bull; ".join(html.escape(h) for h in summary["highlights"])}</div>'
        if summary["highlights"]
        else '<div class="meta">所有筛查项目均在基线允许范围内。</div>'
    )

    nav_html = (
        f'<nav class="report-nav" id="report-nav" aria-label="报告导航">'
        f'{"".join(nav_links)}</nav>'
    )
    v_cls = summary["verdict"]
    v_lbl = html.escape(summary["verdict_label"])
    exec_html = (
        '<section class="panel" id="executive-summary-panel">'
        '<div class="exec-head">'
        '<h2><span class="tier-tag">总览</span> 执行摘要</h2>'
        f'<span class="verdict-pill {v_cls}">{v_lbl}</span>'
        "</div>"
        f"{highlights_html}"
        f'<div class="kpi-grid" style="margin-top:10px;">{"".join(cards)}</div>'
        "</section>"
    )
    return nav_html, exec_html


def _render_comparison_section(comp: BeforeAfterComparison | None) -> str:
    if comp is None:
        return ""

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
    temp_badge = _render_delta_badge(comp.before_peak_temp_c, comp.after_peak_temp_c, "°C")
    j_badge = _render_delta_badge(
        comp.before_peak_j_a_per_mm2, comp.after_peak_j_a_per_mm2, "A/mm²"
    )
    rp_badge = _render_int_delta_badge(
        comp.before_return_crossings, comp.after_return_crossings, "处"
    )

    extra_cards: list[str] = []
    if comp.before_overloaded_vias is not None and comp.after_overloaded_vias is not None:
        via_badge = _render_int_delta_badge(
            comp.before_overloaded_vias, comp.after_overloaded_vias, "个"
        )
        extra_cards.append(
            '<div class="kpi-card">'
            '<div class="kpi-label">过载过孔数</div>'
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
            '<div class="kpi-label">回路压降（电源+地）</div>'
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
        header_badges.append(f'<span class="badge muted">网络：{html.escape(comp.net)}</span>')
    if comp.comparison_mode == "what_if":
        header_badges.append('<span class="badge warn">虚拟方案预演</span>')
    elif comp.comparison_mode:
        header_badges.append('<span class="badge good">变更后复检验证</span>')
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
            f"<td>{html.escape(_patch_kind_label(p.kind))}</td>"
            f"<td>{html.escape(p.net)}</td>"
            f"<td>{html.escape(p.layer)}</td>"
            f'<td><span class="badge {st_cls}">'
            f"{html.escape(_patch_status_label(p.status))}</span></td>"
            f"<td>{html.escape(str(p.new_drc_errors))}</td>"
            f"<td>{html.escape(p.summary)}</td>"
            "</tr>"
        )
    patch_tbody = (
        "".join(patch_rows)
        or '<tr><td colspan="7" class="muted">未执行补丁。</td></tr>'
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
            f"[{html.escape(_patch_kind_label(adv.kind.value))}] {html.escape(adv.net)} "
            f"({html.escape(adv.layer)})"
        )
        reason_label = translate_blocking_reason(adv.blocking_reason)
        advice_items.append(
            "<li>"
            f"<strong>{hdr}</strong> "
            f"@ ({adv.x_mm:.2f}, {adv.y_mm:.2f}) mm &mdash; "
            f"{html.escape(reason_label)}：{html.escape(adv.advice)}"
            "</li>"
        )
    advice_html = (
        f'<ul class="advice-list">{"".join(advice_items)}</ul>'
        if advice_items
        else '<p class="muted">无需降级为人工建议的候选项。</p>'
    )

    return f"""<section class="panel" id="before-after-panel">
  <h2><span class="tier-tag">明细</span> 优化前后对比{header_meta}</h2>
  <div class="kpi-grid">
    <div class="kpi-card">
      <div class="kpi-label">最大直流压降</div>
      <div class="kpi-val">
        {comp.before_max_ir_drop_mv:.2f} &rarr; {comp.after_max_ir_drop_mv:.2f} mV
      </div>
      <div>{ir_badge}</div>
      <div class="delta-bar" title="优化前后压降比值">
        <div class="delta-fill {ir_bar_cls}" style="width:{ir_ratio_pct:.1f}%"></div>
      </div>
    </div>
    <div class="kpi-card">
      <div class="kpi-label">板面峰值温度</div>
      <div class="kpi-val">{before_t} &rarr; {after_t}</div>
      <div>{temp_badge}</div>
    </div>
    <div class="kpi-card">
      <div class="kpi-label">峰值电流密度 |J|</div>
      <div class="kpi-val">{before_j} &rarr; {after_j}</div>
      <div>{j_badge}</div>
    </div>
    <div class="kpi-card">
      <div class="kpi-label">回流路径跨分割</div>
      <div class="kpi-val">{comp.before_return_crossings} &rarr; {comp.after_return_crossings}</div>
      <div>{rp_badge}</div>
    </div>
    {"".join(extra_cards)}
    <div class="kpi-card">
      <div class="kpi-label">补丁执行统计</div>
      <div class="kpi-val">{applied_n} 已应用 / {rolled_n} 已回滚</div>
      <div><span class="badge muted">{downgraded_n} 条降级建议</span></div>
    </div>
  </div>
  <h3>补丁执行台账</h3>
  <div class="table-wrap" tabindex="0" role="region" aria-label="补丁执行台账表格">
    <table>
      <thead>
        <tr>
          <th>补丁编号</th><th>类型</th><th>网络</th><th>铜层</th>
          <th>状态</th><th>新增 DRC 错误</th><th>摘要</th>
        </tr>
      </thead>
      <tbody>{patch_tbody}</tbody>
    </table>
  </div>
  <h3>降级工程建议（空间受限候选）</h3>
  {advice_html}
</section>"""


def _render_hotspot_table(hotspots: Sequence[HotspotEntry]) -> str:
    sorted_hs = _sorted_hotspots(hotspots)
    rows = []
    for hs in sorted_hs:
        label = html.escape(f"#{hs.rank} {hs.net} ({hs.value:.2f} {hs.unit})", quote=True)
        rows.append(
            f'<tr class="locatable" tabindex="0" '
            f'data-locate-layer="{html.escape(hs.layer, quote=True)}" '
            f'data-locate-x="{_q0(hs.x_mm, PREC_MM)}" data-locate-y="{_q0(hs.y_mm, PREC_MM)}" '
            f'data-locate-label="{label}">'
            f"<td>#{html.escape(str(hs.rank))}</td>"
            f"<td>{html.escape(_hotspot_category_label(hs.category))}</td>"
            f"<td><code>{html.escape(hs.net)}</code></td>"
            f"<td>{html.escape(hs.layer)}</td>"
            f"<td>({hs.x_mm:.2f}, {hs.y_mm:.2f})</td>"
            f"<td><strong>{hs.value:.3f}</strong> {html.escape(hs.unit)}</td>"
            f"<td>{html.escape(hs.note)}</td>"
            "</tr>"
        )
    body = "".join(rows) or '<tr><td colspan="7" class="muted">未发现热点。</td></tr>'
    tools = (
        '<div class="table-tools" data-filter-table="hotspots-table">'
        '<input class="table-search" type="search" '
        'aria-label="按网络、铜层或备注筛选热点" '
        'placeholder="按网络、铜层或备注筛选热点..." />'
        f'<span class="meta" data-filter-count>{len(sorted_hs)} / {len(sorted_hs)} 行</span>'
        '<span class="meta">&bull; 点击任意行或按 Enter 键即可在热力图中定位</span>'
        "</div>"
        if sorted_hs
        else ""
    )
    return f"""<section class="panel" id="hotspots-panel">
  <h2><span class="tier-tag">明细</span> 电热与回流路径热点排行</h2>
  {tools}
  <div class="table-wrap" tabindex="0" role="region" aria-label="电热与回流路径热点排行表格">
    <table id="hotspots-table">
      <thead>
        <tr>
          <th>排名</th><th>类别</th><th>网络</th><th>铜层</th>
          <th>坐标 (mm)</th><th>峰值指标</th><th>备注</th>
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
            r.junction_temp_c is None,
            -float(r.junction_temp_c if r.junction_temp_c is not None else r.board_temp_c),
            r.refdes,
        ),
    )
    rows: list[str] = []
    over_count = sum(1 for r in sorted_rows if r.junction_temp_c is not None and r.over_temp)
    unevaluated = sum(r.junction_temp_c is None or r.tj_max_c is None for r in sorted_rows)
    for r in sorted_rows:
        if r.junction_temp_c is None:
            badge = '<span class="badge warn">仅板温</span>'
            row_cls = "row-unknown"
        elif r.tj_max_c is None:
            badge = '<span class="badge warn">无限值</span>'
            row_cls = "row-unknown"
        elif r.over_temp:
            badge = '<span class="badge bad">超温</span>'
            row_cls = "row-fail"
        elif r.margin_c is not None and r.margin_c < 15.0:
            badge = '<span class="badge warn">裕量偏低</span>'
            row_cls = "row-fail"
        else:
            badge = '<span class="badge good">正常</span>'
            row_cls = "row-pass"
        tj_max_str = f"{r.tj_max_c:.1f} &deg;C" if r.tj_max_c is not None else "N/A"
        margin_str = (
            f"{r.margin_c:+.1f} &deg;C"
            if r.junction_temp_c is not None and r.margin_c is not None else "N/A"
        )
        junction_str = f"{r.junction_temp_c:.1f} &deg;C" if r.junction_temp_c is not None else "N/A"
        case_top_str = (
            f"{r.case_top_temp_c:.1f} &deg;C" if r.case_top_temp_c is not None else "N/A"
        )
        board_pct = max(0.0, min(100.0, float(r.heat_to_board_ratio) * 100.0))
        top_pct = max(0.0, 100.0 - board_pct)
        split_str = (
            f"{board_pct:.0f}% / {top_pct:.0f}% "
            f"({r.heat_to_board_w:.2f}W / {r.heat_to_top_w:.2f}W)"
        )
        path_parts: list[str] = []
        if r.network_topology == "epad_leads" and (
            r.heat_to_epad_w is not None or r.heat_to_leads_w is not None
        ):
            if r.heat_to_epad_w is not None:
                path_parts.append(f"EPAD {r.heat_to_epad_w:.2f}W")
            if r.heat_to_leads_w is not None:
                path_parts.append(f"引脚 {r.heat_to_leads_w:.2f}W")
        elif r.network_topology == "bga" and (
            r.heat_to_balls_inner_w is not None or r.heat_to_balls_outer_w is not None
        ):
            if r.heat_to_balls_inner_w is not None:
                path_parts.append(f"内球 {r.heat_to_balls_inner_w:.2f}W")
            if r.heat_to_balls_outer_w is not None:
                path_parts.append(f"外球 {r.heat_to_balls_outer_w:.2f}W")
        elif r.network_topology == "leaded" and r.heat_to_leads_w is not None:
            path_parts.append(f"引脚 {r.heat_to_leads_w:.2f}W")
        if path_parts:
            split_str += f"<br/><small>{html.escape(' / '.join(path_parts))}</small>"
        psi_parts: list[str] = []
        if r.psi_jt_implied_c_per_w is not None:
            spec_jt = (
                f" (手册 {r.psi_jt_spec_c_per_w:.2f})"
                if r.psi_jt_spec_c_per_w is not None
                else ""
            )
            psi_parts.append(f"&Psi;<sub>JT</sub> {r.psi_jt_implied_c_per_w:.2f}{spec_jt}")
        if r.psi_jb_implied_c_per_w is not None:
            spec_jb = (
                f" (手册 {r.psi_jb_spec_c_per_w:.2f})"
                if r.psi_jb_spec_c_per_w is not None
                else ""
            )
            psi_parts.append(f"&Psi;<sub>JB</sub> {r.psi_jb_implied_c_per_w:.2f}{spec_jb}")
        psi_str = " / ".join(psi_parts) + " K/W" if psi_parts else "N/A"
        rows.append(
            f'<tr class="{row_cls}">'
            f"<td><code>{html.escape(r.refdes)}</code></td>"
            f"<td>{html.escape(r.layer)}</td>"
            f"<td>{r.power_w:.3f} W</td>"
            f"<td>{r.board_temp_c:.1f} &deg;C</td>"
            f"<td><strong>{junction_str}</strong></td>"
            f"<td>{case_top_str}</td>"
            f"<td>{tj_max_str}</td>"
            f"<td>{margin_str}</td>"
            f"<td>{split_str}</td>"
            f"<td>{psi_str}</td>"
            f"<td>{html.escape(_device_model_label(r.model_kind, r.network_topology))}</td>"
            f"<td>{badge}</td>"
            "</tr>"
        )
    summary_badge = ""
    if over_count:
        summary_badge += f'<span class="badge bad">{over_count} 项超温</span>'
    if unevaluated:
        summary_badge += f'<span class="badge warn">{unevaluated} 项未评估结温</span>'
    if not summary_badge:
        summary_badge = '<span class="badge good">全部满足 Tj,max</span>'
    return f"""<section class="panel" id="device-junction-panel">
  <h2>
    <span class="tier-tag">明细</span>
    器件结温分析（双热阻模型） {summary_badge}
  </h2>
  <div class="table-tools" data-filter-table="device-junction-table">
    <input
      class="table-search"
      type="search"
      aria-label="按位号或铜层筛选器件"
      placeholder="按位号或铜层筛选器件..."
    />
    <label class="meta"><input type="checkbox" data-fail-only /> 仅看超温 / 低裕量</label>
    <span class="meta" data-filter-count>{len(sorted_rows)} / {len(sorted_rows)} 行</span>
  </div>
  <div class="table-wrap" tabindex="0" role="region" aria-label="器件结温分析表格">
    <table id="device-junction-table">
      <thead>
        <tr>
          <th>位号</th><th>铜层</th><th>功耗</th><th>板面温度</th>
          <th>估算结温 T<sub>j</sub></th><th>顶壳温度 T<sub>c,top</sub></th><th>T<sub>j,max</sub></th><th>裕量</th>
          <th>板底 / 顶面及分路热流</th><th>等效 &Psi;<sub>JT</sub> / &Psi;<sub>JB</sub></th>
          <th>网络拓扑 / 模型</th><th>状态</th>
        </tr>
      </thead>
      <tbody>{"".join(rows)}</tbody>
    </table>
  </div>
</section>"""


def _render_via_table(vias: Sequence[ViaTableRow]) -> str:
    sorted_v = _sorted_vias(vias)
    rows = []
    for v in sorted_v:
        st_cls = (
            "bad" if v.status == "overloaded" else ("warn" if v.status == "warning" else "good")
        )
        via_cls = "row-fail" if v.status in {"overloaded", "warning"} else "row-pass"
        row_cls = f"locatable {via_cls}"
        dt_str = f"{v.temp_rise_c:.1f} &deg;C" if v.temp_rise_c is not None else "N/A"
        label = html.escape(f"过孔 {v.net} ({v.utilization_ratio * 100.0:.0f}%)", quote=True)
        rows.append(
            f'<tr class="{row_cls}" tabindex="0" '
            f'data-locate-layer="{html.escape(v.start_layer, quote=True)}" '
            f'data-locate-x="{_q0(v.x_mm, PREC_MM)}" data-locate-y="{_q0(v.y_mm, PREC_MM)}" '
            f'data-locate-label="{label}">'
            f"<td><code>{html.escape(v.net)}</code></td>"
            f"<td>({v.x_mm:.2f}, {v.y_mm:.2f})</td>"
            f"<td>{html.escape(v.start_layer)} &rarr; {html.escape(v.end_layer)}</td>"
            f"<td>{v.current_a:.3f} A</td>"
            f"<td>{v.utilization_ratio * 100.0:.1f}%</td>"
            f"<td>{dt_str}</td>"
            f'<td><span class="badge {st_cls}">'
            f"{html.escape(_via_status_label(v.status))}</span></td>"
            f"<td>{html.escape(v.recommendation)}</td>"
            "</tr>"
        )
    body = (
        "".join(rows)
        or '<tr><td colspan="8" class="muted">未发现过载过孔。</td></tr>'
    )
    tools = (
        '<div class="table-tools" data-filter-table="via-assessment-table">'
        '<input class="table-search" type="search" '
        'aria-label="按网络或层跨度筛选过孔" '
        'placeholder="按网络或层跨度筛选过孔..." />'
        '<label class="meta">'
        '<input type="checkbox" data-fail-only /> 仅看警告 / 过载'
        "</label>"
        f'<span class="meta" data-filter-count>{len(sorted_v)} / {len(sorted_v)} 行</span>'
        "</div>"
        if sorted_v
        else ""
    )
    return f"""<section class="panel" id="via-table-panel">
  <h2><span class="tier-tag">明细</span> 过载过孔评估</h2>
  {tools}
  <div class="table-wrap" tabindex="0" role="region" aria-label="过载过孔评估表格">
    <table id="via-assessment-table">
      <thead>
        <tr>
          <th>网络</th><th>坐标 (mm)</th><th>层跨度</th><th>电流</th>
          <th>负载率</th><th>估算温升 &Delta;T</th><th>状态</th><th>建议</th>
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
    roi_keys = {
        "roi_count",
        "interface_size",
        "interface_residual_a",
        "coarse_sink_drop_mv",
        "coupled_sink_drop_mv",
    }
    if isinstance(roi, dict) and roi_keys <= set(roi):
        items.append(
            f"耦合区域：{int(roi['roi_count'])} · "
            f"接口未知量：{int(roi['interface_size'])} · "
            f"电流残差：{float(roi['interface_residual_a']):.3g} A · "
            f"平均负载压降：{float(roi['coarse_sink_drop_mv']):.5g} → "
            f"{float(roi['coupled_sink_drop_mv']):.5g} mV"
        )
    calibration = summary.get("contact_calibration")
    cal_keys = {"via_contacts", "port_contacts", "native_fallbacks"}
    if isinstance(calibration, dict) and cal_keys <= set(calibration):
        items.append(
            f"已校准过孔接触：{int(calibration['via_contacts'])} · "
            f"已校准端口：{int(calibration['port_contacts'])} · "
            f"原生回退：{int(calibration['native_fallbacks'])}"
        )
    if not items:
        return ""
    body = "".join(f"<p>{html.escape(item)}</p>" for item in items)
    return f'<section class="panel" id="adaptive-dc"><h2>直流场求解诊断</h2>{body}</section>'


def _render_parse_warnings_banner(warnings: Sequence[str]) -> str:
    items = [str(w) for w in warnings if str(w).strip()]
    if not items:
        return ""
    lis = "".join(f"<li>{html.escape(w)}</li>" for w in items)
    return (
        '<section class="panel parse-warnings" id="parse-warnings-panel">'
        "<details open>"
        "<summary><strong>解析告警</strong> "
        f'<span class="badge warn">{len(items)}</span> '
        '<span class="muted">板卡导入阶段产生告警，采信结果前请先复核'
        "（例如铺铜单位歧义、未填充铜皮区域）。</span>"
        "</summary>"
        f'<ul class="warn-list">{lis}</ul>'
        "</details>"
        "</section>"
    )


def _deviation_badge(deviation_pct: float, passed: bool) -> str:
    cls = "good" if passed else "bad"
    label = "通过" if passed else "超差"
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
            f"<td>{html.escape(_topology_label(r.topology))}</td>"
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
        '<tr><td colspan="10" class="muted">未检测到单端受控阻抗网络。</td></tr>'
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
        '<tr><td colspan="9" class="muted">未检测到差分对。</td></tr>'
    )

    se_tally_cls = "bad" if se_fail else "good"
    dp_tally_cls = "bad" if dp_fail else "good"
    se_n = len(impedance_rows)
    dp_n = len(diff_pair_rows)
    def _sort_th(kind: str, label: str) -> str:
        return (
            f'<th data-sort="{kind}" aria-sort="none">'
            f'<button type="button" class="sort-btn">{label}</button></th>'
        )

    se_headers = "".join(
        _sort_th(k, lbl)
        for k, lbl in (
            ("text", "网络"),
            ("text", "铜层"),
            ("text", "拓扑"),
            ("num", "线宽 (mm)"),
            ("num", "Z0 / 目标值"),
            ("num", "偏差"),
            ("num", "最大阶跃"),
            ("num", "长度"),
            ("num", "时延"),
            ("text", "备注"),
        )
    )
    dp_headers = "".join(
        _sort_th(k, lbl)
        for k, lbl in (
            ("text", "差分对"),
            ("text", "P / N 网络"),
            ("text", "铜层"),
            ("num", "线宽 / 间距 (mm)"),
            ("num", "Zdiff / 目标值"),
            ("num", "偏差"),
            ("num", "长度偏差"),
            ("num", "时延偏差"),
            ("text", "备注"),
        )
    )

    se_tools = (
        '<div class="table-tools" data-filter-table="si-impedance-table">'
        '<input class="table-search" type="search" '
        'aria-label="筛选单端网络" '
        'placeholder="筛选单端网络..." />'
        '<label class="meta"><input type="checkbox" data-fail-only /> 仅看超差项</label>'
        f'<span class="meta" data-filter-count>{se_n} / {se_n} 行</span>'
        "</div>"
        if se_n
        else ""
    )
    dp_tools = (
        '<div class="table-tools" data-filter-table="si-diffpair-table">'
        '<input class="table-search" type="search" '
        'aria-label="筛选差分对" '
        'placeholder="筛选差分对..." />'
        '<label class="meta"><input type="checkbox" data-fail-only /> 仅看超差项</label>'
        f'<span class="meta" data-filter-count>{dp_n} / {dp_n} 行</span>'
        "</div>"
        if dp_n
        else ""
    )

    return f"""<section class="panel" id="si-impedance-panel">
  <h2>
    <span class="tier-tag">明细</span>
    高速阻抗与差分等长预检
  </h2>
  <p class="meta">
    基于二维截面解析模型（微带线 / 带状线）进行布线前快速筛查；点击任意列标题可排序。
    <span class="badge {se_tally_cls}">单端：{se_n - se_fail}/{se_n} 通过</span>
    <span class="badge {dp_tally_cls}">差分对：{dp_n - dp_fail}/{dp_n} 通过</span>
  </p>
  <h3>单端阻抗 Z0</h3>
  {se_tools}
  <div class="table-wrap" tabindex="0" role="region" aria-label="单端阻抗 Z0 表格">
    <table class="si-sortable" id="si-impedance-table">
      <thead>
        <tr>{se_headers}</tr>
      </thead>
      <tbody>{se_body}</tbody>
    </table>
  </div>
  <h3>差分对 Zdiff 与等长偏差</h3>
  {dp_tools}
  <div class="table-wrap" tabindex="0" role="region" aria-label="差分对 Zdiff 与等长偏差表格">
    <table class="si-sortable" id="si-diffpair-table">
      <thead>
        <tr>{dp_headers}</tr>
      </thead>
      <tbody>{dp_body}</tbody>
    </table>
  </div>
</section>"""


def _json_for_script_tag(obj: Any, *, already_sanitized: bool = False) -> str:
    """Serialize JSON safely for inline embedding inside an HTML `<script>` element."""
    return (
        dumps_canonical(obj, already_sanitized=already_sanitized)
        .replace("<", "\\u003c")
        .replace(">", "\\u003e")
        .replace("&", "\\u0026")
        .replace("\u2028", "\\u2028")
        .replace("\u2029", "\\u2029")
    )


def render_interactive_html_report(
    data: HtmlReportData,
    out_path: Path | None = None,
) -> str:
    """Render a self-contained offline interactive HTML heatmap report string.

    If `out_path` is provided, writes the UTF-8 HTML document to disk as well.
    """
    payload_json = _json_for_script_tag(_build_embedded_payload(data), already_sanitized=True)
    wm_payload = build_auto_watermark_payload(
        surface="html_report",
        carrier="screen_tile",
        build_stamp=__version__,
    )
    board_title = html.escape(data.board_name)
    disclaimer_clean = strip_text_watermark(data.modeling_disclaimer)
    disclaimer_html = html.escape(disclaimer_clean)
    if wm_payload is not None and disclaimer_clean.strip():
        disclaimer_html += encode_zero_width_token(wm_payload)
    nav_html, exec_summary_html = _render_executive_summary(data)
    comparison_html = _render_comparison_section(data.comparison)
    hotspots_html = _render_hotspot_table(data.hotspots)
    device_junctions_html = _render_device_junction_table(data.device_junctions)
    vias_html = _render_via_table(data.overloaded_vias)
    parse_warnings_html = _render_parse_warnings_banner(data.parse_warnings)
    si_html = _render_si_section(data.impedance_rows, data.diff_pair_rows)

    doc = f"""<!doctype html>
<html lang="zh-CN" data-theme="dark">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>EprjPhys 交互式预检报告 &mdash; {board_title}</title>
  <style>{HTML_REPORT_CSS}</style>
</head>
<body>
  <header class="report-header">
    <div>
      <h1>EprjPhys 交互式预检报告：{board_title}</h1>
      <div class="meta">
        离线单文件报告 &bull; 坐标系：Y 轴向上 &bull; 环境温度 {data.ambient_temp_c:.1f} &deg;C
      </div>
    </div>
    <div class="header-actions">
      <button
        type="button"
        class="ctrl-btn"
        id="btn-theme-toggle"
        aria-pressed="false"
      >浅色主题</button>
      <button type="button" class="ctrl-btn" id="btn-print-report">打印 / PDF</button>
    </div>
  </header>

  {nav_html}
  <main id="report-main">
  {parse_warnings_html}
  {exec_summary_html}
  {_render_adaptive_dc(data.adaptive_dc)}

  <section class="panel" id="heatmap-panel">
    <h2>
      <span class="tier-tag">定位</span>
      交互式铜层热力图与回流路径检查
    </h2>
    <div class="toolbar">
      <div class="tab-group" id="layer-tabs" role="group" aria-label="铜层">
        <span class="tab-label" aria-hidden="true">铜层：</span>
      </div>
      <div class="tab-group" id="mode-tabs" role="group" aria-label="视图模式">
        <span class="tab-label" aria-hidden="true">视图模式：</span>
      </div>
      <div class="overlay-toggles">
        <label><input type="checkbox" id="tog-hotspots" checked /> 热点</label>
        <label><input type="checkbox" id="tog-splits" checked /> 跨分割</label>
        <label><input type="checkbox" id="tog-patch-vias" checked /> 补丁过孔</label>
      </div>
    </div>
    <div class="canvas-stage">
      <div class="canvas-wrap">
        <canvas
          id="heatmap-canvas"
          width="760"
          height="460"
          tabindex="0"
          role="img"
          aria-label="交互式 PCB 物理场热力图"
        ></canvas>
        <div class="canvas-footer">
          <span>
            滚轮或 +/- 缩放 &bull; 拖拽或方向键平移 &bull; 双击或按 0 重置
          </span>
          <div class="tab-group">
            <span class="meta" id="zoom-readout">1.0x</span>
            <button
              type="button"
              class="ctrl-btn"
              id="btn-zoom-out"
              aria-label="缩小"
            >-</button>
            <button
              type="button"
              class="ctrl-btn"
              id="btn-zoom-in"
              aria-label="放大"
            >+</button>
            <button type="button" class="ctrl-btn" id="btn-zoom-reset">重置视图</button>
          </div>
        </div>
      </div>
      <aside class="side-box">
        <div class="tab-label">悬停读数</div>
        <div class="readout-row"><span>铜层</span><strong id="ro-layer">-</strong></div>
        <div class="readout-row"><span>模式</span><strong id="ro-mode">-</strong></div>
        <div class="readout-row"><span>X (mm)</span><strong id="ro-x">-</strong></div>
        <div class="readout-row"><span>Y (mm)</span><strong id="ro-y">-</strong></div>
        <div class="readout-row"><span>数值</span><strong id="ro-val">-</strong></div>
        <div id="scalar-legend">
          <div class="colorbar"></div>
          <div class="cb-labels">
            <span id="cb-min">0</span><span id="cb-unit">mV</span><span id="cb-max">1</span>
          </div>
        </div>
        <div id="split-legend" class="split-legend" hidden>
          <div class="split-legend-row">
            <span class="split-legend-items">
              <span class="split-legend-item">
                <span class="split-swatch split-swatch-line" aria-hidden="true"></span>跨分割线段
              </span>
              <span class="split-legend-item">
                <span class="split-swatch split-swatch-via" aria-hidden="true"></span>建议缝合过孔
              </span>
            </span>
            <strong id="split-count">0 处</strong>
          </div>
        </div>
        <p class="meta" id="ro-note" role="status" aria-live="polite" style="margin-top:10px;">
          将鼠标移至板卡画布上方，或使用方向键、+/- 与 0 键查看坐标与物理场数值。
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
    <h2>建模边界与适用范围声明</h2>
    <div class="disclaimer">{disclaimer_html}</div>
  </section>
  </main>

  {_WM_SPEC_MARKER}
  <script id="eprjphys-data" type="application/json">{payload_json}</script>
  <script>
    {_WM_BOOTSTRAP_MARKER}
    {HTML_REPORT_APP_JS}
  </script>
</body>
</html>
"""
    if wm_payload is not None:
        doc = embed_html_watermark(
            doc,
            wm_payload,
            inject_overlay=True,
            inject_copy_guard=is_clipboard_watermark_enabled(),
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
    else:
        doc = doc.replace(f"  {_WM_SPEC_MARKER}\n", "").replace(_WM_SPEC_MARKER, "")
        doc = doc.replace(f"    {_WM_BOOTSTRAP_MARKER}\n", "").replace(_WM_BOOTSTRAP_MARKER, "")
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
    from eprjphys.report.html_shell import render_html_shell
    from eprjphys.report.stitch_canvas import STITCH_CANVAS_JS

    data = _json_for_script_tag({**report, "preview": preview})
    styles = (
        EDS_TOKENS_CSS
        + """
*,*::before,*::after{box-sizing:border-box}
body{background:var(--bg-dialog);color:var(--text-primary);font:var(--fs-section) var(--font-ui);
max-width:1180px;margin:auto;padding:var(--sp-6);font-variant-numeric:tabular-nums}
header{margin-bottom:var(--sp-4)}
h1{margin:0 0 var(--sp-2);font-size:var(--fs-display)}
#summary{margin:0;color:var(--text-secondary)}
.toolbar,.legend{display:flex;gap:var(--sp-4);align-items:center;
flex-wrap:wrap;padding:var(--sp-3);background:var(--bg-recessed)}
select{font:inherit;padding:var(--sp-1);background:var(--bg-control);color:inherit;max-width:100%}
canvas{width:100%;display:block;background:var(--pcb-bg);max-height:65vh;object-fit:contain}
.heat-scale{display:inline-block;background:var(--heat-gradient);width:160px;height:12px;vertical-align:middle}
output{margin-left:auto}table{width:100%;border-collapse:collapse}
td,th{text-align:left;padding:var(--sp-2);border-bottom:1px solid var(--border-seam)}
"""
    )
    header_html = '<h1>回流距离与铺铜覆盖</h1><p id="summary"></p>'
    main_html = """<section id="preview" hidden>
<h2>虚拟方案预览</h2><p id="forecast"></p>
<div id="switches" class="toolbar">原板热力图上叠加</div>
</section>
<div class="toolbar"><label>网络与铜层　<select id="plane"></select></label>
<span id="target"></span>
<label><input type="checkbox" id="fit">放大所选铜皮</label>
<output id="probe" aria-live="polite"></output></div>
<canvas id="field" role="img" tabindex="0" aria-label="回流距离与铺铜覆盖热力图"></canvas>
<div class="legend">近 <span class="heat-scale" aria-hidden="true"></span> 远　紫色斜纹为无回流路径　
灰色斜纹为不可缝合　粉色圆环为未服务换层孔
</div>
<p id="warnings"></p>
<section id="details" hidden>
<h2>剪枝前物理试算</h2>
<div class="table-wrap"><table><thead><tr><th>对象</th><th>指标</th><th>原值</th><th>预计值</th><th>减少量</th>
</tr></thead><tbody id="benefit"></tbody></table></div></section>
<section id="obstacles" hidden>
<h2>阻塞点</h2><div class="table-wrap"><table><thead><tr><th>网络</th><th>位置 mm</th>
<th>步骤</th><th>原因</th></tr></thead><tbody id="spots"></tbody></table></div></section>
<h2>各层覆盖率</h2>
<div class="table-wrap"><table><thead><tr><th>网络</th><th>铜层</th><th>可缝合区覆盖率</th>
<th>待补孔 mm²</th><th>不可缝合 mm²</th></tr></thead><tbody id="layers"></tbody></table></div>
<h2>未服务换层端</h2><div class="table-wrap"><table><thead><tr><th>网络</th><th>位置 mm</th>
<th>信号层</th><th>参考地</th><th>距离 mm</th></tr></thead><tbody id="ends"></tbody></table></div>"""
    script = (
        STITCH_CANVAS_JS
        + "const report="
        + data
        + """;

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
let view, cursor=null;
function setProbe(text){
  const out=el('probe');
  if(out.textContent!==text) out.textContent=text;
}
function formatProbe(m,x,y){
  const [ox,oy]=m.origin_mm;
  const xmm=ox+(x+0.5)*m.dx_mm, ymm=oy+(y+0.5)*m.dx_mm;
  const u=StitchCanvas.decode(m).pixels.getUint16(2*(m.nx*y+x),true);
  const status=u===65535?'无铜':u===65534?'不可达':u===65533?'不可缝合':
    (u/100).toFixed(2)+' mm · '+(u/100>m.target_mm?'超距':'达标');
  return '('+xmm.toFixed(2)+', '+ymm.toFixed(2)+') mm · '+status;
}
function drawCrosshair(){
  if(!cursor||!view)return;
  const ctx=canvas.getContext('2d');
  if(!ctx)return;
  const px=(cursor.x+0.5-view.x0)*view.scale;
  const py=canvas.height-(cursor.y+0.5-view.y0)*view.scale;
  const arm=Math.max(12,Math.min(28,Math.min(canvas.width,canvas.height)*0.04));
  const r=Math.max(4,arm*0.35);
  ctx.save();
  for(const [color,width] of [['#000000',4],['#ffffff',2]]){
    ctx.strokeStyle=color;ctx.lineWidth=width;
    ctx.beginPath();
    ctx.moveTo(px-arm,py);ctx.lineTo(px+arm,py);
    ctx.moveTo(px,py-arm);ctx.lineTo(px,py+arm);
    ctx.stroke();
    ctx.beginPath();
    ctx.arc(px,py,r,0,2*Math.PI);
    ctx.stroke();
  }
  ctx.restore();
}
function draw(){
  const m=report.maps[select.selectedIndex];
  if(!m){
    el('target').textContent='没有可显示的参考面或多层铺铜';
    canvas.hidden=true;
    canvas.setAttribute('aria-label','没有可显示的参考面或多层铺铜');
    return;
  }
  canvas.hidden=false;
  const kindLabel=m.kind==='return_distance_mm'?'回流测地距离':'铺铜缝合覆盖';
  canvas.setAttribute('aria-label',
    kindLabel+'热力图 · '+m.net+' / '+m.layer+'，方向键移动探针，Shift+方向键步进10格，Home居中');
  const b=el('fit').checked && StitchCanvas.decode(m).bounds;
  const pad=Math.ceil(0.8/m.dx_mm);
  const [x0,y0,x1,y1]=b?[b[0]-pad,b[1]-pad,b[2]+pad,b[3]+pad]:[0,0,m.nx,m.ny];
  const w=Math.max(1,x1-x0),h=Math.max(1,y1-y0);
  const scale=Math.min(1800/w,1200/h);
  view={x0,y0,w,h,scale};
  canvas.width=Math.max(1,Math.round(w*scale));canvas.height=Math.max(1,Math.round(h*scale));
  el('target').textContent='阈值 '+m.target_mm.toFixed(2)+' mm';
  const [ox,oy]=m.origin_mm;
  const overlay=plan&&{patches:plan.patches.filter(p=>visible.has(step(p))),
    blocked:plan.blocked.filter(b=>visible.has(b.step))};
  StitchCanvas.draw(canvas,report,m,(x,y)=>[((x-ox)/m.dx_mm-x0)*scale,
    canvas.height-((y-oy)/m.dx_mm-y0)*scale],overlay);
  if(cursor&&cursor.x>=0&&cursor.y>=0&&cursor.x<m.nx&&cursor.y<m.ny) drawCrosshair();
}
canvas.onmousemove=ev=>{
  const m=report.maps[select.selectedIndex];
  if(!m||!view)return;
  const {x0,y0,w,h}=view;
  const r=canvas.getBoundingClientRect(),s=Math.min(r.width/w,r.height/h);
  const x=Math.floor((ev.clientX-r.left-r.width/2)/s+w/2+x0);
  const y=Math.floor((r.top+r.height/2-ev.clientY)/s+h/2+y0);
  if(x<0||y<0||x>=m.nx||y>=m.ny){setProbe('');return;}
  setProbe(formatProbe(m,x,y));
};
canvas.onkeydown=ev=>{
  const m=report.maps[select.selectedIndex];
  if(!m||!view)return;
  const key=ev.key;
  if(!['ArrowLeft','ArrowRight','ArrowUp','ArrowDown','Home'].includes(key))return;
  ev.preventDefault();
  const clamp=(v,lo,hi)=>Math.max(lo,Math.min(hi,v));
  const cx=clamp(Math.floor(view.x0+view.w/2),0,m.nx-1);
  const cy=clamp(Math.floor(view.y0+view.h/2),0,m.ny-1);
  if(key==='Home'){
    cursor={x:cx,y:cy};
  }else{
    const base=cursor||{x:cx,y:cy};
    const delta=ev.shiftKey?10:1;
    const dx=key==='ArrowRight'?delta:key==='ArrowLeft'?-delta:0;
    const dy=key==='ArrowUp'?delta:key==='ArrowDown'?-delta:0;
    cursor={x:clamp(base.x+dx,0,m.nx-1),y:clamp(base.y+dy,0,m.ny-1)};
  }
  draw();
  setProbe(formatProbe(m,cursor.x,cursor.y));
};
select.onchange=()=>{cursor=null;setProbe('');draw();};
el('fit').onchange=draw;draw();
"""
    )
    doc = render_html_shell(
        title="回流距离与铺铜覆盖 · EprjPhys",
        styles=styles,
        header_html=header_html,
        main_html=main_html,
        script=script,
    )
    return maybe_embed_html_watermark(doc, surface="html_report", build_stamp=__version__)
