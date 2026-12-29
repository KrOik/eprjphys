"""Build CI finding records and their plain-language fields."""

from __future__ import annotations

import math
from collections.abc import Mapping
from typing import Any

from eprjphys.report.rule_catalog import get_rule


def _q(val: float | None, decimals: int = 4) -> float | None:
    if val is None or not math.isfinite(val):
        return None
    rounded = round(float(val), decimals)
    return 0.0 if rounded == 0.0 else rounded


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
    name = rule.name if rule is not None else "预检检查项"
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
        is_geometry_rule = str(rule_id or "").upper().startswith(
            ("CONSTRAINT_", "PADCHECK_", "DFM_", "LAY_")
        )
        value_label = "提取值" if is_geometry_rule else "仿真值"
        if limit_op == "min":
            if unit == "个":
                measured_text = (
                    f"{value_label} {int(round(m_val))} 个，要求 ≥ {int(round(l_val))} 个"
                )
            else:
                measured_text = f"{value_label} {m_val:g}{unit_sfx}，要求 ≥ {l_val:g}{unit_sfx}"
        elif limit_op == "max":
            measured_text = f"{value_label} {m_val:g}{unit_sfx}，上限 ≤ {l_val:g}{unit_sfx}"
        elif limit_op == "zero":
            if m_val <= 0.0:
                measured_text = "边界擦边接触（重叠面积 < 0.01 mm²，要求 0 mm² 无重叠）"
            elif m_val < 0.01:
                measured_text = (
                    f"重叠面积 < 0.01 mm²（{value_label} {m_val:.4f} mm²，要求 0 mm² 无重叠）"
                )
            else:
                measured_text = f"重叠面积 {m_val:.2f} mm²，要求 0 mm²（禁止重叠）"
        else:
            measured_text = f"{value_label} {measured:g}{unit_sfx}，允许 {limit:g}{unit_sfx}"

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
