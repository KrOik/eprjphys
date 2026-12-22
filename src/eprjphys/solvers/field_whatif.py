"""Fixed-lattice engineering previews. Each edit is relative to the same baseline."""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from typing import Any

import numpy as np

from eprjphys.core.ir import BoardGeometry, TraceSegment
from eprjphys.core.telemetry import get_telemetry_tracker
from eprjphys.core.units import CU_ALPHA_20C
from eprjphys.solvers.copper_preview import CopperCellEdit, CopperStencil, ReturnCopper
from eprjphys.solvers.dc_ir_core import CachedDCIRModel
from eprjphys.solvers.dc_types import ContactCalibration
from eprjphys.solvers.field_operator import AdmittancePattern, BranchResponse, RebuildRequiredError
from eprjphys.solvers.gnd_return import (
    DecapElement,
    GndReturnScanConfig,
    _build_frequency_pattern,
    _compute_2d_fields_for_freq,
    _copper_admittances,
    _decap_pair,
    _field_grid,
    _frequency_system,
    _GndMesh,
    _horizontal_currents,
    _pack_field_frame,
    _power_via_admittances,
    _prepare_scan,
    build_frequency_grid,
    decap_admittance_s,
    via_impedance_ohm,
)
from eprjphys.solvers.mesh_25d import (
    BoardDiscretization,
    CopperMesh,
    ViaSpec,
    _CachedViaMeta,
    via_stencils,
)
from eprjphys.solvers.return_linear import (
    KrylovSweep,
    local_inverse,
    peak_samples,
    preview_inverse,
    seeded_preview_inverse,
)
from eprjphys.solvers.return_path import BoardReturnPathCrossing


def _contacts(
    mesh: CopperMesh | _GndMesh, vias: Sequence[ViaSpec], net: str
) -> tuple[np.ndarray, np.ndarray, tuple[_CachedViaMeta, ...]]:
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
        setup = _prepare_scan(board, config, discretization=discretization)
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
                self._dc_pattern = _build_frequency_pattern(
                    mesh, cfg, use_cav=False, include_ac_caps=False
                )
            return self._dc_pattern
        if self._ac_pattern is None:
            self._ac_pattern = _build_frequency_pattern(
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
        system = _frequency_system(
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
                pair = _decap_pair(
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
        contacts: tuple[_CachedViaMeta, ...],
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
            _, y_via = _copper_admittances(m, freq, cfg)
            existing = (voltage[m.via_u] - voltage[m.via_v]) * y_via[:, None]
            new = (voltage[via_u] - voltage[via_v]) * delta[:n_via_edges, None]
            if use_cav and m.planes.via_segments:
                planes = m.planes
                y_power = _power_via_admittances(planes, freq, cfg)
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
            y_h, y_via = _copper_admittances(m, freq, cfg)
            for key, solution in (("before", baseline), ("after", voltage)):
                col = solution[: m.n_gnd_nodes, 0]
                ih = _horizontal_currents(m, solution[:, :1], y_h, freq, setup.trace_stencils, cfg)
                iv = (col[m.via_u] - col[m.via_v]) * y_via
                added = (col[via_u] - col[via_v]) * delta[:n_via_edges] if key == "after" else None
                display, currents = m, ih[:, 0]
                if copper is not None:
                    correction = None
                    if key == "after":
                        correction = (change @ (solution[u] - solution[v] + bias))[len(delta) :, 0]
                    display, col, currents = copper.field_data(solution, currents, correction)
                maps = _compute_2d_fields_for_freq(display, col, currents)
                if copper is not None and key == "before" and copper.added:
                    display = copper.field_mesh()
                    for channel in maps:
                        channel[display.active_mask & ~m.active_mask] = 0
                fields[key].append(_pack_field_frame(display, maps, iv, contacts, added))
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
                "grid": _field_grid(display, setup.cfg, contacts),
                "before": [],
                "after": [],
            }

        for fi, freq in enumerate(freqs):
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
