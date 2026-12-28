"""Input preparation and solver scheduling for one board and rail."""

from __future__ import annotations

import contextlib
import dataclasses
import importlib.util
import inspect
import math
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

from eprjphys.adapters.topology import complete_rail_roles
from eprjphys.core.dc_precheck import (
    DEFAULT_POWER_GRID_CELLS,
    DCPrecheck,
    EnvelopePolicy,
    EnvelopeSpec,
    dc_reference,
    envelope_spec,
    nominal_loads,
    resolve_precheck,
    screening_options,
)
from eprjphys.core.evidence import rail_origins
from eprjphys.core.intent import PowerIntent, is_ground_net_name
from eprjphys.core.ir import BoardGeometry, CopperPolygon
from eprjphys.core.payload import PREC_MV
from eprjphys.core.performance_mode import current_performance_budget
from eprjphys.core.stackup_presets import apply_stackup_preset
from eprjphys.orchestration.board_cache import _ensure_board
from eprjphys.orchestration.common import _clean_float_map, _q0
from eprjphys.orchestration.intent_io import (
    _draft_intent,
    _extract_intent_extras,
    _safe_load_power_intent,
    resolve_rail_inputs,
)
from eprjphys.solvers.dc_ir_25d import DcIr25DResult, TerminalSpec, solve_dc_ir_from_board
from eprjphys.solvers.dc_types import dc_options
from eprjphys.solvers.mesh_25d import BoardDiscretization
from eprjphys.solvers.operator_cache import CachedDiscretization
from eprjphys.solvers.return_path import BoardReturnPathReport, scan_board_return_paths
from eprjphys.solvers.safe_current_envelope import solve_safe_current_envelope
from eprjphys.solvers.thermal_25d import (
    CoupledElectroThermal25DResult,
    HeatSourceSpec,
    solve_coupled_electro_thermal_from_board,
)
from eprjphys.solvers.via_check import ViaCheckReport, check_via_currents


def _prepare_envelope_board(board: BoardGeometry, spec: EnvelopeSpec) -> BoardGeometry:
    """Slice large multilayer boards to target rail copper for auxiliary cut-cell screening."""
    if len(board.copper_layers()) < 6 or (len(board.traces) + len(board.vias)) < 10_000:
        return board
    keep_nets = {spec.net}
    if spec.include_loop_gnd:
        if spec.gnd_net:
            keep_nets.add(spec.gnd_net)
        else:
            keep_nets.update(
                name
                for name, info in board.nets.items()
                if info.is_ground or is_ground_net_name(name)
            )

    def _keep_large_hole(hole: Sequence[tuple[float, float]]) -> bool:
        xs = [pt[0] for pt in hole]
        ys = [pt[1] for pt in hole]
        return (max(xs) - min(xs) > 2.5) or (max(ys) - min(ys) > 2.5)

    polys = [
        CopperPolygon(
            net=p.net,
            layer=p.layer,
            exterior_mm=p.exterior_mm,
            holes_mm=(
                tuple(h for h in p.holes_mm if _keep_large_hole(h))
                if len(p.holes_mm) >= 16
                else p.holes_mm
            ),
        )
        for p in board.polygons
        if p.net in keep_nets
    ]
    return replace(
        board,
        nets={k: v for k, v in board.nets.items() if k in keep_nets},
        polygons=polys,
        traces=[t for t in board.traces if t.net in keep_nets],
        pads=[p for p in board.pads if p.net in keep_nets],
        vias=[v for v in board.vias if v.net in keep_nets],
        components=[],
        silkscreen_texts=[],
        pours=[],
        keepouts=[],
        outline=None,
        layer_id_to_name={},
        parse_warnings=[],
        stackup_detection=None,
        net_classes=[],
        variants=[],
    )


@dataclass(slots=True)
class BoardAnalysisBundle:
    """Combined deterministic physics outputs for one board & target rail."""

    board: BoardGeometry
    target_net: str
    source_refs: list[str]
    sink_refs: list[str]
    voltage_v: float
    current_a: float
    ir_result: DcIr25DResult
    coupled_result: CoupledElectroThermal25DResult | None
    via_report: ViaCheckReport
    return_path_report: BoardReturnPathReport | None
    sink_currents: dict[str, float] | None = None
    sink_weights: dict[str, float] | None = None
    device_powers_w: dict[str, float] | None = None
    loop_ir_result: Any | None = None
    roi_result: Any | None = None
    precheck: dict[str, Any] = field(default_factory=dict)
    layout_intent: PowerIntent | None = field(default=None, repr=False)
    envelope_request: EnvelopeSpec | None = None
    input_sources: dict[str, Any] = field(default_factory=dict, repr=False)
    # Keep the imported revision independent of the assumed stack-up used for the solve.
    source_board: BoardGeometry | None = field(default=None, repr=False)
    _grid: CachedDiscretization | None = field(default=None, repr=False, compare=False)
    _envelope: dict[str, Any] | None = field(default=None, init=False, repr=False)

    @property
    def safe_current_envelope(self) -> dict[str, Any]:
        # Inner what-if/patch loops do not consume the bill. Do the extra
        # factorization once, when a solve or triage surface requests it.
        if self._envelope is None and self.envelope_request is not None:
            env_board = _prepare_envelope_board(self.board, self.envelope_request)
            kwargs = {"discretization": self._grid} if env_board is self.board and self._grid else {}
            self._envelope = solve_safe_current_envelope(env_board, self.envelope_request, **kwargs)
        return self._envelope or {}


def _build_device_heat_sources(
    board: BoardGeometry,
    device_powers_w: Mapping[str, float] | None,
) -> list[HeatSourceSpec]:
    """Map `{refdes: watts}` into `HeatSourceSpec` regions over component pads/footprints."""
    if not device_powers_w:
        return []
    copper_layers = board.copper_layers()
    default_layer = copper_layers[0].name if copper_layers else "TopLayer"
    comp_map = {c.refdes: c for c in board.components if c.refdes}

    sources: list[HeatSourceSpec] = []
    for refdes, raw_w in sorted(device_powers_w.items()):
        power_w = float(raw_w)
        if not math.isfinite(power_w) or power_w <= 0.0:
            continue
        pads = [p for p in board.pads if p.refdes == refdes]
        if pads:
            xs = [p.x_mm - 0.5 * p.width_mm for p in pads] + [
                p.x_mm + 0.5 * p.width_mm for p in pads
            ]
            ys = [p.y_mm - 0.5 * p.height_mm for p in pads] + [
                p.y_mm + 0.5 * p.height_mm for p in pads
            ]
            cx = 0.5 * (min(xs) + max(xs))
            cy = 0.5 * (min(ys) + max(ys))
            w = max(max(xs) - min(xs), 1.0)
            h = max(max(ys) - min(ys), 1.0)
            layer = pads[0].layer or default_layer
            sources.append(
                HeatSourceSpec(name=refdes, layer=layer, region=(cx, cy, w, h), power_w=power_w)
            )
        elif refdes in comp_map:
            comp = comp_map[refdes]
            layer = (
                comp.layer
                if any(lyr.name == comp.layer for lyr in copper_layers)
                else default_layer
            )
            sources.append(
                HeatSourceSpec(
                    name=refdes,
                    layer=layer,
                    region=(comp.x_mm, comp.y_mm, 3.0, 3.0),
                    power_w=power_w,
                )
            )
    return sources


def _build_weighted_sink_terminals(
    board: BoardGeometry,
    net: str,
    sink_refs: Sequence[str],
    total_current_a: float,
    *,
    sink_currents: Mapping[str, float] | None = None,
    sink_weights: Mapping[str, float] | None = None,
) -> list[TerminalSpec] | None:
    """Build per-pad `TerminalSpec`s honoring per-component `sink_currents` / `sink_weights`."""
    if not sink_currents and not sink_weights:
        return None

    pads_by_ref: dict[str, list[Any]] = {}
    for pad in board.pads:
        if pad.net == net and pad.refdes in set(sink_refs):
            pads_by_ref.setdefault(pad.refdes, []).append(pad)
    if not pads_by_ref:
        return None

    ref_currents: dict[str, float] = {}
    if sink_currents:
        assigned_sum = 0.0
        unassigned: list[str] = []
        for ref in sorted(pads_by_ref):
            if ref in sink_currents and float(sink_currents[ref]) > 0.0:
                val = float(sink_currents[ref])
                ref_currents[ref] = val
                assigned_sum += val
            else:
                unassigned.append(ref)
        if unassigned:
            rem = max(0.0, float(total_current_a) - assigned_sum)
            if rem > 0.0:
                weights = {r: max(float((sink_weights or {}).get(r, 1.0)), 0.0) for r in unassigned}
                w_tot = sum(weights.values()) or float(len(unassigned))
                for r in unassigned:
                    w = weights[r] if sum(weights.values()) > 0.0 else 1.0
                    ref_currents[r] = rem * (w / w_tot)
            else:
                # Explicit currents already cover total_current_a; assign tiny positive or skip.
                for r in unassigned:
                    ref_currents[r] = 0.0
    else:
        assert sink_weights is not None
        weights = {r: max(float(sink_weights.get(r, 1.0)), 0.0) for r in sorted(pads_by_ref)}
        w_tot = sum(weights.values())
        if w_tot <= 0.0:
            return None
        for r, w in weights.items():
            ref_currents[r] = float(total_current_a) * (w / w_tot)

    terminals: list[TerminalSpec] = []
    for ref, ref_pads in sorted(pads_by_ref.items()):
        i_ref = ref_currents.get(ref, 0.0)
        if i_ref <= 0.0:
            continue
        per_pad = i_ref / float(len(ref_pads))
        for pad in ref_pads:
            terminals.append(
                TerminalSpec(
                    name=f"{pad.refdes}.{pad.pin}",
                    layer=pad.layer,
                    region=(pad.x_mm, pad.y_mm, pad.width_mm, pad.height_mm),
                    current_a=per_pad,
                )
            )
    return terminals or None


def _detect_ground_net(board: BoardGeometry, intent: PowerIntent | None = None) -> str | None:
    copper_nets = {p.net for p in board.polygons if p.net} | {t.net for t in board.traces if t.net}
    if intent is not None:
        for g in intent.ground_nets:
            if g in copper_nets:
                return g
    for net_name in sorted(copper_nets):
        if is_ground_net_name(net_name):
            return net_name
    return None


def _find_optional_solver_fn(module_candidates: Sequence[str], fn_name: str) -> Any | None:
    for mod_name in module_candidates:
        try:
            mod = importlib.import_module(mod_name)
        except ImportError:
            continue
        fn = getattr(mod, fn_name, None)
        if callable(fn):
            return fn
    return None


def _call_with_supported_kwargs(fn: Any, *args: Any, **kwargs: Any) -> Any:
    sig = inspect.signature(fn)
    params = sig.parameters
    accepts_var_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
    if accepts_var_kw:
        return fn(*args, **kwargs)
    filtered = {k: v for k, v in kwargs.items() if k in params}
    return fn(*args, **filtered)


def _serialize_optional_solver_result(obj: Any) -> dict[str, Any] | None:
    """Convert optional Loop IR / ROI solver dataclasses or dicts to JSON-safe summary dicts."""
    if obj is None:
        return None
    if isinstance(obj, Mapping):
        return dict(obj)
    to_summary = getattr(obj, "to_summary_dict", None)
    if callable(to_summary):
        summary = to_summary()
        if isinstance(summary, Mapping):
            return dict(summary)
    out: dict[str, Any] = {}
    for attr in (
        "power_net",
        "gnd_net",
        "power_drop_mv",
        "gnd_bounce_mv",
        "loop_drop_mv",
        "max_power_drop_mv",
        "max_gnd_bounce_mv",
        "max_loop_drop_mv",
        "worst_loop_drop_mv",
        "effective_v_min_v",
        "min_effective_voltage_v",
        "per_component_v_eff",
        "component_voltages",
        "roi_count",
        "dx_fine_mm",
        "coarse_max_drop_mv",
        "refined_max_drop_mv",
        "coarse_peak_j_a_per_mm2",
        "refined_peak_j_a_per_mm2",
        "correction_mv",
        "hotspots",
        "regions",
    ):
        val = getattr(obj, attr, None)
        if val is None:
            continue
        if isinstance(val, (int, float)):
            if math.isfinite(float(val)):
                out[attr] = _q0(float(val), 4)
        elif isinstance(val, (str, bool)):
            out[attr] = val
        elif isinstance(val, Mapping):
            clean_map: dict[str, Any] = {}
            for mk, mv in val.items():
                if isinstance(mv, (int, float)) and math.isfinite(float(mv)):
                    clean_map[str(mk)] = _q0(float(mv), 4)
                elif isinstance(mv, (str, bool)):
                    clean_map[str(mk)] = mv
                elif dataclasses.is_dataclass(mv):
                    clean_map[str(mk)] = dataclasses.asdict(mv)
            out[attr] = clean_map
        elif isinstance(val, (list, tuple)):
            items: list[Any] = []
            for el in val[:20]:
                if isinstance(el, Mapping):
                    items.append(dict(el))
                elif dataclasses.is_dataclass(el):
                    items.append(dataclasses.asdict(el))
                elif isinstance(el, (str, int, float, bool)):
                    items.append(el)
            out[attr] = items
    return out or None


def _extract_loop_drop_mv(loop_ir_result: Any) -> float | None:
    if loop_ir_result is None:
        return None
    if isinstance(loop_ir_result, Mapping):
        for key in ("loop_drop_mv", "max_loop_drop_mv", "worst_loop_drop_mv"):
            if loop_ir_result.get(key) is not None:
                return float(loop_ir_result[key])
        return None
    for attr in ("loop_drop_mv", "max_loop_drop_mv", "worst_loop_drop_mv"):
        val = getattr(loop_ir_result, attr, None)
        if val is not None:
            return float(val)
    return None


def _run_loop_ir_if_requested(
    board: BoardGeometry,
    target_net: str,
    *,
    ir_res: DcIr25DResult,
    ground_result: DcIr25DResult | None = None,
    source_refs: list[str],
    sink_refs: list[str],
    voltage_v: float,
    current_a: float,
    dx_mm: float,
    ambient_temp_c: float,
    gnd_net: str | None = None,
    intent: PowerIntent | None = None,
    sink_currents: dict[str, float] | None = None,
    sink_weights: dict[str, float] | None = None,
    max_grid_cells: int = DEFAULT_POWER_GRID_CELLS,
    refine_hotspots: bool = False,
    roi_dx_mm: float | None = None,
    adaptive_kwargs: Mapping[str, Any] | None = None,
    discretization=None,
) -> Any | None:
    """Invoke `@solver`'s `solve_loop_ir_from_board` if present, else compute a clean fallback."""
    loop_fn = _find_optional_solver_fn(
        ("eprjphys.solvers", "eprjphys.solvers.loop_ir", "eprjphys.solvers.dc_ir_25d"),
        "solve_loop_ir_from_board",
    )
    extra = dict(adaptive_kwargs or {})
    if refine_hotspots:
        extra["refine_hotspots"] = True
    if roi_dx_mm is not None:
        extra["roi_dx_mm"] = float(roi_dx_mm)
    resolved_gnd = gnd_net
    primary_loop_err: str | None = None
    if loop_fn is not None:
        try:
            return _call_with_supported_kwargs(
                loop_fn,
                board,
                target_net,
                gnd_net=gnd_net,
                intent=intent,
                _power_result=ir_res,
                _ground_result=ground_result,
                ambient_temp_c=ambient_temp_c,
                source_refs=source_refs,
                sink_refs=sink_refs,
                v_source=voltage_v,
                total_current_a=current_a,
                sink_currents=sink_currents,
                sink_weights=sink_weights,
                dx_mm=dx_mm,
                dy_mm=dx_mm,
                temp_c=ambient_temp_c,
                max_grid_cells=max_grid_cells,
                auto_coarsen=True,
                discretization=discretization,
                ignore_disconnected_sinks=True,
                **extra,
            )
        except Exception as exc:
            if ground_result is not None:
                raise
            primary_loop_err = str(exc).strip() or type(exc).__name__

    # Clean fallback before @solver's solve_loop_ir_from_board merges:
    # solve GND return plane from source_refs' GND pads (0V) to sink_refs' GND pads.
    power_drop_mv = float(ir_res.max_ir_drop_v) * 1.0e3
    if not resolved_gnd:
        rail = intent.get_rail(target_net) if intent is not None else None
        resolved_gnd = (rail and rail.return_gnd_net) or _detect_ground_net(board, intent)
    if not resolved_gnd:
        return {
            "power_net": target_net,
            "gnd_net": None,
            "status": "error",
            "gnd_return_open": True,
            "error": primary_loop_err or "No ground return net detected on board.",
            "power_drop_mv": _q0(power_drop_mv, PREC_MV),
            "gnd_bounce_mv": None,
            "loop_drop_mv": None,
            "min_effective_voltage_v": None,
        }

    gnd_pad_refs = {p.refdes for p in board.pads_on_net(resolved_gnd) if p.refdes}
    gnd_src = [r for r in source_refs if r in gnd_pad_refs]
    gnd_snk = [r for r in sink_refs if r in gnd_pad_refs and r not in gnd_src]
    if not gnd_src or not gnd_snk:
        missing_detail = (
            primary_loop_err
            or f"Missing GND return terminals on '{resolved_gnd}' "
            f"(sources={gnd_src}, sinks={gnd_snk})."
        )
        return {
            "power_net": target_net,
            "gnd_net": resolved_gnd,
            "status": "error",
            "gnd_return_open": True,
            "error": missing_detail,
            "power_drop_mv": _q0(power_drop_mv, PREC_MV),
            "gnd_bounce_mv": None,
            "loop_drop_mv": None,
            "min_effective_voltage_v": None,
        }

    try:
        gnd_ir = solve_dc_ir_from_board(
            board,
            resolved_gnd,
            source_refs=gnd_src,
            sink_refs=gnd_snk,
            v_source=0.0,
            total_current_a=current_a,
            dx_mm=dx_mm,
            dy_mm=dx_mm,
            temp_c=ambient_temp_c,
            top_n_hotspots=10,
            max_grid_cells=max_grid_cells,
            auto_coarsen=True,
            ignore_disconnected_sinks=True,
            **extra,
        )
        gnd_bounce_mv = float(gnd_ir.max_ir_drop_v) * 1.0e3
    except Exception as exc:
        fallback_err = str(exc).strip() or type(exc).__name__
        return {
            "power_net": target_net,
            "gnd_net": resolved_gnd,
            "status": "error",
            "gnd_return_open": True,
            "error": primary_loop_err or fallback_err,
            "degraded_reason": fallback_err,
            "power_drop_mv": _q0(power_drop_mv, PREC_MV),
            "gnd_bounce_mv": None,
            "loop_drop_mv": None,
            "min_effective_voltage_v": None,
        }

    loop_drop_mv = power_drop_mv + gnd_bounce_mv
    out_loop: dict[str, Any] = {
        "power_net": target_net,
        "gnd_net": resolved_gnd,
        "power_drop_mv": _q0(power_drop_mv, PREC_MV),
        "gnd_bounce_mv": _q0(gnd_bounce_mv, PREC_MV),
        "loop_drop_mv": _q0(loop_drop_mv, PREC_MV),
        "min_effective_voltage_v": _q0(voltage_v - math.copysign(loop_drop_mv * 1e-3, voltage_v), 5),
        "drop_basis": "separate_maxima",
    }
    if primary_loop_err:
        out_loop["degraded_reason"] = primary_loop_err
    return out_loop


def _run_roi_refinement_if_requested(
    board: BoardGeometry,
    target_net: str,
    *,
    ir_res: DcIr25DResult,
    source_refs: list[str],
    sink_refs: list[str],
    voltage_v: float,
    current_a: float,
    roi_dx_mm: float | None = None,
    ambient_temp_c: float = 25.0,
) -> Any | None:
    roi_fn = _find_optional_solver_fn(
        (
            "eprjphys.solvers",
            "eprjphys.solvers.roi_zoom",
            "eprjphys.solvers.dc_ir_25d",
            "eprjphys.solvers.roi_refinement",
        ),
        "solve_roi_refined_ir",
    )
    if roi_fn is None:
        return {
            "status": "unavailable",
            "degraded_reason": "solve_roi_refined_ir solver unavailable",
        }
    try:
        return _call_with_supported_kwargs(
            roi_fn,
            board,
            target_net,
            coarse_result=ir_res,
            source_refs=source_refs,
            sink_refs=sink_refs,
            v_source=voltage_v,
            total_current_a=current_a,
            dx_fine_mm=roi_dx_mm,
            roi_dx_mm=roi_dx_mm,
            temp_c=ambient_temp_c,
        )
    except Exception as exc:
        err_msg = str(exc).strip() or type(exc).__name__
        return {
            "status": "degraded",
            "error": err_msg,
            "degraded_reason": err_msg,
        }


# Arguments that every entry point hands to `run_board_analysis` unchanged.
RAIL_ARGUMENTS = (
    "net", "intent_path", "source_refs", "sink_refs", "voltage_v", "current_a",
    "sink_currents", "sink_weights", "device_powers_w",
)
SOLVE_ARGUMENTS = (
    "dx_mm", "coupled", "ambient_temp_c", "skip_return_path", "include_loop_gnd", "gnd_net",
    "roi_zoom", "roi_bc_mode", "calibrate_vias", "port_radius_mm", "roi_dx_mm",
    "stackup_preset", "top_n",
)
SCREENING_ARGUMENTS = (
    "analysis_mode", "max_ir_drop_mv", "drop_pct", "max_trace_rise_c", "max_via_rise_c",
    "max_density_a_mm2",
)


def forward_arguments(arguments: Mapping[str, Any], *names: str) -> dict[str, Any]:
    """Pick `names` from a caller's `locals()`. A missing name raises instead of being dropped."""
    return {name: arguments[name] for name in names}


@dataclass(slots=True)
class _SolveSettings:
    """Numerical settings shared by the DC and the coupled electro-thermal solver."""

    dx_mm: float
    top_n: int
    max_grid_cells: int
    ambient_temp_c: float
    roi_zoom: bool
    roi_dx_mm: float | None
    adaptive: dict[str, Any]
    discretization: BoardDiscretization | None
    grid_origin_mm: tuple[float, float] | None
    thermal_env: Any | None = None


def apply_device_thermal_overrides(
    intent: PowerIntent,
    overrides: Mapping[str, Mapping[str, Any]] | None,
) -> PowerIntent:
    """Return a copy of *intent* with unsaved per-device 2R/heatsink/package overrides merged."""
    if not overrides:
        return intent
    if not isinstance(overrides, Mapping):
        raise ValueError("device_thermal_overrides must be a mapping keyed by refdes.")
    from eprjphys.core.intent import DevicePowerIntent

    def _valid_float(val: Any, label: str, *, min_val: float, strict_gt: bool = False) -> float:
        if isinstance(val, bool) or not isinstance(val, (int, float)):
            raise ValueError(f"{label} must be a finite number.")
        fv = float(val)
        if not math.isfinite(fv) or (fv <= min_val if strict_gt else fv < min_val):
            op = ">" if strict_gt else ">="
            raise ValueError(f"{label} must be {op} {min_val}.")
        return fv

    by_ref = {d.refdes: d for d in intent.devices if d.refdes}
    ordered_refs = [d.refdes for d in intent.devices if d.refdes]
    for raw_ref, raw_spec in overrides.items():
        ref = str(raw_ref or "").strip()
        if not ref:
            raise ValueError("device_thermal_overrides keys must be non-empty refdes.")
        if not isinstance(raw_spec, Mapping):
            raise ValueError(f"device_thermal_overrides[{ref!r}] must be a mapping.")
        cur = by_ref.get(ref) or DevicePowerIntent(refdes=ref)
        updates: dict[str, Any] = {}
        for fkey in (
            "dissipation_w",
            "theta_ja_c_per_w",
            "theta_jb_c_per_w",
            "theta_jc_c_per_w",
            "heatsink_rth_c_per_w",
            "tj_max_c",
        ):
            if fkey in raw_spec and raw_spec[fkey] is not None:
                is_diss = fkey == "dissipation_w"
                updates[fkey] = _valid_float(
                    raw_spec[fkey],
                    f"device_thermal_overrides.{ref}.{fkey}",
                    min_val=0.0,
                    strict_gt=not is_diss,
                )
        for skey in ("package_family", "layer", "thermal_source", "thermal_basis"):
            if skey in raw_spec and raw_spec[skey] is not None:
                if not isinstance(raw_spec[skey], str):
                    raise ValueError(f"device_thermal_overrides.{ref}.{skey} must be a string.")
                sval = raw_spec[skey].strip()
                updates[skey] = sval or None
        if "footprint_size_mm" in raw_spec and raw_spec["footprint_size_mm"] is not None:
            fp = raw_spec["footprint_size_mm"]
            if not isinstance(fp, (list, tuple)) or len(fp) != 2:
                raise ValueError(
                    f"device_thermal_overrides.{ref}.footprint_size_mm must be [width, height]."
                )
            updates["footprint_size_mm"] = (
                _valid_float(fp[0], f"device_thermal_overrides.{ref}.footprint_size_mm[0]", min_val=0.0, strict_gt=True),
                _valid_float(fp[1], f"device_thermal_overrides.{ref}.footprint_size_mm[1]", min_val=0.0, strict_gt=True),
            )
        if raw_spec.get("thermal_model_source") is not None:
            if not isinstance(raw_spec["thermal_model_source"], str):
                raise ValueError(f"device_thermal_overrides.{ref}.thermal_model_source must be a string.")
            tms = raw_spec["thermal_model_source"].strip()
            if tms:
                updates["thermal_basis"] = tms
                updates.setdefault("thermal_source", "user")
        if "pad_heat_only" in raw_spec and raw_spec["pad_heat_only"] is not None:
            if not isinstance(raw_spec["pad_heat_only"], bool):
                raise ValueError(f"device_thermal_overrides.{ref}.pad_heat_only must be a boolean.")
            if raw_spec["pad_heat_only"] is True:
                updates.update(
                    theta_ja_c_per_w=None,
                    theta_jb_c_per_w=None,
                    theta_jc_c_per_w=None,
                    heatsink_rth_c_per_w=None,
                    tj_max_c=None,
                    package_family=None,
                    thermal_source="pad_flux",
                )
        if updates:
            by_ref[ref] = replace(cur, **updates)
            if ref not in ordered_refs:
                ordered_refs.append(ref)
    return replace(intent, devices=[by_ref[r] for r in ordered_refs])


def resolve_effective_thermal_env(
    intent: PowerIntent | None,
    *,
    thermal_env: Any | None = None,
    convection: str | None = None,
    airflow_m_per_s: float | None = None,
):
    """Merge `intent.thermal_env` with per-call thermal boundary overrides."""
    from eprjphys.core.intent import ThermalEnvironmentIntent

    base = (
        intent.thermal_env
        if intent is not None and getattr(intent, "thermal_env", None) is not None
        else ThermalEnvironmentIntent()
    )
    merged = base.to_compact_dict()
    if thermal_env is not None:
        ov = (
            thermal_env.to_compact_dict()
            if isinstance(thermal_env, ThermalEnvironmentIntent)
            else dict(thermal_env)
        )
        for k, v in ov.items():
            if v is not None:
                if k == "airflow" and "airflow_m_per_s" not in ov:
                    merged["airflow_m_per_s"] = v
                else:
                    merged[k] = v
    if convection is not None:
        merged["convection"] = convection
    if airflow_m_per_s is not None:
        merged["airflow_m_per_s"] = float(airflow_m_per_s)
        if convection is None and merged.get("convection") != "forced":
            merged["convection"] = "forced"
    return ThermalEnvironmentIntent.from_dict(merged) or ThermalEnvironmentIntent()


def build_shared_thermal_materials(
    board: BoardGeometry,
    env: Any,
    *,
    ambient_temp_c: float = 25.0,
    char_length_override_m: float | None = None,
):
    """Construct `ThermalMaterialProps` via `thermal_25d.build_thermal_material_props` (or fallback)."""
    import eprjphys.solvers.thermal_25d as th25d

    mode = str(getattr(env, "convection", "horizontal") or "horizontal").strip().lower()
    speed = getattr(env, "airflow_m_per_s", None) if mode == "forced" else None
    airflow_side = getattr(env, "airflow_side", "both") if mode == "forced" else "both"
    char_len_mm = (
        char_length_override_m * 1.0e3
        if char_length_override_m is not None
        else getattr(env, "airflow_char_length_mm", None)
    )
    h_top = getattr(env, "h_conv_top_w_per_m2k", None)
    h_bot = getattr(env, "h_conv_bottom_w_per_m2k", None)
    radiation = bool(getattr(env, "radiation", True))
    emissivity = float(getattr(env, "emissivity", 0.85))
    small_board = bool(getattr(env, "small_board_convection", True))

    builder = getattr(th25d, "build_thermal_material_props", None)
    if callable(builder):
        sig = inspect.signature(builder).parameters
        cand_kwargs: dict[str, Any] = {
            "board": board,
            "ambient_temp_c": ambient_temp_c,
            "convection": mode,
            "convection_mode": mode,
            "airflow_m_per_s": speed,
            "airflow": speed,
            "airflow_side": airflow_side,
            "airflow_char_length_mm": char_len_mm if mode == "forced" or char_length_override_m is not None else None,
            "convection_char_length_m": (
                char_len_mm * 1.0e-3
                if char_len_mm is not None and (mode == "forced" or char_length_override_m is not None)
                else None
            ),
            "h_conv_top_w_per_m2k": h_top,
            "h_conv_bottom_w_per_m2k": h_bot,
            "radiation": radiation,
            "include_radiation": radiation,
            "emissivity": emissivity,
            "small_board_convection": small_board,
            "edge_cooling": bool(getattr(env, "edge_cooling", True)),
        }
        accepts_kw = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in sig.values())
        call_kw = cand_kwargs if accepts_kw else {k: v for k, v in cand_kwargs.items() if k in sig}
        mats = builder(**call_kw)
        if board is not None and getattr(mats, "coating_top_m2k_per_w", 0) == 0 and getattr(
            mats, "coating_bottom_m2k_per_w", 0
        ) == 0:
            mats = mats.with_coatings(board)
        return mats

    base = th25d.default_thermal_material_props()
    if mode == "constant":
        mats = replace(
            base,
            use_temp_dependent_convection=False,
            small_board_convection=False,
            h_conv_top_w_per_m2k=float(h_top) if h_top is not None else base.h_conv_top_w_per_m2k,
            h_conv_bottom_w_per_m2k=(
                float(h_bot) if h_bot is not None else base.h_conv_bottom_w_per_m2k
            ),
            include_radiation=radiation,
            emissivity=emissivity,
        )
    else:
        char_len_m = (
            char_len_mm * 1.0e-3
            if char_len_mm is not None and (mode == "forced" or char_length_override_m is not None)
            else None
        )
        mats = replace(
            base,
            use_temp_dependent_convection=mode != "forced",
            small_board_convection=small_board,
            convection_orientation="vertical" if mode == "vertical" else "horizontal",
            convection_char_length_m=char_len_m,
            airflow_m_per_s=float(speed if speed is not None else 1.0) if mode == "forced" else None,
            airflow_side=airflow_side,
            forced_h_conv_top_override_w_per_m2k=float(h_top) if mode == "forced" and h_top is not None else None,
            forced_h_conv_bottom_override_w_per_m2k=float(h_bot) if mode == "forced" and h_bot is not None else None,
            include_radiation=radiation,
            emissivity=emissivity,
        )
    return mats.with_coatings(board) if board is not None else mats


@dataclass(slots=True)
class _RailLoad:
    """Resolved terminals and excitation of the rail under analysis."""

    net: str
    source_refs: list[str]
    sink_refs: list[str]
    voltage_v: float
    current_a: float
    sink_currents: dict[str, float]
    sink_weights: dict[str, float]
    device_powers_w: dict[str, float]


def _resolve_analysis_intent(
    board: BoardGeometry,
    path: Path | None,
    intent: PowerIntent | None,
    *,
    net: str | None,
    has_explicit_endpoints: bool,
) -> PowerIntent:
    """Draft only what the declared intent leaves open for this rail."""
    if intent is None:
        return _draft_intent(board, path)
    if has_explicit_endpoints and (net is not None or intent.rails):
        return intent
    target_rail = intent.get_rail(net) if net else None
    if not intent.rails or (net and target_rail is None):
        draft = _draft_intent(board, path)
        return replace(intent, rails=[r for r in draft.rails if net is None or r.net == net])
    candidates = [target_rail] if target_rail is not None else intent.rails
    if any(not r.confirmed and (not r.source_refs or not r.load_refs) for r in candidates):
        return complete_rail_roles(intent, _draft_intent(board, path))
    return intent


def _resolve_sink_distribution(
    declared_currents: dict[str, float],
    declared_weights: dict[str, float],
    *,
    sink_refs: Sequence[str],
    current_a: float | None,
    sink_currents: Mapping[str, float] | None,
    sink_weights: Mapping[str, float] | None,
) -> tuple[dict[str, float], dict[str, float]]:
    if sink_currents is not None or sink_weights is not None:
        # An explicit distribution replaces the file's distribution as a unit. An inherited
        # absolute current would otherwise silently override newly supplied weights.
        return _clean_float_map(sink_currents), _clean_float_map(sink_weights)
    if current_a is not None and declared_currents and set(sink_refs) <= declared_currents.keys():
        total = sum(declared_currents.values())
        if total <= 0:
            raise ValueError("Cannot scale an empty intent current distribution.")
        return {ref: val * current_a / total for ref, val in declared_currents.items()}, {}
    return declared_currents, declared_weights


def _shared_grid(
    board: BoardGeometry, net: str, settings: _SolveSettings, *, coupled: bool
) -> BoardDiscretization | None:
    """Check a caller-supplied grid and select this rail's part of a cached one."""
    grid = settings.discretization
    if settings.grid_origin_mm is not None and (coupled or grid is not None):
        raise ValueError("A shared thermal or prebuilt grid already sets the sampling positions.")
    if isinstance(grid, CachedDiscretization):
        if (settings.dx_mm, settings.max_grid_cells) != (
            grid.requested_dx_mm, grid.max_grid_cells
        ):
            raise ValueError("Incompatible analysis grid budget or spacing.")
        grid.check_board(board)
        return grid.power_grid(net, coupled)
    return grid


def _solve_rail(
    board: BoardGeometry,
    load: _RailLoad,
    settings: _SolveSettings,
    *,
    intent: PowerIntent,
    coupled: bool,
    include_loop_gnd: bool = False,
    gnd_net: str | None = None,
) -> tuple[DcIr25DResult, CoupledElectroThermal25DResult | None, ViaCheckReport]:
    """Run the DC solve, or the coupled electro-thermal solve, for one resolved rail."""
    dc_sig = inspect.signature(solve_dc_ir_from_board).parameters
    solver = solve_coupled_electro_thermal_from_board if coupled else solve_dc_ir_from_board
    accepted = inspect.signature(solver).parameters

    weighted_sinks: list[TerminalSpec] | None = None
    if (load.sink_currents or load.sink_weights) and not (
        "sink_currents" in dc_sig or "sink_weights" in dc_sig
    ):
        weighted_sinks = _build_weighted_sink_terminals(
            board,
            load.net,
            load.sink_refs,
            load.current_a,
            sink_currents=load.sink_currents or None,
            sink_weights=load.sink_weights or None,
        )
    grid = _shared_grid(board, load.net, settings, coupled=coupled)

    kwargs: dict[str, Any] = {
        "source_refs": load.source_refs,
        "sink_refs": [] if weighted_sinks is not None else load.sink_refs,
        "sinks": weighted_sinks,
        "v_source": load.voltage_v,
        "total_current_a": load.current_a,
        "dx_mm": settings.dx_mm,
        "dy_mm": settings.dx_mm,
        "top_n_hotspots": settings.top_n,
        "max_grid_cells": settings.max_grid_cells,
        # An explicit lattice has already resolved any coarsening. The core solver
        # rejects re-coarsening because it would invalidate the cached topology.
        "auto_coarsen": grid is None,
        "discretization": grid,
        "ignore_disconnected_sinks": True,
        **settings.adaptive,
    }
    if load.sink_currents and "sink_currents" in accepted:
        kwargs["sink_currents"] = load.sink_currents
    if load.sink_weights and "sink_weights" in accepted:
        kwargs["sink_weights"] = load.sink_weights
    if settings.roi_zoom and "refine_hotspots" in accepted:
        kwargs["refine_hotspots"] = True
    if settings.roi_dx_mm is not None and "roi_dx_mm" in accepted:
        kwargs["roi_dx_mm"] = float(settings.roi_dx_mm)

    if coupled:
        if include_loop_gnd:
            kwargs.update(include_loop_gnd=True, gnd_net=gnd_net)
        takes_powers = "device_powers" in accepted
        kwargs["ambient_temp_c"] = settings.ambient_temp_c
        kwargs["heat_sources"] = (
            () if takes_powers else _build_device_heat_sources(board, load.device_powers_w)
        )
        if load.device_powers_w and takes_powers:
            kwargs["device_powers"] = load.device_powers_w
        if "intent" in accepted:
            kwargs["intent"] = intent
        if settings.thermal_env is not None:
            eff_env = settings.thermal_env
            if "materials" in accepted:
                kwargs["materials"] = build_shared_thermal_materials(
                    board, eff_env, ambient_temp_c=settings.ambient_temp_c
                )
            if "edge_cooling" in accepted:
                kwargs["edge_cooling"] = bool(eff_env.edge_cooling)
            elif "include_board_outline" in accepted:
                kwargs["include_board_outline"] = bool(eff_env.edge_cooling)
            if "include_connector_sinks" in accepted:
                kwargs["include_connector_sinks"] = bool(eff_env.connector_cooling)
            if "connector_cooling" in accepted:
                kwargs["connector_cooling"] = bool(eff_env.connector_cooling)
            if eff_env.connector_conductance_w_per_k and "connector_conductance_w_per_k" in accepted:
                kwargs["connector_conductance_w_per_k"] = dict(
                    eff_env.connector_conductance_w_per_k
                )
        result = _call_with_supported_kwargs(solver, board, load.net, **kwargs)
        return result.final_ir_result, result, result.via_check

    kwargs["temp_c"] = settings.ambient_temp_c
    if settings.grid_origin_mm is not None:
        kwargs["grid_origin_mm"] = settings.grid_origin_mm
    ir_result = _call_with_supported_kwargs(solver, board, load.net, **kwargs)
    return ir_result, None, check_via_currents(
        ir_result.via_currents, ambient_temp_c=settings.ambient_temp_c, top_n=settings.top_n
    )


def _track_board_study(
    board: BoardGeometry, ir_result: DcIr25DResult, started_ns: int, **options: Any
) -> None:
    with contextlib.suppress(Exception):
        from eprjphys.core.telemetry import bucket_count, bucket_rss_mb, get_telemetry_tracker

        get_telemetry_tracker().track(
            "solver.study",
            surface="solver",
            properties={
                "study": "board_analysis",
                "solver_backend": str(getattr(ir_result, "solver_backend", "") or "fem_25d"),
                **options,
                "layers_bucket": bucket_count(len(board.layers)),
                "nets_bucket": bucket_count(len(board.nets)),
                "peak_rss_mb_bucket": bucket_rss_mb(),
            },
            duration_ms=max(0.0, (time.perf_counter_ns() - started_ns) / 1_000_000.0),
            status="ok",
        )


def run_board_analysis(
    board_or_path: BoardGeometry | Path | str,
    *,
    discretization: BoardDiscretization | None = None,
    dc_grid_origin_mm: tuple[float, float] | None = None,
    net: str | None = None,
    intent: PowerIntent | None = None,
    intent_path: Path | None = None,
    source_refs: list[str] | None = None,
    sink_refs: list[str] | None = None,
    voltage_v: float | None = None,
    current_a: float | None = None,
    sink_currents: Mapping[str, float] | None = None,
    sink_weights: Mapping[str, float] | None = None,
    device_powers_w: Mapping[str, float] | None = None,
    dx_mm: float = 0.5,
    coupled: bool = False,
    ambient_temp_c: float | None = None,
    skip_return_path: bool = False,
    top_n: int = 10,
    max_grid_cells: int = DEFAULT_POWER_GRID_CELLS,
    include_loop_gnd: bool = False,
    gnd_net: str | None = None,
    roi_zoom: bool = False,
    roi_bc_mode: str = "flux_matched",
    calibrate_vias: bool = False,
    port_radius_mm: float | None = None,
    roi_dx_mm: float | None = None,
    stackup_preset: str | None = None,
    force_refresh: bool = False,
    analysis_mode: str = "auto",
    max_ir_drop_mv: float | None = None,
    drop_pct: float | None = None,
    max_trace_rise_c: float | None = None,
    max_via_rise_c: float | None = None,
    max_density_a_mm2: float | None = None,
    dc_plan: DCPrecheck | None = None,
    convection: str | None = None,
    airflow_m_per_s: float | None = None,
    thermal_env: Any | None = None,
    device_thermal_overrides: Mapping[str, Mapping[str, Any]] | None = None,
) -> BoardAnalysisBundle:
    """Run deterministic 2.5D DC IR + Via + optional Thermal / Return-Path / Loop / ROI analysis."""
    started_ns = time.perf_counter_ns()
    # 1. Inputs: grid budget, board, intent, stack-up and rail terminals.
    envelope_max_grid_cells = max_grid_cells
    budget = current_performance_budget()
    if budget is not None and max_grid_cells == DEFAULT_POWER_GRID_CELLS:
        max_grid_cells = max(max_grid_cells, budget.max_grid_cells)
    board = _ensure_board(board_or_path, force_refresh=force_refresh)
    if (
        budget is not None
        and envelope_max_grid_cells == DEFAULT_POWER_GRID_CELLS
        and len(board.copper_layers()) >= 6
    ):
        envelope_max_grid_cells = min(envelope_max_grid_cells, 12_000)
    supplied_intent = intent
    if supplied_intent is None and intent_path is not None:
        supplied_intent, _ = _safe_load_power_intent(intent_path)
    resolved_intent = _resolve_analysis_intent(
        board,
        None if isinstance(board_or_path, BoardGeometry) else Path(board_or_path),
        supplied_intent,
        net=net,
        has_explicit_endpoints=bool(source_refs) and bool(sink_refs),
    )
    if device_thermal_overrides:
        resolved_intent = apply_device_thermal_overrides(resolved_intent, device_thermal_overrides)
    # Use the same natural convection default as the full-board thermal study.
    eff_thermal_env = (
        resolve_effective_thermal_env(
            resolved_intent,
            thermal_env=thermal_env,
            convection=convection,
            airflow_m_per_s=airflow_m_per_s,
        )
        if coupled
        else None
    )
    requested_temp = ambient_temp_c
    if ambient_temp_c is None:
        ambient_temp_c = resolved_intent.ambient_temp_c
    effective_preset = stackup_preset or resolved_intent.stackup_preset
    source_board = board
    if effective_preset:
        board = apply_stackup_preset(board, effective_preset)

    target_net, srcs, snks, v_src, _ = resolve_rail_inputs(
        board,
        net=net,
        intent=resolved_intent,
        source_refs=source_refs,
        sink_refs=sink_refs,
        voltage_v=voltage_v,
        current_a=current_a,
    )
    intent_currents, intent_weights, intent_powers, _ = _extract_intent_extras(
        resolved_intent, target_net, intent_path=intent_path
    )
    declared_currents, eff_sink_weights = _resolve_sink_distribution(
        intent_currents,
        intent_weights,
        sink_refs=snks,
        current_a=current_a,
        sink_currents=sink_currents,
        sink_weights=sink_weights,
    )
    device_powers = dict(intent_powers)
    if device_powers_w:
        device_powers.update(_clean_float_map(device_powers_w))
    if device_thermal_overrides:
        for raw_ref, raw_spec in device_thermal_overrides.items():
            ref = str(raw_ref or "").strip()
            if ref and isinstance(raw_spec, Mapping) and "dissipation_w" in raw_spec and raw_spec["dissipation_w"] is not None:
                pw = float(raw_spec["dissipation_w"])
                if pw <= 0.0:
                    device_powers.pop(ref, None)
                else:
                    device_powers[ref] = pw

    # 2. Plan: excitation, screening limits and the deferred safe-current request.
    if drop_pct is not None:
        drop_pct = screening_options({"drop_pct": drop_pct})["drop_pct"]
    target_rail = resolved_intent.get_rail(target_net)
    plan = dc_plan or resolve_precheck(
        target_rail,
        voltage_v=v_src,
        current_a=current_a,
        sink_currents=declared_currents,
        sink_weights=eff_sink_weights,
        temp_c=ambient_temp_c,
        voltage_override=voltage_v is not None,
        source_refs=srcs,
        sink_refs=snks,
        sink_override=bool(sink_refs),
        source_override=bool(source_refs),
        loads_override=sink_currents is not None or sink_weights is not None,
        mode=analysis_mode,
        budget_mv=max_ir_drop_mv,
        warn_pct=drop_pct,
    )
    policy = EnvelopePolicy.from_options(
        resolved_intent.analysis.get("safe_current_envelope") or {},
        {
            "max_trace_rise_c": max_trace_rise_c,
            "max_via_rise_c": max_via_rise_c,
            "max_density_a_mm2": max_density_a_mm2,
        },
    )
    request = envelope_spec(
        board,
        target_rail,
        plan,
        net=target_net,
        source_refs=srcs,
        sink_refs=snks,
        sink_currents=declared_currents,
        sink_weights=eff_sink_weights,
        policy=policy,
        dx_mm=dx_mm,
        nominal_currents=nominal_loads(resolved_intent.analysis, target_net),
        max_grid_cells=envelope_max_grid_cells,
        include_loop_gnd=include_loop_gnd,
        gnd_net=gnd_net,
    )
    load = _RailLoad(
        net=target_net,
        source_refs=srcs,
        sink_refs=snks,
        voltage_v=v_src,
        current_a=plan.excitation_a,
        sink_currents=plan.scaled_currents(declared_currents),
        sink_weights=eff_sink_weights,
        device_powers_w=device_powers,
    )
    if discretization is None and dc_grid_origin_mm is None:
        discretization = CachedDiscretization(board, dx_mm, max_grid_cells)
    shared = discretization if isinstance(discretization, CachedDiscretization) else None
    settings = _SolveSettings(
        dx_mm=dx_mm,
        top_n=top_n,
        max_grid_cells=max_grid_cells,
        ambient_temp_c=ambient_temp_c,
        roi_zoom=roi_zoom or roi_bc_mode == "schur",
        roi_dx_mm=roi_dx_mm,
        adaptive=dc_options(roi_bc_mode, calibrate_vias, port_radius_mm),
        discretization=discretization,
        grid_origin_mm=dc_grid_origin_mm,
        thermal_env=eff_thermal_env,
    )

    # 3. Solve: the rail itself, then the optional return-path, loop and ROI studies.
    ir_res, coupled_res, via_rep = _solve_rail(
        board, load, settings, intent=resolved_intent, coupled=coupled,
        include_loop_gnd=include_loop_gnd, gnd_net=gnd_net,
    )
    rp_rep = None if skip_return_path else scan_board_return_paths(board)
    loop_res = None
    if include_loop_gnd:
        loop_res = _run_loop_ir_if_requested(
            board,
            target_net,
            ir_res=ir_res,
            source_refs=srcs,
            sink_refs=snks,
            voltage_v=v_src,
            current_a=load.current_a,
            dx_mm=dx_mm,
            ambient_temp_c=ambient_temp_c,
            gnd_net=getattr(coupled_res, "return_net", None) or gnd_net,
            ground_result=getattr(coupled_res, "ground_ir_result", None),
            intent=resolved_intent,
            sink_currents=load.sink_currents or None,
            sink_weights=load.sink_weights or None,
            max_grid_cells=max_grid_cells,
            refine_hotspots=settings.roi_zoom,
            roi_dx_mm=roi_dx_mm,
            adaptive_kwargs=settings.adaptive,
            discretization=shared,
        )
    roi_res = None
    if settings.roi_zoom:
        roi_res = getattr(ir_res, "roi_refinement", None)
        if roi_res is None:
            roi_res = _run_roi_refinement_if_requested(
                board,
                target_net,
                ir_res=ir_res,
                source_refs=srcs,
                sink_refs=snks,
                voltage_v=v_src,
                current_a=load.current_a,
                roi_dx_mm=roi_dx_mm,
                ambient_temp_c=ambient_temp_c,
            )
    _track_board_study(
        board,
        ir_res,
        started_ns,
        coupled=bool(coupled),
        roi_zoom=bool(settings.roi_zoom),
        include_loop_gnd=bool(include_loop_gnd),
        skip_return_path=bool(skip_return_path),
        analysis_mode=str(analysis_mode or "auto"),
    )

    # 4. Result.
    return BoardAnalysisBundle(
        board=board,
        target_net=target_net,
        source_refs=srcs,
        sink_refs=snks,
        voltage_v=v_src,
        current_a=load.current_a,
        ir_result=ir_res,
        coupled_result=coupled_res,
        via_report=via_rep,
        return_path_report=rp_rep,
        sink_currents=load.sink_currents or None,
        sink_weights=load.sink_weights or None,
        device_powers_w=device_powers or None,
        loop_ir_result=loop_res,
        roi_result=roi_res,
        layout_intent=resolved_intent,
        source_board=source_board if effective_preset else None,
        input_sources=rail_origins(
            supplied_intent or resolved_intent, target_net, srcs, snks,
            dict(net=net, voltage_v=voltage_v, current_a=current_a, source_refs=source_refs,
                 sink_refs=sink_refs, sink_currents=sink_currents, sink_weights=sink_weights,
                 ambient_temp_c=requested_temp, stackup_preset=stackup_preset),
            from_file=intent_path is not None,
        ),
        envelope_request=request,
        _grid=shared,
        precheck=plan.result(
            coupled_res.cold_dc if coupled_res else dc_reference(ir_res), coupled=coupled
        ),
    )


analyze_board = run_board_analysis


def run_analyze_with_thermal_overrides(
    board_path: Path,
    *,
    net: str | None = None,
    intent_path: Path | None = None,
    source_refs: list[str] | None = None,
    sink_refs: list[str] | None = None,
    voltage_v: float | None = None,
    current_a: float | None = None,
    sink_currents: Mapping[str, float] | None = None,
    sink_weights: Mapping[str, float] | None = None,
    device_powers_w: Mapping[str, float] | None = None,
    dx_mm: float = 0.5,
    coupled: bool = False,
    ambient_temp_c: float | None = None,
    convection: str | None = None,
    airflow_m_per_s: float | None = None,
    thermal_env: Any | None = None,
    device_thermal_overrides: Mapping[str, Mapping[str, Any]] | None = None,
    skip_return_path: bool = False,
    include_loop_gnd: bool = False,
    gnd_net: str | None = None,
    roi_zoom: bool = False,
    roi_bc_mode: str = "flux_matched",
    calibrate_vias: bool = False,
    port_radius_mm: float | None = None,
    roi_dx_mm: float | None = None,
    stackup_preset: str | None = None,
    top_n: int = 10,
    out_json: Path | None = None,
    pretty: bool = False,
    analysis_mode: str = "auto",
    max_ir_drop_mv: float | None = None,
    drop_pct: float | None = None,
    max_trace_rise_c: float | None = None,
    max_via_rise_c: float | None = None,
    max_density_a_mm2: float | None = None,
    surface: str = "cli",
) -> dict[str, Any]:
    """Run `run_board_analysis` + compact serialization with thermal BC & device overrides."""
    from eprjphys.orchestration.common import _seal_pipeline_dict, _write_json_result
    from eprjphys.orchestration.comparison import _trial_conditions
    from eprjphys.orchestration.summaries import bundle_to_compact_dict
    from eprjphys.patching.models import PatchKind, widening_disabled
    from eprjphys.pipeline import run_layout_audit

    bundle = run_board_analysis(
        board_path,
        **forward_arguments(
            locals(), *RAIL_ARGUMENTS, *SOLVE_ARGUMENTS, *SCREENING_ARGUMENTS
        ),
        convection=convection,
        airflow_m_per_s=airflow_m_per_s,
        thermal_env=thermal_env,
        device_thermal_overrides=device_thermal_overrides,
    )
    summary = bundle_to_compact_dict(bundle, top_n=top_n)
    if surface == "mcp":
        from eprjphys.patching.semantic_candidates import link_hotspots

        summary.update(_trial_conditions(bundle, dx_mm, kind="baseline_diagnosis"))
        summary["editable_targets"] = link_hotspots(
            bundle.board, bundle.target_net, summary.get("top_hotspots", []), bundle.ir_result
        )
        if not widening_disabled(PatchKind.WIDEN_TRACE):
            summary["editable_candidates_hint"] = (
                "Nearby objects only. Width ranges are trial inputs, "
                "pending clearance and re-solve."
            )
    summary["layout_audit"] = run_layout_audit(bundle.board, bundle.layout_intent, top_n=top_n)
    summary = _seal_pipeline_dict(summary, surface)
    return _write_json_result(summary, out_json, pretty=pretty)
