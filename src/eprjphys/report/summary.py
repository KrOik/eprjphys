"""Compact Top-N summaries, offline HTML report writer, and beginner-friendly PCB diagnostics."""

from __future__ import annotations

import html
import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from eprjphys.core.layout_limits import LayoutLimit
from eprjphys.core.payload import (
    PREC_MV,
    PREC_TEMP_C,
    PREC_V,
    quantize_float,
    sanitize_error_text,
    truncate_top_n,
)
from eprjphys.core.payload import (
    make_finding_id as make_finding_id,
)
from eprjphys.report.rule_catalog import (
    CURRENT_DENSITY_ERROR_A_MM2,
    CURRENT_DENSITY_WARN_A_MM2,
    IR_DROP_ERROR_PCT,
    IR_DROP_WARN_PCT,
    RETURN_PATH_ERROR_SCORE,
    RETURN_PATH_KIND_RULE_CODES,
    TEMP_ERROR_C,
    TEMP_RISE_ERROR_C,
    TEMP_RISE_WARN_C,
    TEMP_WARN_C,
    VIA_LOAD_ERROR_PCT,
    VIA_LOAD_WARN_PCT,
    RuleThresholds,
    rule_limit_text,
    rule_why,
)

# Standard PCB / EasyEDA Pro terminology mappings (avoid inventing new jargon).
RETURN_PATH_KIND_LABELS: dict[str, str] = {
    "split_crossing": "跨越铜皮缝隙",
    "antipad_void": "经过过孔挖空区",
    "layer_transition": "换层缺回流地孔",
}

PATCH_KIND_LABELS: dict[str, str] = {
    "add_current_via": "并联载流过孔",
    "add_thermal_via": "散热过孔",
    "add_stitching_via": "地回流缝合孔",
    "widen_trace": "加宽走线",
    "shove_trace": "偏心让位加宽",
    "add_copper_strap": "细颈并联补强",
}

BLOCKING_REASON_LABELS: dict[str, str] = {
    "no_matching_trace": "此处为覆铜区域而非单根走线",
    "insufficient_widen_delta": "周围线距较紧，无法明显加宽",
    "no_free_space": "周围器件或走线密集，无安全打孔空位",
    "keepout": "命中禁止布线/禁止打孔区域",
    "keepout_violation": "命中禁止布线/禁止打孔区域",
    "foreign_copper_clearance": "与其他网络铜皮或焊盘安全间距不足",
    "clearance": "与其他网络对象安全间距不足",
    "antipad_clearance": "与内层过孔反焊盘挖空区冲突",
    "inner_plane_antipad_return_path": "会在内层地平面上挖出新的空洞，反而破坏高速线回流",
    "candidate_via_overlap": "与另一个推荐过孔位置重叠",
    "existing_same_net_via_overlap": "附近已有同网络过孔，无需重复添加",
    "degenerate_trace": "该段走线过短，无法单独加宽",
    "clearance_conflict": "与其他网络对象安全间距不足",
    "keepout_conflict": "命中禁止布线/禁止打孔区域",
    "board_edge": "离板边太近",
    "board_edge_clearance": "距板框或槽孔边界安全间距不足",
    "no_same_net_copper": "附近安全空位缺少同网络铜皮落点，无法形成有效连接",
    "outline": "离板边太近",
}

SEVERITY_RANK: dict[str, int] = {"error": 0, "warn": 1, "ok": 2}

_INNER_LAYER_RE = re.compile(r"^(?:inner|in|l)[_\-\s]?(\d+)(?:[_\-\s]+(.+))?$", re.I)


def max_severity(*levels: str) -> str:
    """Return the highest severity among `'error'`, `'warn'`, and `'ok'`."""
    best = "ok"
    best_rank = SEVERITY_RANK["ok"]
    for lvl in levels:
        rank = SEVERITY_RANK.get(lvl, 2)
        if rank < best_rank:
            best = lvl
            best_rank = rank
    return best


def layer_display_name(layer: str) -> str:
    """Convert raw EDA layer names (e.g. `TopLayer`, `Inner1_GND`) to EasyEDA Pro Chinese labels."""
    raw = (layer or "").strip()
    if not raw:
        return "未知层"
    if "->" in raw:
        parts = [layer_display_name(p) for p in raw.split("->", 1)]
        return f"{parts[0]}→{parts[1]}"

    low = raw.lower()
    if low in {"toplayer", "top layer", "top", "f.cu", "l1_top"}:
        return "顶层"
    if low in {"bottomlayer", "bottom layer", "bottom", "bot", "b.cu"}:
        return "底层"
    if low in {"multilayer", "all", "*"}:
        return "多层"

    match = _INNER_LAYER_RE.match(raw)
    if match:
        idx = match.group(1)
        suffix = (match.group(2) or "").strip()
        return f"内层{idx} ({suffix})" if suffix else f"内层{idx}"
    return raw


def grade_ir_drop(
    drop_mv: float,
    nominal_voltage_v: float,
    *,
    thresholds: RuleThresholds | None = None,
) -> tuple[str, float]:
    """Grade IR-drop using relative percentage of rail voltage."""
    pct = float(drop_mv) / (float(nominal_voltage_v) * 1000.0) * 100.0 if nominal_voltage_v > 0.0 else 0.0
    pct_r = round(max(0.0, pct), 2)
    err_pct = thresholds.drop_error_pct if thresholds is not None else IR_DROP_ERROR_PCT
    warn_pct = thresholds.drop_warn_pct if thresholds is not None else IR_DROP_WARN_PCT
    if pct_r >= err_pct:
        return "error", pct_r
    if pct_r >= warn_pct:
        return "warn", pct_r
    return "ok", pct_r


def grade_current_density(
    j_a_per_mm2: float,
    *,
    thresholds: RuleThresholds | None = None,
) -> str:
    """Grade local copper current density (A/mm^2) against practical PCB screening thresholds."""
    j = float(j_a_per_mm2)
    err_j = thresholds.j_error_a_mm2 if thresholds is not None else CURRENT_DENSITY_ERROR_A_MM2
    warn_j = thresholds.j_warn_a_mm2 if thresholds is not None else CURRENT_DENSITY_WARN_A_MM2
    if j >= err_j:
        return "error"
    if j >= warn_j:
        return "warn"
    return "ok"


def grade_temperature(
    peak_temp_c: float | None,
    ambient_temp_c: float = 25.0,
    *,
    thermal_runaway_risk: bool = False,
    thresholds: RuleThresholds | None = None,
) -> str:
    """Grade steady-state peak board temperature and temperature rise."""
    if thermal_runaway_risk:
        return "error"
    if peak_temp_c is None:
        return "ok"
    rise = float(peak_temp_c) - float(ambient_temp_c)
    t_err = thresholds.temp_error_c if thresholds is not None else TEMP_ERROR_C
    t_warn = thresholds.temp_warn_c if thresholds is not None else TEMP_WARN_C
    tr_err = thresholds.temp_rise_error_c if thresholds is not None else TEMP_RISE_ERROR_C
    tr_warn = thresholds.temp_rise_warn_c if thresholds is not None else TEMP_RISE_WARN_C
    if float(peak_temp_c) >= t_err or rise >= tr_err:
        return "error"
    if float(peak_temp_c) >= t_warn or rise >= tr_warn:
        return "warn"
    return "ok"


def grade_via_status(
    status: str,
    utilization: float,
    *,
    thresholds: RuleThresholds | None = None,
) -> str:
    """Map via status/utilization to unified `'error' | 'warn' | 'ok'` severity."""
    st = (status or "").upper()
    err_pct = thresholds.via_error_util_pct if thresholds is not None else VIA_LOAD_ERROR_PCT
    warn_pct = thresholds.via_warn_util_pct if thresholds is not None else VIA_LOAD_WARN_PCT
    if st == "OVERLOAD" or float(utilization) * 100.0 >= err_pct:
        return "error"
    if st == "WARNING" or float(utilization) * 100.0 >= warn_pct:
        return "warn"
    return "ok"


def grade_return_path_severity(
    severity_score: float,
    kind: str = "",
    *,
    thresholds: RuleThresholds | None = None,
) -> str:
    """Map numeric return-path score to unified `'error' | 'warn' | 'ok'` severity."""
    score = float(severity_score)
    err_score = (
        thresholds.return_path_error_score if thresholds is not None else RETURN_PATH_ERROR_SCORE
    )
    if score >= err_score:
        return "error"
    if score > 0.0 or kind:
        return "warn"
    return "ok"


def translate_blocking_reason(reason: str) -> str:
    """Translate patch generator blocking reason codes into plain Chinese PCB explanations."""
    raw = (reason or "").strip()
    if not raw:
        return "周围空间或安全间距受限"
    low = raw.lower()
    base = low.split(":", 1)[0].strip()
    if base in BLOCKING_REASON_LABELS:
        return BLOCKING_REASON_LABELS[base]
    if low in BLOCKING_REASON_LABELS:
        return BLOCKING_REASON_LABELS[low]
    for key, label in BLOCKING_REASON_LABELS.items():
        if key in low:
            return label
    # Never show the raw generator code to users; it stays in ``blocking_reason``.
    return "周围空间或安全间距受限"


def _fmt_num(value: float, digits: int = 2) -> str:
    if 0 < abs(value) < 10 ** -digits:
        return f"{value:.3g}"
    text = f"{float(value):.{digits}f}"
    if "." in text:
        text = text.rstrip("0").rstrip(".")
    return text or "0"


def _measured_block(
    *,
    rule_code: str,
    measured: float | None,
    unit: str,
    measured_text: str,
    limit: float | None = None,
    thresholds: RuleThresholds | None = None,
    layout_limits: Mapping[str, LayoutLimit] | None = None,
) -> dict[str, Any]:
    """Common structured fields shared by every physics finding."""
    return {
        "rule_code": rule_code,
        "measured": None if measured is None else round(float(measured), 3),
        "limit": None if limit is None else round(float(limit), 3),
        "unit": unit,
        "measured_text": measured_text,
        "limit_text": rule_limit_text(
            rule_code, thresholds=thresholds, layout_limits=layout_limits
        ),
        "why": rule_why(rule_code),
    }


def describe_layout_issue(
    issue,
    *,
    layout_limits: Mapping[str, LayoutLimit] | None = None,
) -> dict[str, Any]:
    """Attach units, engineering limits and specific board-editing actions to a measured issue."""
    from eprjphys.core.layout_limits import LAYOUT_LIMITS
    from eprjphys.report.rule_catalog import get_rule

    code, ev = issue.rule_code, issue.evidence
    rule = get_rule(code)
    limit = (layout_limits or LAYOUT_LIMITS)[code]
    effective_limit_text = rule_limit_text(code, layout_limits=layout_limits) or rule.limit_text
    name, net = issue.refdes, issue.net
    x, y = issue.x_mm, issue.y_mm
    layer = layer_display_name(issue.layer)
    location = f"{layer} ({x:.3f}, {y:.3f}) mm"
    item = f"{name} 的 {issue.pin} 脚" if issue.pin else name
    subject = f"{item}（{net}）" if name else net
    context = ""
    instruction = rule.fix_hint
    if code.startswith("LAY_PROTECTION_"):
        subject = f"{ev['connector']} 接口到 {ev['protected']} 的 {net} 线上，{name}"
        context = (
            f"从接口到保护器件 {ev['entry_mm']:.3f} mm，"
            f"到芯片 {ev['chip_mm']:.3f} mm，支线折算 {ev['stub_mm']:.3f} mm"
        )
        if "guard_return_mm" in ev:
            context = (
                f"回到同一接口地脚，{name} 走 {ev['guard_return_mm']:.3f} mm，"
                f"{ev['protected']} 走 {ev['chip_return_mm']:.3f} mm"
            )
    elif code.startswith("LAY_DECOUPLING_"):
        context = f"对应接地脚为 {name} 的 {ev['ground_pin']} 脚（{ev['ground_net']}）"
        if "capacitor" in ev:
            subject += f" 与 {ev['capacitor']} 之间"
            context += (
                f"；供电侧 {ev['power_mm']:.3f} mm，回流侧 {ev['return_mm']:.3f} mm，"
                f"封装内按直线估算 {ev['connection_mm']:.3f} mm，"
                f"全长 {ev['length_mm']:.3f} mm，包围面积约 {ev['area_mm2']:.3f} mm²"
            )
            instruction = instruction.replace("把电容", f"把 {ev['capacitor']} ")
        elif "capacitors" in ev:
            context += "；未能经下列电容闭合：" + "、".join(ev["capacitors"])
    elif code.startswith("LAY_FEEDBACK_"):
        subject += " 与 " + "、".join(ev["divider_refs"]) + " 之间"
        context = f"电感为 {ev['coil']}，开关网络为 {ev['switch_net']}"
        if "adjacent" in ev:
            context += (
                f"；最近的是{layer_display_name(ev['aggressor_layer'])}的 "
                f"{ev['adjacent']}，两层高度差 {ev['separation_z_mm']:.3f} mm"
            )
    elif code == "LAY_SHUNT_SHARED":
        context = (
            f"从 {item} 到 {ev['receiver']} 的 {ev['sense_pin']} 脚，"
            f"与通向 {ev['main_ref']} 的电流路径重叠"
        )
    elif code == "LAY_THERMAL_VIAS":
        context = f"焊盘内实际钻孔 {ev['drilled']} 个，接通另一层地铜 {issue.measured:g} 个"
    elif code == "LAY_POUR_NECK":
        if "near_ref" in ev:
            subject = f"{ev['near_ref']} 的 {ev['near_pin']} 脚附近的 {net}"
        smaller = min(ev["bank_areas_mm2"])
        context = f"断开这段窄铜后，本层分出的较小一片铜面积约 {smaller:.3f} mm²"
    elif code == "LAY_PAD_SPOKES":
        context = f"焊盘有 {ev['spoke_count']} 根连接线"
        instruction += f"均分时每根至少 {limit.value / ev['spoke_count']:.3f} mm。"
    elif code == "LAY_SENSITIVE_CLEARANCE":
        device = "晶振" if ev["device"] == "crystal" else "基准源"
        subject = f"{net} 与{layer_display_name(ev['device_layer'])}{device} {name} 之间"
        context = "走线从器件投影区穿过或触及边界" if ev["crossing"] else "走线靠近器件边缘"
    elif code == "LAY_CRYSTAL_VIA":
        subject = f"{layer_display_name(ev['device_layer'])}晶振 {name}（{net}）"
        via_nets = "、".join(ev.get("via_nets") or [])
        context = (
            f"晶振本体投影区内检测到 {ev['via_count']} 个过孔"
            + (f"（涉及网络：{via_nets}）" if via_nets else "")
        )
    elif code == "LAY_CRYSTAL_NEXT_LAYER_VOID":
        next_zh = layer_display_name(ev["next_layer"])
        subject = f"{layer_display_name(ev['device_layer'])}晶振 {name} 下方{next_zh}（{net}）"
        ratio_pct = float(ev.get("overlap_ratio", 0.0)) * 100.0
        overlap_nets = "、".join(ev.get("overlap_nets") or [])
        context = (
            f"晶振投影区在{next_zh}仍有覆铜/走线覆盖（约占投影面积 {ratio_pct:.1f}%）"
            + (f"，涉及网络：{overlap_nets}" if overlap_nets else "")
        )
    elif code == "LAY_CRYSTAL_THIN_POUR":
        subject = f"{layer_display_name(ev['device_layer'])}晶振 {name} 内部铺铜（{net}）"
        context = (
            f"晶振本体内部渗入 {ev.get('thin_pour_count', 1)} 处细铺铜铜线，"
            f"最窄处面积约 {ev.get('pour_area_mm2', 0.0):.3f} mm²"
        )
    elif code == "LAY_ACUTE_ANGLE":
        context = (
            f"走线在拐点处形成 {ev.get('angle_deg', issue.measured):.1f}° 锐角"
            f"（相邻两段长 {ev.get('seg1_len_mm', 0.0):.3f} mm / "
            f"{ev.get('seg2_len_mm', 0.0):.3f} mm）"
        )
    elif code == "LAY_VIA_IN_PAD":
        via_net = ev.get("via_net", "")
        if ev.get("inside_pad"):
            context = f"未塞孔/未盖油过孔（{via_net}）直接落入贴片焊盘内"
        else:
            context = (
                f"焊盘边缘距最近未塞孔/未盖油过孔（{via_net}）仅 {issue.measured:.3f} mm"
            )
    elif code == "LAY_COPPER_EDGE_CLEARANCE":
        feat_map = {"trace": "走线", "polygon": "铺铜", "pad": "焊盘"}
        feat_zh = feat_map.get(ev.get("feature", ""), "铜图形")
        context = f"{layer} {feat_zh}距板框边缘最短距离仅 {issue.measured:.3f} mm"
    elif code == "LAY_TOMBSTONE_ASYMMETRY":
        pkg = ev.get("package", "")
        context = (
            f"小封装阻容（{pkg}）两焊盘导出铜宽分别为 "
            f"{ev.get('pad1_width_mm', 0.0):.3f} mm（{ev.get('pad1_net', '')}）与 "
            f"{ev.get('pad2_width_mm', 0.0):.3f} mm（{ev.get('pad2_net', '')}），"
            f"热不对称比达 {issue.measured:.2f} 倍"
        )
    elif code == "LAY_MOUNTING_HOLE_KEEPOUT":
        hole_ref = ev.get("hole_ref", "安装孔")
        drill = ev.get("hole_drill_mm", 0.0)
        context = (
            f"器件 {name} 距安装孔 {hole_ref}（钻孔 Ø{drill:.2f} mm）边缘仅 {issue.measured:.3f} mm"
        )
    elif code == "LAY_COMPONENT_EDGE_CLEARANCE":
        context = f"贴片器件 {name} 外廓距板框边缘仅 {issue.measured:.3f} mm"
    elif code == "LAY_3W_CROSSTALK_SPACING":
        neighbor = ev.get("neighbor_net", "")
        parallel_mm = ev.get("parallel_mm", 0.0)
        spacing_mm = ev.get("spacing_mm", 0.0)
        context = (
            f"与异网走线 {neighbor} 并行约 {parallel_mm:.2f} mm，"
            f"边缘净距仅 {spacing_mm:.3f} mm（折合 {issue.measured:.2f} 倍线宽）"
        )
    elif code == "LAY_20H_PLANE_PULLBACK":
        ref_lyr = layer_display_name(ev.get("ref_layer", ""))
        pb = ev.get("pullback_mm", 0.0)
        h_mm = ev.get("dielectric_h_mm", 0.0)
        context = (
            f"相对相邻地层{ref_lyr}外边缘内缩仅 {pb:.3f} mm"
            f"（层间介质厚 H={h_mm:.3f} mm，折合 {issue.measured:.1f}H）"
        )
    elif code == "LAY_HS_PLANE_SPLIT_CROSSING":
        ref_lyrs = "、".join(layer_display_name(r) for r in (ev.get("ref_layers") or ()))
        context = (
            f"高速走线跨越相邻参考层（{ref_lyrs}）平面分割缝，"
            f"未覆盖段长度约 {issue.measured:.3f} mm"
        )
    elif code == "LAY_RETURN_VIA_DISTANCE":
        s_lyr = layer_display_name(ev.get("start_layer", ""))
        e_lyr = layer_display_name(ev.get("end_layer", ""))
        if ev.get("missing_gnd_via"):
            context = f"高速信号从{s_lyr}换层至{e_lyr}，周边未检测到跨层回流地过孔"
        else:
            context = (
                f"高速信号从{s_lyr}换层至{e_lyr}，"
                f"最近回流地过孔（{ev.get('nearest_gnd_net', 'GND')}）"
                f"中心距达 {issue.measured:.3f} mm"
            )
    elif code == "LAY_HS_STUB_LENGTH":
        kind = "测试点分支" if ev.get("is_testpoint") else "悬空残桩"
        context = f"高速网络检测到 {kind}，从分叉点至末端长度达 {issue.measured:.3f} mm"
    elif code == "LAY_DIFF_INTRA_SKEW":
        p_net = ev.get("pos_net", "")
        n_net = ev.get("neg_net", "")
        p_len = ev.get("pos_length_mm", 0.0)
        n_len = ev.get("neg_length_mm", 0.0)
        context = (
            f"差分对 {ev.get('pair_name', '')}（{p_net} {p_len:.3f} mm / "
            f"{n_net} {n_len:.3f} mm）对内长度差达 {issue.measured:.3f} mm"
        )
    unit = limit.unit
    estimate = code in {"LAY_DECOUPLING_LENGTH", "LAY_DECOUPLING_AREA"} or (
        ev.get("sparse") or ev.get("inline_mm")
    )
    method = "按布线估算" if estimate else "图上量得"
    measured_text = f"{method} {issue.measured:g} {unit}，{effective_limit_text}"
    headline = f"{subject}：{rule.name}，位置在{location}。"
    step = f"在嘉立创 EDA 中定位到{location} 的 {net}，{instruction}"
    if code not in {"LAY_PAD_SPOKES", "LAY_SHUNT_SHARED"}:
        step += f"复查时，{effective_limit_text}。"
    info = _measured_block(
        rule_code=code,
        measured=issue.measured,
        unit=unit,
        measured_text=measured_text,
        limit=limit.value,
        layout_limits=layout_limits,
    )
    pair = "|".join(
        str(ev.get(key, ""))
        for key in ("connector", "protected", "receiver", "neighbor_net", "pair_name", "hole_ref")
    )
    return {
        **info,
        "id": make_finding_id(
            "layout", net, issue.layer, x, y, f"{code}|{name}|{issue.pin}|{pair}"
        ),
        "category": "layout",
        "rule": rule.name,
        "rule_name": rule.name,
        "severity_level": "warn",
        "title": rule.name,
        "headline": headline,
        "net": net,
        "refdes": name,
        "pin": issue.pin,
        "layer": issue.layer,
        "layer_display": layer,
        "x_mm": x,
        "y_mm": y,
        "measured": issue.measured,
        "comparison": "ge" if limit.minimum else "le",
        "explanation": "。".join(s for s in (context, measured_text, rule.why) if s),
        "fix_suggestion": step,
        "fix_steps": [step],
        "fix_native": False,
        "fix_patch_ids": [],
        "evidence": ev,
    }


def layout_summary(
    audit,
    top_n: int | None = None,
    *,
    layout_limits: Mapping[str, LayoutLimit] | None = None,
) -> dict[str, Any]:
    """Counts and gate budgets always refer to all rows, not a truncated preview."""
    from collections import Counter

    count = len(audit.findings)
    shown = audit.findings[:top_n]
    status = (
        "partial"
        if audit.skipped
        else "review"
        if count
        else ("clear" if audit.checked else "not_evaluated")
    )
    return {
        "status": status,
        "finding_count": count,
        "counts": dict(sorted(Counter(f.rule_code for f in audit.findings).items())),
        "checked": dict(sorted(audit.checked.items())),
        "skipped": dict(sorted(audit.skipped.items())),
        "findings": [describe_layout_issue(f, layout_limits=layout_limits) for f in shown],
        "omitted": count - len(shown),
        "decoupling_loops": audit.loops[:top_n],
        "loops_omitted": len(audit.loops) - len(audit.loops[:top_n]),
        "scope_note": (
            "按已识别的引脚和实际铜形预筛。长度与面积来自布板几何估算，"
            "复杂铜面采用近似路径；不代替实测或投板签核。"  # eds-allow: copy
        ),
    }


def describe_device_junction(
    *,
    refdes: str,
    layer: str,
    power_w: float,
    board_temp_c: float,
    junction_temp_c: float,
    tj_max_c: float | None = None,
    margin_c: float | None = None,
    over_temp: bool = False,
    heat_to_board_ratio: float = 1.0,
    model_kind: str = "2r",
    network_topology: str = "legacy_2r",
    case_top_temp_c: float | None = None,
    heat_to_epad_w: float | None = None,
    heat_to_leads_w: float | None = None,
    heat_to_balls_inner_w: float | None = None,
    heat_to_balls_outer_w: float | None = None,
    psi_jt_implied_c_per_w: float | None = None,
    psi_jb_implied_c_per_w: float | None = None,
    psi_jt_spec_c_per_w: float | None = None,
    psi_jb_spec_c_per_w: float | None = None,
    energy_balance_rel_err: float | None = None,
) -> dict[str, Any]:
    """Generate beginner-friendly Chinese explanation for a device junction thermal result."""
    if over_temp:
        sev = "error"
    elif margin_c is not None and margin_c < 15.0:
        sev = "warn"
    else:
        sev = "ok"
    layer_cn = layer_display_name(layer)
    board_pct = max(0.0, min(100.0, float(heat_to_board_ratio) * 100.0))
    top_pct = max(0.0, 100.0 - board_pct)

    if sev == "error":
        title = f"芯片结温超限（{refdes}，Tj={junction_temp_c:.1f}°C）"
        headline = f"{refdes} 预计结温 {junction_temp_c:.1f}°C，已超过上限 {tj_max_c:.0f}°C"
        fix = (
            f"请优先在 {refdes} 散热焊盘下增加散热过孔阵列并扩大底层/内层地铜皮散热面积；"
            "若仍偏高，可在封装顶部加装散热片或导热垫片。"
        )
    elif sev == "warn":
        title = f"芯片结温余量偏小（{refdes}，余量 {margin_c:.1f}°C）"
        headline = f"{refdes} 结温 {junction_temp_c:.1f}°C，距上限仅剩 {margin_c:.1f}°C"
        fix = f"建议在 {refdes} 附近增大铺铜面积或补充散热过孔，留出至少 15°C 安全余量。"
    else:
        title = f"芯片结温正常（{refdes}，Tj={junction_temp_c:.1f}°C）"
        headline = f"{refdes} 结温 {junction_temp_c:.1f}°C，处于安全范围内"
        fix = "当前散热余量充足，无需额外改动。"

    topo_suffix = f" / {network_topology}" if network_topology else ""
    explanation = (
        f"器件 {refdes}（{layer_cn}，功耗 {power_w:.2f} W，模型 {model_kind}{topo_suffix}）"
        f"板面温度 {board_temp_c:.1f}°C、预计结温 {junction_temp_c:.1f}°C"
    )
    if case_top_temp_c is not None:
        explanation += f"、顶壳温度 {case_top_temp_c:.1f}°C"
    explanation += f"（热量约 {board_pct:.0f}% 经 PCB 铜皮导走，{top_pct:.0f}% 经封装顶部散出"
    if network_topology == "epad_leads" and (heat_to_epad_w is not None or heat_to_leads_w is not None):
        parts = []
        if heat_to_epad_w is not None:
            parts.append(f"EPAD {heat_to_epad_w:.2f} W")
        if heat_to_leads_w is not None:
            parts.append(f"引脚 {heat_to_leads_w:.2f} W")
        explanation += "；分路：" + " / ".join(parts)
    elif network_topology == "bga" and (
        heat_to_balls_inner_w is not None or heat_to_balls_outer_w is not None
    ):
        parts = []
        if heat_to_balls_inner_w is not None:
            parts.append(f"内球 {heat_to_balls_inner_w:.2f} W")
        if heat_to_balls_outer_w is not None:
            parts.append(f"外球 {heat_to_balls_outer_w:.2f} W")
        explanation += "；分路：" + " / ".join(parts)
    elif network_topology == "leaded" and heat_to_leads_w is not None:
        explanation += f"；引脚 {heat_to_leads_w:.2f} W"
    explanation += "）。"
    if psi_jt_implied_c_per_w is not None or psi_jb_implied_c_per_w is not None:
        psi_parts = []
        if psi_jt_implied_c_per_w is not None:
            psi_parts.append(f"ΨJT={psi_jt_implied_c_per_w:.2f} K/W")
        if psi_jb_implied_c_per_w is not None:
            psi_parts.append(f"ΨJB={psi_jb_implied_c_per_w:.2f} K/W")
        explanation += "等效热特征参数：" + "，".join(psi_parts) + "。"
    if tj_max_c is not None and margin_c is not None:
        explanation += f"额定最大结温 {tj_max_c:.0f}°C，热余量 {margin_c:+.1f}°C。"

    out: dict[str, Any] = {
        "refdes": refdes,
        "layer": layer,
        "layer_display": layer_cn,
        "severity_level": sev,
        "power_w": round(float(power_w), 4),
        "board_temp_c": round(float(board_temp_c), 2),
        "junction_temp_c": round(float(junction_temp_c), 2),
        "tj_max_c": round(float(tj_max_c), 2) if tj_max_c is not None else None,
        "margin_c": round(float(margin_c), 2) if margin_c is not None else None,
        "over_temp": bool(over_temp),
        "heat_to_board_ratio": round(float(heat_to_board_ratio), 4),
        "model_kind": model_kind,
        "network_topology": network_topology,
        "title": title,
        "headline": headline,
        "explanation": explanation,
        "fix_suggestion": fix,
    }
    if case_top_temp_c is not None:
        out["case_top_temp_c"] = round(float(case_top_temp_c), 2)
    for k, val, digits in (
        ("heat_to_epad_w", heat_to_epad_w, 4),
        ("heat_to_leads_w", heat_to_leads_w, 4),
        ("heat_to_balls_inner_w", heat_to_balls_inner_w, 4),
        ("heat_to_balls_outer_w", heat_to_balls_outer_w, 4),
        ("psi_jt_implied_c_per_w", psi_jt_implied_c_per_w, 2),
        ("psi_jb_implied_c_per_w", psi_jb_implied_c_per_w, 2),
        ("psi_jt_spec_c_per_w", psi_jt_spec_c_per_w, 2),
        ("psi_jb_spec_c_per_w", psi_jb_spec_c_per_w, 2),
        ("energy_balance_rel_err", energy_balance_rel_err, 6),
    ):
        if val is not None:
            out[k] = round(float(val), digits)
    return out


def describe_hotspot(
    *,
    net: str,
    layer: str,
    x_mm: float,
    y_mm: float,
    current_density_a_mm2: float,
    drop_mv: float,
    nominal_voltage_v: float,
    thresholds: RuleThresholds | None = None,
) -> dict[str, Any]:
    """Generate beginner-friendly Chinese title, explanation, and fix guidance for an IR hotspot."""
    drop_sev, drop_pct = grade_ir_drop(drop_mv, nominal_voltage_v, thresholds=thresholds)
    j_sev = grade_current_density(current_density_a_mm2, thresholds=thresholds)
    sev = max_severity(drop_sev, j_sev)
    layer_cn = layer_display_name(layer)
    pos = f"({x_mm:.1f}, {y_mm:.1f}) mm"
    # The rule that actually tripped decides the headline and the limit shown.
    drop_driven = SEVERITY_RANK.get(drop_sev, 2) <= SEVERITY_RANK.get(j_sev, 2)

    if sev == "error":
        title = f"电源走线/铜皮瓶颈严重（{layer_cn}）"
        headline = (
            f"{net} 供电不足：到这里电压已掉了 {drop_pct:.1f}%"
            if drop_driven
            else f"{net} 走线太窄：电流挤在一处，局部会明显发热"
        )
    elif sev == "warn":
        title = f"局部电流偏密或压降偏大（{layer_cn}）"
        headline = (
            f"{net} 压降偏大：到这里电压掉了 {drop_pct:.1f}%"
            if drop_driven
            else f"{net} 走线偏窄：电流比较集中"
        )
    else:
        title = f"局部电流分布偏高但仍在安全范围（{layer_cn}）"
        headline = f"{net} 在{layer_cn}的电流分布正常"

    explanation = (
        f"网络 {net} 在{layer_cn} ({x_mm:.2f}, {y_mm:.2f}) mm 处电流密度达 "
        f"{current_density_a_mm2:.1f} A/mm²，累计压降 {_fmt_num(drop_mv)} mV"
        f"（占 {nominal_voltage_v:.2f}V 电源的 {drop_pct:.2f}%）。"
    )
    if sev == "error":
        explanation += "该处走线过细或覆铜变窄，容易发热并导致负载端电压偏低。"
        fix = (
            f"请优先加宽 {net} 在{layer_cn}该处的走线或补铺铜皮；"
            "若单层空间不足，可在上下层并联载流过孔分流，或将铜厚从 1oz 提升至 2oz。"
        )
        fix_steps = [
            f"定位到{layer_cn} {pos}，把这段 {net} 走线加宽，或把细线改成铺铜连接",
            f"空间不够时，在附近 {net} 铜皮上并联 2–3 个过孔，连到另一层的 {net} 铺铜",
            "仍不够时，把铜厚从 1 oz 改为 2 oz（下单时选择）",
        ]
    elif sev == "warn":
        explanation += "建议核对负载实际工作电流，避免长时间满载时局部偏热。"
        fix = f"建议适当加宽 {net} 在{layer_cn}的局部走线宽度，或增大相邻铺铜连接宽度。"
        fix_steps = [
            f"在{layer_cn} {pos} 附近把 {net} 走线适当加宽，或把细线改成铺铜连接",
            "核对负载的真实最大电流，确认面板里填写的电流没有偏小",
        ]
    else:
        explanation += "压降和载流密度均在常规设计安全范围内。"
        fix = "当前无需修改，保持现有走线宽度和铺铜连接即可。"
        fix_steps = []

    drop_err = thresholds.drop_error_pct if thresholds is not None else IR_DROP_ERROR_PCT
    drop_warn = thresholds.drop_warn_pct if thresholds is not None else IR_DROP_WARN_PCT
    j_err = thresholds.j_error_a_mm2 if thresholds is not None else CURRENT_DENSITY_ERROR_A_MM2
    j_warn = thresholds.j_warn_a_mm2 if thresholds is not None else CURRENT_DENSITY_WARN_A_MM2
    if drop_driven:
        measured = _measured_block(
            rule_code="PHY_IR_DROP",
            measured=drop_pct,
            unit="%",
            measured_text=(
                f"压降 {drop_pct:.1f}%（{_fmt_num(drop_mv)} mV，"
                f"电源 {_fmt_num(nominal_voltage_v)} V）"
            ),
            limit=drop_err if sev == "error" else drop_warn,
            thresholds=thresholds,
        )
    else:
        measured = _measured_block(
            rule_code="PHY_CURRENT_DENSITY",
            measured=current_density_a_mm2,
            unit="A/mm²",
            measured_text=(
                f"电流密度 {_fmt_num(current_density_a_mm2)} A/mm²（压降 {drop_pct:.1f}%）"
            ),
            limit=j_err if sev == "error" else j_warn,
            thresholds=thresholds,
        )

    return {
        "severity_level": sev,
        "voltage_drop_pct": drop_pct,
        "layer_display": layer_cn,
        "title": title,
        "headline": headline,
        "explanation": explanation,
        "fix_suggestion": fix,
        "fix_steps": fix_steps,
        **measured,
    }


def describe_via(
    *,
    via_id: str,
    net: str,
    x_mm: float,
    y_mm: float,
    start_layer: str,
    end_layer: str,
    current_a: float,
    rated_current_a: float,
    utilization: float,
    status: str,
    estimated_temp_rise_c: float,
    recommended_additional_vias: int,
    drill_mm: float,
    thresholds: RuleThresholds | None = None,
) -> dict[str, Any]:
    """Generate beginner-friendly Chinese explanation and fix guidance for a via load assessment."""
    sev = grade_via_status(status, utilization, thresholds=thresholds)
    pct = utilization * 100.0
    peak = max(abs(current_a), abs(rated_current_a))
    scale, unit = (1e6, "µA") if 0 < peak < 0.001 else (1e3, "mA") if 0 < peak < 1 else (1, "A")
    actual = f"{_fmt_num(current_a * scale)} {unit}"
    rated = f"{_fmt_num(rated_current_a * scale)} {unit}"
    span_cn = f"{layer_display_name(start_layer)}→{layer_display_name(end_layer)}"
    add_n = max(1, int(recommended_additional_vias))
    pos = f"({x_mm:.1f}, {y_mm:.1f}) mm"

    if sev == "error":
        title = f"过孔严重过载（{pct:.0f}%）"
        headline = f"{net} 的过孔电流太大：超出安全值 {pct - 100.0:.0f}%"
        explanation = (
            f"网络 {net} 的过孔 {via_id}（{span_cn}，孔径 {drill_mm:.2f} mm）"
            f"流过 {actual}，已超过单孔安全载流 {rated}"
            f"（负载率 {pct:.0f}%，单孔绝热保守估算温升约 +{estimated_temp_rise_c:.1f} K），"
            "长期通电存在孔壁过热烧毁风险。"
        )
        fix = (
            f"建议在该过孔 ({x_mm:.2f}, {y_mm:.2f}) mm 附近同网络铜皮上"
            f"并联至少 {add_n} 个同规格过孔分流，"
            "或在「缝合地过孔」标签页直接勾选并自动添加。"
        )
        fix_steps = [
            f"在 {pos} 这个过孔旁边的 {net} 铜皮上，再并联 {add_n} 个孔径 {drill_mm:.2f} mm 的过孔",
            "或点「修复…」让插件自动放置，放置后会自动跑 DRC，不通过会自动撤销",
        ]
    elif sev == "warn":
        title = f"过孔载流接近上限（{pct:.0f}%）"
        headline = f"{net} 的过孔电流接近上限（{pct:.0f}%）"
        explanation = (
            f"网络 {net} 的过孔 {via_id}（{span_cn}，孔径 {drill_mm:.2f} mm）"
            f"流过 {actual}，已达安全载流 {rated} 的 {pct:.0f}%"
            f"（单孔绝热保守估算温升约 +{estimated_temp_rise_c:.1f} K），余量偏小。"
        )
        fix = f"建议就近再并联 {add_n} 个同网络过孔以留出充足电流余量。"
        fix_steps = [f"在 {pos} 旁边的 {net} 铜皮上再并联 {add_n} 个同规格过孔，留出余量"]
    else:
        title = f"过孔载流正常（{pct:.0f}%）"
        headline = f"{net} 的过孔载流正常（{pct:.0f}%）"
        explanation = (
            f"网络 {net} 的过孔 {via_id}（{span_cn}，孔径 {drill_mm:.2f} mm）"
            f"流过 {actual}，在安全载流 {rated} 以内"
            f"（负载率 {pct:.0f}%）。"
        )
        fix = "当前过孔载流充足，无需额外补孔。"
        fix_steps = []

    return {
        "severity_level": sev,
        "layer_display": span_cn,
        "title": title,
        "headline": headline,
        "explanation": explanation,
        "fix_suggestion": fix,
        "fix_steps": fix_steps,
        **_measured_block(
            rule_code="PHY_VIA_LOAD",
            measured=pct,
            unit="%",
            measured_text=(
                f"负载率 {pct:.0f}%（流过 {actual}，单孔安全值 {rated}）"
            ),
            limit=(
                (thresholds.via_error_util_pct if thresholds is not None else VIA_LOAD_ERROR_PCT)
                if sev == "error"
                else (
                    thresholds.via_warn_util_pct if thresholds is not None else VIA_LOAD_WARN_PCT
                )
            ),
            thresholds=thresholds,
        ),
    }


def describe_return_path(
    *,
    net: str,
    layer: str,
    ref_layer: str,
    kind: str,
    length_mm: float,
    severity_score: float,
    stitching_net: str,
    stitch_xy_mm: tuple[float, float] | None = None,
    distance_mm: float = 2.5,
    merged_count: int = 1,
    thresholds: RuleThresholds | None = None,
) -> dict[str, Any]:
    """Generate beginner-friendly Chinese explanation and fix guidance for a return-path issue."""
    sev = grade_return_path_severity(severity_score, kind, thresholds=thresholds)
    kind_label = RETURN_PATH_KIND_LABELS.get(kind, "回流路径不连续")
    layer_cn = layer_display_name(layer)
    ref_cn = layer_display_name(ref_layer)
    stitch = stitching_net or "GND"
    fix = ""
    title = f"高速线{kind_label}（{net}）"
    span = "累计" if merged_count > 1 else ""
    if kind == "split_crossing":
        headline = f"{net} 在 {ref_cn} 上的参考覆铜不足，{span}约 {length_mm:.3f} mm"
        explanation = (
            f"{layer_cn}信号线 {net} 的线宽范围内，相邻参考层（{ref_cn}）覆铜不完整"
            f"（{span}约 {length_mm:.3f} mm）。请核对分割槽、铺铜边界和局部开窗。"
        )
    elif kind == "antipad_void":
        headline = f"{net} 经过 {ref_cn} 上的过孔避空区，{span}约 {length_mm:.3f} mm"
        explanation = (
            f"{layer_cn}信号线 {net} 与{ref_cn}上的过孔避空区重叠"
            f"（{span}约 {length_mm:.3f} mm）。过孔跨层范围和开窗轮廓均匹配，"
            "建议复核邻孔避空是否影响回流。"
        )
    else:
        headline = f"{net} 换层回流超距"
        explanation = f"{net} 在{layer_cn}换层时缺少可达的 {stitch} 回流路径。"
        if stitch_xy_mm is not None:
            x, y = stitch_xy_mm
            fix = f"在 ({x:.3f}, {y:.3f}) mm 放 1 个 {stitch} 缝合过孔"

    rule_code = RETURN_PATH_KIND_RULE_CODES.get(kind, "SI_SPLIT_CROSSING")
    merge_suffix = f"（已合并同线邻近 {merged_count} 处）" if merged_count > 1 else ""
    measured_text = (
        f"参考覆铜不足的长度{span}约 {length_mm:.3f} mm{merge_suffix}"
        if kind != "layer_transition"
        else f"沿铜皮 {distance_mm:g} mm 内无可达地孔{merge_suffix}"
    )
    return {
        "severity_level": sev,
        "kind_label": kind_label,
        "layer_display": layer_cn,
        "ref_layer_display": ref_cn,
        "title": title,
        "headline": headline,
        "explanation": explanation + merge_suffix,
        "fix_suggestion": fix,
        "fix_steps": [fix] if fix else [],
        **_measured_block(
            rule_code=rule_code,
            measured=length_mm if kind != "layer_transition" else None,
            unit="mm",
            measured_text=measured_text,
            limit=0.0 if kind != "layer_transition" else distance_mm,
        ),
        **(
            {"limit_text": f"换层回流路径 ≤ {distance_mm:g} mm"}
            if kind == "layer_transition" else {}
        ),
    }


def describe_patch(
    *,
    kind: str,
    net: str,
    layer: str,
    x_mm: float,
    y_mm: float,
    native_supported: bool,
    params: dict[str, Any],
) -> dict[str, Any]:
    """Generate beginner-friendly Chinese label, explanation, and action hint for a patch."""
    kind_label = PATCH_KIND_LABELS.get(kind, kind)
    layer_cn = layer_display_name(layer)

    if kind in {"shove_trace", "add_copper_strap"}:
        width = _fmt_num(float(params["target_width_mm"]))
        offset = float(params.get("max_offset_mm", 0.0))
        routes = params.get("routes_mm") or ()
        has_teardrop_fills = any(
            isinstance(r, dict) and bool(r.get("chamfers")) for r in routes
        )
        if kind == "shove_trace":
            if has_teardrop_fills:
                kind_label = "泪滴铺铜加宽"
                shift = f"避让偏移最多 {offset:.4f} mm，" if offset > 1e-6 else ""
                action = (
                    f"保留焊盘边界，以同网络实心铜区泪滴过渡，{shift}等效加宽至 {width} mm"
                )
            else:
                kind_label = "平滑加宽"
                shift = f"向空闲侧偏移最多 {offset:.4f} mm，" if offset > 1e-6 else ""
                action = f"保留原接点和焊盘尺寸，{shift}最大线宽 {width} mm"
        else:
            action = f"保留原铜皮，沿细颈并联一段 {width} mm 宽的铜线"
        return {
            "kind_label": kind_label,
            "layer_display": layer_cn,
            "title": f"{net}（{layer_cn}）{kind_label}",
            "action_text": f"{layer_cn} ({x_mm:.2f}, {y_mm:.2f}) mm：{action}",
            "explanation": f"{action}。不修改或覆盖焊盘，应用后自动复检 DRC。",
            "fix_suggestion": "建议先试算。应用后需重铺铜并复检 DRC。",
        }

    if kind == "add_current_via":
        title = f"在 {net} 添加并联载流过孔"
        explanation = (
            f"在 ({x_mm:.2f}, {y_mm:.2f}) mm 空位处并联一个 {net} 过孔（{layer_cn}），"
            "可分担过载过孔的电流并降低局部压降与发热。"
        )
        fix = "勾选后点击「一键补孔并运行 DRC 校验」，不通过会自动回滚。"
    elif kind == "add_thermal_via":
        title = f"在 {net} 添加散热过孔"
        explanation = (
            f"在 ({x_mm:.2f}, {y_mm:.2f}) mm 高温点附近添加散热过孔，"
            "将热量快速导通到其他铜层铺铜区散出。"
        )
        fix = "勾选后点击「一键补孔并运行 DRC 校验」，完成后可按 Ctrl+Z 一键撤销。"
    elif kind == "add_stitching_via":
        sig = str(params.get("signal_net") or "高速线")
        title = f"为 {sig} 添加 {net} 地回流缝合孔"
        explanation = f"缩短 {sig} 换层时的回流路径。"
        fix = ""
    else:
        orig_w = float(params.get("original_width_mm", 0.0))
        tgt_w = float(params.get("target_width_mm", 0.0))
        title = f"建议手动加宽 {net} 走线（{layer_cn}）"
        explanation = (
            f"该处走线当前宽度约 {orig_w:.2f} mm，建议加宽至 {tgt_w:.2f} mm 以降低压降和温升。"
        )
        fix = "点击定位到画布后，在嘉立创 EDA 中选中该段走线并在右侧属性栏修改线宽。"

    if not native_supported and kind != "widen_trace":
        fix = "请点击定位到画布后，在嘉立创 EDA 中手动调整对应走线或铜皮。"

    pos = f"({x_mm:.1f}, {y_mm:.1f}) mm"
    if kind == "widen_trace":
        orig_w = float(params.get("original_width_mm", 0.0))
        tgt_w = float(params.get("target_width_mm", 0.0))
        action = (
            f"把{layer_cn} {pos} 处这段 {net} 走线"
            f"从 {_fmt_num(orig_w)} mm 加宽到 {_fmt_num(tgt_w)} mm"
        )
    elif kind == "add_stitching_via":
        action = f"在 ({x_mm:.3f}, {y_mm:.3f}) mm 放 1 个 {net} 缝合过孔"
    elif kind == "add_thermal_via":
        action = f"在 {pos} 放 1 个 {net} 散热过孔"
    else:
        action = f"在 {pos} 并联 1 个 {net} 过孔"

    return {
        "kind_label": kind_label,
        "layer_display": layer_cn,
        "title": title,
        "action_text": action,
        "explanation": explanation,
        "fix_suggestion": fix,
    }


def describe_downgraded(
    *,
    kind: str,
    net: str,
    layer: str,
    x_mm: float,
    y_mm: float,
    blocking_reason: str,
) -> dict[str, Any]:
    """Generate beginner-friendly Chinese explanation for a skipped/manual-only recommendation."""
    kind_label = PATCH_KIND_LABELS.get(kind, kind)
    layer_cn = layer_display_name(layer)
    reason_cn = translate_blocking_reason(blocking_reason)

    title = f"需手动优化：{net}（{kind_label}，{layer_cn}）"
    explanation = (
        f"系统在 ({x_mm:.2f}, {y_mm:.2f}) mm 附近尝试自动生成"
        f"「{kind_label}」时主动避让：{reason_cn}。"
    )
    if kind in {"widen_trace", "shove_trace", "add_copper_strap"}:
        fix = "建议手动挪开周围信号线后再加宽电源走线，或改用更厚铜箔（2oz）/增加平行铺铜层。"
    elif kind == "add_stitching_via":
        fix = "建议手动将高速信号线微调至完整参考地铜皮上方，或在附近放置高频跨缝去耦电容。"
    elif kind == "add_thermal_via":
        fix = "建议手动扩大顶层/底层散热铺铜面积，或增加导热垫片辅助散热。"
    else:
        fix = "建议手动腾出一点空位后并联过孔，或适当增大该过孔孔径。"

    return {
        "kind_label": kind_label,
        "layer_display": layer_cn,
        "blocking_reason_label": reason_cn,
        "title": title,
        "explanation": explanation,
        "fix_suggestion": fix,
    }


def build_overall_assessment(
    *,
    net: str,
    voltage_v: float,
    max_drop_mv: float,
    peak_j_a_per_mm2: float,
    peak_temp_c: float | None,
    ambient_temp_c: float,
    overloaded_vias_count: int,
    warning_vias_count: int,
    split_crossings_count: int,
    proposed_patches_count: int,
    island_count: int,
    thermal_runaway_risk: bool,
    auto_coarsened: bool,
    actual_dx_mm: float,
    thresholds: RuleThresholds | None = None,
) -> dict[str, Any]:
    """Compute overall board health verdict, plain-Chinese summary, and top actionable fixes."""
    drop_sev, drop_pct = grade_ir_drop(max_drop_mv, voltage_v, thresholds=thresholds)
    j_sev = grade_current_density(peak_j_a_per_mm2, thresholds=thresholds)
    t_sev = grade_temperature(
        peak_temp_c,
        ambient_temp_c,
        thermal_runaway_risk=thermal_runaway_risk,
        thresholds=thresholds,
    )
    via_sev = "error" if overloaded_vias_count > 0 else ("warn" if warning_vias_count > 0 else "ok")
    split_sev = "warn" if split_crossings_count > 0 else "ok"

    health_level = max_severity(drop_sev, j_sev, t_sev, via_sev, split_sev)

    issues: list[str] = []
    actions: list[str] = []

    if thermal_runaway_risk:
        issues.append("存在热失控风险（温升持续发散或超限）")
        actions.append("立即检查设定电流是否过高，并大幅加宽电源铜皮/并联多颗过孔。")
    elif peak_temp_c is not None and t_sev != "ok":
        rise = peak_temp_c - ambient_temp_c
        issues.append(f"峰值温度偏高（{peak_temp_c:.1f}°C，温升 +{rise:.1f} K）")
        actions.append("在高温区域增大铺铜散热面积并并联散热过孔。")

    drop_err = thresholds.drop_error_pct if thresholds is not None else IR_DROP_ERROR_PCT
    drop_warn = thresholds.drop_warn_pct if thresholds is not None else IR_DROP_WARN_PCT
    if drop_sev == "error":
        issues.append(
            f"最大压降 {_fmt_num(max_drop_mv)} mV（占电源 {drop_pct:.1f}%，"
            f"超过 {drop_err:g}% 建议上限）"
        )
        actions.append(f"优先加宽 {net} 颈缩走线或局部补铺铜皮，降低线路电阻。")
    elif drop_sev == "warn":
        issues.append(f"最大压降 {_fmt_num(max_drop_mv)} mV（占电源 {drop_pct:.1f}%，略偏大）")
        actions.append(
            f"可适当加宽 {net} 主干走线或补充并联过孔，将压降控制在 {drop_warn:g}% 以内。"
        )

    if overloaded_vias_count > 0:
        issues.append(f"{overloaded_vias_count} 个过孔超载")
        actions.append(
            "在过载过孔旁并联同网络过孔分流"
            + ("（可直接使用「缝合地过孔」自动放置）。" if proposed_patches_count > 0 else "。")
        )
    elif warning_vias_count > 0:
        issues.append(f"{warning_vias_count} 个过孔载流接近上限")
        actions.append("建议在偏高负载过孔附近并联 1 个冗余过孔。")

    if split_crossings_count > 0:
        issues.append(f"检测到 {split_crossings_count} 处高速信号回流不连续")

    if island_count > 0:
        actions.append(f"注意：{net} 存在 {island_count} 处孤立死铜区，建议在 EDA 中检查铺铜连接。")

    if auto_coarsened:
        actions.append(
            f"提示：板卡尺寸较大，网格已自动放宽至 {actual_dx_mm:.2f} mm 以保证求解速度。"
        )

    if not issues:
        overall_summary = (
            f"电源网络 {net} 检查通过：最大压降 {_fmt_num(max_drop_mv)} mV"
            f"（占 {voltage_v:.2f}V 的 {drop_pct:.2f}%），未发现过孔超载或严重瓶颈。"
        )
    else:
        rail_ok = drop_sev == "ok" and j_sev == "ok" and t_sev == "ok" and via_sev == "ok"
        prefix = "发现高风险项需整改：" if health_level == "error" else "发现需关注项："
        if rail_ok and split_crossings_count > 0:
            overall_summary = (
                f"电源网络 {net} 压降与温升正常；全板回流{prefix}" + "；".join(issues) + "。"
            )
        else:
            overall_summary = f"网络 {net} {prefix}" + "；".join(issues) + "。"

    return {
        "health_level": health_level,
        "voltage_drop_pct": drop_pct,
        "overall_summary": overall_summary,
        "top_actions": actions[:5],
    }


def translate_bridge_error(
    exc: Exception | str,
    *,
    status: int | None = None,
    error_code: str | None = None,
    user_title: str | None = None,
    user_message: str | None = None,
    hints: list[str] | None = None,
    recoverable: bool | None = None,
) -> dict[str, Any]:
    """Convert raw Python/solver exceptions into a beginner-friendly Chinese error envelope."""
    if isinstance(exc, Exception):
        raw_msg = str(exc)
        etype = type(exc).__name__
    else:
        raw_msg = str(exc)
        etype = "BridgeError"

    low = raw_msg[:4096].lower()
    code = error_code
    title = user_title
    msg = user_message
    out_hints = list(hints) if hints else []
    rec = recoverable

    if code is None:
        if (
            "no open project" in low
            or "no active project" in low
            or "no open pcb" in low
            or "no active pcb" in low
            or "no active document" in low
            or "未打开工程" in raw_msg[:4096]
            or "未打开 pcb" in low
        ):
            code = "NO_OPEN_PROJECT"
        elif etype == "BoardTokenNotFoundError" or "board_token" in low:
            code = "BOARD_TOKEN_NOT_FOUND"
        elif isinstance(exc, OverflowError) or status == 413 or "exceeds limit" in low:
            code = "PAYLOAD_TOO_LARGE"
        elif "electrically disconnected" in low or "all sink terminals" in low:
            code = "DISCONNECTED_SINKS"
        elif (
            "no valid copper geometry" in low
            or "copper mask is empty" in low
            or "does not overlap copper" in low
        ):
            code = "NO_COPPER"
        elif "could not auto-select" in low or "requires non-empty source_refs" in low:
            code = "NO_ANALYZABLE_RAIL"
        elif (
            "unsupported file extension" in low
            or "payload is empty" in low
            or "badzipfile" in etype.lower()
            or "not a zip file" in low
            or "base64" in low
            or "filename" in low
            or "incorrect padding" in low
        ):
            code = "INVALID_FILE"
        elif status == 404 or etype == "NotFound":
            code = "NOT_FOUND"
        elif (
            status == 400
            or isinstance(exc, ValueError)
            or "json" in etype.lower()
            or "positive" in low
            or "finite" in low
            or "dx_mm" in low
            or "current_a" in low
            or "voltage_v" in low
            or "top_n" in low
            or "source_refs" in low
            or "sink_refs" in low
        ):
            code = "INVALID_PARAM"
        else:
            code = "SOLVER_ERROR"

    if code in {"INVALID_PARAM", "SOLVER_ERROR"}:
        if "exceeds max_grid_cells" in low:
            code = "GRID_LIMIT_EXCEEDED"
        elif "disconnected or stale hot loop" in low or "disconnected hot loop" in low:
            code = "STALE_HOT_LOOP"
        elif "no matching load probe" in low or "no matching source probe" in low:
            code = "PI_PROBE_MISMATCH"
        elif "pi ac memory pressure" in low:
            code = "PI_AC_MEMORY_PRESSURE"

    if code == "GRID_LIMIT_EXCEEDED" and not msg:
        counts = re.search(r"=(\d+)\s+exceeds max_grid_cells=(\d+)", low)
        if counts:
            msg = (
                f"当前网格共 {counts[1]} 格，超出上限 {counts[2]} 格。"
                "请增大网格步长后重算。"
            )

    defaults: dict[str, tuple[str, str, list[str], bool]] = {
        "PI_AC_MEMORY_PRESSURE": (
            "交流求解可用内存不足",
            "全回流网矩阵分解所需内存较大。请关闭其他求解任务后重试，或主动增大网格步长。",
            ["保留当前精度时，请先释放系统内存。"],
            True,
        ),
        "PI_PROBE_MISMATCH": (
            "测点与电源树不匹配",
            "所选电源或负载不在这条供电路径中。请核对电源网络、位号和电源树连接。",
            ["重新选择供电端或直接连接的负载。若修改过 PCB，请同步后重新识别。"],
            True,
        ),
        "GRID_LIMIT_EXCEEDED": (
            "网格数量超过求解上限",
            "当前板卡的层数和尺寸使网格超出上限。请增大网格步长后重算。",
            ["在检查精度中选择更粗的网格，例如将 0.5 mm 改为 1 mm。"],
            True,
        ),
        "STALE_HOT_LOOP": (
            "高频电流回路不连通或已过期",
            "高频电流回路断开或电源草稿已过期。请同步 PCB，重新识别并核对开关节点及回流连接。",
            ["若已更换板卡或修改网络，请同步 PCB 并重新生成供电草稿。"],
            True,
        ),
        "NO_OPEN_PROJECT": (
            "尚未打开工程或 PCB",
            "请先在嘉立创 EDA 中打开一个工程并切换到 PCB 页面，然后再进行同步或检查。",
            [
                "在嘉立创 EDA 中打开目标工程的 PCB 文档后，切回插件面板即可自动同步",
                "也可点击「打开文件…」直接导入本地 .epro2 / .epcb2 工程文件",
            ],
            True,
        ),
        "BOARD_TOKEN_NOT_FOUND": (
            "工程缓存已过期",
            "当前板卡的临时缓存已失效（可能是本地引擎刚重启或切换了多个工程），请重新读取 PCB。",
            [
                "点击顶部「读取当前 PCB」重新同步当前设计",
                "若使用本地文件，请重新点击「导入本地文件」",
            ],
            True,
        ),
        "DISCONNECTED_SINKS": (
            "电源网络未完全连通",
            "所选电源网络的供电端与负载端之间没有连通的走线、铜皮或过孔，无法形成电流回路。",
            [
                "在嘉立创 EDA 中检查该电源网络是否还有未布通的飞线",
                "确认多层板上下层电源铜皮之间已打过孔连接",
                "或切换到其他已布通的电源网络再进行检查",
            ],
            True,
        ),
        "NO_COPPER": (
            "该网络缺少有效铜皮或走线",
            "选中的电源网络上未检测到有效铜皮/走线，或焊盘未与铜皮重合。",
            [
                "在嘉立创 EDA 中执行一次「重建铺铜」后再点击「读取当前 PCB」",
                "确认该电源网络已完成走线或覆铜",
            ],
            True,
        ),
        "NO_ANALYZABLE_RAIL": (
            "未找到可形成回路的电源网络",
            "压降检查需要同一电源网络上至少有 2 个不同器件的焊盘（供电端和负载端）以及相连铜皮。",
            [
                "在下拉列表中选择连接了 2 个及以上器件的电源网络",
                "确认原理图网络已正确更新到 PCB",
            ],
            True,
        ),
        "INVALID_FILE": (
            "工程文件格式无法读取",
            "上传的文件不是有效的嘉立创 EDA 专业版工程文件"
            "（支持 .epro2 / .epcb2 / .epru），或文件内容为空。",
            [
                "推荐直接点击「读取当前 PCB」自动导出，无需手动找文件",
                "若手动导入，请从嘉立创 EDA 专业版导出 .epro2 或 .epcb2 文件",
            ],
            True,
        ),
        "PAYLOAD_TOO_LARGE": (
            "工程文件体积超出限制",
            "当前上传的工程文件超过了本地引擎 100 MB 的单次传输上限。",
            [
                "请尝试只导出当前 PCB 文件（.epcb2）而非包含多份附件的完整工程",
            ],
            False,
        ),
        "INVALID_GND_SCAN_PARAM": (
            "地回流扫描参数无效",
            "请核对地回流的扫频范围、网格步长或端口设置。",
            [
                "终止频率必须大于起始频率，最高为 1 GHz。",
                "自定义网格须在 0.1–5 mm 范围内。",
            ],
            True,
        ),
        "INVALID_PARAM": (
            "检查参数填写有误",
            "输入的电压、电流、检查精度或指定器件编号不符合要求，请核对后重试。",
            [
                "电压和电流需为大于 0 的正常数字",
                "检查精度（网格步长）范围为 0.05 ~ 5.0 mm，推荐使用 0.5 mm",
            ],
            True,
        ),
        "NOT_FOUND": (
            "本地引擎接口不匹配",
            "当前插件请求的接口在本地引擎中不存在，可能是引擎版本过旧。",
            [
                "请更新并重启本地 EprjPhys 服务（eprjphys daemon run）",
            ],
            False,
        ),
        "SOLVER_ERROR": (
            "本地分析计算异常",
            "本地引擎在求解该网络时遇到未预期的计算异常。",
            [
                "可先将检查精度切换为「快速 (1.0 mm)」或取消「同时评估温升」后重试",
                "若仍失败，可展开下方技术详情并核对该网络在 PCB 中的铺铜和焊盘连接",
            ],
            True,
        ),
    }

    def_title, def_msg, def_hints, def_rec = defaults.get(code, defaults["SOLVER_ERROR"])
    final_title = sanitize_error_text(title or def_title, max_chars=80)
    final_msg = sanitize_error_text(msg or def_msg, max_chars=280)
    final_hints = [sanitize_error_text(h, max_chars=200) for h in (out_hints or def_hints)][:6]
    final_rec = def_rec if rec is None else rec

    return {
        "ok": False,
        "error": final_msg,
        "error_type": etype,
        "error_code": code,
        "user_title": final_title,
        "user_message": final_msg,
        "hints": final_hints,
        "technical_detail": sanitize_error_text(raw_msg, max_chars=800),
        "recoverable": final_rec,
    }


@dataclass(slots=True)
class HotspotSummary:
    board_name: str
    max_ir_drop_mv: float
    steady_temp_c: float | None = None
    island_cell_count: int = 0
    return_path_crossings: int = 0
    top_findings: list[str] = field(default_factory=list)
    modeling_scope_note: str = (
        "仅用于板级直流压降、稳态温升趋势与参考平面跨分割快速预检，不替代商业 3D 全波电磁签核仿真。"
    )
    nominal_voltage_v: float | None = None
    overall_summary: str = ""
    device_junctions: list[dict[str, Any]] = field(default_factory=list)

    def to_compact_dict(
        self,
        max_findings: int = 10,
        *,
        include_note: bool = False,
    ) -> dict[str, Any]:
        """Return a canonical, quantized compact dict omitting null/zero/boilerplate defaults."""
        payload: dict[str, Any] = {
            "board_name": self.board_name,
            "max_ir_drop_mv": quantize_float(self.max_ir_drop_mv, PREC_MV) or 0.0,
        }
        if self.steady_temp_c is not None:
            temp_q = quantize_float(self.steady_temp_c, PREC_TEMP_C)
            if temp_q is not None:
                payload["steady_temp_c"] = temp_q
        if self.nominal_voltage_v is not None:
            v_q = quantize_float(self.nominal_voltage_v, PREC_V)
            if v_q is not None:
                payload["nominal_voltage_v"] = v_q
        if self.island_cell_count:
            payload["island_cell_count"] = int(self.island_cell_count)
        if self.return_path_crossings:
            payload["return_path_crossings"] = int(self.return_path_crossings)
        if self.overall_summary:
            payload["overall_summary"] = self.overall_summary
        if self.device_junctions:
            payload["device_junctions"] = list(self.device_junctions)
        kept, omitted = truncate_top_n(self.top_findings, max_findings)
        if kept:
            payload["top_findings"] = kept
        if omitted:
            payload["top_findings_omitted"] = omitted
        if include_note and self.modeling_scope_note:
            payload["modeling_scope_note"] = self.modeling_scope_note
        return payload


def build_executive_summary(
    *,
    board_name: str,
    hotspot_count: int = 0,
    overloaded_via_count: int = 0,
    warning_via_count: int = 0,
    return_path_count: int = 0,
    si_fail_count: int = 0,
    si_total_count: int = 0,
    diff_fail_count: int = 0,
    diff_total_count: int = 0,
    over_temp_junction_count: int = 0,
    junction_total_count: int = 0,
    parse_warning_count: int = 0,
    max_ir_drop_mv: float | None = None,
    peak_temp_c: float | None = None,
    **_extra: Any,
) -> dict[str, Any]:
    """Build a 3-tier executive summary model (tolerates unknown forward fields)."""
    critical_count = (
        int(overloaded_via_count)
        + int(si_fail_count)
        + int(diff_fail_count)
        + int(over_temp_junction_count)
    )
    attention_count = (
        int(warning_via_count) + int(return_path_count) + int(parse_warning_count)
    )
    if critical_count > 0:
        verdict = "error"
        verdict_label = "需立即处理"
    elif attention_count > 0 or hotspot_count > 0:
        verdict = "warn"
        verdict_label = "建议复核"
    else:
        verdict = "ok"
        verdict_label = "筛查通过"

    highlights: list[str] = []
    if max_ir_drop_mv is not None:
        highlights.append(f"峰值压降 {max_ir_drop_mv:.2f} mV")
    if peak_temp_c is not None:
        highlights.append(f"峰值温度 {peak_temp_c:.1f} °C")
    if overloaded_via_count > 0:
        highlights.append(f"{overloaded_via_count} 个高负载过孔")
    if over_temp_junction_count > 0:
        highlights.append(f"{over_temp_junction_count} 个超温器件")
    if return_path_count > 0:
        highlights.append(f"{return_path_count} 处回流跨分割")
    if si_fail_count > 0 or diff_fail_count > 0:
        highlights.append(f"{si_fail_count + diff_fail_count} 项阻抗/等长超差")

    return {
        "board_name": board_name,
        "verdict": verdict,
        "verdict_label": verdict_label,
        "critical_count": critical_count,
        "attention_count": attention_count,
        "highlights": highlights,
        "counts": {
            "hotspots": int(hotspot_count),
            "overloaded_vias": int(overloaded_via_count),
            "warning_vias": int(warning_via_count),
            "return_path_splits": int(return_path_count),
            "si_failed": int(si_fail_count),
            "si_total": int(si_total_count),
            "diff_failed": int(diff_fail_count),
            "diff_total": int(diff_total_count),
            "over_temp_junctions": int(over_temp_junction_count),
            "junctions_total": int(junction_total_count),
            "parse_warnings": int(parse_warning_count),
        },
    }


def render_offline_html_summary(summary: HotspotSummary, out_path: Path) -> Path:
    """Write a self-contained offline HTML report with clear executive hierarchy."""
    drop_sev = "ok"
    drop_extra = ""
    if summary.nominal_voltage_v and summary.nominal_voltage_v > 0:
        drop_sev, pct = grade_ir_drop(summary.max_ir_drop_mv, summary.nominal_voltage_v)
        drop_extra = f"（占 {summary.nominal_voltage_v:.2f}V 的 {pct:.2f}%）"
    temp_sev = grade_temperature(summary.steady_temp_c)
    rp_sev = "warn" if summary.return_path_crossings > 0 else "ok"
    junc_over = sum(
        1
        for dj in summary.device_junctions
        if isinstance(dj, Mapping) and bool(dj.get("over_temp"))
    )
    junc_sev = "error" if junc_over > 0 else "ok"
    overall_sev = max_severity(drop_sev, temp_sev, rp_sev, junc_sev)
    verdict_map = {
        "error": ("高风险 · 建议整改", "bad"),
        "warn": ("需关注 · 建议复核", "warn"),
        "ok": ("预检通过", "good"),
    }
    verdict_text, verdict_cls = verdict_map[overall_sev]

    items = "".join(
        f'<li><span class="finding-idx">#{idx}</span><span>{html.escape(f)}</span></li>'
        for idx, f in enumerate(summary.top_findings, start=1)
    ) or '<li class="empty">未发现明显压降、过孔载流或地平面跨分割风险。</li>'

    temp_str = f"{summary.steady_temp_c:.2f} °C" if summary.steady_temp_c is not None else "未启用"
    overview_html = (
        f'<div class="overview sev-{verdict_cls}">{html.escape(summary.overall_summary)}</div>'
        if summary.overall_summary
        else ""
    )

    junction_section = ""
    if summary.device_junctions:
        j_rows = []
        for dj in summary.device_junctions:
            if not isinstance(dj, Mapping):
                continue
            ref = html.escape(str(dj.get("refdes") or "-"))
            lyr = html.escape(layer_display_name(str(dj.get("layer") or "")))
            pwr = dj.get("power_w")
            pwr_s = f"{float(pwr):.2f} W" if isinstance(pwr, (int, float)) else "—"
            tj = dj.get("junction_temp_c")
            tj_s = f"{float(tj):.1f} °C" if isinstance(tj, (int, float)) else "—"
            over = bool(dj.get("over_temp"))
            badge = (
                '<span class="pill bad">超温</span>'
                if over
                else '<span class="pill good">正常</span>'
            )
            j_rows.append(
                f"<tr><td><code>{ref}</code></td><td>{lyr}</td>"
                f"<td>{pwr_s}</td><td><strong>{tj_s}</strong></td><td>{badge}</td></tr>"
            )
        if j_rows:
            junction_section = (
                '<section class="panel">'
                "<h2>芯片结温明细 (2R 热阻模型)</h2>"
                '<div class="table-wrap"><table>'
                "<thead><tr><th>位号</th><th>铜层</th><th>功耗</th>"
                "<th>结温 Tj</th><th>状态</th></tr></thead>"
                f'<tbody>{"".join(j_rows)}</tbody></table></div></section>'
            )

    drop_card_cls = "bad" if drop_sev == "error" else ("warn" if drop_sev == "warn" else "good")
    temp_card_cls = "bad" if temp_sev == "error" else ("warn" if temp_sev == "warn" else "muted")
    rp_card_cls = "warn" if summary.return_path_crossings > 0 else "good"

    doc = f"""<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>EprjPhys PCB 预检摘要 - {html.escape(summary.board_name)}</title>
  <style>
    :root {{
      --bg: #f8fafc;
      --surface: #ffffff;
      --border: #e2e8f0;
      --text: #0f172a;
      --muted: #475569;
      --accent: #0284c7;
      --good: #15803d;
      --good-bg: #dcfce7;
      --warn: #b45309;
      --warn-bg: #fef3c7;
      --bad: #b91c1c;
      --bad-bg: #fee2e2;
    }}
    @media (prefers-color-scheme: dark) {{
      :root {{
        --bg: #0f172a;
        --surface: #1e293b;
        --border: #334155;
        --text: #f1f5f9;
        --muted: #94a3b8;
        --accent: #38bdf8;
        --good: #4ade80;
        --good-bg: rgba(34, 197, 94, 0.16);
        --warn: #fbbf24;
        --warn-bg: rgba(245, 158, 11, 0.18);
        --bad: #f87171;
        --bad-bg: rgba(239, 68, 68, 0.18);
      }}
    }}
    * {{ box-sizing: border-box; }}
    body {{
      font-family: system-ui, -apple-system, "PingFang SC", "Microsoft YaHei", sans-serif;
      max-width: 1040px;
      margin: 0 auto;
      padding: 24px 20px 40px;
      background: var(--bg);
      color: var(--text);
      line-height: 1.5;
      font-variant-numeric: tabular-nums;
    }}
    header {{
      display: flex;
      flex-wrap: wrap;
      justify-content: space-between;
      align-items: center;
      gap: 12px;
      border-bottom: 1px solid var(--border);
      padding-bottom: 14px;
      margin-bottom: 18px;
    }}
    h1 {{ margin: 0; font-size: 1.35rem; }}
    h2 {{ margin: 0 0 12px; font-size: 1.05rem; }}
    .pill {{
      display: inline-block;
      padding: 3px 10px;
      border-radius: 999px;
      font-size: 0.8rem;
      font-weight: 600;
    }}
    .pill.good {{ background: var(--good-bg); color: var(--good); }}
    .pill.warn {{ background: var(--warn-bg); color: var(--warn); }}
    .pill.bad {{ background: var(--bad-bg); color: var(--bad); }}
    .panel {{
      background: var(--surface);
      border: 1px solid var(--border);
      border-radius: 10px;
      padding: 16px;
      margin-bottom: 16px;
    }}
    .grid {{
      display: grid;
      grid-template-columns: repeat(auto-fit, minmax(200px, 1fr));
      gap: 12px;
      margin-bottom: 16px;
    }}
    .card {{
      background: var(--surface);
      border: 1px solid var(--border);
      border-top: 3px solid var(--border);
      border-radius: 10px;
      padding: 14px 16px;
    }}
    .card.good {{ border-top-color: var(--good); }}
    .card.warn {{ border-top-color: var(--warn); }}
    .card.bad {{ border-top-color: var(--bad); }}
    .label {{ font-size: 0.82rem; color: var(--muted); }}
    .val {{ font-size: 1.45rem; font-weight: 700; margin-top: 4px; }}
    .sub {{ font-size: 0.82rem; color: var(--muted); margin-top: 4px; }}
    .overview {{
      padding: 12px 14px;
      background: var(--surface);
      border: 1px solid var(--border);
      border-left: 4px solid var(--accent);
      border-radius: 8px;
      margin-bottom: 16px;
    }}
    .overview.sev-bad {{ border-left-color: var(--bad); }}
    .overview.sev-warn {{ border-left-color: var(--warn); }}
    .overview.sev-good {{ border-left-color: var(--good); }}
    ul.findings {{ list-style: none; padding: 0; margin: 0; display: grid; gap: 8px; }}
    ul.findings li {{
      display: flex;
      gap: 10px;
      align-items: baseline;
      padding: 8px 10px;
      border: 1px solid var(--border);
      border-radius: 6px;
    }}
    ul.findings li.empty {{ color: var(--muted); }}
    .finding-idx {{
      font-size: 0.78rem;
      font-weight: 700;
      color: var(--accent);
      min-width: 24px;
    }}
    .table-wrap {{ overflow-x: auto; }}
    table {{ width: 100%; border-collapse: collapse; font-size: 0.88rem; }}
    th, td {{ padding: 8px 10px; border-bottom: 1px solid var(--border); text-align: left; }}
    th {{ color: var(--muted); font-weight: 600; }}
    code {{ font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; }}
    .note {{
      margin-top: 16px;
      padding: 10px 14px;
      border-left: 3px solid var(--warn);
      background: var(--warn-bg);
      border-radius: 6px;
      font-size: 0.85rem;
      color: var(--text);
    }}
    @media print {{
      body {{ background: #fff; color: #000; padding: 0; }}
      .panel, .card {{ break-inside: avoid; }}
    }}
  </style>
</head>
<body>
  <header>
    <h1>EprjPhys 板级预检摘要：{html.escape(summary.board_name)}</h1>
    <span class="pill {verdict_cls}">{verdict_text}</span>
  </header>
  {overview_html}
  <div class="grid">
    <div class="card {drop_card_cls}">
      <div class="label">最大压降 (IR-Drop)</div>
      <div class="val">{summary.max_ir_drop_mv:.2f} mV</div>
      <div class="sub">{html.escape(drop_extra)}</div>
    </div>
    <div class="card {temp_card_cls}">
      <div class="label">稳态峰值温度</div>
      <div class="val">{temp_str}</div>
    </div>
    <div class="card">
      <div class="label">孤立铜皮网格数</div>
      <div class="val">{summary.island_cell_count}</div>
    </div>
    <div class="card {rp_card_cls}">
      <div class="label">高速线跨分割数</div>
      <div class="val">{summary.return_path_crossings}</div>
    </div>
  </div>
  <section class="panel">
    <h2>重点问题与改板建议</h2>
    <ul class="findings">{items}</ul>
  </section>
  {junction_section}
  <p class="note">{html.escape(summary.modeling_scope_note)}</p>
</body>
</html>
"""
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(doc, encoding="utf-8", newline="\n")
    return out_path
