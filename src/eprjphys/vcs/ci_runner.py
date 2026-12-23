"""Multi-stage Hardware CI/CD signoff runner, Constraint-as-Code evaluator, and DevOps emitters.

Inspired by OpenROAD-flow-scripts, Woodpecker CI, and CadQuery/build123d constraints:
- Strictly read-only on source board artifacts (verified via pre/post SHA-256).
- Evaluates geometric & BOM constraints against `BoardGeometry` using `shapely`.
- Runs ordered signoff stages (`integrity`, `bom_netlist`, `semantic_diff`, `physics`,
  `constraints`, `native_drc`) with QoR regression gating and expiring waivers.
- Emits canonical JSON, SARIF 2.1.0, JUnit XML, and sticky GFM PR comments using stdlib only.
- Clean layering: imports `core`, `adapters`, `report`, `pipeline`, and lazily sibling `vcs.*`
  modules; never imports `server`, `mcp`, or `cli`.
"""

from __future__ import annotations

import contextlib
import copy
import fnmatch
import hashlib
import json
import math
import re
import tempfile
import time
import xml.etree.ElementTree as ET
from collections.abc import Mapping, Sequence
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

from shapely.geometry import LineString, Point, Polygon, box
from shapely.ops import nearest_points

from eprjphys.adapters import (
    LcedaCliAdapter,
    LcedaCliError,
    inspect_lceda_cli,
    load_board,
)
from eprjphys.core.envelope import canonical_json
from eprjphys.core.ir import BoardGeometry, Component, CopperPolygon, KeepoutRegion, Pad
from eprjphys.core.performance_mode import current_performance_budget
from eprjphys.core.telemetry import get_install_fingerprint
from eprjphys.core.watermark import (
    WatermarkPayload,
    build_payload,
    embed_xml_watermark,
    seal_structured_dict,
    weave_text_watermark,
)
from eprjphys.pipeline import (
    run_board_diff,
    run_impedance_scan,
    scan_all_rails,
)
from eprjphys.report.rule_catalog import get_rule
from eprjphys.vcs.manifest import (
    ConstraintsConfig,
    GatesConfig,
    ProjectManifest,
    TargetConfig,
    WaiverEntry,
    default_manifest,
    load_manifest,
    normalize_stage_ref,
    parse_manifest_dict,
    validate_manifest,
)
from eprjphys.vcs.metric_catalog import conditions_hash as _conditions_hash
from eprjphys.version import __version__

CI_REPORT_SCHEMA_VERSION: str = "eprjphys/ci-report/v1"
PR_COMMENT_MARKER: str = "<!-- eprjphys-ci-report -->"
SARIF_SCHEMA_URL: str = "https://json.schemastore.org/sarif-2.1.0.json"

STAGE_IDS: dict[str, str] = {
    "integrity": "S0:integrity",
    "bom_netlist": "S1:bom_netlist",
    "semantic_diff": "S2:semantic_diff",
    "physics": "S3:physics",
    "constraints": "S4:constraints",
    "netcheck": "S6:netcheck",
    "native_drc": "S5:native_drc",
}

STAGE_LABELS_ZH: dict[str, str] = {
    "integrity": "版图完整性",
    "bom_netlist": "BOM 与网表",
    "semantic_diff": "语义变更分析",
    "physics": "多物理场分析",
    "constraints": "项目规则校验",
    "netcheck": "原理图到 PCB 网络一致性",
    "native_drc": "原生 DRC",
}

# Relative first-run costs in milliseconds. Use only configured stages; a
# missing base avoids both semantic analysis and a second physical solve.
_CI_STAGE_PRIOR_MS = {
    "integrity": 400,
    "bom_netlist": 200,
    "semantic_diff": 600,
    "physics": 6500,
    "constraints": 1000,
    "native_drc": 400,
}


class _CiProgressClock:
    """Per-run weighted clock. Calibrate to the measured rate without ETA jumps."""

    def __init__(self, config: TargetConfig, *, has_base: bool) -> None:
        priors = dict(_CI_STAGE_PRIOR_MS)
        if not has_base:
            priors["semantic_diff"] = 10
        else:
            priors["physics"] += 5000
        if config.coupled:
            priors["physics"] += 3500
        if config.include_impedance:
            priors["physics"] += 1000
        self.weights = [priors.get(name, 200) for name in config.stages]
        self.total = sum(self.weights)
        self.last_work = 0.0
        self.smoothed_rate = 1.0
        self.last_eta: float | None = None

    def measure(self, elapsed: float, completed: int, fraction: float) -> tuple[int, float | None]:
        if completed >= len(self.weights):
            return 100, None
        work = sum(self.weights[:completed]) + self.weights[completed] * fraction
        share = work / self.total
        # A cheap first stage isn't representative of a large physics solve.
        confidence = min(1.0, share / 0.35)
        # Smooth the measured cost per unit, not wall-clock time. At equal work
        # a slower machine must not receive a shorter forecast. Adjacent finish
        # and start frames represent one observation, not independent samples.
        if work > self.last_work:
            rate = (1 - confidence) + confidence * elapsed / work
            self.smoothed_rate = 0.55 * self.smoothed_rate + 0.45 * rate
            self.last_work = work
        eta = (self.total - work) * self.smoothed_rate
        if self.last_eta is not None:
            eta = min(self.last_eta, eta)
        self.last_eta = eta
        return min(99, round(share * 100)), round(eta, 2)


TARGET_LABELS_ZH: dict[str, str] = {
    "tapeout-signoff": "投板终审",
    "physics-full": "物理检查",
    "pr-fast": "快速检查",
}


def format_target_label_zh(target: str) -> str:
    """Map machine signoff target IDs to plain Chinese display labels."""
    key = str(target or "").strip().lower()
    return TARGET_LABELS_ZH.get(key, str(target or ""))


#: Stages whose skipping fails sign-off unless `gates.required_stages` overrides it.
#: S5 native DRC is optional because the lceda-pro CLI is often absent in headless CI.
DEFAULT_REQUIRED_STAGES: tuple[str, ...] = (
    "integrity",
    "bom_netlist",
    "netcheck",
    "semantic_diff",
    "physics",
    "constraints",
)

SIGNOFF_LEVELS: tuple[str, ...] = ("full", "conditional", "waived", "warn", "fail", "error")
SIGNOFF_BLOCKING_POLICY: str = "severity>=error"

_RULE_DESCRIPTIONS: dict[str, str] = {
    "GATE_MAX_LAYOUT_FINDINGS": "Unwaived layout findings exceed the review budget.",
    "CI_CONFIG_ERROR": "Invalid CI configuration, manifest schema, target, or missing board path.",
    "INTEGRITY_SOURCE_MUTATED": "Source board SHA-256 changed during read-only CI execution.",
    "INTEGRITY_PARSE_ERROR": "Board file failed deterministic parsing.",
    "INTEGRITY_PARSE_WARNING": "Board parser emitted non-fatal warnings.",
    "BOM_DUPLICATE_REFDES": "Multiple components share the same reference designator.",
    "BOM_REQUIRED_FIELD": "Component is missing a required BOM field.",
    "BOM_DISALLOWED_DNP_NET": "A DNP component is attached to a protected non-DNP net.",
    "GATE_MAX_CRITICAL_ECN": "Semantic diff exceeded allowed Critical ECN count.",
    "GATE_MAX_HIGH_ECN": "Semantic diff exceeded allowed High ECN count.",
    "GATE_MAX_IR_DROP_MV": "Power rail IR-drop exceeded absolute mV budget.",
    "GATE_IR_DROP_REGRESSION_MV": "Power rail IR-drop regressed beyond mV tolerance vs base.",
    "GATE_IR_DROP_REGRESSION_PCT": "Power rail IR-drop regressed beyond percentage tolerance.",
    "GATE_RETURN_SPLIT_INCREASE": "High-speed return-path split crossings increased vs base.",
    "GATE_MAX_IMPEDANCE_VIOLATIONS": "Impedance scan violations exceeded configured budget.",
    "SI_DIFF_WIDTH_UNIFORMITY": (
        "Differential pair trace width deviates from same-layer trunk nominal width."
    ),
    "SI_DIFF_GAP_UNIFORMITY": (
        "Differential pair coupling gap widens excessively over a sustained span."
    ),
    "SI_DIFF_ASYMMETRIC_FANOUT": (
        "Differential pair pad exit/entry is off-center or uses asymmetric "
        "one-sided diagonal gathering."
    ),
    "SI_MEANDER_GEOMETRY": (
        "Meander or high-speed routing violates width, self-coupling spacing, "
        "or corner geometry."
    ),
    "SI_XTAL_PROXIMITY": (
        "Sensitive, high-speed, or analog copper/pin violates crystal 1.5 mm keepout zone."
    ),
    "SI_XTAL_BODY_KEEPOUT": (
        "Crystal body projection contains internal vias, copper intrusion, "
        "or lacks top/underneath pour keepouts."
    ),
    "SI_ESD_BYPASS_TRACE": (
        "Flow-through ESD/TVS same-net input/output pins are illegally bridged by PCB copper."
    ),
    "SI_PWR_THIN_FEED": (
        "Power/supply trace is narrower than 0.30 mm over >1.2 mm instead of "
        "using a wide strap or via transition."
    ),
    "SI_TRACE_RIGHT_OR_ACUTE_ANGLE": (
        "Same-layer trace corner forms a 90-degree right angle or acute angle."
    ),
    "SI_SAME_NET_REDUNDANT_LOOP": (
        "Net has redundant overlapping/parallel trace paths, local closed self-loops, "
        "or dangling T-stubs."
    ),
    "SI_PAD_BLOAT_WITHOUT_TAPER": (
        "Widened trace overhangs or lands off-center on a smaller SMD pad "
        "without teardrop/pour taper."
    ),
    "SI_RETURN_GROUND_CROWDING": (
        "High-speed or meander trace hugs neighboring foreign pads so closely "
        "that coplanar return ground is pinched."
    ),
    "SI_HS_PATH_XTALK": (
        "High-speed data paths or distinct differential pairs violate 3W/3S separation "
        "or crosstalk threshold."
    ),
    "GATE_MAX_TEMP_RISE_C": "Power rail peak temperature rise exceeded thermal budget.",
    "CONSTRAINT_BOARD_SIZE_WIDTH": "Board width exceeds maximum allowed outline envelope.",
    "CONSTRAINT_BOARD_SIZE_HEIGHT": "Board height exceeds maximum allowed outline envelope.",
    "CONSTRAINT_EDGE_CLEARANCE": "Board feature violates minimum edge clearance to outline.",
    "CONSTRAINT_MIN_TRACE_WIDTH": "Copper trace width is below configured minimum.",
    "CONSTRAINT_MIN_VIA_COUNT": "Net has fewer vias than required minimum.",
    "CONSTRAINT_KEEPOUT_OVERLAP": "Copper feature overlaps a forbidden keepout region.",
    "CONSTRAINT_REQUIRED_BOM_FIELD": "Component is missing a required BOM field.",
    "CONSTRAINT_DISALLOWED_DNP_NET": "A DNP component is attached to a disallowed net.",
    "WAIVER_EXPIRED": "A manifest waiver has passed its expiration date.",
    "NATIVE_DRC_VIOLATION": "Native lceda-pro DRC reported a design rule violation.",
}


# ---------------------------------------------------------------------------
# Internal Utilities
# ---------------------------------------------------------------------------
def _q(val: float | None, decimals: int = 4) -> float | None:
    if val is None or not math.isfinite(val):
        return None
    rounded = round(float(val), decimals)
    return 0.0 if rounded == 0.0 else rounded


def _compute_file_sha256(file_path: Path) -> str:
    hasher = hashlib.sha256()
    with file_path.open("rb") as fh:
        while True:
            chunk = fh.read(65536)
            if not chunk:
                break
            hasher.update(chunk)
    return hasher.hexdigest()


def _compute_path_sha256(target: Path) -> str:
    """Compute a strictly read-only deterministic SHA-256 for a file or directory."""
    if target.is_file():
        return _compute_file_sha256(target)
    if target.is_dir():
        tree_hasher = hashlib.sha256()
        for child in sorted(
            (p for p in target.rglob("*") if p.is_file()),
            key=lambda p: p.relative_to(target).as_posix(),
        ):
            rel = child.relative_to(target).as_posix()
            size = child.stat().st_size
            file_hash = _compute_file_sha256(child)
            tree_hasher.update(f"{rel}\0{size}\0{file_hash}\n".encode())
        return tree_hasher.hexdigest()
    raise FileNotFoundError(f"Board path not found: {target}")


def _gate_location_fields(finding: dict[str, Any]) -> dict[str, Any]:
    """Keep gate coordinates and identifiers in CI, including older single-net records."""

    def labels(values):
        if isinstance(values, (list, tuple)):
            return ",".join(str(v) for v in values) or None
        return str(values) if values else None

    at = finding.get("at_mm") or finding.get("location_mm")
    has_xy = isinstance(at, (list, tuple)) and len(at) >= 2
    return dict(
        x_mm=float(at[0]) if has_xy else None,
        y_mm=float(at[1]) if has_xy else None,
        net=labels(finding.get("nets") or finding.get("net")),
        refdes=labels(finding.get("refdes") or finding.get("refs")),
        layer=finding.get("layer") or None,
    )


def _make_finding(
    *,
    rule_id: str,
    severity: str,
    message: str,
    stage: str | None = None,
    net: str | None = None,
    refdes: str | None = None,
    layer: str | None = None,
    x_mm: float | None = None,
    y_mm: float | None = None,
    measured: float | int | str | None = None,
    limit: float | int | str | None = None,
    subject_zh: str | None = None,
    target_zh: str | None = None,
    limit_op: str | None = None,
    unit_override: str | None = None,
    rule_source_zh: str | None = None,
    is_default_rule: bool = False,
    headline_override: str | None = None,
    extra: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    if isinstance(measured, float) and not isinstance(measured, bool):
        q_measured: Any = _q(measured, 8 if 0.0 < abs(measured) < 1e-4 else 4)
    else:
        q_measured = measured
    out: dict[str, Any] = {
        "rule_id": rule_id,
        "severity": severity,
        "message": message,
        "net": net,
        "refdes": refdes,
        "layer": layer,
        "x_mm": _q(x_mm, 4),
        "y_mm": _q(y_mm, 4),
        "measured": q_measured,
        "limit": (
            _q(limit, 4) if isinstance(limit, float) and not isinstance(limit, bool) else limit
        ),
    }
    if stage is not None:
        out["stage"] = stage
    out.update(
        _plain_language_fields(
            rule_id,
            severity,
            net,
            refdes,
            measured,
            limit,
            subject_zh=subject_zh,
            target_zh=target_zh,
            limit_op=limit_op,
            unit_override=unit_override,
            rule_source_zh=rule_source_zh,
            is_default_rule=is_default_rule,
            headline_override=headline_override,
        )
    )
    if extra:
        for k, v in extra.items():
            if v is not None:
                out[k] = v
    return out


_SEVERITY_ZH: dict[str, str] = {
    "error": "严重",
    "critical": "严重",
    "warning": "警告",
    "warn": "警告",
    "pass": "通过",
    "ok": "通过",
    "note": "提示",
    "info": "提示",
}

_RULE_UNIT_OVERRIDES: dict[str, str] = {
    "CONSTRAINT_KEEPOUT_OVERLAP": "mm²",
    "CONSTRAINT_MIN_VIA_COUNT": "个",
    "CONSTRAINT_BOARD_SIZE_WIDTH": "mm",
    "CONSTRAINT_BOARD_SIZE_HEIGHT": "mm",
    "CONSTRAINT_EDGE_CLEARANCE": "mm",
    "CONSTRAINT_MIN_TRACE_WIDTH": "mm",
}


def _plain_language_fields(
    rule_id: str,
    severity: str,
    net: str | None,
    refdes: str | None,
    measured: Any,
    limit: Any,
    *,
    subject_zh: str | None = None,
    target_zh: str | None = None,
    limit_op: str | None = None,
    unit_override: str | None = None,
    rule_source_zh: str | None = None,
    is_default_rule: bool = False,
    headline_override: str | None = None,
) -> dict[str, Any]:
    """Chinese headline / why / fix for sign-off findings (English ``message`` stays for CI)."""
    rule = get_rule(rule_id)
    name = rule.name if rule is not None else "签核检查项"
    if unit_override is not None:
        unit = unit_override
    elif rule_id in _RULE_UNIT_OVERRIDES:
        unit = _RULE_UNIT_OVERRIDES[rule_id]
    else:
        unit = rule.unit if rule is not None else ""

    if headline_override is not None:
        headline = headline_override
    elif subject_zh:
        headline = f"{name}：{subject_zh}"
    else:
        subject = net or refdes or ""
        headline = f"{name}：{subject}" if subject else name

    measured_text = ""
    is_num_m = isinstance(measured, (int, float)) and not isinstance(measured, bool)
    is_num_l = isinstance(limit, (int, float)) and not isinstance(limit, bool)
    if is_num_m and is_num_l:
        m_val = float(measured)
        l_val = float(limit)
        unit_sfx = f" {unit}" if unit and unit != "%" else unit
        if limit_op == "min":
            if unit == "个":
                measured_text = f"实测 {int(round(m_val))} 个，要求 ≥ {int(round(l_val))} 个"
            else:
                measured_text = f"实测 {m_val:g}{unit_sfx}，要求 ≥ {l_val:g}{unit_sfx}"
        elif limit_op == "max":
            measured_text = f"实测 {m_val:g}{unit_sfx}，上限 ≤ {l_val:g}{unit_sfx}"
        elif limit_op == "zero":
            if m_val <= 0.0:
                measured_text = "边界擦边接触（重叠面积 < 0.01 mm²，要求 0 mm² 无重叠）"
            elif m_val < 0.01:
                measured_text = f"重叠面积 < 0.01 mm²（实测 {m_val:.4f} mm²，要求 0 mm² 无重叠）"
            else:
                measured_text = f"重叠面积 {m_val:.2f} mm²，要求 0 mm²（禁止重叠）"
        else:
            measured_text = f"实测 {measured:g}{unit_sfx}，允许 {limit:g}{unit_sfx}"

    blocks = str(severity).lower() in {"error", "critical"}
    sev_zh = _SEVERITY_ZH.get(str(severity).lower(), "严重" if blocks else "警告")
    return {
        "unit": unit,
        "subject_zh": subject_zh,
        "target_zh": target_zh,
        "limit_op": limit_op,
        "rule_source_zh": rule_source_zh,
        "is_default_rule": bool(is_default_rule),
        "rule_name": name,
        "headline": headline,
        "measured_text": measured_text,
        "why": rule.why if rule is not None else "",
        "fix_hint": rule.fix_hint if rule is not None else "",
        "severity_text": sev_zh,
        "blocking_text": sev_zh,
    }


def _coerce_constraints(cfg: ConstraintsConfig | Mapping[str, Any]) -> ConstraintsConfig:
    if isinstance(cfg, ConstraintsConfig):
        return cfg
    if isinstance(cfg, Mapping):
        return parse_manifest_dict({"constraints": cfg}).constraints
    raise TypeError("constraints_cfg must be a ConstraintsConfig or mapping.")


def _build_outline_polygon(board: BoardGeometry) -> Polygon | None:
    if board.outline is None or len(board.outline.exterior_mm) < 3:
        return None
    holes = [ring for ring in board.outline.cutouts_mm if len(ring) >= 3]
    poly = Polygon(board.outline.exterior_mm, holes=holes)
    if not poly.is_valid:
        poly = poly.buffer(0)
    if poly.is_empty:
        return None
    if not isinstance(poly, Polygon):
        geoms = getattr(poly, "geoms", ())
        polygons = [g for g in geoms if isinstance(g, Polygon) and not g.is_empty]
        if not polygons:
            return None
        poly = max(polygons, key=lambda g: g.area)
    return poly


_INNER_LAYER_ZH_RE = re.compile(
    r"^(?:innerlayer|inner|in|midlayer|mid|l)[_\-\s]?(\d+)(?:\.cu|[_\-\s]+(.+))?$",
    re.IGNORECASE,
)

_EDGE_CONNECTOR_REFDES_RE = re.compile(
    r"^(?:USB[A-Z]*|J|JP|CON|CN|SW|KEY|BTN|TF|SD|SIM|ANT|SMA|DC|XT\d*|FPC)[_\-]?\d+",
    re.IGNORECASE,
)

_EDGE_CONNECTOR_META_RE = re.compile(
    r"(?:(?:^|[^a-z0-9])(?:connector|conn|usb|type[\-_]?c|rj45|hdmi|header|pinheader|"
    r"socket|jack|barrel|switch|tact|button|antenna|sma|ipex|u\.?fl|fpc|ffc|"
    r"microsd|tf|sd|sim)(?:$|[^a-z0-9]))|"
    r"(?:连接器|接插件|接口|排针|排母|插座|按键|开关|天线|卡座)",
    re.IGNORECASE,
)

_INTERFACE_PIN_RE = re.compile(
    r"(?:^(?:vbus|dp|dm|d\+|d\-|cc[12]|sbu[12]|shield|shell|gnd_shell|sh\d*|mh\d*|mp\d*|ant|rf)$)|"
    r"(?:(?:^|[^a-z0-9])(?:usb|vbus|hdmi|rj45|eth|sbu[12]|cc[12]|sd[_\-]?(?:clk|cmd|dat)|"
    r"sim[_\-]?(?:clk|rst|io|vcc)|shield|shell|mount)(?:$|[^a-z0-9]))",
    re.IGNORECASE,
)


def _layer_zh(layer: str | None, *, multi_as_all: bool = False) -> str:
    raw = (layer or "").strip()
    if not raw:
        return "全层" if multi_as_all else "未知层"
    low = raw.lower()
    if low in {"all", "*", "multilayer", "multi-layer", "multi layer", "*.cu"}:
        return "全层" if multi_as_all else "多层"
    if low in {"f&b.cu", "top&bottom"}:
        return "顶/底层"
    if low in {"toplayer", "top layer", "top", "f.cu", "l1_top", "l1"}:
        return "顶层"
    if low in {"bottomlayer", "bottom layer", "bottom", "bot", "b.cu"}:
        return "底层"
    match = _INNER_LAYER_ZH_RE.match(raw)
    if match:
        idx = match.group(1)
        suffix = (match.group(2) or "").strip()
        if suffix and suffix.lower() != "cu":
            return f"内层{idx}（{suffix}）"
        return f"内层{idx}"
    return raw


def _keepout_matches_layer(keepout_layer: str, feature_layer: str) -> bool:
    ko = keepout_layer.strip().lower()
    fl = feature_layer.strip().lower()
    if ko in ("", "all", "*", "multilayer", "multi-layer", "*.cu"):
        return True
    if fl in ("", "all", "*", "multilayer", "multi-layer", "*.cu"):
        return True
    return ko == fl


def _keepout_prohibits(keepout: KeepoutRegion, feature_kind: str) -> bool:
    if not keepout.prohibit_types:
        return True
    aliases: dict[str, frozenset[str]] = {
        "trace": frozenset(
            {"trace", "traces", "track", "tracks", "wire", "wires", "routing", "route", "all"}
        ),
        "via": frozenset({"via", "vias", "drill", "hole", "holes", "all"}),
        "pad": frozenset(
            {
                "pad",
                "pads",
                "component",
                "components",
                "part",
                "parts",
                "footprint",
                "footprints",
                "all",
            }
        ),
        "pour": frozenset(
            {
                "copper",
                "copperpour",
                "copper_pour",
                "pour",
                "pours",
                "fill",
                "fills",
                "plane",
                "all",
            }
        ),
    }
    allowed = aliases.get(feature_kind, frozenset({feature_kind, "all"}))
    return any(p.strip().lower() in allowed for p in keepout.prohibit_types)


def _describe_keepout_zh(keepout: KeepoutRegion) -> str:
    """Format keepout layer + prohibited types into self-explanatory Chinese."""
    layer_zh = _layer_zh(keepout.layer, multi_as_all=True)
    raw_types = [p.strip().lower() for p in keepout.prohibit_types if p and p.strip()]
    if not raw_types or any(p in {"all", "*"} for p in raw_types):
        return f"{layer_zh}全禁止区域"
    p_pour = _keepout_prohibits(keepout, "pour")
    p_trace = _keepout_prohibits(keepout, "trace")
    p_via = _keepout_prohibits(keepout, "via")
    p_pad = _keepout_prohibits(keepout, "pad")
    if p_pour and p_trace and p_via and p_pad:
        return f"{layer_zh}全禁止区域"
    active: list[tuple[str, str]] = []
    if p_pour:
        active.append(("禁止铺铜区", "禁铺铜"))
    if p_trace:
        active.append(("禁止布线区", "禁布线"))
    if p_via:
        active.append(("禁止过孔区", "禁过孔"))
    if p_pad:
        active.append(("禁止器件区", "禁器件"))
    if not active:
        return f"{layer_zh}禁布区"
    if len(active) == 1:
        return f"{layer_zh}{active[0][0]}"
    short_joined = "/".join(short for _, short in active)
    return f"{layer_zh}禁布区（{short_joined}）"


def _build_copper_polygon_geom(poly: CopperPolygon) -> Any | None:
    if len(poly.exterior_mm) < 3:
        return None
    holes = [h for h in poly.holes_mm if len(h) >= 3]
    geom = Polygon(poly.exterior_mm, holes=holes)
    if not geom.is_valid:
        geom = geom.buffer(0)
    if geom.is_empty:
        return None
    return geom


def _pad_box_or_point(pad: Pad) -> Any:
    hw = max(float(pad.width_mm), 0.0) / 2.0
    hh = max(float(pad.height_mm), 0.0) / 2.0
    if hw > 0.0 and hh > 0.0:
        return box(pad.x_mm - hw, pad.y_mm - hh, pad.x_mm + hw, pad.y_mm + hh)
    return Point(pad.x_mm, pad.y_mm)


_GENERIC_KEEPOUT_TOKENS: frozenset[str] = frozenset(
    {
        "",
        "all",
        "*",
        "keepout",
        "prohibit",
        "region",
        "trace",
        "traces",
        "track",
        "tracks",
        "wire",
        "wires",
        "routing",
        "route",
        "via",
        "vias",
        "drill",
        "hole",
        "holes",
        "pad",
        "pads",
        "component",
        "components",
        "part",
        "parts",
        "footprint",
        "footprints",
        "copper",
        "copperpour",
        "copper_pour",
        "pour",
        "pours",
        "fill",
        "fills",
        "plane",
    }
)


def _extract_keepout_label(reason: str | None) -> str:
    raw = (reason or "").strip()
    if not raw:
        return ""
    for prefix in ("keepout:", "prohibit:", "region:"):
        if raw.lower().startswith(prefix):
            raw = raw[len(prefix) :].strip()
            break
    if not raw:
        return ""
    tokens = [tok.strip().lower() for tok in re.split(r"[,;/\s]+", raw) if tok.strip()]
    if tokens and all(tok in _GENERIC_KEEPOUT_TOKENS for tok in tokens):
        return ""
    return raw


def _find_nearby_components(
    board: BoardGeometry,
    geom: Any,
    *,
    max_dist_mm: float = 3.0,
    limit: int = 2,
) -> list[str]:
    """Return refdes of components overlapping or closest to *geom*."""
    candidates: dict[str, float] = {}
    for comp in board.components:
        ref = (comp.refdes or "").strip()
        if not ref:
            continue
        dist = float(geom.distance(Point(comp.x_mm, comp.y_mm)))
        if dist <= max_dist_mm:
            prev = candidates.get(ref)
            if prev is None or dist < prev:
                candidates[ref] = dist
    for pad in board.pads:
        ref = (pad.refdes or "").strip()
        if not ref:
            continue
        dist = float(geom.distance(_pad_box_or_point(pad)))
        if dist <= max_dist_mm:
            prev = candidates.get(ref)
            if prev is None or dist < prev:
                candidates[ref] = dist
    ordered = sorted(candidates.items(), key=lambda kv: (kv[1], kv[0]))
    return [ref for ref, _ in ordered[:limit]]


def _describe_keepout_location_zh(
    keepout: KeepoutRegion,
    ko_poly: Any,
    board: BoardGeometry,
    *,
    keepout_idx: int = 1,
    total_keepouts: int = 1,
) -> tuple[str, list[str], list[float]]:
    """Build a human-identifiable keepout description with landmark and coordinates."""
    base = _describe_keepout_zh(keepout)
    minx, miny, maxx, maxy = ko_poly.bounds
    cx = 0.5 * (minx + maxx)
    cy = 0.5 * (miny + maxy)
    ko_bbox = [
        round(float(minx), 3),
        round(float(miny), 3),
        round(float(maxx), 3),
        round(float(maxy), 3),
    ]
    nearby = _find_nearby_components(board, ko_poly)
    label = _extract_keepout_label(keepout.reason)

    qualifiers: list[str] = []
    if label and label not in base:
        qualifiers.append(label)
    if nearby:
        qualifiers.append(f"{'/'.join(nearby)} 附近")
    qualifiers.append(f"({cx:.1f}, {cy:.1f}) mm")

    idx_tag = f" #{keepout_idx}" if total_keepouts > 1 else ""
    q_text = " · ".join(qualifiers)
    if base.endswith("）") and "（" in base:
        head, tail = base.rsplit("（", 1)
        inner = tail[:-1]
        desc = f"{head}{idx_tag}（{inner} · {q_text}）"
    else:
        desc = f"{base}{idx_tag}（{q_text}）"
    return desc, nearby, ko_bbox


def _format_trace_subject_zh(net: str, layer: str, width_mm: float | None = None) -> str:
    layer_zh = _layer_zh(layer)
    base = f"{net} {layer_zh}走线" if net else f"无网络{layer_zh}走线"
    if width_mm is not None:
        return f"{base}（宽 {float(width_mm):g} mm）"
    return base


def _format_via_subject_zh(
    net: str,
    *,
    drill_mm: float | None = None,
    pad_mm: float | None = None,
) -> str:
    base = f"{net} 过孔" if net else "无网络过孔"
    if drill_mm is not None and pad_mm is not None and float(drill_mm) > 0 and float(pad_mm) > 0:
        return f"{base}（Ø{float(drill_mm):g}/{float(pad_mm):g} mm）"
    return base


def _format_pad_subject_zh(pad: Pad) -> str:
    pad_id = (
        f"{pad.refdes}.{pad.pin}" if (pad.refdes and pad.pin) else (pad.refdes or pad.pin or "")
    )
    if pad_id:
        if pad.net:
            return f"焊盘 {pad_id}（{pad.net}）"
        return f"焊盘 {pad_id}"
    if pad.net:
        return f"独立焊盘（{pad.net}）"
    return "独立焊盘"


def _format_pour_subject_zh(poly: CopperPolygon) -> str:
    layer_zh = _layer_zh(poly.layer)
    return f"{poly.net} {layer_zh}铺铜" if poly.net else f"无网络{layer_zh}铺铜"


def _is_edge_exempt_connector(
    comp: Component,
    comp_pads: Sequence[Pad],
    outline_poly: Polygon,
    min_clear: float = 0.0,
) -> bool:
    """Return True when a board-edge / overhanging connector is exempt from edge clearance."""
    ref_str = (comp.refdes or "").strip()
    is_connector_like = bool(_EDGE_CONNECTOR_REFDES_RE.match(ref_str))
    if not is_connector_like:
        for meta_val in (comp.part_class, comp.footprint, comp.footprint_name):
            if meta_val and _EDGE_CONNECTOR_META_RE.search(meta_val):
                is_connector_like = True
                break

    boundary = outline_poly.boundary
    edge_band = max(float(min_clear) * 2.0, 1.5)
    near_or_outside = False
    body_overhangs = False

    cpt = Point(comp.x_mm, comp.y_mm)
    if not outline_poly.covers(cpt) or float(cpt.distance(boundary)) <= edge_band + 1e-6:
        near_or_outside = True

    for pad in comp_pads:
        pgeom = _pad_box_or_point(pad)
        if not outline_poly.covers(pgeom) or float(pgeom.distance(boundary)) <= edge_band + 1e-6:
            near_or_outside = True

    for graphic in comp.footprint_graphics:
        for path in graphic.paths_mm:
            if not path:
                continue
            g_geom = LineString(path) if len(path) >= 2 else Point(path[0])
            if not outline_poly.covers(g_geom):
                near_or_outside = True
                if any(float(Point(pt).distance(outline_poly)) > 0.05 for pt in path):
                    body_overhangs = True
            elif float(g_geom.distance(boundary)) <= edge_band + 1e-6:
                near_or_outside = True

    if is_connector_like and near_or_outside:
        return True

    if body_overhangs:
        for pad in comp_pads:
            if (pad.net and _INTERFACE_PIN_RE.search(pad.net)) or (
                pad.pin and _INTERFACE_PIN_RE.search(pad.pin)
            ):
                return True
        for fn_name in (comp.pin_functions or {}).values():
            if fn_name and _INTERFACE_PIN_RE.search(fn_name):
                return True

    return False


def _bom_rows_from_board(board: BoardGeometry) -> list[dict[str, Any]]:
    return [
        {
            "refdes": c.refdes,
            "value": c.value,
            "footprint": c.footprint,
            "part_class": c.part_class,
            "layer": c.layer,
            "x_mm": c.x_mm,
            "y_mm": c.y_mm,
            "dnp": False,
        }
        for c in board.components
    ]


def _extract_bom(board_path: Path, board: BoardGeometry) -> list[dict[str, Any]]:
    try:
        from eprjphys.vcs.archive import extract_board_bom

        return extract_board_bom(board_path, board)
    except Exception:
        return _bom_rows_from_board(board)


# ---------------------------------------------------------------------------
# 1. Declarative Constraint-as-Code Evaluator
# ---------------------------------------------------------------------------
def evaluate_constraints(
    board: BoardGeometry,
    constraints_cfg: ConstraintsConfig | Mapping[str, Any],
    bom: list[dict[str, Any]] | None = None,
) -> list[dict[str, Any]]:
    """Evaluate declarative geometric & BOM constraints against `BoardGeometry`.

    Returns a deterministically sorted list of structured violation dicts carrying:
    `{rule_id, severity, message, net, refdes, layer, x_mm, y_mm, measured, limit}`.
    """
    cfg = _coerce_constraints(constraints_cfg)
    violations: list[dict[str, Any]] = []
    eps = 1e-6

    # 1) Board outline bounding-box envelope
    bbox = board.bounding_box_mm()
    if bbox is not None:
        min_x, min_y, max_x, max_y = bbox
        width_mm = max_x - min_x
        height_mm = max_y - min_y
        if cfg.board_size_max_mm.width is not None and width_mm > cfg.board_size_max_mm.width + eps:
            max_w = float(cfg.board_size_max_mm.width)
            w_subj = "PCB 外框总宽度"
            violations.append(
                _make_finding(
                    rule_id="CONSTRAINT_BOARD_SIZE_WIDTH",
                    severity="error",
                    message=(f"Board width {width_mm:.3f} mm exceeds maximum {max_w:.3f} mm."),
                    x_mm=max_x,
                    y_mm=max_y,
                    measured=width_mm,
                    limit=max_w,
                    subject_zh=w_subj,
                    limit_op="max",
                    unit_override="mm",
                    rule_source_zh=f"S4 项目规则：最大允许板宽（上限 ≤ {max_w:g} mm）",
                    is_default_rule=False,
                    headline_override=f"板宽超限：{w_subj}",
                )
            )
        if (
            cfg.board_size_max_mm.height is not None
            and height_mm > cfg.board_size_max_mm.height + eps
        ):
            max_h = float(cfg.board_size_max_mm.height)
            h_subj = "PCB 外框总高度"
            violations.append(
                _make_finding(
                    rule_id="CONSTRAINT_BOARD_SIZE_HEIGHT",
                    severity="error",
                    message=(f"Board height {height_mm:.3f} mm exceeds maximum {max_h:.3f} mm."),
                    x_mm=max_x,
                    y_mm=max_y,
                    measured=height_mm,
                    limit=max_h,
                    subject_zh=h_subj,
                    limit_op="max",
                    unit_override="mm",
                    rule_source_zh=f"S4 项目规则：最大允许板高（上限 ≤ {max_h:g} mm）",
                    is_default_rule=False,
                    headline_override=f"板高超限：{h_subj}",
                )
            )

    # 2) Edge clearance to board outline boundary (traces, vias, non-exempt pads, copper pours)
    if cfg.edge_clearance_mm is not None and cfg.edge_clearance_mm > 0.0:
        outline_poly = _build_outline_polygon(board)
        if outline_poly is not None:
            boundary = outline_poly.boundary
            min_clear = float(cfg.edge_clearance_mm)
            edge_rule_src = (
                f"S4 项目规则：板边最小净空（要求 ≥ {min_clear:g} mm，压边连接器焊盘已自动豁免）"
            )

            comps_by_ref = {c.refdes: c for c in board.components if c.refdes}
            pads_by_ref: dict[str, list[Pad]] = {}
            for p in board.pads:
                if p.refdes:
                    pads_by_ref.setdefault(p.refdes, []).append(p)
            exempt_refs: set[str] = set()
            for ref_name, c_pads in pads_by_ref.items():
                comp_obj = comps_by_ref.get(ref_name)
                if comp_obj is None:
                    comp_obj = Component(
                        refdes=ref_name,
                        component_id=ref_name,
                        layer=c_pads[0].layer,
                        x_mm=c_pads[0].x_mm,
                        y_mm=c_pads[0].y_mm,
                    )
                if _is_edge_exempt_connector(comp_obj, c_pads, outline_poly, min_clear):
                    exempt_refs.add(ref_name)

            for trace in board.traces:
                seg = LineString([trace.start_mm, trace.end_mm])
                if seg.is_empty:
                    continue
                if outline_poly.covers(seg):
                    clearance = float(seg.distance(boundary)) - (float(trace.width_mm) / 2.0)
                elif seg.intersects(outline_poly):
                    clearance = 0.0
                else:
                    clearance = -float(seg.distance(boundary))
                if clearance < min_clear - eps:
                    witness = nearest_points(seg, boundary)[0]
                    t_subj = _format_trace_subject_zh(trace.net, trace.layer)
                    violations.append(
                        _make_finding(
                            rule_id="CONSTRAINT_EDGE_CLEARANCE",
                            severity="error",
                            message=(
                                f"Trace on net '{trace.net}' ({trace.layer}) has edge clearance "
                                f"{clearance:.3f} mm < {min_clear:.3f} mm."
                            ),
                            net=trace.net or None,
                            layer=trace.layer or None,
                            x_mm=float(witness.x),
                            y_mm=float(witness.y),
                            measured=clearance,
                            limit=min_clear,
                            subject_zh=t_subj,
                            limit_op="min",
                            unit_override="mm",
                            rule_source_zh=edge_rule_src,
                            is_default_rule=False,
                            headline_override=f"离板边太近：{t_subj}",
                        )
                    )

            for via in board.vias:
                pt = Point(via.x_mm, via.y_mm)
                radius = max(float(via.pad_mm), float(via.drill_mm), 0.0) / 2.0
                if outline_poly.covers(pt):
                    clearance = float(pt.distance(boundary)) - radius
                else:
                    clearance = -float(pt.distance(boundary))
                if clearance < min_clear - eps:
                    v_subj = _format_via_subject_zh(via.net)
                    violations.append(
                        _make_finding(
                            rule_id="CONSTRAINT_EDGE_CLEARANCE",
                            severity="error",
                            message=(
                                f"Via on net '{via.net}' at ({via.x_mm:.2f}, {via.y_mm:.2f}) "
                                f"has edge clearance {clearance:.3f} mm < {min_clear:.3f} mm."
                            ),
                            net=via.net or None,
                            layer=via.start_layer or None,
                            x_mm=float(via.x_mm),
                            y_mm=float(via.y_mm),
                            measured=clearance,
                            limit=min_clear,
                            subject_zh=v_subj,
                            limit_op="min",
                            unit_override="mm",
                            rule_source_zh=edge_rule_src,
                            is_default_rule=False,
                            headline_override=f"离板边太近：{v_subj}",
                        )
                    )

            for pad in board.pads:
                if pad.refdes and pad.refdes in exempt_refs:
                    continue
                geom = _pad_box_or_point(pad)
                if outline_poly.covers(geom):
                    clearance = float(geom.distance(boundary))
                elif geom.intersects(outline_poly):
                    clearance = 0.0
                else:
                    clearance = -float(geom.distance(boundary))
                if clearance < min_clear - eps:
                    p_subj = _format_pad_subject_zh(pad)
                    violations.append(
                        _make_finding(
                            rule_id="CONSTRAINT_EDGE_CLEARANCE",
                            severity="error",
                            message=(
                                f"Pad {pad.refdes}.{pad.pin} ({pad.layer}) has edge clearance "
                                f"{clearance:.3f} mm < {min_clear:.3f} mm."
                            ),
                            net=pad.net or None,
                            refdes=pad.refdes or None,
                            layer=pad.layer or None,
                            x_mm=float(pad.x_mm),
                            y_mm=float(pad.y_mm),
                            measured=clearance,
                            limit=min_clear,
                            subject_zh=p_subj,
                            limit_op="min",
                            unit_override="mm",
                            rule_source_zh=edge_rule_src,
                            is_default_rule=False,
                            headline_override=f"离板边太近：{p_subj}",
                        )
                    )

            for poly in board.polygons:
                poly_geom = _build_copper_polygon_geom(poly)
                if poly_geom is None:
                    continue
                if outline_poly.covers(poly_geom):
                    clearance = float(poly_geom.distance(boundary))
                elif poly_geom.intersects(outline_poly):
                    clearance = 0.0
                else:
                    clearance = -float(poly_geom.distance(boundary))
                if clearance < min_clear - eps:
                    witness = nearest_points(poly_geom, boundary)[0]
                    pour_subj = _format_pour_subject_zh(poly)
                    violations.append(
                        _make_finding(
                            rule_id="CONSTRAINT_EDGE_CLEARANCE",
                            severity="error",
                            message=(
                                f"Copper pour on net '{poly.net}' ({poly.layer}) has edge "
                                f"clearance {clearance:.3f} mm < {min_clear:.3f} mm."
                            ),
                            net=poly.net or None,
                            layer=poly.layer or None,
                            x_mm=float(witness.x),
                            y_mm=float(witness.y),
                            measured=clearance,
                            limit=min_clear,
                            subject_zh=pour_subj,
                            limit_op="min",
                            unit_override="mm",
                            rule_source_zh=edge_rule_src,
                            is_default_rule=False,
                            headline_override=f"离板边太近：{pour_subj}",
                        )
                    )

    # 3) Minimum trace width (global default + per-net overrides)
    default_tw = cfg.min_trace_width_mm.default
    by_net_tw = cfg.min_trace_width_mm.by_net
    if default_tw is not None or by_net_tw:
        for trace in board.traces:
            is_by_net = bool(trace.net and trace.net in by_net_tw)
            limit_w = by_net_tw[trace.net] if is_by_net else default_tw
            if limit_w is not None and float(trace.width_mm) < float(limit_w) - eps:
                mid_x = 0.5 * (float(trace.start_mm[0]) + float(trace.end_mm[0]))
                mid_y = 0.5 * (float(trace.start_mm[1]) + float(trace.end_mm[1]))
                lim_val = float(limit_w)
                t_subj = _format_trace_subject_zh(trace.net, trace.layer)
                tw_src = (
                    f"S4 项目规则：网络 {trace.net} 专属最小线宽（要求 ≥ {lim_val:g} mm）"
                    if is_by_net
                    else f"S4 项目规则：全局最小线宽（要求 ≥ {lim_val:g} mm）"
                )
                violations.append(
                    _make_finding(
                        rule_id="CONSTRAINT_MIN_TRACE_WIDTH",
                        severity="error",
                        message=(
                            f"Trace on net '{trace.net}' ({trace.layer}) width "
                            f"{trace.width_mm:.3f} mm < minimum {lim_val:.3f} mm."
                        ),
                        net=trace.net or None,
                        layer=trace.layer or None,
                        x_mm=mid_x,
                        y_mm=mid_y,
                        measured=float(trace.width_mm),
                        limit=lim_val,
                        subject_zh=t_subj,
                        limit_op="min",
                        unit_override="mm",
                        rule_source_zh=tw_src,
                        is_default_rule=False,
                        headline_override=f"走线过细：{t_subj}",
                    )
                )

    # 4) Minimum via count per net
    for net_name, min_vias in sorted(cfg.min_via_count_per_net.items()):
        actual_vias = len(board.vias_on_net(net_name))
        if actual_vias < int(min_vias):
            witness_x: float | None = None
            witness_y: float | None = None
            net_pads = board.pads_on_net(net_name)
            if net_pads:
                witness_x = float(net_pads[0].x_mm)
                witness_y = float(net_pads[0].y_mm)
            else:
                net_traces = board.traces_on_net(net_name)
                if net_traces:
                    witness_x = float(net_traces[0].start_mm[0])
                    witness_y = float(net_traces[0].start_mm[1])
            net_subj = f"网络 {net_name}"
            violations.append(
                _make_finding(
                    rule_id="CONSTRAINT_MIN_VIA_COUNT",
                    severity="error",
                    message=(
                        f"Net '{net_name}' has {actual_vias} via(s), below required "
                        f"minimum {min_vias}."
                    ),
                    net=net_name,
                    x_mm=witness_x,
                    y_mm=witness_y,
                    measured=actual_vias,
                    limit=int(min_vias),
                    subject_zh=net_subj,
                    limit_op="min",
                    unit_override="个",
                    rule_source_zh=(
                        f"S4 项目规则：网络 {net_name} 最少过孔数（要求 ≥ {int(min_vias)} 个）"
                    ),
                    is_default_rule=False,
                    headline_override=f"过孔数量不足：网络 {net_name}",
                )
            )

    # 5) Keepout polygon overlap check (traces, vias, pads, copper pours)
    if cfg.forbidden_keepout_overlap and board.keepouts:
        keepout_rule_src = "S4 默认基础规则：禁止受限图元侵入对应禁布区"
        valid_keepouts: list[tuple[KeepoutRegion, Any]] = []
        for keepout in board.keepouts:
            if len(keepout.exterior_mm) < 3:
                continue
            ko_poly = Polygon(keepout.exterior_mm)
            if not ko_poly.is_valid:
                ko_poly = ko_poly.buffer(0)
            if ko_poly.is_empty:
                continue
            valid_keepouts.append((keepout, ko_poly))
        total_keepouts = len(valid_keepouts)

        for ko_idx, (keepout, ko_poly) in enumerate(valid_keepouts, start=1):
            ko_target_zh, ko_nearby, ko_bbox = _describe_keepout_location_zh(
                keepout,
                ko_poly,
                board,
                keepout_idx=ko_idx,
                total_keepouts=total_keepouts,
            )

            if _keepout_prohibits(keepout, "trace"):
                for trace in board.traces:
                    if not _keepout_matches_layer(keepout.layer, trace.layer):
                        continue
                    seg = LineString([trace.start_mm, trace.end_mm])
                    half_w = max(float(trace.width_mm) / 2.0, 1e-4)
                    trace_geom = seg.buffer(half_w) if seg.length > 0 else seg
                    if ko_poly.intersects(trace_geom):
                        inter = ko_poly.intersection(trace_geom)
                        if not inter.is_empty and (
                            getattr(inter, "area", 0.0) > 1e-8 or getattr(inter, "length", 0.0) > 0
                        ):
                            rep = inter.representative_point()
                            ov_bbox = [round(float(v), 3) for v in inter.bounds]
                            t_subj = _format_trace_subject_zh(
                                trace.net, trace.layer, trace.width_mm
                            )
                            violations.append(
                                _make_finding(
                                    rule_id="CONSTRAINT_KEEPOUT_OVERLAP",
                                    severity="error",
                                    message=(
                                        f"Trace on net '{trace.net}' ({trace.layer}) overlaps "
                                        f"keepout '{keepout.reason}'."
                                    ),
                                    net=trace.net or None,
                                    layer=trace.layer or None,
                                    x_mm=float(rep.x),
                                    y_mm=float(rep.y),
                                    measured=float(getattr(inter, "area", 0.0)),
                                    limit=0.0,
                                    subject_zh=t_subj,
                                    target_zh=ko_target_zh,
                                    limit_op="zero",
                                    unit_override="mm²",
                                    rule_source_zh=keepout_rule_src,
                                    is_default_rule=True,
                                    headline_override=(
                                        f"进入禁止区域：{t_subj} 侵入 {ko_target_zh}"
                                    ),
                                    extra={
                                        "object_kind": "trace",
                                        "object_kind_zh": "走线",
                                        "keepout_bbox_mm": ko_bbox,
                                        "overlap_bbox_mm": ov_bbox,
                                        "nearby_refdes": ko_nearby or None,
                                    },
                                )
                            )

            if _keepout_prohibits(keepout, "via"):
                for via in board.vias:
                    via_spans_layer = (
                        _keepout_matches_layer(keepout.layer, via.start_layer)
                        or _keepout_matches_layer(keepout.layer, via.end_layer)
                        or (via.start_layer != via.end_layer)
                    )
                    if not via_spans_layer:
                        continue
                    radius = max(float(via.pad_mm) / 2.0, float(via.drill_mm) / 2.0, 1e-4)
                    via_geom = Point(via.x_mm, via.y_mm).buffer(radius)
                    if ko_poly.intersects(via_geom):
                        inter = ko_poly.intersection(via_geom)
                        if not inter.is_empty and getattr(inter, "area", 0.0) > 1e-8:
                            ov_bbox = [round(float(v), 3) for v in inter.bounds]
                            v_subj = _format_via_subject_zh(
                                via.net, drill_mm=via.drill_mm, pad_mm=via.pad_mm
                            )
                            violations.append(
                                _make_finding(
                                    rule_id="CONSTRAINT_KEEPOUT_OVERLAP",
                                    severity="error",
                                    message=(
                                        f"Via on net '{via.net}' at ({via.x_mm:.2f}, "
                                        f"{via.y_mm:.2f}) overlaps keepout '{keepout.reason}'."
                                    ),
                                    net=via.net or None,
                                    layer=keepout.layer or via.start_layer or None,
                                    x_mm=float(via.x_mm),
                                    y_mm=float(via.y_mm),
                                    measured=float(getattr(inter, "area", 0.0)),
                                    limit=0.0,
                                    subject_zh=v_subj,
                                    target_zh=ko_target_zh,
                                    limit_op="zero",
                                    unit_override="mm²",
                                    rule_source_zh=keepout_rule_src,
                                    is_default_rule=True,
                                    headline_override=(
                                        f"进入禁止区域：{v_subj} 侵入 {ko_target_zh}"
                                    ),
                                    extra={
                                        "object_kind": "via",
                                        "object_kind_zh": "过孔",
                                        "keepout_bbox_mm": ko_bbox,
                                        "overlap_bbox_mm": ov_bbox,
                                        "nearby_refdes": ko_nearby or None,
                                    },
                                )
                            )

            if _keepout_prohibits(keepout, "pad"):
                for pad in board.pads:
                    pad_matches = (
                        _keepout_matches_layer(keepout.layer, pad.layer) or float(pad.drill_mm) > 0
                    )
                    if not pad_matches:
                        continue
                    hw = max(float(pad.width_mm) / 2.0, 1e-4)
                    hh = max(float(pad.height_mm) / 2.0, 1e-4)
                    pad_geom = box(pad.x_mm - hw, pad.y_mm - hh, pad.x_mm + hw, pad.y_mm + hh)
                    if ko_poly.intersects(pad_geom):
                        inter = ko_poly.intersection(pad_geom)
                        if not inter.is_empty and getattr(inter, "area", 0.0) > 1e-8:
                            ov_bbox = [round(float(v), 3) for v in inter.bounds]
                            p_subj = _format_pad_subject_zh(pad)
                            pad_nearby = list(ko_nearby)
                            if pad.refdes and pad.refdes not in pad_nearby:
                                pad_nearby.insert(0, pad.refdes)
                            violations.append(
                                _make_finding(
                                    rule_id="CONSTRAINT_KEEPOUT_OVERLAP",
                                    severity="error",
                                    message=(
                                        f"Pad {pad.refdes}.{pad.pin} ({pad.layer}) overlaps "
                                        f"keepout '{keepout.reason}'."
                                    ),
                                    net=pad.net or None,
                                    refdes=pad.refdes or None,
                                    layer=pad.layer or None,
                                    x_mm=float(pad.x_mm),
                                    y_mm=float(pad.y_mm),
                                    measured=float(getattr(inter, "area", 0.0)),
                                    limit=0.0,
                                    subject_zh=p_subj,
                                    target_zh=ko_target_zh,
                                    limit_op="zero",
                                    unit_override="mm²",
                                    rule_source_zh=keepout_rule_src,
                                    is_default_rule=True,
                                    headline_override=(
                                        f"进入禁止区域：{p_subj} 侵入 {ko_target_zh}"
                                    ),
                                    extra={
                                        "object_kind": "pad",
                                        "object_kind_zh": "焊盘",
                                        "keepout_bbox_mm": ko_bbox,
                                        "overlap_bbox_mm": ov_bbox,
                                        "nearby_refdes": pad_nearby or None,
                                    },
                                )
                            )

            if _keepout_prohibits(keepout, "pour"):
                for poly in board.polygons:
                    if not _keepout_matches_layer(keepout.layer, poly.layer):
                        continue
                    poly_geom = _build_copper_polygon_geom(poly)
                    if poly_geom is None:
                        continue
                    if ko_poly.intersects(poly_geom):
                        inter = ko_poly.intersection(poly_geom)
                        if not inter.is_empty and getattr(inter, "area", 0.0) > 1e-8:
                            rep = inter.representative_point()
                            ov_bbox = [round(float(v), 3) for v in inter.bounds]
                            pour_subj = _format_pour_subject_zh(poly)
                            violations.append(
                                _make_finding(
                                    rule_id="CONSTRAINT_KEEPOUT_OVERLAP",
                                    severity="error",
                                    message=(
                                        f"Copper pour on net '{poly.net}' ({poly.layer}) overlaps "
                                        f"keepout '{keepout.reason}'."
                                    ),
                                    net=poly.net or None,
                                    layer=poly.layer or keepout.layer or None,
                                    x_mm=float(rep.x),
                                    y_mm=float(rep.y),
                                    measured=float(getattr(inter, "area", 0.0)),
                                    limit=0.0,
                                    subject_zh=pour_subj,
                                    target_zh=ko_target_zh,
                                    limit_op="zero",
                                    unit_override="mm²",
                                    rule_source_zh=keepout_rule_src,
                                    is_default_rule=True,
                                    headline_override=(
                                        f"进入禁止区域：{pour_subj} 侵入 {ko_target_zh}"
                                    ),
                                    extra={
                                        "object_kind": "pour",
                                        "object_kind_zh": "铺铜",
                                        "keepout_bbox_mm": ko_bbox,
                                        "overlap_bbox_mm": ov_bbox,
                                        "nearby_refdes": ko_nearby or None,
                                    },
                                )
                            )

    # 6) Required BOM fields & disallowed DNP nets
    bom_rows = bom if bom is not None else _bom_rows_from_board(board)
    if cfg.required_bom_fields:
        for row in bom_rows:
            if bool(row.get("dnp")):
                continue
            refdes = str(row.get("refdes") or "")
            for field_name in cfg.required_bom_fields:
                raw_val = row.get(field_name)
                if raw_val is None or (isinstance(raw_val, str) and not raw_val.strip()):
                    violations.append(
                        _make_finding(
                            rule_id="CONSTRAINT_REQUIRED_BOM_FIELD",
                            severity="error",
                            message=(
                                f"Component '{refdes}' is missing required BOM field "
                                f"'{field_name}'."
                            ),
                            refdes=refdes or None,
                            layer=str(row.get("layer") or "") or None,
                            x_mm=(
                                float(row["x_mm"])
                                if isinstance(row.get("x_mm"), (int, float))
                                else None
                            ),
                            y_mm=(
                                float(row["y_mm"])
                                if isinstance(row.get("y_mm"), (int, float))
                                else None
                            ),
                            measured="",
                            limit=field_name,
                            subject_zh=f"器件 {refdes}" if refdes else "BOM 器件",
                            rule_source_zh=f"S4 项目规则：BOM 必填字段（要求填写 {field_name}）",
                            is_default_rule=False,
                        )
                    )

    if cfg.disallowed_dnp_nets:
        disallowed = set(cfg.disallowed_dnp_nets)
        dnp_rows = {
            str(row.get("refdes")): row
            for row in bom_rows
            if bool(row.get("dnp")) and row.get("refdes")
        }
        if dnp_rows:
            seen_pairs: set[tuple[str, str]] = set()
            for pad in board.pads:
                if pad.refdes in dnp_rows and pad.net in disallowed:
                    pair = (pad.refdes, pad.net)
                    if pair in seen_pairs:
                        continue
                    seen_pairs.add(pair)
                    violations.append(
                        _make_finding(
                            rule_id="CONSTRAINT_DISALLOWED_DNP_NET",
                            severity="error",
                            message=(
                                f"DNP component '{pad.refdes}' is connected to disallowed "
                                f"net '{pad.net}'."
                            ),
                            net=pad.net,
                            refdes=pad.refdes,
                            layer=pad.layer or None,
                            x_mm=float(pad.x_mm),
                            y_mm=float(pad.y_mm),
                            measured="DNP",
                            limit="populated",
                            subject_zh=f"不贴装器件 {pad.refdes}（网络 {pad.net}）",
                            rule_source_zh=(
                                f"S4 项目规则：关键网络禁止挂载不贴装器件（{pad.net}）"
                            ),
                            is_default_rule=False,
                        )
                    )

    violations.sort(
        key=lambda v: (
            str(v.get("rule_id") or ""),
            str(v.get("layer") or ""),
            str(v.get("net") or ""),
            str(v.get("refdes") or ""),
            float(v["x_mm"]) if v.get("x_mm") is not None else 0.0,
            float(v["y_mm"]) if v.get("y_mm") is not None else 0.0,
            str(v.get("message") or ""),
        )
    )
    return violations


# ---------------------------------------------------------------------------
# Waiver Matching & Expiry Evaluation
# ---------------------------------------------------------------------------
def _waiver_matches_finding(waiver: WaiverEntry, finding: Mapping[str, Any]) -> bool:
    rule_id = str(finding.get("rule_id") or "")
    if not fnmatch.fnmatchcase(rule_id.upper(), waiver.rule_id.upper()):
        return False

    scope = waiver.scope.strip()
    if not scope or scope == "*":
        return True

    if ":" in scope:
        prefix, pattern = scope.split(":", 1)
        key = prefix.strip().lower()
        target_val = str(finding.get(key) or "")
        return bool(target_val) and fnmatch.fnmatchcase(target_val, pattern.strip())

    for key in ("net", "refdes", "layer", "stage"):
        val = str(finding.get(key) or "")
        if val and fnmatch.fnmatchcase(val, scope):
            return True
    return False


def _apply_waivers(
    findings: list[dict[str, Any]],
    waivers: list[WaiverEntry],
    *,
    today: date,
    fail_on_expired_waivers: bool,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], list[dict[str, Any]]]:
    """Partition findings into active & waived, plus emit findings for expired waivers."""
    active_waivers: list[WaiverEntry] = []
    expired_findings: list[dict[str, Any]] = []

    for waiver in waivers:
        if waiver.expires_on is not None:
            exp_date = date.fromisoformat(waiver.expires_on)
            if exp_date < today:
                expired_findings.append(
                    _make_finding(
                        rule_id="WAIVER_EXPIRED",
                        severity="error" if fail_on_expired_waivers else "warning",
                        stage="waivers",
                        message=(
                            f"Waiver for rule '{waiver.rule_id}' (scope '{waiver.scope}', "
                            f"approved_by '{waiver.approved_by or 'unknown'}') expired on "
                            f"{waiver.expires_on}."
                        ),
                        measured=today.isoformat(),
                        limit=waiver.expires_on,
                    )
                )
                continue
        active_waivers.append(waiver)

    remaining: list[dict[str, Any]] = []
    waived: list[dict[str, Any]] = []
    for finding in findings:
        if finding.get("waived_by") is not None:
            waived.append(dict(finding))
            continue
        matched: WaiverEntry | None = None
        for waiver in active_waivers:
            if _waiver_matches_finding(waiver, finding):
                matched = waiver
                break
        if matched is not None:
            entry = dict(finding)
            entry["waived_by"] = matched.to_dict()
            waived.append(entry)
        else:
            remaining.append(finding)

    remaining.extend(expired_findings)
    return remaining, waived, expired_findings


# ---------------------------------------------------------------------------
# Lightweight Fallback Semantic Diff (used only if vcs.semantic_diff absent)
# ---------------------------------------------------------------------------
def _fallback_semantic_diff(base_path: Path, head_path: Path) -> dict[str, Any]:
    """Minimal deterministic diff fallback when `eprjphys.vcs.semantic_diff` is not installed."""
    base_b = load_board(base_path)
    head_b = load_board(head_path)

    base_comps = {c.refdes: c for c in base_b.components if c.refdes}
    head_comps = {c.refdes: c for c in head_b.components if c.refdes}
    removed_comps = sorted(set(base_comps) - set(head_comps))
    added_comps = sorted(set(head_comps) - set(base_comps))

    base_nets = set(base_b.nets)
    head_nets = set(head_b.nets)
    removed_nets = sorted(base_nets - head_nets)
    added_nets = sorted(head_nets - base_nets)

    critical = 0
    high = 0
    medium = 0
    ecn_items: list[dict[str, Any]] = []

    for net in removed_nets:
        is_crit = bool(base_b.nets[net].is_power or base_b.nets[net].is_ground)
        sev = "critical" if is_crit else "high"
        if is_crit:
            critical += 1
        else:
            high += 1
        ecn_items.append(
            {
                "id": f"ECN-NET-REM-{net}",
                "severity": sev,
                "category": "netlist",
                "title": f"Removed net {net}",
                "net": net,
            }
        )

    for ref in removed_comps:
        is_ic = ref.upper().startswith(("U", "IC", "J"))
        sev = "critical" if is_ic else "high"
        if is_ic:
            critical += 1
        else:
            high += 1
        ecn_items.append(
            {
                "id": f"ECN-BOM-REM-{ref}",
                "severity": sev,
                "category": "bom",
                "title": f"Removed component {ref}",
                "refdes": ref,
            }
        )

    for ref in sorted(set(base_comps) & set(head_comps)):
        bc, hc = base_comps[ref], head_comps[ref]
        if bc.footprint != hc.footprint:
            sev = "critical" if ref.upper().startswith(("U", "IC", "J")) else "high"
            if sev == "critical":
                critical += 1
            else:
                high += 1
            ecn_items.append(
                {
                    "id": f"ECN-BOM-FP-{ref}",
                    "severity": sev,
                    "category": "bom",
                    "title": f"Footprint changed on {ref}: {bc.footprint} -> {hc.footprint}",
                    "refdes": ref,
                }
            )
        elif bc.value != hc.value:
            high += 1
            ecn_items.append(
                {
                    "id": f"ECN-BOM-VAL-{ref}",
                    "severity": "high",
                    "category": "bom",
                    "title": f"Value changed on {ref}: {bc.value} -> {hc.value}",
                    "refdes": ref,
                }
            )
        elif math.hypot(hc.x_mm - bc.x_mm, hc.y_mm - bc.y_mm) > 0.2:
            medium += 1
            ecn_items.append(
                {
                    "id": f"ECN-PLC-{ref}",
                    "severity": "medium",
                    "category": "placement",
                    "title": f"Component {ref} moved",
                    "refdes": ref,
                }
            )

    total_changes = len(ecn_items) + len(added_comps) + len(added_nets)
    return {
        "schema_version": "eprjphys/vcs-diff/v1",
        "summary": {
            "total_changes": total_changes,
            "risk_counts": {
                "critical": critical,
                "high": high,
                "medium": medium,
                "low": 0,
            },
            "bom_added": len(added_comps),
            "bom_removed": len(removed_comps),
            "net_added": len(added_nets),
            "net_removed": len(removed_nets),
            "unchanged_canonical": total_changes == 0,
        },
        "ecn_items": ecn_items,
        "physics_attribution": [],
    }


def _compact_semantic_summary(diff_result: Mapping[str, Any]) -> dict[str, Any]:
    try:
        from eprjphys.vcs.semantic_diff import to_ai_summary

        return dict(to_ai_summary(dict(diff_result), top_k=20))
    except Exception:
        summary = dict(diff_result.get("summary") or {})
        ecn_items = list(diff_result.get("ecn_items") or [])[:20]
        return {
            "schema_version": diff_result.get("schema_version", "eprjphys/vcs-diff/v1"),
            "summary": summary,
            "ecn_items": ecn_items,
            "physics_attribution": list(diff_result.get("physics_attribution") or []),
        }


# ---------------------------------------------------------------------------
# 2. Multi-Stage Signoff CI/CD Runner
# ---------------------------------------------------------------------------
def _resolve_required_stages(gates: GatesConfig) -> frozenset[str]:
    """Stage names whose skipping fails sign-off (manifest override or default)."""
    refs = getattr(gates, "required_stages", None)
    if refs is None:
        return frozenset(DEFAULT_REQUIRED_STAGES)
    names = {normalize_stage_ref(ref) for ref in refs}
    return frozenset(n for n in names if n is not None)


def _annotate_blocking(
    findings: list[dict[str, Any]],
    *,
    waived: bool,
) -> list[dict[str, Any]]:
    """Stamp each finding with *why* it does or does not block sign-off (in place)."""
    for f in findings:
        if waived:
            f["blocks_signoff"] = False
            f["blocking_reason"] = "waived"
        elif str(f.get("severity") or "").lower() == "error":
            f["blocks_signoff"] = True
            f["blocking_reason"] = "severity_error"
        else:
            f["blocks_signoff"] = False
            f["blocking_reason"] = "severity_below_error"
    return findings


def _build_signoff(
    *,
    overall_status: str,
    stage_records: list[dict[str, Any]],
    active_findings: list[dict[str, Any]],
    waived_findings: list[dict[str, Any]],
    require_full_signoff: bool = False,
    conditional_reasons: list[str] | None = None,
) -> dict[str, Any]:
    """Derive the graded sign-off verdict (full/conditional/waived/warn/fail/error).

    Precedence: ``error`` > ``fail`` (unwaived error finding or a skipped *required*
    stage) > ``waived`` (passes only thanks to waivers) > ``warn`` > ``conditional``
    (an optional stage such as S5 native DRC did not execute, or 3D model coverage
    is partial with ``strict_3d_models=False``) > ``full``.
    """
    executed = [r for r in stage_records if r.get("status") != "skipped"]
    skipped = [r for r in stage_records if r.get("status") == "skipped"]
    required_skipped = [str(r.get("id")) for r in skipped if r.get("required")]
    optional_skipped = [str(r.get("id")) for r in skipped if not r.get("required")]
    blocking_count = sum(1 for f in active_findings if f.get("blocks_signoff"))
    cond_reasons = list(conditional_reasons or [])
    non_coverage_warnings = [
        f
        for f in active_findings
        if str(f.get("severity") or "").lower() == "warning"
        and str(f.get("rule_id") or "") != "COLLISION3D_NO_3D_MODEL"
    ]

    if overall_status == "error":
        level = "error"
    elif overall_status == "fail" or required_skipped:
        level = "fail"
    elif waived_findings:
        level = "waived"
    elif cond_reasons and not non_coverage_warnings:
        level = "conditional"
    elif overall_status == "warn":
        level = "warn"
    elif optional_skipped or cond_reasons:
        level = "conditional"
    else:
        level = "full"

    out = {
        "level": level,
        "stages_executed": len(executed),
        "stages_total": len(stage_records),
        "required_stages": [str(r.get("id")) for r in stage_records if r.get("required")],
        "optional_skipped": optional_skipped,
        "required_skipped": required_skipped,
        "waived_count": len(waived_findings),
        "blocking_count": blocking_count,
        "blocking_policy": SIGNOFF_BLOCKING_POLICY,
        "require_full_signoff": bool(require_full_signoff),
    }
    if cond_reasons:
        out["conditional_reasons"] = cond_reasons
    return out


def _release_review(report: Mapping[str, Any]) -> dict[str, Any]:
    """Separate automated release evidence from success under a selected CI policy."""
    metrics = report.get("metrics") or {}
    signoff = report.get("signoff") or {}
    review = report.get("design_review") or {}
    gaps = []
    if report.get("target") != "tapeout-signoff":
        gaps.append("not_release_target")
    if not report.get("source_integrity_verified"):
        gaps.append("source_unverified")
    if not any(
        s.get("name") == "native_drc" and s.get("executed")
        for s in report.get("stages", ())
    ):
        gaps.append("native_drc_missing")
    if metrics.get("electrical_errors") is None:
        gaps.append("schematic_erc_or_netcheck_missing")
    elif metrics["electrical_errors"]:
        gaps.append("electrical_errors")
    if metrics.get("impedance_violations") is None:
        gaps.append("impedance_scan_missing")
    elif metrics["impedance_violations"]:
        gaps.append("impedance_violations")
    if not review or review.get("incomplete", True):
        gaps.append("physical_review_incomplete")
    if signoff.get("level") != "full" or report.get("exit_code") != 0:
        gaps.append("signoff_not_full")
    return {
        "scope": "automated_checks",
        "ready": not gaps,
        "gaps": gaps,
        "warning_count": sum(f.get("severity") == "warning" for f in report.get("findings", ())),
        "impedance_violations": metrics.get("impedance_violations"),
        "electrical_errors": metrics.get("electrical_errors"),
    }


def _ci_conditions(target_cfg: TargetConfig) -> dict[str, Any]:
    """Operating conditions of a CI target (feeds ledger `conditions_hash`)."""
    return {
        "target": target_cfg.name,
        "dx_mm": float(target_cfg.dx_mm),
        "coupled": bool(target_cfg.coupled),
        "include_return_path": bool(target_cfg.include_return_path),
        "include_impedance": bool(target_cfg.include_impedance),
    }


def _config_error_report(
    *,
    board_path: str | Path,
    target: str,
    project_name: str,
    messages: list[str],
    started_at: float,
) -> dict[str, Any]:
    findings = [
        _make_finding(
            rule_id="CI_CONFIG_ERROR",
            severity="error",
            stage="config",
            message=msg,
        )
        for msg in messages
    ]
    return {
        "schema_version": CI_REPORT_SCHEMA_VERSION,
        "status": "error",
        "exit_code": 2,
        "target": target,
        "target_label": format_target_label_zh(target),
        "project": project_name,
        "board": Path(board_path).name,
        "source_sha256": "",
        "source_integrity_verified": False,
        "stages": [],
        "findings": _annotate_blocking(findings, waived=False),
        "waived_findings": [],
        "metrics": {},
        "physics_diff": None,
        "semantic_diff_summary": None,
        "signoff": _build_signoff(
            overall_status="error",
            stage_records=[],
            active_findings=findings,
            waived_findings=[],
        ),
        "artifacts": {},
        "duration_ms": _q((time.perf_counter() - started_at) * 1000.0, 2) or 0.0,
    }


def _resolve_design_json(
    constraints: ConstraintsConfig,
    *,
    manifest_path: Path | None,
    board_path: Path,
) -> dict[str, Any] | None:
    """Load optional ``design.json`` referenced by ``constraints.design_json``."""
    raw_ref = getattr(constraints, "design_json", None)
    if not raw_ref:
        return None
    candidates: list[Path] = []
    ref_p = Path(str(raw_ref))
    if ref_p.is_absolute():
        candidates.append(ref_p)
    else:
        if manifest_path is not None:
            candidates.append(manifest_path.parent / ref_p)
        base_dir = board_path if board_path.is_dir() else board_path.parent
        candidates.append(base_dir / ref_p)
    for cand in candidates:
        if cand.is_file():
            try:
                loaded = json.loads(cand.read_text(encoding="utf-8"))
                if isinstance(loaded, dict):
                    return loaded
            except (OSError, json.JSONDecodeError):
                return None
    return None


def _is_jlc_container_path(board_path: Path) -> bool:
    """Return True for JLC ``.eprj3`` directories/index files or ``.epro2`` archives."""
    if board_path.is_dir():
        return True
    return board_path.suffix.lower() in {".eprj3", ".epro2"}


def _resolve_intent_path(
    manifest: ProjectManifest,
    *,
    manifest_path: Path | None,
    board_path: Path,
) -> Path | None:
    if not manifest.project.intent:
        return None
    raw = Path(manifest.project.intent)
    if raw.is_absolute():
        return raw if raw.is_file() else None
    if manifest_path is not None:
        candidate = manifest_path.parent / raw
        if candidate.is_file():
            return candidate
    candidate = board_path.parent / raw
    return candidate if candidate.is_file() else None


def _layout_checks(
    board,
    intent,
    stage_id,
    *,
    layout_limit_overrides: Mapping[str, Any] | None = None,
):
    """Surface the same measured rows as readiness; do not truncate at the CI boundary."""
    from eprjphys.solvers.board_studies import study_board

    studied = study_board(board, intent, {})
    if layout_limit_overrides:
        from eprjphys.core.layout_limits import resolve_layout_limits
        from eprjphys.report.summary import layout_summary
        from eprjphys.solvers.layout_pitfalls import audit_layout

        resolved_limits = resolve_layout_limits(layout_limit_overrides)
        layout = layout_summary(
            audit_layout(studied, intent, layout_limits=resolved_limits),
            layout_limits=resolved_limits,
        )
    else:
        from eprjphys.pipeline import run_layout_audit

        layout = run_layout_audit(studied, intent)
    rows = []
    for row in layout["findings"]:
        finding = _make_finding(
            rule_id=row["rule_code"],
            severity="warning",
            message=(
                f"{row['headline']} {row['measured_text']}。{row['why']} {row['fix_suggestion']}"
            ),
            stage=stage_id,
            net=row["net"],
            refdes=row["refdes"] or None,
        )
        finding.update(row, fix_hint=row["fix_suggestion"])
        rows.append(finding)
    return rows, {
        "layout_findings_count": layout["finding_count"],
        "layout_skipped_count": sum(layout["skipped"].values()),
        "layout_checks_count": sum(layout["checked"].values()),
    }


def _evaluate_rail_gates(
    rail_scan: Any, gates: GatesConfig, stage_id: str
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    findings: list[dict[str, Any]] = []
    rails = list(getattr(rail_scan, "rails", []))

    worst_ir_drop_mv: float | None = None
    worst_temp_rise_c: float | None = None

    for rail in rails:
        drop_mv = float(rail.max_drop_mv)
        if worst_ir_drop_mv is None or drop_mv > worst_ir_drop_mv:
            worst_ir_drop_mv = drop_mv
        if gates.max_ir_drop_mv is not None and drop_mv > float(gates.max_ir_drop_mv):
            findings.append(
                _make_finding(
                    rule_id="GATE_MAX_IR_DROP_MV",
                    severity="error",
                    stage=stage_id,
                    net=rail.net,
                    message=(
                        f"Rail '{rail.net}' max IR-drop {drop_mv:.2f} mV exceeds budget "
                        f"{gates.max_ir_drop_mv:.2f} mV."
                    ),
                    measured=drop_mv,
                    limit=float(gates.max_ir_drop_mv),
                )
            )
        if rail.peak_temp_rise_c is not None:
            tr = float(rail.peak_temp_rise_c)
            if worst_temp_rise_c is None or tr > worst_temp_rise_c:
                worst_temp_rise_c = tr
            if gates.max_temp_rise_c is not None and tr > float(gates.max_temp_rise_c):
                findings.append(
                    _make_finding(
                        rule_id="GATE_MAX_TEMP_RISE_C",
                        severity="error",
                        stage=stage_id,
                        net=rail.net,
                        message=(
                            f"Rail '{rail.net}' peak temperature rise {tr:.2f} K exceeds "
                            f"budget {gates.max_temp_rise_c:.2f} K."
                        ),
                        measured=tr,
                        limit=float(gates.max_temp_rise_c),
                    )
                )

    return findings, {
        "rails_scanned": len(rails),
        "worst_ir_drop_mv": _q(worst_ir_drop_mv, 3),
        "worst_temp_rise_c": _q(worst_temp_rise_c, 2),
    }


def _evaluate_impedance_gates(
    impedance_summary: Mapping[str, Any] | None, gates: GatesConfig, stage_id: str
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    findings: list[dict[str, Any]] = []
    imp_violations: int | None = None
    if impedance_summary is not None:
        raw_v = impedance_summary.get("violations_count")
        if isinstance(raw_v, (int, float)) and not isinstance(raw_v, bool):
            imp_violations = int(raw_v)
            if gates.max_impedance_violations is not None and imp_violations > int(
                gates.max_impedance_violations
            ):
                findings.append(
                    _make_finding(
                        rule_id="GATE_MAX_IMPEDANCE_VIOLATIONS",
                        severity="error",
                        stage=stage_id,
                        message=(
                            f"Impedance scan reported {imp_violations} violation(s), exceeding "
                            f"budget {gates.max_impedance_violations}."
                        ),
                        measured=imp_violations,
                        limit=int(gates.max_impedance_violations),
                    )
                )

            elif imp_violations > 0 and gates.max_impedance_violations is None:
                findings.append(
                    _make_finding(
                        rule_id="IMPEDANCE_REVIEW_REQUIRED",
                        severity="warning",
                        stage=stage_id,
                        message=(
                            f"Impedance scan reported {imp_violations} violation(s). "
                            "No blocking budget is configured. Review before release."
                        ),
                        measured=imp_violations,
                    )
                )

    return findings, {"impedance_violations": imp_violations}


def _evaluate_diff_gates(
    physics_diff: Mapping[str, Any] | None, gates: GatesConfig, stage_id: str
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    findings: list[dict[str, Any]] = []
    return_path_delta: int | None = None
    physics_verdict: str | None = None
    if physics_diff is not None:
        physics_verdict = str(physics_diff.get("verdict") or "") or None
        for rdiff in physics_diff.get("rail_diffs") or []:
            if not isinstance(rdiff, Mapping):
                continue
            net_name = str(rdiff.get("net") or "")
            delta_mv = rdiff.get("delta_drop_mv")
            before_mv = rdiff.get("before_drop_mv")
            if isinstance(delta_mv, (int, float)) and not isinstance(delta_mv, bool):
                if gates.max_ir_drop_regression_mv is not None and float(delta_mv) > float(
                    gates.max_ir_drop_regression_mv
                ):
                    findings.append(
                        _make_finding(
                            rule_id="GATE_IR_DROP_REGRESSION_MV",
                            severity="error",
                            stage=stage_id,
                            net=net_name or None,
                            message=(
                                f"Rail '{net_name}' IR-drop regressed by +{float(delta_mv):.2f} mV "
                                f"(limit +{gates.max_ir_drop_regression_mv:.2f} mV)."
                            ),
                            measured=float(delta_mv),
                            limit=float(gates.max_ir_drop_regression_mv),
                        )
                    )
                if (
                    gates.max_ir_drop_regression_pct is not None
                    and isinstance(before_mv, (int, float))
                    and not isinstance(before_mv, bool)
                    and float(before_mv) > 0.0
                    and float(delta_mv) > 0.0
                ):
                    pct = (float(delta_mv) / float(before_mv)) * 100.0
                    if pct > float(gates.max_ir_drop_regression_pct):
                        findings.append(
                            _make_finding(
                                rule_id="GATE_IR_DROP_REGRESSION_PCT",
                                severity="error",
                                stage=stage_id,
                                net=net_name or None,
                                message=(
                                    f"Rail '{net_name}' IR-drop regressed by +{pct:.2f}% "
                                    f"(limit +{gates.max_ir_drop_regression_pct:.2f}%)."
                                ),
                                measured=pct,
                                limit=float(gates.max_ir_drop_regression_pct),
                            )
                        )

        for mdelta in physics_diff.get("summary_deltas") or []:
            if not isinstance(mdelta, Mapping):
                continue
            if str(mdelta.get("name") or "") == "return_path_crossings":
                d_val = mdelta.get("delta")
                if isinstance(d_val, (int, float)) and not isinstance(d_val, bool):
                    return_path_delta = int(d_val)
                    if gates.max_return_split_increase is not None and return_path_delta > int(
                        gates.max_return_split_increase
                    ):
                        findings.append(
                            _make_finding(
                                rule_id="GATE_RETURN_SPLIT_INCREASE",
                                severity="error",
                                stage=stage_id,
                                message=(
                                    f"Return-path split crossings increased by "
                                    f"+{return_path_delta} "
                                    f"(limit +{gates.max_return_split_increase})."
                                ),
                                measured=return_path_delta,
                                limit=int(gates.max_return_split_increase),
                            )
                        )

    return findings, {
        "return_path_delta": return_path_delta,
        "physics_verdict": physics_verdict,
    }


def run_ci_pipeline(
    board_path: str | Path,
    *,
    manifest_path: str | Path | None = None,
    manifest: ProjectManifest | None = None,
    target: str = "pr-fast",
    base_board: str | Path | None = None,
    repo_root: str | Path | None = None,
    base_ref: str | None = None,
    out_dir: str | Path | None = None,
    write_visual_diff: bool = False,
    commit_id: str | None = None,
    now_date: str | None = None,
    require_full_signoff: bool = False,
    on_progress: Any | None = None,
    host_drc: Mapping[str, Any] | None = None,
    host_schematic: Mapping[str, Any] | None = None,
    schematic_fetch_diag: Mapping[str, Any] | None = None,
    intent_override: Any | None = None,
    rule_overrides: Mapping[str, Any] | None = None,
    layout_limit_overrides: Mapping[str, Any] | None = None,
    review: dict | None = None,
    settings_blob: str | None = None,
    _inspected_board: tuple[str, BoardGeometry] | None = None,
) -> dict[str, Any]:
    """Execute the multi-stage read-only hardware CI/CD signoff pipeline.

    Exit codes:
    - `0`: pass or warn (no unwaived error gates failed)
    - `1`: one or more unwaived quality/regression/constraint gates failed
    - `2`: configuration, manifest validation, environment, or source-integrity error

    With ``require_full_signoff=True`` an otherwise-passing run whose graded
    ``signoff.level`` is ``conditional`` or ``fail`` (a stage did not execute) exits 1.
    """
    from eprjphys.vcs.archive import materialized_board_path

    if repo_root is not None and manifest_path is None and manifest is None:
        root = Path(repo_root)
        manifest_path = next(
            (root / name for name in ("eprjphys.yaml", "eprjphys.yml") if (root / name).is_file()),
            None,
        )
    with contextlib.ExitStack() as stack:
        board = stack.enter_context(materialized_board_path(board_path))
        base = stack.enter_context(materialized_board_path(base_board)) if base_board else None
        return _run_ci_pipeline(
            board,
            base_board=base,
            manifest_path=manifest_path,
            manifest=manifest,
            target=target,
            repo_root=repo_root,
            base_ref=base_ref,
            out_dir=out_dir,
            write_visual_diff=write_visual_diff,
            commit_id=commit_id,
            now_date=now_date,
            require_full_signoff=require_full_signoff,
            on_progress=on_progress,
            host_drc=host_drc,
            host_schematic=host_schematic,
            schematic_fetch_diag=schematic_fetch_diag,
            intent_override=intent_override,
            rule_overrides=rule_overrides,
            layout_limit_overrides=layout_limit_overrides,
            review=review,
            settings_blob=settings_blob,
            _inspected_board=_inspected_board,
        )


def _run_ci_pipeline(
    board_path: str | Path,
    *,
    manifest_path: str | Path | None = None,
    manifest: ProjectManifest | None = None,
    target: str = "pr-fast",
    base_board: str | Path | None = None,
    repo_root: str | Path | None = None,
    base_ref: str | None = None,
    out_dir: str | Path | None = None,
    write_visual_diff: bool = False,
    commit_id: str | None = None,
    now_date: str | None = None,
    require_full_signoff: bool = False,
    on_progress: Any | None = None,
    host_drc: Mapping[str, Any] | None = None,
    host_schematic: Mapping[str, Any] | None = None,
    schematic_fetch_diag: Mapping[str, Any] | None = None,
    intent_override: Any | None = None,
    rule_overrides: Mapping[str, Any] | None = None,
    layout_limit_overrides: Mapping[str, Any] | None = None,
    review: dict | None = None,
    settings_blob: str | None = None,
    _inspected_board: tuple[str, BoardGeometry] | None = None,
) -> dict[str, Any]:
    started_at = time.perf_counter()
    board_p = Path(board_path)

    # 0) Parse & validate manifest, target, and reference date
    m_path = Path(manifest_path) if manifest_path is not None else None
    if manifest is not None:
        active_manifest = manifest
    elif m_path is not None:
        try:
            active_manifest = load_manifest(m_path)
        except Exception as exc:
            return _config_error_report(
                board_path=board_p,
                target=target,
                project_name="unknown",
                messages=[str(exc)],
                started_at=started_at,
            )
    else:
        active_manifest = default_manifest(board_path=board_p.name)

    if repo_root is not None and not active_manifest.project.intent:
        sidecar = Path(repo_root) / "power-intent.yaml"
        if sidecar.is_file():
            active_manifest = copy.deepcopy(active_manifest)
            active_manifest.project.intent = str(sidecar.resolve())

    val_errors = validate_manifest(active_manifest)
    if val_errors:
        return _config_error_report(
            board_path=board_p,
            target=target,
            project_name=active_manifest.project.name,
            messages=val_errors,
            started_at=started_at,
        )

    if target not in active_manifest.targets:
        return _config_error_report(
            board_path=board_p,
            target=target,
            project_name=active_manifest.project.name,
            messages=[
                f"Unknown CI target '{target}'. Available targets: "
                f"{sorted(active_manifest.targets)}."
            ],
            started_at=started_at,
        )

    if not board_p.exists():
        return _config_error_report(
            board_path=board_p,
            target=target,
            project_name=active_manifest.project.name,
            messages=[f"Board path does not exist: {board_p.name}"],
            started_at=started_at,
        )

    try:
        ref_today = date.fromisoformat(now_date) if now_date else date.today()
    except ValueError:
        return _config_error_report(
            board_path=board_p,
            target=target,
            project_name=active_manifest.project.name,
            messages=[f"Invalid now_date '{now_date}'; expected ISO YYYY-MM-DD."],
            started_at=started_at,
        )

    target_cfg: TargetConfig = active_manifest.targets[target]
    gates: GatesConfig = active_manifest.gates
    eff_rules: dict[str, Any] = dict(active_manifest.rules or {})
    if isinstance(rule_overrides, Mapping):
        eff_rules.update(rule_overrides)
    inband_host_sch = eff_rules.pop("_host_schematic", None)
    inband_sch_diag = eff_rules.pop("_schematic_fetch_diag", None)
    eff_host_schematic: Mapping[str, Any] | None = (
        host_schematic
        if isinstance(host_schematic, Mapping)
        else (inband_host_sch if isinstance(inband_host_sch, Mapping) else None)
    )
    eff_schematic_diag: Mapping[str, Any] | None = (
        schematic_fetch_diag
        if isinstance(schematic_fetch_diag, Mapping)
        else (inband_sch_diag if isinstance(inband_sch_diag, Mapping) else None)
    )
    report_schematic_diag: dict[str, Any] | None = (
        dict(eff_schematic_diag) if eff_schematic_diag is not None else None
    )
    eff_layout_limits: dict[str, Any] = dict(active_manifest.layout_limits or {})
    if isinstance(layout_limit_overrides, Mapping):
        eff_layout_limits.update(layout_limit_overrides)
    # Keep the default fast PR profile cheap. An explicit layout budget is
    # binding there too, without starting the DC and impedance solvers.
    layout_stage = "physics" if "physics" in target_cfg.stages else "constraints"
    if gates.max_layout_findings is not None and layout_stage not in target_cfg.stages:
        return _config_error_report(
            board_path=board_p,
            target=target,
            project_name=active_manifest.project.name,
            messages=["已设置布线风险数量上限，请在此方案中启用物理或约束检查。"],
            started_at=started_at,
        )
    required_stage_names = _resolve_required_stages(gates)

    # Strictly read-only pre-run SHA-256
    source_sha256_before = _compute_path_sha256(board_p)

    # Resolve optional base_ref from HardwareRepo into a temporary file/snapshot
    resolved_base_path: Path | None = Path(base_board) if base_board is not None else None
    resolved_base_snapshot: dict[str, Any] | None = None
    tmp_ctx: tempfile.TemporaryDirectory[str] | None = None
    tmp_intent_ctx: tempfile.TemporaryDirectory[str] | None = None
    override_intent_obj: Any | None = None
    override_intent_path: Path | None = None
    vcs_repo: Any | None = None

    if intent_override is not None:
        from eprjphys.core.intent import PowerIntent
        from eprjphys.pipeline import intent_from_dict, save_intent

        if isinstance(intent_override, PowerIntent):
            override_intent_obj = intent_override
        elif isinstance(intent_override, Mapping):
            override_intent_obj, _ = intent_from_dict(intent_override)
        if override_intent_obj is not None:
            tmp_intent_ctx = tempfile.TemporaryDirectory(prefix="eprjphys_ci_intent_")
            override_intent_path = Path(tmp_intent_ctx.name) / "power-intent.yaml"
            save_intent(override_intent_obj, override_intent_path)

    if repo_root is not None:
        with contextlib.suppress(Exception):
            from eprjphys.vcs.store import HardwareRepo

            vcs_repo = HardwareRepo(repo_root)

    try:
        if settings_blob is not None:
            if vcs_repo is None or not commit_id:
                raise ValueError("A savepoint requires a hardware revision")
            bound = vcs_repo.get_commit(commit_id)
            if (
                bound.get("source_sha256") != source_sha256_before
                or bound.get("settings_blob") != settings_blob
            ):
                raise ValueError("PCB or settings changed between snapshot and CI")
        if resolved_base_path is None and base_ref is not None and vcs_repo is not None:
            tmp_ctx = tempfile.TemporaryDirectory(prefix="eprjphys_ci_base_")
            checkout_name = board_p.name
            with contextlib.suppress(Exception):
                base_commit = vcs_repo.get_commit(base_ref)
                rel_name = Path(str(base_commit.get("board_relpath") or "")).name
                if rel_name:
                    checkout_name = rel_name
            checkout_dest = Path(tmp_ctx.name) / checkout_name
            with contextlib.suppress(Exception):
                vcs_repo.checkout(base_ref, checkout_dest)
                if checkout_dest.exists():
                    resolved_base_path = checkout_dest
            if resolved_base_path is None:
                with contextlib.suppress(Exception):
                    resolved_base_snapshot = vcs_repo.load_snapshot(base_ref)

        board: BoardGeometry | None = None
        bom_rows: list[dict[str, Any]] | None = None
        all_findings: list[dict[str, Any]] = []
        stage_records: list[dict[str, Any]] = []
        semantic_diff_result: dict[str, Any] | None = None
        semantic_diff_summary: dict[str, Any] | None = None
        physics_diff: dict[str, Any] | None = None
        metrics: dict[str, Any] = {}
        bom_stage_ran = False
        parse_failed = False
        conditional_reasons: list[str] = []
        collision_3d_conditional_stage: str | None = None
        design_obj = _resolve_design_json(
            active_manifest.constraints, manifest_path=m_path, board_path=board_p
        )

        def _ensure_board_loaded() -> BoardGeometry:
            nonlocal board, bom_rows
            if board is None:
                # A managed worktree can change independently of the open tab.
                # Reuse only the exact archive verified by the source integrity check.
                board = (
                    _inspected_board[1]
                    if _inspected_board and _inspected_board[0] == source_sha256_before
                    else load_board(board_p)
                )
                bom_rows = _extract_bom(board_p, board)
            return board

        def _review_stages(
            records: list[dict[str, Any]],
            summary: dict[str, Any],
            findings: list[dict[str, Any]],
        ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
            """Grade completed stages identically in snapshots and in the final report."""
            # Apply waivers and flag expired waivers
            active_findings, waived_findings, _ = _apply_waivers(
                findings,
                active_manifest.waivers,
                today=ref_today,
                fail_on_expired_waivers=gates.fail_on_expired_waivers,
            )

            if "layout_checks_count" in summary:
                count = sum(f.get("category") == "layout" for f in active_findings)
                summary["layout_unwaived_count"] = count
                limit = gates.max_layout_findings
                incomplete = bool(
                    summary["layout_skipped_count"] or not summary["layout_checks_count"]
                )
                if limit is not None:
                    summary["layout_limit"] = limit
                    summary["layout_gate_failed"] = count > limit or incomplete
                if summary.get("layout_gate_failed"):
                    note = "存在未能核实的铜路或器件，请先补齐资料。" if incomplete else ""
                    active_findings.append(
                        _make_finding(
                            rule_id="GATE_MAX_LAYOUT_FINDINGS",
                            severity="error",
                            stage=STAGE_IDS[layout_stage],
                            measured=count,
                            limit=limit,
                            message=f"尚有 {count} 处布线待复核，允许上限为 {limit} 处。{note}",
                        )
                    )

            # Recompute per-stage status using post-waiver findings
            findings_by_stage: dict[str, list[dict[str, Any]]] = {}
            for f in active_findings:
                st_key = str(f.get("stage") or "")
                findings_by_stage.setdefault(st_key, []).append(f)

            for rec in records:
                if rec["status"] == "skipped":
                    continue
                st_findings = findings_by_stage.get(rec["id"], [])
                rec["finding_count"] = len(st_findings)
                if any(f.get("severity") == "error" for f in st_findings):
                    rec["status"] = "fail"
                elif (
                    collision_3d_conditional_stage is not None
                    and rec["id"] == collision_3d_conditional_stage
                    and all(
                        str(f.get("rule_id") or "") == "COLLISION3D_NO_3D_MODEL"
                        for f in st_findings
                        if f.get("severity") == "warning"
                    )
                ):
                    rec["status"] = "conditional"
                elif any(f.get("severity") == "warning" for f in st_findings):
                    rec["status"] = "warn"
                else:
                    rec["status"] = "pass"
            return active_findings, waived_findings

        total_stages = len(target_cfg.stages)
        clock = _CiProgressClock(target_cfg, has_base=resolved_base_path is not None)
        progress_seq = 0

        def _emit_progress(
            fraction: float = 0.0, detail: str = "", *, report: dict[str, Any] | None = None
        ) -> None:
            nonlocal progress_seq
            if not callable(on_progress):
                return

            completed = len(stage_records)
            running = completed == stage_idx
            elapsed = (
                report["duration_ms"]
                if report is not None
                else round((time.perf_counter() - started_at) * 1000, 2)
            )
            percent, eta = clock.measure(elapsed, completed, fraction)
            label = STAGE_LABELS_ZH.get(stage_name, stage_name)
            if report is not None:
                partial = report["stages"]
                summary = report["metrics"]
                active = report["findings"]
                waived = report["waived_findings"]
            else:
                partial = [dict(rec) for rec in stage_records]
                summary = dict(metrics)
                findings = list(all_findings)
                if running:
                    findings.extend(stage_findings)
                    if stage_name == "physics":
                        summary.update({k: v for k, v in stage_metrics.items() if v is not None})
                # Never grade or annotate the mutable report objects in a preview.
                active, waived = _review_stages(partial, summary, [dict(f) for f in findings])
                _annotate_blocking(active, waived=False)
                _annotate_blocking(waived, waived=True)
                for idx in range(completed, total_stages):
                    name = target_cfg.stages[idx]
                    current = idx == stage_idx
                    partial.append(
                        {
                            "id": STAGE_IDS.get(name, name),
                            "name": name,
                            "label": STAGE_LABELS_ZH.get(name, name),
                            "status": "running" if current else "pending",
                            "required": name in required_stage_names,
                            "executed": False,
                            "duration_ms": None,
                            "finding_count": (
                                sum(f.get("stage") == stage_id for f in active) if current else 0
                            ),
                            "metrics": stage_metrics if current else {},
                            "note": "",
                        }
                    )
            progress_seq += 1
            if not detail:
                detail = "正在执行…" if running else "已完成"
            # Sorted copies keep the report's deterministic rule order intact.
            frame = {
                "state": "done" if report is not None else "running",
                "progress_seq": progress_seq,
                "current_stage_index": stage_idx,
                "total_stages": total_stages,
                "current_stage": stage_name,
                "current_stage_id": stage_id,
                "completed_stages": completed,
                "percent": percent,
                "stages": [
                    {k: rec[k] for k in ("id", "name", "label", "status", "duration_ms")}
                    for rec in partial
                ],
                "elapsed_ms": elapsed,
                "eta_ms": eta,
                "current_detail_zh": f"{stage_id.split(':')[0]} {label} · {detail}",
                "partial_stages": partial,
                "partial_findings": sorted(active, key=lambda f: not f["blocks_signoff"]),
                "partial_waived_findings": waived,
                "partial_metrics": summary,
            }
            # Observers can retain, mutate, or reject a frame without affecting CI.
            with contextlib.suppress(Exception):
                on_progress(copy.deepcopy(frame))

        for stage_idx, stage_name in enumerate(target_cfg.stages):
            stage_id = STAGE_IDS.get(stage_name, stage_name)
            st_start = time.perf_counter()
            stage_findings: list[dict[str, Any]] = []
            stage_metrics: dict[str, Any] = {}
            stage_status = "pass"
            stage_note = ""
            stage_extra: dict[str, Any] = {}
            _emit_progress()

            if stage_name == "integrity":
                try:
                    loaded = _ensure_board_loaded()
                    stage_metrics = {
                        "source_sha256": source_sha256_before,
                        "copper_layers": len(loaded.copper_layers()),
                        "nets": len(loaded.nets),
                        "components": len(loaded.components),
                        "traces": len(loaded.traces),
                        "vias": len(loaded.vias),
                        "pads": len(loaded.pads),
                        "parse_warnings_count": len(loaded.parse_warnings),
                    }
                    metrics["copper_layers"] = stage_metrics["copper_layers"]
                    metrics["nets"] = stage_metrics["nets"]
                    metrics["components"] = stage_metrics["components"]
                    metrics["parse_warnings_count"] = stage_metrics["parse_warnings_count"]
                    for warn in loaded.parse_warnings:
                        stage_findings.append(
                            _make_finding(
                                rule_id="INTEGRITY_PARSE_WARNING",
                                severity="error" if gates.fail_on_parse_warnings else "warning",
                                stage=stage_id,
                                message=str(warn),
                            )
                        )
                    if _is_jlc_container_path(board_p):
                        with contextlib.suppress(Exception):
                            from eprjphys.adapters.jlc_format_audit import (
                                audit_jlc_project_format,
                            )

                            fmt_audit = audit_jlc_project_format(board_p)
                            stage_metrics["format_audit_ok"] = bool(fmt_audit.ok)
                            stage_metrics["format_audit_errors"] = int(fmt_audit.error_count)
                            stage_metrics["format_audit_warnings"] = int(fmt_audit.warning_count)
                            metrics["format_audit_errors"] = int(fmt_audit.error_count)
                            for f_item in fmt_audit.findings:
                                f_sev = str(f_item.severity or "warning").lower()
                                if f_sev != "error":
                                    continue
                                loc = (
                                    f" ({f_item.file_rel}:{f_item.line_no})"
                                    if f_item.file_rel
                                    else ""
                                )
                                stage_findings.append(
                                    _make_finding(
                                        rule_id=f"FORMAT_{f_item.code}",
                                        severity="error",
                                        stage=stage_id,
                                        message=f"{f_item.message}{loc}",
                                    )
                                )
                except Exception as exc:
                    parse_failed = True
                    stage_status = "fail"
                    stage_findings.append(
                        _make_finding(
                            rule_id="INTEGRITY_PARSE_ERROR",
                            severity="error",
                            stage=stage_id,
                            message=f"Failed to parse board '{board_p.name}': {exc}",
                        )
                    )

            elif stage_name == "netcheck":
                try:
                    from eprjphys.adapters.jlc_schematic import (
                        diagnose_archive_schematic_absence,
                        extract_schematic_layout_snapshot,
                        extract_schematic_snapshot_from_host_payload,
                    )
                    from eprjphys.solvers.electrical_audit import run_netcheck

                    sch_diag: dict[str, Any] = {}
                    if eff_host_schematic is not None:
                        schematic, sch_diag = extract_schematic_snapshot_from_host_payload(
                            eff_host_schematic,
                            fallback_path=board_p if _is_jlc_container_path(board_p) else None,
                            project_name=active_manifest.project.name,
                            host_diag=eff_schematic_diag,
                        )
                    else:
                        schematic = (
                            extract_schematic_layout_snapshot(board_p)
                            if _is_jlc_container_path(board_p)
                            else None
                        )
                        if schematic is not None and getattr(schematic, "pins", None):
                            sch_pages = list(getattr(schematic, "pages", ()) or ())
                            sch_diag = {
                                **(dict(eff_schematic_diag) if eff_schematic_diag else {}),
                                "ok": True,
                                "source": "board_archive",
                                "sheet_count": len(sch_pages) or 1,
                                "sheet_names": sch_pages,
                                "pin_count": len(schematic.pins),
                                "reason_code": "ok",
                            }
                        else:
                            arc_diag = diagnose_archive_schematic_absence(
                                board_p if _is_jlc_container_path(board_p) else None
                            )
                            sch_diag = {
                                **arc_diag,
                                **(dict(eff_schematic_diag) if eff_schematic_diag else {}),
                                "ok": False,
                                "pin_count": 0,
                            }
                            if not sch_diag.get("reason_code"):
                                sch_diag["reason_code"] = arc_diag.get(
                                    "reason_code", "no_schematic_pins"
                                )
                            if not sch_diag.get("reason_zh"):
                                sch_diag["reason_zh"] = arc_diag.get(
                                    "reason_zh", "未读取到原理图引脚。"
                                )

                    report_schematic_diag = sch_diag
                    if schematic is None or not schematic.pins:
                        stage_status = "skipped"
                        diag_reason_zh = str(sch_diag.get("reason_zh") or "").strip()
                        base_skip_note = "未读取到原理图引脚，请连接包含原理图的嘉立创工程。"
                        stage_note = (
                            f"{base_skip_note}（诊断：{diag_reason_zh}）"
                            if diag_reason_zh
                            and diag_reason_zh != "未读取到原理图引脚。"
                            and diag_reason_zh not in base_skip_note
                            else base_skip_note
                        )
                        stage_metrics["schematic_fetch_diag"] = sch_diag
                        stage_extra["schematic_fetch_diag"] = sch_diag
                        stage_extra["reason"] = str(
                            sch_diag.get("reason_code") or "no_schematic_pins"
                        )
                        if diag_reason_zh:
                            stage_extra["diagnostic_detail"] = diag_reason_zh
                    else:
                        result = run_netcheck(schematic, _ensure_board_loaded())
                        if result.stats.get("runnable") is False:
                            raise ValueError("未读取到可比较的 PCB 网络")
                        errors = result.error_count
                        sch_pages = list(getattr(schematic, "pages", ()) or ())
                        stage_metrics["electrical_netcheck_errors"] = errors
                        stage_metrics["schematic_sheets_count"] = (
                            len(sch_pages) or int(sch_diag.get("sheet_count") or 1)
                        )
                        if sch_pages:
                            stage_metrics["schematic_sheet_names"] = sch_pages
                        stage_metrics["schematic_pins_count"] = len(schematic.pins)
                        if sch_diag.get("source"):
                            stage_metrics["schematic_source"] = sch_diag["source"]
                        stage_metrics["schematic_fetch_diag"] = sch_diag
                        stage_extra["schematic_fetch_diag"] = sch_diag
                        if sch_pages:
                            stage_note = (
                                f"已核对 {len(sch_pages)} 张原理图图页"
                                f"（{', '.join(sch_pages[:6])}），共 {len(schematic.pins)} 个引脚。"
                            )
                        metrics["electrical_errors"] = errors
                        for item in result.findings:
                            if item.severity in ("error", "warning", "warn"):
                                stage_findings.append(
                                    _make_finding(
                                        rule_id=item.code,
                                        severity="error" if item.severity == "error" else "warning",
                                        stage=stage_id,
                                        refdes=next(iter(item.refdes), None),
                                        net=next(iter(item.nets), None),
                                        message=item.message,
                                    )
                                )
                except Exception as exc:
                    stage_status = "fail"
                    stage_findings.append(
                        _make_finding(
                            rule_id="NETCHECK_FAILED", severity="error", stage=stage_id,
                            message=f"原理图网络核对失败，{exc}",
                        )
                    )

            elif stage_name == "bom_netlist":
                if parse_failed:
                    stage_status = "skipped"
                    stage_note = "Skipped because board integrity parse failed."
                else:
                    loaded = _ensure_board_loaded()
                    rows = bom_rows if bom_rows is not None else _bom_rows_from_board(loaded)
                    bom_stage_ran = True

                    # Duplicate refdes detection
                    ref_counts: dict[str, int] = {}
                    for comp in loaded.components:
                        if comp.refdes:
                            ref_counts[comp.refdes] = ref_counts.get(comp.refdes, 0) + 1
                    dup_refs = sorted(r for r, cnt in ref_counts.items() if cnt > 1)
                    for ref in dup_refs:
                        comp_hit = next(c for c in loaded.components if c.refdes == ref)
                        stage_findings.append(
                            _make_finding(
                                rule_id="BOM_DUPLICATE_REFDES",
                                severity="error",
                                stage=stage_id,
                                refdes=ref,
                                layer=comp_hit.layer or None,
                                x_mm=float(comp_hit.x_mm),
                                y_mm=float(comp_hit.y_mm),
                                message=(
                                    f"Duplicate reference designator '{ref}' ({ref_counts[ref]}x)."
                                ),
                                measured=ref_counts[ref],
                                limit=1,
                            )
                        )

                    # Required BOM fields
                    for row in rows:
                        if bool(row.get("dnp")):
                            continue
                        refdes = str(row.get("refdes") or "")
                        for req_field in active_manifest.constraints.required_bom_fields:
                            val = row.get(req_field)
                            if val is None or (isinstance(val, str) and not val.strip()):
                                stage_findings.append(
                                    _make_finding(
                                        rule_id="BOM_REQUIRED_FIELD",
                                        severity="error",
                                        stage=stage_id,
                                        refdes=refdes or None,
                                        layer=str(row.get("layer") or "") or None,
                                        x_mm=(
                                            float(row["x_mm"])
                                            if isinstance(row.get("x_mm"), (int, float))
                                            else None
                                        ),
                                        y_mm=(
                                            float(row["y_mm"])
                                            if isinstance(row.get("y_mm"), (int, float))
                                            else None
                                        ),
                                        message=(
                                            f"Component '{refdes}' is missing required BOM "
                                            f"field '{req_field}'."
                                        ),
                                        measured="",
                                        limit=req_field,
                                    )
                                )

                    # Disallowed DNP nets
                    disallowed_nets = set(active_manifest.constraints.disallowed_dnp_nets)
                    dnp_refs = {
                        str(r.get("refdes")) for r in rows if bool(r.get("dnp")) and r.get("refdes")
                    }
                    if disallowed_nets and dnp_refs:
                        seen_dnp: set[tuple[str, str]] = set()
                        for pad in loaded.pads:
                            if pad.refdes in dnp_refs and pad.net in disallowed_nets:
                                pair = (pad.refdes, pad.net)
                                if pair in seen_dnp:
                                    continue
                                seen_dnp.add(pair)
                                stage_findings.append(
                                    _make_finding(
                                        rule_id="BOM_DISALLOWED_DNP_NET",
                                        severity="error",
                                        stage=stage_id,
                                        net=pad.net,
                                        refdes=pad.refdes,
                                        layer=pad.layer or None,
                                        x_mm=float(pad.x_mm),
                                        y_mm=float(pad.y_mm),
                                        message=(
                                            f"DNP component '{pad.refdes}' is connected to "
                                            f"disallowed net '{pad.net}'."
                                        ),
                                        measured="DNP",
                                        limit="populated",
                                    )
                                )

                    # Single-pin / floating net hygiene summary
                    net_pad_counts: dict[str, int] = {net: 0 for net in loaded.nets}
                    for pad in loaded.pads:
                        if pad.net:
                            net_pad_counts[pad.net] = net_pad_counts.get(pad.net, 0) + 1
                    single_pin_nets = sorted(n for n, cnt in net_pad_counts.items() if cnt == 1)
                    floating_nets = sorted(n for n, cnt in net_pad_counts.items() if cnt == 0)

                    stage_metrics = {
                        "component_count": len(loaded.components),
                        "unique_refdes_count": len(ref_counts),
                        "duplicate_refdes_count": len(dup_refs),
                        "net_count": len(net_pad_counts),
                        "single_pin_nets_count": len(single_pin_nets),
                        "floating_nets_count": len(floating_nets),
                        "dnp_count": len(dnp_refs),
                    }
                    metrics["duplicate_refdes_count"] = len(dup_refs)
                    metrics["single_pin_nets_count"] = len(single_pin_nets)
                    metrics["floating_nets_count"] = len(floating_nets)

                    # Schematic ERC + sch<->pcb netcheck when schematic or design.json is present
                    if (
                        _is_jlc_container_path(board_p)
                        or design_obj is not None
                        or eff_host_schematic is not None
                    ):
                        with contextlib.suppress(Exception):
                            from eprjphys.adapters.jlc_schematic import (
                                extract_schematic_layout_snapshot,
                                extract_schematic_snapshot_from_host_payload,
                            )
                            from eprjphys.solvers.electrical_audit import (
                                run_netcheck,
                                run_schematic_erc,
                            )

                            if eff_host_schematic is not None:
                                sch_snap, b_diag = extract_schematic_snapshot_from_host_payload(
                                    eff_host_schematic,
                                    fallback_path=(
                                        board_p if _is_jlc_container_path(board_p) else None
                                    ),
                                    project_name=active_manifest.project.name,
                                    host_diag=eff_schematic_diag,
                                )
                                if report_schematic_diag is None:
                                    report_schematic_diag = b_diag
                            else:
                                sch_snap = (
                                    extract_schematic_layout_snapshot(board_p)
                                    if _is_jlc_container_path(board_p)
                                    else None
                                )
                            if sch_snap is not None and sch_snap.pins:
                                erc_res = run_schematic_erc(sch_snap, design=design_obj)
                                nc_res = run_netcheck(sch_snap, loaded)
                                erc_errs = sum(1 for f in erc_res.findings if f.severity == "error")
                                nc_errs = sum(1 for f in nc_res.findings if f.severity == "error")
                                stage_metrics["electrical_erc_errors"] = erc_errs
                                stage_metrics["electrical_netcheck_errors"] = nc_errs
                                metrics["electrical_errors"] = erc_errs + nc_errs
                                for e_item in (*erc_res.findings, *nc_res.findings):
                                    e_sev = str(e_item.severity or "warning").lower()
                                    if e_sev not in ("error", "warning", "warn"):
                                        continue
                                    stage_findings.append(
                                        _make_finding(
                                            rule_id=e_item.code,
                                            severity="error" if e_sev == "error" else "warning",
                                            stage=stage_id,
                                            refdes=next(iter(e_item.refdes), None),
                                            net=next(iter(e_item.nets), None),
                                            message=e_item.message,
                                        )
                                    )

            elif stage_name == "semantic_diff":
                if parse_failed:
                    stage_status = "skipped"
                    stage_note = "Skipped because board integrity parse failed."
                elif resolved_base_path is None and resolved_base_snapshot is None:
                    stage_status = "skipped"
                    stage_note = "No base board or base_ref supplied."
                else:
                    if resolved_base_path is not None:
                        try:
                            from eprjphys.vcs.semantic_diff import (
                                compute_semantic_diff_from_files,
                            )

                            semantic_diff_result = compute_semantic_diff_from_files(
                                resolved_base_path, board_p
                            )
                        except ImportError:
                            semantic_diff_result = _fallback_semantic_diff(
                                resolved_base_path, board_p
                            )
                    elif resolved_base_snapshot is not None:
                        try:
                            from eprjphys.vcs.archive import extract_board_snapshot
                            from eprjphys.vcs.semantic_diff import compute_semantic_diff

                            head_snap = extract_board_snapshot(board_p)
                            semantic_diff_result = compute_semantic_diff(
                                resolved_base_snapshot, head_snap
                            )
                        except ImportError:
                            stage_status = "skipped"
                            stage_note = "Semantic diff module unavailable for snapshot-only base."

                    if semantic_diff_result is not None:
                        summary_obj = semantic_diff_result.get("summary") or {}
                        risk_counts = summary_obj.get("risk_counts") or {}
                        crit_cnt = int(risk_counts.get("critical", 0))
                        high_cnt = int(risk_counts.get("high", 0))
                        med_cnt = int(risk_counts.get("medium", 0))
                        low_cnt = int(risk_counts.get("low", 0))
                        total_changes = int(summary_obj.get("total_changes", 0))

                        stage_metrics = {
                            "total_changes": total_changes,
                            "critical_ecn": crit_cnt,
                            "high_ecn": high_cnt,
                            "medium_ecn": med_cnt,
                            "low_ecn": low_cnt,
                        }
                        metrics["critical_ecn"] = crit_cnt
                        metrics["high_ecn"] = high_cnt
                        metrics["total_ecn_changes"] = total_changes

                        if gates.max_critical_ecn is not None and crit_cnt > int(
                            gates.max_critical_ecn
                        ):
                            stage_findings.append(
                                _make_finding(
                                    rule_id="GATE_MAX_CRITICAL_ECN",
                                    severity="error",
                                    stage=stage_id,
                                    message=(
                                        f"Semantic diff detected {crit_cnt} Critical ECN(s), "
                                        f"exceeding gate limit {gates.max_critical_ecn}."
                                    ),
                                    measured=crit_cnt,
                                    limit=int(gates.max_critical_ecn),
                                )
                            )
                        if gates.max_high_ecn is not None and high_cnt > int(gates.max_high_ecn):
                            stage_findings.append(
                                _make_finding(
                                    rule_id="GATE_MAX_HIGH_ECN",
                                    severity="error",
                                    stage=stage_id,
                                    message=(
                                        f"Semantic diff detected {high_cnt} High ECN(s), "
                                        f"exceeding gate limit {gates.max_high_ecn}."
                                    ),
                                    measured=high_cnt,
                                    limit=int(gates.max_high_ecn),
                                )
                            )

                        semantic_diff_summary = _compact_semantic_summary(semantic_diff_result)

            elif stage_name == "physics":
                if parse_failed:
                    stage_status = "skipped"
                    stage_note = "Skipped because board integrity parse failed."
                else:
                    loaded = _ensure_board_loaded()
                    intent_p = (
                        override_intent_path
                        if override_intent_path is not None
                        else _resolve_intent_path(
                            active_manifest, manifest_path=m_path, board_path=board_p
                        )
                    )
                    _perf_budget = current_performance_budget()
                    rail_scan_kwargs: dict[str, Any] = {}
                    if _perf_budget is not None:
                        rail_scan_kwargs["max_grid_cells"] = _perf_budget.max_grid_cells
                        rail_scan_kwargs["max_rails"] = _perf_budget.max_rails
                    _emit_progress(0.02, "正在扫描电源轨…")
                    rail_scan = scan_all_rails(
                        loaded,
                        intent_path=intent_p,
                        dx_mm=target_cfg.dx_mm,
                        coupled=target_cfg.coupled,
                        **rail_scan_kwargs,
                    )
                    stage_findings, stage_metrics = _evaluate_rail_gates(rail_scan, gates, stage_id)
                    impedance_summary: dict[str, Any] | None = None
                    if target_cfg.include_impedance:
                        _emit_progress(0.44, "正在扫描高速阻抗…")
                        imp_kwargs: dict[str, Any] = {}
                        for k in (
                            "default_er",
                            "se_target_ohm",
                            "tolerance_pct",
                            "max_skew_ps",
                            "include_soldermask",
                            "detect_cpwg",
                        ):
                            if eff_rules.get(k) is not None:
                                imp_kwargs[k] = eff_rules[k]
                        dp_target = eff_rules.get("dp_target_ohm")
                        if dp_target is not None or imp_kwargs:
                            import inspect

                            from eprjphys.solvers.impedance import scan_board_impedance

                            sig_params = inspect.signature(scan_board_impedance).parameters
                            if dp_target is not None and "dp_target_ohm" in sig_params:
                                imp_kwargs["dp_target_ohm"] = float(dp_target)
                            if (
                                eff_rules.get("dp_override_protocol") is not None
                                and "dp_override_protocol" in sig_params
                            ):
                                imp_kwargs["dp_override_protocol"] = bool(
                                    eff_rules["dp_override_protocol"]
                                )
                            imp_report = scan_board_impedance(loaded, **imp_kwargs)
                            impedance_summary = imp_report.to_compact_dict(top_n=20)
                        else:
                            impedance_summary = run_impedance_scan(board_p)

                    imp_findings, imp_metrics = _evaluate_impedance_gates(
                        impedance_summary, gates, stage_id
                    )
                    stage_findings.extend(imp_findings)
                    stage_metrics.update(imp_metrics)
                    metrics.update(imp_metrics)
                    if target_cfg.include_impedance:
                        from eprjphys.solvers.diff_geometry_rules import (
                            evaluate_diff_geometry_rules,
                        )

                        dg_report = evaluate_diff_geometry_rules(
                            loaded,
                            xtal_clearance_mm=float(eff_rules.get("xtal_clearance_mm") or 1.5),
                        )
                        stage_metrics["diff_geometry_errors"] = dg_report.error_count
                        stage_metrics["diff_geometry_warnings"] = dg_report.warning_count
                        stage_metrics["diff_geometry_blocking"] = dg_report.blocking_count
                        metrics["diff_geometry_errors"] = dg_report.error_count
                        metrics["diff_geometry_warnings"] = dg_report.warning_count
                        for dgf in dg_report.findings:
                            dg_at = dgf.at_mm
                            stage_findings.append(
                                _make_finding(
                                    rule_id=dgf.rule_id,
                                    severity="error"
                                    if dgf.blocking or dgf.severity == "error"
                                    else "warning",
                                    stage=stage_id,
                                    net=dgf.net,
                                    refdes=dgf.refdes,
                                    layer=dgf.layer,
                                    x_mm=dg_at[0] if dg_at else None,
                                    y_mm=dg_at[1] if dg_at else None,
                                    measured=dgf.measured,
                                    limit=dgf.limit,
                                    unit_override=dgf.unit or None,
                                    message=dgf.message,
                                )
                            )
                    if resolved_base_path is not None:
                        _emit_progress(
                            0.56,
                            "正在对比跨分割回流与基准板…"
                            if target_cfg.include_return_path
                            else "正在对比基准板物理差异…",
                        )
                        physics_diff = run_board_diff(
                            resolved_base_path,
                            board_p,
                            intent_path=intent_p,
                            dx_mm=target_cfg.dx_mm,
                            coupled=target_cfg.coupled,
                            include_return_path=target_cfg.include_return_path,
                            include_impedance=target_cfg.include_impedance,
                        )
                        if semantic_diff_result is not None:
                            with contextlib.suppress(ImportError):
                                from eprjphys.vcs.semantic_diff import attach_physics_diff

                                semantic_diff_result = attach_physics_diff(
                                    semantic_diff_result, physics_diff
                                )
                                semantic_diff_summary = _compact_semantic_summary(
                                    semantic_diff_result
                                )

                    diff_findings, diff_metrics = _evaluate_diff_gates(
                        physics_diff, gates, stage_id
                    )
                    stage_findings.extend(diff_findings)
                    stage_metrics.update(diff_metrics)
                    _emit_progress(0.76, "正在校验物理完整性…")
                    thresholds = {
                        k: getattr(gates, k)
                        for k in [
                            "min_pdn_worst_z_margin_db",
                            "max_pdn_transient_undershoot_mv",
                            "min_switcher_victim_margin_pct",
                            "min_tolerance_stack_worst_margin_mv",
                        ]
                        if getattr(gates, k) is not None
                    }
                    if thresholds:
                        from eprjphys.pipeline import run_integrity

                        studies = {
                            "crosstalk" if "switcher" in k else "margins" for k in thresholds
                        }
                        for index, action in enumerate(sorted(studies)):
                            _emit_progress(
                                0.78 + index * 0.04,
                                "正在校验串扰…" if action == "crosstalk" else "正在校验供电裕量…",
                            )
                            study = run_integrity(loaded, action, intent_path=intent_p)
                            stage_metrics.update(study["metrics"])
                        for key, limit in thresholds.items():
                            direction, metric = key.split("_", 1)
                            value = stage_metrics.get(metric)
                            if value is None or (
                                value > limit if direction == "max" else value < limit
                            ):
                                stage_findings.append(
                                    _make_finding(
                                        rule_id="GATE_" + key.upper(),
                                        severity="error",
                                        stage=stage_id,
                                        measured=value,
                                        limit=limit,
                                        message=(
                                            f"{metric} = "
                                            f"{value if value is not None else 'INCOMPLETE'} "
                                            f"({direction} {limit})"
                                        ),
                                    )
                                )
                    from eprjphys.pipeline import load_or_draft_intent
                    from eprjphys.solvers.board_studies import METRIC_UNITS, study_metrics

                    limits = {
                        k: getattr(gates, k) for k in METRIC_UNITS if getattr(gates, k) is not None
                    }
                    intent = (
                        override_intent_obj
                        if override_intent_obj is not None
                        else load_or_draft_intent(loaded, intent_path=intent_p)[0]
                    )
                    _emit_progress(0.86, "正在检查布线与回流路径…")
                    layout_rows, layout_metrics = _layout_checks(
                        loaded,
                        intent,
                        stage_id,
                        layout_limit_overrides=eff_layout_limits or None,
                    )
                    stage_findings.extend(layout_rows)
                    stage_metrics.update(layout_metrics)
                    if limits:
                        _emit_progress(0.95, "正在校验板级指标…")
                        stage_metrics.update(study_metrics(loaded, intent, limits))
                        for key, limit in limits.items():
                            value = stage_metrics[key]
                            if value is None or (
                                value < limit if key.startswith("min_") else value > limit
                            ):
                                stage_findings.append(
                                    _make_finding(
                                        rule_id="GATE_" + key.upper(),
                                        severity="error",
                                        stage=stage_id,
                                        measured=value,
                                        limit=limit,
                                        message=(
                                            f"{key} = "
                                            f"{value if value is not None else 'INCOMPLETE'}, "
                                            f"limit {limit}"
                                        ),
                                    )
                                )
                    for mk, mv in stage_metrics.items():
                        if mv is not None:
                            metrics[mk] = mv

            elif stage_name == "constraints":
                if parse_failed:
                    stage_status = "skipped"
                    stage_note = "Skipped because board integrity parse failed."
                else:
                    loaded = _ensure_board_loaded()
                    rows = bom_rows if bom_rows is not None else _bom_rows_from_board(loaded)
                    c_violations = evaluate_constraints(
                        loaded, active_manifest.constraints, bom=rows
                    )
                    if bom_stage_ran:
                        # Avoid duplicating BOM checks already reported in S1:bom_netlist.
                        bom_rule_ids = (
                            "CONSTRAINT_REQUIRED_BOM_FIELD",
                            "CONSTRAINT_DISALLOWED_DNP_NET",
                        )
                        c_violations = [
                            v for v in c_violations if v.get("rule_id") not in bom_rule_ids
                        ]
                    for v in c_violations:
                        entry = dict(v)
                        entry["stage"] = stage_id
                        stage_findings.append(entry)
                    stage_metrics = {"constraint_violations": len(stage_findings)}
                    if bool(active_manifest.constraints.forbidden_keepout_overlap) or bool(
                        getattr(gates, "enable_padcheck", False)
                    ):
                        stage_metrics["default_base_rules_active"] = True
                    else:
                        stage_metrics["default_base_rules_active"] = False
                    metrics["constraint_violations"] = len(stage_findings)

                    # True-polygon padcheck_2d (SAME_NET_OVERLAP/SHORT/CUTOUT/BODY/MASK_MERGE).
                    # Legacy readers only emitted a board-wide warning. Current
                    # imports identify the affected pads, so check the rest.
                    unmarked_fallback = any(
                        "Footprint library missing" in str(w) for w in loaded.parse_warnings
                    ) and not any(p.is_placeholder for p in loaded.pads)
                    if getattr(gates, "enable_padcheck", False) and unmarked_fallback:
                        stage_metrics["padcheck_skipped"] = "footprint_library_missing"
                    elif getattr(gates, "enable_padcheck", False):
                        with contextlib.suppress(Exception):
                            from eprjphys.solvers.padcheck_2d import run_padcheck

                            pc_report = run_padcheck(loaded)
                            pc_summary = pc_report.get("summary") or {}
                            if "pads_checked" in pc_summary:
                                stage_metrics["pads_checked"] = pc_summary["pads_checked"]
                            if missing := pc_summary.get("unresolved_pad_records"):
                                stage_metrics["padcheck_unresolved_pad_records"] = missing
                                metrics["padcheck_unresolved_pad_records"] = missing
                            pc_findings = pc_report.get("findings") or []
                            blocking_codes = frozenset(
                                {"SAME_NET_OVERLAP", "SHORT", "CUTOUT", "BODY", "MASK_MERGE"}
                            )
                            pc_err_cnt = sum(
                                1
                                for f in pc_findings
                                if str(f.get("severity") or "").lower() == "error"
                                and str(f.get("code") or "").removeprefix("PADCHECK_")
                                in blocking_codes
                            )
                            pc_warn_cnt = sum(
                                1
                                for f in pc_findings
                                if str(f.get("severity") or "").lower() in ("warn", "warning")
                                or (
                                    str(f.get("severity") or "").lower() == "error"
                                    and str(f.get("code") or "").removeprefix("PADCHECK_")
                                    not in blocking_codes
                                )
                            )
                            stage_metrics["padcheck_errors"] = pc_err_cnt
                            stage_metrics["padcheck_warnings"] = pc_warn_cnt
                            metrics["padcheck_errors"] = pc_err_cnt
                            pc_limit = getattr(gates, "max_padcheck_errors", None)
                            downgrade_pc = pc_limit is not None and pc_err_cnt <= int(pc_limit)
                            for pf in pc_findings:
                                p_sev = str(pf.get("severity") or "warning").lower()
                                if p_sev not in ("error", "warn", "warning"):
                                    continue
                                p_code = str(pf.get("code") or "PADCHECK")
                                bare_code = p_code.removeprefix("PADCHECK_")
                                is_blocking_code = bare_code in blocking_codes
                                eff_sev = (
                                    "error"
                                    if (p_sev == "error" and is_blocking_code and not downgrade_pc)
                                    else ("warning" if is_blocking_code else "info")
                                )
                                p_rule = (
                                    p_code
                                    if p_code.startswith("PADCHECK_")
                                    else f"PADCHECK_{p_code}"
                                )
                                location = _gate_location_fields(pf)
                                ref_str = location["refdes"]
                                stage_findings.append(
                                    _make_finding(
                                        rule_id=p_rule,
                                        severity=eff_sev,
                                        stage=stage_id,
                                        **location,
                                        message=str(pf.get("message") or p_code),
                                        subject_zh=(
                                            f"焊盘 {ref_str}"
                                            + (f"（{location['net']}）" if location["net"] else "")
                                            if ref_str
                                            else None
                                        ),
                                        rule_source_zh=(
                                            "S4 默认基础规则：焊盘与阻焊真多边形检查"
                                            "（可在 签核判定线中开关）"
                                        ),
                                        is_default_rule=True,
                                    )
                                )

                    # Declarative placement/routing & electrical intent assertions
                    c_cfg = active_manifest.constraints
                    has_decl = bool(
                        getattr(c_cfg, "placement_review", None)
                        or getattr(c_cfg, "design_intent", None)
                        or design_obj is not None
                    )
                    if has_decl:
                        with contextlib.suppress(Exception):
                            from eprjphys.solvers.declarative_assertions import (
                                run_declarative_assertions,
                            )

                            decl_res = run_declarative_assertions(
                                loaded,
                                design=design_obj,
                                placement_review=getattr(c_cfg, "placement_review", None) or None,
                                design_intent=getattr(c_cfg, "design_intent", None) or None,
                            )
                            decl_dict = decl_res.to_dict()
                            decl_sum = decl_dict.get("summary") or {}
                            stage_metrics["assertions_checked"] = int(decl_sum.get("checked", 0))
                            stage_metrics["assertions_skipped"] = int(decl_sum.get("skipped", 0))
                            stage_metrics["assertions_errors"] = int(decl_sum.get("errors", 0))
                            metrics["assertions_errors"] = int(decl_sum.get("errors", 0))
                            for af in decl_res.findings:
                                a_sev = str(af.severity or "warning").lower()
                                if a_sev not in ("error", "warn", "warning"):
                                    continue
                                stage_findings.append(
                                    _make_finding(
                                        rule_id=af.code,
                                        severity="error" if a_sev == "error" else "warning",
                                        stage=stage_id,
                                        refdes=af.refdes or None,
                                        net=af.net or None,
                                        message=af.message,
                                    )
                                )

                    # Optional local copper DFM precheck (D001-D014)
                    if getattr(gates, "enable_dfm_precheck", False):
                        with contextlib.suppress(Exception):
                            from eprjphys.solvers.copper_dfm import run_copper_dfm

                            dfm_report = run_copper_dfm(
                                loaded,
                                rules=getattr(c_cfg, "dfm_rules", None) or None,
                                design=design_obj,
                            )
                            dfm_sum = dfm_report.get("summary") or {}
                            if missing := dfm_sum.get("unresolved_pad_records"):
                                stage_metrics["dfm_unresolved_pad_records"] = missing
                                metrics["dfm_unresolved_pad_records"] = missing
                            dfm_score = int(dfm_sum.get("score", 100))
                            dfm_findings = dfm_report.get("findings") or []
                            stage_metrics["dfm_score"] = dfm_score
                            stage_metrics["dfm_errors"] = int(dfm_sum.get("errors", 0))
                            stage_metrics["dfm_warnings"] = int(dfm_sum.get("warnings", 0))
                            metrics["dfm_score"] = dfm_score
                            for df in dfm_findings:
                                d_sev = str(df.get("severity") or "warning").lower()
                                if d_sev not in ("error", "warn", "warning"):
                                    continue
                                stage_findings.append(
                                    _make_finding(
                                        rule_id=str(df.get("code") or "DFM"),
                                        severity="error" if d_sev == "error" else "warning",
                                        stage=stage_id,
                                        **_gate_location_fields(df),
                                        message=str(df.get("message") or ""),
                                    )
                                )
                            min_dfm = getattr(gates, "min_dfm_score", None)
                            if min_dfm is not None and dfm_score < int(min_dfm):
                                stage_findings.append(
                                    _make_finding(
                                        rule_id="GATE_MIN_DFM_SCORE",
                                        severity="error",
                                        stage=stage_id,
                                        measured=dfm_score,
                                        limit=int(min_dfm),
                                        message=(
                                            f"DFM precheck score {dfm_score} is below minimum "
                                            f"gate threshold {int(min_dfm)}."
                                        ),
                                    )
                                )
                    if layout_stage == "constraints" and gates.max_layout_findings is not None:
                        from eprjphys.pipeline import load_or_draft_intent

                        intent_p = (
                            override_intent_path
                            if override_intent_path is not None
                            else _resolve_intent_path(
                                active_manifest, manifest_path=m_path, board_path=board_p
                            )
                        )
                        intent = (
                            override_intent_obj
                            if override_intent_obj is not None
                            else load_or_draft_intent(loaded, intent_path=intent_p)[0]
                        )
                        rows, counts = _layout_checks(
                            loaded,
                            intent,
                            stage_id,
                            layout_limit_overrides=eff_layout_limits or None,
                        )
                        stage_findings.extend(rows)
                        stage_metrics.update(counts)
                        metrics.update(counts)

            elif stage_name == "native_drc":
                if parse_failed:
                    stage_status = "skipped"
                    stage_note = "Skipped because board integrity parse failed."
                elif isinstance(host_drc, Mapping) and host_drc:
                    from eprjphys.solvers.diff_geometry_rules import (
                        filter_waived_esd_drc_violations,
                    )

                    loaded_drc = _ensure_board_loaded()
                    filtered_drc = filter_waived_esd_drc_violations(loaded_drc, host_drc)
                    incomplete = bool(filtered_drc.get("incomplete", False))
                    host_ok = bool(filtered_drc.get("ok", not incomplete))
                    raw_violations = filtered_drc.get("violations")
                    if not isinstance(raw_violations, list):
                        raw_violations = []
                    waived_esd_items = filtered_drc.get("waived_violations")
                    if not isinstance(waived_esd_items, list):
                        waived_esd_items = []
                    err_cnt = 0
                    warn_cnt = 0
                    for item in raw_violations:
                        if not isinstance(item, Mapping):
                            continue
                        sev_raw = str(item.get("severity") or "error").lower()
                        sev = (
                            "warning" if sev_raw in ("warn", "warning", "note", "info") else "error"
                        )
                        if sev == "error":
                            err_cnt += 1
                        else:
                            warn_cnt += 1
                        rule_txt = str(item.get("rule") or item.get("type") or "DRC")
                        msg_txt = str(
                            item.get("message")
                            or item.get("desc")
                            or item.get("description")
                            or "原生 DRC 违例"
                        )
                        x_val = item.get("x_mm")
                        y_val = item.get("y_mm")
                        stage_findings.append(
                            _make_finding(
                                rule_id="NATIVE_DRC_VIOLATION",
                                severity=sev,
                                stage=stage_id,
                                net=str(item.get("net") or "") or None,
                                layer=str(item.get("layer") or "") or None,
                                x_mm=float(x_val) if isinstance(x_val, (int, float)) else None,
                                y_mm=float(y_val) if isinstance(y_val, (int, float)) else None,
                                message=f"[{rule_txt}] {msg_txt}",
                            )
                        )

                    for w_item in waived_esd_items:
                        if not isinstance(w_item, Mapping):
                            continue
                        rule_txt = str(w_item.get("rule") or w_item.get("type") or "Connection")
                        msg_txt = str(
                            w_item.get("message")
                            or w_item.get("desc")
                            or w_item.get("description")
                            or "直通式 ESD 预期物理断路"
                        )
                        x_val = w_item.get("x_mm")
                        y_val = w_item.get("y_mm")
                        esd_ref = str(w_item.get("waived_esd_refdes") or "") or None
                        esd_net = (
                            str(w_item.get("waived_esd_net") or w_item.get("net") or "") or None
                        )
                        w_finding = _make_finding(
                            rule_id="NATIVE_DRC_VIOLATION",
                            severity="error",
                            stage=stage_id,
                            net=esd_net,
                            refdes=esd_ref,
                            layer=str(w_item.get("layer") or "") or None,
                            x_mm=float(x_val) if isinstance(x_val, (int, float)) else None,
                            y_mm=float(y_val) if isinstance(y_val, (int, float)) else None,
                            message=f"[{rule_txt}] {msg_txt}",
                        )
                        w_finding["waived_by"] = {
                            "rule_id": "NATIVE_DRC_VIOLATION",
                            "kind": "flow_through_esd_open_link",
                            "scope": f"{esd_ref or '*'}:{esd_net or '*'}",
                            "reason": str(
                                w_item.get("waiver_reason")
                                or "直通式 ESD 同网进出脚预期物理穿通断路豁免"
                            ),
                            "approved_by": "eprjphys-auto-esd-topology",
                        }
                        stage_findings.append(w_finding)

                    raw_err = filtered_drc.get("errors")
                    raw_count = filtered_drc.get("count")
                    if isinstance(raw_err, int) and raw_err >= 0:
                        err_cnt = max(err_cnt, raw_err)
                    elif (
                        isinstance(raw_count, int)
                        and raw_count > 0
                        and err_cnt == 0
                        and warn_cnt == 0
                    ):
                        err_cnt = raw_count

                    raw_warn = filtered_drc.get("warnings")
                    if isinstance(raw_warn, int) and raw_warn >= 0:
                        warn_cnt = max(warn_cnt, raw_warn)

                    if err_cnt > 0 and not any(
                        f.get("severity") == "error" and f.get("waived_by") is None
                        for f in stage_findings
                    ):
                        stage_findings.append(
                            _make_finding(
                                rule_id="NATIVE_DRC_VIOLATION",
                                severity="error",
                                stage=stage_id,
                                measured=err_cnt,
                                limit=0,
                                message=f"EasyEDA Pro 实时原生 DRC 检测到 {err_cnt} 项违例。",
                            )
                        )
                    elif (incomplete or not host_ok) and not any(
                        f.get("waived_by") is None for f in stage_findings
                    ):
                        stage_findings.append(
                            _make_finding(
                                rule_id="NATIVE_DRC_VIOLATION",
                                severity="warning",
                                stage=stage_id,
                                message=(
                                    "EasyEDA Pro 实时原生 DRC 未能完整返回结果，请在画布中复核。"
                                ),
                            )
                        )

                    stage_metrics = {
                        "drc_errors": int(err_cnt),
                        "drc_warnings": int(warn_cnt),
                        "drc_waived_esd_open_links": len(waived_esd_items),
                    }
                    metrics["native_drc_errors"] = int(err_cnt)
                    if waived_esd_items:
                        metrics["native_drc_waived_esd_open_links"] = len(waived_esd_items)
                    waived_note = (
                        f"，已自动豁免 {len(waived_esd_items)} 项直通式 ESD 预期未连接飞线"
                        if waived_esd_items
                        else ""
                    )
                    stage_note = (
                        f"已使用 EasyEDA Pro 实时原生 DRC 结果（0 项违例{waived_note}）。"
                        if err_cnt == 0 and warn_cnt == 0 and host_ok and not incomplete
                        else (
                            f"已使用 EasyEDA Pro 实时原生 DRC 结果"
                            f"（{err_cnt} 项错误，{warn_cnt} 项警告{waived_note}）。"
                        )
                    )
                else:
                    loaded = _ensure_board_loaded()
                    if loaded.source_eda.startswith("kicad") or board_p.suffix.lower() in (
                        ".kicad_pcb",
                        ".kicad_pro",
                    ):
                        stage_status = "skipped"
                        stage_note = "Native lceda-pro DRC applies only to JLC EDA boards."
                    else:
                        cli_status = inspect_lceda_cli()
                        if not cli_status.available or not cli_status.meets_minimum:
                            stage_status = "skipped"
                            stage_note = (
                                f"lceda-pro CLI unavailable ({cli_status.note}); "
                                "skipping native DRC in headless CI."
                            )
                        elif board_p.suffix.lower() == ".epro2":
                            stage_status = "skipped"
                            stage_note = (
                                "打包的 .epro2 归档无法通过无头 CLI 直接运行原生 DRC；"
                                "请在 EasyEDA Pro 插件内执行硬件签核以自动传入实时原生 DRC 结果。"
                            )
                        else:
                            adapter = LcedaCliAdapter(project_path=board_p, headless=True)
                            try:
                                drc_report = adapter.run_drc()
                                stage_metrics = {
                                    "drc_errors": int(drc_report.error_count),
                                    "drc_warnings": int(drc_report.warning_count),
                                }
                                metrics["native_drc_errors"] = int(drc_report.error_count)
                                for issue in drc_report.issues:
                                    sev = (
                                        "error"
                                        if str(issue.severity).lower() in ("error", "critical")
                                        else "warning"
                                    )
                                    stage_findings.append(
                                        _make_finding(
                                            rule_id="NATIVE_DRC_VIOLATION",
                                            severity=sev,
                                            stage=stage_id,
                                            net=issue.net or None,
                                            layer=issue.layer or None,
                                            x_mm=issue.x_mm,
                                            y_mm=issue.y_mm,
                                            message=f"[{issue.rule}] {issue.message}",
                                        )
                                    )
                            except (LcedaCliError, OSError, RuntimeError) as exc:
                                stage_status = "skipped"
                                stage_note = f"Native lceda-pro DRC skipped: {exc}"
                            finally:
                                with contextlib.suppress(Exception):
                                    adapter.close(destroy=True)

                # Optional 3D component-body collision check (cached OBJ or headless CLI)
                if (
                    not parse_failed
                    and "netcheck" not in target_cfg.stages
                    and getattr(gates, "enable_3d_collision", False)
                ):
                    with contextlib.suppress(Exception):
                        from eprjphys.adapters.obj_mesh_loader import (
                            find_cached_audit3d_obj,
                            load_obj_mesh_snapshot,
                        )
                        from eprjphys.solvers.collision_3d import audit_collision_3d

                        loaded_3d = _ensure_board_loaded()
                        mesh_snap = None
                        cached_obj = find_cached_audit3d_obj(board_p)
                        if cached_obj is not None:
                            mesh_snap = load_obj_mesh_snapshot(cached_obj)
                        elif board_p.suffix.lower() != ".epro2":
                            cli_st = inspect_lceda_cli()
                            if cli_st.available and cli_st.meets_minimum:
                                with tempfile.TemporaryDirectory(prefix="eprjphys_ci_3d_") as td3d:
                                    from eprjphys.adapters.lceda_cli import LcedaCliClient

                                    out_obj = Path(td3d) / "board.obj"
                                    client = LcedaCliClient()
                                    exp = client.export_3d_component_obj(
                                        board_p, loaded_3d.name, out_obj
                                    )
                                    if exp.obj_path and Path(exp.obj_path).is_file():
                                        mesh_snap = load_obj_mesh_snapshot(exp.obj_path)

                        if mesh_snap is not None:
                            strict_3d = bool(getattr(gates, "strict_3d_models", False))
                            col_res = audit_collision_3d(
                                mesh_snap, board=loaded_3d, strict=strict_3d
                            )
                            stage_metrics["collision_3d_errors"] = int(col_res.error_count)
                            stage_metrics["collision_3d_warnings"] = int(col_res.warning_count)
                            stage_metrics["collision_3d_coverage_ratio"] = _q(
                                col_res.coverage_ratio, 4
                            )
                            stage_metrics["collision_3d_verdict"] = col_res.verdict_status
                            metrics["collision_3d_coverage_ratio"] = _q(col_res.coverage_ratio, 4)
                            for cf in col_res.findings:
                                c_sev = str(cf.severity or "warning").lower()
                                if c_sev not in ("error", "warn", "warning"):
                                    continue
                                loc = cf.location_mm
                                cx = float(loc[0]) if loc and len(loc) >= 2 else None
                                cy = float(loc[1]) if loc and len(loc) >= 2 else None
                                stage_findings.append(
                                    _make_finding(
                                        rule_id=f"COLLISION3D_{cf.code}",
                                        severity="error" if c_sev == "error" else "warning",
                                        stage=stage_id,
                                        refdes=",".join(cf.refs) if cf.refs else None,
                                        x_mm=cx,
                                        y_mm=cy,
                                        message=cf.message,
                                    )
                                )
                            if stage_status == "skipped":
                                stage_status = "pass"
                            if col_res.verdict_status == "conditional" and not strict_3d:
                                collision_3d_conditional_stage = stage_id
                                conditional_reasons.append(
                                    f"3D model coverage {col_res.coverage_ratio:.0%} "
                                    f"({col_res.covered_components}/{col_res.total_components})"
                                )

            all_findings.extend(stage_findings)
            st_dur_ms = _q((time.perf_counter() - st_start) * 1000.0, 2) or 0.0
            stage_records.append(
                {
                    "id": stage_id,
                    "name": stage_name,
                    "label": STAGE_LABELS_ZH.get(stage_name, stage_name),
                    "status": stage_status,
                    "required": stage_name in required_stage_names,
                    "executed": stage_status != "skipped",
                    "duration_ms": st_dur_ms,
                    "finding_count": len(stage_findings),
                    "metrics": stage_metrics,
                    "note": stage_note,
                    **stage_extra,
                }
            )
            if stage_idx + 1 < total_stages:
                _emit_progress(detail="已跳过" if stage_status == "skipped" else "已完成")

        active_findings, waived_findings = _review_stages(stage_records, metrics, all_findings)

        design_review = {}
        if review is not None:
            from eprjphys.core.layout_limits import resolve_layout_limits, use_layout_limits
            from eprjphys.pipeline import load_or_draft_intent
            from eprjphys.solvers.design_review import incremental_review

            loaded = _ensure_board_loaded()
            review_intent = (
                override_intent_obj
                or load_or_draft_intent(
                    loaded,
                    intent_path=_resolve_intent_path(
                        active_manifest, manifest_path=m_path, board_path=board_p
                    ),
                )[0]
            )
            with use_layout_limits(resolve_layout_limits(eff_layout_limits or None)):
                design_review = incremental_review(
                    loaded, review_intent, review, vcs_repo, base_ref, target, settings_blob
                )
            metrics["review"] = design_review["metrics"]

        # Strictly read-only post-run SHA-256 verification
        source_sha256_after = _compute_path_sha256(board_p)
        source_integrity_verified = source_sha256_before == source_sha256_after
        if not source_integrity_verified:
            active_findings.append(
                _make_finding(
                    rule_id="INTEGRITY_SOURCE_MUTATED",
                    severity="error",
                    stage="S0:integrity",
                    message=(
                        "Source board SHA-256 changed during read-only CI execution "
                        f"({source_sha256_before[:12]} -> {source_sha256_after[:12]})."
                    ),
                    measured=source_sha256_after,
                    limit=source_sha256_before,
                )
            )

        # Overall status and deterministic exit code
        if not source_integrity_verified:
            overall_status = "error"
            exit_code = 2
        elif any(f.get("severity") == "error" for f in active_findings):
            overall_status = "fail"
            exit_code = 1
        elif any(f.get("severity") == "warning" for f in active_findings):
            overall_status = "warn"
            exit_code = 0
        else:
            overall_status = "pass"
            exit_code = 0

        _annotate_blocking(active_findings, waived=False)
        _annotate_blocking(waived_findings, waived=True)
        signoff = _build_signoff(
            overall_status=overall_status,
            stage_records=stage_records,
            active_findings=active_findings,
            waived_findings=waived_findings,
            require_full_signoff=require_full_signoff,
            conditional_reasons=conditional_reasons,
        )
        if (
            require_full_signoff
            and exit_code == 0
            and (signoff["optional_skipped"] or signoff["required_skipped"])
        ):
            exit_code = 1
            signoff["exit_promoted"] = True
        ci_conditions = _ci_conditions(target_cfg)
        if review is not None:
            ci_conditions["review_hash"] = _conditions_hash(review)
            ci_conditions["review_schema"] = 1
            ci_conditions["settings_blob"] = settings_blob
            ci_conditions["host_drc_supplied"] = host_drc is not None
        # The same solver settings do not imply the same operating conditions.
        # Only include digests in ledger metadata, never the private intent itself.
        ci_conditions["limits_hash"] = _conditions_hash(
            {
                "rules": eff_rules,
                "layout_limits": eff_layout_limits,
                "gates": active_manifest.to_dict()["gates"],
            }
        )
        applied_intent = override_intent_path or _resolve_intent_path(
            active_manifest,
            manifest_path=m_path,
            board_path=board_p,
        )
        if applied_intent is not None:
            from eprjphys.vcs.archive import read_board_bytes

            ci_conditions["intent_hash"] = hashlib.sha256(
                read_board_bytes(applied_intent)
            ).hexdigest()
        else:
            ci_conditions["intent_source"] = "auto_draft"

        artifacts: dict[str, str] = {}
        result: dict[str, Any] = {
            "schema_version": CI_REPORT_SCHEMA_VERSION,
            "status": overall_status,
            "exit_code": exit_code,
            "target": target,
            "target_label": format_target_label_zh(target),
            "project": active_manifest.project.name,
            "board": board_p.name,
            "source_sha256": source_sha256_before,
            "source_integrity_verified": source_integrity_verified,
            "stages": stage_records,
            "findings": active_findings,
            "waived_findings": waived_findings,
            "metrics": metrics,
            "physics_diff": physics_diff,
            "semantic_diff_summary": semantic_diff_summary,
            "signoff": signoff,
            "conditions": ci_conditions,
            "conditions_hash": _conditions_hash(ci_conditions),
            **(
                {"design_review": design_review, "settings_blob": settings_blob}
                if review is not None
                else {}
            ),
            **(
                {"schematic_fetch_diag": report_schematic_diag}
                if report_schematic_diag is not None
                else {}
            ),
            "artifacts": artifacts,
            "duration_ms": _q((time.perf_counter() - started_at) * 1000.0, 2) or 0.0,
        }

        result["release_review"] = _release_review(result)

        # Emit artifacts when out_dir is supplied
        if out_dir is not None:
            out_path = Path(out_dir)
            out_path.mkdir(parents=True, exist_ok=True)

            if write_visual_diff and semantic_diff_result is not None:
                with contextlib.suppress(ImportError):
                    from eprjphys.vcs.visual_diff import render_visual_diff_html

                    ledger_rows: list[dict[str, Any]] | None = None
                    if vcs_repo is not None:
                        with contextlib.suppress(Exception):
                            ledger_rows = vcs_repo.read_ledger(limit=30)
                    html_text = render_visual_diff_html(
                        semantic_diff_result,
                        title=f"EprjPhys Visual Diff — {active_manifest.project.name}",
                        base_label=base_ref
                        or (resolved_base_path.name if resolved_base_path else "Base"),
                        head_label=commit_id or board_p.name,
                        history_ledger=ledger_rows,
                    )
                    vdiff_file = out_path / "visual-diff.html"
                    vdiff_file.write_text(html_text, encoding="utf-8", newline="\n")
                    artifacts["visual_diff_html"] = vdiff_file.name

            artifacts["ci_json"] = "ci-report.json"
            artifacts["sarif"] = "ci-report.sarif.json"
            artifacts["junit_xml"] = "ci-report.junit.xml"
            artifacts["pr_comment_md"] = "pr-comment.md"

            (out_path / "ci-report.json").write_text(
                emit_ci_json(result) + "\n", encoding="utf-8", newline="\n"
            )
            (out_path / "ci-report.sarif.json").write_text(
                emit_sarif_210(result) + "\n", encoding="utf-8", newline="\n"
            )
            (out_path / "ci-report.junit.xml").write_text(
                emit_junit_xml(result) + "\n", encoding="utf-8", newline="\n"
            )
            (out_path / "pr-comment.md").write_text(
                emit_pr_comment_markdown(result) + "\n", encoding="utf-8", newline="\n"
            )

        # Record check status & QoR metrics in HardwareRepo when repo_root + commit_id given
        if vcs_repo is not None and commit_id is not None:
            # Reuse the repository's authenticated object store. The public ledger
            # only needs a content address, never plaintext coordinates or net names.
            report_id = None
            try:
                report_id = vcs_repo.put_blob(emit_ci_json(result).encode("utf-8"))
                result["report_id"] = report_id
            except Exception as exc:
                result["recording_error"] = {"report": type(exc).__name__}
            try:
                vcs_repo.record_check_status(
                    commit_id,
                    f"ci/{target}",
                    overall_status,
                    details={
                        "exit_code": exit_code,
                        "finding_count": len(active_findings),
                        "waived_count": len(waived_findings),
                        "source_sha256": source_sha256_before,
                        "signoff_level": signoff["level"],
                        "required_skipped": list(signoff["required_skipped"]),
                        "stages_executed": signoff["stages_executed"],
                    },
                )
            except Exception as exc:
                result.setdefault("recording_error", {})["check"] = type(exc).__name__
            try:
                vcs_repo.append_ledger(
                    {
                        "timestamp_utc": datetime.now(UTC).isoformat(),
                        "commit_id": commit_id,
                        "report_id": report_id,
                        "finding_count": len(active_findings),
                        "waived_count": len(waived_findings),
                        "target": target,
                        "status": overall_status,
                        "exit_code": exit_code,
                        "source_sha256": source_sha256_before,
                        "metrics": metrics,
                        "scope": "board",
                        **(
                            {
                                "settings_blob": settings_blob,
                                "host_drc_supplied": host_drc is not None,
                            }
                            if settings_blob
                            else {}
                        ),
                        "conditions_hash": _conditions_hash(ci_conditions),
                        "signoff_level": signoff["level"],
                        "required_skipped": list(signoff["required_skipped"]),
                        "stages_executed": signoff["stages_executed"],
                    }
                )

            except Exception as exc:
                result.setdefault("recording_error", {})["ledger"] = type(exc).__name__

        _emit_progress(detail="签核流程已结束", report=result)
        return result
    finally:
        if tmp_ctx is not None:
            tmp_ctx.cleanup()
        if tmp_intent_ctx is not None:
            tmp_intent_ctx.cleanup()


# ---------------------------------------------------------------------------
# 3. Four Stdlib DevOps Emitters (JSON, SARIF 2.1.0, JUnit XML, Sticky GFM)
# ---------------------------------------------------------------------------
def _build_ci_watermark_payload(*, carrier: str) -> WatermarkPayload:
    try:
        install_fp = get_install_fingerprint()
    except Exception:
        install_fp = "00000000"
    return build_payload(
        surface="ci",
        carrier=carrier,
        install_fp=install_fp,
        build_stamp=__version__,
    )


def emit_ci_json(result: Mapping[str, Any]) -> str:
    """Emit deterministic canonical JSON for a CI pipeline result with EPWM v1 seal."""
    sealed = seal_structured_dict(
        result,
        _build_ci_watermark_payload(carrier="struct_seal"),
    )
    return canonical_json(sealed)


def _sarif_level(severity: str) -> str:
    norm = severity.strip().lower()
    if norm in ("error", "critical", "fail"):
        return "error"
    if norm in ("warning", "warn", "high"):
        return "warning"
    return "note"


def emit_sarif_210(result: Mapping[str, Any]) -> str:
    """Emit a valid SARIF 2.1.0 JSON report with rules and board-coordinate properties."""
    findings = list(result.get("findings") or [])
    board_uri = str(result.get("board") or "board.epro2")

    rules_by_id: dict[str, dict[str, Any]] = {}
    sarif_results: list[dict[str, Any]] = []

    for finding in findings:
        rule_id = str(finding.get("rule_id") or "EPRJPHYS_RULE")
        level = _sarif_level(str(finding.get("severity") or "warning"))
        if rule_id not in rules_by_id:
            layout_rule = get_rule(rule_id) if rule_id.startswith("LAY_") else None
            rules_by_id[rule_id] = {
                "id": rule_id,
                "name": rule_id,
                "shortDescription": {
                    "text": layout_rule.name
                    if layout_rule
                    else _RULE_DESCRIPTIONS.get(
                        rule_id, f"EprjPhys hardware signoff rule {rule_id}."
                    )
                },
                "defaultConfiguration": {"level": level},
            }

        logical_locations: list[dict[str, str]] = []
        if finding.get("net"):
            logical_locations.append({"name": f"net:{finding['net']}", "kind": "net"})
        if finding.get("refdes"):
            logical_locations.append(
                {"name": f"component:{finding['refdes']}", "kind": "component"}
            )
        if finding.get("layer"):
            logical_locations.append({"name": f"layer:{finding['layer']}", "kind": "layer"})

        location_obj: dict[str, Any] = {
            "physicalLocation": {
                "artifactLocation": {"uri": board_uri},
            }
        }
        if logical_locations:
            location_obj["logicalLocations"] = logical_locations

        props: dict[str, Any] = {}
        for key in ("stage", "net", "refdes", "layer", "x_mm", "y_mm", "measured", "limit"):
            if finding.get(key) is not None:
                props[key] = finding[key]

        if finding.get("category") == "layout":
            for key in ("id", "pin", "unit", "comparison", "limit_text", "fix_hint"):
                props[key] = finding[key]

        sarif_results.append(
            {
                "ruleId": rule_id,
                "level": level,
                "message": {"text": str(finding.get("message") or rule_id)},
                "locations": [location_obj],
                "properties": props,
            }
        )

    sarif_doc: dict[str, Any] = {
        "$schema": SARIF_SCHEMA_URL,
        "version": "2.1.0",
        "runs": [
            {
                "tool": {
                    "driver": {
                        "name": "EprjPhys",
                        "version": __version__,
                        "informationUri": "https://github.com/eprjphys/eprjphys",
                        "rules": [rules_by_id[k] for k in sorted(rules_by_id)],
                    }
                },
                "results": sarif_results,
                "invocations": [
                    {
                        "executionSuccessful": result.get("status") != "error",
                        "exitCode": int(result.get("exit_code", 0)),
                    }
                ],
                "properties": {
                    "target": result.get("target"),
                    "status": result.get("status"),
                    "source_sha256": result.get("source_sha256"),
                    "waived_count": len(result.get("waived_findings") or []),
                },
            }
        ],
    }
    sealed_sarif = seal_structured_dict(
        sarif_doc,
        _build_ci_watermark_payload(carrier="struct_seal"),
    )
    return json.dumps(sealed_sarif, indent=2, ensure_ascii=False, allow_nan=False)


def emit_junit_xml(result: Mapping[str, Any]) -> str:
    """Emit a valid JUnit XML report with `<testcase>` per stage/check."""
    target = str(result.get("target") or "default")
    stages = list(result.get("stages") or [])
    findings = list(result.get("findings") or [])
    total_sec = float(result.get("duration_ms") or 0.0) / 1000.0

    findings_by_stage: dict[str, list[dict[str, Any]]] = {}
    stage_id_set = {str(st.get("id") or st.get("name") or "") for st in stages}
    extra_findings: list[dict[str, Any]] = []

    for f in findings:
        st_key = str(f.get("stage") or "")
        if st_key in stage_id_set:
            findings_by_stage.setdefault(st_key, []).append(f)
        else:
            extra_findings.append(f)

    suite_tests = 0
    suite_failures = 0
    suite_errors = 0
    suite_skipped = 0

    testsuites = ET.Element("testsuites", name="eprjphys-ci")
    testsuite = ET.SubElement(testsuites, "testsuite", name=f"eprjphys.{target}")

    for stage in stages:
        st_id = str(stage.get("id") or stage.get("name") or "stage")
        st_status = str(stage.get("status") or "pass")
        st_time = float(stage.get("duration_ms") or 0.0) / 1000.0
        suite_tests += 1

        tc = ET.SubElement(
            testsuite,
            "testcase",
            classname=f"eprjphys.{target}",
            name=st_id,
            time=f"{st_time:.4f}",
        )
        if st_status == "skipped":
            suite_skipped += 1
            ET.SubElement(
                tc,
                "skipped",
                message=str(stage.get("note") or "Stage skipped."),
            )
        elif st_status == "fail":
            suite_failures += 1
            st_errs = [f for f in findings_by_stage.get(st_id, []) if f.get("severity") == "error"]
            summary_msg = (
                st_errs[0]["message"]
                if st_errs
                else f"Stage {st_id} failed with status '{st_status}'."
            )
            detail_lines = [f"[{f.get('rule_id')}] {f.get('message')}" for f in st_errs]
            fail_el = ET.SubElement(
                tc,
                "failure",
                message=str(summary_msg),
                type=str(st_errs[0].get("rule_id") if st_errs else "GateFailure"),
            )
            fail_el.text = "\n".join(detail_lines)

    for idx, f in enumerate(extra_findings, start=1):
        suite_tests += 1
        rule_id = str(f.get("rule_id") or f"check_{idx}")
        tc = ET.SubElement(
            testsuite,
            "testcase",
            classname=f"eprjphys.{target}",
            name=f"{f.get('stage') or 'global'}:{rule_id}",
            time="0.0000",
        )
        if f.get("severity") == "error":
            if rule_id == "CI_CONFIG_ERROR":
                suite_errors += 1
                err_el = ET.SubElement(tc, "error", message=str(f.get("message")), type=rule_id)
                err_el.text = str(f.get("message"))
            else:
                suite_failures += 1
                fail_el = ET.SubElement(tc, "failure", message=str(f.get("message")), type=rule_id)
                fail_el.text = str(f.get("message"))

    for elem in (testsuites, testsuite):
        elem.set("tests", str(suite_tests))
        elem.set("failures", str(suite_failures))
        elem.set("errors", str(suite_errors))
        elem.set("skipped", str(suite_skipped))
        elem.set("time", f"{total_sec:.4f}")

    ET.indent(testsuites, space="  ")
    raw_xml = '<?xml version="1.0" encoding="utf-8"?>\n' + ET.tostring(
        testsuites, encoding="unicode"
    )
    return embed_xml_watermark(
        raw_xml,
        _build_ci_watermark_payload(carrier="struct_seal"),
    )


def _status_badge(status: str) -> str:
    mapping = {
        "pass": "PASS",
        "warn": "WARN",
        "fail": "FAIL",
        "error": "ERROR",
        "skipped": "SKIPPED",
    }
    return mapping.get(status.lower(), status.upper())


def emit_pr_comment_markdown(result: Mapping[str, Any]) -> str:
    """Emit an idempotent sticky GitHub-Flavored Markdown PR signoff comment."""
    status = str(result.get("status") or "unknown")
    target = str(result.get("target") or "")
    project = str(result.get("project") or "")
    board = str(result.get("board") or "")
    sha = str(result.get("source_sha256") or "")
    sha_short = sha[:12] if sha else "n/a"
    verified = bool(result.get("source_integrity_verified"))
    duration_ms = float(result.get("duration_ms") or 0.0)

    lines: list[str] = [
        PR_COMMENT_MARKER,
        f"## EprjPhys Hardware CI Signoff — **{_status_badge(status)}**",
        "",
        (f"- **Project:** `{project}` | **Board:** `{board}` | **Target:** `{target}`"),
        (
            f"- **Source SHA-256:** `{sha_short}` | "
            f"**Read-Only Verified:** `{'yes' if verified else 'NO'}` | "
            f"**Duration:** `{duration_ms:.1f} ms` | "
            f"**Exit Code:** `{result.get('exit_code', 0)}`"
        ),
        "",
    ]

    # Stage table
    stages = list(result.get("stages") or [])
    if stages:
        lines.extend(
            [
                "### Pipeline Stages",
                "",
                "| Stage | Status | Findings | Duration (ms) | Notes |",
                "| :--- | :---: | :---: | :---: | :--- |",
            ]
        )
        for st in stages:
            lines.append(
                f"| `{st.get('id')}` | **{_status_badge(str(st.get('status') or ''))}** | "
                f"{st.get('finding_count', 0)} | {float(st.get('duration_ms') or 0.0):.1f} | "
                f"{st.get('note') or '—'} |"
            )
        lines.append("")

    # Semantic ECN Risk summary
    sem = result.get("semantic_diff_summary")
    if isinstance(sem, Mapping):
        s_inner = sem.get("summary") if isinstance(sem.get("summary"), Mapping) else sem
        rc = s_inner.get("risk_counts") if isinstance(s_inner, Mapping) else {}
        if isinstance(rc, Mapping):
            lines.extend(
                [
                    "### Semantic ECN Risk Summary",
                    "",
                    "| Critical | High | Medium | Low | Total Changes |",
                    "| :---: | :---: | :---: | :---: | :---: |",
                    (
                        f"| {rc.get('critical', 0)} | {rc.get('high', 0)} | "
                        f"{rc.get('medium', 0)} | {rc.get('low', 0)} | "
                        f"{s_inner.get('total_changes', 0)} |"
                    ),
                    "",
                ]
            )

    # Physics QoR summary
    metrics = result.get("metrics") or {}
    phys_diff = result.get("physics_diff")
    qor_rows: list[tuple[str, str]] = []
    if metrics.get("worst_ir_drop_mv") is not None:
        qor_rows.append(("Worst IR-Drop", f"{metrics['worst_ir_drop_mv']} mV"))
    if metrics.get("worst_temp_rise_c") is not None:
        qor_rows.append(("Worst Temp Rise", f"{metrics['worst_temp_rise_c']} K"))
    if metrics.get("impedance_violations") is not None:
        qor_rows.append(("Impedance Violations", str(metrics["impedance_violations"])))
    if metrics.get("return_path_delta") is not None:
        qor_rows.append(("Return-Path Split Delta", f"{metrics['return_path_delta']:+d}"))
    if isinstance(phys_diff, Mapping) and phys_diff.get("verdict"):
        qor_rows.append(("Physics Regression Verdict", str(phys_diff["verdict"]).upper()))

    if qor_rows:
        lines.extend(
            [
                "### Physics QoR Metrics",
                "",
                "| Metric | Value |",
                "| :--- | :---: |",
            ]
        )
        for label, val in qor_rows:
            lines.append(f"| {label} | `{val}` |")
        lines.append("")

    # Top findings with (x, y) coords
    findings = list(result.get("findings") or [])
    waived = list(result.get("waived_findings") or [])
    if findings:
        lines.extend(
            [
                f"### Top Findings ({len(findings)} active, {len(waived)} waived)",
                "",
                "| Severity | Rule | Target | Coords (mm) | Message |",
                "| :---: | :--- | :--- | :---: | :--- |",
            ]
        )
        for f in findings[:20]:
            parts = [
                p
                for p in (
                    f"net:`{f['net']}`" if f.get("net") else None,
                    f"ref:`{f['refdes']}`" if f.get("refdes") else None,
                    f"layer:`{f['layer']}`" if f.get("layer") else None,
                )
                if p
            ]
            target_str = ", ".join(parts) if parts else "—"
            coords_str = (
                f"({float(f['x_mm']):.2f}, {float(f['y_mm']):.2f})"
                if (f.get("x_mm") is not None and f.get("y_mm") is not None)
                else "—"
            )
            msg = str(f.get("message") or "").replace("|", "\\|")
            lines.append(
                f"| **{str(f.get('severity') or '').upper()}** | `{f.get('rule_id')}` | "
                f"{target_str} | `{coords_str}` | {msg} |"
            )
        if len(findings) > 20:
            lines.append(f"\n_…and {len(findings) - 20} additional findings._")
        lines.append("")
    elif waived:
        lines.extend(
            [f"_No active findings ({len(waived)} finding(s) covered by active waivers)._", ""]
        )

    # Artifact links
    artifacts = result.get("artifacts") or {}
    if isinstance(artifacts, Mapping) and artifacts:
        lines.extend(["### Generated Artifacts", ""])
        for label, rel_name in sorted(artifacts.items()):
            lines.append(f"- `{label}`: `{rel_name}`")
        lines.append("")

    rendered = "\n".join(lines).rstrip() + "\n"
    return weave_text_watermark(
        rendered,
        _build_ci_watermark_payload(carrier="unicode_zw"),
    )


__all__ = [
    "CI_REPORT_SCHEMA_VERSION",
    "DEFAULT_REQUIRED_STAGES",
    "PR_COMMENT_MARKER",
    "SARIF_SCHEMA_URL",
    "SIGNOFF_BLOCKING_POLICY",
    "SIGNOFF_LEVELS",
    "STAGE_IDS",
    "emit_ci_json",
    "emit_junit_xml",
    "emit_pr_comment_markdown",
    "emit_sarif_210",
    "evaluate_constraints",
    "run_ci_pipeline",
]
