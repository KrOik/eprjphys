"""DC contact ablations on the uniform two-plane coupon. Run as a module from the repo root."""

from __future__ import annotations

import math
from dataclasses import dataclass

import numpy as np
from scipy.sparse import coo_matrix, csr_matrix, diags, kronsum
from scipy.sparse.linalg import spsolve

from eprjphys.core.ir import Via
from eprjphys.solvers import BoardDiscretization, CachedDCIRModel
from eprjphys.solvers.analytical import copper_resistivity
from eprjphys.solvers.field_operator import branch_terms

if __package__:
    from .benchmark_field_studies import bind, coupon
else:
    from benchmark_field_studies import bind, coupon

SHEET_OHM = copper_resistivity(25) / 35e-6


def effective_radius_mm(rc: np.ndarray, h: float, margin: int = 32) -> float:
    """Infinite sheet approximation for equal weights centred at the stencil barycentre.

    Solve the unit-sheet, unit-current problem. Boundary voltage is -log(r/h)/(2*pi).
    The arbitrary reference length h cancels in the inferred physical radius.
    """
    nodes = rc - rc.min(axis=0) + margin
    shape = nodes.max(axis=0) + margin + 1
    y, x = np.indices(shape)
    cy, cx = nodes.mean(axis=0)
    radial = np.hypot(y - cy, x - cx)
    potential = -np.log(np.maximum(radial, 1.0)) / (2 * math.pi)
    rhs = np.zeros(shape)
    rhs[tuple(nodes.T)] = 1.0 / len(nodes)
    rhs[1] += potential[0]
    rhs[-2] += potential[-1]
    rhs[:, 1] += potential[:, 0]
    rhs[:, -2] += potential[:, -1]

    def line(n: int):
        return diags([-1.0, 2.0, -1.0], [-1, 0, 1], shape=(n - 2, n - 2))

    lap = kronsum(line(shape[1]), line(shape[0]), format="csc")
    interior = rhs[1:-1, 1:-1]
    potential[1:-1, 1:-1] = spsolve(lap, interior.ravel()).reshape(interior.shape)
    return h * math.exp(-2 * math.pi * potential[tuple(nodes.T)].mean())


def contact_ohm(model: CachedDCIRModel, ids: np.ndarray, radius_mm: float) -> float:
    r_eff = effective_radius_mm(model.copper_coords[ids, 1:], model.dx_mm)
    if r_eff <= radius_mm:
        raise ValueError("Enlarge the projection or resolve the physical rim locally.")
    return SHEET_OHM * math.log(r_eff / radius_mm) / (2 * math.pi)


@dataclass(frozen=True)
class Measurement:
    resistance_mohm: float
    currents_a: tuple[float, ...]
    kcl_a: float
    power_error_w: float


def measure(model: CachedDCIRModel, *, via: bool, ports: bool) -> Measurement:
    """Replace selected contacts. Only valid for this symmetric, 1 A, two-plane example."""
    n = model.n_copper
    temp = np.full(model.copper_mask.shape, 25.0)
    _, gx, gy, gv, segment_r = model.mesh.conductances(temp)
    count = model.n_inplane_edges if via else len(model.all_u)
    u, v = model.all_u[:count], model.all_v[:count]
    g = np.concatenate([gx, gy, gv])[:count]
    diag, rows, cols, off = branch_terms(n, u, v, g)
    mat = diags(diag) + coo_matrix((off, (rows, cols)), (n, n))
    free = np.ones(n, dtype=bool)
    load = np.zeros(n)
    load_contact = 0.0
    stamps = []

    def projection(ids: np.ndarray, x: float, y: float) -> csr_matrix:
        # A single monopole is meaningful here only for centred stencils.
        _, rr, cc = model.copper_coords[ids].T
        centre = [model.x_coords_mm[cc].mean(), model.y_coords_mm[rr].mean()]
        if not np.allclose(centre, [x, y], atol=1e-10, rtol=0):
            raise ValueError("Off-centre stencil requires first-moment-preserving weights.")
        return csr_matrix((np.full(len(ids), 1 / len(ids)), ids, [0, len(ids)]), (1, n))

    if via:
        for meta, resistances in zip(model.via_meta, segment_r, strict=True):
            (seg,) = meta.segments
            spec = meta.via
            a = spec.drill_mm / 2
            resistance = resistances[0] + sum(
                contact_ohm(model, ids, a) for ids in (seg.u_cells, seg.v_cells)
            )
            b = projection(seg.u_cells, spec.x_mm, spec.y_mm) - projection(
                seg.v_cells, spec.x_mm, spec.y_mm
            )
            stamps.append((b, resistance))
            mat += (b.T @ b) / resistance

    if ports:
        # Hypothesis: circular, equipotential 0.2 mm diameter electrodes.
        # Use a larger numerical support than the electrode to keep both stamps passive.
        for layer, x in enumerate((1.5, 14.5)):
            dist = np.hypot(model.x_coords_mm - x, model.y_coords_mm[:, None] - 3.5)
            ids = model.cell_id[layer][dist <= 0.1 + model.dx_mm + 1e-10]
            if np.any(ids < 0):
                raise ValueError("Contact too near a copper edge for the infinite-sheet formula.")
            w = projection(ids, x, 3.5)
            resistance = contact_ohm(model, ids, 0.1)
            if layer == 0:
                mat += (w.T @ w) / resistance  # external source = 0 V after shifting
                stamps.append((w, resistance))
            else:
                load[ids] = -1 / len(ids)
                load_contact = resistance
    else:
        free[model.src_cell_ids] = False
        load[model.unknown_cell_ids] = model.base_rhs

    voltage = np.zeros(n)
    voltage[free] = spsolve(mat[free][:, free].tocsc(), load[free])
    residual = np.max(np.abs((mat @ voltage - load)[free]))
    power = g @ np.square(voltage[u] - voltage[v]) + load_contact
    currents = []
    for b, resistance in stamps:
        current = (b @ voltage).item() / resistance
        power += resistance * current**2
        currents.append(current)
    if not via:
        iv = gv * (voltage[model.u_via] - voltage[model.v_via])
        currents = [iv[s.edge_start : s.edge_end].sum() for m in model.via_meta for s in m.segments]
    work = load @ voltage + load_contact
    return Measurement(
        float(work * 1e3),
        tuple(map(float, currents[: len(model.via_meta)])),
        float(residual),
        float(abs(power - work)),
    )


def study(h: float, *, second_via: bool = False) -> CachedDCIRModel:
    board = coupon()
    if second_via:
        board.vias.append(Via("GND", 9.5, 5.5, 0.3, 0.6, "Top", "Bot"))
    return bind(board, BoardDiscretization(board, h))


if __name__ == "__main__":
    print("h_mm  nodes pairs  baseline   via_only  ports_only  both [mOhm]  I1_two_via [A]")
    for spacing in (0.5, 0.25, 0.2, 0.125):
        dc = study(spacing)
        original = dc.solve_with_temperature(solver="spsolve")
        values = [
            measure(dc, via=v, ports=p)
            for v, p in [(False, False), (True, False), (False, True), (True, True)]
        ]
        np.testing.assert_allclose(
            values[0].resistance_mohm, 1e3 * original.effective_resistance_ohm
        )
        split = measure(study(spacing, second_via=True), via=True, ports=True)
        print(
            f"{spacing:5g} {len(dc.src_cell_ids):5d} {len(dc.u_via):5d}",
            " ".join(f"{m.resistance_mohm:10.6f}" for m in values),
            f"{split.currents_a[0]:12.7f}",
        )
