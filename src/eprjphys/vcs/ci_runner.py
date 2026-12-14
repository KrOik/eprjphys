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
import fnmatch
import hashlib
import importlib.metadata
import json
import math
import tempfile
import time
import xml.etree.ElementTree as ET
from collections.abc import Mapping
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
from eprjphys.core.ir import BoardGeometry, KeepoutRegion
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

CI_REPORT_SCHEMA_VERSION: str = "eprjphys/ci-report/v1"
PR_COMMENT_MARKER: str = "<!-- eprjphys-ci-report -->"
SARIF_SCHEMA_URL: str = "https://json.schemastore.org/sarif-2.1.0.json"

STAGE_IDS: dict[str, str] = {
    "integrity": "S0:integrity",
    "bom_netlist": "S1:bom_netlist",
    "semantic_diff": "S2:semantic_diff",
    "physics": "S3:physics",
    "constraints": "S4:constraints",
    "native_drc": "S5:native_drc",
}

#: Stages whose skipping fails sign-off unless `gates.required_stages` overrides it.
#: S5 native DRC is optional because the lceda-pro CLI is often absent in headless CI.
DEFAULT_REQUIRED_STAGES: tuple[str, ...] = (
    "integrity",
    "bom_netlist",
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
) -> dict[str, Any]:
    out: dict[str, Any] = {
        "rule_id": rule_id,
        "severity": severity,
        "message": message,
        "net": net,
        "refdes": refdes,
        "layer": layer,
        "x_mm": _q(x_mm, 4),
        "y_mm": _q(y_mm, 4),
        "measured": _q(measured, 4) if isinstance(measured, float) else measured,
        "limit": _q(limit, 4) if isinstance(limit, float) else limit,
    }
    if stage is not None:
        out["stage"] = stage
    out.update(_plain_language_fields(rule_id, severity, net, refdes, measured, limit))
    return out


_SEVERITY_ZH: dict[str, str] = {
    "error": "严重",
    "warning": "警告",
    "warn": "警告",
    "note": "提示",
    "info": "提示",
}


def _plain_language_fields(
    rule_id: str,
    severity: str,
    net: str | None,
    refdes: str | None,
    measured: Any,
    limit: Any,
) -> dict[str, Any]:
    """Chinese headline / why / fix for sign-off findings (English ``message`` stays for CI)."""
    rule = get_rule(rule_id)
    name = rule.name if rule is not None else "签核检查项"
    unit = rule.unit if rule is not None else ""
    subject = net or refdes or ""
    headline = f"{name}：{subject}" if subject else name
    measured_text = ""
    if isinstance(measured, (int, float)) and isinstance(limit, (int, float)):
        unit_sfx = f" {unit}" if unit and unit != "%" else unit
        measured_text = f"实测 {measured:g}{unit_sfx}，允许 {limit:g}{unit_sfx}"
    blocks = str(severity).lower() == "error"
    return {
        "rule_name": name,
        "headline": headline,
        "measured_text": measured_text,
        "why": rule.why if rule is not None else "",
        "fix_hint": rule.fix_hint if rule is not None else "",
        "severity_text": _SEVERITY_ZH.get(str(severity).lower(), "提示"),
        "blocking_text": "会阻止投板终审" if blocks else "不阻止投板",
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


def _keepout_matches_layer(keepout_layer: str, feature_layer: str) -> bool:
    ko = keepout_layer.strip().lower()
    fl = feature_layer.strip().lower()
    if ko in ("", "all", "*", "multilayer", "multi-layer"):
        return True
    if fl in ("", "all", "*", "multilayer", "multi-layer"):
        return True
    return ko == fl


def _keepout_prohibits(keepout: KeepoutRegion, feature_kind: str) -> bool:
    if not keepout.prohibit_types:
        return True
    aliases: dict[str, frozenset[str]] = {
        "trace": frozenset({"trace", "track", "routing", "route", "copper", "all"}),
        "via": frozenset({"via", "vias", "drill", "copper", "all"}),
        "pad": frozenset({"pad", "pads", "component", "copper", "all"}),
    }
    allowed = aliases.get(feature_kind, frozenset({feature_kind, "all"}))
    return any(p.strip().lower() in allowed for p in keepout.prohibit_types)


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


def _extract_bom_and_snapshot(board_path: Path, board: BoardGeometry) -> list[dict[str, Any]]:
    """Try lazy `eprjphys.vcs.archive.extract_board_snapshot` for rich BOM, else fallback."""
    try:
        from eprjphys.vcs.archive import extract_board_snapshot

        snapshot = extract_board_snapshot(board_path)
        bom = snapshot.get("bom")
        if isinstance(bom, list):
            return [dict(row) for row in bom if isinstance(row, Mapping)]
    except Exception:
        pass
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
            violations.append(
                _make_finding(
                    rule_id="CONSTRAINT_BOARD_SIZE_WIDTH",
                    severity="error",
                    message=(
                        f"Board width {width_mm:.3f} mm exceeds maximum "
                        f"{cfg.board_size_max_mm.width:.3f} mm."
                    ),
                    x_mm=max_x,
                    y_mm=max_y,
                    measured=width_mm,
                    limit=cfg.board_size_max_mm.width,
                )
            )
        if (
            cfg.board_size_max_mm.height is not None
            and height_mm > cfg.board_size_max_mm.height + eps
        ):
            violations.append(
                _make_finding(
                    rule_id="CONSTRAINT_BOARD_SIZE_HEIGHT",
                    severity="error",
                    message=(
                        f"Board height {height_mm:.3f} mm exceeds maximum "
                        f"{cfg.board_size_max_mm.height:.3f} mm."
                    ),
                    x_mm=max_x,
                    y_mm=max_y,
                    measured=height_mm,
                    limit=cfg.board_size_max_mm.height,
                )
            )

    # 2) Edge clearance to board outline boundary (traces, vias, pads, components)
    if cfg.edge_clearance_mm is not None and cfg.edge_clearance_mm > 0.0:
        outline_poly = _build_outline_polygon(board)
        if outline_poly is not None:
            boundary = outline_poly.boundary
            min_clear = float(cfg.edge_clearance_mm)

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
                        )
                    )

            for pad in board.pads:
                hw = max(float(pad.width_mm), 0.0) / 2.0
                hh = max(float(pad.height_mm), 0.0) / 2.0
                geom = (
                    box(pad.x_mm - hw, pad.y_mm - hh, pad.x_mm + hw, pad.y_mm + hh)
                    if (hw > 0.0 and hh > 0.0)
                    else Point(pad.x_mm, pad.y_mm)
                )
                if outline_poly.covers(geom):
                    clearance = float(geom.distance(boundary))
                elif geom.intersects(outline_poly):
                    clearance = 0.0
                else:
                    clearance = -float(geom.distance(boundary))
                if clearance < min_clear - eps:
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
                        )
                    )

            for comp in board.components:
                pt = Point(comp.x_mm, comp.y_mm)
                if outline_poly.covers(pt):
                    clearance = float(pt.distance(boundary))
                else:
                    clearance = -float(pt.distance(boundary))
                if clearance < min_clear - eps:
                    violations.append(
                        _make_finding(
                            rule_id="CONSTRAINT_EDGE_CLEARANCE",
                            severity="error",
                            message=(
                                f"Component '{comp.refdes}' ({comp.layer}) has edge clearance "
                                f"{clearance:.3f} mm < {min_clear:.3f} mm."
                            ),
                            refdes=comp.refdes or None,
                            layer=comp.layer or None,
                            x_mm=float(comp.x_mm),
                            y_mm=float(comp.y_mm),
                            measured=clearance,
                            limit=min_clear,
                        )
                    )

    # 3) Minimum trace width (global default + per-net overrides)
    default_tw = cfg.min_trace_width_mm.default
    by_net_tw = cfg.min_trace_width_mm.by_net
    if default_tw is not None or by_net_tw:
        for trace in board.traces:
            limit_w = by_net_tw.get(trace.net, default_tw)
            if limit_w is not None and float(trace.width_mm) < float(limit_w) - eps:
                mid_x = 0.5 * (float(trace.start_mm[0]) + float(trace.end_mm[0]))
                mid_y = 0.5 * (float(trace.start_mm[1]) + float(trace.end_mm[1]))
                violations.append(
                    _make_finding(
                        rule_id="CONSTRAINT_MIN_TRACE_WIDTH",
                        severity="error",
                        message=(
                            f"Trace on net '{trace.net}' ({trace.layer}) width "
                            f"{trace.width_mm:.3f} mm < minimum {limit_w:.3f} mm."
                        ),
                        net=trace.net or None,
                        layer=trace.layer or None,
                        x_mm=mid_x,
                        y_mm=mid_y,
                        measured=float(trace.width_mm),
                        limit=float(limit_w),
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
                )
            )

    # 5) Keepout polygon overlap check (traces, vias, pads)
    if cfg.forbidden_keepout_overlap and board.keepouts:
        for keepout in board.keepouts:
            if len(keepout.exterior_mm) < 3:
                continue
            ko_poly = Polygon(keepout.exterior_mm)
            if not ko_poly.is_valid:
                ko_poly = ko_poly.buffer(0)
            if ko_poly.is_empty:
                continue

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
) -> dict[str, Any]:
    """Derive the graded sign-off verdict (full/conditional/waived/warn/fail/error).

    Precedence: ``error`` > ``fail`` (unwaived error finding or a skipped *required*
    stage) > ``waived`` (passes only thanks to waivers) > ``warn`` > ``conditional``
    (an optional stage such as S5 native DRC did not execute) > ``full``.
    """
    executed = [r for r in stage_records if r.get("status") != "skipped"]
    skipped = [r for r in stage_records if r.get("status") == "skipped"]
    required_skipped = [str(r.get("id")) for r in skipped if r.get("required")]
    optional_skipped = [str(r.get("id")) for r in skipped if not r.get("required")]
    blocking_count = sum(1 for f in active_findings if f.get("blocks_signoff"))

    if overall_status == "error":
        level = "error"
    elif overall_status == "fail" or required_skipped:
        level = "fail"
    elif waived_findings:
        level = "waived"
    elif overall_status == "warn":
        level = "warn"
    elif optional_skipped:
        level = "conditional"
    else:
        level = "full"

    return {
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


def _layout_checks(board, intent, stage_id):
    """Surface the same measured rows as readiness; do not truncate at the CI boundary."""
    from eprjphys.pipeline import run_layout_audit
    from eprjphys.solvers.board_studies import study_board

    layout = run_layout_audit(study_board(board, intent, {}), intent)
    rows = []
    for row in layout["findings"]:
        finding = _make_finding(
            rule_id=row["rule_code"],
            severity="warning",
            message=(
                f"{row['headline']} {row['measured_text']}。"
                f"{row['why']} {row['fix_suggestion']}"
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


def _evaluate_physics_gates(
    *,
    rail_scan: Any,
    impedance_summary: Mapping[str, Any] | None,
    physics_diff: Mapping[str, Any] | None,
    gates: GatesConfig,
    stage_id: str,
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
                            f"Rail '{rail.net}' peak temperature rise {tr:.2f} C exceeds "
                            f"budget {gates.max_temp_rise_c:.2f} C."
                        ),
                        measured=tr,
                        limit=float(gates.max_temp_rise_c),
                    )
                )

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

    stage_metrics: dict[str, Any] = {
        "rails_scanned": len(rails),
        "worst_ir_drop_mv": _q(worst_ir_drop_mv, 3),
        "worst_temp_rise_c": _q(worst_temp_rise_c, 2),
        "impedance_violations": imp_violations,
        "return_path_delta": return_path_delta,
        "physics_verdict": physics_verdict,
    }
    return findings, stage_metrics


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
    vcs_repo: Any | None = None

    if repo_root is not None:
        with contextlib.suppress(Exception):
            from eprjphys.vcs.store import HardwareRepo

            vcs_repo = HardwareRepo(repo_root)

    try:
        if resolved_base_path is None and base_ref is not None and vcs_repo is not None:
            tmp_ctx = tempfile.TemporaryDirectory(prefix="eprjphys_ci_base_")
            checkout_dest = Path(tmp_ctx.name) / board_p.name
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

        def _ensure_board_loaded() -> BoardGeometry:
            nonlocal board, bom_rows
            if board is None:
                board = load_board(board_p)
                bom_rows = _extract_bom_and_snapshot(board_p, board)
            return board

        total_stages = len(target_cfg.stages)
        stage_progress: list[dict[str, Any]] = [
            {
                "id": STAGE_IDS.get(sn, sn),
                "name": sn,
                "status": "pending",
                "duration_ms": None,
            }
            for sn in target_cfg.stages
        ]

        def _emit_progress(stage_idx: int, current_stage: str, state: str) -> None:
            if not callable(on_progress):
                return
            completed = sum(
                1 for item in stage_progress if item["status"] not in ("pending", "running")
            )
            pct = int(round((completed / max(total_stages, 1)) * 100))
            with contextlib.suppress(Exception):
                on_progress(
                    {
                        "state": state,
                        "current_stage_index": stage_idx,
                        "total_stages": total_stages,
                        "current_stage": current_stage,
                        "current_stage_id": STAGE_IDS.get(current_stage, current_stage),
                        "completed_stages": completed,
                        "percent": pct,
                        "stages": [dict(item) for item in stage_progress],
                    }
                )

        for stage_idx, stage_name in enumerate(target_cfg.stages):
            stage_id = STAGE_IDS.get(stage_name, stage_name)
            st_start = time.perf_counter()
            stage_progress[stage_idx]["status"] = "running"
            _emit_progress(stage_idx, stage_name, "running")
            stage_findings: list[dict[str, Any]] = []
            stage_metrics: dict[str, Any] = {}
            stage_status = "pass"
            stage_note = ""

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
                    intent_p = _resolve_intent_path(
                        active_manifest, manifest_path=m_path, board_path=board_p
                    )
                    rail_scan = scan_all_rails(
                        loaded,
                        intent_path=intent_p,
                        dx_mm=target_cfg.dx_mm,
                        coupled=target_cfg.coupled,
                    )
                    impedance_summary: dict[str, Any] | None = None
                    if target_cfg.include_impedance:
                        impedance_summary = run_impedance_scan(board_p)

                    if resolved_base_path is not None:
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

                    p_findings, p_metrics = _evaluate_physics_gates(
                        rail_scan=rail_scan,
                        impedance_summary=impedance_summary,
                        physics_diff=physics_diff,
                        gates=gates,
                        stage_id=stage_id,
                    )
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
                        for action in sorted(studies):
                            study = run_integrity(loaded, action, intent_path=intent_p)
                            p_metrics.update(study["metrics"])
                        for key, limit in thresholds.items():
                            direction, metric = key.split("_", 1)
                            value = p_metrics.get(metric)
                            if value is None or (
                                value > limit if direction == "max" else value < limit
                            ):
                                p_findings.append(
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
                    intent = load_or_draft_intent(loaded, intent_path=intent_p)[0]
                    layout_rows, layout_metrics = _layout_checks(loaded, intent, stage_id)
                    p_findings.extend(layout_rows)
                    p_metrics.update(layout_metrics)
                    if limits:
                        p_metrics.update(study_metrics(loaded, intent, limits))
                        for key, limit in limits.items():
                            value = p_metrics[key]
                            if value is None or (
                                value < limit if key.startswith("min_") else value > limit
                            ):
                                p_findings.append(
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
                    stage_findings.extend(p_findings)
                    stage_metrics = p_metrics
                    for mk, mv in p_metrics.items():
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
                    metrics["constraint_violations"] = len(stage_findings)
                    if layout_stage == "constraints" and gates.max_layout_findings is not None:
                        from eprjphys.pipeline import load_or_draft_intent

                        intent_p = _resolve_intent_path(
                            active_manifest, manifest_path=m_path, board_path=board_p
                        )
                        intent = load_or_draft_intent(loaded, intent_path=intent_p)[0]
                        rows, counts = _layout_checks(loaded, intent, stage_id)
                        stage_findings.extend(rows)
                        stage_metrics.update(counts)
                        metrics.update(counts)

            elif stage_name == "native_drc":
                if parse_failed:
                    stage_status = "skipped"
                    stage_note = "Skipped because board integrity parse failed."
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

            all_findings.extend(stage_findings)
            st_dur_ms = _q((time.perf_counter() - st_start) * 1000.0, 2) or 0.0
            stage_records.append(
                {
                    "id": stage_id,
                    "name": stage_name,
                    "status": stage_status,
                    "required": stage_name in required_stage_names,
                    "executed": stage_status != "skipped",
                    "duration_ms": st_dur_ms,
                    "finding_count": len(stage_findings),
                    "metrics": stage_metrics,
                    "note": stage_note,
                }
            )
            stage_progress[stage_idx]["status"] = stage_status
            stage_progress[stage_idx]["duration_ms"] = st_dur_ms
            _emit_progress(stage_idx, stage_name, "running")

        # Apply waivers and flag expired waivers
        active_findings, waived_findings, _ = _apply_waivers(
            all_findings,
            active_manifest.waivers,
            today=ref_today,
            fail_on_expired_waivers=gates.fail_on_expired_waivers,
        )

        if "layout_checks_count" in metrics:
            count = sum(f.get("category") == "layout" for f in active_findings)
            metrics["layout_unwaived_count"] = count
            limit = gates.max_layout_findings
            incomplete = bool(metrics["layout_skipped_count"] or not metrics["layout_checks_count"])
            if limit is not None:
                metrics["layout_limit"] = limit
                metrics["layout_gate_failed"] = count > limit or incomplete
            if metrics.get("layout_gate_failed"):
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

        for rec in stage_records:
            if rec["status"] == "skipped":
                continue
            st_findings = findings_by_stage.get(rec["id"], [])
            rec["finding_count"] = len(st_findings)
            if any(f.get("severity") == "error" for f in st_findings):
                rec["status"] = "fail"
            elif any(f.get("severity") == "warning" for f in st_findings):
                rec["status"] = "warn"
            else:
                rec["status"] = "pass"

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
        )
        if (
            require_full_signoff
            and exit_code == 0
            and (signoff["optional_skipped"] or signoff["required_skipped"])
        ):
            exit_code = 1
            signoff["exit_promoted"] = True
        ci_conditions = _ci_conditions(target_cfg)

        artifacts: dict[str, str] = {}
        result: dict[str, Any] = {
            "schema_version": CI_REPORT_SCHEMA_VERSION,
            "status": overall_status,
            "exit_code": exit_code,
            "target": target,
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
            "artifacts": artifacts,
            "duration_ms": _q((time.perf_counter() - started_at) * 1000.0, 2) or 0.0,
        }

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
            with contextlib.suppress(Exception):
                vcs_repo.record_check_status(
                    commit_id,
                    f"ci/{target}",
                    overall_status,
                    details={
                        "exit_code": exit_code,
                        "finding_count": len(active_findings),
                        "waived_count": len(waived_findings),
                        "source_sha256": source_sha256_before,
                    },
                )
            with contextlib.suppress(Exception):
                vcs_repo.append_ledger(
                    {
                        "timestamp_utc": datetime.now(UTC).isoformat(),
                        "commit_id": commit_id,
                        "target": target,
                        "status": overall_status,
                        "exit_code": exit_code,
                        "source_sha256": source_sha256_before,
                        "metrics": metrics,
                        "scope": "board",
                        "conditions_hash": _conditions_hash(ci_conditions),
                        "signoff_level": signoff["level"],
                    }
                )

        return result
    finally:
        if tmp_ctx is not None:
            tmp_ctx.cleanup()


# ---------------------------------------------------------------------------
# 3. Four Stdlib DevOps Emitters (JSON, SARIF 2.1.0, JUnit XML, Sticky GFM)
# ---------------------------------------------------------------------------
_DEFAULT_BUILD_STAMP: str = "0.1.0"


def _resolve_build_stamp() -> str:
    try:
        ver = importlib.metadata.version("eprjphys").strip()
        if ver:
            return ver
    except Exception:
        pass
    return _DEFAULT_BUILD_STAMP


def _build_ci_watermark_payload(*, carrier: str) -> WatermarkPayload:
    try:
        install_fp = get_install_fingerprint()
    except Exception:
        install_fp = "00000000"
    return build_payload(
        surface="ci",
        carrier=carrier,
        install_fp=install_fp,
        build_stamp=_resolve_build_stamp(),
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
                    "text": layout_rule.name if layout_rule else _RULE_DESCRIPTIONS.get(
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
                        "version": "0.1.0",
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
        qor_rows.append(("Worst Temp Rise", f"{metrics['worst_temp_rise_c']} °C"))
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
