"""Multi-rail PDN solver: per-rail PWR + GND return loop IR-drop with shared thermal grid."""

from __future__ import annotations

import math
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, field

import numpy as np

from eprjphys.core.intent import DevicePowerIntent
from eprjphys.core.ir import BoardGeometry
from eprjphys.core.telemetry import get_telemetry_tracker
from eprjphys.solvers.dc_ir_25d import DcIr25DResult
from eprjphys.solvers.mesh_25d import BoardDiscretization
from eprjphys.solvers.mesh_geometry import board_layer_z_positions_mm
from eprjphys.solvers.pdn_activity import LoopEnvelope, RailActivity
from eprjphys.solvers.pdn_coupling import CouplingStatus, solve_feedback
from eprjphys.solvers.pdn_network import (
    Bridge,
    BridgeResult,
    LdoSpec,
    NetworkSolution,
    PdnNetwork,
    RailSolveSpec,
    validate_specs,
)
from eprjphys.solvers.thermal_25d import (
    CachedThermalModel,
    HeatSourceSpec,
    Thermal25DResult,
    ThermalLayerSpec,
    ThermalMaterialProps,
    ThermalViaSpec,
    extract_stackup_layer_thermal_k,
)
from eprjphys.solvers.via_check import ViaCheckReport, check_via_currents

_DEFAULT_DEVICE_FOOTPRINT_MM: float = 2.0


@dataclass(slots=True)
class RailLoopResult:
    """Per-rail PWR + GND return-path loop result.

    The ground field is shared. Its voltage and signed via currents are mirrored for
    compatibility. Other source returns may float relative to the reference contact.
    Margin and activity statistics use paired load ports, never unrelated field maxima.
    """

    net: str
    rail_result: DcIr25DResult
    via_report: ViaCheckReport
    gnd_result: DcIr25DResult | None
    loop_ir_drop_v: float
    passed: bool
    gnd_skipped_reason: str | None = None
    budget_mv: float = 50.0
    gnd_via_report: ViaCheckReport | None = None
    component_ground_contributions_mv: dict[str, dict[str, float]] = field(default_factory=dict)
    component_loop_envelope: dict[str, LoopEnvelope] = field(default_factory=dict)
    component_ground_bias_mv: dict[str, float] = field(default_factory=dict)
    peak_temp_c: float | None = None
    peak_temp_rise_c: float | None = None

    @property
    def worst_component_loop_margin_mv(self) -> dict[str, float]:
        return {
            ref: self.budget_mv - e.worst_mv
            for ref, e in self.component_loop_envelope.items()
            if e.worst_mv is not None
        }

    @property
    def component_loop_margin_mv(self) -> dict[str, float]:
        """Signed headroom only where both feed and return share the same load."""
        if self.gnd_result is None:
            return {}
        ground = self.gnd_result.component_ir_drops_mv
        sgn = -1.0 if self.rail_result.reference_voltage_v < 0.0 else 1.0
        return {
            ref: self.budget_mv - drop - sgn * ground[ref]
            for ref, drop in self.rail_result.component_ir_drops_mv.items()
            if ref in ground
            and (not self.component_loop_envelope or ref in self.component_loop_envelope)
        }


@dataclass(slots=True)
class MultiRailPdnResult:
    """Aggregate multi-rail PDN solution with an optional unified board temperature field.

    `worst_rail_net` is the rail with the highest loop IR-drop budget utilization
    (`loop_ir_drop_v / max_ir_drop_mv`), which is not necessarily the rail with the largest
    absolute drop (`peak_loop_ir_drop_v`).
    """

    board_name: str
    rail_results: list[RailLoopResult]
    ground_net: str | None
    thermal_result: Thermal25DResult | None
    total_joule_power_w: float
    total_device_power_w: float
    peak_loop_ir_drop_v: float
    worst_rail_net: str | None
    peak_temp_c: float | None
    peak_temp_rise_c: float | None
    net_results: dict[str, DcIr25DResult] = field(default_factory=dict)
    bridge_results: dict[str, BridgeResult] = field(default_factory=dict)
    net_via_reports: dict[str, ViaCheckReport] = field(default_factory=dict)
    worst_via_current_a: dict[str, dict[str, float]] = field(default_factory=dict)
    schur_size: int = 0
    schur_residual: float = 0.0
    coupling: CouplingStatus | None = None
    converter_losses: list[dict] = field(default_factory=list)

    @property
    def board_peak_temp_c(self) -> float | None:
        return self.peak_temp_c

    @property
    def converged(self) -> bool | None:
        return self.coupling.converged if self.coupling else None

    @property
    def iterations(self) -> int:
        return len(self.coupling.trace) if self.coupling else 0

    @property
    def thermal_runaway_risk(self) -> bool:
        return bool(self.coupling and self.coupling.thermal_runaway_risk)

    @property
    def jacobian_spectral_radius(self) -> float | None:
        return self.coupling.jacobian_spectral_radius if self.coupling else None


def _copper_layer_names(board: BoardGeometry) -> list[str]:
    return [layer.name for layer in board.copper_layers()]


def device_intents_to_heat_sources(
    board: BoardGeometry,
    devices: Sequence[DevicePowerIntent],
    *,
    default_footprint_mm: float = _DEFAULT_DEVICE_FOOTPRINT_MM,
    strict: bool = False,
) -> list[HeatSourceSpec]:
    """Map `dissipation_w > 0` device intents to JEDEC 2R / surface heat sources on the board.

    Preserves full 2R thermal network parameters (`theta_jb_c_per_w`, `theta_jc_c_per_w`,
    `heatsink_rth_c_per_w`, `tj_max_c`, `theta_ja_c_per_w`, `epad_region`, `body_area_mm2`, and
    `package_family` / footprint template auto-matching). When neither `footprint_size_mm` nor a
    package template is matched, uses the exact pad bounding box (or a `default_footprint_mm`
    square at the component origin when padless).
    """
    from eprjphys.core.thermal_packages import get_package_template, match_package_template
    from eprjphys.solvers.thermal_25d import (
        estimate_epad_via_wick_interconnect,
        extract_typed_pad_contacts,
        merge_interconnect_config,
    )
    from eprjphys.solvers.thermal_contact_overlap import (
        contact_pads as _contact_pads,
    )
    from eprjphys.solvers.thermal_contact_overlap import (
        detect_epad_pad as _detect_epad_pad,
    )
    from eprjphys.solvers.thermal_contact_overlap import (
        pad_contact_wkb_hex as _pad_contact_wkb_hex,
    )

    if default_footprint_mm <= 0.0:
        raise ValueError("default_footprint_mm must be positive.")
    copper_names = _copper_layer_names(board)
    if not copper_names:
        raise ValueError("BoardGeometry has no copper layers in stackup.")
    copper_set = set(copper_names)

    sources: list[HeatSourceSpec] = []
    for dev in devices:
        power = dev.dissipation_w
        if power is None or not math.isfinite(power) or power <= 0.0:
            continue
        pads = [p for p in board.pads if p.refdes == dev.refdes and p.is_conductive]
        comp = next((c for c in board.components if c.refdes == dev.refdes), None)
        if not pads and comp is None:
            if strict:
                raise ValueError(f"Device {dev.refdes!r} has no pads or component on the board.")
            continue

        if dev.layer and dev.layer in copper_set:
            layer = dev.layer
        elif pads:
            layer_counts = Counter(p.layer for p in pads if p.layer in copper_set)
            if layer_counts:
                layer = min(
                    layer_counts,
                    key=lambda name: (-layer_counts[name], copper_names.index(name)),
                )
            elif comp is not None and comp.layer in copper_set:
                layer = comp.layer
            else:
                layer = copper_names[0]
        else:
            assert comp is not None
            layer = comp.layer if comp.layer in copper_set else copper_names[0]

        layer_pads = _contact_pads(pads, layer, copper_names)
        epad_pad = _detect_epad_pad(layer_pads, comp) if layer_pads else None
        fp_str = (comp.footprint_name or comp.footprint or "").strip() if comp is not None else ""

        template = None
        if dev.package_family and dev.package_family.strip():
            try:
                template = get_package_template(dev.package_family.strip())
            except KeyError:
                template = match_package_template(
                    dev.package_family.strip(),
                    pad_count=len(layer_pads) if layer_pads else None,
                    has_large_center_pad=epad_pad is not None,
                )
        if template is None and fp_str:
            template = match_package_template(
                fp_str,
                pad_count=len(layer_pads) if layer_pads else None,
                has_large_center_pad=epad_pad is not None,
            )

        is_pad_flux = getattr(dev, "thermal_source", None) == "pad_flux"
        theta_jb = None if is_pad_flux else dev.theta_jb_c_per_w
        theta_jc = None if is_pad_flux else dev.theta_jc_c_per_w
        heatsink_rth = None if is_pad_flux else dev.heatsink_rth_c_per_w
        tj_max = None if is_pad_flux else dev.tj_max_c
        theta_ja = None if is_pad_flux else dev.theta_ja_c_per_w
        body_area_mm2: float | None = None

        if template is not None and not is_pad_flux:
            if theta_jb is None:
                theta_jb = float(template.theta_jb_c_per_w)
            if theta_jc is None:
                theta_jc = float(template.theta_jc_top_c_per_w)
            if tj_max is None:
                tj_max = float(template.default_tj_max_c)
            bl_mm, bw_mm = float(template.body_size_mm[0]), float(template.body_size_mm[1])
            h_pkg_mm = min(1.5, 0.35 * math.sqrt(max(bl_mm * bw_mm, 1.0)))
            body_area_mm2 = float(bl_mm * bw_mm + 2.0 * (bl_mm + bw_mm) * h_pkg_mm)

        fp_size = dev.footprint_size_mm
        if fp_size is not None and fp_size[0] > 0.0 and fp_size[1] > 0.0:
            if comp is not None:
                cx, cy = float(comp.x_mm), float(comp.y_mm)
            else:
                cx = sum(p.x_mm for p in pads) / len(pads)
                cy = sum(p.y_mm for p in pads) / len(pads)
            region = (cx, cy, float(fp_size[0]), float(fp_size[1]))
            if body_area_mm2 is None:
                body_area_mm2 = float(fp_size[0]) * float(fp_size[1])
        elif pads:
            min_x = min(p.x_mm - 0.5 * max(p.width_mm, 0.0) for p in pads)
            max_x = max(p.x_mm + 0.5 * max(p.width_mm, 0.0) for p in pads)
            min_y = min(p.y_mm - 0.5 * max(p.height_mm, 0.0) for p in pads)
            max_y = max(p.y_mm + 0.5 * max(p.height_mm, 0.0) for p in pads)
            if template is not None:
                b0, b1 = float(template.body_size_mm[0]), float(template.body_size_mm[1])
                b_long, b_short = max(b0, b1), min(b0, b1)
                p_cx = [float(p.x_mm) for p in pads]
                p_cy = [float(p.y_mm) for p in pads]
                bw, bh = (
                    (b_long, b_short)
                    if (max(p_cx) - min(p_cx)) >= (max(p_cy) - min(p_cy))
                    else (b_short, b_long)
                )
                bcx = float(comp.x_mm) if comp is not None else 0.5 * (min_x + max_x)
                bcy = float(comp.y_mm) if comp is not None else 0.5 * (min_y + max_y)
                if abs(bcx - 0.5 * (min_x + max_x)) <= max(bw, max_x - min_x) and abs(
                    bcy - 0.5 * (min_y + max_y)
                ) <= max(bh, max_y - min_y):
                    min_x = min(min_x, bcx - 0.5 * bw)
                    max_x = max(max_x, bcx + 0.5 * bw)
                    min_y = min(min_y, bcy - 0.5 * bh)
                    max_y = max(max_y, bcy + 0.5 * bh)
            region = (
                0.5 * (min_x + max_x),
                0.5 * (min_y + max_y),
                max_x - min_x,
                max_y - min_y,
            )
        elif template is not None:
            assert comp is not None
            region = (
                float(comp.x_mm),
                float(comp.y_mm),
                float(template.body_size_mm[0]),
                float(template.body_size_mm[1]),
            )
        else:
            assert comp is not None
            region = (comp.x_mm, comp.y_mm, default_footprint_mm, default_footprint_mm)

        epad_region: tuple[float, float, float, float] | None = None
        if not is_pad_flux and epad_pad is not None and template is not None and template.has_exposed_pad:
            epad_region = (
                float(epad_pad.x_mm),
                float(epad_pad.y_mm),
                max(float(epad_pad.width_mm), 0.1),
                max(float(epad_pad.height_mm), 0.1),
            )

        pkg_family_resolved = (
            template.package_family
            if template is not None
            else (dev.package_family.strip() if dev.package_family and dev.package_family.strip() else None)
        )
        pad_groups = (
            None
            if is_pad_flux
            else extract_typed_pad_contacts(
                layer_pads,
                epad_pad,
                footprint=fp_str,
                package_family=pkg_family_resolved,
            )
        )
        if theta_jb is not None and not is_pad_flux:
            theta_jc_bot = getattr(dev, "theta_jc_bottom_c_per_w", None)
            psi_jt = getattr(dev, "psi_jt_c_per_w", None)
            psi_jb = getattr(dev, "psi_jb_c_per_w", None)
            base_ic = estimate_epad_via_wick_interconnect(board, pad_groups)
            interconnect_cfg = merge_interconnect_config(
                base_ic, getattr(dev, "interconnect", None)
            )
        else:
            theta_jc_bot = psi_jt = psi_jb = None
            interconnect_cfg = None
        ic_mode = getattr(dev, "interconnect_mode", None)
        jesd51_coupling = bool(
            theta_jb is not None
            and (
                ic_mode == "legacy_2r"
                or pad_groups is None
                or pad_groups.package_kind == "generic"
            )
        )

        sources.append(
            HeatSourceSpec(
                name=dev.refdes,
                layer=layer,
                region=region,
                power_w=float(power),
                theta_jb_c_per_w=float(theta_jb) if theta_jb is not None else None,
                theta_jc_c_per_w=float(theta_jc) if theta_jc is not None else None,
                heatsink_rth_c_per_w=float(heatsink_rth) if heatsink_rth is not None else None,
                heatsink_fin_density_per_cm=(
                    float(dev.heatsink_fin_density_per_cm)
                    if dev.heatsink_fin_density_per_cm is not None
                    else None
                ),
                heatsink_conductivity_w_per_mk=(
                    float(dev.heatsink_conductivity_w_per_mk)
                    if dev.heatsink_conductivity_w_per_mk is not None
                    else None
                ),
                heatsink_fin_height_mm=(
                    float(dev.heatsink_fin_height_mm)
                    if dev.heatsink_fin_height_mm is not None
                    else None
                ),
                tj_max_c=float(tj_max) if tj_max is not None else None,
                body_area_mm2=body_area_mm2,
                epad_region=epad_region,
                theta_ja_c_per_w=float(theta_ja) if theta_ja is not None else None,
                jesd51_footprint_coupling=jesd51_coupling,
                contact_wkb_hex=_pad_contact_wkb_hex(
                    layer_pads, epad_pad if epad_region is not None else None
                ),
                theta_jc_bottom_c_per_w=float(theta_jc_bot) if theta_jc_bot is not None else None,
                psi_jt_c_per_w=float(psi_jt) if psi_jt is not None else None,
                psi_jb_c_per_w=float(psi_jb) if psi_jb is not None else None,
                pad_groups=pad_groups,
                interconnect=interconnect_cfg,
                package_family=pkg_family_resolved,
            )
        )
    return sources


def _masked_rail_thermal_peaks(
    copper_mask: np.ndarray,
    thermal_result: Thermal25DResult | None,
) -> tuple[float | None, float | None]:
    if thermal_result is None:
        return None, None
    mask = np.asarray(copper_mask, dtype=bool)
    temp = thermal_result.temperature_c
    rise = thermal_result.temp_rise_c
    peak_temp_c: float | None = None
    peak_temp_rise_c: float | None = None
    if mask.shape == temp.shape:
        valid_temp = mask & np.isfinite(temp)
        if np.any(valid_temp):
            peak_temp_c = float(np.max(temp[valid_temp]))
    if mask.shape == rise.shape:
        valid_rise = mask & np.isfinite(rise)
        if np.any(valid_rise):
            peak_temp_rise_c = float(np.max(rise[valid_rise]))
    return peak_temp_c, peak_temp_rise_c


def _rail_results(
    network: PdnNetwork,
    dc: NetworkSolution,
    activity: RailActivity,
    vias: dict[str, ViaCheckReport],
    thermal_result: Thermal25DResult | None = None,
) -> list[RailLoopResult]:
    results = []
    for idx, rail in enumerate(network.rails):
        net = rail.net
        power = dc.fields[net]
        returns = network.returns[net]
        ground_name = network.ports[next(iter(returns.values()))].net if returns else None
        ground = dc.fields.get(ground_name)
        gnd_vias = vias.get(ground_name)
        envelopes = {}
        contributions = {}
        bias = {}
        peaks = []
        sgn = -1.0 if rail.voltage_v < 0 else 1.0
        for ref, (i, _) in network.loads[net].items():
            feed = network.ports[i]
            # Conservative peak over each component's own contact footprints.
            feed_ext = (
                min(float(power.voltage_v[layer, mask].min()) for _, layer, mask in feed.entries)
                if sgn > 0
                else max(
                    float(power.voltage_v[layer, mask].max()) for _, layer, mask in feed.entries
                )
            )
            drop = sgn * (rail.voltage_v - feed_ext)
            if ref in returns:
                j = returns[ref]
                ret = network.ports[j]
                gnd_ext = (
                    min(
                        float(ground.voltage_v[layer, mask].min())
                        for _, layer, mask in ret.entries
                    )
                    if sgn > 0
                    else max(
                        float(ground.voltage_v[layer, mask].max())
                        for _, layer, mask in ret.entries
                    )
                )
                drop -= sgn * gnd_ext
                row = sgn * (dc.voltage[j] - dc.voltage[i])
                row[0] += abs(rail.voltage_v)
                envelopes[ref] = activity.loop(row * 1e3, idx)
                rise = dc.voltage[j].copy()
                if net in network.ground_sources:
                    rise -= dc.voltage[network.ground_sources[net]]
                bias[ref] = float(rise[0] * 1e3)
                contributions[ref] = {
                    other.net: float(rise[k] * 1e3) for k, other in enumerate(network.rails, 1)
                }
            peaks.append(drop)
        peak = max(0.0, max(peaks, default=power.max_ir_drop_v))
        passed = (
            peak * 1e3 <= rail.max_ir_drop_mv
            and vias[net].passed
            and (gnd_vias is None or gnd_vias.passed)
        )
        rail_peak_temp_c, rail_peak_temp_rise_c = _masked_rail_thermal_peaks(
            power.copper_mask,
            thermal_result,
        )
        results.append(
            RailLoopResult(
                net=net,
                rail_result=power,
                via_report=vias[net],
                gnd_result=ground,
                loop_ir_drop_v=peak,
                passed=bool(passed),
                gnd_skipped_reason=network.skipped.get(net),
                budget_mv=rail.max_ir_drop_mv,
                gnd_via_report=gnd_vias,
                component_ground_contributions_mv=contributions,
                component_loop_envelope=envelopes,
                component_ground_bias_mv=bias,
                peak_temp_c=rail_peak_temp_c,
                peak_temp_rise_c=rail_peak_temp_rise_c,
            )
        )
    return results


def solve_multirail_pdn(
    board: BoardGeometry,
    rails: Sequence[RailSolveSpec],
    *,
    ground_net: str | None = "GND",
    include_gnd: bool = True,
    coupled_thermal: bool = True,
    device_heat_sources: Sequence[HeatSourceSpec] = (),
    dx_mm: float = 0.5,
    ambient_temp_c: float = 25.0,
    thermal_props: ThermalMaterialProps | None = None,
    top_n: int = 10,
    max_grid_cells: int = 500_000,
    solver: str = "auto",
    discretization: BoardDiscretization | None = None,
    bridges: Sequence[Bridge] = (),
    converters: Sequence = (),
    activity_correlation: np.ndarray | None = None,
    bidirectional: bool = False,
    tol_c: float = 0.01,
    max_iter: int = 12,
    max_safe_temp_c: float = 250.0,
    anderson_depth: int = 3,
    spectral_steps: int = 3,
) -> MultiRailPdnResult:
    """Solve concurrent loads, explicit DC bridges and optional thermal feedback.

    All-on fields set the operating temperature. Bernoulli activity bounds use that
    fixed temperature and rail order. See docs/design/field-studies.md for examples.
    """
    if not math.isfinite(dx_mm) or dx_mm <= 0:
        raise ValueError("dx_mm must be positive.")
    if not math.isfinite(ambient_temp_c):
        raise ValueError("ambient_temp_c must be finite.")
    if bidirectional and not coupled_thermal:
        raise ValueError("bidirectional requires coupled_thermal=True.")
    if (
        not math.isfinite(tol_c)
        or tol_c <= 0
        or not all(isinstance(n, int) for n in (max_iter, anderson_depth, spectral_steps))
        or max_iter < 1
        or not math.isfinite(max_safe_temp_c)
        or not 0 <= anderson_depth <= 10
        or not 0 <= spectral_steps <= 20
    ):
        raise ValueError("Invalid feedback tolerance, iteration limit, depth or probe count.")
    losses = []
    if converters:
        from .pdn_ic_target import multirail_flow

        rails, losses = multirail_flow(rails, converters)
        if {s.name for s in device_heat_sources} & {c.refdes for c in converters}:
            raise ValueError("Switcher dissipation is automatic")
        device_heat_sources = [
            *device_heat_sources,
            *device_intents_to_heat_sources(
                board, [DevicePowerIntent(r["refdes"], r["loss_w"]) for r in losses], strict=True
            ),
        ]
    validate_specs(rails, bridges)
    if {s.name for s in device_heat_sources} & {b.refdes for b in bridges}:
        raise ValueError("Bridge dissipation is automatic. Remove duplicate device heat sources.")
    activity = RailActivity(rails, activity_correlation)
    grid = discretization or BoardDiscretization(board, dx_mm, max_grid_cells)
    grid.check_board(board)
    network = PdnNetwork(board, grid, rails, ground_net, include_gnd, bridges, top_n, solver)
    temp = np.full(network.shape, ambient_temp_c, dtype=float)
    dc = network.solve(temp)
    th = None
    coupling = None
    if coupled_thermal:
        names = tuple(_copper_layer_names(board))
        x, y, dx = grid.x_coords_mm, grid.y_coords_mm, grid.dx_mm
        fill = grid.board_copper_fill(dc.fields)
        z = board_layer_z_positions_mm(board)
        props = thermal_props or ThermalMaterialProps()
        conductivity = extract_stackup_layer_thermal_k(board, names, props)
        layers = [
            ThermalLayerSpec(
                layer.name,
                layer.thickness_m,
                fill[i],
                z.get(layer.name),
                *conductivity.get(layer.name, (None, None, None)),
            )
            for i, layer in enumerate(board.copper_layers())
        ]
        thermal = CachedThermalModel.from_specs(
            layers,
            x,
            y,
            dx,
            dx,
            heat_sources=device_heat_sources,
            thermal_vias=[
                ThermalViaSpec(
                    v.x_mm,
                    v.y_mm,
                    v.drill_mm,
                    v.start_layer,
                    v.end_layer,
                    v.plating_m,
                    v.fill_k_w_per_mk,
                )
                for v in board.vias
                if v.drill_mm > 0
            ],
            ambient_temp_c=ambient_temp_c,
            materials=props.with_coatings(board),
            top_n_hotspots=top_n,
            max_grid_cells=max_grid_cells,
            solver=solver,
        )
        if bidirectional:
            dc, th, coupling = solve_feedback(
                network,
                thermal,
                temp,
                dc,
                tol_c=tol_c,
                max_iter=max_iter,
                max_safe_temp_c=max_safe_temp_c,
                anderson_depth=anderson_depth,
                spectral_steps=spectral_steps,
            )
        else:
            th = thermal.solve_with_joule(dc.heat_w)
    # The affine port model requires regulation in every state used by the envelope.
    for j, branch in enumerate(network.branches):
        spec = branch.spec
        if isinstance(spec, LdoSpec):
            sgn = -1.0 if spec.voltage_v < 0 else 1.0
            reverse, _ = activity.maximum(-sgn * dc.branch_current[j])
            drop, _ = activity.maximum(sgn * (dc.voltage[branch.out] - dc.voltage[branch.inp]))
            if reverse > 1e-9 or drop + spec.dropout_v > 1e-9:
                raise ValueError(f"LDO {spec.refdes!r} outside regulation in activity envelope.")
    reports = {
        net: check_via_currents(r.via_currents, ambient_temp_c=ambient_temp_c, top_n=top_n)
        for net, r in dc.fields.items()
    }
    results = _rail_results(network, dc, activity, reports, thermal_result=th)
    worst = max(results, key=lambda r: r.loop_ir_drop_v / r.budget_mv, default=None)
    devices = sum(max(h.power_w, 0.0) for h in device_heat_sources) + sum(
        d.power_w for d in dc.bridges.values() if d.ground_voltage_v is not None
    )
    via_peaks = {
        net: {
            name: max(activity.maximum(sign * row)[0] for row in rows for sign in (1, -1))
            for name, rows in segments.items()
        }
        for net, segments in dc.via_response.items()
    }
    tracker = get_telemetry_tracker()
    tracker.track("solver.multirail_pdn", surface="solver", status="ok")
    if bridges:
        tracker.track("solver.pdn_schur", surface="solver", status="ok")
    if coupling:
        tracker.track(
            "solver.pdn_feedback",
            surface="solver",
            status="ok" if coupling.converged else "warning",
        )
    return MultiRailPdnResult(
        board_name=board.name,
        rail_results=results,
        ground_net=ground_net,
        thermal_result=th,
        total_joule_power_w=dc.joule_power_w,
        total_device_power_w=float(devices),
        peak_loop_ir_drop_v=max((r.loop_ir_drop_v for r in results), default=0.0),
        worst_rail_net=worst.net if worst else None,
        peak_temp_c=th.peak_temp_c if th else None,
        peak_temp_rise_c=th.peak_temp_rise_c if th else None,
        net_results=dc.fields,
        converter_losses=losses,
        bridge_results=dc.bridges,
        net_via_reports=reports,
        worst_via_current_a=via_peaks,
        schur_size=dc.schur_size,
        schur_residual=dc.schur_residual,
        coupling=coupling,
    )
