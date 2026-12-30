"""Fixed-lattice engineering previews. Each edit is relative to the same baseline."""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Any

import numpy as np

from eprjphys.core.ir import BoardGeometry, TraceSegment
from eprjphys.core.telemetry import get_telemetry_tracker
from eprjphys.core.units import CU_ALPHA_20C, MIL_TO_MM
from eprjphys.solvers.copper_preview import CopperCellEdit, CopperStencil, ReturnCopper
from eprjphys.solvers.dc_ir_core import CachedDCIRModel
from eprjphys.solvers.dc_types import ContactCalibration
from eprjphys.solvers.field_operator import AdmittancePattern, BranchResponse, RebuildRequiredError
from eprjphys.solvers.gnd_field_assembly import (
    GndMesh,
    build_frequency_pattern,
    compute_2d_fields_for_freq,
    copper_admittances,
    decap_pair,
    field_grid,
    frequency_system,
    horizontal_currents,
    pack_field_frame,
    power_via_admittances,
    prepare_scan,
)
from eprjphys.solvers.gnd_return import (
    DecapElement,
    GndReturnScanConfig,
    build_frequency_grid,
    decap_admittance_s,
    via_impedance_ohm,
)
from eprjphys.solvers.mesh_25d import (
    BoardDiscretization,
    CopperMesh,
    ViaSpec,
    via_stencils,
)
from eprjphys.solvers.mesh_geometry import CachedViaMeta
from eprjphys.solvers.progressive_hooks import check_solver_cancelled
from eprjphys.solvers.return_linear import (
    KrylovSweep,
    local_inverse,
    peak_samples,
    preview_inverse,
    seeded_preview_inverse,
)
from eprjphys.solvers.return_path import BoardReturnPathCrossing


def _contacts(
    mesh: CopperMesh | GndMesh, vias: Sequence[ViaSpec], net: str
) -> tuple[np.ndarray, np.ndarray, tuple[CachedViaMeta, ...]]:
    for via in vias:
        if via.net and via.net != net:
            raise RebuildRequiredError("Via belongs to another net.")
        if (
            not all(
                math.isfinite(x)
                for x in (
                    via.x_mm,
                    via.y_mm,
                    via.pad_mm,
                    via.drill_mm,
                    via.plating_m,
                )
            )
            or via.drill_mm <= 0
            or via.plating_m <= 0
            or via.pad_mm < 0
        ):
            raise ValueError("Invalid via geometry.")
        if via.barrel_length_m is not None and (
            not math.isfinite(via.barrel_length_m) or via.barrel_length_m <= 0
        ):
            raise ValueError("Invalid via length.")
    u, v, contacts = via_stencils(
        vias,
        mesh.layer_names,
        mesh.layer_z_mm,
        mesh.x_coords_mm,
        mesh.y_coords_mm,
        mesh.dx_mm,
        mesh.dy_mm,
        mesh.copper_mask,
        mesh.cell_id if isinstance(mesh, CopperMesh) else mesh.node_id,
        pieces=mesh.cut_cells if isinstance(mesh, CopperMesh) else None,
    )
    for meta in contacts:
        touched = {i for seg in meta.segments for i in (seg.l_a, seg.l_b)}
        if not {meta.via.start_layer, meta.via.end_layer} <= {mesh.layer_names[i] for i in touched}:
            raise RebuildRequiredError("Via needs new copper or a pad outside the existing mesh.")
    return u, v, contacts


@dataclass(frozen=True, slots=True)
class DcPreview:
    baseline_drop_mv: float
    updated_drop_mv: float
    baseline_loss_w: float
    updated_loss_w: float
    added_via_peak_a: tuple[float, ...]
    existing_via_peak_a: tuple[tuple[str, float, float], ...]
    residual: float
    baseline_sink_avg_mv: float
    updated_sink_avg_mv: float

    @property
    def saved_mv(self) -> float:
        return self.baseline_drop_mv - self.updated_drop_mv


class DcViaStudy:
    """Local copper and barrel conductance edits at fixed temperature and terminals.

    With circular centre contacts, reuse the full passive DC contact operator.
    Changing sheet geometry then requires rebuilding the contact projections.
    """

    def __init__(
        self,
        model: CachedDCIRModel,
        net: str,
        temp_c: float | np.ndarray = 25.0,
        *,
        port_radius_mm: float | None = None,
    ):
        if model.net is not None and model.net != net:
            raise RebuildRequiredError("DC model belongs to another net.")
        if model.skipped_sinks or not model.n_unknown:
            raise RebuildRequiredError("Preview requires a complete DC load case.")
        self._model = model
        self._net = net
        field = model._prepare_temp_field(temp_c)
        self._temp = model.mesh.node_values(field)
        self._op = None
        if port_radius_mm is None:
            self._sigma, gx, gy, self._via_g, _ = model.update_sigma(temp_c)
            self._g = np.concatenate((gx, gy, self._via_g))[model.edge_active]
            matrix, rhs = model.pattern.assemble(self._g, model.base_rhs)
            self._lookup = model.unknown_idx
            self._fixed = model.dirichlet_val_cell
        else:
            from .adaptive_dc import AdaptiveDC

            calibration = ContactCalibration(vias=False, port_radius_mm=port_radius_mm, strict=True)
            network = AdaptiveDC(model, None, calibration).coarse
            _, sigma = model.mesh._sigma_nodes(field)
            sheet = sigma * model.thicknesses_m[model.copper_coords[:, 0]]
            self._via_g, _ = model.mesh._via_conductances(field)
            self._op = network.evaluate(self._temp, sheet)
            free = network.free
            matrix = self._op.matrix[free][:, free]
            rhs = network.load[free] - self._op.matrix[free][:, ~free] @ network.fixed[~free]
            # Via endpoints index the original mesh. The contact operator numbers
            # only connected pieces, then face traces and the terminal nodes.
            lookup = np.full(network.n_dofs, -1, dtype=np.int64)
            lookup[free] = np.arange(free.sum())
            self._lookup = np.full(model.n_copper, -1, dtype=np.int64)
            self._lookup[network.grid.parent] = lookup[: network.n]
            self._fixed = np.zeros(model.n_copper)
        inverse = local_inverse(matrix) if matrix.shape[0] >= 4096 else None
        self._response = BranchResponse(matrix, rhs, inverse=inverse)
        self._base_voltage, self._drop, self._loss, self._avg = self._state(self._response.base)
        get_telemetry_tracker().track("solver.dc_via_study", surface="solver", status="ok")

    def _voltages(self, result: np.ndarray) -> np.ndarray:
        """Absolute voltages in original mesh order, also used for joint via ranking."""
        voltage = self._fixed.copy()
        if self._op is None:
            voltage[self._model.unknown_cell_ids] = result[: self._model.n_unknown, 0]
        else:
            parent = self._op.network.grid.parent
            voltage[parent] = result[self._lookup[parent], 0] + self._model.v_ref
        return voltage

    def _state(self, result: np.ndarray) -> tuple[np.ndarray, float, float, float]:
        model = self._model
        voltage = self._voltages(result)
        if self._op is None:
            unknown = result[: model.n_unknown, 0]
            drop = model.v_ref - float(np.min(voltage[model.active_copper_flags]))
            loss = float(np.sum(self._g * (voltage[model.eu] - voltage[model.ev]) ** 2))
            work = float(model.base_rhs @ (unknown - model.v_ref))
        else:
            network = self._op.network
            relative = network.fixed.copy()
            relative[network.free] = result[:, 0]
            drop = -float(relative[: network.n].min())
            for port in network.electrodes:
                if not port.source:
                    drop = max(drop, -float(relative[port.ids].min()))
            dv, current = self._op.currents(relative)
            loss = float(dv @ current)
            work = float(network.load @ relative)
        avg = work / model.total_sink_current if model.total_sink_current else 0.0
        return voltage, drop * 1e3, loss, avg * 1e3

    def preview(
        self,
        vias: Sequence[ViaSpec] = (),
        *,
        copper_cells: Sequence[CopperCellEdit] = (),
        trace_widths_mm: Mapping[TraceSegment, float] | None = None,
    ) -> DcPreview:
        m = self._model
        if self._op is not None and (copper_cells or trace_widths_mm):
            raise RebuildRequiredError("Copper edits require new circular contact projections.")
        u, v, contacts = _contacts(m.mesh, vias, self._net)
        if not np.all(m.active_copper_flags[u] & m.active_copper_flags[v]):
            raise RebuildRequiredError("The new via changes the active island set.")
        g = np.empty(len(u))
        for meta in contacts:
            for seg in meta.segments:
                sl = slice(seg.edge_start, seg.edge_end)
                temperature = float(np.mean((self._temp[u[sl]] + self._temp[v[sl]]) * 0.5))
                r = seg.r_seg_20c * (1 + CU_ALPHA_20C * (temperature - 20))
                g[sl] = 1.0 / (len(seg.u_cells) * r)
        fixed = self._fixed
        copper = CopperStencil.build(m.mesh, self._net, copper_cells, trace_widths_mm)
        if self._op is None:
            cu, cv, dg, bias = copper.dc(m, self._sigma)
        else:
            cu = cv = np.empty(0, dtype=np.int64)
            dg = bias = np.empty(0)
        solution, residual = self._response.evaluate(
            np.r_[self._lookup[u], cu],
            np.r_[self._lookup[v], cv],
            np.r_[g, dg],
            np.r_[fixed[u] - fixed[v], bias],
            new_nodes=len(copper.added),
        )
        voltage, drop, loss, avg = self._state(solution)
        if len(cu):
            values = np.r_[solution[:, 0], 0.0]  # -1 denotes the prescribed endpoint.
            loss += float(dg @ (values[cu] - values[cv] + bias) ** 2)
        if copper.added:
            drop = max(drop, 1e3 * (m.v_ref - float(solution[m.n_unknown :].min())))
        dv = voltage[u] - voltage[v]
        amps = g * dv
        peaks = tuple(
            max(abs(float(np.sum(amps[seg.edge_start : seg.edge_end]))) for seg in meta.segments)
            for meta in contacts
        )
        # Segment currents are summed over one physical barrel before taking its peak.
        current_changes = []
        base_voltage = self._base_voltage
        via_g = self._via_g
        for meta in m.via_meta:
            before = after = 0.0
            for seg in meta.segments:
                sl = slice(seg.edge_start, seg.edge_end)
                i, j = seg.u_cells, seg.v_cells
                active = m.active_copper_flags[i] & m.active_copper_flags[j]
                weights = via_g[sl] * active
                before = max(before, abs(float(weights @ (base_voltage[i] - base_voltage[j]))))
                after = max(after, abs(float(weights @ (voltage[i] - voltage[j]))))
            current_changes.append((meta.via.via_id, before, after))
        return DcPreview(
            self._drop,
            drop,
            self._loss,
            loss + float(amps @ dv),
            peaks,
            tuple(current_changes),
            residual,
            self._avg,
            avg,
        )


@dataclass(frozen=True, slots=True)
class ReturnPreview:
    frequency_hz: float
    aggressor_ids: tuple[str, ...]
    victim_ids: tuple[str, ...]
    baseline_loop_ohm: np.ndarray
    updated_loop_ohm: np.ndarray
    baseline_transfer_ohm: np.ndarray
    updated_transfer_ohm: np.ndarray
    residual: float

    @property
    def saved_loop_mohm(self) -> np.ndarray:
        return (np.abs(self.baseline_loop_ohm) - np.abs(self.updated_loop_ohm)) * 1e3


@dataclass(frozen=True, slots=True)
class ReturnSweepPreview:
    """Full-band frequency sweep preview reusing fixed sparsity graphs and factorizations."""

    frequencies_hz: tuple[float, ...]
    aggressor_ids: tuple[str, ...]
    victim_ids: tuple[str, ...]
    baseline_loop_ohm: np.ndarray  # (n_f, n_agg)
    updated_loop_ohm: np.ndarray  # (n_f, n_agg)
    baseline_transfer_ohm: np.ndarray  # (n_f, n_vic, n_agg)
    updated_transfer_ohm: np.ndarray  # (n_f, n_vic, n_agg)
    max_residual: float
    field_snapshots: dict[str, Any] | None = None
    via_peak_a_per_amp: dict[str, dict[str, float]] | None = None

    @property
    def saved_loop_mohm(self) -> np.ndarray:
        return (np.abs(self.baseline_loop_ohm) - np.abs(self.updated_loop_ohm)) * 1e3


class ReturnStudy:
    """Reuse direct or seed solves and local response columns across independent edits."""

    def __init__(
        self,
        board: BoardGeometry,
        frequency_hz: float | Sequence[float] | None,
        config: GndReturnScanConfig,
        *,
        discretization: BoardDiscretization | None = None,
    ):
        setup = prepare_scan(board, config, discretization=discretization)
        self._setup = setup
        mesh = setup.mesh
        ports = np.concatenate((setup.agg_gnd_nodes, setup.vic_gnd_nodes))
        if np.any(mesh.dc_labels[ports] != mesh.dc_labels[mesh.ref_gnd_nodes[0]]):
            raise RebuildRequiredError("Check floating ports before ranking return-path changes.")

        if frequency_hz is None:
            srf_extras: list[float] = []
            if setup.cfg.include_decaps:
                for cap in mesh.decap_specs:
                    f_srf = cap.srf_hz
                    if setup.cfg.f_min_hz <= f_srf <= setup.cfg.f_max_hz:
                        srf_extras.append(f_srf)
            srf_extras = sorted(set(srf_extras))[:6]
            if setup.cfg.cursor_freq_hz is not None and setup.cfg.cursor_freq_hz > 0.0:
                srf_extras.append(float(setup.cfg.cursor_freq_hz))
            freqs = tuple(
                float(f)
                for f in build_frequency_grid(
                    setup.cfg.f_min_hz,
                    setup.cfg.f_max_hz,
                    setup.cfg.n_points,
                    include_dc=setup.cfg.include_dc,
                    extra_freqs_hz=srf_extras,
                )
            )
            self._frequencies = freqs
            self._frequency = next((f for f in freqs if f > 0.0), freqs[0])
        elif isinstance(frequency_hz, (int, float, np.floating, np.integer)):
            fval = float(frequency_hz)
            if not math.isfinite(fval) or fval <= 0:
                raise ValueError("Specify a positive finite frequency.")
            self._frequencies = (fval,)
            self._frequency = fval
        else:
            freqs = tuple(float(f) for f in frequency_hz)
            if not freqs:
                raise ValueError("Specify at least one frequency.")
            for fval in freqs:
                if not math.isfinite(fval) or fval < 0:
                    raise ValueError("Frequencies must be finite and nonnegative.")
            self._frequencies = freqs
            self._frequency = next((f for f in freqs if f > 0.0), freqs[0])

        self._ac_pattern: AdmittancePattern | None = None
        self._dc_pattern: AdmittancePattern | None = None
        self._systems: dict[float, tuple[np.ndarray, BranchResponse]] = {}
        self._aggressor_ids = tuple(a.port_id for a in setup.aggressors if a.enabled)
        self._victim_ids = tuple(v.port_id for v in setup.victims if v.enabled)

        self._sweep = None
        if config.sweep_solver not in ("auto", "direct", "krylov"):
            raise ValueError("Unknown sweep_solver.")
        if not 0 <= config.max_refinement_points <= 32:
            raise ValueError("Expected 0 to 32 refinement points.")
        if self._frequency > 0 and (
            config.sweep_solver == "krylov"
            or (
                config.sweep_solver == "auto"
                and len(self._frequencies) >= 7
                and mesh.n_gnd_nodes + mesh.n_cav_nodes >= 4096
            )
        ):
            self._sweep = KrylovSweep(self._pattern_for(self._frequency))
            if self._sweep.pattern.modes is not None:
                ac = sorted({f for f in self._frequencies if f > 0})
                for anchor in (ac[0], ac[len(ac) // 2], ac[-1]):
                    self._get_or_factor(anchor)
        # Explicit frequencies are a contract, including order and duplicates.
        freqs = list(self._frequencies)
        budget = config.max_refinement_points if frequency_hz is None else 0
        loops = []
        for freq in freqs:
            check_solver_cancelled()
            _, response = self._get_or_factor(freq)
            if budget:
                loops.append(self._loop(response.base, use_cav=mesh.has_cavity and freq > 0))
                if len(loops) == len(freqs):
                    extra = peak_samples(freqs, np.asarray(loops), budget)
                    freqs.extend(extra)
                    budget -= len(extra)
        if frequency_hz is None:
            self._frequencies = tuple(sorted(freqs))

        # Backwards-compatible attributes for single-frequency introspection.
        self._fixed, self._response = self._systems[self._frequency]
        get_telemetry_tracker().track("solver.return_study", surface="solver", status="ok")

    @classmethod
    def for_sweep(
        cls,
        board: BoardGeometry,
        config: GndReturnScanConfig,
        *,
        frequencies_hz: Sequence[float] | None = None,
        discretization: BoardDiscretization | None = None,
    ) -> ReturnStudy:
        """Build a full-band ReturnStudy reusing one fixed sparsity pattern."""
        return cls(board, frequencies_hz, config, discretization=discretization)

    @property
    def frequencies_hz(self) -> tuple[float, ...]:
        return self._frequencies

    @property
    def gnd_net(self) -> str:
        return self._setup.ident.primary_gnd_net

    @property
    def aggressor_ids(self) -> tuple[str, ...]:
        return self._aggressor_ids

    @property
    def victim_ids(self) -> tuple[str, ...]:
        return self._victim_ids

    @property
    def decap_refdes(self) -> tuple[str, ...]:
        return tuple(cap.refdes for cap in self._setup.mesh.decap_specs)

    def _pattern_for(self, freq_hz: float) -> AdmittancePattern:
        mesh, cfg = self._setup.mesh, self._setup.cfg
        if freq_hz == 0.0:
            if self._dc_pattern is None:
                self._dc_pattern = build_frequency_pattern(
                    mesh, cfg, use_cav=False, include_ac_caps=False
                )
            return self._dc_pattern
        if self._ac_pattern is None:
            self._ac_pattern = build_frequency_pattern(
                mesh, cfg, use_cav=mesh.has_cavity, include_ac_caps=True
            )
        return self._ac_pattern

    def _get_or_factor(self, freq_hz: float) -> tuple[np.ndarray, BranchResponse]:
        key = float(freq_hz)
        cached = self._systems.get(key)
        if cached is not None:
            return cached
        if not math.isfinite(key) or key < 0.0:
            raise ValueError("Frequency must be finite and nonnegative.")
        setup = self._setup
        pattern = self._pattern_for(key)
        system = frequency_system(
            setup.mesh,
            key,
            setup.agg_gnd_nodes,
            setup.agg_cav_nodes,
            setup.trace_stencils,
            setup.cfg,
            pattern=pattern,
        )
        base = None
        if self._sweep is not None and key > 0:
            sweep = self._sweep
            base, _, residual = sweep.solve(system.matrix, system.rhs, system.weights, key)
            if not np.isfinite(residual) or residual > 1e-8:
                raise RebuildRequiredError("Baseline failed KCL verification.")
            inverse = seeded_preview_inverse(
                pattern, system.matrix, system.weights, sweep.seed, sweep.real_seed
            )
        else:
            inverse = preview_inverse(pattern, system.matrix, system.weights)
        entry = (
            system.fixed,
            BranchResponse(system.matrix, system.rhs, inverse=inverse, base=base),
        )
        self._systems[key] = entry
        return entry

    def _loop(self, voltage: np.ndarray, *, use_cav: bool) -> np.ndarray:
        s = self._setup
        columns = np.arange(len(s.agg_gnd_nodes))
        loop = voltage[s.agg_gnd_nodes, columns].copy()
        if use_cav:
            valid = s.agg_cav_nodes >= s.mesh.n_gnd_nodes
            loop[valid] -= voltage[s.agg_cav_nodes[valid], columns[valid]]
        return loop

    def _validate_cap_changes(
        self,
        capacitance_f: Mapping[str, float] | None,
        decap_models: Mapping[str, DecapElement] | None = None,
    ) -> list[tuple[int, DecapElement, int, int]]:
        setup = self._setup
        m, cfg = setup.mesh, setup.cfg
        changes = capacitance_f or {}
        models = decap_models or {}
        if changes.keys() & models.keys():
            raise ValueError("Specify either a capacitance or a complete MLCC model per site.")
        validated = []
        for ref in (*changes, *models):
            matches = [i for i, cap in enumerate(m.decap_specs) if cap.refdes == ref]
            if len(matches) != 1 or not cfg.include_decaps:
                raise RebuildRequiredError("Expected one enabled capacitor on the existing cavity.")
            idx = matches[0]
            original = m.decap_specs[idx]
            if ref in models:
                model = models[ref]
                site = ("refdes", "power_net", "gnd_net", "layer", "x_mm", "y_mm")
                if any(getattr(model, key) != getattr(original, key) for key in site):
                    raise RebuildRequiredError("A changed capacitor port requires remeshing.")
            else:
                model = replace(original, capacitance_f=float(changes[ref]))
            if any(
                not math.isfinite(v) or v < 0
                for v in (model.capacitance_f, model.esr_ohm, model.esl_h)
            ):
                raise ValueError("Capacitance, ESR and ESL must be finite and nonnegative.")
            pair = m.decap_u[idx], m.decap_v[idx]
            if (model.ground_contact, model.power_contact) != (
                original.ground_contact,
                original.power_contact,
            ):
                pair = decap_pair(
                    model,
                    m.active_mask,
                    m.node_id,
                    m.layer_names,
                    m.x_coords_mm,
                    m.y_coords_mm,
                    dict(zip(m.layer_names, m.layer_z_mm, strict=True)),
                    m.planes,
                    m.n_gnd_nodes,
                    {
                        n: m.n_gnd_nodes + len(m.planes.coords) + i
                        for i, n in enumerate(m.ideal_rails)
                    },
                )
                if pair is None or pair[1] >= m.n_gnd_nodes + m.n_cav_nodes:
                    raise RebuildRequiredError("New mounting pair not on the AC lattice.")
            validated.append((idx, model, *pair))
        return validated

    def _evaluate_frequency(
        self,
        freq: float,
        via_u: np.ndarray,
        via_v: np.ndarray,
        contacts: tuple[CachedViaMeta, ...],
        cap_changes: Sequence[tuple[int, DecapElement, int, int]],
        fields: dict[str, Any] | None = None,
        copper: ReturnCopper | None = None,
        power_contacts=None,
        barrel_peaks=None,
    ) -> ReturnPreview:
        setup = self._setup
        m, cfg = setup.mesh, setup.cfg
        use_cav = m.has_cavity and freq > 0.0
        fixed, response = self._get_or_factor(freq)

        if use_cav and power_contacts is not None:
            if fields is not None:
                raise ValueError("Ground field snapshots cannot include power barrel currents.")
            pu, pv, extra_contacts = power_contacts
            offset = len(via_u)
            contacts = (
                *contacts,
                *(
                    replace(
                        meta,
                        segments=tuple(
                            replace(
                                seg,
                                edge_start=seg.edge_start + offset,
                                edge_end=seg.edge_end + offset,
                            )
                            for seg in meta.segments
                        ),
                    )
                    for meta in extra_contacts
                ),
            )
            via_u, via_v = np.r_[via_u, pu], np.r_[via_v, pv]

        n_via_edges = len(via_u)
        delta = np.empty(n_via_edges, dtype=complex)
        for meta in contacts:
            for seg in meta.segments:
                z = via_impedance_ohm(
                    freq,
                    meta.via.drill_mm,
                    seg.seg_len_m,
                    meta.via.plating_m,
                    temp_c=cfg.ambient_temp_c,
                    include_skin_effect=cfg.include_skin_effect,
                    include_inductance=cfg.include_inductance,
                )
                delta[seg.edge_start : seg.edge_end] = 1.0 / (z * len(seg.u_cells))

        if use_cav and cap_changes:
            port_indices: list[int] = []
            port_deltas: list[complex] = []
            moved_u: list[int] = []
            moved_v: list[int] = []
            moved_dy: list[complex] = []
            for idx, model, a, b in cap_changes:
                before = decap_admittance_s(m.decap_specs[idx], freq)
                after = decap_admittance_s(model, freq)
                old = (m.decap_u[idx], m.decap_v[idx])
                if old == (a, b):
                    port_indices.append(idx)
                    port_deltas.append(after - before)
                else:
                    port_indices.append(idx)
                    port_deltas.append(-before)
                    moved_u.append(a)
                    moved_v.append(b)
                    moved_dy.append(after)
            cap_u, cap_v, weighted = m.decap_ports.edits(
                port_indices, np.asarray(port_deltas, dtype=complex)
            )
            if moved_u:
                cap_u = np.r_[cap_u, moved_u]
                cap_v = np.r_[cap_v, moved_v]
                weighted = np.r_[weighted, moved_dy]
            u = np.concatenate((via_u, cap_u))
            v = np.concatenate((via_v, cap_v))
            delta = np.r_[delta, weighted]
        else:
            u, v = via_u, via_v

        change, bias, extra = delta, None, 0
        if copper is not None:
            u, v = np.r_[u, copper.u], np.r_[v, copper.v]
            change, bias = copper.stamps(freq, delta)
            extra = len(copper.added)
        pattern = self._pattern_for(freq)
        if pattern.gauges:
            existing = np.r_[u[u < len(fixed)], v[v < len(fixed)]]
            if np.any(pattern.floating[existing]):
                raise RebuildRequiredError("Edit changes a floating component's reference.")
        if extra:
            fixed = np.r_[fixed, np.zeros(extra, bool)]
        voltage, residual = response.evaluate(
            np.where(fixed[u], -1, u),
            np.where(fixed[v], -1, v),
            change,
            bias,
            new_nodes=extra,
        )
        baseline = response.base
        if barrel_peaks is not None:
            # Peak magnitude over sampled frequencies, individual unit aggressors
            # and barrel segments. Sum a segment's contact currents as phasors first.
            _, y_via = copper_admittances(m, freq, cfg)
            existing = (voltage[m.via_u] - voltage[m.via_v]) * y_via[:, None]
            new = (voltage[via_u] - voltage[via_v]) * delta[:n_via_edges, None]
            if use_cav and m.planes.via_segments:
                planes = m.planes
                y_power = power_via_admittances(planes, freq, cfg)
                amps = (voltage[planes.via_u] - voltage[planes.via_v]) * y_power[:, None]
                for net, vid, start, end in planes.via_segments:
                    table = barrel_peaks.setdefault(net, {})
                    current = amps[start:end].sum(axis=0)
                    table[vid] = max(table.get(vid, 0.0), float(np.max(abs(current))))
            for metas, amps in ((m.via_meta, existing), (contacts, new)):
                for meta in metas:
                    net = meta.via.net or self.gnd_net
                    table = barrel_peaks.setdefault(net, {})
                    vid = meta.via.via_id
                    for seg in meta.segments:
                        current = amps[seg.edge_start : seg.edge_end].sum(axis=0)
                        table[vid] = max(table.get(vid, 0.0), float(np.max(abs(current))))
        if fields is not None:
            # Same references, grid and Norton terms on both sides of the comparison.
            y_h, y_via = copper_admittances(m, freq, cfg)
            for key, solution in (("before", baseline), ("after", voltage)):
                col = solution[: m.n_gnd_nodes, 0]
                ih = horizontal_currents(m, solution[:, :1], y_h, freq, setup.trace_stencils, cfg)
                iv = (col[m.via_u] - col[m.via_v]) * y_via
                added = (col[via_u] - col[via_v]) * delta[:n_via_edges] if key == "after" else None
                display, currents = m, ih[:, 0]
                if copper is not None:
                    correction = None
                    if key == "after":
                        correction = (change @ (solution[u] - solution[v] + bias))[len(delta) :, 0]
                    display, col, currents = copper.field_data(solution, currents, correction)
                maps = compute_2d_fields_for_freq(display, col, currents)
                if copper is not None and key == "before" and copper.added:
                    display = copper.field_mesh()
                    for channel in maps:
                        channel[display.active_mask & ~m.active_mask] = 0
                fields[key].append(pack_field_frame(display, maps, iv, contacts, added))
        return ReturnPreview(
            freq,
            self._aggressor_ids,
            self._victim_ids,
            self._loop(baseline, use_cav=use_cav),
            self._loop(voltage, use_cav=use_cav),
            baseline[setup.vic_gnd_nodes],
            voltage[setup.vic_gnd_nodes],
            residual,
        )

    def _power_contacts(self, vias):
        """Stamp barrels on the same numbered power sheets as a full return solve."""
        if not vias:
            return None
        m = self._setup.mesh
        rails = {v.net for v in vias}
        if len(rails) != 1 or vias[0].net not in m.planes.rails:
            raise RebuildRequiredError("Expected one existing power plane for barrel edits.")
        rail = m.planes.rails.index(vias[0].net) + 1
        plane_mesh = replace(m, copper_mask=m.planes.rail_id == rail, node_id=m.planes.nodes)
        return _contacts(plane_mesh, vias, vias[0].net)

    def _copper_changes(self, cells, widths, freqs):
        stencil = CopperStencil.build(self._setup.mesh, self.gnd_net, cells, widths)
        if not stencil.faces:
            if stencil.added:
                raise RebuildRequiredError("New copper lacks a conductive contact.")
            return {}
        return {ac: ReturnCopper(self._setup, stencil, ac=ac) for ac in {f > 0 for f in freqs}}

    def preview(
        self,
        *,
        capacitance_f: Mapping[str, float] | None = None,
        decap_models: Mapping[str, DecapElement] | None = None,
        vias: Sequence[ViaSpec] = (),
        power_vias: Sequence[ViaSpec] = (),
        frequency_hz: float | None = None,
        copper_cells: Sequence[CopperCellEdit] = (),
        trace_widths_mm: Mapping[TraceSegment, float] | None = None,
    ) -> ReturnPreview:
        """Change C only (legacy) or supply a complete series model at a bound site."""
        setup = self._setup
        freq = self._frequency if frequency_hz is None else float(frequency_hz)
        via_u, via_v, contacts = _contacts(setup.mesh, vias, setup.ident.primary_gnd_net)
        cap_changes = self._validate_cap_changes(capacitance_f, decap_models)
        power_contacts = self._power_contacts(power_vias)
        copper = self._copper_changes(copper_cells, trace_widths_mm, [freq])
        return self._evaluate_frequency(
            freq,
            via_u,
            via_v,
            contacts,
            cap_changes,
            copper=copper.get(freq > 0),
            power_contacts=power_contacts,
        )

    def preview_sweep(
        self,
        *,
        capacitance_f: Mapping[str, float] | None = None,
        decap_models: Mapping[str, DecapElement] | None = None,
        vias: Sequence[ViaSpec] = (),
        power_vias: Sequence[ViaSpec] = (),
        frequencies_hz: Sequence[float] | None = None,
        include_fields: bool = False,
        include_barrel_peaks: bool = False,
        copper_cells: Sequence[CopperCellEdit] = (),
        trace_widths_mm: Mapping[TraceSegment, float] | None = None,
    ) -> ReturnSweepPreview:
        """Evaluate cap swaps and stitching vias across the full sweep without re-factorizing."""
        setup = self._setup
        freqs = (
            self._frequencies if frequencies_hz is None else tuple(float(f) for f in frequencies_hz)
        )
        if not freqs:
            raise ValueError("Specify at least one frequency.")
        via_u, via_v, contacts = _contacts(setup.mesh, vias, setup.ident.primary_gnd_net)
        cap_changes = self._validate_cap_changes(capacitance_f, decap_models)
        power_contacts = self._power_contacts(power_vias)

        n_f = len(freqs)
        n_agg = len(self._aggressor_ids)
        n_vic = len(self._victim_ids)
        base_loop = np.empty((n_f, n_agg), dtype=np.complex128)
        upd_loop = np.empty((n_f, n_agg), dtype=np.complex128)
        base_tr = np.empty((n_f, n_vic, n_agg), dtype=np.complex128)
        upd_tr = np.empty((n_f, n_vic, n_agg), dtype=np.complex128)
        max_res = 0.0
        barrel_peaks = {} if include_barrel_peaks else None
        copper = self._copper_changes(copper_cells, trace_widths_mm, freqs)
        fields = None
        if include_fields:
            display = next(iter(copper.values())).field_mesh() if copper else setup.mesh
            fields = {
                "grid": field_grid(display, setup.cfg, contacts),
                "before": [],
                "after": [],
            }

        for fi, freq in enumerate(freqs):
            check_solver_cancelled()
            try:
                p = self._evaluate_frequency(
                    freq,
                    via_u,
                    via_v,
                    contacts,
                    cap_changes,
                    fields,
                    copper.get(freq > 0),
                    power_contacts,
                    barrel_peaks,
                )
            except RebuildRequiredError as exc:
                raise RebuildRequiredError(f"{freq:.9g} Hz: {exc}") from exc
            base_loop[fi] = p.baseline_loop_ohm
            upd_loop[fi] = p.updated_loop_ohm
            base_tr[fi] = p.baseline_transfer_ohm
            upd_tr[fi] = p.updated_transfer_ohm
            if p.residual > max_res:
                max_res = p.residual

        return ReturnSweepPreview(
            freqs,
            self._aggressor_ids,
            self._victim_ids,
            base_loop,
            upd_loop,
            base_tr,
            upd_tr,
            max_res,
            fields,
            barrel_peaks,
        )

    def evaluate_crossing(
        self,
        crossing: BoardReturnPathCrossing,
        start_layer: str,
        end_layer: str,
        *,
        drill_mm: float = 0.3,
        pad_mm: float = 0.6,
    ) -> ReturnPreview:
        """Test a geometry candidate against the selected excitations and victim ports."""
        if crossing.net not in {a.associated_net for a in self._setup.aggressors if a.enabled}:
            raise RebuildRequiredError("No active aggressor for this crossing.")
        via = ViaSpec(
            *crossing.suggested_stitching_via_mm,
            drill_mm,
            start_layer,
            end_layer,
            pad_mm=pad_mm,
            net=crossing.stitching_net,
        )
        return self.preview(vias=[via])


_WHATIF_LAYER_ZH: dict[str, str] = {
    "toplayer": "顶层",
    "top": "顶层",
    "top layer": "顶层",
    "f.cu": "顶层",
    "bottomlayer": "底层",
    "bottom": "底层",
    "bot": "底层",
    "bottom layer": "底层",
    "b.cu": "底层",
}

_WHATIF_KIND_ZH: dict[str, str] = {
    "add_copper_strap": "细颈并联补铜",
    "widen_trace": "加宽走线",
    "shove_trace": "推挤避让加宽",
    "add_current_via": "补充载流过孔",
    "add_thermal_via": "补充散热过孔",
    "add_stitching_via": "补充回流缝合孔",
    "add_pad_via": "焊盘扇出过孔",
}


def _display_layer_zh(layer: str | None) -> str:
    if not layer:
        return ""
    raw = str(layer).strip()
    if "->" in raw:
        parts = [_display_layer_zh(p) for p in raw.split("->", 1)]
        return "→".join(p for p in parts if p)
    low = raw.lower()
    if low in _WHATIF_LAYER_ZH:
        return _WHATIF_LAYER_ZH[low]
    if low.startswith("innerlayer"):
        suffix = raw[10:].strip()
        return f"内层{suffix}" if suffix else "内层"
    return raw


def _extract_patch_geometry_meta(patch: Any) -> dict[str, Any]:
    """Extract bounding points, width change, and metadata from an AdditivePatch or dict."""
    if isinstance(patch, Mapping):
        patch_id = str(patch.get("patch_id") or "")
        raw_kind = str(getattr(patch.get("kind"), "value", patch.get("kind")) or "").lower()
        net = str(patch.get("net") or "")
        layer = str(patch.get("layer") or "")
        params = dict(patch.get("params") or {}) if isinstance(patch.get("params"), Mapping) else {}
        for k, v in patch.items():
            if k != "params" and v is not None and k not in params:
                params[k] = v
    else:
        patch_id = str(getattr(patch, "patch_id", "") or "")
        kind_obj = getattr(patch, "kind", "")
        raw_kind = str(getattr(kind_obj, "value", kind_obj) or "").lower()
        net = str(getattr(patch, "net", "") or "")
        layer = str(getattr(patch, "layer", "") or "")
        raw_p = getattr(patch, "params", None)
        params = dict(raw_p) if isinstance(raw_p, Mapping) else {}
        for attr in ("x_mm", "y_mm", "drill_mm", "pad_mm", "start_layer", "end_layer"):
            val_attr = getattr(patch, attr, None)
            if val_attr is not None and attr not in params:
                params[attr] = val_attr
    if not raw_kind and (
        params.get("drill_mm") is not None or params.get("hole_mil") is not None
    ):
        raw_kind = "add_power_via"

    pts: list[tuple[float, float]] = []
    endpoints: tuple[tuple[float, float], tuple[float, float]] | None = None
    strap_len_mm: float | None = None

    routes = params.get("routes_mm")
    if isinstance(routes, Sequence) and not isinstance(routes, (str, bytes)):
        for r in routes:
            if not isinstance(r, Mapping):
                continue
            r_pts = r.get("points")
            if isinstance(r_pts, Sequence) and len(r_pts) >= 2:
                parsed_r: list[tuple[float, float]] = []
                for pt in r_pts:
                    if isinstance(pt, Sequence) and len(pt) >= 2:
                        try:
                            px, py = float(pt[0]), float(pt[1])
                            if math.isfinite(px) and math.isfinite(py):
                                parsed_r.append((px, py))
                        except (TypeError, ValueError):
                            pass
                if parsed_r:
                    pts.extend(parsed_r)
                    if endpoints is None and len(parsed_r) >= 2:
                        endpoints = (parsed_r[0], parsed_r[-1])
                        seg_len = sum(
                            math.hypot(
                                parsed_r[k][0] - parsed_r[k - 1][0],
                                parsed_r[k][1] - parsed_r[k - 1][1],
                            )
                            for k in range(1, len(parsed_r))
                        )
                        if seg_len > 1e-6:
                            strap_len_mm = seg_len
            chamfers = r.get("chamfers")
            if isinstance(chamfers, Sequence):
                for ring in chamfers:
                    if isinstance(ring, Sequence):
                        for pt in ring:
                            if isinstance(pt, Sequence) and len(pt) >= 2:
                                try:
                                    px, py = float(pt[0]), float(pt[1])
                                    if math.isfinite(px) and math.isfinite(py):
                                        pts.append((px, py))
                                except (TypeError, ValueError):
                                    pass

    for key in ("start_mm", "end_mm"):
        val = params.get(key)
        if isinstance(val, Sequence) and len(val) >= 2:
            try:
                px, py = float(val[0]), float(val[1])
                if math.isfinite(px) and math.isfinite(py):
                    pts.append((px, py))
            except (TypeError, ValueError):
                pass
    if (
        endpoints is None
        and isinstance(params.get("start_mm"), Sequence)
        and isinstance(params.get("end_mm"), Sequence)
        and len(params["start_mm"]) >= 2
        and len(params["end_mm"]) >= 2
    ):
        try:
            p0 = (float(params["start_mm"][0]), float(params["start_mm"][1]))
            p1 = (float(params["end_mm"][0]), float(params["end_mm"][1]))
            if all(math.isfinite(c) for c in (*p0, *p1)):
                endpoints = (p0, p1)
                d = math.hypot(p1[0] - p0[0], p1[1] - p0[1])
                if d > 1e-6 and strap_len_mm is None:
                    strap_len_mm = d
        except (TypeError, ValueError):
            pass

    if not pts:
        for key in ("start_mil", "end_mil"):
            val = params.get(key)
            if isinstance(val, Sequence) and len(val) >= 2:
                try:
                    px = float(val[0]) * MIL_TO_MM
                    py = float(val[1]) * MIL_TO_MM
                    if math.isfinite(px) and math.isfinite(py):
                        pts.append((px, py))
                except (TypeError, ValueError):
                    pass
    if (
        endpoints is None
        and isinstance(params.get("start_mil"), Sequence)
        and isinstance(params.get("end_mil"), Sequence)
        and len(params["start_mil"]) >= 2
        and len(params["end_mil"]) >= 2
    ):
        try:
            p0 = (
                float(params["start_mil"][0]) * MIL_TO_MM,
                float(params["start_mil"][1]) * MIL_TO_MM,
            )
            p1 = (
                float(params["end_mil"][0]) * MIL_TO_MM,
                float(params["end_mil"][1]) * MIL_TO_MM,
            )
            if all(math.isfinite(c) for c in (*p0, *p1)):
                endpoints = (p0, p1)
                d = math.hypot(p1[0] - p0[0], p1[1] - p0[1])
                if d > 1e-6 and strap_len_mm is None:
                    strap_len_mm = d
        except (TypeError, ValueError):
            pass

    if params.get("x_mm") is not None and params.get("y_mm") is not None:
        try:
            cx, cy = float(params["x_mm"]), float(params["y_mm"])
            if math.isfinite(cx) and math.isfinite(cy):
                pts.append((cx, cy))
        except (TypeError, ValueError):
            pass
    elif params.get("x_mil") is not None and params.get("y_mil") is not None:
        try:
            cx = float(params["x_mil"]) * MIL_TO_MM
            cy = float(params["y_mil"]) * MIL_TO_MM
            if math.isfinite(cx) and math.isfinite(cy):
                pts.append((cx, cy))
        except (TypeError, ValueError):
            pass

    stub_pts_mil = params.get("stub_points_mil")
    if isinstance(stub_pts_mil, Sequence) and not isinstance(stub_pts_mil, (str, bytes)):
        for pt in stub_pts_mil:
            if isinstance(pt, Sequence) and len(pt) >= 2:
                try:
                    px = float(pt[0]) * MIL_TO_MM
                    py = float(pt[1]) * MIL_TO_MM
                    if math.isfinite(px) and math.isfinite(py):
                        pts.append((px, py))
                except (TypeError, ValueError):
                    pass

    def _opt_pos(
        mm_keys: tuple[str, ...], mil_keys: tuple[str, ...] = ()
    ) -> float | None:
        for k in mm_keys:
            v = params.get(k)
            if v is not None:
                try:
                    fv = float(v)
                    if math.isfinite(fv) and fv > 0:
                        return fv
                except (TypeError, ValueError):
                    pass
        for k in mil_keys:
            v = params.get(k)
            if v is not None:
                try:
                    fv = float(v) * MIL_TO_MM
                    if math.isfinite(fv) and fv > 0:
                        return fv
                except (TypeError, ValueError):
                    pass
        return None

    target_w = _opt_pos(
        ("target_width_mm", "new_width_mm", "width_mm"),
        ("target_width_mil", "new_width_mil", "width_mil"),
    )
    orig_w = _opt_pos(
        ("original_width_mm", "current_width_mm"),
        ("original_width_mil", "current_width_mil"),
    )
    neck_w = _opt_pos(("neck_width_mm",), ("neck_width_mil",))
    pad_w = _opt_pos(("pad_mm",), ("diameter_mil", "pad_mil"))
    drill_w = _opt_pos(("drill_mm",), ("hole_mil", "drill_mil"))

    before_eff_w: float | None = None
    after_eff_w: float | None = None
    added_strap_w: float | None = None
    if raw_kind == "add_copper_strap":
        added_strap_w = target_w
        if neck_w is not None and target_w is not None:
            before_eff_w = neck_w
            after_eff_w = neck_w + target_w
        elif orig_w is not None and target_w is not None:
            before_eff_w = orig_w
            after_eff_w = orig_w + target_w
    elif raw_kind in ("widen_trace", "shove_trace") and orig_w is not None and target_w is not None:
        before_eff_w = orig_w
        after_eff_w = target_w

    if not layer:
        sl_name = str(params.get("start_layer") or "").strip()
        el_name = str(params.get("end_layer") or "").strip()
        if sl_name and el_name:
            layer = f"{sl_name}->{el_name}" if sl_name != el_name else sl_name

    return {
        "patch_id": patch_id,
        "kind": raw_kind,
        "kind_label_zh": _WHATIF_KIND_ZH.get(raw_kind, raw_kind or "改板补强"),
        "net": net,
        "layer": layer,
        "layer_display": _display_layer_zh(layer),
        "points": pts,
        "endpoints": endpoints,
        "strap_length_mm": strap_len_mm,
        "before_effective_width_mm": before_eff_w,
        "after_effective_width_mm": after_eff_w,
        "added_strap_width_mm": added_strap_w,
        "target_width_mm": target_w,
        "neck_width_mm": neck_w,
        "pad_mm": pad_w,
        "drill_mm": drill_w,
    }


def _nearest_valid_voltage(
    v_layer: np.ndarray,
    x_coords: np.ndarray,
    y_coords: np.ndarray,
    pt: tuple[float, float],
    search_cells: int = 2,
) -> float | None:
    if v_layer.ndim != 2 or not len(x_coords) or not len(y_coords):
        return None
    c0 = int(np.argmin(np.abs(x_coords - pt[0])))
    r0 = int(np.argmin(np.abs(y_coords - pt[1])))
    if np.isfinite(v_layer[r0, c0]):
        return float(v_layer[r0, c0])
    best_d2 = math.inf
    best_val: float | None = None
    r_lo = max(0, r0 - search_cells)
    r_hi = min(v_layer.shape[0], r0 + search_cells + 1)
    c_lo = max(0, c0 - search_cells)
    c_hi = min(v_layer.shape[1], c0 + search_cells + 1)
    for rr in range(r_lo, r_hi):
        for cc in range(c_lo, c_hi):
            val = v_layer[rr, cc]
            if np.isfinite(val):
                d2 = float((x_coords[cc] - pt[0]) ** 2 + (y_coords[rr] - pt[1]) ** 2)
                if d2 < best_d2:
                    best_d2 = d2
                    best_val = float(val)
    return best_val


def evaluate_whatif_local_roi(
    before_ir: Any,
    after_ir: Any,
    patches: Sequence[Any],
    *,
    applied_patch_ids: Sequence[str] | None = None,
    before_coupled: Any | None = None,
    after_coupled: Any | None = None,
) -> dict[str, Any] | None:
    """Compute local target-neck before->after metrics alongside global bottleneck comparison."""
    if before_ir is None or after_ir is None or not patches:
        return None

    applied_set = set(applied_patch_ids) if applied_patch_ids is not None else None
    active_patches = []
    for p in patches:
        meta = _extract_patch_geometry_meta(p)
        if applied_set is not None and meta["patch_id"] and meta["patch_id"] not in applied_set:
            continue
        if meta["points"]:
            active_patches.append(meta)
    if not active_patches:
        return None

    layer_names = tuple(getattr(before_ir, "layer_names", ()) or ())
    bx = np.asarray(getattr(before_ir, "x_coords_mm", ()), dtype=np.float64)
    by = np.asarray(getattr(before_ir, "y_coords_mm", ()), dtype=np.float64)
    ax = np.asarray(getattr(after_ir, "x_coords_mm", ()), dtype=np.float64)
    ay = np.asarray(getattr(after_ir, "y_coords_mm", ()), dtype=np.float64)
    bj = np.asarray(getattr(before_ir, "current_density_a_per_mm2", ()), dtype=np.float64)
    aj = np.asarray(getattr(after_ir, "current_density_a_per_mm2", ()), dtype=np.float64)
    raw_bv = getattr(before_ir, "voltage_v", None)
    if raw_bv is None:
        raw_bv = getattr(before_ir, "voltage_map_v", ())
    raw_av = getattr(after_ir, "voltage_v", None)
    if raw_av is None:
        raw_av = getattr(after_ir, "voltage_map_v", ())
    bv = np.asarray(raw_bv, dtype=np.float64)
    av = np.asarray(raw_av, dtype=np.float64)
    dx_mm = float(getattr(before_ir, "dx_mm", 0.5) or 0.5)
    dy_mm = float(getattr(before_ir, "dy_mm", dx_mm) or dx_mm)
    cell_pitch = max(dx_mm, dy_mm, 0.05)

    def _extract_coupled_temp_map(coupled_obj: Any) -> Any:
        if coupled_obj is None:
            return None
        direct = getattr(coupled_obj, "temp_map_c", None)
        if direct is not None:
            return direct
        th_res = getattr(coupled_obj, "thermal_result", None)
        if th_res is not None:
            t_arr = getattr(th_res, "temperature_c", None)
            if t_arr is not None:
                return t_arr
        return getattr(coupled_obj, "temperature_c", None)

    bt = _extract_coupled_temp_map(before_coupled)
    at = _extract_coupled_temp_map(after_coupled)
    bt_arr = np.asarray(bt, dtype=np.float64) if bt is not None else None
    at_arr = np.asarray(at, dtype=np.float64) if at is not None else None

    if (
        bj.ndim != 3
        or aj.ndim != 3
        or bv.ndim != 3
        or av.ndim != 3
        or not len(bx)
        or not len(by)
        or not len(ax)
        or not len(ay)
    ):
        return None

    per_patch_results: list[dict[str, Any]] = []
    roi_boxes: list[tuple[set[int], float, float, float, float]] = []

    for meta in active_patches:
        pts = meta["points"]
        xs = [p[0] for p in pts]
        ys = [p[1] for p in pts]
        pad_r = max(1.5 * cell_pitch, 0.65, float(meta["target_width_mm"] or 0.0))
        xmin, xmax = min(xs) - pad_r, max(xs) + pad_r
        ymin, ymax = min(ys) - pad_r, max(ys) + pad_r
        cx_mm = 0.5 * (min(xs) + max(xs))
        cy_mm = 0.5 * (min(ys) + max(ys))

        raw_layer = meta["layer"]
        target_layers: list[int] = []
        if raw_layer:
            cand_names = [s.strip() for s in raw_layer.split("->") if s.strip()]
            for cname in cand_names:
                if cname in layer_names:
                    target_layers.append(layer_names.index(cname))
                else:
                    cname_zh = _display_layer_zh(cname)
                    for li, lname in enumerate(layer_names):
                        if lname.lower() == cname.lower() or _display_layer_zh(lname) == cname_zh:
                            target_layers.append(li)
        if not target_layers:
            target_layers = list(range(len(layer_names)))
        target_layers = sorted(set(target_layers))
        roi_boxes.append((set(target_layers), xmin, ymin, xmax, ymax))

        b_cols = np.flatnonzero((bx >= xmin) & (bx <= xmax))
        b_rows = np.flatnonzero((by >= ymin) & (by <= ymax))
        if not b_cols.size:
            b_cols = np.array([int(np.argmin(np.abs(bx - cx_mm)))])
        if not b_rows.size:
            b_rows = np.array([int(np.argmin(np.abs(by - cy_mm)))])

        a_cols = np.flatnonzero((ax >= xmin) & (ax <= xmax))
        a_rows = np.flatnonzero((ay >= ymin) & (ay <= ymax))
        if not a_cols.size:
            a_cols = np.array([int(np.argmin(np.abs(ax - cx_mm)))])
        if not a_rows.size:
            a_rows = np.array([int(np.argmin(np.abs(ay - cy_mm)))])

        bj_sub = bj[np.ix_(target_layers, b_rows, b_cols)]
        aj_sub = aj[np.ix_(target_layers, a_rows, a_cols)]
        bv_sub = bv[np.ix_(target_layers, b_rows, b_cols)]
        av_sub = av[np.ix_(target_layers, a_rows, a_cols)]

        bj_valid = bj_sub[np.isfinite(bj_sub)]
        aj_valid = aj_sub[np.isfinite(aj_sub)]
        bv_valid = bv_sub[np.isfinite(bv_sub)]
        av_valid = av_sub[np.isfinite(av_sub)]

        b_peak_j = float(np.max(bj_valid)) if bj_valid.size else 0.0
        a_peak_j = float(np.max(aj_valid)) if aj_valid.size else 0.0
        b_mean_j = float(np.mean(bj_valid)) if bj_valid.size else 0.0
        a_mean_j = float(np.mean(aj_valid)) if aj_valid.size else 0.0

        b_span_mv = (
            float((np.max(bv_valid) - np.min(bv_valid)) * 1e3) if bv_valid.size >= 2 else 0.0
        )
        a_span_mv = (
            float((np.max(av_valid) - np.min(av_valid)) * 1e3) if av_valid.size >= 2 else 0.0
        )

        ep = meta["endpoints"]
        if ep is not None and len(target_layers) == 1:
            li = target_layers[0]
            bv0 = _nearest_valid_voltage(bv[li], bx, by, ep[0])
            bv1 = _nearest_valid_voltage(bv[li], bx, by, ep[1])
            av0 = _nearest_valid_voltage(av[li], ax, ay, ep[0])
            av1 = _nearest_valid_voltage(av[li], ax, ay, ep[1])
            if bv0 is not None and bv1 is not None and av0 is not None and av1 is not None:
                ep_b_mv = abs(bv0 - bv1) * 1e3
                ep_a_mv = abs(av0 - av1) * 1e3
                if ep_b_mv > 1e-6 or ep_a_mv > 1e-6:
                    b_span_mv = ep_b_mv
                    a_span_mv = ep_a_mv

        d_peak_j = a_peak_j - b_peak_j
        d_peak_j_pct = (d_peak_j / b_peak_j * 100.0) if b_peak_j > 1e-9 else 0.0
        d_drop_mv = a_span_mv - b_span_mv
        d_drop_pct = (d_drop_mv / b_span_mv * 100.0) if b_span_mv > 1e-9 else 0.0

        b_eff_w = meta["before_effective_width_mm"]
        a_eff_w = meta["after_effective_width_mm"]
        w_gain_pct: float | None = None
        if b_eff_w is not None and a_eff_w is not None and b_eff_w > 1e-6:
            w_gain_pct = ((a_eff_w - b_eff_w) / b_eff_w) * 100.0

        cond_gain_pct: float | None = None
        if w_gain_pct is not None:
            cond_gain_pct = w_gain_pct
        elif a_span_mv > 1e-6 and b_span_mv > a_span_mv:
            cond_gain_pct = ((b_span_mv / a_span_mv) - 1.0) * 100.0
        elif a_peak_j > 1e-6 and b_peak_j > a_peak_j:
            cond_gain_pct = ((b_peak_j / a_peak_j) - 1.0) * 100.0

        b_loc_t: float | None = None
        a_loc_t: float | None = None
        if (
            bt_arr is not None
            and at_arr is not None
            and bt_arr.shape == bj.shape
            and at_arr.shape == aj.shape
        ):
            bt_sub = bt_arr[np.ix_(target_layers, b_rows, b_cols)]
            at_sub = at_arr[np.ix_(target_layers, a_rows, a_cols)]
            bt_v = bt_sub[np.isfinite(bt_sub)]
            at_v = at_sub[np.isfinite(at_sub)]
            if bt_v.size and at_v.size:
                b_loc_t = round(float(np.max(bt_v)), 2)
                a_loc_t = round(float(np.max(at_v)), 2)

        item_out: dict[str, Any] = {
            "patch_id": meta["patch_id"],
            "kind": meta["kind"],
            "kind_label_zh": meta["kind_label_zh"],
            "layer": meta["layer"],
            "layer_display": meta["layer_display"] or (
                _display_layer_zh(layer_names[target_layers[0]]) if target_layers else ""
            ),
            "center_mm": [round(cx_mm, 3), round(cy_mm, 3)],
            "bounds_mm": [round(xmin, 3), round(ymin, 3), round(xmax, 3), round(ymax, 3)],
            "before_local_peak_j_a_per_mm2": round(b_peak_j, 3),
            "after_local_peak_j_a_per_mm2": round(a_peak_j, 3),
            "delta_local_peak_j_a_per_mm2": round(d_peak_j, 3),
            "local_peak_j_pct": round(d_peak_j_pct, 2),
            "before_local_mean_j_a_per_mm2": round(b_mean_j, 3),
            "after_local_mean_j_a_per_mm2": round(a_mean_j, 3),
            "before_local_drop_mv": round(b_span_mv, 4),
            "after_local_drop_mv": round(a_span_mv, 4),
            "delta_local_drop_mv": round(d_drop_mv, 4),
            "local_drop_pct": round(d_drop_pct, 2),
        }
        if b_eff_w is not None and a_eff_w is not None:
            item_out["before_effective_width_mm"] = round(b_eff_w, 3)
            item_out["after_effective_width_mm"] = round(a_eff_w, 3)
        if meta["added_strap_width_mm"] is not None:
            item_out["added_strap_width_mm"] = round(float(meta["added_strap_width_mm"]), 3)
        if meta["strap_length_mm"] is not None:
            item_out["strap_length_mm"] = round(float(meta["strap_length_mm"]), 3)
        if w_gain_pct is not None:
            item_out["effective_width_gain_pct"] = round(w_gain_pct, 1)
        if cond_gain_pct is not None:
            item_out["effective_conductance_gain_pct"] = round(cond_gain_pct, 1)
        if b_loc_t is not None and a_loc_t is not None:
            item_out["before_local_temp_c"] = b_loc_t
            item_out["after_local_temp_c"] = a_loc_t
            item_out["delta_local_temp_c"] = round(a_loc_t - b_loc_t, 2)
        per_patch_results.append(item_out)

    # Identify the global peak current-density bottleneck on the baseline rail.
    g_hotspot: dict[str, Any] | None = None
    hotspots = getattr(before_ir, "hotspots", None) or ()
    if hotspots:
        top_h = hotspots[0]
        h_layer = str(getattr(top_h, "layer", "") or "")
        g_hotspot = {
            "layer": h_layer,
            "layer_display": _display_layer_zh(h_layer),
            "x_mm": round(float(getattr(top_h, "x_mm", 0.0)), 2),
            "y_mm": round(float(getattr(top_h, "y_mm", 0.0)), 2),
            "j_a_per_mm2": round(float(getattr(top_h, "current_density_a_per_mm2", 0.0)), 2),
        }
    elif np.any(np.isfinite(bj)):
        flat_idx = int(np.nanargmax(bj))
        li, ri, ci = np.unravel_index(flat_idx, bj.shape)
        h_layer = layer_names[int(li)] if int(li) < len(layer_names) else ""
        g_hotspot = {
            "layer": h_layer,
            "layer_display": _display_layer_zh(h_layer),
            "x_mm": round(float(bx[int(ci)]), 2),
            "y_mm": round(float(by[int(ri)]), 2),
            "j_a_per_mm2": round(float(bj[li, ri, ci]), 2),
        }

    global_bottleneck_elsewhere = False
    if g_hotspot is not None:
        gx, gy = float(g_hotspot["x_mm"]), float(g_hotspot["y_mm"])
        glayer = g_hotspot["layer"]
        glayer_idx = layer_names.index(glayer) if glayer in layer_names else -1
        inside_any = False
        for lset, xmin, ymin, xmax, ymax in roi_boxes:
            in_layer = glayer_idx < 0 or glayer_idx in lset
            if in_layer and (xmin <= gx <= xmax) and (ymin <= gy <= ymax):
                inside_any = True
                break
        global_bottleneck_elsewhere = not inside_any

    b_g_drop = float(getattr(before_ir, "max_ir_drop_v", 0.0) or 0.0) * 1e3
    a_g_drop = float(getattr(after_ir, "max_ir_drop_v", 0.0) or 0.0) * 1e3
    b_g_j = float(getattr(before_ir, "peak_current_density_a_per_mm2", 0.0) or 0.0)
    a_g_j = float(getattr(after_ir, "peak_current_density_a_per_mm2", 0.0) or 0.0)
    g_drop_rel_pct = (abs(a_g_drop - b_g_drop) / b_g_drop * 100.0) if b_g_drop > 1e-9 else 0.0
    g_j_rel_pct = (abs(a_g_j - b_g_j) / b_g_j * 100.0) if b_g_j > 1e-9 else 0.0
    low_global_impact = g_drop_rel_pct < 1.0 or (
        abs(a_g_drop - b_g_drop) < 0.1 and g_j_rel_pct < 1.0
    )

    primary = max(
        per_patch_results,
        key=lambda item: (
            abs(float(item.get("delta_local_peak_j_a_per_mm2", 0.0))),
            abs(float(item.get("delta_local_drop_mv", 0.0))),
            float(item.get("effective_conductance_gain_pct") or 0.0),
        ),
    )

    d_loc_j = float(primary.get("delta_local_peak_j_a_per_mm2", 0.0))
    b_loc_j = float(primary.get("before_local_peak_j_a_per_mm2", 0.0))
    b_loc_mean_j = float(primary.get("before_local_mean_j_a_per_mm2", 0.0))
    a_loc_mean_j = float(primary.get("after_local_mean_j_a_per_mm2", 0.0))
    d_loc_mean_j = a_loc_mean_j - b_loc_mean_j
    d_loc_drop = float(primary.get("delta_local_drop_mv", 0.0))
    b_loc_drop = float(primary.get("before_local_drop_mv", 0.0))

    local_j_reduced = d_loc_j < -0.01
    local_j_worsened = d_loc_j > max(0.01, 0.005 * b_loc_j)
    local_drop_reduced = d_loc_drop < -1e-4
    local_mean_j_reduced = d_loc_mean_j < -0.01
    local_improved = bool(
        local_j_reduced
        or (not local_j_worsened and (local_drop_reduced or local_mean_j_reduced))
    )
    near_zero_branch_current = b_loc_j < 0.05 and b_loc_drop < 1e-3

    kind_code = primary["kind"]
    if kind_code == "add_copper_strap":
        len_part = (
            f"、长 {primary['strap_length_mm']:.2f} mm"
            if primary.get("strap_length_mm")
            else ""
        )
        strap_w_txt = (
            f"（并联补铜宽 {primary['added_strap_width_mm']:.2f} mm{len_part}）"
            if primary.get("added_strap_width_mm")
            else ""
        )
        why_zh = (
            "检测到铺铜被过孔反焊盘或焊盘间隙挤出的局部咽喉细颈，"
            f"通过并联补铜拓宽局部过流截面{strap_w_txt}。"
        )
    elif kind_code in ("widen_trace", "shove_trace"):
        why_zh = "针对窄走线高阻段拓宽线宽，降低该段走线的局部电流密度与区段压降。"
    else:
        why_zh = "在层间换层瓶颈处增加并联过孔，降低局部换层电阻与单孔载流负担。"

    diag_note_zh = ""
    bottleneck_loc = ""
    if g_hotspot is not None:
        bottleneck_loc = (
            f"（主峰值位于{g_hotspot['layer_display'] or g_hotspot['layer']} "
            f"({g_hotspot['x_mm']:.1f}, {g_hotspot['y_mm']:.1f}) mm，"
            f"峰值电流密度 {g_hotspot['j_a_per_mm2']:.1f} A/mm²）"
        )
    action_noun = "该补铜" if kind_code == "add_copper_strap" else "该修改"
    if global_bottleneck_elsewhere:
        if local_improved:
            diag_note_zh = (
                f"{action_noun}显著改善当前局部细颈，但全网峰值瓶颈位于其他位置{bottleneck_loc}；"
                "若仅关注全局压降可优先处理主瓶颈。"
            )
        elif near_zero_branch_current:
            diag_note_zh = (
                f"当前修改所在支路承载电流极小，未产生明显分流收益，"
                f"且全网峰值瓶颈位于其他位置{bottleneck_loc}；建议优先处理主瓶颈。"
            )
        elif local_j_worsened:
            diag_note_zh = (
                f"当前修改引起局部电流重分布（局部峰值电流密度上升），"
                f"且全网峰值瓶颈位于其他位置{bottleneck_loc}；建议复核补强位置或优先处理主瓶颈。"
            )
        elif low_global_impact:
            diag_note_zh = (
                f"当前网格下该处局部场量降幅有限，且全网峰值瓶颈位于其他位置{bottleneck_loc}；"
                "若需显著降低全网压降或峰值电流密度，建议优先处理主瓶颈。"
            )
    elif low_global_impact:
        if local_improved:
            diag_note_zh = (
                f"{action_noun}已位于全网主峰值区域并改善了当前局部细颈，"
                "但因该瓶颈区段较短或串联干路总阻抗占主导，全网总压降降幅有限；"
                "如需进一步降低全网压降可继续拓宽主干路径。"
            )
        elif near_zero_branch_current:
            diag_note_zh = "当前回路负载电流极小，局部与全局电气指标均无明显变化。"
        elif local_j_worsened:
            diag_note_zh = (
                "当前修改位于主峰值区域，但引起局部电流集中使峰值电流密度上升，"
                "建议调整补铜跨接端点或协同拓宽相邻瓶颈。"
            )
        else:
            diag_note_zh = (
                "当前修改位于主峰值区域，但在当前网格分辨率下对主瓶颈的分流作用有限，"
                "建议扩大拓宽范围或加密网格复核。"
            )

    summary_out: dict[str, Any] = {
        **primary,
        "patch_count": len(per_patch_results),
        "local_improved": local_improved,
        "low_global_impact": low_global_impact,
        "global_bottleneck_elsewhere": global_bottleneck_elsewhere,
        "global_peak_hotspot": g_hotspot,
        "why_suggested_zh": why_zh,
        "diagnostic_note_zh": diag_note_zh,
        "per_patch": per_patch_results,
    }
    return summary_out
