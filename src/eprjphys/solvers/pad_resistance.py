"""Fixed-terminal DC probes of imported copper. No component-level current splitting."""

from __future__ import annotations

import math
from collections import Counter, defaultdict
from collections.abc import Callable
from dataclasses import asdict, astuple, dataclass, replace
from functools import partial

from eprjphys.core.ir import BoardGeometry, Pad
from eprjphys.core.net_classification import require_assigned_net
from eprjphys.core.pcb_geometry import pad_copper_polygon

from .dc_ir_25d import CachedDCIRModel, TerminalSpec
from .dc_types import ContactCalibration
from .mesh_25d import (
    CopperMesh,
    GridLimitError,
    build_board_layer_specs,
)
from .mesh_geometry import (
    BoardGeometryIndex,
    pad_copper_layer,
)
from .pad_probes import (
    DEFAULT_GRID_CELLS,
    MAX_GRID_CELLS,
    MAX_PARTS,
    PadIndex,
    fields,
    items,
    label,
    number,
)

# Suppress round-off in reported differences between independent solves, at the
# residual scale used by the iterative solver. This is not a mesh error bound.
_DELTA_RTOL = 1e-10


def _difference(before: float, after: float) -> float:
    return 0.0 if math.isclose(before, after, rel_tol=_DELTA_RTOL) else after - before


@dataclass(frozen=True)
class _Circuit:
    sources: list[Pad]
    sinks: list[tuple[Pad, float]]
    calibration: ContactCalibration | None = None

    @property
    def net(self):
        return self.sources[0].net

    def reading_key(self, pitch, origin, temp, limit):
        """Identity of one bound DC problem within an immutable PCB snapshot."""
        return (
            self.net,
            tuple(label(p) for p in self.sources),
            tuple((label(p), current) for p, current in self.sinks),
            pitch,
            origin,
            temp,
            limit,
            # The shared project cache serializes keys, while local readers hash them.
            astuple(self.calibration) if self.calibration else None,
        )

    def validate(self):
        require_assigned_net(self.net)
        ports = [*self.sources, *(p for p, _ in self.sinks)]
        if len(set(map(label, ports))) != len(ports):
            raise ValueError("Repeated source or sink pad. Each terminal must be distinct.")
        for p in ports:
            if p.net != self.net:
                raise ValueError(
                    f"{label(p)} is on {p.net!r}, expected {self.net!r}. "
                    "Recheck PCB terminals with eprjphys_board_inspect view=pads."
                )
            if not p.is_conductive or pad_copper_polygon(p) is None:
                raise ValueError(f"No conductive terminal at {label(p)}.")


def _circuits(index: PadIndex, *, pairs, sources, sinks, current_a, calibration) -> list[_Circuit]:
    if pairs is not None:
        if sources is not None or sinks is not None:
            raise ValueError("Choose independent pairs or simultaneous sources and sinks.")
        current = number(0.01 if current_a is None else current_a, "current_a", 1e-9, 1e6)
        cases = [_Circuit([a], [(b, current)], calibration) for a, b in index.pairs(pairs)]
        if not cases:
            raise ValueError("Supply at least one fixed pair.")
    else:
        if current_a is not None:
            raise ValueError("For simultaneous loads give current_a on each sink.")
        if not sources or not sinks:
            raise ValueError("Supply pairs, or both sources and sinks.")
        src = [index.pad(name) for name in items(sources, "sources", MAX_PARTS)]
        loads = []
        for row in items(sinks, "sinks", MAX_PARTS):
            fields(row, "sink", {"pad", "current_a"})
            current = number(row["current_a"], "sink.current_a", 1e-9, 1e6)
            loads.append((index.pad(row["pad"]), current))
        cases = [_Circuit(src, loads, calibration)]
    for case in cases:
        case.validate()
    return cases


def _mesh_for_pitch(specs, pitch, limit, origin):
    """Mesh failure affects all ports on this net at this pitch, not other nets."""
    if isinstance(specs, dict):
        return specs
    layers, vias = specs
    try:
        return CopperMesh.from_specs(
            layers,
            vias,
            dx_mm=pitch,
            dy_mm=pitch,
            max_grid_cells=limit,
            auto_coarsen=False,
            grid_origin_mm=origin,
            # Match CachedDCIRModel.from_board. The lower-level factory defaults to
            # whole cells, which can join separate conductors on coarse grids.
            use_cut_cells=True,
        )
    except GridLimitError as exc:
        return dict(
            reason=str(exc).replace(" or set auto_coarsen=True", ""),
            required_grid_cells=exc.required_grid_cells,
        )
    except ValueError as exc:
        return dict(reason=str(exc))


def _solve(case: _Circuit, layers: list[str], temp: float, mesh: CopperMesh | dict) -> dict:
    def port(p, **kwargs):
        layer = pad_copper_layer(p, layers)
        return TerminalSpec(label(p), layer, pad_copper_polygon(p), **kwargs)

    sources = [port(p, voltage_v=0.0) for p in case.sources]
    sinks = [port(p, current_a=i) for p, i in case.sinks]
    requested = math.fsum(i for _, i in case.sinks)
    info = dict(
        net=case.net,
        sources=[s.name for s in sources],
        sinks=[{"pad": s.name, "current_a": s.current_a} for s in sinks],
        terminal_layers={s.name: s.layer for s in sources + sinks},
        requested_current_a=requested,
    )
    if isinstance(mesh, dict):
        return dict(info, status="unresolved", **mesh)
    info["grid_cells"] = int(mesh.copper_mask.size)
    info["grid_lower_mm"] = [
        float(mesh.x_coords_mm[0] - 0.5 * mesh.dx_mm),
        float(mesh.y_coords_mm[0] - 0.5 * mesh.dy_mm),
    ]
    try:
        # A disconnected or overlapping pair must not prevent the other excitations
        # from reusing the same independent copper discretization.
        model = CachedDCIRModel.from_mesh(mesh, sources, sinks, top_n_hotspots=0)
        model.net = case.net
        result = model.solve_with_temperature(temp_c=temp, contact_calibration=case.calibration)
    except ValueError as exc:
        # A valid probe can fail (e.g. a disconnected pad or an unresolved mesh).
        # Retain the other independent pairs. Never emit a zero for a failed solve.
        return dict(info, status="unresolved", reason=str(exc))
    if case.calibration:
        info["contact_calibration"] = result.contact_calibration
    info.update(
        balance=asdict(result.balance) if result.balance else None,
        skipped_sinks=list(result.skipped_sinks),
        solved_current_a=result.total_current_a,
        source_current_a=result.source_current_a,
        active_cells=result.active_cell_count,
        solver=result.solver_used,
    )
    if (
        not result.balance
        or not result.balance.passed
        or result.skipped_sinks
        or not math.isclose(result.total_current_a, requested, rel_tol=1e-6)
        or not math.isfinite(result.effective_resistance_ohm)
        or any(not math.isfinite(result.sink_voltages_v.get(s.name, math.nan)) for s in sinks)
    ):
        return dict(info, status="unresolved", reason="Terminal or current balance check failed.")
    return dict(
        info,
        status="solved",
        resistance_mohm=1e3 * result.effective_resistance_ohm,
        sink_drops_mv={s.name: -1e3 * result.sink_voltages_v[s.name] for s in sinks},
        dissipation_w=result.joule_power_w,
    )


def pad_resistance(
    board: BoardGeometry,
    *,
    pairs=None,
    sources=None,
    sinks=None,
    current_a=None,
    dx_mm=0.15,
    check_dx_mm=None,
    grid_origin_mm=None,
    max_grid_cells=DEFAULT_GRID_CELLS,
    temp_c=25.0,
    port_radius_mm=None,
    after: BoardGeometry | None = None,
    _reuse_port: Callable[[tuple, Callable[[], dict]], dict] | None = None,
) -> dict:
    """Solve each pair independently, or a simultaneous sources/sinks load.

    A supplied radius selects circular centre contacts with passive sheet
    spreading. Report unresolved probes if either centre lacks intact copper.
    """
    dx = number(dx_mm, "dx_mm", 0.001, 10)
    calibration = None
    if port_radius_mm is not None:
        radius = number(port_radius_mm, "port_radius_mm", 0.0, math.inf)
        calibration = ContactCalibration(vias=False, port_radius_mm=radius, strict=True)
    if grid_origin_mm is None:
        grid_origin_mm = (0.0, 0.0)
    if not isinstance(grid_origin_mm, (list, tuple)) or len(grid_origin_mm) != 2:
        raise ValueError("grid_origin_mm must contain exactly two coordinates [x,y].")
    origin = tuple(number(v, "grid_origin_mm", -1e6, 1e6) for v in grid_origin_mm)
    if type(max_grid_cells) is not int or not 1 <= max_grid_cells <= MAX_GRID_CELLS:
        raise ValueError(f"max_grid_cells must be an integer from 1 to {MAX_GRID_CELLS}.")
    fine = None
    if check_dx_mm is not None:
        fine = number(check_dx_mm, "check_dx_mm", 0.001, 10)
        if fine >= dx:
            raise ValueError("check_dx_mm must be smaller than dx_mm.")
    temp = number(temp_c, "temp_c", -100, 250)
    settings = dict(
        pairs=pairs, current_a=current_a, sources=sources, sinks=sinks, calibration=calibration
    )
    index = PadIndex(board)
    cases = _circuits(index, **settings)
    other = PadIndex(after) if after is not None else None
    if other:
        repeats = _circuits(other, **settings)
        if [case.net for case in cases] != [case.net for case in repeats]:
            raise ValueError("The fixed endpoints have changed nets between revisions.")

    def measure(idx, tests):
        # Keep the same electrical scope for terminals and intermediate lands. Bare
        # drills remain obstacles for geometry, even when the input assigns a net.
        conductors = [p for p in idx.lands if p.is_conductive]
        model = replace(idx.board, pads=conductors)
        excluded = Counter(p.net for p in idx.board.pads)
        excluded.subtract(p.net for p in conductors)
        groups = defaultdict(list)
        for i, case in enumerate(tests):
            groups[case.net].append(i)
        rows = [{} for _ in tests]
        pitches = (dx,) if fine is None else (dx, fine)
        geometry = None
        layer_names = [layer.name for layer in model.copper_layers()]
        reuse = _reuse_port if idx is index else None
        for positions in groups.values():
            specs = None

            def solve_case(case, pitch):
                nonlocal geometry, specs, mesh
                # Cached ports need neither the board geometry index nor the grid.
                if specs is None:
                    if geometry is None:
                        geometry = BoardGeometryIndex(model)
                    try:
                        specs = build_board_layer_specs(model, case.net, _index=geometry)
                    except ValueError as exc:
                        specs = dict(reason=str(exc))
                if mesh is None:
                    mesh = _mesh_for_pitch(specs, pitch, max_grid_cells, origin)
                return _solve(case, layer_names, temp, mesh)

            # Hold just one mesh at a time. A fine ground plane can already approach
            # the grid limit on its own, even when the terminal list is very short.
            for pitch in pitches:
                mesh = None
                for i in positions:
                    case = tests[i]
                    solved = (
                        solve_case(case, pitch)
                        if reuse is None
                        else reuse(
                            case.reading_key(pitch, origin, temp, max_grid_cells),
                            partial(solve_case, case, pitch),
                        )
                    )
                    if pitch == dx:
                        if excluded[tests[i].net]:
                            solved["excluded_net_pads"] = excluded[tests[i].net]
                        rows[i] = solved
                        continue
                    row = rows[i]
                    row["mesh_check"] = solved
                    if row["status"] == solved["status"] == "solved":
                        change = _difference(row["resistance_mohm"], solved["resistance_mohm"])
                        solved["change_mohm"] = change
                        solved["change_pct"] = (
                            100 * change / row["resistance_mohm"]
                            if row["resistance_mohm"]
                            else None
                        )
                mesh = None
        return {
            "excluded_pad_records": len(idx.board.pads) - len(conductors),
            "results": rows,
        }

    result = dict(
        evaluation_kind="saved_copper_dc",
        mode="independent_pairs" if pairs is not None else "simultaneous_loads",
        conditions=dict(
            dx_mm=dx,
            dy_mm=dx,
            grid_origin_mm=list(origin),
            temp_c=temp,
            source_reference_v=0.0,
            terminal_model=(
                "circular_center_log_self_response"
                if calibration
                else "equipotential_sources_distributed_sinks"
            ),
            **({"port_radius_mm": calibration.port_radius_mm} if calibration else {}),
            check_dx_mm=fine,
            max_grid_cells=max_grid_cells,
            delta_relative_tolerance=_DELTA_RTOL,
            convergence="not_certified",
            current_origin="default_test_current" if pairs and current_a is None else "explicit",
        ),
        baseline=measure(index, cases),
        guidance={
            "resistance_mohm": {
                "unit": "mΩ",
                "basis": "saved_copper_dc",
                "preferred_direction": "lower",
                "definition": "1000 * total Joule loss / total current squared.",
                "scope": "Compare identical ports, loading, temperature and mesh. "
                "Test supply and return separately. DC cannot verify AC decoupling.",
            },
            "sink_drops_mv": {
                "unit": "mV",
                "basis": "specified_sink_currents",
                "preferred_direction": "lower",
                "scope": "A lower equivalent resistance may hide a larger drop at one sink. "
                "Check each load, including reversed_sink_indices on the finer grid.",
            },
            "mesh_check": "Compare change_pct with the proposed gain. A reversal in the "
            "resistance delta needs a finer solve. largest_change identifies the phase and "
            "zero-based results index with the largest absolute percentage change. "
            "Balance cannot establish mesh convergence.",
            "grid_origin_mm": "Grid vertex common to all nets and both pitches, default [0,0]. "
            "Only the net extent is meshed. grid_lower_mm can differ by whole cells.",
            "grid_shift_exceeds_delta": "Refining one version changes the reading by more than "
            "both nontrivial revision deltas. Check the same ports at finer pitch. "
            "This is a sensitivity observation, not an error bound.",
            "delta_relative_tolerance": "Differences within this relative tolerance report zero. "
            "Original readings are retained. This suppresses solver round-off only.",
            "excluded_net_pads": "Records on this net excluded from the mesh. Verify missing "
            "footprints, conflicting records and non-plated holes before relying on the result.",
        },
    )
    if other:
        result["after"] = measure(other, repeats)
    return _summarize(result)


def compare_resistance(before: dict, after: dict) -> dict:
    """Combine two snapshot-local solves only if their excitation and settings agree."""
    if before["conditions"] != after["conditions"] or before["mode"] != after["mode"]:
        raise ValueError("Solve conditions must match between revisions.")
    rows = before["baseline"]["results"]
    other = after["baseline"]["results"]
    if len(rows) != len(other):
        raise ValueError("Different numbers of port sets between revisions.")
    for a, b in zip(rows, other, strict=True):
        if a["sources"] != b["sources"] or a["sinks"] != b["sinks"]:
            raise ValueError("The fixed ports or currents have changed between revisions.")
        if a["net"] != b["net"]:
            raise ValueError("The fixed endpoints have changed nets between revisions.")
    return _summarize(dict(before, after=after["baseline"]))


def _delta(a, b):
    if a["status"] != "solved" or b["status"] != "solved":
        return None
    return dict(
        resistance_mohm=_difference(a["resistance_mohm"], b["resistance_mohm"]),
        sink_drops_mv={
            pin: _difference(drop, b["sink_drops_mv"][pin])
            for pin, drop in a["sink_drops_mv"].items()
        },
    )


def _grid_shift_exceeds_delta(a, b, af, bf):
    """Compare observed changes, without assigning an acceptance tolerance or a score."""
    revision = max(abs(_difference(a, b)), abs(_difference(af, bf)))
    shift = max(abs(_difference(a, af)), abs(_difference(b, bf)))
    return 0 < revision < shift


def _comparison_delta(a, b):
    change = _delta(a, b)
    if change is not None and "mesh_check" in a:
        fine = _delta(a["mesh_check"], b["mesh_check"])
        if fine is not None:
            fine["resistance_sign_reversed"] = (
                change["resistance_mohm"] * fine["resistance_mohm"] < 0
            )
            reversed_sinks = [
                i
                for i, sink in enumerate(a["sinks"])
                if change["sink_drops_mv"][sink["pad"]] * fine["sink_drops_mv"][sink["pad"]] < 0
            ]
            if reversed_sinks:
                fine["reversed_sink_indices"] = reversed_sinks
            af, bf = a["mesh_check"], b["mesh_check"]
            if _grid_shift_exceeds_delta(
                a["resistance_mohm"],
                b["resistance_mohm"],
                af["resistance_mohm"],
                bf["resistance_mohm"],
            ):
                fine["resistance_grid_shift_exceeds_delta"] = True
            indices = [
                i
                for i, sink in enumerate(a["sinks"])
                if _grid_shift_exceeds_delta(
                    *(row["sink_drops_mv"][sink["pad"]] for row in (a, b, af, bf))
                )
            ]
            if indices:
                fine["sink_grid_shift_exceeds_delta_indices"] = indices
        change["mesh_check"] = fine
    return change


def _summarize(result: dict) -> dict:
    rows = result["baseline"]["results"]
    if "after" in result:
        after_rows = result["after"]["results"]
        result["delta"] = [_comparison_delta(a, b) for a, b in zip(rows, after_rows, strict=True)]
        rows = rows + after_rows
    solved = sum(r["status"] == "solved" for r in rows)
    result["summary"] = {"requested": len(rows), "solved": solved, "unresolved": len(rows) - solved}
    if "delta" in result and result["mode"] == "simultaneous_loads" and result["delta"][0]:
        drops = result["delta"][0]["sink_drops_mv"].values()
        if len(drops) > 1:
            result["summary"]["sink_deltas"] = dict(
                higher=sum(v > 0 for v in drops),
                lower=sum(v < 0 for v in drops),
                unchanged=sum(v == 0 for v in drops),
            )
    if excluded := sum(bool(r.get("excluded_net_pads")) for r in rows):
        result["summary"]["cases_with_excluded_net_pads"] = excluded
    if result["conditions"]["check_dx_mm"] is not None:
        checks = [row["mesh_check"] for row in rows]
        n_fine = sum(c["status"] == "solved" for c in checks)
        result["summary"]["mesh_check"] = dict(
            requested=len(checks),
            solved=n_fine,
            unresolved=len(checks) - n_fine,
            compared=sum("change_mohm" in c for c in checks),
        )
        # A bounded view may not include the most grid-sensitive case. Point to its
        # exact row without repeating the terminal list, or setting a pass threshold.
        changes = (
            (phase, i, row["mesh_check"]["change_pct"])
            for phase in ("baseline", "after")
            for i, row in enumerate(result.get(phase, {}).get("results", []))
            if row["mesh_check"].get("change_pct") is not None
        )
        largest = max(changes, key=lambda item: abs(item[2]), default=None)
        if largest is not None:
            phase, i, pct = largest
            result["summary"]["mesh_check"]["largest_change"] = dict(
                phase=phase, index=i, change_pct=float(f"{pct:.9g}")
            )
        if "delta" in result:
            paired = [r["mesh_check"] for r in result["delta"] if r and r["mesh_check"]]
            result["summary"]["mesh_check"].update(
                paired_deltas=len(paired),
                resistance_sign_reversals=sum(c["resistance_sign_reversed"] for c in paired),
            )
            if n := sum(len(c.get("reversed_sink_indices", ())) for c in paired):
                result["summary"]["mesh_check"]["sink_sign_reversals"] = n
            resistances = sum(bool(c.get("resistance_grid_shift_exceeds_delta")) for c in paired)
            drops = sum(len(c.get("sink_grid_shift_exceeds_delta_indices", ())) for c in paired)
            if resistances or drops:
                result["summary"]["mesh_check"]["grid_shift_exceeds_delta"] = dict(
                    resistances=resistances, sink_drops=drops
                )
    return result
