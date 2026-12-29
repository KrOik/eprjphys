"""2.5D copper GND return-current, plane-resonance, and noise-coupling solver (DC ~ 300 MHz).

Models multi-layer copper GND planes, traces, antipad cutouts, vertical stitching vias,
inter-layer dielectric capacitance (with loss tangent), decoupling capacitor RLC loops,
and adjacent signal-trace mutual-inductance return attraction in the frequency domain:

- Parallel edge stacks use the inverse of the finite-slab internal impedance plus
  the adjacent-gap partial inductance matrix. Opposing sheet currents enclose each gap
  once. Unpaired edges retain the local return-height estimate. At DC the model
  reduces to the copper graph of :func:`eprjphys.solvers.dc_ir_25d.solve_dc_ir_from_board`.
- Vertical stitching vias: skin-corrected barrel resistance + Goldfarb-Pucel partial
  inductance ``Z_via(f) = R_via(f) + j * omega * L_via``.
- Inter-layer dielectric & decoupling loops (DC ~ 300 MHz): distributed parallel-plate
  capacitance ``Y_c(f) = omega * C_cell * (tan_delta + j)`` and auto-detected ``C*``
  decoupling branches ``Y_cap(f) = 1 / (ESR + j * omega * ESL + 1 / (j * omega * C))``
  bridging a specific supply to GND, including the estimated mounting loop.

Provides deterministic auto-identification of noise aggressors, sensitive victims, and
decoupling capacitors; multi-aggressor frequency sweeps (residual-controlled Krylov projection);
periodic phase-preserving bounce synthesis, independent local image-port trials,
slew-rate sweeps and 2D frequency-cursor field snapshots.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Any

import numpy as np
from scipy.sparse.linalg import LinearOperator, gmres
from shapely.geometry import LineString

from eprjphys.core.accuracy_catalog import tags
from eprjphys.core.intent import (
    PowerIntent,
)
from eprjphys.core.ir import BoardGeometry
from eprjphys.core.net_classification import (
    board_high_speed_nets,
    is_config_or_control_net,
    is_unassigned_net_name,
)
from eprjphys.core.payload import crossing_sort_key
from eprjphys.core.performance_mode import current_performance_budget
from eprjphys.core.pinout import ProjectPinNetlist
from eprjphys.core.progressive import current_progressive_tracker
from eprjphys.core.units import mm_to_m
from eprjphys.solvers.analytical import (
    copper_resistivity as copper_resistivity,
)
from eprjphys.solvers.analytical import (
    via_barrel_resistance_ohm,
)
from eprjphys.solvers.decap_mounting import extract_mountings
from eprjphys.solvers.gnd_decap_helpers import (
    DEFAULT_CAVITY_H_MM as DEFAULT_CAVITY_H_MM,
)
from eprjphys.solvers.gnd_decap_helpers import (
    DEFAULT_ER as DEFAULT_ER,
)
from eprjphys.solvers.gnd_decap_helpers import (
    DEFAULT_TAN_DELTA as DEFAULT_TAN_DELTA,
)
from eprjphys.solvers.gnd_decap_helpers import (
    ConfidenceLevel,
    DecapElement,
    _is_capacitor_component,
    _is_dc_supply_rail_net,
    _is_mechanical_component,
    auto_detect_decaps,
    dielectric_between_layers,
    is_connector_component,
    layer_effective_return_heights_m,
    parse_capacitance_farads,
)
from eprjphys.solvers.gnd_decap_helpers import (
    _is_capacitor_component as _is_capacitor_component,
)
from eprjphys.solvers.gnd_decap_helpers import (
    _is_mechanical_component as _is_mechanical_component,
)
from eprjphys.solvers.gnd_decap_helpers import (
    _mount_decaps as _mount_decaps_impl,
)
from eprjphys.solvers.gnd_field_assembly import (
    GndMesh,
    _cell_current_density,
    _ScanSetup,
    _via_impedance_ohm_vec,
    _ViaTransfer,
    build_frequency_pattern,
    build_gnd_mesh,
    build_trace_mutual_stencils,
    compute_2d_fields_for_freq,
    copper_admittances,
    decap_admittance_s,
    decap_pair,
    field_grid,
    frequency_system,
    horizontal_currents,
    pack_field_frame,
    power_via_admittances,
    prepare_scan,
    sheet_admittances,
    sheet_impedance_ohm_per_sq,
    skin_depth_m,
)
from eprjphys.solvers.gnd_field_assembly import (
    _ViaTransfer as _ViaTransfer,
)
from eprjphys.solvers.gnd_identification import (
    DEFAULT_MAX_AC_CELLS,
    AggressorKind,
    GndNoiseIdentification,
    GndReturnScanConfig,
    NoiseAggressorSpec,
    NoiseVictimSpec,
    VictimKind,
    WaveformMode,
    WaveformSource,
    _confidence_level_from_score,
    _is_plausible_ground_net as _is_plausible_ground_net,
    parse_resistance_ohms,
)
from eprjphys.solvers.gnd_identification import (
    GndPortCache as _BaseGndPortCache,
)
from eprjphys.solvers.gnd_identification import (
    auto_identify_gnd_noise_setup as _auto_identify_gnd_noise_setup_impl,
)
from eprjphys.solvers.mesh_25d import (
    BoardDiscretization,
)
from eprjphys.solvers.mesh_geometry import (
    CachedViaMeta,
    board_layer_z_positions_mm,
    pad_copper_layer,
    to_polygon_geom,
)
from eprjphys.solvers.parallel_pool import ParallelSweepExecutor, shared_complex_rows, sweep_threads
from eprjphys.solvers.progressive_hooks import check_solver_cancelled, record_progress_hook
from eprjphys.solvers.return_crossing import ImageNetwork, solve_image_ports
from eprjphys.solvers.return_geometry import (
    BoardReturnPathCrossing,
    _is_ground_net,
    scan_return_geometry,
)
from eprjphys.solvers.return_linear import KrylovSweep, ReturnPattern, ScaledLU, peak_samples
from eprjphys.solvers.return_planes import EPS_0 as EPS_0
from eprjphys.solvers.return_planes import MU_0
from eprjphys.solvers.return_waveform import (
    bounce_sweep,
    derating_grid_hz,
    frequency_derating_sweep,
    reconstruct_bounce,
)
from eprjphys.solvers.worker_runner import current_cancel, current_deadline

# Compatibility aliases for legacy private geometry symbols referenced inside/via gnd_return.
_CachedViaMeta = CachedViaMeta
_board_layer_z_positions_mm = board_layer_z_positions_mm
_pad_copper_layer = pad_copper_layer
_to_polygon_geom = to_polygon_geom
def _auto_detect_decaps(*args: Any, **kwargs: Any) -> list[DecapElement]:
    kwargs.setdefault("extract_mountings_fn", extract_mountings)
    return auto_detect_decaps(*args, **kwargs)


def _mount_decaps(board: Any, thickness: Any, decaps: Any, pad_pairs: Any) -> list[DecapElement]:
    return _mount_decaps_impl(
        board,
        thickness,
        decaps,
        pad_pairs,
        extract_mountings_fn=extract_mountings,
    )


_dielectric_between_layers = dielectric_between_layers
_is_connector_component = is_connector_component
_layer_effective_return_heights_m = layer_effective_return_heights_m

# Compatibility aliases for legacy private GND mesh and field assembly symbols.
_GndMesh = GndMesh
_build_frequency_pattern = build_frequency_pattern
_build_gnd_mesh = build_gnd_mesh
_build_trace_mutual_stencils = build_trace_mutual_stencils
_compute_2d_fields_for_freq = compute_2d_fields_for_freq
_copper_admittances = copper_admittances
_decap_pair = decap_pair
_field_grid = field_grid
_frequency_system = frequency_system
_horizontal_currents = horizontal_currents
_pack_field_frame = pack_field_frame
_power_via_admittances = power_via_admittances
_sheet_admittances = sheet_admittances


def auto_identify_gnd_noise_setup(*args: Any, **kwargs: Any) -> GndNoiseIdentification:
    kwargs.setdefault("extract_mountings_fn", extract_mountings)
    return _auto_identify_gnd_noise_setup_impl(*args, **kwargs)


class GndPortCache(_BaseGndPortCache):
    """Compatibility wrapper forwarding ``gnd_return.extract_mountings``."""

    def identify(self, *args: Any, **kwargs: Any) -> GndNoiseIdentification:
        kwargs.setdefault("extract_mountings_fn", extract_mountings)
        return super().identify(*args, **kwargs)


def _prepare_scan(*args: Any, **kwargs: Any) -> _ScanSetup:
    kwargs.setdefault("identify_fn", auto_identify_gnd_noise_setup)
    kwargs.setdefault("build_mesh_fn", _build_gnd_mesh)
    return prepare_scan(*args, **kwargs)

GND_SCAN_MIN_DX_MM = 0.1
GND_SCAN_MAX_DX_MM = 5.0
GND_SCAN_MIN_HZ = 1.0e-12
GND_SCAN_MAX_HZ = 1.0e9
MAX_SNAPSHOT_DIM: int = 128

_VALID_WAVEFORM_SOURCES: frozenset[str] = frozenset(
    {
        "datasheet_catalog",
        "interface_profile",
        "power_tree_derived",
        "intent",
        "heuristic_default",
        "user",
    }
)

# Active silicon (ICs, regulators, transistors) that can draw switched current or drive edges.
# Four-switch buck-boost (SWA/SWB, LXA/LXB) and lettered three-phase nodes (PHA/PHB/PHC).
# SWC/SWD are debug clock/data, never phase nodes.






















# Bootstrap (BOOT/BST/VB_A/HO/LO) and AC-coupled high-speed serial nets (USB3/PCIe/SGMII/MDI)
# must never be treated as DC supply rails for decap detection or cavity planes.









# ---------------------------------------------------------------------------
# Public dataclasses
# ---------------------------------------------------------------------------












@dataclass(slots=True)
class GndReturnScanResult:
    """Complete 2.5D GND return-path frequency, noise, and spatial scan payload."""

    board_name: str
    gnd_net: str
    layer_names: tuple[str, ...]
    dx_mm: float
    dy_mm: float
    active_gnd_cells: int
    active_cavity_cells: int
    frequencies_hz: list[float]
    aggressors: list[NoiseAggressorSpec]
    victims: list[NoiseVictimSpec]
    decaps: list[DecapElement]
    reference_anchor: dict[str, Any]
    summary: dict[str, Any]
    markers: dict[str, Any]
    layer_share_curves: dict[str, Any]
    impedance_component_curves: dict[str, Any]
    transfer_z_curves: dict[str, Any]
    noise_curves: dict[str, Any]
    tr_sweep_curves: dict[str, Any]
    spatial_profile_curves: dict[str, Any]
    coupling_matrix: list[dict[str, Any]]
    findings: list[dict[str, Any]]
    field_snapshots: dict[str, Any]
    time_domain: dict[str, Any] = field(default_factory=dict)
    local_returns: list[dict] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "board_name": self.board_name,
            "gnd_net": self.gnd_net,
            "layer_names": list(self.layer_names),
            "grid": {
                "dx_mm": round(self.dx_mm, 4),
                "dy_mm": round(self.dy_mm, 4),
                "active_gnd_cells": int(self.active_gnd_cells),
                "active_cavity_cells": int(self.active_cavity_cells),
            },
            "frequencies_hz": list(self.frequencies_hz),
            "aggressors": [a.to_dict() for a in self.aggressors],
            "aggressor_meta": {a.port_id: a.to_agg_meta() for a in self.aggressors},
            "victims": [v.to_dict() for v in self.victims],
            "victim_meta": {v.port_id: v.to_vic_meta() for v in self.victims},
            "decaps": [d.to_dict() for d in self.decaps],
            "reference_anchor": dict(self.reference_anchor),
            "summary": dict(self.summary),
            "markers": dict(self.markers),
            "curves": {
                "layer_share": self.layer_share_curves,
                "impedance_components": self.impedance_component_curves,
                "transfer_z": self.transfer_z_curves,
                "noise_spectrum": self.noise_curves,
                "tr_sweep": self.tr_sweep_curves,
                "spatial_profile": self.spatial_profile_curves,
            },
            "coupling_matrix": list(self.coupling_matrix),
            "findings": list(self.findings),
            "field_snapshots": self.field_snapshots,
            "time_domain": self.time_domain,
            "local_returns": self.local_returns,
            "notes": list(self.notes),
        }


# ---------------------------------------------------------------------------
# Analytic physics primitives (verified against closed-form formulas)
# ---------------------------------------------------------------------------






def via_partial_inductance_h(drill_mm: float, barrel_length_m: float) -> float:
    """Goldfarb-Pucel cylindrical via barrel partial inductance (H)."""
    r_m = max(mm_to_m(max(drill_mm, 0.05)) * 0.5, 1.0e-5)
    h_m = max(float(barrel_length_m), 1.0e-5)
    hyp = math.hypot(r_m, h_m)
    val = (MU_0 / (2.0 * math.pi)) * (h_m * math.log((h_m + hyp) / r_m) + 1.5 * (r_m - hyp))
    return max(val, 1.0e-12)


def via_impedance_ohm(
    freq_hz: float,
    drill_mm: float,
    barrel_length_m: float,
    plating_m: float = 20.0e-6,
    *,
    temp_c: float = 25.0,
    include_skin_effect: bool = True,
    include_inductance: bool = True,
) -> complex:
    """Complex via segment impedance ``R_via(f) + j * omega * L_via``."""
    r_dc = via_barrel_resistance_ohm(
        drill_diam_m=mm_to_m(max(drill_mm, 0.05)),
        plating_thickness_m=max(plating_m, 1.0e-6),
        barrel_length_m=max(barrel_length_m, 1.0e-5),
        temp_c=temp_c,
    )
    if freq_hz <= 0.0:
        return complex(r_dc, 0.0)

    r_ac = r_dc
    if include_skin_effect:
        delta = skin_depth_m(freq_hz, temp_c=temp_c)
        u = max(plating_m, 1.0e-6) / max(delta, 1.0e-12)
        if u > 25.0:
            r_ac = r_dc * u
        elif u >= 1.0e-3:
            gamma_t = complex(u, u)
            r_ac = r_dc * float(np.real(gamma_t / np.tanh(gamma_t)))

    x_l = 0.0
    if include_inductance:
        l_via = via_partial_inductance_h(drill_mm, barrel_length_m)
        x_l = 2.0 * math.pi * freq_hz * l_via
    return complex(r_ac, x_l)




def noise_spectrum_current_a(aggressor: NoiseAggressorSpec, freq_hz: float) -> float:
    """Analytical spectral current amplitude envelope (A) injected by *aggressor* at *freq_hz*.

    - ``unit_ac``: flat ``current_peak_a`` (default 1.0 A) for direct transfer-Z probing.
    - ``single_tone``: narrow Lorentzian peak centered at ``fundamental_hz``.
    - ``trapezoid``: smooth doubly-asymptotic trapezoidal switching pulse envelope
      ``I_env(f) = 2 * I_peak * D / (sqrt(1 + (f / f_1)^2) * sqrt(1 + (f / f_2)^2))``
      with corners ``f_1 = 1 / (pi * tau)`` and ``f_2 = 1 / (pi * t_r)``,
      representing the classic -20 dB/dec then -40 dB/dec EMI/PI spectral bound.
    """
    amp = max(float(aggressor.current_peak_a), 0.0)
    if amp <= 0.0:
        return 0.0
    if aggressor.waveform == "unit_ac":
        return amp
    if freq_hz <= 0.0:
        if aggressor.waveform == "single_tone":
            return 0.0
        return amp * max(0.05, min(0.95, float(aggressor.duty_cycle)))

    f0 = max(float(aggressor.fundamental_hz), 1.0e3)
    if aggressor.waveform == "single_tone":
        rel = (freq_hz - f0) / max(0.04 * f0, 5.0e2)
        return amp / (1.0 + rel * rel)

    duty = max(0.05, min(0.95, float(aggressor.duty_cycle)))
    tau = duty / f0
    t_r = max(float(aggressor.rise_time_ns), 0.05) * 1.0e-9
    f1 = 1.0 / (math.pi * max(tau, 1.0e-12))
    f2 = 1.0 / (math.pi * max(t_r, 1.0e-12))
    # Periodic switching has zero discrete AC harmonics strictly below fundamental f0.
    low_freq_scale = (freq_hz / f0) ** 2 if freq_hz < f0 else 1.0
    env = (
        2.0
        * amp
        * duty
        / (math.sqrt(1.0 + (freq_hz / f1) ** 2) * math.sqrt(1.0 + (freq_hz / f2) ** 2))
    )
    return max(env * low_freq_scale, 0.0)


# ---------------------------------------------------------------------------
# Capacitance / stackup / auto-identification helpers
# ---------------------------------------------------------------------------




# Battery / pack negative terminals act as the return domain of BMS and charger boards.






































# ---------------------------------------------------------------------------
# Internal mesh & sparse template builder
# ---------------------------------------------------------------------------






































def evaluate_crossings(
    board: BoardGeometry,
    crossings: Sequence[BoardReturnPathCrossing],
    frequency_hz: float,
    *,
    dx_mm: float = 0.5,
    probe: tuple[str, float, float] | None = None,
    cfg: GndReturnScanConfig | None = None,
    mesh: _GndMesh | None = None,
    gnd: str | None = None,
) -> list[dict]:
    """One AC factorization per batch, independent Woodbury updates for each suggested via."""
    if not math.isfinite(frequency_hz) or frequency_hz <= 0:
        raise ValueError("Local return analysis requires a positive finite frequency.")
    if not crossings:
        return []
    freq = frequency_hz
    out = [{"frequency_hz": freq, "status": "geometry_only"} for _ in crossings]
    gnd = (
        gnd
        or (cfg.gnd_net if cfg else None)
        or next(
            (c.stitching_net for c in crossings if _is_ground_net(c.stitching_net, board)),
            next((p.net for p in board.polygons if _is_ground_net(p.net, board)), None),
        )
    )
    if not gnd:
        return [dict(r, reason="no_ground_net") for r in out]
    cfg = cfg or GndReturnScanConfig(gnd_net=gnd, dx_mm=dx_mm, max_ac_cells=6500)
    try:
        if mesh is None:
            names = [layer.name for layer in board.copper_layers()]
            caps = (
                cfg.decaps
                if cfg.decaps is not None
                else _auto_detect_decaps(board, gnd, names, cfg.default_board_thickness_mm)
            )
            ref = {}
            if cfg.reference_point:
                layer, x, y = cfg.reference_point
                ref = dict(layer=layer, x_mm=x, y_mm=y)
            mesh = _build_gnd_mesh(board, gnd, caps, ref, cfg)
        # Keep supply planes floating here. An ideal supply at the board edge would
        # introduce an artificial return path between a power reference and GND.
        mesh = replace(mesh, ref_cav_nodes=np.empty(0, int))
        pat = _build_frequency_pattern(mesh, cfg, use_cav=mesh.has_cavity, include_ac_caps=True)
        empty = np.empty(0, int)
        sys = _frequency_system(mesh, freq, empty, empty, [], cfg, pattern=pat)
        factor = ScaledLU(pat.project(sys.matrix, sys.weights))
    except (ValueError, RuntimeError, np.linalg.LinAlgError) as exc:
        return [dict(r, reason=str(exc)) for r in out]

    def solve(rhs):
        fixed_rhs = rhs.copy()
        fixed_rhs[sys.fixed] = 0
        x = factor.solve(pat.restrict(fixed_rhs))
        voltage, local = pat.recover(x)
        residual = pat.residual(sys.matrix, sys.weights, fixed_rhs, voltage, local)
        if not np.isfinite(voltage).all() or residual > 1e-7:
            raise ValueError("unbalanced_local_source")
        return voltage

    def via_z(drill, length, plating):
        return via_impedance_ohm(
            freq,
            drill,
            length,
            plating,
            temp_c=cfg.ambient_temp_c,
            include_skin_effect=cfg.include_skin_effect,
            include_inductance=cfg.include_inductance,
        )

    network = ImageNetwork(mesh, gnd, freq, pat.floating, solve, via_z)
    return solve_image_ports(board, crossings, network, probe)


def _assemble_and_solve_frequency(
    mesh: _GndMesh,
    freq_hz: float,
    agg_gnd_nodes: np.ndarray,
    agg_cav_nodes: np.ndarray,
    trace_stencils: Sequence[tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]],
    cfg: GndReturnScanConfig,
    *,
    pattern: ReturnPattern | None = None,
    sweep: KrylovSweep | _BandSweep | None = None,
) -> tuple[
    np.ndarray,
    np.ndarray,
    np.ndarray,
    np.ndarray,
    np.ndarray,
    np.ndarray,
    float,
    float,
]:
    """Assemble complex nodal admittance ``Y(omega)`` and solve all aggressors at *freq_hz*.

    Returns:
        ``(v_gnd, v_cav, i_h_edges, i_vias, i_decaps, i_plane_c, residual, leakage)``. Arrays have
        trailing dimension ``n_aggressors`` (1 A unit excitation per aggressor column).
    """
    n_agg = len(agg_gnd_nodes)
    use_cav = mesh.has_cavity and freq_hz > 0.0
    if sweep is not None and freq_hz == 0 and sweep.pattern.modes is None:
        # Conductive DC is exactly the GND block of the real AC seed. Build
        # and check that system only once, with unloaded auxiliary conductors.
        y_h, y_via = _copper_admittances(mesh, 0, cfg)
        y_decap = y_gc = np.empty(0, complex)
        seed_weights = np.r_[y_h[0].real, y_via.real]
        p = mesh.planes
        if len(p.h_u) or len(p.via_u):
            sheet, _ = _sheet_admittances(mesh, 0, cfg, mesh.ac_layer, mesh.ac_geom, mesh.coupling)
            d, length, plating, weight = p.via_params
            barrel = weight / _via_impedance_ohm_vec(
                0, d, length, plating, temp_c=cfg.ambient_temp_c
            )
            seed_weights = np.r_[sheet.real, y_via.real, barrel.real]
        rhs = np.zeros((mesh.n_gnd_nodes, n_agg))
        rhs[agg_gnd_nodes, np.arange(n_agg)] = ~sweep.pattern.fixed[agg_gnd_nodes]
        if (
            len(mesh.agg_ret_gnd_nodes) == n_agg
            and len(mesh.agg_port_gnd_nodes) == n_agg
            and np.array_equal(mesh.agg_port_gnd_nodes, agg_gnd_nodes)
        ):
            for m in range(n_agg):
                r_idx = int(mesh.agg_ret_gnd_nodes[m])
                if 0 <= r_idx < mesh.n_gnd_nodes and not sweep.pattern.fixed[r_idx]:
                    rhs[r_idx, m] -= 1.0
        sol, residual = sweep.solve_dc(seed_weights, rhs)
        local = sol
    else:
        if pattern is None:
            pattern = _build_frequency_pattern(
                mesh, cfg, use_cav=use_cav, include_ac_caps=freq_hz > 0
            )
        system = _frequency_system(
            mesh, freq_hz, agg_gnd_nodes, agg_cav_nodes, trace_stencils, cfg, pattern=pattern
        )
        y_h, y_via, y_decap, y_gc = system.y_h, system.y_via, system.y_decap, system.y_gc
        matrix, rhs, weights = system.matrix, system.rhs, system.weights
        if sweep is not None and freq_hz > 0:
            sol, local, residual = sweep.solve(matrix, rhs, weights, freq_hz)
        else:
            a, b = pattern.project(matrix, weights), pattern.restrict(rhs)
            if freq_hz == 0:
                x = ScaledLU(a.real).solve(b.real).astype(complex)
            else:
                x = ScaledLU(a).solve(b)
            sol, local = pattern.recover(x)
            residual = pattern.residual(matrix, weights, rhs, sol, local)

    v_gnd = sol[: mesh.n_gnd_nodes, :]
    v_cav = sol[mesh.n_gnd_nodes :, :] if use_cav else np.zeros((0, n_agg), dtype=np.complex128)

    # Recover branch currents (A per 1 A injected) for layer share & via/decap diagnostics.
    i_h = _horizontal_currents(mesh, local, y_h, freq_hz, trace_stencils, cfg)
    i_vias = (
        (local[mesh.via_u, :] - local[mesh.via_v, :]) * y_via[:, None]
        if len(mesh.via_u) > 0
        else np.zeros((0, n_agg), dtype=np.complex128)
    )
    i_decaps = (
        (mesh.decap_ports.incidence @ sol) * y_decap[:, None]
        if (use_cav and len(mesh.decap_u) > 0 and len(y_decap) > 0)
        else np.zeros((0, n_agg), dtype=np.complex128)
    )
    i_plane_c = (
        (sol[mesh.planes.cap_u] - sol[mesh.planes.cap_v]) * y_gc[:, None]
        if freq_hz
        else np.empty((0, n_agg), complex)
    )
    leakage = 0.0
    if not np.isfinite(residual) or not np.isfinite(sol).all():
        raise ValueError("Nonfinite return solution.")
    return v_gnd, v_cav, i_h, i_vias, i_decaps, i_plane_c, residual, leakage


# ---------------------------------------------------------------------------
# Field map downsampling & spatial profile helpers
# ---------------------------------------------------------------------------












def _downsample_grid_2d(
    arr: np.ndarray, max_dim: int = MAX_SNAPSHOT_DIM
) -> tuple[list[list[float | None]], int]:
    ny, nx = arr.shape
    step = max(1, int(math.ceil(max(ny, nx) / float(max_dim))))
    sub = arr[::step, ::step]
    rows = np.round(sub, 4).astype(object)
    rows[~np.isfinite(sub)] = None
    return rows.tolist(), step


def _extract_flow_vectors(
    mesh: _GndMesh,
    j_mag_layer: np.ndarray,
    jx_layer: np.ndarray,
    jy_layer: np.ndarray,
    max_vectors: int = 80,
) -> list[dict[str, float]]:
    """Sample representative return-current flow arrows on one copper layer."""
    ny, nx = j_mag_layer.shape
    valid = np.isfinite(j_mag_layer) & (j_mag_layer > 0.0)
    if not np.any(valid):
        return []
    peak_j = float(np.nanmax(j_mag_layer))
    if peak_j <= 1.0e-12:
        return []
    stride = max(1, int(math.ceil(math.sqrt(max(ny * nx, 1) / float(max_vectors)))))
    vecs: list[dict[str, float]] = []
    for r in range(stride // 2, ny, stride):
        for c in range(stride // 2, nx, stride):
            jm = float(j_mag_layer[r, c])
            if not math.isfinite(jm) or jm < 0.06 * peak_j:
                continue
            # Legacy static arrows use a common projection for both components.
            x, y = jx_layer[r, c], jy_layer[r, c]
            if abs(x.real) + abs(y.real) >= abs(x.imag) + abs(y.imag):
                vx, vy = float(x.real), float(y.real)
            else:
                vx, vy = float(x.imag), float(y.imag)
            norm = math.hypot(vx, vy)
            if norm <= 1.0e-12:
                continue
            vecs.append(
                {
                    "x_mm": round(float(mesh.x_coords_mm[c]), 2),
                    "y_mm": round(float(mesh.y_coords_mm[r]), 2),
                    "ux": round(vx / norm, 3),
                    "uy": round(vy / norm, 3),
                    "mag": round(jm, 3),
                }
            )
    vecs.sort(key=lambda item: -item["mag"])
    return vecs[:max_vectors]


def _resolve_reference_gnd_layer(mesh: _GndMesh, trace_layer: str) -> int:
    """Resolve the active GND copper layer adjacent/closest in Z to *trace_layer*."""
    n_layers = len(mesh.layer_names)
    active_layers = [li for li in range(n_layers) if np.any(mesh.active_mask[li])]
    if not active_layers:
        return 0
    if trace_layer not in mesh.layer_names:
        return active_layers[0]
    src_li = mesh.layer_names.index(trace_layer)
    adjacent = [li for li in active_layers if abs(li - src_li) == 1]
    cand = adjacent or active_layers
    return min(
        cand,
        key=lambda li: (
            abs(mesh.layer_z_mm[li] - mesh.layer_z_mm[src_li])
            + (0.05 if li == src_li and len(cand) > 1 else 0.0),
            li,
        ),
    )


def _bilinear_copper_sample(
    arr_2d: np.ndarray,
    mask_2d: np.ndarray,
    x_coords_mm: np.ndarray,
    y_coords_mm: np.ndarray,
    x_mm: float,
    y_mm: float,
):
    """Within-copper bilinear sample on one layer; returns ``None`` inside voids/splits."""
    ny, nx = mask_2d.shape
    c_near = int(np.clip(np.argmin(np.abs(x_coords_mm - x_mm)), 0, nx - 1))
    r_near = int(np.clip(np.argmin(np.abs(y_coords_mm - y_mm)), 0, ny - 1))
    if not mask_2d[r_near, c_near]:
        return None
    c1 = int(np.searchsorted(x_coords_mm, x_mm))
    r1 = int(np.searchsorted(y_coords_mm, y_mm))
    c0 = max(0, min(nx - 1, c1 - 1))
    c1 = max(0, min(nx - 1, c1))
    r0 = max(0, min(ny - 1, r1 - 1))
    r1 = max(0, min(ny - 1, r1))
    tx = (
        (x_mm - x_coords_mm[c0]) / max(x_coords_mm[c1] - x_coords_mm[c0], 1.0e-9)
        if c1 > c0
        else 0.0
    )
    ty = (
        (y_mm - y_coords_mm[r0]) / max(y_coords_mm[r1] - y_coords_mm[r0], 1.0e-9)
        if r1 > r0
        else 0.0
    )
    tx = min(1.0, max(0.0, float(tx)))
    ty = min(1.0, max(0.0, float(ty)))
    acc = 0.0j if np.iscomplexobj(arr_2d) else 0.0
    w_tot = 0.0
    for rr, wy in ((r0, 1.0 - ty), (r1, ty)):
        for cc, wx in ((c0, 1.0 - tx), (c1, tx)):
            w = wx * wy
            if w > 0.0 and mask_2d[rr, cc]:
                val = arr_2d[rr, cc]
                if np.isfinite(val):
                    acc = acc + w * val
                    w_tot += w
    if w_tot > 1.0e-12:
        return acc / w_tot
    val_n = arr_2d[r_near, c_near]
    return val_n if np.isfinite(val_n) else None


def _trace_path_has_gnd_span(
    mesh: _GndMesh,
    path_pts_mm: Sequence[tuple[float, float]],
    trace_layer: str | None,
) -> bool:
    """True when *path_pts_mm* spans >= 2 distinct active GND cells and >= 2 grid pitches."""
    if len(path_pts_mm) < 2:
        return False
    line = LineString(path_pts_mm)
    min_len = max(2.0 * min(mesh.dx_mm, mesh.dy_mm), 1.5)
    if float(line.length) < min_len:
        return False
    ref_li = (
        _resolve_reference_gnd_layer(mesh, trace_layer)
        if trace_layer and trace_layer in mesh.layer_names
        else -1
    )
    mask_2d = mesh.active_mask[ref_li] if ref_li >= 0 else np.any(mesh.active_mask, axis=0)
    ny, nx = mask_2d.shape
    cells: set[tuple[int, int]] = set()
    for k in range(16):
        pt = line.interpolate(k / 15.0, normalized=True)
        c = int(np.clip(np.argmin(np.abs(mesh.x_coords_mm - pt.x)), 0, nx - 1))
        r = int(np.clip(np.argmin(np.abs(mesh.y_coords_mm - pt.y)), 0, ny - 1))
        if mask_2d[r, c]:
            cells.add((r, c))
            if len(cells) >= 2:
                return True
    return False


def _sample_spatial_profile(
    mesh: _GndMesh,
    v_mag_mv: np.ndarray,
    j_mag: np.ndarray,
    path_pts_mm: Sequence[tuple[float, float]],
    n_samples: int = 44,
    *,
    v_complex_col: np.ndarray | None = None,
    trace_layer: str | None = None,
    driver_ref_v: complex | None = None,
) -> tuple[list[float], list[float], list[float]]:
    """Sample ``(dist_mm, v_mv, j_a_mm2)`` along *path_pts_mm* on the adjacent reference plane."""
    line = LineString(path_pts_mm)
    total_len = float(line.length)
    if total_len <= 1.0e-6:
        return [0.0], [0.0], [0.0]

    use_ref_layer = bool(trace_layer and trace_layer in mesh.layer_names)
    ref_li = _resolve_reference_gnd_layer(mesh, trace_layer or "") if use_ref_layer else -1

    v_complex_3d: np.ndarray | None = None
    if v_complex_col is not None and len(v_complex_col) == mesh.n_gnd_nodes:
        v_complex_3d = np.full(mesh.active_mask.shape, np.nan + 0.0j, dtype=np.complex128)
        v_complex_3d[mesh.active_mask] = v_complex_col

    v_env = np.nanmax(np.where(np.isfinite(v_mag_mv), v_mag_mv, -1.0), axis=0)
    j_env = np.nanmax(np.where(np.isfinite(j_mag), j_mag, -1.0), axis=0)
    ny, nx = v_env.shape

    dists: list[float] = []
    raw_v: list[complex | float | None] = []
    js: list[float] = []
    env_raw_v: list[float | None] = []
    env_js: list[float] = []
    for k in range(n_samples):
        frac = k / float(max(n_samples - 1, 1))
        pt = line.interpolate(frac, normalized=True)
        dists.append(round(frac * total_len, 3))
        c = int(np.clip(np.argmin(np.abs(mesh.x_coords_mm - pt.x)), 0, nx - 1))
        r = int(np.clip(np.argmin(np.abs(mesh.y_coords_mm - pt.y)), 0, ny - 1))
        vv_env = float(v_env[r, c])
        jv_env = float(j_env[r, c])
        env_raw_v.append(vv_env if vv_env >= 0.0 else None)
        env_js.append(round(max(jv_env, 0.0), 4))
        if ref_li >= 0:
            if v_complex_3d is not None:
                sv = _bilinear_copper_sample(
                    v_complex_3d[ref_li],
                    mesh.active_mask[ref_li],
                    mesh.x_coords_mm,
                    mesh.y_coords_mm,
                    pt.x,
                    pt.y,
                )
            else:
                sv = _bilinear_copper_sample(
                    v_mag_mv[ref_li],
                    mesh.active_mask[ref_li],
                    mesh.x_coords_mm,
                    mesh.y_coords_mm,
                    pt.x,
                    pt.y,
                )
            sj = _bilinear_copper_sample(
                j_mag[ref_li],
                mesh.active_mask[ref_li],
                mesh.x_coords_mm,
                mesh.y_coords_mm,
                pt.x,
                pt.y,
            )
            raw_v.append(sv)
            # Zero current density on the missing reference plane inside a split/antipad gap.
            js.append(round(max(float(sj), 0.0), 4) if sj is not None else 0.0)
        else:
            raw_v.append(vv_env if vv_env >= 0.0 else None)
            js.append(round(max(jv_env, 0.0), 4))

    if v_complex_3d is not None and ref_li >= 0:
        valid_idx = [i for i, x in enumerate(raw_v) if x is not None]
        distinct_vals = {
            (round(complex(raw_v[i]).real, 9), round(complex(raw_v[i]).imag, 9))
            for i in valid_idx
        }
        if len(valid_idx) >= 2 and len(distinct_vals) >= 2:
            # Reference ground-bounce potential along route to driver local GND (first copper sample).
            ref_v = driver_ref_v
            if ref_v is None:
                ref_v = complex(raw_v[valid_idx[0]])  # type: ignore[arg-type]
            # Across any split/void gap on ref_li, bridge electric scalar potential linearly between
            # the two split lips (preserving the true slot-dipole voltage step instead of fake 0 mV!).
            filled: list[complex] = [0.0j] * len(raw_v)
            for i in valid_idx:
                filled[i] = complex(raw_v[i])  # type: ignore[arg-type]
            for i in range(valid_idx[0]):
                filled[i] = filled[valid_idx[0]]
            for i in range(valid_idx[-1] + 1, len(raw_v)):
                filled[i] = filled[valid_idx[-1]]
            for a_i, b_i in zip(valid_idx[:-1], valid_idx[1:], strict=False):
                if b_i > a_i + 1:
                    s_a, s_b = dists[a_i], dists[b_i]
                    span = max(s_b - s_a, 1.0e-9)
                    for m_i in range(a_i + 1, b_i):
                        alpha = (dists[m_i] - s_a) / span
                        filled[m_i] = (1.0 - alpha) * filled[a_i] + alpha * filled[b_i]
            vs = [round(float(abs(val - ref_v) * 1.0e3), 4) for val in filled]
            return dists, vs, js
        # Adjacent layer had zero/single-cell copper along this path; fall back to active GND envelope.
        raw_v = list(env_raw_v)
        js = env_js

    # Real magnitude fallback (interpolate across interior None gaps instead of clamping to 0).
    valid_idx_f = [i for i, x in enumerate(raw_v) if x is not None]
    if not valid_idx_f:
        raw_v = list(env_raw_v)
        js = env_js
        valid_idx_f = [i for i, x in enumerate(raw_v) if x is not None]
    if not valid_idx_f:
        return dists, [0.0] * len(raw_v), js
    filled_f = [0.0] * len(raw_v)
    for i in valid_idx_f:
        filled_f[i] = max(float(raw_v[i]), 0.0)  # type: ignore[arg-type]
    for i in range(valid_idx_f[0]):
        filled_f[i] = filled_f[valid_idx_f[0]]
    for i in range(valid_idx_f[-1] + 1, len(raw_v)):
        filled_f[i] = filled_f[valid_idx_f[-1]]
    for a_i, b_i in zip(valid_idx_f[:-1], valid_idx_f[1:], strict=False):
        if b_i > a_i + 1:
            s_a, s_b = dists[a_i], dists[b_i]
            span = max(s_b - s_a, 1.0e-9)
            for m_i in range(a_i + 1, b_i):
                alpha = (dists[m_i] - s_a) / span
                filled_f[m_i] = (1.0 - alpha) * filled_f[a_i] + alpha * filled_f[b_i]
    return dists, [round(v, 4) for v in filled_f], js


def _detect_reference_gap_spans_mm(
    mesh: _GndMesh,
    path_pts_mm: Sequence[tuple[float, float]],
    trace_layer: str | None,
    n_probe: int = 176,
) -> tuple[str, list[list[float]]]:
    """Identify reference GND layer and split/antipad gap intervals ``[s0_mm, s1_mm]`` along route."""
    if not trace_layer or trace_layer not in mesh.layer_names or len(path_pts_mm) < 2:
        return "", []
    line = LineString(path_pts_mm)
    total_len = float(line.length)
    if total_len <= 1.0e-6:
        return "", []
    ref_li = _resolve_reference_gnd_layer(mesh, trace_layer)
    mask_2d = mesh.active_mask[ref_li]
    ny, nx = mask_2d.shape
    spans: list[list[float]] = []
    gap_start: float | None = None
    for k in range(n_probe):
        frac = k / float(max(n_probe - 1, 1))
        s_mm = frac * total_len
        pt = line.interpolate(frac, normalized=True)
        c = int(np.clip(np.argmin(np.abs(mesh.x_coords_mm - pt.x)), 0, nx - 1))
        r = int(np.clip(np.argmin(np.abs(mesh.y_coords_mm - pt.y)), 0, ny - 1))
        on_cu = bool(mask_2d[r, c])
        if not on_cu and gap_start is None:
            gap_start = s_mm
        elif on_cu and gap_start is not None:
            spans.append([round(gap_start, 3), round(s_mm, 3)])
            gap_start = None
    if gap_start is not None:
        spans.append([round(gap_start, 3), round(total_len, 3)])
    return mesh.layer_names[ref_li], spans


# ---------------------------------------------------------------------------
# Main public solver entry point
# ---------------------------------------------------------------------------


def build_frequency_grid(
    f_min_hz: float = 1.0e4,
    f_max_hz: float = 3.0e8,
    n_points: int = 33,
    *,
    include_dc: bool = True,
    extra_freqs_hz: Sequence[float] = (),
) -> list[float]:
    """Generate sorted frequency grid (DC + log-spaced AC points + optional resonance points)."""
    lo = max(float(f_min_hz), 1e-12)
    hi = float(f_max_hz)
    if not math.isfinite(lo) or not math.isfinite(hi) or hi <= lo:
        raise ValueError("Expected a finite increasing AC frequency range.")
    n_ac = max(4, int(n_points) - (1 if include_dc else 0))
    ac_grid = np.geomspace(lo, hi, n_ac)
    freqs: list[float] = [0.0] if include_dc else []
    freqs.extend(float(f) for f in ac_grid)
    for ef in extra_freqs_hz:
        if lo <= float(ef) <= hi:
            freqs.append(float(ef))
    # Keep the exact cursor, SRFs and both endpoints even across narrow bands.
    return sorted(set(freqs))






class _BandSweep:
    """A frequency-local LU preconditioner; never share mutable SuperLU state.

    A change in capacitance or skin depth can make a neighbour a poor
    preconditioner. Bound each attempt to one short GMRES cycle, check every
    physical RHS, then refactor the *current* system on any failure.
    """

    def __init__(self, pattern):
        self.pattern = pattern
        self.factor = self.previous = None
        self.anchors = []
        self.fallbacks = []
        self.reused = 0
        self._consecutive_misses = 0
        self._last_anchor_freq = 0.0
        self._direct_run = 0

    def solve(self, matrix, rhs, weights, freq):
        pat = self.pattern
        a, b = pat.project(matrix, weights), pat.restrict(rhs)
        wide_step = (
            self._last_anchor_freq > 0.0
            and freq > 0.0
            and max(freq / self._last_anchor_freq, self._last_anchor_freq / freq) > 1.12
        )
        # Back off on difficult jumps, but periodically retry after anchoring.
        # Otherwise three misses forever disable recycling on later, smooth bands.
        backoff = self._consecutive_misses >= 2 and (wide_step or self._consecutive_misses >= 3)
        try_gmres = (
            self.factor is not None
            and self.previous.shape == b.shape
            and (not backoff or self._direct_run >= 4)
        )
        if try_gmres:
            self._direct_run = 0
            pre = LinearOperator(a.shape, matvec=self.factor.solve, dtype=a.dtype)
            x = np.empty_like(b)
            for j in range(b.shape[1]):
                x[:, j], info = gmres(
                    a, b[:, j], M=pre, x0=self.previous[:, j],
                    rtol=2e-12, atol=1e-14, restart=8, maxiter=1,
                )
                if info < 0:
                    break
            else:
                # Positive info only means the one-cycle iteration budget was
                # spent. The global 2-norm grows with the lattice. Refine close
                # candidates once, then require the *physical* KCL for every RHS.
                defect = b - a @ x
                if np.max(np.abs(defect)) < 1e-9:
                    x += self.factor.solve(defect)
                    sol, local = pat.recover(x)
                    residual = pat.residual(matrix, weights, rhs, sol, local)
                    if np.isfinite(sol).all() and residual < 5e-13:
                        self.previous = x
                        self.reused += 1
                        self._consecutive_misses = 0
                        return sol, local, residual
            self.fallbacks.append(freq)
            self._consecutive_misses += 1
        self._direct_run += 1
        self.factor = ScaledLU(a)
        self._last_anchor_freq = float(freq)
        self.anchors.append(freq)
        self.previous = self.factor.solve(b)
        sol, local = pat.recover(self.previous)
        residual = pat.residual(matrix, weights, rhs, sol, local)
        if not np.isfinite(residual) or not np.isfinite(sol).all():
            raise ArithmeticError("Non-finite return sweep LU result")
        # Keep direct-solve diagnostics for genuinely unbalanced floating loads.
        # An approximate (GMRES) result never crosses the 5e-13 A gate above.
        if residual >= 5e-13:
            trial = self.previous + self.factor.solve(b - a @ self.previous)
            voltage, local_trial = pat.recover(trial)
            refined = pat.residual(matrix, weights, rhs, voltage, local_trial)
            if np.isfinite(voltage).all() and refined < residual:
                self.previous = trial
                return voltage, local_trial, refined
        return sol, local, residual


@dataclass(slots=True)
class _FrequencyPoint:
    voltage: np.ndarray
    horizontal: np.ndarray
    vias: np.ndarray
    z_loop: np.ndarray
    z_gnd: np.ndarray
    z_transfer: np.ndarray
    via_share: float
    decap_share: float
    plane_share: float
    residual: float
    leakage: float


def _compute_shunt_and_via_shares(
    mesh: _GndMesh,
    vias_col: np.ndarray,
    decaps_col: np.ndarray,
    plane_col: np.ndarray,
    horiz_col: np.ndarray | None = None,
) -> tuple[float, float, float]:
    """Compute KCL-consistent (via_share_pct, decap_share_pct, plane_cap_share_pct) in [0, 100]."""
    n_gnd = mesh.n_gnd_nodes
    # 1. Signed net return current through discrete decaps (GND -> Power) & plane capacitance.
    i_decap_net = complex(np.sum(decaps_col)) if len(decaps_col) else 0.0j
    i_plane_g2p = 0.0j
    i_plane_g2g = 0.0j
    if len(plane_col) and len(mesh.planes.cap_u) == len(plane_col):
        cu, cv = mesh.planes.cap_u, mesh.planes.cap_v
        g_to_p = (cu < n_gnd) & (cv >= n_gnd)
        p_to_g = (cu >= n_gnd) & (cv < n_gnd)
        g_to_g = (cu < n_gnd) & (cv < n_gnd)
        if np.any(g_to_p) or np.any(p_to_g):
            i_plane_g2p = complex(np.sum(plane_col[g_to_p]) - np.sum(plane_col[p_to_g]))
        if np.any(g_to_g):
            i_plane_g2g = complex(np.sum(plane_col[g_to_g]))

    i_decap_mag = abs(i_decap_net)
    i_plane_mag = abs(i_plane_g2p) if abs(i_plane_g2p) >= abs(i_plane_g2g) else abs(i_plane_g2g)
    i_shunt_net = i_decap_net + (i_plane_g2p if abs(i_plane_g2p) > 0 else i_plane_g2g)
    i_cond_mag = abs(1.0 - i_shunt_net)
    denom_shunt = max(1.0, i_cond_mag + i_decap_mag + i_plane_mag)
    decap_pct = min(100.0, 100.0 * i_decap_mag / denom_shunt)
    plane_pct = min(100.0, 100.0 * i_plane_mag / denom_shunt)

    # 2. Vertical stitching via return transfer: sum complex contact edges per barrel segment first,
    # exclude pure SMD pad breakout stubs onto plane-less outer layers when plane-to-plane gaps exist,
    # and take one-way vertical transfer across dielectric gaps (avoiding series & down+up 300% clamping).
    via_pct = 0.0
    if len(vias_col) and mesh.via_meta:
        n_layers = len(mesh.layer_names)
        net_cross, one_way = mesh.via_transfer.transfer(vias_col)
        # Bound round-trip zig-zag hops across many stitching vias so multi-hop horizontal currents
        # cannot artificially sum above the off-dominant-layer horizontal return share + net cross-layer transfer.
        if horiz_col is not None and len(horiz_col) == len(mesh.h_u) and len(mesh.h_u) > 0:
            edge_l = np.where(mesh.h_axis == 0, mesh.dx_mm, mesh.dy_mm)
            l_sums = np.bincount(
                mesh.h_layer, weights=np.abs(horiz_col) * edge_l, minlength=n_layers
            )
            tot_h = float(np.sum(l_sums))
            if tot_h > 1.0e-15:
                off_dom_frac = 1.0 - float(np.max(l_sums)) / tot_h
                one_way = min(one_way, max(net_cross, off_dom_frac * i_cond_mag))
        via_pct = min(100.0, 100.0 * one_way / denom_shunt)

    return via_pct, decap_pct, plane_pct


def _frequency_point(state, freq, sweep):
    mesh, cfg, agg_gnd, agg_cav, victims, stencils, ac_pattern = state
    values = _assemble_and_solve_frequency(
        mesh, freq, agg_gnd, agg_cav, stencils, cfg,
        pattern=ac_pattern if freq else None, sweep=sweep,
    )
    voltage, cavity, horizontal, vias, decaps, plane, residual, leakage = values
    # Retain only the fields for the primary excitation, plus the projected
    # port matrices. Never return a view pinning a multi-RHS solution.
    n_agg = len(agg_gnd)
    ports = np.arange(n_agg)
    z_gnd = voltage[agg_gnd, ports].copy()
    z_loop = z_gnd.copy()
    if mesh.has_cavity and freq > 0:
        coupled = agg_cav >= mesh.n_gnd_nodes
        z_loop[coupled] -= cavity[agg_cav[coupled] - mesh.n_gnd_nodes, ports[coupled]]
    z_transfer = voltage[victims, :].copy()

    # Gauge-invariant re-referencing for balanced signal-loop aggressors (and floating islands)
    # so arbitrary global reference_point corners never corrupt 2-terminal loop Z or victim bounce.
    v_primary = voltage[:, 0].copy()
    has_ret_map = (
        len(mesh.agg_ret_gnd_nodes) == n_agg
        and len(mesh.agg_port_gnd_nodes) == n_agg
        and np.array_equal(mesh.agg_port_gnd_nodes, agg_gnd)
    )
    ref_dc_label = int(mesh.dc_labels[mesh.ref_gnd_nodes[0]])
    for m in range(n_agg):
        g_idx = int(agg_gnd[m])
        isl_label = int(mesh.dc_labels[g_idx])
        isl_mask = mesh.dc_labels == isl_label
        isl_mean = complex(np.mean(voltage[isl_mask, m])) if np.any(isl_mask) else 0.0j
        r_idx = int(mesh.agg_ret_gnd_nodes[m]) if has_ret_map else -1
        if r_idx >= 0:
            v_ret = voltage[r_idx, m]
            z_gnd[m] = voltage[g_idx, m] - v_ret
            z_loop[m] = z_gnd[m]
            for j, v_idx in enumerate(victims):
                ref_node = (
                    int(mesh.vic_ref_gnd_nodes[j, m])
                    if mesh.vic_ref_gnd_nodes.shape == (len(victims), n_agg)
                    else -1
                )
                if ref_node >= 0:
                    z_transfer[j, m] = voltage[v_idx, m] - voltage[ref_node, m]
                elif int(mesh.dc_labels[v_idx]) == isl_label:
                    z_transfer[j, m] = voltage[v_idx, m] - isl_mean
            if m == 0 and np.any(isl_mask):
                v_primary[isl_mask] -= isl_mean
        elif isl_label != ref_dc_label and np.any(isl_mask):
            # Disconnected floating island (e.g. unreferenced pad): remove common-mode island drift.
            z_gnd[m] = voltage[g_idx, m] - isl_mean
            if not (mesh.has_cavity and freq > 0 and agg_cav[m] >= mesh.n_gnd_nodes):
                z_loop[m] = z_gnd[m]
            for j, v_idx in enumerate(victims):
                if int(mesh.dc_labels[v_idx]) == isl_label:
                    z_transfer[j, m] = voltage[v_idx, m] - isl_mean
            if m == 0:
                v_primary[isl_mask] -= isl_mean

    via_sh, decap_sh, plane_sh = _compute_shunt_and_via_shares(
        mesh,
        vias[:, 0],
        decaps[:, 0] if decaps.ndim == 2 and decaps.shape[1] > 0 else np.empty(0, complex),
        plane[:, 0] if plane.ndim == 2 and plane.shape[1] > 0 else np.empty(0, complex),
        horiz_col=horizontal[:, 0],
    )
    return _FrequencyPoint(
        v_primary, horizontal[:, 0].copy(), vias[:, 0].copy(),
        z_loop, z_gnd, z_transfer,
        via_sh, decap_sh, plane_sh,
        residual, leakage,
    )


def _solve_frequency_band(state, frequencies, *, rows=None):
    # Explicit "direct" is the reproducible reference, including in parallel.
    use_gmres = state[1].sweep_solver == "auto" and state[-1] is not None
    sweep = _BandSweep(state[-1]) if use_gmres else None
    points = []
    for index, f in enumerate(frequencies):
        check_solver_cancelled()
        point = _frequency_point(state, f, sweep if f else None)
        if rows is not None:
            # Keep only small port matrices and diagnostics in the reply.
            np.concatenate(
                (point.voltage, point.horizontal, point.vias), out=rows[index]
            )
            point.voltage = point.horizontal = point.vias = np.empty(0, complex)
        points.append(point)
    if sweep is None:
        return points, [], [], 0
    return points, sweep.anchors, sweep.fallbacks, sweep.reused


def _write_frequency_band(args, batch):
    state, layout = args
    rows = layout.writer(batch[0][0], len(batch))
    return _solve_frequency_band(state, (f for _, f in batch), rows=rows)


def _ordered_sweep(state, frequencies, sweep, start, *, direct_threads=0):
    from concurrent.futures import ThreadPoolExecutor
    from contextvars import copy_context

    for i, freq in enumerate(frequencies):
        check_solver_cancelled()
        fallback = sweep is not None and sweep.direct_only
        if (direct_threads > 1 or fallback) and len(frequencies) - i >= 2:
            # Direct solves share only the immutable pattern. Merge diagnostics in order.
            workers = min(direct_threads or 4, len(frequencies) - i)
            with ThreadPoolExecutor(max_workers=workers) as pool:
                for j in range(i, len(frequencies), workers):
                    batch = frequencies[j:j + workers]
                    jobs = [pool.submit(copy_context().run, _frequency_point, state, f, None)
                            for f in batch]
                    for f, job in zip(batch, jobs, strict=True):
                        check_solver_cancelled()
                        start(f)
                        point = job.result()
                        if sweep is not None and f > 0:
                            sweep.fallbacks.append(f)
                        yield f, point
            return
        start(freq)
        yield freq, _frequency_point(state, freq, sweep)

def _run_serial_sweep_worker(args, payload, emit=None):
    """Run stateful Krylov/serial sweep (with adaptive refinement) in a killable worker."""
    state, layout = args
    frequencies_hz, n_f, use_krylov, direct_threads = payload
    frequencies_hz = list(frequencies_hz)
    n_agg = len(state[2])
    rows = layout.writer(0, n_f) if layout is not None else None
    sweep = KrylovSweep(state[-1]) if (use_krylov and state[-1] is not None) else None
    points = []
    z_self_loop = np.zeros((n_f, n_agg), dtype=np.complex128)
    worst_residual = 0.0
    fi = 0

    def start(freq):
        if emit is not None:
            emit(("start", fi, freq))

    while fi < len(frequencies_hz):
        pending = frequencies_hz[fi:]
        for freq, point in _ordered_sweep(state, pending, sweep, start, direct_threads=direct_threads):
            z_self_loop[fi] = point.z_loop
            worst_residual = max(worst_residual, point.residual)
            if rows is not None:
                np.concatenate(
                    (point.voltage, point.horizontal, point.vias), out=rows[fi]
                )
                point.voltage = point.horizontal = point.vias = np.empty(0, complex)
            points.append(point)
            fi += 1
            if emit is not None:
                emit(("point", freq, point, fi, len(frequencies_hz)))
        check_solver_cancelled()
        if fi < n_f and worst_residual <= 1e-7:
            frequencies_hz.extend(peak_samples(frequencies_hz, z_self_loop[:fi], n_f - fi))
        if emit is not None:
            emit(("flush", n_f if fi < len(frequencies_hz) else fi))
    return (
        frequencies_hz,
        points,
        sweep.max_rank if sweep else 0,
        list(sweep.anchors) if sweep else [],
        list(sweep.fallbacks) if sweep else [],
        sweep.reduced if sweep else 0,
    )


def _dispatch_frequency_bands(executor, state, frequencies, *, on_band=None):
    mesh = state[0]
    n = state[-1].n if state[-1] is not None else mesh.n_gnd_nodes
    work_size = n * len(frequencies)
    plan = executor.plan(len(frequencies), work_size)
    if plan.backend != "process":
        return executor.map_batches(
            _solve_frequency_band, state, frequencies, work_size=work_size,
            on_batch_done=on_band,
        )
    nv = mesh.n_gnd_nodes
    nh = nv + len(mesh.h_u)

    def notify(indexed, result):
        # Only inspect the completed port data in the pipe, not shared field
        # rows: they remain off limits until every worker has succeeded.
        on_band([f for _, f in indexed], result)

    # Long multiport direct sweeps otherwise show no new samples until a
    # worker has solved its entire band. Keep stateful GMRES bands intact.
    chunks = 1
    if on_band is not None and state[1].sweep_solver == "direct" and n >= 2500:
        chunks = math.ceil(len(frequencies) / (2 * plan.workers))
    with shared_complex_rows(len(frequencies), nh + len(mesh.via_u)) as (layout, rows):
        bands = executor.map_batches(
            _write_frequency_band, (state, layout), enumerate(frequencies), work_size=work_size,
            on_batch_done=notify if on_band is not None else None,
            chunks_per_worker=chunks,
        )
        points = (point for band, *_ in bands for point in band)
        for point, row in zip(points, rows, strict=True):
            point.voltage, point.horizontal, point.vias = row[:nv], row[nv:nh], row[nh:]
        return bands


def _emit_immutable_delta(
    tracker: Any, item_key: str, patch: Mapping[str, Any], **kwargs: Any
) -> int:
    try:
        return tracker.emit_delta(item_key, patch, immutable=True, **kwargs)
    except TypeError:
        return tracker.emit_delta(item_key, patch, **kwargs)


def _estimate_superlu_worker_mb(unknowns: int, n_agg: int) -> int:
    """Estimate per-worker RSS (MiB) for complex128 2.5D SuperLU factorization.

    Sparse 2D/2.5D planar systems experience ``O(N^1.25)``-scale L/U fill-in
    under COLAMD with complex128 entries and panel workspace (~730 MiB at 20k
    unknowns and ~1,080 MiB at 30k unknowns, plus multi-RHS buffers).
    """
    n = max(1, int(unknowns))
    n_rhs = max(1, int(n_agg))
    fill_bytes = int(2200.0 * (float(n) ** 1.25))
    linear_bytes = n * (1536 + 160 * n_rhs)
    return 192 + (fill_bytes + linear_bytes) // (1024 * 1024)


def _parallel_direct_max_workers(budget: Any | None) -> int:
    """Cap concurrent complex128 SuperLU direct workers (<=4 normal, <=6 perf)."""
    return 6 if budget is not None else 4


class _ScanProgress:
    """Keep port values only. Krylov anchors, worker bands and peak probes may
    arrive out of order: sort within a patch, never change the solver's order.
    """

    def __init__(self, tracker, mesh, net, frequencies):
        self.tracker = tracker
        self.done = 0
        self.pending: list[tuple[float, complex, float]] = []
        _emit_immutable_delta(
            tracker,
            "mesh_ports",
            {
                "gnd_net": net,
                "active_gnd_cells": mesh.n_gnd_nodes,
                "active_cavity_cells": len(mesh.planes.coords),
                "dx_mm": mesh.dx_mm, "dy_mm": mesh.dy_mm,
                "frequencies_hz": list(frequencies),
            },
            stage_id="mesh_ports", mark_stage_done=True,
        )
        tracker.update_subprogress("freq_batch", 0.0, "准备频域矩阵")
        record_progress_hook("mesh_ports", mesh.n_gnd_nodes)

    def add(self, freq, point):
        peak = float(np.max(np.abs(point.z_transfer), initial=0.0))
        self.pending.append((float(freq), point.z_loop[0], peak))
        self.done += 1

    def flush(self, total):
        if not self.pending:
            return
        ordered = sorted(self.pending, key=lambda row: row[0])
        self.pending.clear()
        z = np.array([row[1] for row in ordered])

        # Match the published impedance component curve precision and convention.
        def mohms(values):
            return [round(float(v * 1e3), 4) for v in values]

        self.tracker.update_subprogress(
            "freq_batch", self.done / total, f"已完成 {self.done}/{total} 个频点",
            self.done, total,
        )
        _emit_immutable_delta(
            self.tracker,
            "freq_batch",
            {
                "frequencies_hz": [row[0] for row in ordered],
                "z_self_loop_mohm": mohms(np.abs(z)),
                "r_eff_mohm": mohms(np.maximum(z.real, 0.0)),
                "xl_mohm": mohms(np.maximum(z.imag, 0.0)),
                "xc_mohm": mohms(np.maximum(-z.imag, 0.0)),
                "peak_transfer_mohm": mohms(row[2] for row in ordered),
                "completed_freqs": self.done, "total_freqs": total,
            },
        )


def _impedance_peaks(
    frequencies_hz: Sequence[float], loop_ohm: np.ndarray
) -> tuple[int, int | None]:
    """Return the largest AC sample and any independently supported parallel resonance.

    Endpoints and low-frequency capacitive roll-off count for the measured
    band maximum. A resonance additionally needs an interior local maximum
    bracketed by inductive and capacitive reactance at adjacent AC samples.
    Never compare neighbors of a filtered curve across abandoned samples.
    """
    magnitude = np.abs(loop_ohm)
    ac = [i for i, f in enumerate(frequencies_hz) if f > 0]
    peak = max(ac, key=lambda i: (magnitude[i], i))
    candidates = (
        i
        for i in ac[1:-1]
        if magnitude[i] > max(magnitude[i - 1], magnitude[i + 1])
        and loop_ohm[i - 1].imag > 0 > loop_ohm[i + 1].imag
    )
    return peak, max(candidates, key=lambda i: magnitude[i], default=None)


@sweep_threads.limit()
def solve_gnd_return_noise_scan(
    board: BoardGeometry,
    config: GndReturnScanConfig | None = None,
    *,
    intent: PowerIntent | None = None,
    pinout: ProjectPinNetlist | None = None,
    discretization: BoardDiscretization | None = None,
    port_cache: GndPortCache | None = None,
    return_geometry=None,
) -> GndReturnScanResult:
    """Run full 2.5D ``R(f) + j*omega*L + j*omega*C`` copper GND return and noise coupling scan."""
    tracker = current_progressive_tracker()
    check_solver_cancelled()
    if tracker is not None:
        tracker.update_subprogress("mesh_ports", 0.0, "识别端口与去耦电容")
    setup = _prepare_scan(
        board, config, intent=intent, pinout=pinout, discretization=discretization,
        port_cache=port_cache,
    )
    # An injection pad whose spokes vanish at a coarse pitch reports a capacitive island
    # instead of its copper return. Refine once before falling back to "no DC path".
    if discretization is None and setup.cfg.dx_mm > 0.6:
        m0 = setup.mesh
        ref0 = m0.dc_labels[m0.ref_gnd_nodes[0]]
        if any(m0.dc_labels[n] != ref0 for n in setup.agg_gnd_nodes):
            base_cfg = config if config is not None else GndReturnScanConfig()
            finer_cfg = replace(base_cfg, dx_mm=max(0.5, 0.5 * setup.cfg.dx_mm))
            try:
                finer = _prepare_scan(
                    board,
                    finer_cfg,
                    intent=intent,
                    pinout=pinout,
                    port_cache=port_cache,
                    precomputed_ident=setup.ident,
                )
            except ValueError:
                finer = None
            if finer is not None:
                m1 = finer.mesh
                ref1 = m1.dc_labels[m1.ref_gnd_nodes[0]]
                if all(m1.dc_labels[n] == ref1 for n in finer.agg_gnd_nodes):
                    finer.ident.notes.append(
                        f"注入端口在 {m0.dx_mm:g} mm 网格下为孤立地岛，已自动细化至 "
                        f"{m1.dx_mm:g} mm 以解析焊盘连接。"
                    )
                    setup = finer
    # If an auto-identified secondary aggressor still sits on an unresolved coarse-grid island
    # while primary aggressor(s) are referenced, deactivate the floating secondary source rather
    # than discarding DC metrics for the entire board (explicit user aggressors are never dropped).
    if config is None or config.aggressors is None:
        m_cur = setup.mesh
        ref_cur = m_cur.dc_labels[m_cur.ref_gnd_nodes[0]]
        enabled_aggs = [a for a in setup.aggressors if a.enabled]
        float_flags = [int(m_cur.dc_labels[n]) != int(ref_cur) for n in setup.agg_gnd_nodes]
        if any(float_flags) and not all(float_flags):
            keep_idx = [i for i, fl in enumerate(float_flags) if not fl]
            dropped_ids = [
                a.port_id for a, fl in zip(enabled_aggs, float_flags, strict=True) if fl
            ]
            for a, fl in zip(enabled_aggs, float_flags, strict=True):
                if fl:
                    a.enabled = False
            setup = replace(
                setup,
                agg_gnd_nodes=setup.agg_gnd_nodes[keep_idx],
                agg_cav_nodes=setup.agg_cav_nodes[keep_idx],
                trace_stencils=[setup.trace_stencils[i] for i in keep_idx],
            )
            m_cur.agg_port_gnd_nodes = m_cur.agg_port_gnd_nodes[keep_idx]
            m_cur.agg_ret_gnd_nodes = m_cur.agg_ret_gnd_nodes[keep_idx]
            if m_cur.vic_ref_gnd_nodes.ndim == 2 and m_cur.vic_ref_gnd_nodes.shape[1] == len(
                float_flags
            ):
                m_cur.vic_ref_gnd_nodes = m_cur.vic_ref_gnd_nodes[:, keep_idx]
            setup.ident.notes.append(
                f"已自动跳过在当前网格下与参考地不连通的次级注入端：{', '.join(dropped_ids)}。"
            )
    cfg, ident, mesh = setup.cfg, setup.ident, setup.mesh
    ref_anchor, gnd_net = setup.ref_anchor, ident.primary_gnd_net
    aggressors, victims = setup.aggressors, setup.victims
    active_aggs = [a for a in aggressors if a.enabled]
    active_vics = [v for v in victims if v.enabled]
    agg_gnd_nodes, agg_cav_nodes = setup.agg_gnd_nodes, setup.agg_cav_nodes
    vic_gnd_nodes, trace_stencils = setup.vic_gnd_nodes, setup.trace_stencils
    # Enrich frequency sweep grid with exact analytical decap SRFs (capped to <= 6 extra points)
    # so series resonance dips are never missed between coarse log grid steps.
    srf_extras: list[float] = []
    if cfg.include_decaps:
        for cap in mesh.decap_specs:
            f_srf = cap.srf_hz
            if cfg.f_min_hz <= f_srf <= cfg.f_max_hz:
                srf_extras.append(f_srf)
    srf_extras = sorted(set(srf_extras))[:6]
    if cfg.cursor_freq_hz is not None and cfg.cursor_freq_hz > 0.0:
        srf_extras.append(float(cfg.cursor_freq_hz))

    ref_label = mesh.dc_labels[mesh.ref_gnd_nodes[0]]
    floating = mesh.dc_labels != ref_label
    unreferenced = [
        a.port_id for a, node in zip(active_aggs, agg_gnd_nodes, strict=True) if floating[node]
    ]
    floating_victims = [
        v.port_id for v, node in zip(active_vics, vic_gnd_nodes, strict=True) if floating[node]
    ]
    dc_valid = not unreferenced and not floating_victims
    frequencies_hz = build_frequency_grid(
        cfg.f_min_hz,
        cfg.f_max_hz,
        cfg.n_points,
        include_dc=cfg.include_dc and dc_valid,
        extra_freqs_hz=srf_extras,
    )
    if cfg.sweep_solver not in ("auto", "direct", "krylov"):
        raise ValueError("Unknown sweep_solver.")
    if not 0 <= cfg.max_refinement_points <= 32:
        raise ValueError("Expected 0 to 32 refinement points.")
    original_count = len(frequencies_hz)
    n_f = original_count + cfg.max_refinement_points
    check_solver_cancelled()
    progress = _ScanProgress(tracker, mesh, gnd_net, frequencies_hz) if tracker else None
    n_agg = len(active_aggs)
    n_vic = len(active_vics)
    n_layers = len(mesh.layer_names)

    # Storage across frequencies.
    z_self_loop = np.zeros((n_f, n_agg), dtype=np.complex128)
    z_self_gnd = np.zeros((n_f, n_agg), dtype=np.complex128)
    z_transfer_gnd = np.zeros((n_f, n_vic, n_agg), dtype=np.complex128)

    layer_share_pct = np.zeros((n_f, n_layers), dtype=np.float64)
    via_share_pct = np.zeros(n_f, dtype=np.float64)
    decap_share_pct = np.zeros(n_f, dtype=np.float64)
    plane_cap_share_pct = np.zeros(n_f, dtype=np.float64)

    # Retain only the primary excitation, never the full multi-port solve arrays.
    primary_v_cols: list[np.ndarray] = []
    primary_ih_cols: list[np.ndarray] = []
    primary_via_cols: list[np.ndarray] = []

    # Build fixed sparsity patterns once and reuse across all 33~45 frequency points.
    ac_pattern = (
        _build_frequency_pattern(mesh, cfg, use_cav=mesh.has_cavity, include_ac_caps=True)
        if any(f > 0.0 for f in frequencies_hz)
        else None
    )
    unknowns = ac_pattern.n if ac_pattern is not None else mesh.n_gnd_nodes
    worker_mb = _estimate_superlu_worker_mb(unknowns, n_agg)
    field_width = mesh.n_gnd_nodes + len(mesh.h_u) + len(mesh.via_u)
    shared_mb = (1024 * unknowns + 16 * n_f * field_width) // (1024 * 1024)
    perf_budget = current_performance_budget()
    executor = ParallelSweepExecutor(
        thread_threshold=500 * original_count,
        max_workers=_parallel_direct_max_workers(perf_budget),
        worker_memory_mb=worker_mb,
        shared_memory_mb=shared_mb,
        max_blas_threads=1,
        uniform_cost=True,
    )
    plan = executor.plan(original_count, unknowns * original_count)
    # Multiple independent complex RHS consume the bounded Galerkin basis
    # quickly. On broad bands a failed projection then pays for both the
    # reduction and a fresh LU. Factor once per point for the entire RHS block
    # when independent workers are available. Keep narrow-band LU reuse.
    ac_min = min((f for f in frequencies_hz if f > 0), default=0)
    narrow_band = ac_min > 0 and max(frequencies_hz) <= 1.25 * ac_min
    n_modes = (
        ac_pattern.modes.shape[1]
        if (ac_pattern is not None and ac_pattern.modes is not None)
        else 0
    )
    hard_stop = (
        executor.timeout_s is not None
        or current_cancel.get() is not None
        or current_deadline.get() is not None
    )
    parallel_direct = (
        cfg.sweep_solver == "auto"
        and not narrow_band
        and unknowns >= 2_000
        and plan.workers > 1
        and (
            (plan.backend == "process" and n_agg >= 4)
            or (
                unknowns >= 2_500
                and (n_agg >= 3 or n_modes >= 8)
                and (plan.backend == "process" or (plan.backend == "thread" and not hard_stop))
            )
        )
    )
    prefer_krylov = (
        ac_pattern is not None
        and (
            cfg.sweep_solver == "krylov"
            or (
                cfg.sweep_solver == "auto"
                and not parallel_direct
                and original_count >= 7
                and (
                    (ac_pattern.n >= 2_000 and not narrow_band)
                    or (plan.workers == 1 and ac_pattern.n >= 512)
                )
            )
        )
    )
    parallel = (
        not prefer_krylov
        and cfg.sweep_solver != "krylov"
        and (parallel_direct or executor.budget is not None or plan.backend == "process")
        and plan.backend != "serial"
    )
    use_krylov = (
        not parallel
        and ac_pattern is not None
        and (
            prefer_krylov
            or (cfg.sweep_solver == "auto" and ac_pattern.n >= 512 and original_count >= 7)
        )
    )
    sweep = None
    # A large floating multiport grid keeps up to six complex LU seeds for
    # projection. On a broad sweep in a single worker, use the existing direct
    # batches up front instead of retaining those factors alongside the batch.
    # Keep explicit Krylov, narrow bands and small grids unchanged.
    direct_threads = 0
    if (
        use_krylov and cfg.sweep_solver == "auto" and not narrow_band
        and unknowns >= 20_000 and n_agg >= 3 and n_modes > 0
    ):
        use_krylov = False
        direct_threads = min(4, executor.cpu_threads)
    if use_krylov:
        # Enrich first at widely separated frequencies, then reuse across the interior.
        ac = [f for f in frequencies_hz if f > 0]
        anchors = [ac[0], ac[len(ac) // 2], ac[-1]]
        frequencies_hz = ([0.0] if frequencies_hz[0] == 0 else []) + list(
            dict.fromkeys(anchors + ac)
        )
    band_config = replace(cfg, sweep_solver="direct") if parallel_direct else cfg
    state = (
        mesh, band_config, agg_gnd_nodes, agg_cav_nodes, vic_gnd_nodes, trace_stencils, ac_pattern
    )
    anchors_used, fallbacks, reused = [], [], 0
    krylov_rank, reduced_points = 0, 0
    worst_residual = worst_leakage = 0.0
    fi = 0

    h_edge_len_mm = (
        np.where(mesh.h_axis == 0, mesh.dx_mm, mesh.dy_mm).astype(np.float64)
        if len(mesh.h_u)
        else np.empty(0, dtype=np.float64)
    )

    def _record_point(idx, point):
        nonlocal worst_residual, worst_leakage
        worst_residual = max(worst_residual, point.residual)
        worst_leakage = max(worst_leakage, point.leakage)
        primary_v_cols.append(point.voltage)
        primary_ih_cols.append(point.horizontal)
        primary_via_cols.append(point.vias)
        z_self_loop[idx], z_self_gnd[idx] = point.z_loop, point.z_gnd
        z_transfer_gnd[idx] = point.z_transfer
        if len(mesh.h_u):
            sums = np.bincount(
                mesh.h_layer,
                weights=np.abs(point.horizontal) * h_edge_len_mm,
                minlength=n_layers,
            ).astype(np.float64)
            total = float(np.sum(sums))
            if total > 1.0e-18:
                layer_share_pct[idx] = 100.0 * (sums / total)
        via_share_pct[idx] = point.via_share
        decap_share_pct[idx] = point.decap_share
        plane_cap_share_pct[idx] = point.plane_share

    # Adaptive refinement appends new points; dispatch only those, never the
    # original grid twice. Each band and the parent preserve the input order.
    def report_band(freqs, band):
        for freq, point in zip(freqs, band[0], strict=True):
            progress.add(freq, point)
        if progress.done < len(frequencies_hz):
            progress.flush(n_f)

    def serial_points(freqs):
        def start(freq):
            check_solver_cancelled()
            if tracker:
                tracker.update_subprogress(
                    "freq_batch",
                    fi / n_f,
                    f"正在求解第 {fi + 1} 个频点 · {_format_freq_label(freq)}",
                )
        for _, point in _ordered_sweep(state, freqs, sweep, start, direct_threads=direct_threads):
            yield point

    killable_serial = (
        not parallel and (current_cancel.get() is not None or executor.timeout_s is not None)
    )
    if killable_serial:
        nv = mesh.n_gnd_nodes
        nh = nv + len(mesh.h_u)

        def on_stream(event):
            kind = event[0]
            if kind == "start":
                _, idx, freq = event
                if tracker:
                    tracker.update_subprogress(
                        "freq_batch",
                        idx / n_f,
                        f"正在求解第 {idx + 1} 个频点 · {_format_freq_label(freq)}",
                    )
            elif kind == "point":
                _, freq, point, done_count, total_now = event
                if progress is not None:
                    progress.add(freq, point)
                    if len(progress.pending) >= 2 and done_count < total_now:
                        progress.flush(n_f)
            elif kind == "flush":
                _, denom = event
                if progress is not None:
                    progress.flush(denom)

        with shared_complex_rows(n_f, nh + len(mesh.via_u)) as (layout, rows):
            (
                frequencies_hz,
                solved_points,
                krylov_rank,
                anchors_used,
                fallbacks,
                reduced_points,
            ) = executor.run_streaming(
                _run_serial_sweep_worker,
                (state, layout),
                (frequencies_hz, n_f, use_krylov, direct_threads),
                on_progress=on_stream,
            )
            for idx, point in enumerate(solved_points):
                row = rows[idx]
                point.voltage, point.horizontal, point.vias = row[:nv], row[nv:nh], row[nh:]
                _record_point(idx, point)
            fi = len(solved_points)
    else:
        if use_krylov:
            sweep = KrylovSweep(ac_pattern)
        while fi < len(frequencies_hz):
            pending = frequencies_hz[fi:]
            if parallel:
                bands = _dispatch_frequency_bands(
                    executor, state, pending, on_band=report_band if progress is not None else None,
                )
                for _, anchors, failed, hits in bands:
                    anchors_used.extend(anchors)
                    fallbacks.extend(failed)
                    reused += hits
                points = (point for band, *_ in bands for point in band)
            else:
                points = serial_points(pending)

            for point in points:
                _record_point(fi, point)
                if progress is not None and not parallel:
                    progress.add(frequencies_hz[fi], point)
                    if len(progress.pending) >= 2 and fi + 1 < len(frequencies_hz):
                        progress.flush(n_f)
                fi += 1
            check_solver_cancelled()
            if fi < n_f and worst_residual <= 1e-7:
                frequencies_hz.extend(peak_samples(frequencies_hz, z_self_loop[:fi], n_f - fi))
            # Until refinement stops the only safe denominator is the upper bound.
            # Report the actual count on the final band, even if no peak was added.
            if progress is not None:
                progress.flush(n_f if fi < len(frequencies_hz) else fi)
        if sweep is not None:
            krylov_rank = sweep.max_rank
            anchors_used = list(sweep.anchors)
            fallbacks = list(sweep.fallbacks)
            reduced_points = sweep.reduced

    if tracker is not None:
        tracker.finish_stage("freq_batch")
        tracker.start_stage("gnd_scan_full")
        record_progress_hook("freq_batch", fi)
    check_solver_cancelled()

    order = np.argsort(frequencies_hz)
    n_f = len(order)
    frequencies_hz = [frequencies_hz[i] for i in order]
    z_self_loop, z_self_gnd = z_self_loop[order], z_self_gnd[order]
    z_transfer_gnd = z_transfer_gnd[order]
    layer_share_pct, via_share_pct = layer_share_pct[order], via_share_pct[order]
    decap_share_pct, plane_cap_share_pct = decap_share_pct[order], plane_cap_share_pct[order]
    primary_v_cols = [primary_v_cols[i] for i in order]
    primary_ih_cols = [primary_ih_cols[i] for i in order]
    primary_via_cols = [primary_via_cols[i] for i in order]

    # --- Extract Impedance Components & Characteristic Resonance Markers ---
    z0 = z_self_loop[:, 0]
    r_eff_mohm = np.maximum(np.real(z0), 0.0) * 1.0e3
    x_im_mohm = np.imag(z0) * 1.0e3
    xl_mohm = np.maximum(x_im_mohm, 0.0)
    xc_mohm = np.maximum(-x_im_mohm, 0.0)
    z_mag_mohm = np.abs(z0) * 1.0e3

    # Interpolate the first inductive crossing. A capacitive reactance is not an RL crossing.
    z0_gnd = z_self_gnd[:, 0]
    rl_cross_idx: int | None = None
    for fi in range(n_f):
        if frequencies_hz[fi] <= 0.0:
            continue
        if z0_gnd[fi].imag >= max(z0_gnd[fi].real, 1.0e-12):
            rl_cross_idx = fi
            break
    rl_crossover_hz = None
    if rl_cross_idx is not None and rl_cross_idx > 0:
        j = rl_cross_idx
        d = z0_gnd.imag - z0_gnd.real
        if d[j - 1] < 0 <= d[j]:
            lo = frequencies_hz[j - 1]
            hi = frequencies_hz[j]
            rl_crossover_hz = float(lo - d[j - 1] * (hi - lo) / (d[j] - d[j - 1]))
    if rl_cross_idx is None:
        rl_cross_idx = n_f // 2  # display sample only

    # Find decoupling series self-resonance dip (local minimum of |Z_loop| above 100 kHz).
    srf_idx: int | None = None
    ac_indices = [i for i, f in enumerate(frequencies_hz) if f >= 1.0e5]
    if len(ac_indices) >= 3 and (cfg.include_decaps and len(mesh.decap_specs) > 0):
        best_dip_val = math.inf
        for k in range(1, len(ac_indices) - 1):
            i_prev, i_cur, i_next = ac_indices[k - 1], ac_indices[k], ac_indices[k + 1]
            if (
                z_mag_mohm[i_cur] <= z_mag_mohm[i_prev]
                and z_mag_mohm[i_cur] <= z_mag_mohm[i_next]
                and z_mag_mohm[i_cur] < best_dip_val
            ):
                best_dip_val = float(z_mag_mohm[i_cur])
                srf_idx = i_cur

    # A cursor target always exists for a complete AC scan, even with no resonance.
    ac_only_indices = [i for i, f in enumerate(frequencies_hz) if f > 0.0]
    peak_idx, anti_idx = _impedance_peaks(frequencies_hz, z0)
    res_peak_idx = anti_idx if anti_idx is not None else peak_idx
    res_peak_hz = float(frequencies_hz[res_peak_idx])
    band_peak_self_mohm = float(z_mag_mohm[peak_idx])

    # Detect decap -> plane-capacitance shunt crossover above f_SRF (where plane displacement
    # share overtakes discrete decap return share).
    shunt_cross_idx: int | None = None
    shunt_crossover_hz: float | None = None
    shunt_crossover_mohm: float | None = None
    start_sh = srf_idx if srf_idx is not None else (ac_only_indices[0] if ac_only_indices else 0)
    if cfg.include_decaps and cfg.include_plane_capacitance and len(mesh.decap_specs) > 0:
        diff_sh = plane_cap_share_pct - decap_share_pct
        for fi in range(max(1, start_sh + 1), n_f):
            if frequencies_hz[fi] <= 0.0:
                continue
            if diff_sh[fi - 1] < 0.0 <= diff_sh[fi] and (
                plane_cap_share_pct[fi] > 1.0 or decap_share_pct[fi - 1] > 1.0
            ):
                shunt_cross_idx = fi
                lo_f, hi_f = frequencies_hz[fi - 1], frequencies_hz[fi]
                denom_d = float(diff_sh[fi] - diff_sh[fi - 1])
                frac_d = float(-diff_sh[fi - 1] / denom_d) if abs(denom_d) > 1.0e-12 else 0.5
                if lo_f > 0.0 and hi_f > lo_f:
                    shunt_crossover_hz = float(
                        10.0 ** (math.log10(lo_f) + frac_d * (math.log10(hi_f) - math.log10(lo_f)))
                    )
                else:
                    shunt_crossover_hz = float(lo_f + frac_d * (hi_f - lo_f))
                shunt_crossover_mohm = float(
                    z_mag_mohm[fi - 1] + frac_d * (z_mag_mohm[fi] - z_mag_mohm[fi - 1])
                )
                break

    # --- Curve Group 3: Noise Injection Spectrum & Victim Coupling + t_r Parameter Sweep ---
    inj_current_a = np.zeros((n_f, n_agg), dtype=np.float64)
    for m, agg in enumerate(active_aggs):
        for fi, freq in enumerate(frequencies_hz):
            inj_current_a[fi, m] = noise_spectrum_current_a(agg, freq)

    # Victim noise voltage spectrum (mV): RSS across active aggressors + per-pair breakdown.
    vic_noise_mv = np.zeros((n_f, n_vic), dtype=np.float64)
    pair_noise_mv = np.zeros((n_f, n_vic, n_agg), dtype=np.float64)
    for j in range(n_vic):
        for m in range(n_agg):
            pair_noise_mv[:, j, m] = np.abs(z_transfer_gnd[:, j, m]) * inj_current_a[:, m] * 1.0e3
        vic_noise_mv[:, j] = np.sqrt(np.sum(pair_noise_mv[:, j, :] ** 2, axis=1))

    balance_passed = worst_residual <= 1e-7 and worst_leakage <= 1e-4
    tr_grid_ns = [0.25, 0.5, 1.0, 2.0, 3.5, 5.0, 10.0, 20.0, 50.0]
    time_domain, tr_peaks = bounce_sweep(
        frequencies_hz, z_transfer_gnd, active_aggs, active_vics, tr_grid_ns, balance_passed
    )
    fsw_grid_hz = derating_grid_hz(
        frequencies_hz, active_aggs, float(cfg.f_min_hz), float(cfg.f_max_hz) * 0.5
    )
    freq_derating = frequency_derating_sweep(
        frequencies_hz, z_transfer_gnd, active_aggs, active_vics, fsw_grid_hz, balance_passed
    )
    waves = {(w["aggressor_id"], w["victim_id"]): w for w in time_domain["waveforms"]}
    # Coupling matrix (all active Aggressor x Victim pairs ranked worst-first).
    coupling_matrix: list[dict[str, Any]] = []
    for j, vic in enumerate(active_vics):
        for m, agg in enumerate(active_aggs):
            z_ji_mohm = np.abs(z_transfer_gnd[:, j, m]) * 1.0e3
            z_dc_mohm = float(z_ji_mohm[0])
            z_pk_i = int(np.argmax(z_ji_mohm))
            v_pk_i = int(np.argmax(pair_noise_mv[:, j, m]))
            spectral_peak = float(pair_noise_mv[v_pk_i, j, m])
            wave = waves.get((agg.port_id, vic.port_id))
            peak_v_mv = wave["peak_abs_mv"] if wave else spectral_peak
            ratio = peak_v_mv / max(vic.noise_budget_mv, 1.0e-3)
            severity = "error" if ratio >= 1.5 else ("warn" if ratio >= 1.0 else "ok")
            coupling_matrix.append(
                {
                    "aggressor_id": agg.port_id,
                    "aggressor_label": agg.label,
                    "victim_id": vic.port_id,
                    "victim_label": vic.label,
                    "victim_kind": vic.kind,
                    "z_dc_mohm": round(z_dc_mohm, 3) if frequencies_hz[0] == 0 else None,
                    "z_peak_mohm": round(float(z_ji_mohm[z_pk_i]), 3),
                    "z_peak_freq_mhz": round(float(frequencies_hz[z_pk_i]) * 1.0e-6, 3),
                    "peak_noise_mv": float(peak_v_mv),
                    "peak_method": "periodic_irfft" if wave else "spectral_envelope",
                    "peak_time_ns": wave["peak_time_ns"] if wave else None,
                    "peak_to_peak_mv": wave["peak_to_peak_mv"] if wave else None,
                    "spectral_peak_mv": spectral_peak,
                    "spectral_peak_freq_mhz": frequencies_hz[v_pk_i] * 1e-6,
                    "peak_noise_freq_mhz": None if wave else frequencies_hz[v_pk_i] * 1e-6,
                    "budget_mv": round(vic.noise_budget_mv, 2),
                    "severity_level": severity,
                }
            )
    coupling_matrix.sort(key=lambda row: (-float(row["peak_noise_mv"]), -float(row["z_peak_mohm"])))

    # Independent sources: compare their actual time peaks, without assuming phase locking.
    tr_series: list[dict[str, Any]] = []
    for j, vic in enumerate(active_vics):
        vals_tr = [round(float(x), 5) for x in tr_peaks[:, j]]
        if not waves:
            vals_tr = [round(float(np.max(vic_noise_mv[:, j])), 5)] * len(tr_grid_ns)
        tr_series.append(
            {
                "id": vic.port_id,
                "label": vic.label,
                "unit": "mV",
                "values": vals_tr,
                "budget_mv": round(vic.noise_budget_mv, 2),
            }
        )

    # --- Select Key Field Snapshot Indices & Spatial Profile Curves ---
    cursor_idx = res_peak_idx
    if cfg.cursor_freq_hz is not None:
        cursor_idx = int(np.argmin([abs(f - float(cfg.cursor_freq_hz)) for f in frequencies_hz]))

    snapshot_indices = sorted(
        {
            0,
            rl_cross_idx,
            peak_idx,
            res_peak_idx,
            cursor_idx,
            *([] if srf_idx is None else [srf_idx]),
            n_f - 1,
        }
    )

    # Spatial profile path: primary aggressor trace if present, else aggressor -> worst victim.
    worst_vic = (
        next(
            (
                v
                for v in active_vics
                if coupling_matrix and v.port_id == coupling_matrix[0]["victim_id"]
            ),
            active_vics[0],
        )
        if active_vics
        else None
    )
    profile_trace_layer: str | None = None
    trace_pts_candidate: list[tuple[float, float]] | None = None
    trace_layer_candidate: str | None = None
    if len(active_aggs[0].trace_path_mm) >= 2:
        pts_prof = list(active_aggs[0].trace_path_mm)
        if math.hypot(
            pts_prof[-1][0] - active_aggs[0].x_mm, pts_prof[-1][1] - active_aggs[0].y_mm
        ) < math.hypot(
            pts_prof[0][0] - active_aggs[0].x_mm, pts_prof[0][1] - active_aggs[0].y_mm
        ):
            pts_prof = pts_prof[::-1]
        cand_layer = active_aggs[0].trace_layer or active_aggs[0].layer
        if _trace_path_has_gnd_span(mesh, pts_prof, cand_layer):
            trace_pts_candidate = pts_prof
            trace_layer_candidate = cand_layer

    if trace_pts_candidate is not None:
        profile_path = trace_pts_candidate
        profile_trace_layer = trace_layer_candidate
        profile_label = f"沿高速/开关走线 {active_aggs[0].associated_net} 投影路径"
    elif (
        worst_vic is not None
        and math.hypot(worst_vic.x_mm - active_aggs[0].x_mm, worst_vic.y_mm - active_aggs[0].y_mm)
        > 0.5
    ):
        profile_path = [
            (active_aggs[0].x_mm, active_aggs[0].y_mm),
            (worst_vic.x_mm, worst_vic.y_mm),
        ]
        profile_label = f"{active_aggs[0].label} → {worst_vic.label}"
    else:
        profile_path = [
            (active_aggs[0].x_mm, active_aggs[0].y_mm),
            (float(ref_anchor["x_mm"]), float(ref_anchor["y_mm"])),
        ]
        profile_label = f"{active_aggs[0].label} → 参考地"

    profile_ref_layer, profile_gap_spans_mm = _detect_reference_gap_spans_mm(
        mesh, profile_path, profile_trace_layer
    )

    snapshots_by_key: dict[str, Any] = {}
    profile_v_series: list[dict[str, Any]] = []
    profile_j_series: list[dict[str, Any]] = []
    profile_dists_mm: list[float] = []

    hf_prof_idx = res_peak_idx if res_peak_idx not in (0, rl_cross_idx) else (n_f - 1)
    profile_pick = [0, rl_cross_idx, hf_prof_idx]
    # Keep unique order while ensuring 3 distinct representative curves when n_f >= 3.
    profile_pick_unique: list[int] = []
    for idx in profile_pick:
        if 0 <= idx < n_f and idx not in profile_pick_unique:
            profile_pick_unique.append(idx)
    if len(profile_pick_unique) < min(3, n_f):
        for cand_fi in (n_f - 1, n_f // 2, 1):
            if 0 <= cand_fi < n_f and cand_fi not in profile_pick_unique:
                profile_pick_unique.append(cand_fi)
            if len(profile_pick_unique) >= min(3, n_f):
                break
    profile_pick_unique.sort()
    for p_fi in profile_pick_unique:
        if p_fi not in snapshot_indices:
            snapshot_indices.append(p_fi)
    snapshot_indices.sort()

    frames = []
    frame_layer_counts = tuple(
        int(np.count_nonzero(mesh.active_mask[i])) for i in range(len(mesh.layer_names))
    )
    frame_via_bounds = (
        np.asarray(
            [seg.edge_start for meta in mesh.via_meta for seg in meta.segments], dtype=np.intp
        ),
        np.asarray(
            [seg.edge_end for meta in mesh.via_meta for seg in meta.segments], dtype=np.intp
        ),
    )
    snapshot_set = set(snapshot_indices)
    for fi in range(n_f):
        if fi in snapshot_set:
            fields = _compute_2d_fields_for_freq(mesh, primary_v_cols[fi], primary_ih_cols[fi])
        else:
            jx, jy = _cell_current_density(mesh, primary_ih_cols[fi])
            fields = (np.abs(primary_v_cols[fi]) * 1e3, None, jx, jy)
        frames.append(
            _pack_field_frame(
                mesh,
                fields,
                primary_via_cols[fi],
                layer_counts=frame_layer_counts,
                via_bounds=frame_via_bounds,
            )
        )
        if fi not in snapshot_set:
            continue
        freq_val = float(frequencies_hz[fi])
        v_mv_3d, j_3d, jx_3d, jy_3d = fields
        layers_snap: dict[str, Any] = {}
        snap_step = 1
        for li, lname in enumerate(mesh.layer_names):
            v_grid, step_v = _downsample_grid_2d(v_mv_3d[li])
            j_grid, _ = _downsample_grid_2d(j_3d[li])
            snap_step = step_v
            v_fin = v_mv_3d[li][np.isfinite(v_mv_3d[li])]
            j_fin = j_3d[li][np.isfinite(j_3d[li])]
            layers_snap[lname] = {
                "v_mv": v_grid,
                "j_a_mm2": j_grid,
                "v_max_mv": round(float(np.max(v_fin)), 4) if len(v_fin) else 0.0,
                "j_max_a_mm2": round(float(np.max(j_fin)), 4) if len(j_fin) else 0.0,
                "vectors": _extract_flow_vectors(mesh, j_3d[li], jx_3d[li], jy_3d[li]),
            }

        snap_key = str(fi)
        snapshots_by_key[snap_key] = {
            "freq_index": fi,
            "freq_hz": freq_val,
            "freq_label": _format_freq_label(freq_val),
            "step": snap_step,
            "layers": layers_snap,
        }

        if fi in profile_pick_unique:
            dists, pv, pj = _sample_spatial_profile(
                mesh,
                v_mv_3d,
                j_3d,
                profile_path,
                v_complex_col=primary_v_cols[fi] if profile_trace_layer is not None else None,
                trace_layer=profile_trace_layer,
            )
            profile_dists_mm = dists
            if freq_val == 0.0:
                tag = "DC (0 Hz)"
            else:
                kind = "扫频样点"
                if fi == anti_idx and balance_passed:
                    kind = "反谐振峰"
                elif fi == peak_idx and balance_passed:
                    kind = "阻抗峰值"
                elif fi == rl_cross_idx and rl_crossover_hz is not None and balance_passed:
                    kind = "阻感交越"
                tag = f"{kind} ({_format_freq_label(freq_val)})"
            profile_v_series.append(
                {"id": f"prof_v_{fi}", "label": tag, "freq_hz": freq_val, "values": pv}
            )
            profile_j_series.append(
                {"id": f"prof_j_{fi}", "label": tag, "freq_hz": freq_val, "values": pj}
            )

    # --- Structured Engineering Findings ---
    findings: list[dict[str, Any]] = []
    for row in coupling_matrix:
        if row["severity_level"] != "ok":
            vic_obj = next((v for v in active_vics if v.port_id == row["victim_id"]), None)
            location = (
                f"t = {row['peak_time_ns']:.3f} ns"
                if row["peak_time_ns"] is not None
                else _format_freq_label(row["peak_noise_freq_mhz"] * 1e6)
            )
            findings.append(
                {
                    "rule_code": "GND_NOISE_BOUNCE",
                    "severity_level": row["severity_level"],
                    "title": f"{row['victim_label']} 感应地弹偏高 ({row['peak_noise_mv']:.1f} mV)",
                    "measured": (f"{row['peak_noise_mv']:.2f} mV @ {location}"),
                    "limit": f"≤ {row['budget_mv']:g} mV",
                    "aggressor_id": row["aggressor_id"],
                    "victim_id": row["victim_id"],
                    "x_mm": round(vic_obj.x_mm, 3) if vic_obj else 0.0,
                    "y_mm": round(vic_obj.y_mm, 3) if vic_obj else 0.0,
                    "layer": vic_obj.layer if vic_obj else mesh.layer_names[0],
                    "explanation": (
                        f"「{row['aggressor_label']}」经地铜皮公共阻抗耦合至"
                        f"「{row['victim_label']}」，峰值 |Z21| 为 {row['z_peak_mohm']:.1f} mΩ。"
                    ),
                    "fix_suggestion": (
                        "建议在攻击源与敏感端之间补充 GND 缝合过孔、检查并弥合下方"
                        "地平面缝隙，并在攻击源就近增加低 ESL 退耦电容。"
                    ),
                }
            )
    if balance_passed and anti_idx is not None and float(z_mag_mohm[anti_idx]) > max(
        3.0 * float(z_mag_mohm[0]), 250.0
    ):
        findings.append(
            {
                "rule_code": "GND_PLANE_ANTIRESONANCE",
                "severity_level": "warn",
                "title": (
                    f"地平面反谐振峰 ({_format_freq_label(res_peak_hz)} · "
                    f"{z_mag_mohm[anti_idx]:.1f} mΩ)"
                ),
                "measured": f"{z_mag_mohm[anti_idx]:.1f} mΩ @ {_format_freq_label(res_peak_hz)}",
                "limit": "建议平滑抑制高 Q 阻抗尖峰",
                "x_mm": round(active_aggs[0].x_mm, 3),
                "y_mm": round(active_aggs[0].y_mm, 3),
                "layer": active_aggs[0].layer,
                "explanation": (
                    "阻抗幅值出现局部峰值，邻近采样点的电抗由感性转为容性。"
                    "请加密该频段，核对回路电感、去耦支路和层间电容的影响。"
                ),
                "fix_suggestion": (
                    "组合不同容值（如 100 nF + 10 nF + 1 nF）小封装电容并在热点处加密缝合地过孔。"
                ),
            }
        )

    # --- Assemble 4 Structured Curve Payloads ---
    layer_share_curves = {
        "x_label": "频率",
        "x_unit": "Hz",
        "x_scale": "log",
        "y_label": "回流电流分流占比",
        "y_unit": "%",
        "frequencies_hz": list(frequencies_hz),
        "layer_series": [
            {
                "id": f"layer_{lname}",
                "label": f"{lname} 铜层回流",
                "layer": lname,
                "values": [round(float(v), 2) for v in layer_share_pct[:, li]],
            }
            for li, lname in enumerate(mesh.layer_names)
        ],
        "shunt_series": [
            {
                "id": "via_vertical",
                "label": "缝合过孔跨层分流",
                "values": [round(float(v), 2) for v in via_share_pct],
            },
            {
                "id": "decap_shunt",
                "label": "去耦电容回流分流",
                "values": [round(float(v), 2) for v in decap_share_pct],
            },
            {
                "id": "plane_cap_shunt",
                "label": "层间分布电容位移流",
                "values": [round(float(v), 2) for v in plane_cap_share_pct],
            },
        ],
    }

    impedance_component_curves = {
        "x_label": "频率",
        "x_unit": "Hz",
        "x_scale": "log",
        "y_label": "等效阻抗分量",
        "y_unit": "mΩ",
        "y_scale": "log",
        "aggressor_id": active_aggs[0].port_id,
        "frequencies_hz": list(frequencies_hz),
        "series": [
            {
                "id": "z_mag",
                "label": "|Z_eff(f)| 总阻抗",
                "values": [round(float(v), 4) for v in z_mag_mohm],
            },
            {
                "id": "r_eff",
                "label": "R_eff(f) 电阻分量",
                "values": [round(float(v), 4) for v in r_eff_mohm],
            },
            {
                "id": "xl_eff",
                "label": "ωL_eff(f) 感抗分量",
                "values": [round(float(v), 4) for v in xl_mohm],
            },
            {
                "id": "xc_eff",
                "label": "(ωC_eff)⁻¹ 容抗分量",
                "values": [round(float(v), 4) for v in xc_mohm],
            },
        ],
    }

    transfer_z_series: list[dict[str, Any]] = [
        {
            "id": f"z11_{active_aggs[0].port_id}",
            "label": f"自阻抗 |Z11| ({active_aggs[0].label})",
            "kind": "self",
            "values_mohm": [round(float(v), 4) for v in z_mag_mohm],
            "phase_deg": [round(float(math.degrees(np.angle(c))), 2) for c in z0],
        }
    ]
    for j, vic in enumerate(active_vics):
        zj = z_transfer_gnd[:, j, 0]
        transfer_z_series.append(
            {
                "id": f"z21_{vic.port_id}",
                "label": f"转移阻抗 |Z21| → {vic.label}",
                "kind": "transfer",
                "victim_id": vic.port_id,
                "values_mohm": [round(float(abs(c) * 1.0e3), 4) for c in zj],
                "phase_deg": [round(float(math.degrees(np.angle(c))), 2) for c in zj],
            }
        )

    transfer_z_curves = {
        "x_label": "频率",
        "x_unit": "Hz",
        "x_scale": "log",
        "y_label": "端口阻抗幅值",
        "y_unit": "mΩ",
        "y_scale": "log",
        "frequencies_hz": list(frequencies_hz),
        "series": transfer_z_series,
        "complex_pairs": [
            {
                "aggressor_id": agg.port_id,
                "victim_id": vic.port_id,
                "real_mohm": (z_transfer_gnd[:, j, m].real * 1e3).tolist(),
                "imag_mohm": (z_transfer_gnd[:, j, m].imag * 1e3).tolist(),
            }
            for j, vic in enumerate(active_vics)
            for m, agg in enumerate(active_aggs)
        ],
    }

    noise_curves = {
        "x_label": "频率",
        "x_unit": "Hz",
        "x_scale": "log",
        "y_label": "感应地弹噪声",
        "y_unit": "mV",
        "frequencies_hz": list(frequencies_hz),
        "injected_envelope_ma": [
            {
                "id": agg.port_id,
                "label": f"注入谱 {agg.label}",
                "values": [round(float(v * 1.0e3), 3) for v in inj_current_a[:, m]],
            }
            for m, agg in enumerate(active_aggs)
        ],
        "victim_series_mv": [
            {
                "id": vic.port_id,
                "label": vic.label,
                "budget_mv": round(vic.noise_budget_mv, 2),
                "values": [float(v) for v in vic_noise_mv[:, j]],
            }
            for j, vic in enumerate(active_vics)
        ],
    }

    tr_sweep_curves = {
        "x_label": "噪声脉冲上升时间 t_r",
        "x_unit": "ns",
        "x_scale": "log",
        "y_label": "敏感端峰值地弹",
        "y_unit": "mV",
        "tr_ns": tr_grid_ns,
        "series": tr_series,
        "freq_derating": freq_derating,
    }

    spatial_profile_curves = {
        "path_label": profile_label,
        "path_points_mm": [[round(p[0], 3), round(p[1], 3)] for p in profile_path],
        "reference_layer": profile_ref_layer,
        "gap_spans_mm": profile_gap_spans_mm,
        "x_label": "沿路径距离",
        "x_unit": "mm",
        "distances_mm": profile_dists_mm,
        "voltage_mv_series": profile_v_series,
        "current_density_series": profile_j_series,
    }

    peak_transfer_mohm = (
        max(float(row["z_peak_mohm"]) for row in coupling_matrix) if coupling_matrix else 0.0
    )
    peak_victim_mv = (
        max(float(row["peak_noise_mv"]) for row in coupling_matrix) if coupling_matrix else 0.0
    )
    worst_victim_label = coupling_matrix[0]["victim_label"] if coupling_matrix else ""
    if not balance_passed:
        # Incompatible floating injections remain visible in the physical KCL audit.
        findings.clear()
        coupling_matrix.clear()
        findings.append(
            {
                "severity_level": "warn",
                "rule_code": "GND_NUMERICAL_BALANCE",
                "title": "回流解受数值残差或人工泄漏支路影响",
                "measured": (
                    f"KCL 残差 {worst_residual * 1e6:.3g} µA，"
                    f"人工泄漏 {worst_leakage * 1e6:.3g} µA（注入 1 A）"
                ),
                "limit": "KCL 残差 ≤ 0.1 µA，人工泄漏 ≤ 100 µA（注入 1 A）",
                "explanation": "电压和电流图仅供排查连通性，已停用本次扫描的峰值排名。",
                "fix_suggestion": "请核对参考点与实际连接。",
            }
        )
    if not dc_valid:
        findings.append(
            {
                "severity_level": "warn",
                "rule_code": "GND_FLOATING_PORT",
                "title": "端口与参考地之间缺少直流通路",
                "measured": f"{len(unreferenced)} 个激励端口，{len(floating_victims)} 个受扰端口",
                "limit": "0 个直流悬空端口",
                "explanation": "所选端口与参考地不在同一导电连通分量内，已跳过直流指标。",
                "fix_suggestion": "请核对焊盘、过孔、参考地与网格连通性。",
            }
        )
    health_level = (
        "error"
        if any(f.get("severity_level") == "error" for f in findings)
        else ("warn" if findings else "ok")
    )

    # Per-via return current sharing breakdown at DC, crossover, and resonance/cursor frequencies.
    via_return_shares: list[dict[str, Any]] = []
    if mesh.via_meta and primary_via_cols:
        sample_f_idxs = sorted({0, int(rl_cross_idx), int(cursor_idx), n_f - 1})
        per_via_mags = np.zeros((len(sample_f_idxs), len(mesh.via_meta)), dtype=np.float64)
        for s_k, f_idx in enumerate(sample_f_idxs):
            v_col = primary_via_cols[f_idx]
            for v_i, meta in enumerate(mesh.via_meta):
                seg_mags = [
                    abs(complex(np.sum(v_col[seg.edge_start : seg.edge_end])))
                    for seg in meta.segments
                ]
                per_via_mags[s_k, v_i] = max(seg_mags, default=0.0)
        totals_s = np.maximum(np.sum(per_via_mags, axis=1), 1.0e-15)
        dc_col_idx = 0
        hf_col_idx = len(sample_f_idxs) - 1
        for v_i, meta in enumerate(mesh.via_meta):
            if not meta.segments:
                continue
            via_return_shares.append(
                {
                    "via_id": meta.via.via_id,
                    "x_mm": round(float(meta.via.x_mm), 3),
                    "y_mm": round(float(meta.via.y_mm), 3),
                    "drill_mm": round(float(meta.via.drill_mm), 3),
                    "dc_current_a": round(float(per_via_mags[dc_col_idx, v_i]), 5),
                    "dc_share_pct": round(
                        float(100.0 * per_via_mags[dc_col_idx, v_i] / totals_s[dc_col_idx]), 2
                    ),
                    "hf_current_a": round(float(per_via_mags[hf_col_idx, v_i]), 5),
                    "hf_share_pct": round(
                        float(100.0 * per_via_mags[hf_col_idx, v_i] / totals_s[hf_col_idx]), 2
                    ),
                }
            )
        via_return_shares.sort(key=lambda item: (-item["hf_share_pct"], -item["dc_share_pct"]))

    summary = {
        "gnd_net": gnd_net,
        "active_aggressors": n_agg,
        "active_victims": n_vic,
        "decap_count": len(mesh.decap_specs),
        "unbound_decaps": sorted(
            {c.refdes for c in (ident.decaps if cfg.decaps is None else cfg.decaps)}
            - {c.refdes for c in mesh.decap_specs}
        ) if cfg.include_decaps else [],
        "distributed_decaps": int(np.count_nonzero(np.diff(mesh.decap_ports.incidence.indptr) > 2)),
        "mounting_resolved": sum(
            (cap.mounting or {}).get("method") == "coupled_copper" for cap in mesh.decap_specs
        ),
        "stitching_via_count": mesh.via_count,
        "via_return_shares": via_return_shares[:24],
        "cavity_pairs": mesh.planes.pairs,
        "cavity_accuracy": tags("plane_cavity")["accuracy"],
        "mounting_accuracy": tags("mounting_esl")["accuracy"],
        "ideal_supply_rails": list(mesh.ideal_rails),
        "balance_passed": balance_passed,
        "max_kcl_residual_a": worst_residual,
        "max_leakage_a_per_amp": worst_leakage,
        "sweep_solver": "krylov" if use_krylov else "gmres" if reused else "direct",
        "sweep_backend": plan.backend if parallel else "thread" if direct_threads > 1 else "serial",
        "sweep_workers": plan.workers if parallel else max(1, direct_threads),
        "gmres_reused_points": reused,
        "krylov_rank": krylov_rank,
        "anchor_frequencies_hz": anchors_used,
        "direct_fallback_hz": fallbacks,
        "reduced_points": reduced_points,
        "refinement_points": n_f - original_count,
        "ac_floating_components": ac_pattern.gauges if ac_pattern else 0,
        "dc_component_count": int(np.max(mesh.dc_labels)) + 1,
        "floating_aggressors": unreferenced,
        "floating_victims": floating_victims,
        "z_dc_self_mohm": round(float(z_mag_mohm[0]), 3) if frequencies_hz[0] == 0 else None,
        "z_peak_self_mohm": round(band_peak_self_mohm, 3),
        "gnd_rl_crossover_mhz": round(rl_crossover_hz * 1.0e-6, 6) if rl_crossover_hz else None,
        "gnd_shunt_crossover_mhz": round(shunt_crossover_hz * 1.0e-6, 4)
        if shunt_crossover_hz is not None
        else None,
        "gnd_impedance_peak_mhz": float(frequencies_hz[peak_idx]) * 1.0e-6,
        "gnd_peak_resonance_mhz": res_peak_hz * 1.0e-6 if anti_idx is not None else None,
        "z_antiresonance_mohm": float(z_mag_mohm[anti_idx]) if anti_idx is not None else None,
        "gnd_srf_mhz": round(float(frequencies_hz[srf_idx]) * 1.0e-6, 3)
        if srf_idx is not None
        else None,
        "peak_gnd_transfer_z_mohm": round(peak_transfer_mohm, 3),
        "peak_victim_gnd_noise_mv": float(peak_victim_mv),
        "peak_time_domain_mv": max((w["peak_abs_mv"] for w in waves.values()), default=None),
        "worst_victim_label": worst_victim_label,
        "health_level": health_level,
        "findings_count": len(findings),
    }

    markers = {
        "rl_crossover_hz": rl_crossover_hz,
        "rl_crossover_index": int(rl_cross_idx) if rl_crossover_hz else None,
        "srf_hz": float(frequencies_hz[srf_idx]) if srf_idx is not None else None,
        "srf_index": int(srf_idx) if srf_idx is not None else None,
        "shunt_crossover_hz": shunt_crossover_hz,
        "shunt_crossover_index": int(shunt_cross_idx) if shunt_cross_idx is not None else None,
        "shunt_crossover_mohm": round(shunt_crossover_mohm, 3)
        if shunt_crossover_mohm is not None
        else None,
        "antiresonance_hz": res_peak_hz if anti_idx is not None else None,
        "antiresonance_index": anti_idx,
        "impedance_peak_hz": float(frequencies_hz[peak_idx]),
        "impedance_peak_index": int(peak_idx),
        "default_cursor_index": int(cursor_idx),
        "default_cursor_hz": float(frequencies_hz[cursor_idx]),
    }

    if not balance_passed:
        for key in (
            "z_peak_self_mohm",
            "gnd_rl_crossover_mhz",
            "gnd_impedance_peak_mhz",
            "gnd_peak_resonance_mhz",
            "z_antiresonance_mohm",
            "gnd_srf_mhz",
            "peak_gnd_transfer_z_mohm",
            "peak_victim_gnd_noise_mv",
        ):
            summary[key] = None
        summary["worst_victim_label"] = ""
        for key in markers:
            if not key.startswith("default_cursor"):
                markers[key] = None
    from eprjphys.solvers.return_sites import trial_sites

    field_snapshots = {
        "trial_vias": trial_sites(board, mesh, gnd_net),
        "diagnostic_only": not balance_passed,
        "bounds_mm": [
            round(float(mesh.x_coords_mm[0] - 0.5 * mesh.dx_mm), 3),
            round(float(mesh.y_coords_mm[0] - 0.5 * mesh.dy_mm), 3),
            round(float(mesh.x_coords_mm[-1] + 0.5 * mesh.dx_mm), 3),
            round(float(mesh.y_coords_mm[-1] + 0.5 * mesh.dy_mm), 3),
        ],
        "layer_names": list(mesh.layer_names),
        "available_indices": [int(i) for i in snapshot_indices],
        "snapshots": snapshots_by_key,
        "grid": _field_grid(mesh, cfg),
        "frames": frames,
    }

    local_returns = []
    if balance_passed and (board.traces or board.vias):
        if tracker is not None:
            tracker.update_subprogress("gnd_scan_full", 0.4, "检查跨分割与换层回流路径")
        # Local 1 A probes are independent of the driver/supply ports used for Z21.
        active_nets = {
            a.associated_net
            for a in active_aggs
            if a.associated_net
            and a.associated_net != gnd_net
            and not is_config_or_control_net(a.associated_net)
            and not _is_dc_supply_rail_net(board, a.associated_net)
        }
        high_speed = board_high_speed_nets(
            board, {item.net for group in (board.traces, board.vias) for item in group}
        )
        required_nets = {n for n in (active_nets | high_speed) if not is_unassigned_net_name(n)}
        if return_geometry is None:
            crossings = scan_return_geometry(board, sorted(required_nets)).crossings
        else:
            scanned_nets = getattr(return_geometry, "scanned_nets", None)
            if scanned_nets is None:
                crossings = list(return_geometry.crossings)
            else:
                missing_nets = sorted(required_nets - set(scanned_nets))
                crossings = [c for c in return_geometry.crossings if c.net in required_nets]
                if missing_nets:
                    delta = scan_return_geometry(board, missing_nets)
                    crossings.extend(delta.crossings)
                    crossings.sort(key=crossing_sort_key)
        # Avoid evaluating high-speed return crossings at DC or 10 kHz unless requested.
        if cfg.cursor_freq_hz is not None and cfg.cursor_freq_hz > 0.0:
            local_freq = frequencies_hz[cursor_idx] or next(f for f in frequencies_hz if f > 0)
        elif frequencies_hz[-1] >= 1.0e6:
            target_lf = min(100.0e6, float(frequencies_hz[-1]))
            ac_fs = [f for f in frequencies_hz if f > 0.0]
            local_freq = min(ac_fs, key=lambda f: abs(f - target_lf))
        else:
            local_freq = frequencies_hz[cursor_idx] or next(f for f in frequencies_hz if f > 0)
        selected = crossings[:12]
        check_solver_cancelled()
        if tracker is not None:
            tracker.update_subprogress("gnd_scan_full", 0.85, "核对局部回流阻抗")
        local = evaluate_crossings(board, selected, local_freq, cfg=cfg, mesh=mesh, gnd=gnd_net)
        local_returns = [
            dict(
                net=c.net,
                kind=c.kind.value,
                layer=c.layer,
                suggested_stitching_via_mm=(
                    list(c.suggested_stitching_via_mm) if row["status"] == "compared" else None
                ),
                **row,
            )
            for c, row in zip(selected, local, strict=True)
        ]
    return GndReturnScanResult(
        local_returns=local_returns,
        board_name=board.name,
        gnd_net=gnd_net,
        layer_names=mesh.layer_names,
        dx_mm=mesh.dx_mm,
        dy_mm=mesh.dy_mm,
        active_gnd_cells=mesh.n_gnd_nodes,
        active_cavity_cells=len(mesh.planes.coords),
        frequencies_hz=frequencies_hz,
        aggressors=aggressors,
        victims=victims,
        decaps=list(mesh.decap_specs),
        reference_anchor=ref_anchor,
        summary=summary,
        markers=markers,
        layer_share_curves=layer_share_curves,
        impedance_component_curves=impedance_component_curves,
        transfer_z_curves=transfer_z_curves,
        noise_curves=noise_curves,
        time_domain=time_domain,
        tr_sweep_curves=tr_sweep_curves,
        spatial_profile_curves=spatial_profile_curves,
        coupling_matrix=coupling_matrix,
        findings=findings,
        field_snapshots=field_snapshots,
        notes=list(ident.notes)
        + (["部分电源网未导出平面，去耦电容接至理想交流电源端。"] if mesh.ideal_rails else []),
    )


def _parse_aggressor_dict(raw: Mapping[str, Any], idx: int) -> NoiseAggressorSpec:
    kind_raw = str(raw.get("kind") or "custom").strip().lower()
    kind: AggressorKind = (
        kind_raw
        if kind_raw in ("switching_power", "high_speed_io", "transient_load", "custom")
        else "custom"
    )  # type: ignore[assignment]
    wf_raw = str(raw.get("waveform") or "trapezoid").strip().lower()
    waveform: WaveformMode = (
        wf_raw if wf_raw in ("trapezoid", "unit_ac", "single_tone") else "trapezoid"
    )  # type: ignore[assignment]
    f_hz = raw.get("fundamental_hz")
    if f_hz is None and raw.get("fundamental_mhz") is not None:
        f_hz = float(raw["fundamental_mhz"]) * 1.0e6
    raw_trace = raw.get("trace_path_mm")
    t_path: list[tuple[float, float]] = []
    if isinstance(raw_trace, Sequence) and not isinstance(raw_trace, (str, bytes)):
        for pt in raw_trace:
            if isinstance(pt, Sequence) and len(pt) >= 2:
                t_path.append((float(pt[0]), float(pt[1])))
    conf_val = float(raw.get("confidence", 1.0))
    conf_lvl_raw = str(raw.get("confidence_level") or "").strip().lower()
    conf_lvl: ConfidenceLevel = (
        conf_lvl_raw
        if conf_lvl_raw in ("high", "medium", "low")
        else _confidence_level_from_score(conf_val)
    )  # type: ignore[assignment]
    wf_src_raw = str(raw.get("waveform_source") or "").strip().lower()
    wf_assumed = bool(raw.get("waveform_assumed", wf_src_raw == "heuristic_default"))
    wf_source: WaveformSource = (
        wf_src_raw
        if wf_src_raw in _VALID_WAVEFORM_SOURCES
        else ("heuristic_default" if wf_assumed else "user")
    )  # type: ignore[assignment]
    wf_conf_raw = str(raw.get("waveform_confidence") or "").strip().lower()
    wf_conf: ConfidenceLevel | None = (
        wf_conf_raw if wf_conf_raw in ("high", "medium", "low") else None
    )  # type: ignore[assignment]
    return NoiseAggressorSpec(
        port_id=str(raw.get("port_id") or f"agg_custom_{idx}"),
        label=str(raw.get("label") or raw.get("port_id") or f"自定义注入源 {idx + 1}"),
        kind=kind,
        layer=str(raw.get("layer") or "TopLayer"),
        x_mm=float(raw.get("x_mm", 0.0)),
        y_mm=float(raw.get("y_mm", 0.0)),
        refdes=str(raw.get("refdes") or ""),
        pin=str(raw.get("pin") or ""),
        associated_net=str(raw.get("associated_net") or ""),
        enabled=bool(raw.get("enabled", True)),
        waveform=waveform,
        current_peak_a=max(0.0, float(raw.get("current_peak_a", 0.5))),
        fundamental_hz=max(1.0e3, float(f_hz if f_hz is not None else 1.0e6)),
        rise_time_ns=max(0.05, float(raw.get("rise_time_ns", 5.0))),
        duty_cycle=min(0.95, max(0.05, float(raw.get("duty_cycle", 0.5)))),
        confidence=conf_val,
        confidence_level=conf_lvl,
        waveform_assumed=wf_assumed,
        waveform_source=wf_source,
        waveform_confidence=wf_conf,
        waveform_basis=str(raw.get("waveform_basis") or ""),
        part_family=str(raw.get("part_family") or ""),
        datasheet_ref=str(raw.get("datasheet_ref") or ""),
        aggressor_class=str(raw.get("aggressor_class") or ""),
        reason=str(raw.get("reason") or "手动注入端口"),
        trace_path_mm=tuple(t_path),
        trace_layer=str(raw.get("trace_layer") or ""),
    )


def _parse_victim_dict(raw: Mapping[str, Any], idx: int) -> NoiseVictimSpec:
    kind_raw = str(raw.get("kind") or "custom").strip().lower()
    kind: VictimKind = (
        kind_raw
        if kind_raw in ("analog_ref", "clock_pll", "connector_cm", "digital_ref", "custom")
        else "custom"
    )  # type: ignore[assignment]
    vic_conf_raw = str(raw.get("victim_confidence") or "").strip().lower()
    vic_conf: ConfidenceLevel | None = (
        vic_conf_raw if vic_conf_raw in ("high", "medium", "low") else None
    )  # type: ignore[assignment]
    return NoiseVictimSpec(
        port_id=str(raw.get("port_id") or f"vic_custom_{idx}"),
        label=str(raw.get("label") or raw.get("port_id") or f"自定义敏感端 {idx + 1}"),
        kind=kind,
        layer=str(raw.get("layer") or "TopLayer"),
        x_mm=float(raw.get("x_mm", 0.0)),
        y_mm=float(raw.get("y_mm", 0.0)),
        refdes=str(raw.get("refdes") or ""),
        pin=str(raw.get("pin") or ""),
        associated_net=str(raw.get("associated_net") or ""),
        enabled=bool(raw.get("enabled", True)),
        noise_budget_mv=max(0.1, float(raw.get("noise_budget_mv", 15.0))),
        confidence=float(raw.get("confidence", 1.0)),
        reason=str(raw.get("reason") or "手动观测端口"),
        victim_source=str(raw.get("victim_source") or "user"),
        victim_confidence=vic_conf,
        victim_basis=str(raw.get("victim_basis") or ""),
        part_family=str(raw.get("part_family") or ""),
        datasheet_ref=str(raw.get("datasheet_ref") or ""),
    )


def _parse_decap_dict(raw: Mapping[str, Any], idx: int) -> DecapElement:
    c_f = raw.get("capacitance_f")
    if c_f is None:
        c_f = float(raw.get("capacitance_nf", 100.0)) * 1.0e-9
    nom_f = raw.get("nominal_f")
    if nom_f is None and raw.get("nominal_nf") is not None:
        nom_f = float(raw["nominal_nf"]) * 1.0e-9
    esl_h = raw.get("esl_h")
    if esl_h is None:
        esl_h = float(raw.get("esl_nh", 0.75)) * 1.0e-9
    esr_ohm = raw.get("esr_ohm")
    if esr_ohm is None:
        esr_ohm = float(raw.get("esr_mohm", 25.0)) * 1.0e-3

    def contact(key):
        item = raw.get(key)
        if isinstance(item, (tuple, list)) and len(item) == 3:
            return str(item[0]), float(item[1]), float(item[2])
        return None

    dc_conf_raw = str(raw.get("decap_confidence") or "medium").strip().lower()
    dc_conf: ConfidenceLevel = (
        dc_conf_raw if dc_conf_raw in ("high", "medium", "low") else "medium"
    )  # type: ignore[assignment]
    return DecapElement(
        mounting=raw["mounting"] if isinstance(raw.get("mounting"), dict) else None,
        power_contact=contact("power_contact"),
        ground_contact=contact("ground_contact"),
        mounting_esl_h=max(0.0, min(float(esl_h), float(raw.get("mounting_esl_nh", 0.0)) * 1e-9)),
        mounting_area_mm2=max(0.0, float(raw.get("mounting_area_mm2", 0.0))),
        refdes=str(raw.get("refdes") or f"C_EXT_{idx + 1}"),
        power_net=str(raw.get("power_net") or "PWR"),
        gnd_net=str(raw.get("gnd_net") or "GND"),
        layer=str(raw.get("layer") or "TopLayer"),
        x_mm=float(raw.get("x_mm", 0.0)),
        y_mm=float(raw.get("y_mm", 0.0)),
        capacitance_f=max(1.0e-13, float(c_f)),
        esl_h=max(0.0, float(esl_h)),
        esr_ohm=max(1.0e-4, float(esr_ohm)),
        value_text=str(raw.get("value") or ""),
        footprint=str(raw.get("footprint") or ""),
        nominal_f=float(nom_f) if nom_f is not None else None,
        dielectric=str(raw.get("dielectric") or "unknown"),
        decap_source=str(raw.get("decap_source") or "user"),
        decap_confidence=dc_conf,
        decap_basis=str(raw.get("decap_basis") or ""),
    )


def parse_gnd_scan_config(
    raw: Mapping[str, Any] | None, *, strict_bounds: bool = False
) -> GndReturnScanConfig:
    """Parse a sweep config. Strict request callers reject values outside the scan bounds."""
    budget = current_performance_budget()
    if not raw:
        if budget is not None:
            return GndReturnScanConfig(max_ac_cells=max(30_000, int(budget.max_ac_cells)))
        return GndReturnScanConfig()

    f_min = raw.get("f_min_hz")
    if f_min is None and raw.get("f_min_khz") is not None:
        f_min = float(raw["f_min_khz"]) * 1.0e3
    f_max = raw.get("f_max_hz")
    if f_max is None and raw.get("f_max_mhz") is not None:
        f_max = float(raw["f_max_mhz"]) * 1.0e6

    f_min_hz = float(f_min if f_min is not None else 1.0e4)
    f_max_hz = float(f_max if f_max is not None else 3.0e8)
    dx_val = float(raw.get("dx_mm", 1.5))
    if strict_bounds:
        if not GND_SCAN_MIN_HZ <= f_min_hz <= GND_SCAN_MAX_HZ:
            raise ValueError("f_min_hz must be between 1e-12 Hz and 1 GHz.")
        if not GND_SCAN_MIN_HZ <= f_max_hz <= GND_SCAN_MAX_HZ:
            raise ValueError("f_max_hz must be between 1e-12 Hz and 1 GHz.")
        if f_max_hz <= f_min_hz:
            raise ValueError("f_max_hz must be greater than f_min_hz.")
        if not GND_SCAN_MIN_DX_MM <= dx_val <= GND_SCAN_MAX_DX_MM:
            raise ValueError("dx_mm must be between 0.1 mm and 5 mm.")
    max_cells_cap = max(30_000, int(budget.max_ac_cells)) if budget is not None else 30_000
    raw_max_cells = raw.get("max_ac_cells")
    if raw_max_cells is None:
        max_cells = max_cells_cap if budget is not None else DEFAULT_MAX_AC_CELLS
    else:
        max_cells = int(raw_max_cells)
    solver = str(raw.get("sweep_solver", "auto"))
    if solver == "iterative":
        solver = "krylov"
    if solver not in ("auto", "direct", "krylov"):
        raise ValueError("Unknown sweep_solver.")

    aggs: list[NoiseAggressorSpec] | None = None
    raw_agg_meta = raw.get("aggressor_meta")
    agg_meta_map = raw_agg_meta if isinstance(raw_agg_meta, Mapping) else {}
    if isinstance(raw.get("aggressors"), Sequence) and not isinstance(
        raw["aggressors"], (str, bytes)
    ):
        aggs = []
        for i, item in enumerate(raw["aggressors"]):
            if not isinstance(item, Mapping):
                continue
            pid = str(item.get("port_id") or f"agg_custom_{i}")
            extra_meta = agg_meta_map.get(pid)
            merged_item = (
                {**extra_meta, **item} if isinstance(extra_meta, Mapping) else item
            )
            aggs.append(_parse_aggressor_dict(merged_item, i))

    vics: list[NoiseVictimSpec] | None = None
    raw_vic_meta = raw.get("victim_meta")
    vic_meta_map = raw_vic_meta if isinstance(raw_vic_meta, Mapping) else {}
    if isinstance(raw.get("victims"), Sequence) and not isinstance(raw["victims"], (str, bytes)):
        vics = []
        for i, item in enumerate(raw["victims"]):
            if not isinstance(item, Mapping):
                continue
            vid = str(item.get("port_id") or f"vic_custom_{i}")
            extra_vmeta = vic_meta_map.get(vid)
            merged_vitem = {**extra_vmeta, **item} if isinstance(extra_vmeta, Mapping) else item
            vics.append(_parse_victim_dict(merged_vitem, i))

    dcaps: list[DecapElement] | None = None
    if isinstance(raw.get("decaps"), Sequence) and not isinstance(raw["decaps"], (str, bytes)):
        dcaps = [
            _parse_decap_dict(item, i)
            for i, item in enumerate(raw["decaps"])
            if isinstance(item, Mapping)
        ]

    ref_pt: tuple[str, float, float] | None = None
    raw_ref = raw.get("reference_point")
    if (
        isinstance(raw_ref, Mapping)
        and raw_ref.get("x_mm") is not None
        and raw_ref.get("y_mm") is not None
    ):
        ref_pt = (
            str(raw_ref.get("layer") or "TopLayer"),
            float(raw_ref["x_mm"]),
            float(raw_ref["y_mm"]),
        )

    raw_gnd = raw.get("gnd_net")
    gnd_net = str(raw_gnd).strip() if isinstance(raw_gnd, str) and raw_gnd.strip() else None

    raw_cur = raw.get("cursor_freq_hz")
    cursor_hz = float(raw_cur) if raw_cur is not None else None

    return GndReturnScanConfig(
        gnd_net=gnd_net,
        f_min_hz=max(GND_SCAN_MIN_HZ, f_min_hz),
        f_max_hz=min(GND_SCAN_MAX_HZ, max(GND_SCAN_MIN_HZ, f_max_hz)),
        n_points=min(81, max(7, int(raw.get("n_points", 33)))),
        include_dc=bool(raw.get("include_dc", True)),
        dx_mm=min(GND_SCAN_MAX_DX_MM, max(GND_SCAN_MIN_DX_MM, dx_val)),
        ambient_temp_c=float(raw.get("ambient_temp_c", 25.0)),
        include_skin_effect=bool(raw.get("include_skin_effect", True)),
        include_inductance=bool(raw.get("include_inductance", True)),
        include_plane_capacitance=bool(raw.get("include_plane_capacitance", True)),
        include_decaps=bool(raw.get("include_decaps", True)),
        include_trace_mutual=bool(raw.get("include_trace_mutual", True)),
        subtract_foreign_via_antipads=bool(raw.get("subtract_foreign_via_antipads", True)),
        antipad_clearance_mm=max(0.0, float(raw.get("antipad_clearance_mm", 0.1))),
        default_board_thickness_mm=max(0.2, float(raw.get("default_board_thickness_mm", 1.6))),
        max_ac_cells=min(max_cells_cap, max(500, max_cells)),
        sweep_solver=solver,
        max_refinement_points=min(32, max(0, int(raw.get("max_refinement_points", 8)))),
        cursor_freq_hz=cursor_hz,
        aggressors=aggs,
        victims=vics,
        decaps=dcaps,
        reference_point=ref_pt,
    )


def _format_freq_label(freq_hz: float) -> str:
    if freq_hz <= 0.0:
        return "DC"
    if freq_hz < 1:
        return f"{freq_hz:.3g} Hz"
    if freq_hz >= 1.0e9:
        return f"{freq_hz * 1.0e-9:.2f} GHz"
    if freq_hz >= 1.0e6:
        return f"{freq_hz * 1.0e-6:.2f} MHz"
    if freq_hz >= 1.0e3:
        return f"{freq_hz * 1.0e-3:.1f} kHz"
    return f"{freq_hz:.0f} Hz"


__all__ = [
    "AggressorKind",
    "ConfidenceLevel",
    "DecapElement",
    "GndNoiseIdentification",
    "GndReturnScanConfig",
    "GndReturnScanResult",
    "NoiseAggressorSpec",
    "NoiseVictimSpec",
    "VictimKind",
    "WaveformMode",
    "WaveformSource",
    "auto_identify_gnd_noise_setup",
    "build_frequency_grid",
    "decap_admittance_s",
    "evaluate_crossings",
    "noise_spectrum_current_a",
    "parse_capacitance_farads",
    "parse_resistance_ohms",
    "reconstruct_bounce",
    "parse_gnd_scan_config",
    "sheet_impedance_ohm_per_sq",
    "skin_depth_m",
    "solve_gnd_return_noise_scan",
    "via_impedance_ohm",
    "via_partial_inductance_h",
]
