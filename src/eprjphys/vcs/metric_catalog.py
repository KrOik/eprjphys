"""Unified QoR / ledger metric catalog (single source of metric semantics).

Every physics or QoR number the UI shows is described here once: its Chinese and
English label, unit, *quality polarity* (is a larger value better, worse, or merely
different?), whether it is an absolute value or a delta (``Tmax`` vs ``ΔT``), and
whether it is measured on a single net or the whole board.

The catalog separates the *change* channel ("the value moved") from the *quality*
channel ("the design got better or worse"): a component count going up by one is
a change but never a regression, so counts are ``neutral``.

Also hosts :func:`conditions_hash`, the canonical fingerprint of solver operating
conditions (current, voltage, ambient, mesh) used by provenance chips and by the
ledger so trend charts can break their lines when conditions change.
"""

from __future__ import annotations

import hashlib
import json
import math
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from typing import Any, Literal

__all__ = [
    "CATALOG",
    "CATALOG_SCHEMA_VERSION",
    "METRIC_ALIASES",
    "MetricSpec",
    "Polarity",
    "QualityDirection",
    "catalog_as_dict",
    "conditions_hash",
    "get_spec",
    "quality_direction",
]

CATALOG_SCHEMA_VERSION: str = "eprjphys.metric_catalog/v1"

Polarity = Literal["lower_better", "higher_better", "neutral"]
MetricKind = Literal["absolute", "delta"]
MetricScope = Literal["net", "board"]
QualityDirection = Literal["improved", "degraded", "neutral"]


@dataclass(frozen=True, slots=True)
class MetricSpec:
    """Semantic description of one QoR / ledger metric."""

    key: str
    label_zh: str
    unit: str
    polarity: Polarity
    kind: MetricKind
    scope: MetricScope
    digits: int = 0
    label_en: str = ""
    condition_sensitive: bool = False

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _m(
    key: str,
    label_zh: str,
    label_en: str,
    unit: str,
    polarity: Polarity,
    *,
    kind: MetricKind = "absolute",
    scope: MetricScope = "board",
    digits: int = 0,
    condition_sensitive: bool = False,
) -> MetricSpec:
    return MetricSpec(
        key=key,
        label_zh=label_zh,
        unit=unit,
        polarity=polarity,
        kind=kind,
        scope=scope,
        digits=digits,
        label_en=label_en,
        condition_sensitive=condition_sensitive,
    )


_SPECS: tuple[MetricSpec, ...] = (
    _m(
        "pdn_worst_z_margin_db",
        "最小阻抗裕量",
        "Worst PDN mask margin",
        "dB",
        "higher_better",
        digits=3,
        condition_sensitive=True,
    ),
    _m(
        "pdn_transient_undershoot_mv",
        "阶跃最大跌落",
        "Transient undershoot",
        "mV",
        "lower_better",
        digits=3,
        condition_sensitive=True,
    ),
    _m(
        "switcher_victim_margin_pct",
        "串扰最小裕量",
        "Worst receiver margin",
        "%",
        "higher_better",
        digits=3,
        condition_sensitive=True,
    ),
    _m(
        "tolerance_stack_worst_margin_mv",
        "容差最小裕量",
        "Worst voltage tolerance margin",
        "mV",
        "higher_better",
        digits=3,
        condition_sensitive=True,
    ),
    # --- IR drop / PDN -------------------------------------------------------
    _m(
        "worst_ir_drop_mv",
        "最大压降",
        "Worst IR Drop",
        "mV",
        "lower_better",
        digits=3,
        condition_sensitive=True,
    ),
    _m(
        "worst_max_drop_mv",
        "最大压降",
        "Worst IR Drop",
        "mV",
        "lower_better",
        digits=3,
        condition_sensitive=True,
    ),
    _m(
        "max_drop_mv",
        "最大压降",
        "Max IR Drop",
        "mV",
        "lower_better",
        scope="net",
        digits=3,
        condition_sensitive=True,
    ),
    _m(
        "min_voltage_v",
        "最低电压",
        "Min Voltage",
        "V",
        "higher_better",
        scope="net",
        digits=4,
        condition_sensitive=True,
    ),
    _m(
        "peak_j_a_per_mm2",
        "峰值电流密度",
        "Peak Current Density",
        "A/mm²",
        "lower_better",
        scope="net",
        digits=3,
        condition_sensitive=True,
    ),
    # --- Thermal: absolute Tmax vs delta ΔT are distinct concepts ------------
    _m(
        "worst_temp_rise_c",
        "最大温升 ΔT",
        "Max Temp Rise ΔT",
        "K",
        "lower_better",
        kind="delta",
        digits=2,
        condition_sensitive=True,
    ),
    _m(
        "peak_temp_rise_c",
        "温升 ΔT",
        "Temp Rise ΔT",
        "K",
        "lower_better",
        kind="delta",
        scope="net",
        digits=2,
        condition_sensitive=True,
    ),
    _m(
        "peak_temp_c",
        "Tmax",
        "Tmax",
        "°C",
        "lower_better",
        scope="net",
        digits=2,
        condition_sensitive=True,
    ),
    _m(
        "worst_peak_temp_c",
        "Tmax",
        "Tmax",
        "°C",
        "lower_better",
        digits=2,
        condition_sensitive=True,
    ),
    # --- Vias / return path / SI ------------------------------------------
    _m(
        "total_overloaded_vias",
        "过载过孔",
        "Overloaded Vias",
        "",
        "lower_better",
        condition_sensitive=True,
    ),
    _m(
        "overloaded_vias_count",
        "过载过孔",
        "Overloaded Vias",
        "",
        "lower_better",
        scope="net",
        condition_sensitive=True,
    ),
    _m(
        "return_path_crossings",
        "回流跨分割",
        "Return Splits",
        "",
        "lower_better",
        condition_sensitive=True,
    ),
    _m(
        "return_path_delta",
        "回流跨分割变化",
        "Return Split Delta",
        "",
        "lower_better",
        kind="delta",
        condition_sensitive=True,
    ),
    _m(
        "split_crossings_count",
        "回流跨分割",
        "Return Splits",
        "",
        "lower_better",
        scope="net",
        condition_sensitive=True,
    ),
    _m(
        "worst_lane_insertion_loss_db",
        "最差信道插损",
        "Worst lane loss",
        "dB",
        "lower_better",
        digits=3,
        condition_sensitive=True,
    ),
    _m(
        "min_lane_eye_height_mv",
        "最小眼高",
        "Minimum eye height",
        "mV",
        "higher_better",
        digits=3,
        condition_sensitive=True,
    ),
    _m(
        "max_lane_scd21_db",
        "差转共峰值",
        "Peak Scd21",
        "dB",
        "lower_better",
        digits=3,
        condition_sensitive=True,
    ),
    _m(
        "max_lane_sdc21_db",
        "共转差峰值",
        "Peak Sdc21",
        "dB",
        "lower_better",
        digits=3,
        condition_sensitive=True,
    ),
    _m(
        "min_lane_sdd21_db",
        "奈奎斯特最小差模传输",
        "Minimum Nyquist Sdd21",
        "dB",
        "higher_better",
        digits=3,
        condition_sensitive=True,
    ),
    _m(
        "max_lane_sdd11_db",
        "差模反射峰值",
        "Peak Sdd11",
        "dB",
        "lower_better",
        digits=3,
        condition_sensitive=True,
    ),
    _m(
        "min_lane_pda_height_mv",
        "最小 PDA 眼高",
        "Minimum receiver PDA height",
        "mV",
        "higher_better",
        digits=3,
        condition_sensitive=True,
    ),
    _m(
        "min_lane_pda_width_ui",
        "最小 PDA 眼宽",
        "Minimum receiver PDA width",
        "UI",
        "higher_better",
        digits=3,
        condition_sensitive=True,
    ),
    _m(
        "max_next_pct",
        "最大近端串扰",
        "Peak NEXT",
        "%",
        "lower_better",
        digits=3,
        condition_sensitive=True,
    ),
    _m(
        "max_fext_pct",
        "最大远端串扰",
        "Peak FEXT",
        "%",
        "lower_better",
        digits=3,
        condition_sensitive=True,
    ),
    _m(
        "fab_band_violations_count",
        "制程越界数",
        "Fabrication violations",
        "count",
        "lower_better",
        digits=3,
        condition_sensitive=True,
    ),
    _m(
        "worst_ic_pdn_ratio",
        "最差目标阻抗比",
        "Peak PDN ratio",
        "x",
        "lower_better",
        digits=3,
        condition_sensitive=True,
    ),
    _m(
        "impedance_violations",
        "阻抗违例",
        "Impedance Viol.",
        "",
        "lower_better",
        condition_sensitive=True,
    ),
    _m(
        "peak_gnd_transfer_z_mohm",
        "峰值转移阻抗",
        "Peak GND Transfer Z",
        "mΩ",
        "lower_better",
        scope="net",
        digits=2,
        condition_sensitive=True,
    ),
    _m(
        "peak_victim_gnd_noise_mv",
        "敏感端峰值地弹",
        "Peak Victim GND Bounce",
        "mV",
        "lower_better",
        scope="net",
        digits=2,
        condition_sensitive=True,
    ),
    _m(
        "gnd_rl_crossover_mhz",
        "阻感交越频率",
        "GND R/L Crossover",
        "MHz",
        "neutral",
        scope="net",
        digits=2,
        condition_sensitive=True,
    ),
    _m(
        "gnd_impedance_peak_mhz",
        "扫频阻抗峰值频率",
        "GND Sweep Peak Impedance Frequency",
        "MHz",
        "neutral",
        scope="net",
        digits=2,
        condition_sensitive=True,
    ),
    _m(
        "gnd_peak_resonance_mhz",
        "平面反谐振峰",
        "GND Plane Anti-Resonance",
        "MHz",
        "neutral",
        scope="net",
        digits=2,
        condition_sensitive=True,
    ),
    _m(
        "error_rails",
        "错误电源轨",
        "Error Rails",
        "",
        "lower_better",
        condition_sensitive=True,
    ),
    _m(
        "warn_rails",
        "警告电源轨",
        "Warning Rails",
        "",
        "lower_better",
        condition_sensitive=True,
    ),
    # --- Integrity / BOM / netlist hygiene -----------------------------------
    _m("parse_warnings", "解析警告", "Parse Warnings", "", "lower_better"),
    _m("parse_warnings_count", "解析警告", "Parse Warnings", "", "lower_better"),
    _m("duplicate_refdes_count", "重复位号", "Duplicate RefDes", "", "lower_better"),
    _m("single_pin_nets_count", "单引脚网络", "Single-Pin Nets", "", "lower_better"),
    _m("floating_nets_count", "悬空网络", "Floating Nets", "", "lower_better"),
    _m("constraint_violations", "约束违例", "Constraint Violations", "", "lower_better"),
    _m("layout_checks_count", "版图检查项数", "Layout Checks", "", "neutral"),
    _m("layout_findings_count", "版图发现数", "Layout Findings", "", "lower_better"),
    _m("layout_skipped_count", "版图跳过项数", "Layout Skipped", "", "lower_better"),
    _m("layout_unwaived_count", "未豁免发现数", "Unwaived Layout Findings", "", "lower_better"),
    _m("layout_limit", "版图发现上限", "Layout Findings Limit", "", "neutral"),
    _m("native_drc_errors", "原生 DRC 错误", "Native DRC Errors", "", "lower_better"),
    _m("drc_errors", "原生 DRC 错误", "Native DRC Errors", "", "lower_better"),
    _m("drc_warnings", "原生 DRC 警告", "Native DRC Warnings", "", "lower_better"),
    _m("diff_geometry_blocking", "差分几何阻断", "Diff Geometry Blocking", "", "lower_better"),
    _m("diff_geometry_errors", "差分几何错误", "Diff Geometry Errors", "", "lower_better"),
    _m("diff_geometry_warnings", "差分几何警告", "Diff Geometry Warnings", "", "lower_better"),
    _m("dfm_score", "可制造性评分", "DFM Score", "", "higher_better"),
    _m("dfm_errors", "可制造性错误", "DFM Errors", "", "lower_better"),
    _m("dfm_warnings", "可制造性警告", "DFM Warnings", "", "lower_better"),
    _m("padcheck_errors", "焊盘阻焊错误", "Padcheck Errors", "", "lower_better"),
    _m("padcheck_warnings", "焊盘阻焊警告", "Padcheck Warnings", "", "lower_better"),
    _m("assertions_errors", "设计意图断言错误", "Assertion Errors", "", "lower_better"),
    _m("electrical_errors", "电气网表错误", "Electrical Netcheck Errors", "", "lower_better"),
    _m(
        "electrical_netcheck_errors",
        "电气网表错误",
        "Electrical Netcheck Errors",
        "",
        "lower_better",
    ),
    _m("format_audit_errors", "工程格式错误", "Container Format Errors", "", "lower_better"),
    _m("format_audit_warnings", "工程格式警告", "Container Format Warnings", "", "lower_better"),
    _m("xtalk_warnings", "串扰警告", "Crosstalk Warnings", "", "lower_better"),
    _m("internal_conflicts", "内部连通冲突", "Internal Link Conflicts", "", "lower_better"),
    _m(
        "diff_asymmetric_fanout_findings",
        "差分非对称扇出",
        "Diff Asymmetric Fanout",
        "",
        "lower_better",
    ),
    _m("xtal_proximity_errors", "晶振邻近串扰错误", "Crystal Proximity Errors", "", "lower_better"),
    _m(
        "xtal_body_keepout_errors",
        "晶振本体禁布错误",
        "Crystal Body Keepout Errors",
        "",
        "lower_better",
    ),
    _m("esd_bypass_errors", "ESD 旁路支线错误", "ESD Bypass Stub Errors", "", "lower_better"),
    _m(
        "pwr_thin_feed_warnings", "供电细颈引线警告", "Power Thin Feed Warnings", "", "lower_better"
    ),
    _m(
        "right_or_acute_angle_findings",
        "直角/锐角走线",
        "Right/Acute Trace Angles",
        "",
        "lower_better",
    ),
    _m("redundant_loop_findings", "同网冗余环路", "Same-Net Redundant Loops", "", "lower_better"),
    _m("pad_bloat_warnings", "焊盘突变无渐变警告", "Pad Bloat Without Taper", "", "lower_better"),
    _m(
        "return_ground_crowding_warnings",
        "回流地拥挤警告",
        "Return Ground Crowding",
        "",
        "lower_better",
    ),
    _m(
        "hs_path_xtalk_errors",
        "高速路径平行串扰错误",
        "High-Speed Path Xtalk Errors",
        "",
        "lower_better",
    ),
    # --- ECN risk (gated: fewer critical/high changes is better) -------------
    _m("critical_ecn", "严重风险变更", "Critical ECNs", "", "lower_better"),
    _m("critical_ecns", "严重风险变更", "Critical ECNs", "", "lower_better"),
    _m("high_ecn", "高风险变更", "High-Risk ECNs", "", "lower_better"),
    _m("high_risk_changes", "高风险变更", "High-Risk ECNs", "", "lower_better"),
    _m("medium_ecn", "中风险变更", "Medium-Risk ECNs", "", "neutral"),
    _m("low_ecn", "低风险变更", "Low-Risk ECNs", "", "neutral"),
    # --- Neutral counts: a change, never a quality verdict --------------------
    _m("total_changes", "变更总数", "Total Changes", "", "neutral"),
    _m("total_ecn_changes", "变更总数", "Total Changes", "", "neutral"),
    _m("topo_core_nodes_count", "核心器件", "Core nodes", "", "neutral"),
    _m("topo_power_rails_count", "电源轨", "Power rails", "", "neutral"),
    _m("topo_data_paths_count", "数据通路", "Data paths", "", "neutral"),
    _m("topo_selected_components_count", "选中元件", "Selected components", "", "neutral"),
    _m("components", "元件数", "Components", "", "neutral"),
    _m("component_count", "元件数", "Components", "", "neutral"),
    _m("nets", "网络数", "Nets", "", "neutral"),
    _m("net_count", "网络数", "Nets", "", "neutral"),
    _m("copper_layers", "铜层数", "Copper Layers", "", "neutral"),
    _m("traces", "走线数", "Traces", "", "neutral"),
    _m("vias", "过孔数", "Vias", "", "neutral"),
    _m("pads", "焊盘数", "Pads", "", "neutral"),
    _m("rails_scanned", "已扫描电源轨", "Rails Scanned", "", "neutral"),
    _m("proposed_patches_count", "建议补丁", "Proposed Patches", "", "neutral", scope="net"),
    # --- Operating conditions (inputs, not quality) ---------------------------
    _m("voltage_v", "电压", "Voltage", "V", "neutral", scope="net", digits=3),
    _m("current_a", "电流", "Current", "A", "neutral", scope="net", digits=3),
    _m("ambient_c", "环境温度", "Ambient", "°C", "neutral", digits=1),
)

CATALOG: dict[str, MetricSpec] = {spec.key: spec for spec in _SPECS}

#: Keys that describe the same physical quantity under a legacy or alternate name.
#: UIs may use this to de-duplicate series; the canonical key is the value.
METRIC_ALIASES: dict[str, str] = {
    "worst_max_drop_mv": "worst_ir_drop_mv",
    "critical_ecns": "critical_ecn",
    "high_risk_changes": "high_ecn",
    "total_ecn_changes": "total_changes",
    "component_count": "components",
    "net_count": "nets",
    "parse_warnings_count": "parse_warnings",
    "drc_errors": "native_drc_errors",
}


def get_spec(key: str) -> MetricSpec | None:
    """Return the :class:`MetricSpec` for ``key`` (or ``None`` when unknown)."""
    k = str(key)
    spec = CATALOG.get(k)
    if spec is None and k.startswith("review."):
        sub = k.removeprefix("review.")
        spec = CATALOG.get(sub)
    return spec


def quality_direction(key: str, delta: float | int | None) -> QualityDirection:
    """Classify a metric change as ``improved`` / ``degraded`` / ``neutral``.

    Unknown keys, neutral-polarity metrics (counts), missing / non-finite deltas and
    deltas that round to zero at the metric's display precision are all ``neutral``.
    """
    spec = get_spec(str(key))
    if spec is None or spec.polarity == "neutral":
        return "neutral"
    if delta is None or isinstance(delta, bool):
        return "neutral"
    try:
        d = float(delta)
    except (TypeError, ValueError):
        return "neutral"
    if not math.isfinite(d) or round(d, max(0, spec.digits)) == 0:
        return "neutral"
    if spec.polarity == "lower_better":
        return "improved" if d < 0 else "degraded"
    return "improved" if d > 0 else "degraded"


def catalog_as_dict() -> dict[str, Any]:
    """JSON-ready catalog payload (served at ``GET /api/v1/metrics/catalog``)."""
    return {
        "schema_version": CATALOG_SCHEMA_VERSION,
        "metrics": {key: spec.to_dict() for key, spec in CATALOG.items()},
        "aliases": dict(METRIC_ALIASES),
        "polarities": ["lower_better", "higher_better", "neutral"],
    }


def _normalize_condition_value(val: Any) -> Any:
    if isinstance(val, bool) or val is None or isinstance(val, str):
        return val
    if isinstance(val, int):
        return val
    if isinstance(val, float):
        if not math.isfinite(val):
            return None
        return round(val, 6)
    if isinstance(val, Mapping):
        return {str(k): _normalize_condition_value(v) for k, v in sorted(val.items())}
    if isinstance(val, (list, tuple)):
        return [_normalize_condition_value(v) for v in val]
    return str(val)


def conditions_hash(conditions: Mapping[str, Any] | None) -> str:
    """Stable 16-hex fingerprint of solver operating conditions.

    ``None`` values are dropped so adding an optional, unset condition does not
    change the hash. Floats are rounded to 6 decimals for cross-platform stability.
    """
    norm = {
        str(k): _normalize_condition_value(v)
        for k, v in sorted((conditions or {}).items())
        if v is not None
    }
    raw = json.dumps(norm, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]
