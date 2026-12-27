"""DC port reduction for simultaneous rail, return and series-device currents."""

from __future__ import annotations

import math
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass, field

import numpy as np
from scipy.sparse import csc_matrix, csr_matrix

from eprjphys.core.intent import RegulatorIntent
from eprjphys.core.ir import BoardGeometry
from eprjphys.core.units import CU_ALPHA_20C
from eprjphys.solvers.dc_ir_core import (
    CachedDCIRModel,
    DcIr25DResult,
    TerminalSpec,
    amg_hierarchy,
    resolve_board_terminals,
)
from eprjphys.solvers.mesh_25d import BoardDiscretization, CopperMesh, NodeSet
from eprjphys.solvers.parallel_linalg import rhs_block_size


@dataclass(slots=True)
class SmpsSpec(RegulatorIntent):
    """Power-tree bridge with shared primary and secondary return."""

    kind: str = field(default="switcher", init=False)


@dataclass(slots=True)
class IsolatedConverterSpec(RegulatorIntent):
    """Power-tree bridge whose secondary has its own DC reference."""

    kind: str = field(default="isolated", init=False)


@dataclass(frozen=True, slots=True)
class RailSolveSpec:
    """Local load only. Leave source_refs empty for a bridge-fed rail."""

    net: str
    voltage_v: float
    current_a: float
    source_refs: tuple[str, ...] = ()
    sink_refs: tuple[str, ...] = ()
    max_ir_drop_mv: float = 50.0
    duty_cycle: float = 1.0
    return_net: str | None = None
    sink_amps: tuple[tuple[str, float], ...] = ()


@dataclass(frozen=True, slots=True)
class ResistiveBridgeSpec:
    """A bead DCR, shunt or ideal net tie. Positive current flows input to output."""

    refdes: str
    input_net: str
    output_net: str
    resistance_ohm: float = 0.0


@dataclass(frozen=True, slots=True)
class LdoSpec:
    """Regulated LDO with local ground sense and fixed ground-pin current."""

    refdes: str
    input_net: str
    output_net: str
    voltage_v: float
    ground_net: str = "GND"
    quiescent_current_a: float = 0.0
    dropout_v: float = 0.0


Bridge = ResistiveBridgeSpec | LdoSpec


@dataclass(frozen=True, slots=True)
class BridgeResult:
    refdes: str
    input_voltage_v: float
    output_voltage_v: float
    input_current_a: float
    output_current_a: float
    power_w: float
    ground_voltage_v: float | None = None
    headroom_v: float | None = None


@dataclass(slots=True)
class NetworkSolution:
    fields: dict[str, DcIr25DResult]
    bridges: dict[str, BridgeResult]
    heat_w: np.ndarray
    # Rows are physical port voltages. Columns are bias, then each rail at full load.
    voltage: np.ndarray
    branch_current: np.ndarray
    schur_residual: float
    schur_size: int
    via_response: dict[str, dict[str, np.ndarray]]

    @property
    def joule_power_w(self) -> float:
        return sum(r.joule_power_w for r in self.fields.values()) + sum(
            d.power_w for d in self.bridges.values() if d.ground_voltage_v is None
        )


_Island = tuple[str, int]


@dataclass(slots=True)
class _Port:
    net: str
    cells: np.ndarray
    weights: np.ndarray
    island: _Island
    entries: list[tuple[TerminalSpec, int, np.ndarray]]


def _contact(mesh: CopperMesh, net: str, terms: list[TerminalSpec]) -> _Port:
    """Average over pads, then over the copper footprint of each pad (reciprocal stamp).

    On cut-cell meshes a pad binds only to the copper pieces it overlaps, weighted by area,
    so a thermal-relief pad never shorts to the pour across its sub-cell moat.
    """
    entries = []
    ids, weights = [], []
    for term in terms:
        layer = mesh.layer_names.index(term.layer)
        cells, w = mesh.resolve_terminal_nodes(layer, term.region)
        if not cells.size:
            raise ValueError(f"Terminal {term.name!r} does not overlap copper on {net!r}.")
        mask = np.zeros(mesh.copper_mask.shape[1:], dtype=bool)
        mask[mesh.copper_coords[cells, 1], mesh.copper_coords[cells, 2]] = True
        ids.append(cells)
        weights.append(w / len(terms))
        entries.append((term, layer, mask))
    cells = np.concatenate(ids)
    labels = np.unique(mesh.labels[cells])
    if len(labels) != 1:
        # Multi-pin IC/regulator ports (or a single large pad at coarse dx) can graze a tiny
        # disconnected copper island while sitting primarily on the main plane. Bind the port
        # to the largest connected copper island spanned by its pads.
        dominant = max(labels, key=lambda lbl: int(np.count_nonzero(mesh.labels == lbl)))
        kept_ids, kept_weights, kept_entries = [], [], []
        for c_arr, w_arr, entry in zip(ids, weights, entries, strict=True):
            sel = mesh.labels[c_arr] == dominant
            if np.any(sel):
                c_keep = c_arr[sel]
                w_keep = w_arr[sel]
                w_sum = float(np.sum(w_keep))
                kept_ids.append(c_keep)
                kept_weights.append(w_keep / w_sum if w_sum > 0 else w_keep)
                kept_entries.append(entry)
        if kept_ids:
            n_kept = float(len(kept_ids))
            cells = np.concatenate(kept_ids)
            weights_out = np.concatenate([w / n_kept for w in kept_weights])
            return _Port(net, cells, weights_out, (net, int(dominant)), kept_entries)
        raise ValueError(f"Port {terms[0].name!r} spans disconnected copper on {net!r}.")
    return _Port(net, cells, np.concatenate(weights), (net, int(labels[0])), entries)


class _CopperBlock:
    """One numerical factor per net. Eliminate copper before assembling any device equations."""

    def __init__(
        self,
        mesh: CopperMesh,
        ports: dict[int, _Port],
        tied: set[int],
        references: set[_Island],
        top_n: int,
        solver: str,
    ):
        self.ids = list(ports)
        self.islands = sorted({p.island for p in ports.values()})
        self.floating = [key for key in self.islands if key not in references]
        self.tied = [np.unique(p.cells) for i, p in ports.items() if i in tied]
        # Each island has a local zero. For a supply contact this also ties all its cells.
        # All non-reference zeros are restored as unknown common-mode voltages by Schur.
        gauge_nodes: list[np.ndarray] = []
        for key in self.islands:
            members = [i for i, p in ports.items() if p.island == key]
            contact = next((i for i in members if i in tied), None)
            cells = ports[contact].cells if contact is not None else ports[members[0]].cells[:1]
            gauge_nodes.append(np.asarray(cells, dtype=np.int64))
        gauge = np.unique(np.concatenate(gauge_nodes)) if gauge_nodes else np.zeros(0, int)
        gauge_layers = mesh.copper_coords[gauge, 0]
        sources = [
            TerminalSpec(
                "gauge",
                name,
                NodeSet(tuple(int(n) for n in gauge[gauge_layers == li])),
                voltage_v=0.0,
            )
            for li, name in enumerate(mesh.layer_names)
            if np.any(gauge_layers == li)
        ]
        model = self.model = CachedDCIRModel.from_mesh(
            mesh, sources, [], allow_empty_sinks=True, top_n_hotspots=top_n, solver=solver
        )
        # Additional independent source returns on the same island are equipotential
        # within their own footprint, but must not be shorted to one another.
        reduced = np.arange(model.n_unknown)
        bound = np.zeros(model.n_copper, dtype=bool)
        clean_tied: list[np.ndarray] = []
        for group in self.tied:
            free_group = group[~bound[group]]
            if free_group.size == 0:
                continue
            bound[free_group] = True
            clean_tied.append(free_group)
            indices = model.unknown_idx[free_group]
            if np.all(indices >= 0):
                reduced[indices] = indices[0]
        self.tied = clean_tied
        _, indices = np.unique(reduced, return_inverse=True)
        self.projection = None
        if not np.array_equal(indices, np.arange(model.n_unknown)):
            self.projection = csr_matrix(
                (np.ones(len(indices)), (np.arange(len(indices)), indices))
            )
        rows = np.concatenate([p.cells for p in ports.values()])
        cols = np.repeat(np.arange(len(ports)), [len(p.cells) for p in ports.values()])
        data = np.concatenate([p.weights for p in ports.values()])
        self.scatter = csc_matrix((data, (rows, cols)), shape=(model.n_copper, len(ports)))
        self.free = self.scatter.tocsr()[model.unknown_cell_ids]
        if self.projection is not None:
            self.free = self.projection.T @ self.free
        self.segments = [
            (meta.via.via_id, meta.direction_sign, seg)
            for meta in model.via_meta
            for seg in meta.segments
        ]
        self.method = "trivial"

    def reduce(self, temperature: np.ndarray, currents: np.ndarray) -> np.ndarray:
        model = self.model
        self.conductances = model.update_sigma(temperature)
        self.weights = weights = np.concatenate(self.conductances[1:4])[model.edge_active]
        matrix, _ = model.pattern.assemble(weights, model.base_rhs)
        if self.projection is not None:
            matrix = (self.projection.T @ matrix @ self.projection).tocsr()
        self.matrix = matrix
        self.amg = None
        if model.default_solver == "pyamg" and matrix.shape[0]:
            self.amg = amg_hierarchy(matrix)
        # Stream only nonzero excitation columns. Memory does not grow as cells x rails.
        response = np.zeros_like(currents)
        self.barrel = np.zeros((len(self.segments), currents.shape[1]))
        nz_cols = np.flatnonzero(np.any(currents, axis=0))
        if len(nz_cols) == 0:
            return response
        if self.amg is None and len(nz_cols) > 1 and matrix.shape[0] > 0:
            # Bound all node-by-port arrays, not just the factor solve's staging buffer.
            width = rhs_block_size(model.n_copper)
            for start in range(0, len(nz_cols), width):
                cols = nz_cols[start : start + width]
                rhs_panel = np.asarray(self.free @ currents[:, cols], dtype=np.float64)
                live_mask = np.any(rhs_panel != 0.0, axis=0)
                if np.any(live_mask):
                    live_cols = cols[live_mask]
                    rhs_live = rhs_panel[:, live_mask]
                    values_live = model._spd_solver.solve_multi_rhs(
                        matrix,
                        rhs_live,
                        solver="pardiso" if model.default_solver == "pardiso" else "spsolve",
                        x0=np.zeros_like(rhs_live),
                        immutable_operator=True,
                    )
                    self.method = model._spd_solver.last_method
                    err = model._spd_solver.last_residual
                    if not np.isfinite(err) or err > 1e-8:
                        raise ValueError("Copper port reduction failed its residual check.")
                    response[:, live_cols] = self.free.T @ values_live
                    if self.segments:
                        proj_vals = (
                            self.projection @ values_live
                            if self.projection is not None
                            else values_live
                        )
                        v_mat = np.zeros((model.n_copper, len(live_cols)), dtype=np.float64)
                        v_mat[model.unknown_cell_ids] = proj_vals
                        g_via_arr = self.conductances[3]
                        for s, (_, sign, seg) in enumerate(self.segments):
                            conductance = g_via_arr[seg.edge_start : seg.edge_end]
                            self.barrel[s, live_cols] = sign * (
                                conductance @ (v_mat[seg.u_cells] - v_mat[seg.v_cells])
                            )
            return response
        for j in nz_cols:
            values, _ = self._solve(currents[:, j])
            response[:, j] = self.free.T @ values
            if self.segments:
                v = np.zeros(model.n_copper)
                if self.projection is not None:
                    values = self.projection @ values
                v[model.unknown_cell_ids] = values
                for s, (_, sign, seg) in enumerate(self.segments):
                    conductance = self.conductances[3][seg.edge_start : seg.edge_end]
                    self.barrel[s, j] = sign * (conductance @ (v[seg.u_cells] - v[seg.v_cells]))
        return response

    def via_response(self, branch_currents: np.ndarray) -> dict[str, np.ndarray]:
        """Signed segment currents in the physical via direction, before taking peaks."""
        k = branch_currents.shape[1]
        rows = self.barrel[:, :k] + self.barrel[:, k:] @ branch_currents
        result = defaultdict(list)
        for (name, _, _), row in zip(self.segments, rows, strict=True):
            result[name].append(row)
        return {name: np.array(values) for name, values in result.items()}

    def _solve(self, amps: np.ndarray) -> tuple[np.ndarray, float]:
        return self._solve_rhs(self.free @ amps)

    def _solve_rhs(self, rhs: np.ndarray) -> tuple[np.ndarray, float]:
        if not np.any(rhs):
            return rhs, 0.0
        # Reuse the first LU as a preconditioner when conductance changes with T.
        # A zero initial guess avoids carrying an unrelated excitation into this column.
        if self.amg is not None:
            self.method = "pyamg"
            x = self.amg.solve(rhs, tol=1e-11, accel="cg", maxiter=500)
            error = np.linalg.norm(self.matrix @ x - rhs) / np.linalg.norm(rhs)
        else:
            x, self.method, error = self.model._spd_solver.solve(
                self.matrix,
                rhs,
                solver="pardiso" if self.model.default_solver == "pardiso" else "spsolve",
                x0=np.zeros_like(rhs),
                immutable_operator=True,
            )
        if not np.isfinite(error) or error > 1e-8:
            raise ValueError("Copper port reduction failed its residual check.")
        return x, error

    def _edge_voltage(self, free_v: np.ndarray) -> np.ndarray:
        if self.projection is not None:
            free_v = self.projection @ free_v
        cells = np.zeros(self.model.n_copper)
        cells[self.model.unknown_cell_ids] = free_v
        return cells[self.model.eu] - cells[self.model.ev]

    def linearize(
        self,
        temp: np.ndarray,
        direction: np.ndarray,
        voltage: np.ndarray,
    ) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        """At fixed port currents solve G dv = -dG v on the same reduced graph."""
        m = self.model

        def edge_mean(node_field: np.ndarray) -> np.ndarray:
            values = m.edge_node_mean(node_field)
            # All parallel contacts of a barrel segment use the same mean temperature.
            for _, _, seg in self.segments:
                a = m.n_inplane_edges + seg.edge_start
                b = m.n_inplane_edges + seg.edge_end
                values[a:b] = values[a:b].mean()
            return values[m.edge_active]

        # Harmonic mean conductivity is reciprocal to the mean endpoint resistivity.
        temp_nodes, dir_nodes = m.mesh.node_values(temp), m.mesh.node_values(direction)
        dg = -self.weights * edge_mean(dir_nodes) / (1 / CU_ALPHA_20C + edge_mean(temp_nodes) - 20)
        at = voltage if voltage.ndim == 1 else m.mesh.node_values(voltage)
        drop = at[m.eu] - at[m.ev]
        rhs = np.zeros(m.n_copper)
        np.add.at(rhs, m.eu, -dg * drop)
        np.add.at(rhs, m.ev, dg * drop)
        free = rhs[m.unknown_cell_ids]
        if self.projection is not None:
            free = self.projection.T @ free
        response, _ = self._solve_rhs(free)
        return response, drop, dg

    def recover(
        self,
        temperature: np.ndarray,
        amps: np.ndarray,
        offsets: dict[_Island, float],
        nominal: float,
        ground: bool,
        terminals: list[tuple[TerminalSpec, int, np.ndarray]],
    ) -> DcIr25DResult:
        model = self.model
        values, residual = self._solve(amps)
        if self.projection is not None:
            values = self.projection @ values
        voltage = np.zeros(model.n_copper)
        voltage[model.unknown_cell_ids] = values
        for key in self.floating:
            voltage[model.mesh.labels == key[1]] += offsets[key]
        # Keep the legacy negative-return convention only in the displayed DC field.
        sign = -1 if ground else 1
        return model.result_from_voltages(
            temperature,
            self.conductances,
            sign * voltage,
            self.method,
            residual,
            injections=sign * (self.scatter @ amps),
            tied_groups=self.tied,
            reference_v=nominal,
            terminals=terminals,
        )


@dataclass(slots=True)
class _Branch:
    # A source injects i at 'out' and draws i at 'inp'. None denotes external 0 V.
    inp: int | None
    out: int
    spec: RailSolveSpec | Bridge
    sense: int | None = None

    def voltage_difference(self, v: np.ndarray) -> np.ndarray:
        neg = self.sense if isinstance(self.spec, LdoSpec) else self.inp
        return v[self.out] if neg is None else v[self.out] - v[neg]


class PdnNetwork:
    """Reduce copper to a small current/voltage system, shared by all load columns."""

    def __init__(
        self,
        board: BoardGeometry,
        grid: BoardDiscretization,
        rails: Sequence[RailSolveSpec],
        ground_net: str | None,
        include_gnd: bool,
        bridges: Sequence[Bridge],
        top_n: int,
        solver: str,
    ):
        self.grid = grid
        self.rails = rails
        self.ports: list[_Port] = []
        self.branches: list[_Branch] = []
        self.loads: dict[str, dict[str, tuple[int, float]]] = defaultdict(dict)
        self.returns: dict[str, dict[str, int]] = defaultdict(dict)
        self.skipped: dict[str, str] = {}
        self.nominal = {r.net: r.voltage_v for r in rails}
        self.ground_nets: set[str] = set()
        self.ground_sources: dict[str, int] = {}
        self.terminals = defaultdict(list)
        self.shape = (len(board.copper_layers()), len(grid.y_coords_mm), len(grid.x_coords_mm))
        tied: set[int] = set()
        contact_ids = {}

        def port(net: str, refs: tuple[str, ...], *, allowed: set[_Island] | None = None) -> int:
            key = (net, tuple(sorted(set(refs))))
            if key in contact_ids:
                index = contact_ids[key]
                if allowed is not None and self.ports[index].island not in allowed:
                    raise ValueError(f"{net!r} at {refs!r} is disconnected.")
                return index
            terms, _, _ = resolve_board_terminals(board, net, source_refs=refs)
            if not terms:
                raise ValueError(f"No {net!r} pads on refs {sorted(refs)}.")
            p = _contact(grid.copper(net), net, terms)
            if allowed is not None and p.island not in allowed:
                raise ValueError(f"{net!r} at {refs!r} is disconnected.")
            contact_ids[key] = len(self.ports)
            self.ports.append(p)
            return contact_ids[key]

        # Reachability includes ideal and finite-resistance bridges, never a voltage source.
        links: dict[_Island, set[_Island]] = defaultdict(set)
        for b in bridges:
            inp = port(b.input_net, (b.refdes,))
            out = port(b.output_net, (b.refdes,))
            sense = None
            if isinstance(b, LdoSpec):
                sense = port(b.ground_net, (b.refdes,))
            else:
                left, right = self.ports[inp].island, self.ports[out].island
                links[left].add(right)
                links[right].add(left)
            self.branches.append(_Branch(inp, out, b, sense))

        def connected(start: _Island) -> set[_Island]:
            seen, stack = {start}, [start]
            while stack:
                for item in links[stack.pop()] - seen:
                    stack.append(item)
                    seen.add(item)
            return seen

        def ground_port(refs: tuple[str, ...], ret_net: str | None = None) -> int | None:
            g_net = ret_net or ground_net
            if not include_gnd or not g_net:
                return None
            if not any(p.net == g_net and p.refdes in refs for p in board.pads):
                return None
            return port(g_net, refs)

        for rail in rails:
            try:
                if rail.source_refs:
                    supply = port(rail.net, rail.source_refs)
                    tied.add(supply)
                    negative = ground_port(rail.source_refs, rail.return_net)
                    if negative is not None:
                        tied.add(negative)
                        self.ground_sources[rail.net] = negative
                    self.branches.append(_Branch(negative, supply, rail))
                elif not any(rail.net in (b.input_net, b.output_net) for b in bridges):
                    raise ValueError("A supply or bridge connection is required.")
                if not rail.sink_refs and rail.current_a:
                    raise ValueError("A nonzero load requires sink_refs.")
                _, _, amps = resolve_board_terminals(
                    board,
                    rail.net,
                    sink_refs=rail.sink_refs,
                    total_current_a=rail.current_a,
                    sink_currents=dict(rail.sink_amps) or None,
                )
                for ref in dict.fromkeys(rail.sink_refs):
                    if ref not in amps:
                        raise ValueError(f"No load pad for {ref!r}.")
                    i = port(rail.net, (ref,))
                    if i in tied:
                        raise ValueError("A load cannot also be a supply contact.")
                    self.loads[rail.net][ref] = (i, amps[ref])
            except ValueError as exc:
                raise ValueError(f"Rail {rail.net!r}: {exc}") from exc

        self.references: set[_Island] = set()
        grounded = set()
        for i in sorted(set(self.ground_sources.values())):
            key = self.ports[i].island
            if key not in grounded:
                self.references.add(key)
                grounded.update(connected(key))
        self.ground_nets = {net for net, _ in grounded}
        if self.ground_nets.intersection(self.nominal):
            raise ValueError("Supply and return nets cannot be passively shorted together.")
        for branch in self.branches:
            if branch.sense is not None and self.ports[branch.sense].island not in grounded:
                raise ValueError(f"LDO {branch.spec.refdes!r} needs a connected ground port.")

        # Follow the input current of a regulator back to its physical supply.
        # A different source on a disconnected GND island cannot close this loop.
        for branch in self.branches:
            if isinstance(branch.spec, LdoSpec):
                links[self.ports[branch.out].island].add(self.ports[branch.inp].island)
        supply_return = {
            self.ports[branch.out].island: branch.inp
            for branch in self.branches
            if isinstance(branch.spec, RailSolveSpec) and branch.inp is not None
        }
        # Return an unmatched share directly to its source, omitting it from the field.
        self.missing: dict[str, int] = {}
        for rail in rails:
            net = rail.net
            ret = rail.return_net or ground_net
            upstream = {
                supply_return[key]
                for i, _ in self.loads[net].values()
                for key in connected(self.ports[i].island)
                if key in supply_return
            }
            if len(upstream) == 1:
                self.ground_sources[net] = next(iter(upstream))
            allowed = set().union(*(connected(self.ports[i].island) for i in upstream))
            if not include_gnd:
                self.skipped[net] = "GND return solve disabled (include_gnd=False)."
            elif not ground_net or not ret:
                self.skipped[net] = "No ground_net specified."
            elif not any(p.net == ret for p in (*board.pads, *board.polygons, *board.traces)):
                self.skipped[net] = f"No copper found on ground net {ret!r}."
            elif not self.loads[net]:
                self.skipped[net] = "No local load on this rail."
            elif not upstream:
                self.skipped[net] = f"No {ground_net!r} pads on source refs {rail.source_refs}."
            else:
                for ref in self.loads[net]:
                    try:
                        self.returns[net][ref] = port(ret, (ref,), allowed=allowed)
                    except ValueError as exc:
                        self.skipped[net] = f"GND return solve failed: {exc}"
            if len(self.returns[net]) < len(self.loads[net]) and net in self.ground_sources:
                self.missing[net] = self.ground_sources[net]

        # Sum repeated load-pad currents once for postprocessing.
        terminal_amps = defaultdict(float)
        for loads in self.loads.values():
            for i, amps in loads.values():
                terminal_amps[i] += amps
        for net, refs in self.returns.items():
            for ref, i in refs.items():
                terminal_amps[i] += self.loads[net][ref][1]
        for i, amps in terminal_amps.items():
            p = self.ports[i]
            for term, layer, mask in p.entries:
                self.terminals[p.net].append(
                    (
                        TerminalSpec(
                            term.name, term.layer, term.region, current_a=amps / len(p.entries)
                        ),
                        layer,
                        mask,
                    )
                )

        groups = defaultdict(dict)
        for i, p in enumerate(self.ports):
            groups[p.net][i] = p
        self.blocks = {
            name: _CopperBlock(grid.copper(name), ports, tied, self.references, top_n, solver)
            for name, ports in groups.items()
        }
        self.floating = [key for block in self.blocks.values() for key in block.floating]
        self._stamp()

    def _stamp(self) -> None:
        # Unknowns follow the prescribed columns: branch currents, then island offsets.
        self.ncase = k = 1 + len(self.rails)
        self.nbranch = b = len(self.branches)
        self.injection = inj = np.zeros((len(self.ports), k + b))
        for j, rail in enumerate(self.rails, 1):
            net = rail.net
            sgn = -1.0 if rail.voltage_v < 0 else 1.0
            for ref, (i, amps) in self.loads[net].items():
                inj[i, j] -= sgn * amps
                ret = self.returns[net].get(ref, self.missing.get(net))
                if ret is not None:
                    inj[ret, j] += sgn * amps
        for j, branch in enumerate(self.branches, k):
            inj[branch.out, j] += 1
            if branch.inp is not None:
                inj[branch.inp, j] -= 1
            if isinstance(branch.spec, LdoSpec):
                sgn = -1.0 if branch.spec.voltage_v < 0 else 1.0
                inj[branch.inp, 0] -= sgn * branch.spec.quiescent_current_a
                inj[branch.sense, 0] += sgn * branch.spec.quiescent_current_a
        self.offset = np.array(
            [[p.island == key for key in self.floating] for p in self.ports], dtype=float
        ).reshape(len(self.ports), len(self.floating))

    def solve(self, temperature: np.ndarray) -> NetworkSolution:
        k, b = self.ncase, self.nbranch
        size = b + len(self.floating)
        voltage = np.zeros((len(self.ports), k + size))
        for block in self.blocks.values():
            voltage[block.ids, : k + b] = block.reduce(temperature, self.injection[block.ids])
        voltage[:, k + b :] = self.offset
        equations = np.zeros((size, k + size))
        # Floating copper carries no net DC injection, including at its temporary gauge.
        equations[b:, : k + b] = self.offset.T @ self.injection
        for j, branch in enumerate(self.branches):
            spec = branch.spec
            row = equations[j]
            row[:] = branch.voltage_difference(voltage)
            if isinstance(spec, ResistiveBridgeSpec):
                row[k + j] += spec.resistance_ohm
            else:
                row[0] -= spec.voltage_v
        self.schur = equations[:, k:]
        self.port_response = voltage[:, k:]
        try:
            solution = np.linalg.solve(self.schur, -equations[:, :k])
        except np.linalg.LinAlgError as exc:
            raise ValueError(
                "Singular PDN port system: disconnected copper, floating net or redundant "
                "ideal source/tie. Check rail and bridge contacts."
            ) from exc
        residual = float(
            np.max(np.abs(equations[:, k:] @ solution + equations[:, :k]), initial=0.0)
        )
        if not np.isfinite(residual) or residual > 1e-8:
            raise ValueError("PDN Schur complement failed its residual check.")
        # The reference equations were eliminated. Verify their KCL for every basis
        # excitation as well, rather than accepting current lost to an artificial zero.
        port_amps = self.injection[:, :k] + self.injection[:, k:] @ solution[:b]
        for key in self.references:
            ids = [i for i, p in enumerate(self.ports) if p.island == key]
            if np.max(np.abs(port_amps[ids].sum(axis=0))) > 1e-8:
                raise ValueError("Unbalanced source/return currents. Check connected ground pads.")
        v = voltage[:, :k] + voltage[:, k:] @ solution
        operating = v.sum(axis=1)
        currents = solution[:b].sum(axis=1)
        offsets = dict(zip(self.floating, solution[b:].sum(axis=1), strict=True))
        amps = port_amps.sum(axis=1)
        fields = {}
        heat = np.zeros(self.shape)
        for net, block in self.blocks.items():
            field = block.recover(
                temperature,
                amps[block.ids],
                offsets,
                self.nominal.get(net, 0.0),
                net in self.ground_nets,
                self.terminals[net],
            )
            fields[net] = field
            heat += field.joule_power_map_w
        devices = {}
        for branch, current in zip(self.branches, currents, strict=True):
            spec = branch.spec
            if isinstance(spec, RailSolveSpec):
                continue
            vin, vout = float(operating[branch.inp]), float(operating[branch.out])
            sense, headroom = None, None
            input_current = current
            if isinstance(spec, LdoSpec):
                sgn = -1.0 if spec.voltage_v < 0 else 1.0
                sense = float(operating[branch.sense])
                headroom = sgn * (vin - vout) - spec.dropout_v
                if headroom < -1e-9 or sgn * current < -1e-9:
                    raise ValueError(f"LDO {spec.refdes!r} outside regulation (dropout/reverse).")
                input_current += sgn * spec.quiescent_current_a
                loss = (vin - vout) * current + sgn * (vin - sense) * spec.quiescent_current_a
            else:
                loss = current**2 * spec.resistance_ohm
            loss = max(float(loss), 0.0)
            devices[spec.refdes] = BridgeResult(
                spec.refdes, vin, vout, float(input_current), float(current), loss, sense, headroom
            )
            self._deposit(heat, branch, loss)
        via_response = {
            name: block.via_response(solution[:b])
            for name, block in self.blocks.items()
            if block.segments
        }
        return NetworkSolution(fields, devices, heat, v, solution[:b], residual, size, via_response)

    def _deposit(self, heat: np.ndarray, branch: _Branch, loss: float) -> None:
        # Split package loss equally over its two current-carrying pad footprints.
        for i in (branch.inp, branch.out):
            p = self.ports[i]
            xyz = self.blocks[p.net].model.copper_coords[p.cells]
            np.add.at(heat, tuple(xyz.T), 0.5 * loss * p.weights)

    def heat_derivative(
        self,
        dc: NetworkSolution,
        temp: np.ndarray,
        direction: np.ndarray,
    ) -> np.ndarray:
        """Jacobian-vector product about the last operating point, without refactoring."""
        local = {}
        dv = np.zeros(len(self.ports))
        for net, block in self.blocks.items():
            field = dc.fields[net]
            v = field.node_voltage_v if field.node_voltage_v is not None else field.voltage_v
            local[net] = block.linearize(temp, direction, -v if net in self.ground_nets else v)
            dv[block.ids] = block.free.T @ local[net][0]
        rhs = np.zeros(dc.schur_size)
        for j, branch in enumerate(self.branches):
            rhs[j] = -branch.voltage_difference(dv)
        update = np.linalg.solve(self.schur, rhs)
        dv += self.port_response @ update
        di = self.injection[:, self.ncase :] @ update[: self.nbranch]
        heat = np.zeros(self.shape)
        for net, block in self.blocks.items():
            free, drop, dg = local[net]
            correction, _ = block._solve(di[block.ids])
            d_drop = block._edge_voltage(free + correction)
            dp = drop * (dg * drop + 2 * block.weights * d_drop)
            heat += block.model.project_edge_power(dp)
        for j, branch in enumerate(self.branches):
            spec = branch.spec
            if isinstance(spec, RailSolveSpec):
                continue
            device = dc.bridges[spec.refdes]
            if isinstance(spec, LdoSpec):
                sgn = -1.0 if spec.voltage_v < 0 else 1.0
                derivative = (device.input_voltage_v - device.output_voltage_v) * update[j]
                derivative += device.output_current_a * (dv[branch.inp] - dv[branch.out])
                derivative += sgn * spec.quiescent_current_a * (dv[branch.inp] - dv[branch.sense])
            else:
                derivative = 2 * spec.resistance_ohm * device.output_current_a * update[j]
            self._deposit(heat, branch, derivative)
        return heat


def validate_specs(rails: Sequence[RailSolveSpec], bridges: Sequence[Bridge]) -> None:
    if len({r.net for r in rails}) != len(rails):
        raise ValueError("Rail net names must be unique.")
    if len({b.refdes for b in bridges}) != len(bridges):
        raise ValueError("Bridge refdes must be unique.")
    for rail in rails:
        if not math.isfinite(rail.voltage_v):
            raise ValueError(f"Rail {rail.net!r} voltage_v must be finite.")
        if not math.isfinite(rail.current_a) or rail.current_a < 0:
            raise ValueError(f"Rail {rail.net!r} current_a must be finite and non-negative.")
        if not math.isfinite(rail.max_ir_drop_mv) or rail.max_ir_drop_mv <= 0:
            raise ValueError(f"Rail {rail.net!r} max_ir_drop_mv must be positive.")
        if not 0 <= rail.duty_cycle <= 1:
            raise ValueError("duty_cycle must lie in [0, 1].")
        if set(rail.source_refs) & set(rail.sink_refs):
            raise ValueError("A rail source cannot also be a sink.")
        if set(rail.source_refs) & {b.refdes for b in bridges}:
            raise ValueError("A bridge is not an independent voltage source. Omit its source_refs.")
    for device in bridges:
        if device.input_net == device.output_net:
            raise ValueError("Bridge endpoints must be on distinct nets.")
        if isinstance(device, ResistiveBridgeSpec):
            if not math.isfinite(device.resistance_ohm) or device.resistance_ohm < 0:
                raise ValueError("Bridge resistance_ohm must be finite and non-negative.")
        elif isinstance(device, LdoSpec):
            if not (math.isfinite(device.voltage_v) and device.voltage_v != 0.0) or any(
                not math.isfinite(x) or x < 0
                for x in (device.quiescent_current_a, device.dropout_v)
            ):
                raise ValueError("Invalid LDO voltage, dropout or quiescent current.")
        else:
            raise TypeError("Unsupported bridge specification.")
