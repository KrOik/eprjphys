"""Thermal trial orchestration, workspace guards, 3D solid preparation, and staged trial execution."""

from __future__ import annotations

import math
import sys
from collections.abc import Mapping
from dataclasses import asdict, replace
from pathlib import Path
from typing import Any

import numpy as np
import psutil
import shapely

from eprjphys.adapters.obj_mesh_loader import load_obj_mesh_snapshot
from eprjphys.adapters.step_mesh_loader import load_step_solids
from eprjphys.core.intent import PowerIntent, ThermalEnvironmentIntent
from eprjphys.core.ir import copper_layer_z_mm
from eprjphys.orchestration.thermal_catalog import (
    _PASSIVE_ROLES,
    _component_catalog_index,
    _merge_pinout_into_components,
)
from eprjphys.orchestration.thermal_derating import (
    _NON_SEMICONDUCTOR_ROLES,
    _apply_operating_point,
    _assess_device,
    _auto_thermal_fields,
    _board_thickness_mm,
    _build_device_derating,
    _devices,
    _number,
)
from eprjphys.orchestration.thermal_spatial import (
    _attach_trial_transient_payload,
    _build_cached_snapshots,
    _extract_solid_volumes,
    _serialize_solid_voxels,
    _store_spatial_volume,
)
from eprjphys.solvers.collision_3d import (
    BoardSurface3D,
    Solid3D,
    anchors_from_board,
    attribute_solids,
    identify_board_solid,
    segment_solids,
)
from eprjphys.solvers.progressive_hooks import check_solver_cancelled
from eprjphys.solvers.thermal_3d_mesh_voxel import (
    Solid3DThermalSpec,
    SolidMaterialProps,
    TimInterfaceSpec,
)
from eprjphys.solvers.thermal_25d import (
    CachedThermalModel,
    ThermalLayerSpec,
    board_thermal_domain,
    compute_board_outline_and_edge,
    extract_board_end_heat_sinks,
    extract_board_thermal_vias,
    extract_device_heat_sources_from_board,
    extract_stackup_layer_thermal_k,
    merge_interconnect_config,
    plate_rayleigh,
)
from eprjphys.solvers.thermal_runtime import ThermalCache, initial_board_rise, prolong_delta

_extract_stackup_layer_thermal_k = extract_stackup_layer_thermal_k


def _resolve_psutil():
    facade = sys.modules.get("eprjphys.orchestration.thermal_study")
    if facade is not None:
        mod = getattr(facade, "psutil", None)
        if mod is not None:
            return mod
    return psutil


def _resolve_facade_fn(name: str, default: Any) -> Any:
    facade = sys.modules.get("eprjphys.orchestration.thermal_study")
    if facade is not None:
        fn = getattr(facade, name, None)
        if fn is not None:
            return fn
    return default


_OPERATORS = ThermalCache()
THERMAL_MESH_MAX_CELLS = 1_600_000
_MIB = 1024 ** 2


class _ThermalMemoryLimit(ValueError):  # noqa: N818
    """A proposed lattice cannot fit in the current working memory."""


def _thermal_workspace(cells, copper):
    # Sparse branch/CSR assembly, simultaneous CG work vectors, multigrid
    # and split-foil geometry. This is a preflight estimate, not a hard RSS cap.
    return int(cells) * (1792 if copper else 1152)


def _check_thermal_workspace(cells, pitch, copper):
    if cells <= 250_000:
        return
    available = psutil.virtual_memory().available
    required = _thermal_workspace(cells, copper)
    if required > available * 0.8:
        suggestion = math.ceil(10 * pitch * math.sqrt(required / max(available * 0.8, 1))) / 10
        raise _ThermalMemoryLimit(
            f"热网格 {cells} 个单元，铜箔分区前预计至少 {cells} 个节点，"
            f"工作区估算 {math.ceil(required / _MIB)} MiB，当前可用 {available // _MIB} MiB。"
            f"请释放内存或将网格步长调至约 {suggestion:g} mm 后重试"
        )


def _stage(data, stage, include_thermal_resistance=None):
    include = (data.get("include_thermal_resistance") if include_thermal_resistance is None
               else include_thermal_resistance)
    if include is not None and not isinstance(include, bool):
        raise ValueError("include_thermal_resistance must be a boolean")
    default = "temperature" if include is False else "full"
    value = stage if stage is not None else data.get("stage", default)
    if value not in ("full", "temperature", "resistance"):
        raise ValueError("stage must be full, temperature or resistance")
    if include is not None and include != (value != "temperature"):
        raise ValueError("stage and include_thermal_resistance disagree")
    return value


def thermal_trial(board, data, get_grid, dc=None, *, pinout=None, stage=None,
                  include_thermal_resistance=None, geometry_hash=None, force_refresh=False,
                  intent: PowerIntent | None = None, scenario_key: str | None = None,
                  volume_key: str | None = None):
    """Solve temperature alone or return a complete study, reusing the last working point."""
    from eprjphys.core.vault_crypto import vault_key_fingerprint
    from eprjphys.orchestration.board_cache import compute_geometry_hash
    from eprjphys.orchestration.thermal_study_cache import (
        _active_grid_budget,
        _components_digest,
        compute_thermal_scenario_key,
    )
    from eprjphys.solvers.mesh_25d import GridLimitError

    stage = _stage(data, stage, include_thermal_resistance)
    tolerance = _number(data.get("mesh_tolerance_c", 1.0), "网格温差容差", 0.01, 5)
    metadata_board = _merge_pinout_into_components(board, pinout)
    geom_hash = geometry_hash or compute_geometry_hash(board)
    signature = (vault_key_fingerprint(), geom_hash,
                 _components_digest(board), _active_grid_budget())
    resolved_scenario_key = volume_key or scenario_key or compute_thermal_scenario_key(
        board,
        data,
        dc,
        geometry_hash=geom_hash,
        pinout=pinout,
        intent=intent,
    )
    projection = []
    trial_runner = _resolve_facade_fn("_thermal_trial", _thermal_trial)
    trial = trial_runner(
        board, data, get_grid, dc, metadata_board, signature=signature,
        resistance=stage != "temperature", projection=projection,
        refresh=force_refresh, scenario_key=resolved_scenario_key,
    )
    selected = {r["refdes"]: r for r in trial["devices"]}
    is_transient = data.get("mode", "steady") == "transient"
    mesh_pending = (not is_transient) and stage == "temperature" and data.get("mesh_check", False)
    enabled = (not is_transient) and data.get("mesh_check", False) and not mesh_pending
    history = []
    trial.update(
        mesh_pending=mesh_pending,
        mesh_delta_c=None,
        mesh_reference_mm=None,
        mesh_history=history,
        mesh_tolerance_c=tolerance,
        mesh_converged=False if enabled else None,
        mesh_stop_reason="达到加密次数上限" if enabled else "未启用网格复核",
    )

    def temperatures(result):
        return {r["refdes"]: (r["board_temp_c"], r["junction_temp_c"]) for r in result["devices"]}

    def record(result, delta):
        history.append(
            {
                k: result[k]
                for k in (
                    "dx_mm",
                    "peak_temp_c",
                    "max_junction_temp_c",
                    "boundary_converged",
                    "feedback_converged",
                    "heat_balance_error_w",
                )
            }
            | dict(step_delta_c=delta, device_temperatures_c=temperatures(result))
        )

    record(trial, None)

    def balanced(result):
        error = result["heat_balance_error_w"]
        return math.isfinite(error) and abs(error) <= max(
            1e-7, 1e-4 * result["total_thermal_power_w"]
        )

    layers = len(board.copper_layers())
    current = trial
    stable = 0
    for _ in range(6 if enabled else 0):
        check_solver_cancelled()
        if not balanced(current):
            trial["mesh_stop_reason"] = "热平衡误差过大，网格对照无效"
            break
        if not current["boundary_converged"] or not current["feedback_converged"]:
            trial["mesh_stop_reason"] = "边界或电热反馈未收敛"
            break
        dx = current["dx_mm"]
        count = current["nx"] * current["ny"] * layers
        # Prefer exact pitch halving through 0.125 mm. Refuse an
        # unaffordable grid rather than silently changing its resolution.
        halve = dx >= 0.25 and 4 * count <= THERMAL_MESH_MAX_CELLS
        ratio = 2.0 if halve or count <= 125000 else math.sqrt(2)
        pitch = max(0.05, dx / ratio)
        estimate = count * (dx / pitch) ** 2
        if pitch > dx / 1.25 + 1e-12 or estimate > THERMAL_MESH_MAX_CELLS:
            trial["mesh_stop_reason"] = "达到最小步长或网格预算，无法继续有效加密"
            break
        try:
            check_ws = _resolve_facade_fn("_check_thermal_workspace", _check_thermal_workspace)
            check_ws(estimate, pitch, data.get("copper", True))
            grid = get_grid(pitch)
        except _ThermalMemoryLimit as exc:
            trial["mesh_stop_reason"] = str(exc)
            break
        except GridLimitError:
            trial["mesh_stop_reason"] = "达到求解器网格上限"
            break
        if grid.dx_mm > dx / 1.25 + 1e-12:
            trial["mesh_stop_reason"] = "网格预算限制了加密比例"
            break
        previous = temperatures(current)
        last_peak = current["peak_temp_c"]
        del current
        try:
            current = _thermal_trial(
                board, dict(data, dx_mm=pitch), lambda _, g=grid: g, dc, metadata_board,
                comparison=True, projection=projection, resistance=False
            )
        except _ThermalMemoryLimit as exc:
            trial["mesh_stop_reason"] = str(exc)
            break
        del grid
        step = abs(current["peak_temp_c"] - last_peak)
        for other in current["devices"]:
            ref = other["refdes"]
            row = selected[ref]
            tb, tj = previous[ref]
            delta = abs(other["board_temp_c"] - tb)
            value = other["board_temp_c"]
            if tj is not None:
                value = other["junction_temp_c"]
                delta = max(delta, abs(value - tj))
            step = max(step, delta)
            row.update(mesh_reference_temp_c=value, mesh_delta_c=delta)
            for violation in other["rating_violations"]:
                if (
                    violation not in row["rating_violations"]
                    and "加密网格" + violation not in row["rating_violations"]
                ):
                    row["rating_violations"].append("加密网格" + violation)
        record(current, step)
        trial.update(mesh_reference_mm=current["dx_mm"], mesh_delta_c=step)
        stable = stable + 1 if step <= tolerance else 0
        if not balanced(current):
            trial["mesh_stop_reason"] = "加密网格热平衡误差过大"
            break
        if not current["boundary_converged"] or not current["feedback_converged"]:
            trial["mesh_stop_reason"] = "加密网格边界或电热反馈未收敛"
            break
        if stable >= 2:
            trial.update(
                mesh_converged=True,
                mesh_stop_reason="连续两次加密的板峰、器件板温和结温变化均在容差内",
            )
            break
    if mesh_pending:
        trial["mesh_stop_reason"] = "等待完整求解时复核网格"
    elif not trial["mesh_converged"]:
        for row in selected.values():
            row["review_reasons"].append(trial["mesh_stop_reason"])
    return trial


def prepare_thermal_3d_solids(
    board: Any,
    *,
    step_source: Path | str | bytes | None = None,
    obj_source: Path | str | bytes | None = None,
    solids: list[Solid3D] | None = None,
    material_overrides: Mapping[str, SolidMaterialProps] | None = None,
    tim: TimInterfaceSpec | None = None,
    die_solid_names: tuple[str, ...] = (),
    identify_board: bool = True,
) -> tuple[list[Solid3DThermalSpec], dict[str, list[Solid3D]], BoardSurface3D | None, list[str]]:
    """Load and attribute STEP or Wavefront OBJ 3D solids to PCB components for thermal FVM.

    Bridges :func:`segment_solids`, :func:`identify_board_solid`, and
    :func:`attribute_solids` from :mod:`eprjphys.solvers.collision_3d` into
    :class:`Solid3DThermalSpec` entries ready for :class:`CachedThermalModel`.
    """
    warnings: list[str] = []
    loaded_solids: list[Solid3D] = []
    if solids is not None:
        loaded_solids.extend(solids)
    if step_source is not None:
        step_res = load_step_solids(step_source)
        loaded_solids.extend(step_res.solids)
        warnings.extend(step_res.warnings)
    if obj_source is not None:
        mesh_snap = load_obj_mesh_snapshot(obj_source)
        warnings.extend(mesh_snap.warnings)
        loaded_solids.extend(segment_solids(mesh_snap))

    if not loaded_solids:
        return [], {}, None, warnings

    if identify_board:
        board_surface, component_solids = identify_board_solid(loaded_solids)
    else:
        board_surface, component_solids = None, list(loaded_solids)

    anchors = anchors_from_board(board)
    mapped, unmapped = attribute_solids(component_solids, anchors, board_surface)

    overrides = dict(material_overrides) if material_overrides else {}
    eff_tim = tim if tim is not None else TimInterfaceSpec()
    specs: list[Solid3DThermalSpec] = []
    for refdes in sorted(mapped):
        ref_solids = tuple(mapped[refdes])
        for s in ref_solids:
            s.refdes = refdes
        specs.append(
            Solid3DThermalSpec(
                solids=ref_solids,
                refdes=refdes,
                tim=eff_tim,
                material_overrides=overrides,
                die_solid_names=die_solid_names,
            )
        )
    # Include unattributed solids (e.g. shared heatsinks spanning multiple packages)
    # so they couple thermally to any attributed packages they touch.
    for idx, (u_solid, _score) in enumerate(unmapped):
        specs.append(
            Solid3DThermalSpec(
                solids=(u_solid,),
                refdes=u_solid.refdes or f"SOLID3D_UNMAPPED_{idx + 1}",
                tim=eff_tim,
                material_overrides=overrides,
            )
        )

    return specs, mapped, board_surface, warnings


def _build_trial_model(board, data, grid, materials, sources, ambient):
    dx = grid.dx_mm
    xx, yy = grid.x_coords_mm, grid.y_coords_mm
    cu_layers = board.copper_layers()
    layer_names = tuple(s.name for s in cu_layers)
    check_ws = _resolve_facade_fn("_check_thermal_workspace", _check_thermal_workspace)
    check_ws(len(xx) * len(yy) * len(layer_names), dx, data.get("copper", True))
    mode = data.get("convection", "horizontal")
    from eprjphys.orchestration.thermal_study_cache import _trial_copper_fill

    fill = (
        _trial_copper_fill(board, grid, layer_names, xx, yy, dx)
        if data.get("copper", True)
        else None
    )
    z = copper_layer_z_mm(board)
    layer_k = _extract_stackup_layer_thermal_k(board, layer_names, materials)
    layers = [
        ThermalLayerSpec(
            s.name,
            s.thickness_m,
            fill[i] if fill is not None else 0.0,
            z[s.name],
            k_cu_w_per_mk=layer_k.get(s.name, (None, None, None))[0],
            k_diel_xy_w_per_mk=layer_k.get(s.name, (None, None, None))[1],
            k_diel_z_w_per_mk=layer_k.get(s.name, (None, None, None))[2],
        )
        for i, s in enumerate(cu_layers)
    ]
    board_area_frac, edge_perim_m = compute_board_outline_and_edge(board, xx, yy, dx, dx)
    thermal_vias = extract_board_thermal_vias(board) if data.get("vias", True) else ()
    connectors = data.get("connector_cooling", data.get("board_end_cooling", False))
    edges = data.get("edge_cooling", data.get("board_end_cooling", True))
    board_sinks = extract_board_end_heat_sinks(board) if connectors else ()
    # Externally characterized total conductance per connector, shared among its contacts.
    conductances = data.get("connector_conductance_w_per_k")
    if conductances is not None:
        if not isinstance(conductances, dict) or not connectors:
            raise ValueError("请启用端子散热并按位号指定热导")
        totals = {}
        for sink in board_sinks:
            ref = sink.name.split(".", 1)[0]
            totals[ref] = totals.get(ref, 0.0) + sink.conductance_w_per_k
        if set(conductances) - set(totals):
            raise ValueError("存在未知散热端子")
        for ref in conductances:
            if totals[ref] <= 0.0:
                raise ValueError(f"散热端子 {ref} 基准热导无效")
        scaled_sinks = []
        for sink in board_sinks:
            ref = sink.name.split(".", 1)[0]
            if ref in conductances:
                g_target = _number(conductances[ref], "端子热导 W/K", 0, 10000)
                if g_target > 0.0:
                    scaled_sinks.append(
                        replace(
                            sink,
                            conductance_w_per_k=sink.conductance_w_per_k * g_target / totals[ref],
                        )
                    )
            else:
                scaled_sinks.append(sink)
        board_sinks = scaled_sinks
    from eprjphys.solvers.thermal_25d import parse_chassis_contact_specs

    chassis_contacts = parse_chassis_contact_specs(data.get("chassis_contacts"))
    # Preserve the geometric characteristic length when side convection is disabled.
    if not edges and mode == "horizontal" and edge_perim_m.sum() > 0:
        materials = replace(
            materials,
            convection_char_length_m=float(
                board_area_frac.sum() * (dx * 0.001) ** 2 / edge_perim_m.sum()
            ),
        )
    solid_3d_specs = data.get("solid_3d_specs", ())
    board_surface_3d = data.get("board_surface_3d")
    if not solid_3d_specs and (data.get("step_path") or data.get("obj_path")):
        solid_3d_specs, _mapped, board_surface_3d, _w = prepare_thermal_3d_solids(
            board,
            step_source=data.get("step_path"),
            obj_source=data.get("obj_path"),
            material_overrides=data.get("solid_3d_material_overrides"),
            tim=data.get("solid_3d_tim"),
        )
    return CachedThermalModel.from_specs(
        layers=layers,
        x_coords_mm=xx,
        y_coords_mm=yy,
        dx_mm=dx,
        dy_mm=dx,
        ambient_temp_c=ambient,
        materials=materials,
        default_board_thickness_mm=_board_thickness_mm(board),
        thermal_vias=thermal_vias,
        heat_sources=sources,
        max_grid_cells=grid.max_grid_cells,
        board_area_fraction=board_area_frac,
        edge_perimeter_m=edge_perim_m if edges else None,
        board_sinks=board_sinks,
        solid_3d_specs=solid_3d_specs,
        board_surface_3d=board_surface_3d,
        chassis_contacts=chassis_contacts,
    )


def _trial_heat_sources(board, devices, raw, metadata):
    """Select the requested model before any inferred package defaults are applied."""
    by_ref = {dev.refdes: dev for dev in devices}
    kinds, legs = {}, {}
    for ref, dev in by_ref.items():
        item, info = raw[ref], metadata[ref]
        for flag in ("pad_heat_only", "use_package_model"):
            if not isinstance(item.get(flag, False), bool):
                raise ValueError(f"{flag} 必须为布尔值")
        if item.get("pad_heat_only"):
            if item.get("use_package_model") or any(
                item.get(k) is not None
                for k in (
                    "theta_jb_c_per_w", "theta_jc_c_per_w", "theta_ja_c_per_w",
                    "theta_jc_bottom_c_per_w", "psi_jt_c_per_w", "psi_jb_c_per_w",
                    "interconnect", "interconnect_mode",
                    "tj_max_c", "heatsink_rth_c_per_w",
                )
            ):
                raise ValueError("仅校核板温时焊盘入板功率不可叠加结温热阻、结温限制或散热器")
            kinds[ref] = "pad_flux"
            continue
        manual = not _auto_thermal_fields(item) and all(
            item.get(k) is not None for k in ("theta_jb_c_per_w", "theta_jc_c_per_w")
        )
        verified = (
            item.get("use_package_model")
            and (not dev.package_family or dev.package_family == info.get("family"))
            and all(
                info.get(k + "_source") == "datasheet_catalog" and (info.get(k) or 0) > 0
                for k in ("theta_jb", "theta_jc")
            )
        )
        if (manual or verified) and info.get("role") not in _NON_SEMICONDUCTOR_ROLES:
            kinds[ref] = "package_2r"
            legs[ref] = (
                (dev.theta_jb_c_per_w, dev.theta_jc_c_per_w)
                if manual else (info["theta_jb"], info["theta_jc"])
            )
        elif dev.heatsink_rth_c_per_w is not None:
            raise ValueError(f"{ref} 须提供 θJB 与 θJC 才能计算顶部散热器")
        else:
            kinds[ref] = "component_area"
    blocks = frozenset(ref for ref, kind in kinds.items() if kind == "component_area")
    sources = extract_device_heat_sources_from_board(
        board, intent=PowerIntent(devices=devices), component_area_refs=blocks
    )
    if len(sources) != len(devices):
        raise ValueError("部分器件无法定位到 PCB，请重新识别")
    domain = board_thermal_domain(board)
    areas = {}
    if domain is not None:
        shapely.prepare(domain)
    for i, source in enumerate(sources):
        ref = source.name
        kind = kinds[ref]
        if source.contact_wkb_hex:
            contact = shapely.from_wkb(source.contact_wkb_hex)
        elif kind == "pad_flux":
            raise ValueError(f"{ref} 缺少可确认的焊盘接触区域")
        else:
            cx, cy, width, height = source.region
            contact = shapely.box(cx - width / 2, cy - height / 2, cx + width / 2, cy + height / 2)
        if domain is not None and not domain.covers(contact):
            contact = contact.intersection(domain)
        if contact.area <= 1e-12:
            raise ValueError(f"{ref} 热源与 PCB 区域无重叠，请检查器件位置和外形尺寸")
        areas[ref] = float(contact.area)
        jb, jc = legs.get(ref, (None, None))
        dev = by_ref[ref]
        is_2r = kind == "package_2r"
        ic_mode = dev.interconnect_mode or raw[ref].get("interconnect_mode")
        if is_2r:
            if (
                ic_mode == "legacy_2r"
                or source.pad_groups is None
                or source.pad_groups.package_kind == "generic"
            ):
                jesd51_coupling = True
            else:
                jesd51_coupling = bool(source.jesd51_footprint_coupling)
            merged_ic = merge_interconnect_config(source.interconnect, dev.interconnect)
            rjc_bot = (
                dev.theta_jc_bottom_c_per_w
                if dev.theta_jc_bottom_c_per_w is not None
                else source.theta_jc_bottom_c_per_w
            )
            psi_jt = dev.psi_jt_c_per_w if dev.psi_jt_c_per_w is not None else source.psi_jt_c_per_w
            psi_jb = dev.psi_jb_c_per_w if dev.psi_jb_c_per_w is not None else source.psi_jb_c_per_w
            pad_groups = source.pad_groups
        else:
            jesd51_coupling = False
            merged_ic = None
            rjc_bot = psi_jt = psi_jb = None
            pad_groups = None
        sources[i] = replace(
            source,
            contact_wkb_hex=contact.wkb_hex,
            contact_clipped_to_board=domain is not None,
            theta_jb_c_per_w=jb,
            theta_jc_c_per_w=jc,
            theta_ja_c_per_w=None,
            theta_jc_bottom_c_per_w=rjc_bot,
            psi_jt_c_per_w=psi_jt,
            psi_jb_c_per_w=psi_jb,
            tj_max_c=None if kind == "pad_flux" else dev.tj_max_c,
            heatsink_rth_c_per_w=dev.heatsink_rth_c_per_w,
            jesd51_footprint_coupling=jesd51_coupling,
            epad_region=source.epad_region if is_2r else None,
            pad_groups=pad_groups,
            interconnect=merged_ic,
            package_family=dev.package_family or metadata.get(ref, {}).get("family"),
        )
    return sources, kinds, areas


def _thermal_trial(board, data, get_grid, dc, metadata_board, *, comparison=False,
                   signature=None, projection=None, resistance=True, refresh=False,
                   scenario_key: str | None = None, volume_key: str | None = None):
    """Map trial devices without updating the stored intent or the IR analysis."""
    for flag in (
        "radiation",
        "copper",
        "vias",
        "board_end_cooling",
        "edge_cooling",
        "connector_cooling",
        "mesh_check",
        "all_layers",
    ):
        if not isinstance(data.get(flag, flag != "all_layers"), bool):
            raise ValueError(f"{flag} 必须为布尔值")
    if "small_board_convection" in data and not isinstance(data["small_board_convection"], bool):
        raise ValueError("small_board_convection 必须为布尔值")
    ambient = _number(data.get("ambient_temp_c", 25), "室温 (°C)", -40, 150)
    pitch = _number(data.get("dx_mm", 0.5), "网格 (mm)", 0.05, 5)
    emissivity = _number(data.get("emissivity", 0.85), "发射率", 0.0, 1.0)
    rad_sink_raw = data.get("radiation_sink_temp_c")
    radiation_sink_temp_c = (
        _number(rad_sink_raw, "辐射冷壁温度 (°C)", -270.0, 500.0)
        if rad_sink_raw is not None
        else None
    )
    mode = data.get("convection", "horizontal")
    if mode not in ("horizontal", "vertical", "forced", "constant", "vacuum"):
        raise ValueError("未知对流边界")
    airflow_raw = data.get("airflow") if data.get("airflow") is not None else data.get("airflow_m_per_s")
    airflow_side = data.get("airflow_side", "both")
    if airflow_side not in ("both", "top", "bottom"):
        raise ValueError("吹风面仅支持 both / top / bottom")
    char_len_raw = data.get("airflow_char_length_mm")
    char_len_mm = (
        _number(char_len_raw, "风道特征长度 (mm)", 1.0, 2000.0)
        if mode == "forced" and char_len_raw is not None
        else None
    )
    h_top_raw = data.get("h_conv_top_w_per_m2k")
    h_bot_raw = data.get("h_conv_bottom_w_per_m2k")
    h_top_override = (
        _number(h_top_raw, "顶面换热系数 (W/m²·K)", 0.0, 2000.0)
        if mode in ("forced", "constant") and h_top_raw is not None
        else None
    )
    h_bot_override = (
        _number(h_bot_raw, "底面换热系数 (W/m²·K)", 0.0, 2000.0)
        if mode in ("forced", "constant") and h_bot_raw is not None
        else None
    )
    if mode == "forced":
        if h_top_override is not None or h_bot_override is not None:
            speed = (
                _number(airflow_raw, "风速 (m/s)", 0.0, 50)
                if airflow_raw is not None
                else None
            )
        else:
            speed = _number(airflow_raw, "风速 (m/s)", 0.01, 50)
    else:
        speed = None
    from eprjphys.orchestration.analysis import build_shared_thermal_materials
    from eprjphys.solvers.thermal_25d import parse_chassis_contact_specs, parse_edge_clamp_specs

    raw_clamps = data.get("edge_clamps") or []
    raw_chassis = data.get("chassis_contacts") or []
    # Validate clamp and chassis payloads up front before caching or solving.
    parse_edge_clamp_specs(raw_clamps)
    parse_chassis_contact_specs(raw_chassis)

    trial_env = ThermalEnvironmentIntent(
        convection=mode,
        airflow_m_per_s=speed,
        airflow_side=airflow_side if mode == "forced" else "both",
        airflow_char_length_mm=char_len_mm,
        h_conv_top_w_per_m2k=h_top_override,
        h_conv_bottom_w_per_m2k=h_bot_override,
        radiation=bool(data.get("radiation", True)),
        emissivity=emissivity,
        radiation_sink_temp_c=radiation_sink_temp_c,
        edge_cooling=bool(data.get("edge_cooling", data.get("board_end_cooling", True))),
        connector_cooling=bool(data.get("connector_cooling", data.get("board_end_cooling", False))),
        small_board_convection=bool(
            data.get("small_board_convection", mode not in ("constant", "vacuum"))
        ),
        edge_clamps=list(raw_clamps),
        chassis_contacts=list(raw_chassis),
    )
    materials = build_shared_thermal_materials(board, trial_env, ambient_temp_c=ambient)
    devices = _devices(board, data.get("devices", []))
    raw = {d["refdes"]: d for d in data.get("devices", [])}
    comp_meta_by_ref = _component_catalog_index(metadata_board, refdes_filter=set(raw))
    devices = _apply_operating_point(devices, raw, comp_meta_by_ref)
    if not devices and not dc:
        raise ValueError("请启用至少一个热源或打开焦耳热")
    sources, source_kinds, source_areas = _trial_heat_sources(board, devices, raw, comp_meta_by_ref)
    grid = get_grid(pitch)
    dx = grid.dx_mm
    xx, yy = grid.x_coords_mm, grid.y_coords_mm
    cu_layers = board.copper_layers()
    layer_names = tuple(s.name for s in cu_layers)
    connectors = data.get("connector_cooling", data.get("board_end_cooling", False))
    edges = data.get("edge_cooling", data.get("board_end_cooling", True))
    conductances = data.get("connector_conductance_w_per_k")
    key = None
    from eprjphys.orchestration.thermal_study_cache import _canonical_dc_key, _json_digest

    canonical_dc = _canonical_dc_key(dc)
    if not comparison:
        key = _json_digest((
            signature, dx, xx.tobytes().hex(), yy.tobytes().hex(),
            ambient, materials, connectors, edges, conductances, raw_chassis,
            data.get("vias", True), data.get("copper", True),
            [replace(s, power_w=1.) for s in sources], canonical_dc,
        ))

    def build():
        build_fn = _resolve_facade_fn("_build_trial_model", _build_trial_model)
        return build_fn(board, data, grid, materials, sources, ambient)

    with _OPERATORS.lease(key, build, refresh=refresh) as state:
        model = state.model
        power = {source.name: source.power_w for source in sources}
        changed = any(
            power[r] != w for r, w in zip(model.port_refs, model.port_power_w, strict=True)
        )
        solve_mode = str(data.get("mode", "steady"))
        if solve_mode not in ("steady", "transient"):
            raise ValueError("mode 仅支持 steady 或 transient。")
        tr_res = None
        tr_opts = None
        if solve_mode == "transient":
            from eprjphys.orchestration.thermal_schemas import (
                PowerWaveformSpec,
                ThermalTransientOptions,
            )
            from eprjphys.solvers.thermal_25d import evaluate_power_waveform

            raw_tr = data.get("transient")
            if raw_tr is not None and not isinstance(raw_tr, Mapping):
                raise ValueError("transient 配置必须为对象。")
            tr_opts = ThermalTransientOptions.model_validate(dict(raw_tr) if raw_tr else {})
            if changed:
                model.set_device_powers(power)
                state.result = None

            init_temp_c: np.ndarray | float | None = ambient
            init_junc_temp_c: Mapping[str, float] | float | None = None
            joule_map_w: np.ndarray | None = None
            joule_ref_temp_c: np.ndarray | float | None = None
            iterations = 0
            feedback_ok = True
            joule_power_w = 0.0
            supply_joule_power_w = 0.0
            ground_joule_power_w = 0.0
            drop_mv = None
            joule_rails_summary: list[dict[str, Any]] = []
            return_net: str | None = None
            return_notes: tuple[str, ...] = ()

            if tr_opts.initial_state == "steady_preheat":
                if dc:
                    from .thermal_feedback import solve_feedback_rails

                    fb = solve_feedback_rails(board, dc, grid, model, ambient)
                    preheat_res = fb.result
                    iterations = fb.iterations
                    feedback_ok = fb.converged
                    joule_map_w = np.asarray(fb.total_joule_map_w, dtype=np.float64)
                    joule_ref_temp_c = preheat_res.temperature_c
                    joule_power_w = fb.joule_power_w
                    supply_joule_power_w = fb.supply_joule_power_w
                    ground_joule_power_w = fb.ground_joule_power_w
                    drop_mv = fb.drop_mv
                    joule_rails_summary = list(fb.rail_losses)
                    return_net = preheat_res.return_net
                    return_notes = tuple(preheat_res.return_notes)
                else:
                    init_delta = initial_board_rise(model, sum(power.values()))
                    preheat_res = model.solve_with_joule(
                        joule_power_map_w=None, rad_tol_c=5e-4, rad_max_iter=32,
                        _initial_delta_t_full=init_delta,
                    )
                init_temp_c = preheat_res.temperature_c
                init_junc_temp_c = {
                    dr.refdes: dr.junction_temp_c
                    for dr in preheat_res.device_results
                    if dr.junction_temp_c is not None
                }
            else:
                if tr_opts.initial_state == "scalar":
                    scalar_t0 = ambient if tr_opts.initial_temp_c is None else float(tr_opts.initial_temp_c)
                    init_temp_c = scalar_t0
                    init_junc_temp_c = scalar_t0
                if dc:
                    from eprjphys.solvers.dc_ir_25d import CachedDCIRModel
                    from eprjphys.solvers.loop_ir import build_return_model

                    from .thermal_feedback import _normalize_dc_specs

                    t_init_val = float(init_temp_c) if isinstance(init_temp_c, (int, float)) else ambient
                    return_nets: list[str] = []
                    return_notes_acc: list[str] = []
                    max_drop = 0.0
                    for raw_dc in _normalize_dc_specs(dc):
                        dc_copy = dict(raw_dc)
                        include_ground = bool(dc_copy.pop("include_loop_gnd", False))
                        ground_net = dc_copy.pop("gnd_net", None)
                        rail = CachedDCIRModel.from_board(
                            board,
                            **dc_copy,
                            dx_mm=grid.dx_mm,
                            dy_mm=grid.dx_mm,
                            max_grid_cells=grid.max_grid_cells,
                            discretization=grid,
                            ignore_disconnected_sinks=True,
                        )
                        temp_arr = np.full(rail.copper_mask.shape, t_init_val, dtype=float)
                        ir = rail.solve_with_temperature(temp_c=temp_arr)
                        rail_supply_w = float(ir.joule_power_map_w.sum())
                        rail_drop_mv = 1000.0 * float(ir.max_ir_drop_v)
                        max_drop = max(max_drop, rail_drop_mv)
                        rail_map = np.asarray(ir.joule_power_map_w, dtype=np.float64)
                        joule_map_w = rail_map if joule_map_w is None else joule_map_w + rail_map
                        supply_joule_power_w += rail_supply_w
                        rail_ground_w = 0.0
                        rail_ret_net: str | None = None
                        rail_ret_notes: tuple[str, ...] = ()
                        if include_ground:
                            path, ground = build_return_model(
                                board,
                                power=ir,
                                **dc_copy,
                                gnd_net=ground_net,
                                max_grid_cells=grid.max_grid_cells,
                            )
                            ground_ir = ground.solve_with_temperature(temp_c=temp_arr)
                            joule_map_w = joule_map_w + np.asarray(
                                ground_ir.joule_power_map_w, dtype=np.float64
                            )
                            rail_ground_w = float(ground_ir.joule_power_w)
                            ground_joule_power_w += rail_ground_w
                            rail_ret_net = path.net
                            if rail_ret_net and rail_ret_net not in return_nets:
                                return_nets.append(rail_ret_net)
                            rail_ret_notes = tuple(path.notes)
                            for note in rail_ret_notes:
                                if note not in return_notes_acc:
                                    return_notes_acc.append(note)
                        joule_rails_summary.append(
                            {
                                "net": str(dc_copy["net"]),
                                "current_a": float(dc_copy["total_current_a"]),
                                "supply_joule_power_w": rail_supply_w,
                                "ground_joule_power_w": rail_ground_w,
                                "joule_power_w": rail_supply_w + rail_ground_w,
                                "drop_mv": rail_drop_mv,
                                "include_loop_gnd": include_ground,
                                "return_net": rail_ret_net,
                                "ground_return_estimated": bool(rail_ret_notes),
                                "return_notes": list(rail_ret_notes),
                            }
                        )
                    if joule_map_w is not None and not np.isfinite(joule_map_w).all():
                        raise ValueError("焦耳热功率场无效，请核对边界和电流")
                    joule_ref_temp_c = t_init_val
                    joule_power_w = supply_joule_power_w + ground_joule_power_w
                    drop_mv = max_drop
                    if return_nets:
                        return_net = return_nets[0] if len(return_nets) == 1 else ", ".join(return_nets)
                        return_notes = tuple(return_notes_acc)

            default_wf = (
                tr_opts.waveform.model_dump(mode="json", exclude_none=True)
                if tr_opts.waveform is not None
                else None
            )
            device_waveforms: dict[str, dict[str, Any]] = {}
            junc_caps: dict[str, float] = {}
            for ref, dev_raw in raw.items():
                if dev_raw.get("waveform") is not None:
                    wf_spec = PowerWaveformSpec.model_validate(dev_raw["waveform"])
                    device_waveforms[ref] = wf_spec.model_dump(mode="json", exclude_none=True)
                elif default_wf is not None:
                    device_waveforms[ref] = default_wf
                if dev_raw.get("junction_capacitance_j_per_k") is not None:
                    junc_caps[ref] = float(dev_raw["junction_capacitance_j_per_k"])

            j_wf_spec = tr_opts.joule_waveform or tr_opts.waveform
            j_wf_dict = (
                j_wf_spec.model_dump(mode="json", exclude_none=True)
                if j_wf_spec is not None
                else None
            )
            joule_scale = (
                (lambda t_val, _wf=j_wf_dict: evaluate_power_waveform(_wf, t_val))
                if j_wf_dict is not None
                else 1.0
            )
            tr_res = model.solve_transient(
                duration_s=tr_opts.duration_s,
                dt_s=tr_opts.dt_s,
                n_steps=tr_opts.n_steps,
                time_grid_mode=tr_opts.time_grid_mode,
                joule_power_map_w=joule_map_w,
                device_waveforms=device_waveforms or None,
                joule_power_scale=joule_scale,
                joule_ref_temp_c=joule_ref_temp_c,
                initial_temp_c=init_temp_c,
                initial_junction_temp_c=init_junc_temp_c,
                junction_capacitance_j_per_k=junc_caps if junc_caps else None,
                use_default_junction_capacitance=tr_opts.use_default_junction_capacitance,
                rad_tol_c=1.0e-3,
                rad_max_iter=12,
                record_snapshots=tr_opts.max_snapshots > 0,
                max_snapshots=tr_opts.max_snapshots,
            )
            result = tr_res.final_result
            result.ground_joule_power_w = ground_joule_power_w
            result.return_net = return_net
            result.return_notes = return_notes
            all_converged = bool(np.all(tr_res.boundary_converged))
            step_tols = np.maximum(
                1.0e-7, 1.0e-4 * np.asarray(tr_res.total_power_w, dtype=np.float64)
            )
            step_errs = np.asarray(tr_res.heat_balance_error_w, dtype=np.float64)
            all_balanced = bool(
                np.all(np.isfinite(step_errs)) and np.all(np.abs(step_errs) <= step_tols)
            )
            max_bal_err = float(np.max(np.abs(step_errs))) if step_errs.size else 0.0
            self_rth_map = {}
            matrix = None
        else:
            if changed or state.result is None:
                initial_delta = None
                if comparison and projection:
                    initial_delta = prolong_delta(projection.pop(), model)
                if changed:
                    if state.result is not None:
                        initial_delta = model._last_delta_t_flat
                        if model._port_solutions is not None and not model._last_converged_clamped:
                            delta = np.array([power[r] for r in model.port_refs]) - model.port_power_w
                            predicted = initial_delta + np.einsum(
                                "ij,j->i", model._port_solutions, delta
                            )
                            if np.all(predicted > -1.e-6):
                                initial_delta = predicted
                    model.set_device_powers(power)
                if dc:
                    from .thermal_feedback import solve_feedback_rails

                    fb = solve_feedback_rails(
                        board, dc, grid, model, ambient, initial_delta=initial_delta
                    )
                    result = fb.result
                    state.iterations = fb.iterations
                    state.feedback_ok = fb.converged
                    state.joule_power_w = fb.joule_power_w
                    state.supply_joule_power_w = fb.supply_joule_power_w
                    state.ground_joule_power_w = fb.ground_joule_power_w
                    state.drop_mv = fb.drop_mv
                    state.joule_rails_summary = fb.rail_losses
                else:
                    if initial_delta is None:
                        initial_delta = initial_board_rise(model, sum(power.values()))
                    result = model.solve_with_joule(
                        joule_power_map_w=None, rad_tol_c=5e-4, rad_max_iter=32,
                        _initial_delta_t_full=initial_delta, _refinement=comparison,
                    )
                state.result = result if result.boundary_converged and state.feedback_ok else None
            else:
                result = state.result
            iterations, feedback_ok = state.iterations, state.feedback_ok
            joule_power_w, drop_mv = state.joule_power_w, state.drop_mv
            supply_joule_power_w = state.supply_joule_power_w
            ground_joule_power_w = state.ground_joule_power_w
            joule_rails_summary = list(state.joule_rails_summary)
            self_rth_map = model.compute_device_self_rth_c_per_w() if resistance else {}
            matrix = None
            if resistance and model.thermal_resistance_matrix is not None:
                response = model.thermal_resistance_matrix
                cross = response * model.port_power_w[None, :]
                np.fill_diagonal(cross, 0.)
                matrix = dict(
                    refdes=list(model.port_refs),
                    c_per_w=response.tolist(),
                    cross_heating_c=cross.tolist(),
                )
        board_area_frac = model.board_area_fraction
        half_short_side_m = model.half_short_side_m
    if projection is not None and data.get("mesh_check"):
        projection[:] = [result]
    notes = []
    ra_down = None
    if mode == "horizontal" and half_short_side_m and board_area_frac.sum() > 0:
        rise = float(np.average(result.temperature_c[-1], weights=board_area_frac)) - ambient
        ra_down = plate_rayleigh(rise, half_short_side_m, ambient)
        if 0 < ra_down < 1e6:
            notes.append(f"底面自然对流 Ra≈{ra_down:.2g}，低于关联式验证范围，换热量为外推估算")
    if connectors and conductances is None:
        notes.append("端子至环境热导为估计值")
    boundary_converged = all_converged if tr_res is not None else bool(result.boundary_converged)
    if not boundary_converged or not feedback_ok:
        notes.append("热边界或电热反馈未收敛")
    if tr_res is not None:
        heat_balance_ok = all_balanced
    else:
        heat_balance_ok = (
            math.isfinite(result.heat_balance_error_w)
            and abs(result.heat_balance_error_w) <= max(1e-7, 1e-4 * result.total_power_w)
        )
    if not heat_balance_ok:
        notes.append("热平衡误差过大")
    if not np.isfinite(result.temperature_c).all():
        raise ValueError("温度场无效，请核对边界和功耗")

    source_map = {s.name: s for s in sources}
    rows = []
    for device in result.device_results:
        source = source_map[device.refdes]
        c_info = comp_meta_by_ref.get(device.refdes, {})
        role = c_info.get("role", "ic")
        is_passive = role in _PASSIVE_ROLES
        row = asdict(device)
        row.update(
            role=role,
            is_passive=is_passive,
            theta_jb=source.theta_jb_c_per_w,
            theta_jc=source.theta_jc_c_per_w,
            theta_jc_bottom=source.theta_jc_bottom_c_per_w,
            psi_jt=source.psi_jt_c_per_w,
            psi_jb=source.psi_jb_c_per_w,
            region=list(source.region),
            heat_source_kind=source_kinds[device.refdes],
            source_area_mm2=source_areas[device.refdes],
        )
        # A reference board theta-JA does not define a junction-to-board path.
        if device.model_kind == "surface":
            if is_passive and source.tj_max_c is not None:
                row.update(
                    junction_temp_c=None,
                    margin_c=float(source.tj_max_c - device.board_temp_c),
                    over_temp=bool(device.board_temp_c > source.tj_max_c),
                )
            else:
                row.update(junction_temp_c=None, margin_c=None, over_temp=None)
        eval_temp_c = (
            float(row["junction_temp_c"])
            if row["junction_temp_c"] is not None
            else float(device.board_temp_c)
        )
        if not resistance or tr_res is not None:
            row.update(theta_ja_self_c_per_w=None, theta_ja_effective_c_per_w=None,
                       cross_heating_rise_c=None, max_power_at_ambient_w=None, derating_curve=[])
        else:
            theta = self_rth_map[device.refdes]
            if not math.isfinite(theta):
                raise ValueError(f"{device.refdes} 自身热阻计算未收敛")
            row.update(
                _build_device_derating(
                    role=role,
                    power_w=float(device.power_w),
                    ambient_c=ambient,
                    eval_temp_c=eval_temp_c,
                    tj_max_c=source.tj_max_c if row["junction_temp_c"] is not None or is_passive else None,
                    theta_self_c_per_w=theta,
                )
            )
        if tr_res is not None:
            ref = device.refdes
            peak_b = tr_res.device_peak_board_temp_c.get(ref, float(device.board_temp_c))
            peak_j = tr_res.device_peak_junction_temp_c.get(ref) if row["junction_temp_c"] is not None else None
            row["final_board_temp_c"] = float(device.board_temp_c)
            row["final_junction_temp_c"] = row["junction_temp_c"]
            row["peak_board_temp_c"] = float(peak_b)
            row["peak_junction_temp_c"] = float(peak_j) if peak_j is not None else None
            row["board_temp_c"] = float(peak_b)
            if peak_j is not None:
                row["junction_temp_c"] = float(peak_j)
                if source.tj_max_c is not None:
                    row["margin_c"] = float(source.tj_max_c - peak_j)
                    row["over_temp"] = bool(peak_j > source.tj_max_c)
            elif is_passive and source.tj_max_c is not None:
                row["margin_c"] = float(source.tj_max_c - peak_b)
                row["over_temp"] = bool(peak_b > source.tj_max_c)
            row["worst_margin_c"] = row["margin_c"]
            row["t_reach_tj_max_s"] = tr_res.device_t_reach_tj_max_s.get(ref)
        _assess_device(row, c_info, raw[device.refdes], notes)
        row["board_rise_c"] = row["board_temp_c"] - ambient
        row["junction_rise_c"] = (
            row["junction_temp_c"] - ambient if row["junction_temp_c"] is not None else None
        )
        if not (boundary_converged and feedback_ok and heat_balance_ok):
            row["status"]["verification_status"] = "unverified"
        rows.append(row)
    if len(rows) != len(devices):
        raise ValueError("热源未覆盖网格，请检查器件位置或使用更细的网格")

    # Separate active semiconductor Tj margins from passive thermal limits so passive ratings
    # never mask IC junction margins (and vice versa).
    junc_rows = [r for r in rows if r["junction_temp_c"] is not None]
    margin_rows = [r for r in rows if r["margin_c"] is not None]
    ic_margin_rows = [r for r in margin_rows if not r["is_passive"]]
    passive_margin_rows = [r for r in margin_rows if r["is_passive"]]

    max_junc_c = max((float(r["junction_temp_c"]) for r in junc_rows), default=None)
    worst_ic = min(ic_margin_rows, key=lambda r: float(r["margin_c"]), default=None)
    worst_passive = min(passive_margin_rows, key=lambda r: float(r["margin_c"]), default=None)

    if np.any(board_area_frac > 0.0):
        min_temp_c = float(result.temperature_c[:, board_area_frac > 0.0].min())
    else:
        min_temp_c = float(result.temperature_c.min())

    device_power_w = math.fsum(s.power_w for s in sources)

    # Bound transport independently of the solve. Expose all layers on opt-in (`all_layers=True`).
    all_layers = bool(data.get("all_layers", False))
    layer_z_mm = [float(z) for z in result.layer_z_mm]
    layer_indices = (
        []
        if comparison
        else (list(range(len(cu_layers))) if all_layers else sorted({0, len(cu_layers) - 1}))
    )
    fields = []
    displayed = result.peak_map_c if result.peak_map_c is not None else result.temperature_c
    origin_mm = [float(xx[0] - dx / 2), float(yy[0] - dx / 2)]
    solids_data = _extract_solid_volumes(result)
    geom_key = (
        str(signature[1])
        if isinstance(signature, tuple) and len(signature) >= 2 and signature[1]
        else ""
    )
    resolved_scenario_key = str(volume_key or scenario_key or "").strip()
    resolved_volume_key: str | None = resolved_scenario_key or None
    if not comparison and resolved_scenario_key:
        _store_spatial_volume(
            resolved_scenario_key,
            geometry_hash=geom_key,
            layer_names=tuple(layer_names),
            layer_z_mm=tuple(layer_z_mm),
            origin_mm=(origin_mm[0], origin_mm[1]),
            dx_mm=float(dx),
            nx=len(xx),
            ny=len(yy),
            temperature_c=np.asarray(displayed, dtype=np.float32).copy(),
            board_mask=(
                np.asarray(board_area_frac > 0.0, dtype=bool).copy()
                if np.any(board_area_frac > 0.0)
                else None
            ),
            ambient_temp_c=float(ambient),
            solids=solids_data,
            snapshots=_build_cached_snapshots(tr_res),
        )
    for i in layer_indices:
        temp = displayed[i]
        fields.append(
            dict(
                layer=layer_names[i],
                z_mm=layer_z_mm[i],
                temp_c=np.round(temp.ravel(), 4).tolist(),
            )
        )
    out_payload = dict(
        geometry_hash=geom_key,
        scenario_key=resolved_scenario_key,
        devices=rows,
        fields=fields,
        layer_names=list(layer_names),
        layer_z_mm=layer_z_mm,
        nx=len(xx),
        ny=len(yy),
        dx_mm=dx,
        origin_mm=origin_mm,
        ambient_temp_c=ambient,
        peak_rise_c=result.peak_temp_rise_c,
        solver_used=result.solver_used,
        grid_cells=model.n_grid,
        solver_nodes=model.n_total,
        estimated_workspace_mib=math.ceil(
            _thermal_workspace(model.n_grid, data.get("copper", True)) / _MIB
        ),
        boundary_iterations=result.radiation_iterations,
        linear_residual_norm=result.residual_norm,
        peak_temp_c=result.peak_temp_c,
        min_temp_c=min_temp_c,
        max_junction_temp_c=max_junc_c,
        lowest_tj_margin_c=float(worst_ic["margin_c"]) if worst_ic is not None else None,
        lowest_tj_margin_refdes=worst_ic["refdes"] if worst_ic is not None else None,
        lowest_ic_tj_margin_c=float(worst_ic["margin_c"]) if worst_ic is not None else None,
        lowest_ic_tj_margin_refdes=worst_ic["refdes"] if worst_ic is not None else None,
        lowest_passive_margin_c=(
            float(worst_passive["margin_c"]) if worst_passive is not None else None
        ),
        lowest_passive_margin_refdes=(
            worst_passive["refdes"] if worst_passive is not None else None
        ),
        device_power_w=device_power_w,
        joule_power_w=joule_power_w,
        ground_joule_power_w=ground_joule_power_w if dc else result.ground_joule_power_w,
        supply_joule_power_w=supply_joule_power_w if dc else (joule_power_w - result.ground_joule_power_w),
        joule_rails=joule_rails_summary,
        return_net=result.return_net,
        ground_return_estimated=bool(result.return_notes),
        return_notes=list(result.return_notes),
        total_thermal_power_w=device_power_w + joule_power_w,
        drop_mv=drop_mv,
        stage="full" if (resistance or tr_res is not None) else "temperature",
        thermal_stage="full" if (resistance or tr_res is not None) else "temperature",
        resistance_pending=not resistance and tr_res is None,
        thermal_resistance_included=resistance and tr_res is None,
        thermal_resistance_matrix=matrix,
        connector_cooling=connectors,
        edge_cooling=edges,
        feedback_iterations=iterations,
        feedback_converged=feedback_ok,
        face_heat_w=result.face_convection_heat_w + result.face_radiation_heat_w,
        face_convection_heat_w=result.face_convection_heat_w,
        face_radiation_heat_w=result.face_radiation_heat_w,
        boundary_converged=result.boundary_converged,
        ambient_heat_w=result.ambient_heat_w,
        edge_heat_w=result.edge_heat_w,
        board_sink_heat_w=result.board_sink_heat_w,
        chassis_heat_w=result.chassis_heat_w,
        clamp_heat_w=list(result.clamp_heat_w),
        clamp_total_heat_w=float(sum(result.clamp_heat_w)),
        radiation_sink_temp_c=radiation_sink_temp_c,
        top_package_heat_w=result.top_package_heat_w,
        heat_balance_error_w=result.heat_balance_error_w,
        heat_balance_ok=heat_balance_ok,
        heat_balance_relative_error=(
            abs(result.heat_balance_error_w) / result.total_power_w
            if result.total_power_w > 0 else None
        ),
        h_conv_top_w_per_m2k=round(result.mean_h_conv_top_w_per_m2k, 2),
        h_conv_bottom_w_per_m2k=round(result.mean_h_conv_bottom_w_per_m2k, 2),
        bottom_rayleigh=ra_down,
    )
    if resolved_volume_key is not None:
        out_payload["volume_key"] = resolved_volume_key
    if solids_data and not comparison:
        out_payload["solid_voxels"] = _serialize_solid_voxels(solids_data)
    if tr_res is not None:
        _attach_trial_transient_payload(
            out_payload,
            tr_res=tr_res,
            tr_opts=tr_opts,
            board_area_frac=board_area_frac,
            layer_names=layer_names,
            layer_z_mm=layer_z_mm,
            layer_indices=layer_indices,
            ambient=ambient,
            min_temp_c=min_temp_c,
            all_converged=all_converged,
            all_balanced=all_balanced,
            max_bal_err=max_bal_err,
            comparison=comparison,
        )
    return out_payload
