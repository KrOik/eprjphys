"""Interactive what-if field study previews (DC via, return-path, joint)."""

from __future__ import annotations

import contextlib
import hashlib
import json
import re
import time
from collections.abc import Mapping, Sequence
from dataclasses import asdict, replace
from pathlib import Path
from typing import Any

import numpy as np

from eprjphys.core.ir import BoardGeometry
from eprjphys.core.performance_mode import current_performance_budget
from eprjphys.core.stackup_presets import apply_stackup_preset
from eprjphys.core.units import MIL_TO_MM
from eprjphys.patching.models import PatchKind, widening_disabled
from eprjphys.pipeline import BoardAnalysisBundle
from eprjphys.report.summary import layer_display_name
from eprjphys.solvers.copper_preview import CopperCellEdit
from eprjphys.solvers.dc_ir_25d import CachedDCIRModel, ViaSpec
from eprjphys.solvers.field_operator import RebuildRequiredError
from eprjphys.solvers.field_whatif import DcViaStudy, ReturnStudy
from eprjphys.solvers.gnd_return import parse_gnd_scan_config

from .bridge_cache import CachedBoardEntry
from .bridge_common import (
    MAX_AMBIENT_TEMP_C,
    MAX_DX_MM,
    MIN_AMBIENT_TEMP_C,
    MIN_DX_MM,
    BridgeValidationError,
    _dc_port_radius,
    _parse_finite_float,
)
from .bridge_findings import _is_widen_patch_dict, _parse_candidate_patch_dict
from .bridge_inspect import _resolve_cached_rail_inputs


def _parse_study_via_specs(
    raw_vias: Any,
    *,
    board: BoardGeometry,
    default_net: str,
) -> list[ViaSpec]:
    if raw_vias is None:
        return []
    if not isinstance(raw_vias, list):
        raise BridgeValidationError("Parameter 'candidate_vias' must be a list.")
    copper_layers = [ly.name for ly in board.copper_layers()]
    default_start = copper_layers[0] if copper_layers else "TopLayer"
    default_end = copper_layers[-1] if len(copper_layers) >= 2 else default_start
    specs: list[ViaSpec] = []
    for idx, item in enumerate(raw_vias):
        if not isinstance(item, Mapping):
            raise BridgeValidationError(f"candidate_vias[{idx}] must be an object.")
        if item.get("x_mm") is not None:
            x_mm = _parse_finite_float(item.get("x_mm"), f"candidate_vias[{idx}].x_mm")
        elif item.get("x_mil") is not None:
            x_mm = _parse_finite_float(item.get("x_mil"), f"candidate_vias[{idx}].x_mil") * MIL_TO_MM
        else:
            raise BridgeValidationError(f"candidate_vias[{idx}] missing x_mm/x_mil.")
        if item.get("y_mm") is not None:
            y_mm = _parse_finite_float(item.get("y_mm"), f"candidate_vias[{idx}].y_mm")
        elif item.get("y_mil") is not None:
            y_mm = _parse_finite_float(item.get("y_mil"), f"candidate_vias[{idx}].y_mil") * MIL_TO_MM
        else:
            raise BridgeValidationError(f"candidate_vias[{idx}] missing y_mm/y_mil.")
        if item.get("drill_mm") is not None:
            drill_mm = _parse_finite_float(
                item.get("drill_mm"),
                f"candidate_vias[{idx}].drill_mm",
                min_val=0.05,
                max_val=10.0,
            )
        elif item.get("hole_mil") is not None:
            drill_mm = (
                _parse_finite_float(
                    item.get("hole_mil"),
                    f"candidate_vias[{idx}].hole_mil",
                    min_val=2.0,
                    max_val=400.0,
                )
                * MIL_TO_MM
            )
        else:
            drill_mm = 0.3
        if item.get("pad_mm") is not None:
            pad_mm = _parse_finite_float(
                item.get("pad_mm"), f"candidate_vias[{idx}].pad_mm", min_val=0.0, max_val=20.0
            )
        elif item.get("diameter_mil") is not None:
            pad_mm = (
                _parse_finite_float(
                    item.get("diameter_mil"),
                    f"candidate_vias[{idx}].diameter_mil",
                    min_val=0.0,
                    max_val=800.0,
                )
                * MIL_TO_MM
            )
        else:
            pad_mm = max(drill_mm * 2.0, 0.6)
        start_layer = str(item.get("start_layer") or default_start).strip() or default_start
        end_layer = str(item.get("end_layer") or default_end).strip() or default_end
        net = str(item.get("net") or default_net).strip() or default_net
        via_id = str(item.get("via_id") or item.get("patch_id") or f"cand_{idx + 1}").strip()
        specs.append(
            ViaSpec(
                x_mm=x_mm,
                y_mm=y_mm,
                drill_mm=drill_mm,
                start_layer=start_layer,
                end_layer=end_layer,
                pad_mm=pad_mm,
                via_id=via_id,
                net=net,
            )
        )
    return specs


def _study_copper_edits(board, data, net, patches=()):
    """Bind width edits to the immutable baseline. Edits never enter the study cache key."""
    from eprjphys.patching.virtual_apply import (
        ENDPOINT_MATCH_TOL_MM as _ENDPOINT_MATCH_TOL_MM,
    )
    from eprjphys.patching.virtual_apply import (
        endpoint_mismatch as _endpoint_mismatch,
    )
    from eprjphys.patching.virtual_apply import (
        find_trace_index as _find_trace_index,
    )
    from eprjphys.patching.virtual_apply import (
        point_segment_distance as _point_segment_distance,
    )

    raw = data.get("copper_cells", [])
    if not isinstance(raw, list) or not all(isinstance(p, Mapping) for p in raw):
        raise BridgeValidationError("copper_cells must be a list of cell objects.")
    cells = []
    for item in raw:
        if item.get("net", net) != net or not item.get("layer"):
            raise BridgeValidationError("Copper edits require a layer on the study net.")
        cells.append(
            CopperCellEdit(
                str(item["layer"]),
                _parse_finite_float(item.get("x_mm"), "copper_cells.x_mm"),
                _parse_finite_float(item.get("y_mm"), "copper_cells.y_mm"),
                _parse_finite_float(
                    item.get("scale", 1), "copper_cells.scale", min_val=0, exclusive_min=True
                ),
            )
        )
    edits = data.get("candidate_patches", [])
    if not isinstance(edits, list):
        raise BridgeValidationError("candidate_patches must be a list.")
    widths = {}
    for i, item in enumerate([*patches, *edits]):
        if not isinstance(item, Mapping) or not _is_widen_patch_dict(item):
            raise BridgeValidationError("Use candidate_vias for barrel edits.")
        raw_kind = str(item.get("kind") or "widen_trace").strip().lower()
        if widening_disabled(raw_kind):
            continue
        if raw_kind in {PatchKind.ADD_COPPER_STRAP.value, PatchKind.SHOVE_TRACE.value}:
            _parse_candidate_patch_dict(item, default_net=net, default_layer="", index=i)
            raise RebuildRequiredError("Cannot bind widening to an existing study trace.")
        nested = item.get("params")
        segments = item.get(
            "segments_mm", nested.get("segments_mm") if isinstance(nested, Mapping) else None
        )
        targets = []
        if segments:
            if not isinstance(segments, list) or not all(
                isinstance(pair, (list, tuple)) and len(pair) == 2 for pair in segments
            ):
                raise BridgeValidationError("Expected start/end pairs in segments_mm.")
            targets = [dict(item, start_mm=a, end_mm=b) for a, b in segments]
        for target in targets or [item]:
            patch = _parse_candidate_patch_dict(target, default_net=net, default_layer="", index=i)
            params = patch.params
            idx = _find_trace_index(board.traces, patch.net, patch.layer, params)
            if idx is None or patch.net != net:
                raise RebuildRequiredError("Cannot bind widening to an existing study trace.")
            trace = board.traces[idx]
            if "start_mm" in params and "end_mm" in params:
                distance = _endpoint_mismatch(trace, params["start_mm"], params["end_mm"])
            else:
                probe = (params["x_mm"], params["y_mm"])
                distance = (
                    _point_segment_distance(probe, trace.start_mm, trace.end_mm)
                    - trace.width_mm / 2
                )
            if distance > _ENDPOINT_MATCH_TOL_MM:
                raise RebuildRequiredError("Widening coordinates do not match a study trace.")
            width = patch.params["target_width_mm"]
            if width < trace.width_mm:
                raise BridgeValidationError("A widened trace cannot be narrower than the baseline.")
            widths[trace] = width
    return cells, widths


def _translate_dc_preview_rebuild_zh(
    raw_error: str,
    patches: Sequence[Mapping[str, Any]] = (),
) -> str:
    low = (raw_error or "").lower()
    kinds = {
        str(p.get("kind") or "").strip().lower()
        for p in patches
        if isinstance(p, Mapping)
    }
    if "add_copper_strap" in kinds and "cannot bind widening" in low:
        return (
            "细颈并联补铜会新增跨网格铜皮连接，超出固定晶格增量预览范围，"
            "请使用「先试算」执行完整网格重算。"
        )
    if "shove_trace" in kinds and "cannot bind widening" in low:
        return (
            "推挤避让或泪滴补铜改变了走线中心线与铺铜轮廓，超出固定晶格增量预览范围，"
            "请使用「先试算」执行完整网格重算。"
        )
    if "cannot bind widening" in low or "do not match a study trace" in low:
        return "当前铜皮或走线改动无法绑定到固定晶格原走线段，请使用「先试算」执行完整网格重算。"
    if "outside the existing mesh" in low:
        return "新增过孔连接了原网格外的铜皮或焊盘区域，请使用「先试算」执行完整网格重算。"
    if "active island set" in low:
        return (
            "新增过孔桥接了原先独立的铜皮孤岛，拓扑连通域已改变，"
            "请使用「先试算」执行完整网格重算。"
        )
    if "complete dc load case" in low:
        return (
            "固定晶格压降预览要求全部负载焊盘均与供电端连通，"
            "请先检查孤立焊盘或使用「先试算」评估已连通主铜区。"
        )
    if "circular contact projections" in low:
        return (
            "启用圆形端口接触校准时修改铜皮几何需重建接触投影，"
            "请使用「先试算」执行完整网格重算。"
        )
    return raw_error or "当前修改超出固定晶格增量预览范围，请使用「先试算」执行完整重算。"


def _format_pin_with_layer_zh(board: BoardGeometry, net: str, pin_name: str) -> str:
    for pad in board.pads_on_net(net):
        cand = f"{pad.refdes}.{pad.pin}" if pad.pin else pad.refdes
        if cand == pin_name:
            l_zh = layer_display_name(pad.layer)
            return f"{l_zh} {pin_name}" if l_zh else pin_name
    return pin_name


def _raise_explained_dc_preview_disconnect(
    exc: ValueError,
    *,
    board: BoardGeometry,
    target_net: str,
    srcs: list[str],
    snks: list[str],
    voltage_v: float,
    current_a: float,
    sink_currents: Mapping[str, float] | None,
    sink_weights: Mapping[str, float] | None,
    dx_mm: float,
    grid_limit: int,
    grid: Any,
) -> None:
    disconnected_pins: list[str] = []
    connected_pins: list[str] = []
    with contextlib.suppress(Exception):
        probe = CachedDCIRModel.from_board(
            board,
            net=target_net,
            source_refs=srcs,
            sink_refs=snks,
            v_source=voltage_v,
            total_current_a=current_a,
            sink_currents=sink_currents,
            sink_weights=sink_weights,
            dx_mm=dx_mm,
            max_grid_cells=grid_limit,
            discretization=grid,
            ignore_disconnected_sinks=True,
        )
        disconnected_pins = list(probe.skipped_sinks)
        connected_pins = [term.name for term, _, _ in probe.active_sink_entries]

    if not disconnected_pins:
        m = re.search(r"Sink terminal '([^']+)' on layer '([^']+)'", str(exc))
        if m:
            pin_tok, layer_tok = m.group(1), m.group(2)
            l_zh = layer_display_name(layer_tok)
            disc_zh = f"{l_zh} {pin_tok}" if l_zh else pin_tok
            disconnected_pins = [pin_tok]
        else:
            disc_zh = "部分负载焊盘"
    else:
        shown = [_format_pin_with_layer_zh(board, target_net, p) for p in disconnected_pins[:4]]
        more = f" 等 {len(disconnected_pins)} 个焊盘" if len(disconnected_pins) > 4 else ""
        disc_zh = "、".join(shown) + more

    src_txt = "、".join(srcs[:4]) if srcs else "供电端"
    if connected_pins:
        pin_short = "、".join(disconnected_pins[:4]) + (
            f" 等 {len(disconnected_pins)} 处" if len(disconnected_pins) > 4 else ""
        )
        total_pins = len(connected_pins) + len(disconnected_pins)
        msg = (
            f"电源网络 {target_net} 存在未连通的孤立负载焊盘"
            f"（{disc_zh} 与所有电压源 {src_txt} 不连通）。"
            f"范围差异说明：「预览压降」采用全负载引脚严格连通模型"
            f"（检查全部 {total_pins} 个负载焊盘），检测到开路孤岛时终止增量预览；"
            f"而「先试算」仅在已连通主铜区（其余 {len(connected_pins)} 个已导通负载焊盘）"
            f"上重算并自动跳过 {pin_short}。"
        )
        raise BridgeValidationError(
            msg,
            error_code="DISCONNECTED_SINKS",
            user_title="电源网络存在孤立未连通焊盘（预览压降未通过）",
            user_message=msg,
            hints=[
                (
                    f"请在嘉立创 EDA 中检查 {disc_zh} 是否存在未布通飞线、"
                    "孤立铜皮或缺失换层过孔（系统不会掩盖真实开路孤岛）。"
                ),
                (
                    "若该引脚暂未布线、仅需评估当前已连通主铜区的局部补铜或加宽收益，"
                    "请参考「先试算」（已连通主铜区模型）结果。"
                ),
            ],
            recoverable=True,
        ) from exc

    msg_all = (
        f"电源网络 {target_net} 未完全连通"
        f"（{disc_zh} 等全部负载焊盘与供电端 {src_txt} 均无导电通路），"
        "无法形成直流电流回路。"
    )
    raise BridgeValidationError(
        msg_all,
        error_code="DISCONNECTED_SINKS",
        user_title="电源网络未完全连通",
        user_message=msg_all,
        hints=[
            "在嘉立创 EDA 中检查该电源网络是否还有未布通的飞线或未重铺的铜皮。",
            "确认多层板上下层电源铜皮之间已打过孔连接后，点击「同步并检查」重试。",
        ],
        recoverable=True,
    ) from exc


def _build_what_if_model_scope(
    before_bundle: BoardAnalysisBundle,
    after_bundle: BoardAnalysisBundle,
) -> dict[str, Any]:
    before_skipped = sorted(before_bundle.ir_result.skipped_sinks)
    after_skipped = sorted(after_bundle.ir_result.skipped_sinks)
    connected_pins = sorted(before_bundle.ir_result.sink_voltages_v.keys())
    before_skipped_zh = [
        _format_pin_with_layer_zh(before_bundle.board, before_bundle.target_net, p)
        for p in before_skipped
    ]
    if before_skipped:
        skipped_txt = "、".join(before_skipped_zh[:4]) + (
            f" 等 {len(before_skipped_zh)} 个焊盘" if len(before_skipped_zh) > 4 else ""
        )
        note_zh = (
            f"求解范围：已连通主铜区全量重算（已自动跳过未连通孤立焊盘 {skipped_txt}，"
            f"按其余 {len(connected_pins)} 个已导通负载焊盘分摊总电流）。"
        )
    else:
        note_zh = (
            f"求解范围：全网已连通铜区全量重算（全部 {len(connected_pins)} 个负载焊盘均已导通）。"
        )
    return {
        "mode": "connected_main_island_rebuild",
        "label_zh": "已连通主铜区全量重算",
        "ignores_disconnected_sinks": True,
        "skipped_sinks": before_skipped,
        "skipped_sinks_display_zh": before_skipped_zh,
        "after_skipped_sinks": after_skipped,
        "connected_sink_count": len(connected_pins),
        "active_source_refs": list(before_bundle.source_refs),
        "active_sink_refs": list(before_bundle.sink_refs),
        "scope_note_zh": note_zh,
    }


def _study_board(entry: CachedBoardEntry, intent: Any | None = None) -> BoardGeometry:
    eff_intent = entry.intent if intent is None else intent
    preset = eff_intent.stackup_preset if eff_intent else None
    if preset and entry.board.stackup_preset != preset:
        return apply_stackup_preset(entry.board, preset)
    return entry.board


def _preview_joint(entry: CachedBoardEntry, data: dict[str, Any]) -> dict[str, Any]:
    from eprjphys.adapters.jlc_schematic import enrich_component_fields
    from eprjphys.orchestration.trial_inputs import attach_inputs, field_evidence, joint_inputs
    from eprjphys.patching.joint_synthesis import plan_joint_synthesis

    legacy = (
        "candidate_vias",
        "patch_ids",
        "candidate_patches",
        "copper_cells",
        "capacitance_nf",
        "capacitance_f",
        "esr_mohm",
        "esl_nh",
        "apply",
    )
    if any(k in data for k in legacy):
        raise BridgeValidationError("Use joint_synthesis.candidates only; previews are read-only.")
    terminals = _resolve_cached_rail_inputs(entry, data)
    if not isinstance(data["joint_synthesis"], dict):
        raise BridgeValidationError("joint_synthesis must be an object.")
    intent = entry.intent
    try:
        data, origins, terminals = joint_inputs(
            data, intent, terminals, intent_source=entry.intent_source
        )
    except (TypeError, ValueError) as exc:
        raise BridgeValidationError(str(exc)) from exc
    cfg = dict(data["joint_synthesis"])
    cfg.setdefault("dx_mm", data.get("dx_mm", 0.5))
    cfg.setdefault("temp_c", data.get("ambient_temp_c", 25.0))
    cfg.setdefault("gnd_net", data.get("gnd_net", "GND"))
    ac = {
        key: data[key] for key in (
            "frequency_hz", "frequencies_hz", "f_min_hz", "f_max_hz", "n_points",
            "reference_point", "aggressors", "victims", "include_inductance",
            "include_skin_effect", "include_plane_capacitance", "include_decaps",
            "include_trace_mutual", "sweep_solver", "max_ac_cells",
        ) if key in data
    }
    if ac:
        if not isinstance(cfg.get("ac", {}), dict):
            raise BridgeValidationError("joint_synthesis.ac must be an object.")
        cfg["ac"] = {**ac, **cfg.get("ac", {})}
    common = dict(board_token=entry.board_token, study_cache_hit=False, mode="joint_synthesis")
    try:
        # CLI/MCP load_board joins schematic BOM fields. Match that here without
        # mutating the legacy cached board, its study operators or its identity.
        board = _study_board(entry, intent=intent)
        if (board.components and Path(entry.filename).suffix.lower() in {".epro2", ".zip"}
                and (raw := entry.raw_bytes)):
            board = replace(board)
            enrich_component_fields(board, raw)
        plan = plan_joint_synthesis(board, terminals, cfg, intent=intent)
    except RebuildRequiredError as exc:
        return dict(ok=False, rebuild_required=True, error_code="REBUILD_REQUIRED",
                    error=str(exc), **common,
                    **field_evidence(origins, cfg["dx_mm"], {}, rebuild=True))
    except (TypeError, KeyError, ValueError, OverflowError) as exc:
        raise BridgeValidationError(f"Invalid joint study: {exc}") from exc
    result = {**plan.report, **common, "rebuild_required": False}
    attach_inputs(result, origins)
    return result


def _preview_dc_via(entry: CachedBoardEntry, data: dict[str, Any]) -> dict[str, Any]:
    from eprjphys.orchestration.trial_inputs import dc_inputs, field_evidence

    if "copper_pulse" in data:
        supported = {"copper_pulse", "board_token", "net", "voltage_v", "current_a", "dx_mm",
                     "source_refs", "sink_refs", "sink_currents", "sink_weights",
                     "performance_mode",
                     "resource_budget_ratio", "target_client_id", "target_document_uuid"}
        unknown = set(data) - supported
        if unknown:
            raise BridgeValidationError(
                "脉冲试算不支持这些顶层参数：" + ", ".join(sorted(unknown))
            )
    if "grid_review" in data and any(k in data for k in (
        "joint_synthesis", "candidate_vias", "candidate_patches", "copper_cells", "patch_ids",
        "reference", "bounds_mm", "grid_origin_mm", "contact_calibration", "stackup_preset",
        "coupled", "reference_voltage_v", "gnd_net", "load_weights", "auto_coarsen",
    )):
        raise BridgeValidationError("网格复核仅适用于原板固定工况，请移除编辑或参考覆盖")
    if "joint_synthesis" in data:
        return _preview_joint(entry, data)
    t0 = time.perf_counter()
    terminals = _resolve_cached_rail_inputs(entry, data)
    intent = entry.intent
    try:
        options, origins, terminals = dc_inputs(
            data, intent, terminals, intent_source=entry.intent_source
        )
    except (TypeError, ValueError) as exc:
        raise BridgeValidationError(str(exc)) from exc
    target_net, srcs, snks, voltage_v, current_a = terminals
    for unused in ("models", "gnd_net"):
        origins.pop(unused, None)
    board = _study_board(entry, intent=intent)
    dx_mm = _parse_finite_float(
        data.get("dx_mm", 0.5), "dx_mm", min_val=MIN_DX_MM, max_val=MAX_DX_MM
    )
    ambient_temp_c = _parse_finite_float(
        data.get("ambient_temp_c", options.get("temp_c", 25.0)),
        "ambient_temp_c",
        min_val=MIN_AMBIENT_TEMP_C,
        max_val=MAX_AMBIENT_TEMP_C,
    )

    port_radius_mm = _dc_port_radius(data)
    raw_vias: list[dict[str, Any]] = []
    widen_patches = []
    if data.get("candidate_vias") is not None:
        if not isinstance(data.get("candidate_vias"), list):
            raise BridgeValidationError("Parameter 'candidate_vias' must be a list.")
        raw_vias.extend(data["candidate_vias"])
    if data.get("patch_ids") is not None:
        if not isinstance(data.get("patch_ids"), list):
            raise BridgeValidationError("Parameter 'patch_ids' must be a list of strings.")
        wanted = {str(pid).strip() for pid in data["patch_ids"] if str(pid).strip()}
        for p_item in entry.get_last_patches(target_net) or []:
            pid = str(p_item.get("patch_id") or "").strip()
            if pid in wanted and _is_widen_patch_dict(p_item):
                widen_patches.append(p_item)
            elif pid in wanted and p_item.get("native_supported"):
                raw_vias.append(dict(p_item))

    via_specs = _parse_study_via_specs(raw_vias, board=entry.board, default_net=target_net)

    budget = current_performance_budget()
    grid_limit = budget.max_grid_cells if budget else 500_000
    key_obj = {
        "net": target_net,
        "dx_mm": dx_mm,
        "max_grid_cells": grid_limit,
        "temp_c": ambient_temp_c,
        "srcs": sorted(srcs),
        "snks": sorted(snks),
        "v": voltage_v,
        "i": current_a,
        "sink_currents": options.get("sink_currents"),
        "sink_weights": options.get("sink_weights"),
        "stackup": board.stackup_preset,
    }
    conditions = dict(
        source_refs=srcs, sink_refs=snks, voltage_v=voltage_v, current_a=current_a, dx_mm=dx_mm,
        ambient_temp_c=ambient_temp_c, stackup_preset=board.stackup_preset,
        sink_currents=options.get("sink_currents"), sink_weights=options.get("sink_weights"),
    )
    if port_radius_mm is not None:
        key_obj["port_radius_mm"] = conditions["port_radius_mm"] = port_radius_mm
        origins["port_radius_mm"] = "explicit"
    if "copper_pulse" in data:
        from eprjphys.solvers.copper_pulse import screen_pulse

        if data.get("current_a") is None or port_radius_mm is not None:
            raise BridgeValidationError("请明确指定方波电流 current_a，并清空端口等效半径")
        # Ordinary preview can guess a source/loads by designator order. That is
        # not evidence for assigning a high-current pulse to actual load pins.
        rail = entry.intent.get_rail(target_net) if entry.intent else None
        for key, selected, declared in (
            ("source_refs", srcs, rail.source_refs if rail else ()),
            ("sink_refs", snks, rail.load_refs if rail else ()),
        ):
            typed = data.get(key)
            design = declared if entry.intent_source != "auto_draft" else ()
            expected = typed if typed is not None else design
            if not expected or set(expected) != set(selected):
                raise BridgeValidationError(f"请明确核对 {key}；不使用猜测、未匹配或不完整的端口")
        try:
            pulse = screen_pulse(
                board, target_net, data["copper_pulse"], current_a=current_a,
                voltage_v=voltage_v, dx_mm=dx_mm, max_grid_cells=min(500_000, grid_limit),
                source_refs=srcs, sink_refs=snks, sink_currents=options.get("sink_currents"),
                sink_weights=options.get("sink_weights"),
            )
        except (ValueError, TypeError) as exc:
            raise BridgeValidationError(str(exc)) from exc
        origins.pop("temp_c", None)
        origins["initial_c"] = "explicit"
        return dict(
            ok=True,
            board_token=entry.board_token,
            net=target_net,
            mode="copper_pulse",
            copper_pulse=pulse,
            origins=origins,
            rebuild_required=False,
            study_cache_hit=False,
        )
    if "grid_review" in data:
        from eprjphys.solvers.dc_grid_review import review_dc_grid

        config = data["grid_review"]
        if not isinstance(config, dict) or set(config) - {
            "levels", "max_grid_cells", "relative_tolerance", "include_loop_gnd", "gnd_net"
        }:
            raise BridgeValidationError(
                "grid_review 仅支持 levels、max_grid_cells、"
                "relative_tolerance、include_loop_gnd、gnd_net"
            )
        if port_radius_mm is not None:
            raise BridgeValidationError("网格复核使用原焊盘，请清空端口等效半径")
        params = dict(config)
        if "include_loop_gnd" in params and type(params["include_loop_gnd"]) is not bool:
            raise BridgeValidationError("grid_review.include_loop_gnd 必须是布尔值")
        cap = params.get("max_grid_cells", 500_000)
        if type(cap) is not int or not 1 <= cap <= 500_000:
            raise BridgeValidationError("单档单元预算应为 1–500000 的整数")
        params["max_grid_cells"] = min(grid_limit, cap)
        try:
            report = review_dc_grid(
                board, target_net, source_refs=srcs, sink_refs=snks, v_source=voltage_v,
                total_current_a=current_a, sink_currents=options.get("sink_currents"),
                sink_weights=options.get("sink_weights"), dx_mm=dx_mm, temp_c=ambient_temp_c,
                **params,
            )
        except (ValueError, TypeError) as exc:
            raise BridgeValidationError(str(exc)) from exc
        return dict(ok=True, board_token=entry.board_token, net=target_net, mode="dc_grid_review",
                    conditions=conditions, origins=origins, grid_review=report,
                    rebuild_required=False, study_cache_hit=False)

    study_key = hashlib.sha256(
        json.dumps(key_obj, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()[:24]

    study_cache_hit = False
    strict_scope = {
        "mode": "strict_all_pins_fixed_lattice",
        "label_zh": "固定晶格全引脚严格连通预览",
        "ignores_disconnected_sinks": False,
        "skipped_sinks": [],
        "active_source_refs": list(srcs),
        "active_sink_refs": list(snks),
        "scope_note_zh": (
            "求解范围：固定晶格全负载引脚严格连通校验（要求所有负载焊盘均与供电端导通）。"
        ),
    }
    raw_edit_list = [
        *widen_patches,
        *(data.get("candidate_patches") if isinstance(data.get("candidate_patches"), list) else ()),
    ]
    try:
        def _build_dc_study() -> DcViaStudy:
            grid = entry.get_discretization(
                dx_mm, grid_limit, preset=intent.stackup_preset if intent else None
            )
            try:
                model = CachedDCIRModel.from_board(
                    board,
                    net=target_net,
                    source_refs=srcs,
                    sink_refs=snks,
                    v_source=voltage_v,
                    total_current_a=current_a,
                    sink_currents=options.get("sink_currents"),
                    sink_weights=options.get("sink_weights"),
                    dx_mm=dx_mm,
                    max_grid_cells=grid_limit,
                    discretization=grid,
                )
            except ValueError as exc:
                err_low = str(exc).lower()
                if "electrically disconnected" in err_low or "all sink terminals" in err_low:
                    _raise_explained_dc_preview_disconnect(
                        exc,
                        board=board,
                        target_net=target_net,
                        srcs=srcs,
                        snks=snks,
                        voltage_v=voltage_v,
                        current_a=current_a,
                        sink_currents=options.get("sink_currents"),
                        sink_weights=options.get("sink_weights"),
                        dx_mm=dx_mm,
                        grid_limit=grid_limit,
                        grid=grid,
                    )
                raise
            if not np.isclose(model.total_sink_current, current_a, atol=1e-12, rtol=1e-9):
                raise BridgeValidationError("Sink currents must sum to the rail current.")
            return DcViaStudy(
                model, target_net, temp_c=ambient_temp_c, port_radius_mm=port_radius_mm
            )

        study, study_eval_lock, study_cache_hit = entry.get_or_build_dc_via_study(
            study_key, _build_dc_study
        )
        cells, widths = _study_copper_edits(entry.board, data, target_net, widen_patches)
        with study_eval_lock:
            trial = study.preview(via_specs, copper_cells=cells, trace_widths_mm=widths)
    except RebuildRequiredError as exc:
        raw_err = str(exc)
        user_msg_zh = _translate_dc_preview_rebuild_zh(raw_err, raw_edit_list)
        payload = {
            "ok": False,
            "mode": "dc_via_study",
            "rebuild_required": True,
            **field_evidence(origins, dx_mm, conditions, rebuild=True),
            "error_code": "REBUILD_REQUIRED",
            "error": raw_err,
            "user_message": user_msg_zh,
            "model_scope": strict_scope,
            "board_token": entry.board_token,
            "net": target_net,
            "study_cache_hit": study_cache_hit,
            "elapsed_ms": round((time.perf_counter() - t0) * 1e3, 3),
        }
        return payload

    saved_pct = (
        (trial.saved_mv / trial.baseline_drop_mv) * 100.0 if trial.baseline_drop_mv > 1e-12 else 0.0
    )
    payload = {
        "ok": True,
        "mode": "dc_via_study",
        "rebuild_required": False,
        "model_scope": strict_scope,
        **field_evidence(
            origins, dx_mm, conditions, residual=float(trial.residual),
            effective_dx_mm=study._model.dx_mm,
        ),
        "board_token": entry.board_token,
        "net": target_net,
        "dx_mm": dx_mm,
        "temp_c": ambient_temp_c,
        "study_cache_hit": study_cache_hit,
        "elapsed_ms": round((time.perf_counter() - t0) * 1e3, 3),
        "candidate_count": len(via_specs) + len(cells) + len(widths),
        "baseline_drop_mv": round(trial.baseline_drop_mv, 4),
        "updated_drop_mv": round(trial.updated_drop_mv, 4),
        "baseline_sink_avg_mv": round(trial.baseline_sink_avg_mv, 4),
        "updated_sink_avg_mv": round(trial.updated_sink_avg_mv, 4),
        "saved_mv": round(trial.saved_mv, 4),
        "saved_pct": round(saved_pct, 2),
        "baseline_loss_w": round(trial.baseline_loss_w, 6),
        "updated_loss_w": round(trial.updated_loss_w, 6),
        "added_via_peak_a": [round(float(a), 4) for a in trial.added_via_peak_a],
        "existing_via_peak_a": [
            {
                "via_id": vid,
                "before_a": round(float(before), 4),
                "after_a": round(float(after), 4),
                "delta_a": round(float(after - before), 4),
            }
            for vid, before, after in trial.existing_via_peak_a
        ],
        "residual": float(trial.residual),
    }
    return payload


def _return_decap_edits(data: Mapping[str, Any]) -> dict[str, dict[str, float]]:
    """Collect each site's series-model changes in SI, including open-circuit C=0."""
    edits: dict[str, dict[str, float]] = {}
    for key, field, scale in (
        ("capacitance_f", "capacitance_f", 1.0),
        ("capacitance_nf", "capacitance_f", 1e-9),
        ("esr_mohm", "esr_ohm", 1e-3),
        ("esl_nh", "esl_h", 1e-9),
    ):
        raw = data.get(key)
        if raw is None:
            continue
        if not isinstance(raw, Mapping):
            raise BridgeValidationError(f"Parameter '{key}' must be an object.")
        for ref, val in raw.items():
            name = str(ref).strip()
            if not name or field in edits.get(name, {}):
                raise BridgeValidationError(f"Expected one '{field}' per capacitor reference.")
            value = _parse_finite_float(val, f"{key}[{name}]", min_val=0.0)
            edits.setdefault(name, {})[field] = value * scale
    return edits


def _preview_return(entry: CachedBoardEntry, data: dict[str, Any]) -> dict[str, Any]:
    from eprjphys.orchestration.trial_inputs import field_evidence, return_inputs

    if "joint_synthesis" in data:
        return _preview_joint(entry, data)
    t0 = time.perf_counter()
    try:
        cfg = parse_gnd_scan_config(data, strict_bounds=True)
    except (TypeError, OverflowError, ValueError) as exc:
        raise BridgeValidationError(str(exc), error_code="INVALID_GND_SCAN_PARAM") from exc
    intent = entry.intent
    board = _study_board(entry, intent=intent)
    origins = return_inputs(board, intent, entry.intent_source, data, cfg)
    conditions = dict(dx_mm=cfg.dx_mm, ambient_temp_c=cfg.ambient_temp_c,
                      gnd_net=cfg.gnd_net, stackup_preset=board.stackup_preset)
    if "full_sweep" in data and not isinstance(data["full_sweep"], bool):
        raise BridgeValidationError("full_sweep must be a boolean.")
    full_sweep = bool(data.get("full_sweep", data.get("frequency_hz") is None))
    include_fields = data.get("include_fields", False)
    if not isinstance(include_fields, bool) or (include_fields and not full_sweep):
        raise BridgeValidationError("include_fields must be a boolean and requires full_sweep.")
    single_freq: float | None = None
    if not full_sweep:
        single_freq = _parse_finite_float(
            data.get("frequency_hz"), "frequency_hz", min_val=1e-12, max_val=1.0e11
        )
    raw_freqs = data.get("frequencies_hz")
    explicit_freqs: tuple[float, ...] | None = None
    if raw_freqs is not None:
        # A workbench replay includes the base grid, up to six decap SRFs, a
        # cursor and the bounded adaptive samples. Preserve their exact indices.
        limit = 81
        if "n_points" in data:
            extra = (6 if cfg.include_decaps else 0) + int(cfg.cursor_freq_hz is not None)
            limit = max(limit, cfg.n_points + extra + cfg.max_refinement_points)
        if not full_sweep or (isinstance(raw_freqs, list) and len(raw_freqs) > limit):
            raise BridgeValidationError(
                f"frequencies_hz requires a sweep with at most {limit} points."
            )
        if not isinstance(raw_freqs, list) or not raw_freqs:
            raise BridgeValidationError("Parameter 'frequencies_hz' must be a non-empty list.")
        explicit_freqs = tuple(
            _parse_finite_float(f, f"frequencies_hz[{i}]", min_val=0.0, max_val=1.0e11)
            for i, f in enumerate(raw_freqs)
        )

    cap_changes = _return_decap_edits(data)
    if cap_changes:
        origins["decap_overrides"] = "explicit"
        conditions["decap_overrides"] = cap_changes

    key_obj = {
        "config": asdict(cfg),
        "full_sweep": full_sweep,
        "stackup": board.stackup_preset,
        "single_freq": single_freq,
        "explicit_freqs": explicit_freqs,
    }
    study_key = hashlib.sha256(
        json.dumps(key_obj, sort_keys=True, separators=(",", ":")).encode("utf-8")
    ).hexdigest()[:24]

    study_cache_hit = False
    try:
        def _build_return_study() -> ReturnStudy:
            grid = entry.get_discretization(
                cfg.dx_mm, cfg.max_ac_cells,
                preset=intent.stackup_preset if intent else None,
            )
            if full_sweep:
                return ReturnStudy.for_sweep(
                    board,
                    cfg,
                    frequencies_hz=explicit_freqs,
                    discretization=grid,
                )
            assert single_freq is not None
            return ReturnStudy(board, single_freq, cfg, discretization=grid)

        study, study_eval_lock, study_cache_hit = entry.get_or_build_return_study(
            study_key, _build_return_study
        )

        if not study.aggressor_ids:
            raise BridgeValidationError("Enable at least one aggressor for a return preview.")
        via_specs = _parse_study_via_specs(
            data.get("candidate_vias"),
            board=entry.board,
            default_net=study.gnd_net,
        )
        cells, widths = _study_copper_edits(entry.board, data, study.gnd_net)
        # Apply edits to the actual mounted parts in the cached lattice. ESL
        # is the total series inductance displayed in the workbench. A
        # trial must never modify the baseline or add the mounting L twice.
        models = {
            cap.refdes: replace(cap, **cap_changes[cap.refdes])
            for cap in study._setup.mesh.decap_specs
            if cap.refdes in cap_changes
        }
        missing = sorted(cap_changes.keys() - models.keys())
        if missing:
            raise RebuildRequiredError(f"Unbound capacitor port: {', '.join(missing)}.")
        candidate_count = len(via_specs) + len(cells) + len(widths) + len(models)
        with study_eval_lock:
            if full_sweep:
                sweep = study.preview_sweep(
                    copper_cells=cells,
                    trace_widths_mm=widths,
                    include_fields=include_fields,
                    decap_models=models or None,
                    vias=via_specs,
                )
            else:
                one = study.preview(
                    copper_cells=cells,
                    trace_widths_mm=widths,
                    decap_models=models or None,
                    vias=via_specs,
                )
                sweep = None
    except RebuildRequiredError as exc:
        payload = {
            "ok": False,
            "mode": "return_study_sweep" if full_sweep else "return_study_single",
            "rebuild_required": True,
            **field_evidence(origins, cfg.dx_mm, conditions, rebuild=True),
            "error_code": "REBUILD_REQUIRED",
            "error": str(exc),
            "board_token": entry.board_token,
            "gnd_net": cfg.gnd_net or "",
            "study_cache_hit": study_cache_hit,
            "elapsed_ms": round((time.perf_counter() - t0) * 1e3, 3),
        }
        return payload

    if sweep is not None:
        base_loop_mohm = [round(float(abs(z) * 1e3), 4) for z in sweep.baseline_loop_ohm[:, 0]]
        upd_loop_mohm = [round(float(abs(z) * 1e3), 4) for z in sweep.updated_loop_ohm[:, 0]]
        saved_loop_mohm = [
            round(float(b - u), 4) for b, u in zip(base_loop_mohm, upd_loop_mohm, strict=True)
        ]
        if sweep.baseline_transfer_ohm.shape[1] > 0:
            base_tr_mohm = [
                round(float(np.max(np.abs(sweep.baseline_transfer_ohm[fi, :, 0])) * 1e3), 4)
                for fi in range(len(sweep.frequencies_hz))
            ]
            upd_tr_mohm = [
                round(float(np.max(np.abs(sweep.updated_transfer_ohm[fi, :, 0])) * 1e3), 4)
                for fi in range(len(sweep.frequencies_hz))
            ]
            per_victim = {
                vid: {
                    "baseline_mohm": [
                        round(float(abs(z) * 1e3), 4) for z in sweep.baseline_transfer_ohm[:, vi, 0]
                    ],
                    "updated_mohm": [
                        round(float(abs(z) * 1e3), 4) for z in sweep.updated_transfer_ohm[:, vi, 0]
                    ],
                }
                for vi, vid in enumerate(sweep.victim_ids)
            }
        else:
            base_tr_mohm = []
            upd_tr_mohm = []
            per_victim = {}

        peak_before = max(base_loop_mohm) if base_loop_mohm else 0.0
        peak_after = max(upd_loop_mohm) if upd_loop_mohm else 0.0
        payload = {
            "ok": True,
            "mode": "return_study_sweep",
            "rebuild_required": False,
            "board_token": entry.board_token,
            "gnd_net": study.gnd_net,
            "candidate_count": candidate_count,
            "study_cache_hit": study_cache_hit,
            "elapsed_ms": round((time.perf_counter() - t0) * 1e3, 3),
            "frequencies_hz": list(sweep.frequencies_hz),
            "aggressor_ids": list(sweep.aggressor_ids),
            "preview_aggressor_id": sweep.aggressor_ids[0],
            "victim_ids": list(sweep.victim_ids),
            "decap_refdes": list(study.decap_refdes),
            "baseline_loop_mohm": base_loop_mohm,
            "updated_loop_mohm": upd_loop_mohm,
            "saved_loop_mohm": saved_loop_mohm,
            "baseline_transfer_mohm": base_tr_mohm,
            "updated_transfer_mohm": upd_tr_mohm,
            "per_victim_transfer_mohm": per_victim,
            "peak_before_mohm": round(peak_before, 4),
            "peak_after_mohm": round(peak_after, 4),
            "peak_saved_mohm": round(peak_before - peak_after, 4),
            **({"field_snapshots": sweep.field_snapshots} if include_fields else {}),
            "max_residual": float(sweep.max_residual),
        }
    else:
        assert one is not None
        b0 = float(abs(one.baseline_loop_ohm[0]) * 1e3)
        u0 = float(abs(one.updated_loop_ohm[0]) * 1e3)
        payload = {
            "ok": True,
            "mode": "return_study_single",
            "rebuild_required": False,
            "board_token": entry.board_token,
            "gnd_net": study.gnd_net,
            "candidate_count": candidate_count,
            "study_cache_hit": study_cache_hit,
            "elapsed_ms": round((time.perf_counter() - t0) * 1e3, 3),
            "frequencies_hz": [one.frequency_hz],
            "aggressor_ids": list(one.aggressor_ids),
            "preview_aggressor_id": one.aggressor_ids[0],
            "victim_ids": list(one.victim_ids),
            "decap_refdes": list(study.decap_refdes),
            "baseline_loop_mohm": [round(b0, 4)],
            "updated_loop_mohm": [round(u0, 4)],
            "saved_loop_mohm": [round(b0 - u0, 4)],
            "baseline_transfer_mohm": (
                [round(float(np.max(np.abs(one.baseline_transfer_ohm[:, 0])) * 1e3), 4)]
                if len(one.victim_ids) > 0
                else []
            ),
            "updated_transfer_mohm": (
                [round(float(np.max(np.abs(one.updated_transfer_ohm[:, 0])) * 1e3), 4)]
                if len(one.victim_ids) > 0
                else []
            ),
            "peak_before_mohm": round(b0, 4),
            "peak_after_mohm": round(u0, 4),
            "peak_saved_mohm": round(b0 - u0, 4),
            "max_residual": float(one.residual),
        }

    conditions["gnd_net"] = study.gnd_net
    payload.update(field_evidence(
        origins, cfg.dx_mm, conditions, residual=payload["max_residual"],
        effective_dx_mm=study._setup.mesh.dx_mm,
    ))
    return payload


preview_dc_via = _preview_dc_via
preview_return = _preview_return
