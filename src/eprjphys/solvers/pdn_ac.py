"""Two-stage differential PDN sweep. Only the reduced port system is dense."""

import numpy as np
from scipy.sparse import coo_matrix, diags
from scipy.sparse.linalg import splu
from scipy.spatial import cKDTree

from eprjphys.core.capacitor_derating import resolve_capacitor_derating
from eprjphys.core.component_models import CapacitorModelSpec
from eprjphys.core.power_components import supply_contacts
from eprjphys.core.spice_passive import parse_spice
from eprjphys.core.touchstone import parse_touchstone

from .gnd_return import parse_capacitance_farads, sheet_impedance_ohm_per_sq
from .parallel_pool import ParallelSweepExecutor
from .pdn_network import _contact
from .pdn_transient import step_response
from .power_tree import diode_for, terminals
from .return_planes import SheetCoupling


def smith_target(total_mv, delta_mv, accuracy_mv, step_a, slew_a_per_us):
    low, high = total_mv if isinstance(total_mv, (list, tuple)) else (total_mv, total_mv)
    room = min(low + delta_mv, high - delta_mv) - accuracy_mv
    return room * 0.001 / abs(step_a), slew_a_per_us * 1e6 / (np.pi * abs(step_a))


def cavity_frequency_hz(length_m, width_m, er, m=1, n=0):
    return 299792458 / (2 * np.sqrt(er)) * np.hypot(m / length_m, n / width_m)


def mask_verdict(f, z, points, bandwidth_hz, upper_hz=None):
    x, y = np.array(points, float).T
    if np.any(np.diff(x) <= 0) or min(x) <= 0 or min(y) <= 0:
        raise ValueError("Mask needs increasing frequencies and positive impedances")
    mask = np.exp(np.interp(np.log(f), np.log(x), np.log(y)))
    active = (f >= bandwidth_hz) & (f <= (upper_hz or f[-1]))
    out = dict(mask_ohm=mask.tolist(), status="INCOMPLETE")
    if active.any():
        db = 20 * np.log10(mask / np.maximum(abs(z), 1e-18))
        i = np.argmin(np.where(active, db, np.inf))
        out.update(
            margin_db=db[i],
            worst_hz=f[i],
            peak_hz=f[np.argmax(abs(z) * active)],
            status="PASS" if db[i] >= 0 else "FAIL",
        )
    return out


def _edge_sites(xyz, u, v):
    """Per-edge endpoint coordinates for SheetCoupling.

    Two disconnected copper pieces of one cut cell can each own a face at the same lattice
    site on the same layer. They are side by side, not stacked, so give the duplicates a
    private row and let only genuinely stacked faces form inductive groups.
    """
    n = len(u)
    coords = np.vstack((xyz[u], xyz[v])).astype(np.int64)
    if n:
        a, b = coords[:n], coords[n:]
        key = np.column_stack((a, b[:, 2] == a[:, 2]))
        _, first = np.unique(key, axis=0, return_index=True)
        dup = np.ones(n, dtype=bool)
        dup[first] = False
        if dup.any():
            fake = int(coords[:, 1].max()) + 2 + 2 * np.arange(int(dup.sum()))
            coords[np.flatnonzero(dup), 1] = fake
            coords[n + np.flatnonzero(dup), 1] = fake + (b[dup, 1] - a[dup, 1])
    return coords, np.arange(n), n + np.arange(n)


def _node_voltage(field):
    return field.node_voltage_v if field.node_voltage_v is not None else field.voltage_v


def _solve_anchor(model, f: float) -> np.ndarray:
    """One sparse factorization and a block triangular solve for *all* ports."""
    (
        thicknesses, temp, geom, level, gaps, coupling, via_r_arr, via_l,
        caps_arr, diff, base_total, inc, inc_complex,
    ) = model
    w = 2 * np.pi * f
    internal = np.array(
        [sheet_impedance_ohm_per_sq(f, t / 2, 0, temp_c=temp) / 2 for t in thicknesses]
    )
    y = geom / (internal[level] + 1j * w * 1.25663706e-6 * max(gaps.sum() / 2, 1e-4))
    mutual = coupling.admittance(w, internal, level, y)
    conductance = diags(
        np.r_[y, 1 / (via_r_arr + 1j * w * via_l), 1j * w * caps_arr], format="csr"
    )
    if len(mutual):
        i, k = coupling.i, coupling.j
        conductance += coo_matrix(
            (np.tile(mutual, 2), (np.r_[i, k], np.r_[k, i])), shape=conductance.shape
        )
    matrix = (diff.T @ conductance @ diff).tocsc()
    if base_total is not None:
        matrix = matrix + base_total
    try:
        lu = splu(
            matrix,
            permc_spec="MMD_AT_PLUS_A",
            diag_pivot_thresh=0.001,
            options={"SymmetricMode": True},
        )
    except RuntimeError:
        lu = splu(matrix)
    return inc.T @ lu.solve(inc_complex)


def _solve_anchor_band(model, band):
    return [_solve_anchor(model, f) for f in band]


def _copper(grid, board, nets, ground, ports, anchors, base, near_rail, temp, *, full_prefix=0):
    meshes = {net: grid.copper(net) for net in nets}
    coords = []
    edges = []
    widths = []
    vertical = []
    via_r = []
    offset = {}
    labels = {}
    total = 0
    for net, m in meshes.items():
        offset[net] = total
        total += len(m.copper_coords)
        coords.append(m.copper_coords)
        u, v = np.r_[m.u_x, m.u_y], np.r_[m.v_x, m.v_y]
        edges.append(np.array([u, v]) + offset[net])
        widths.append(np.r_[m.geom_x, m.geom_y] / m.thicknesses_m[m.copper_coords[u, 0]])
        vertical.append(np.array([m.u_via, m.v_via]) + offset[net])
        via_r.extend(1 / m.conductances(np.full_like(m.copper_mask, temp, dtype=float))[3])
    xyz = np.vstack(coords)
    u, v = np.hstack(edges)
    a, b = np.hstack(vertical)
    geom = np.concatenate(widths)
    gaps = np.diff(m.layer_z_mm) * 0.001
    coupling = SheetCoupling.build(*_edge_sites(xyz, u, v), geom, gaps)
    level = xyz[u, 0]
    # Each incidence column is a differential (power, return) pad pair.
    if total * len(ports) > 20_000_000:
        raise ValueError("PDN port system too large. Increase dx_mm or reduce ports")
    injection = np.zeros((total, len(ports)))
    for j, pair in enumerate(ports):
        for sign, p in zip((1, -1), pair, strict=True):
            if p is None:
                continue
            if p.net in labels and labels[p.net] != p.island:
                raise ValueError(f"DISCONNECTED AC port on {p.net}")
            labels[p.net] = p.island
            np.add.at(injection[:, j], p.cells + offset[p.net], p.weights * sign)
    active = np.zeros(total, bool)
    for net, (_, island) in labels.items():
        active[offset[net] : offset[net] + len(meshes[net].labels)] = meshes[net].labels == island
    # Drop uncontacted islands. Aggregate only distant ground cells on the same layer.
    parent = np.arange(total)
    if ground in meshes and near_rail:
        ids = np.arange(offset[ground], offset[ground] + len(meshes[ground].labels))
        near = np.r_[np.arange(offset[ground]), np.flatnonzero(np.any(injection, axis=1))]
        distances = cKDTree(xyz[near, 1:]).query(xyz[ids, 1:])[0] * grid.dx_mm
        far = ids[(distances > max(5.0, gaps.sum() * 5000)) & active[ids]]
        if far.size:
            _, first, idx = np.unique(
                xyz[far] // [1, 3, 3], axis=0, return_index=True, return_inverse=True
            )
            parent[far] = far[first[idx.ravel()]]
    live, idx = np.unique(parent[active], return_inverse=True)
    # Only an actual contraction needs separate low-frequency solves. Skip
    # those anchors here: the caller supplies them from the full return mesh.
    prefix = full_prefix if len(live) < len(idx) else 0
    frequencies = anchors[prefix:]
    project = coo_matrix(
        (np.ones(len(idx)), (np.flatnonzero(active), idx)), shape=(total, len(live))
    ).tocsr()
    inc = project.T @ injection
    # Overlap capacitance between successive unlike sheets.
    er = np.mean([s.permittivity or 4.2 for s in board.stackup if s.kind == "dielectric"] or [4.2])
    cap_u = []
    cap_v = []
    caps = []
    if ground in meshes:
        g = meshes[ground]
        for net, h in meshes.items():
            if net == ground:
                continue
            for i in range(len(gaps) + 1):
                for k in (i - 1, i + 1):
                    if not 0 <= k <= len(gaps):
                        continue
                    mask = g.copper_mask[i] & h.copper_mask[k]
                    cap_u.extend(g.cell_id[i][mask] + offset[ground])
                    cap_v.extend(h.cell_id[k][mask] + offset[net])
                    caps.extend(
                        [8.8541878128e-12 * er * (grid.dx_mm * 0.001) ** 2 / gaps[min(i, k)]]
                        * int(mask.sum())
                    )
    src, dst = np.r_[u, a, cap_u].astype(int), np.r_[v, b, cap_v].astype(int)
    keep = active[src] & active[dst]
    rows = np.arange(len(src))
    diff = (
        coo_matrix(
            (np.r_[keep * 1.0, -1.0 * keep], (np.r_[rows, rows], np.r_[src, dst])),
            shape=(len(src), total),
        ).tocsr()
        @ project
    )
    if ground in meshes:
        fixed = np.flatnonzero(inc[:, 0] < 0)[0]
        free = np.arange(len(live)) != fixed
        inc = inc[free]
        diff = diff[:, free]
    hu, hv = xyz[a, 0], xyz[b, 0]
    via_l = 2e-10 * np.abs(np.array(m.layer_z_mm)[hu] - np.array(m.layer_z_mm)[hv])
    inc_complex = inc.astype(complex)
    via_r_arr = np.asarray(via_r, dtype=float)
    caps_arr = np.asarray(caps, dtype=float)
    base_idx = np.flatnonzero(base)
    base_mats = []
    for j in base_idx:
        ids = np.flatnonzero(inc[:, j])
        vals = inc[ids, j]
        base_mats.append(
            coo_matrix(
                (
                    base[j] * np.outer(vals, vals).ravel(),
                    (np.repeat(ids, len(ids)), np.tile(ids, len(ids))),
                ),
                shape=(inc.shape[0], inc.shape[0]),
            ).tocsc()
        )
    base_total = sum(base_mats[1:], base_mats[0]) if base_mats else None

    model = (
        m.thicknesses_m, temp, geom, level, gaps, coupling, via_r_arr, via_l,
        caps_arr, diff, base_total, inc, inc_complex,
    )
    # Coupled multilayer SuperLU factors can take ~1.6 GiB per 225k unknowns,
    # in addition to the port block and interpreter. Share the operator only.
    worker_mb = 192 + (8192 * len(inc) + 3 * inc_complex.nbytes) // (1024 * 1024)
    shared_mb = (inc.nbytes + inc_complex.nbytes + 32 * diff.nnz) // (1024 * 1024)
    executor = ParallelSweepExecutor(
        thread_threshold=500 * len(frequencies),
        worker_memory_mb=worker_mb,
        shared_memory_mb=shared_mb,
        max_blas_threads=1,
        uniform_cost=True,
    )
    work_size = len(inc) * len(frequencies)
    plan = executor.plan(len(frequencies), work_size)
    bands = executor.map_batches(_solve_anchor_band, model, frequencies, work_size=work_size)
    result = [z for band in bands for z in band]
    return np.array(result), dict(
        cells=int(active.sum()), unknowns=inc.shape[0], anchors=len(anchors),
        sweep_backend=plan.backend, sweep_workers=plan.workers,
        coarse_anchors=len(frequencies) if len(live) < len(idx) else 0,
    )


def sweep(
    board, grid, load, reg, links, models, dc, fields, temperature, config, *, c_at_bias=None
):
    lo, hi = config.get("frequency_hz", [100, 1e9])
    density = config.get("points_per_decade", 200)
    if not 0 < lo < hi <= 1e12 or not 2 <= density <= 1000:
        raise ValueError("Invalid frequency sweep")
    if not 1 <= config.get("anchors_per_decade", 8) <= 24:
        raise ValueError("Choose 1..24 copper anchors per decade")
    decades = np.log10(hi / lo)
    f = np.geomspace(lo, hi, int(np.ceil(decades * density)) + 1)
    explicit_apd = "anchors_per_decade" in config
    apd = min(24, config.get("anchors_per_decade", 8))
    if not explicit_apd:
        est_cells = len(grid.copper(load.net).copper_coords)
        if not dc["ideal_return"] and load.ground_net:
            est_cells += len(grid.copper(load.ground_net).copper_coords)
        if est_cells > 15_000:
            apd = min(apd, 3)
        elif est_cells > 5_000:
            apd = min(apd, 4)
    anchors = np.geomspace(lo, hi, int(np.ceil(decades * apd)) + 1)
    s = 2j * np.pi * f
    gnd = load.ground_net
    ideal = dc["ideal_return"]
    contacts = supply_contacts(board) if config.get("infer_supply_pins") else {}

    def contact(net, ref, pins=()):
        if ideal and net == gnd:
            return None
        pins = pins or contacts.get((ref, net), ())
        return _contact(grid.copper(net), net, terminals(board, net, ref, pins))

    def pair(net, ref, pins=(), negative=()):
        return contact(net, ref, pins), contact(gnd, ref, negative)

    ports = [
        pair(
            load.net, load.refdes, config.get("probe_pins", []), config.get("probe_ground_pins", [])
        )
    ]
    base = [0]
    admittance = [np.zeros_like(s)]
    nets = list(dict.fromkeys([reg.output_net, load.net, *[x.output_net for x in links]]))
    for phase in reg.phases or [None]:
        ref = phase.refdes if phase else reg.refdes
        ports.append(
            (contact(reg.output_net, ref, phase.pins if phase else []), contact(gnd, reg.refdes))
        )
        base.append(100)
        admittance.append(
            1
            / (
                max(1e-7, config.get("vrm_r_ohm", 0.001) + (phase.resistance_ohm if phase else 0))
                + s * config.get("vrm_l_h", 1e-9)
            )
        )
    for link in links:
        ports.append((contact(link.input_net, link.refdes), contact(link.output_net, link.refdes)))
        base.append(100)
        z = link.resistance_ohm + s * link.esl_h
        if link.spice:
            z += parse_spice(models["spice"][link.spice]).impedance(f)
        if link.diode:
            z += diode_for(models, link.diode).impedance(f, dc["series"][link.refdes]["current_a"])
        admittance.append(1 / (z + 1e-10))
    active_islands: dict[str, tuple[str, int]] = {}
    for pair_item in ports:
        for port_end in pair_item:
            if port_end is not None and port_end.net not in active_islands:
                active_islands[port_end.net] = port_end.island
    capacitors = []
    values = {p.refdes: p for p in board.components}
    refs = board.net_to_refs()
    for net in nets:
        for ref in sorted(set(refs.get(net, [])) & set(refs.get(gnd, []))):
            spec = models.get("capacitors", {}).get(ref)
            comp = values.get(ref)
            if comp is not None and comp.dnp:
                continue
            if spec is None:
                if not ref.upper().startswith("C") or comp is None:
                    continue
                c, inductance, r = parse_capacitance_farads(comp.value, comp.footprint)
                cap = None
                esr_ohm, esl_h, spice_key, nominal_f = r, inductance, None, c
            else:
                cap = CapacitorModelSpec.from_dict(spec)
                esr_ohm, esl_h, spice_key, nominal_f = (
                    cap.esr_ohm,
                    cap.esl_h,
                    cap.spice,
                    cap.nominal_f,
                )
            try:
                p, q = pair(net, ref)
            except ValueError:
                continue
            if (p.net in active_islands and active_islands[p.net] != p.island) or (
                q is not None and q.net in active_islands and active_islands[q.net] != q.island
            ):
                continue

            def sample(port, array):
                m = grid.copper(port.net)
                values = array if np.ndim(array) == 1 else m.node_values(array)
                return float(port.weights @ values[port.cells])

            bias = sample(p, _node_voltage(fields[net])) - (
                sample(q, _node_voltage(fields[gnd])) if q else 0.0
            )
            temp_c = sample(p, temperature)
            derated = resolve_capacitor_derating(
                comp,
                nominal_f,
                bias,
                temperature_c=temp_c,
                model_spec=cap,
                c_at_bias=(c_at_bias or {}).get(ref),
            )
            if "srf_hz" not in derated:
                derated["srf_hz"] = (
                    1 / (2 * np.pi * np.sqrt(derated["effective_f"] * esl_h)) if esl_h else None
                )
            z = esr_ohm + s * esl_h + 1 / (s * derated["effective_f"])
            if spice_key:
                z = (
                    parse_spice(models["spice"][spice_key]).impedance(f)
                    + (1 / derated["effective_f"] - 1 / nominal_f) / s
                )
            ports.append((p, q))
            base.append(0)
            admittance.append(1 / z)
            capacitors.append(dict(refdes=ref, impedance_ohm=abs(z).tolist(), **derated))
    package = models.get("packages", {}).get(load.refdes)
    if package:
        pkg = parse_touchstone(package["text"], package.get("ports"))
        roles = package.get("roles") or pkg.roles()
        if package.get("ball_pins") and len(package["ball_pins"]) != roles.count("pcb_balls"):
            raise ValueError("ball_pins must match the ordered pcb_balls ports")
        for pins in package.get("ball_pins", []):
            ports.append(pair(load.net, load.refdes, [pins]))
            base.append(0)
            admittance.append(np.zeros_like(s))
    if len(ports) > 192:
        raise ValueError("Too many ports for the dense sweep")
    base = np.asarray(base)
    if not ideal:
        nets.append(gnd)

    # Use the uncontracted return below the VRM crossover, including the
    # first anchor above it so interpolation cannot alter the low-frequency path.
    depth = min(len(anchors), int(np.searchsorted(anchors, reg.loop_bandwidth_hz)) + 1)
    coarse = config.get("near_rail", True) and not ideal and depth < len(anchors)
    temp = float(temperature.mean())
    cu, stats = _copper(
        grid, board, nets, gnd, ports, anchors, base, coarse, temp, full_prefix=depth
    )
    stats["full_return_anchors"] = len(anchors)
    if stats["coarse_anchors"]:
        low, full = _copper(grid, board, nets, gnd, ports, anchors[:depth], base, False, temp)
        cu = np.concatenate((low, cu))
        stats["full_return_anchors"] = depth
        stats["full_return_workers"] = full["sweep_workers"]
        stats["full_return_unknowns"] = full["unknowns"]
    # Interpolate real part and effective inductance separately to preserve R+jwL.
    result = []
    delta = np.array(admittance).T - base
    count = len(ports)
    balls = len(package.get("ball_pins", [])) if package else 0
    for index in range(0, len(f), 64):
        sub = slice(index, index + 64)
        freq = f[sub]
        dense = np.array(
            [
                np.interp(freq, anchors, a.real)
                + 1j * freq * np.interp(freq, anchors, a.imag / anchors)
                for a in cu.reshape(len(cu), -1).T
            ]
        ).T.reshape(-1, count, count)
        response = np.linalg.solve(np.eye(count) + dense * delta[sub, None, :], dense)
        result.extend(response[:, -balls:, -balls:] if balls else response[:, 0, 0])
    z = np.array(result)
    if package:
        z = pkg.die_impedance(f, z, roles)
    w = s.imag
    out = dict(
        frequency_hz=f.tolist(),
        z_ohm=abs(z).tolist(),
        resistance_ohm=z.real.tolist(),
        reactance_ohm=z.imag.tolist(),
        phase_deg=np.angle(z, deg=True).tolist(),
        leq_h=(np.maximum(0, z.imag) / w).tolist(),
        ceq_f=np.divide(-1, w * z.imag, out=np.zeros_like(w), where=z.imag < 0).tolist(),
        capacitors=capacitors,
        mesh=stats,
        die_probe=bool(package),
        bandwidth_hz=reg.loop_bandwidth_hz,
    )
    if load.load_step:
        step = load.load_step
        out["transient"] = step_response(
            f,
            z,
            step.step_a * np.sign(reg.voltage_v),
            step.slew_a_per_us,
            reg.loop_bandwidth_hz,
            config.get("phase_margin_deg", 60),
            reg.load_line_ohm,
        )
    return out
