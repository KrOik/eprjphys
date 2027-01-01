"""Independent checks of the local 3D DC via API."""

import math
from dataclasses import replace

import numpy as np
import pytest

from conftest import assert_seal_valid
from eprjphys.adapters import load_board
from eprjphys.core.watermark import verify_structured_dict
from eprjphys.demo import demo_board_path
from eprjphys.solvers.via_fem_3d import (
    MultilayerViaSection,
    ViaLayerConfig,
    ViaSection,
    board_via_study,
    board_via_study_multilayer,
    sector_union,
    solve_multilayer_via,
    solve_via,
)

S = ViaSection(0.3, 0.02, 1.5, 4e7, 0.5, 0.035, 0.035, 5.8e7)


@pytest.mark.parametrize("n", [1, 2, 4])
def test_uniform_shell(n):
    r = solve_via(S, current_a=2, refinement=n, shell_only=True, fields=True)
    area = math.pi * (0.15**2 - 0.13**2) * 1e-6
    expected = 0.0015 / (4e7 * area)
    assert r["resistance_ohm"] == pytest.approx(expected, rel=1e-9)
    assert r["loss_w"] == pytest.approx(4 * expected, rel=1e-9)
    f = r["fields"]
    z = np.array(f["r_theta_z_m_rad_m"])[:, 2]
    np.testing.assert_allclose(f["potential_v"], 2 * expected * (1 - z / 0.0015), atol=1e-12)
    j = np.array(f["center_j_r_theta_z_a_m2"])
    assert abs(j[:, :2]).max() < 0.01
    np.testing.assert_allclose(j[:, 2], 2 / area, rtol=1e-9)


def test_periodic_contacts_and_materials():
    a = solve_via(S, current_a=1, refinement=2, fields=True)
    # Rigid rotation through periodic seam leaves port power invariant.
    b = solve_via(
        S, current_a=2, refinement=2, ports=((0.37, math.pi / 4), (0.37 + math.pi, math.pi / 4))
    )
    assert b["loss_w"] == pytest.approx(4 * a["loss_w"], rel=1e-9)
    c = solve_via(replace(S, foil_s_m=S.foil_s_m / 2), current_a=1, refinement=2)
    assert c["resistance_ohm"] > a["resistance_ohm"]
    assert a["region_w"]["top"] == pytest.approx(a["region_w"]["bottom"])
    f = a["fields"]
    v = np.array(f["potential_v"])
    assert np.all(v[f["source_nodes"]] == a["voltage_v"])
    assert np.all(v[f["sink_nodes"]] == 0)
    j = np.array(f["center_j_r_theta_z_a_m2"])
    assert j[:, 1].min() < -1e6 and j[:, 1].max() > 1e6
    assert j[:, 0].min() < -1e6 and j[:, 0].max() > 1e6
    # Source and sink on the same side reduce circumferential spreading.
    near = solve_via(S, current_a=1, refinement=2, ports=((0, math.pi / 4),) * 2)
    assert near["resistance_ohm"] < a["resistance_ohm"]


@pytest.fixture(scope="module")
def demo():
    return load_board(demo_board_path())


def _demo_via_target(board):
    """Select the first unfilled through-via on ``board`` accepted by ``board_via_study``."""
    for idx, via in enumerate(board.vias):
        try:
            board_via_study(
                board,
                via_index=idx,
                net=via.net,
                current_a=1,
                assumed_plating_um=20,
                assumed_barrel_s_m=4e7,
                assume_nominal_copper=True,
                levels=(1,),
            )
            return idx, via.net
        except ValueError:
            continue
    raise ValueError(f"Demo board {board.name!r} has no valid unfilled through-via for 3D FEM.")


def study(b, **kw):
    default_idx, default_net = 0, "+5V"
    return board_via_study(
        b,
        **(
            dict(
                via_index=default_idx,
                net=default_net,
                current_a=1,
                assumed_plating_um=20,
                assumed_barrel_s_m=4e7,
                assume_nominal_copper=True,
            )
            | kw
        ),
    )


@pytest.mark.watermark
def test_demo(demo):
    via_idx, via_net = _demo_via_target(demo)
    result = study(demo, via_index=via_idx, net=via_net)
    assert_seal_valid(result, expected_surface="cli")
    assert isinstance(result["assumptions"]["missing_foil_material"], bool)
    assert result["centre_span_mm"] == pytest.approx(1.634998, rel=1e-4)
    a, b, c = result["levels"]
    assert a["elements"] * 64 == b["elements"] * 8 == c["elements"]
    assert c["delta_r_rel"] < 0.007 < b["delta_r_rel"]
    assert c["resistance_ohm"] == pytest.approx(0.00288417, rel=1e-4)
    assert c["resistance_ohm"] > result["same_sigma_25d_barrel_ohm"]
    angles = np.asarray(c["port_centre_half_angle_rad"])
    assert angles.shape == (2, 2)
    np.testing.assert_allclose(angles[:, 1], [math.pi / 6, math.pi / 6])
    for r in (a, b, c):
        assert max(r[k] for k in ("kcl_rel", "interior_l1_rel", "energy_rel")) < 1e-8
        assert r["mid_cut_a"] == pytest.approx(1, rel=1e-8)
        assert sum(r["region_w"].values()) == pytest.approx(r["voltage_v"])
        assert all(x > 0 for x in r["region_w"].values())


@pytest.mark.parametrize(
    "kw",
    [
        dict(via_index=-1),
        dict(assumed_plating_um=160),
        dict(assumed_barrel_s_m=math.nan),
        dict(current_a=True),
        dict(levels=(1, 2, 5)),
        dict(levels=(2, 1)),
        dict(net="missing"),
        dict(via_index=1, net="+5V"),
    ],
)
def test_guards(demo, kw):
    with pytest.raises(ValueError):
        study(demo, **kw)


def test_missing_geometry(demo):
    via_idx, via_net = _demo_via_target(demo)
    top, core, bottom = demo.stackup
    with pytest.raises(ValueError):
        study(
            replace(demo, stackup=[replace(top, foil_record=("", top.thickness_m)), core, bottom]),
            via_index=via_idx,
            net=via_net,
            assume_nominal_copper=False,
        )
    for layers in (
        [top, bottom],
        [replace(top, foil_record=("cu", None)), core, bottom],
        [replace(top, foil_record=("Al", top.thickness_m)), core, bottom],
        [top, replace(core, assumed=("thickness",)), bottom],
    ):
        with pytest.raises(ValueError):
            study(replace(demo, stackup=layers), via_index=via_idx, net=via_net)
    with pytest.raises(ValueError):
        study(replace(demo, traces=[]), via_index=via_idx, net=via_net)
    for change in (dict(is_tht_pad=True), dict(fill_sigma_s_per_m=1e6), dict(hole_type="blind")):
        vias = demo.vias.copy()
        vias[via_idx] = replace(vias[via_idx], **change)
        with pytest.raises(ValueError):
            study(replace(demo, vias=vias), via_index=via_idx, net=via_net)


@pytest.mark.watermark
def test_field_export_and_contact_area(demo):
    via_idx, via_net = _demo_via_target(demo)
    result = study(demo, via_index=via_idx, net=via_net, levels=(1, 2), fields=True)
    assert_seal_valid(result, expected_surface="cli")
    first, last = result["levels"]
    assert "fields" not in first
    assert len(last["fields"]["elements"]) == last["elements"]
    assert len(last["fields"]["potential_v"]) == last["nodes"]
    assert last["port_area_mm2"] == pytest.approx([0.6 * math.pi / 6 * 0.035] * 2, rel=1e-3)
    assert result["trace_widths_mm"] == pytest.approx([0.3, 0.3], rel=1e-4)


def test_explicit_geometry_limits():
    for item in (replace(S, drill_mm=0.04), replace(S, foil_s_m=0), replace(S, gap_mm=math.inf)):
        with pytest.raises(ValueError):
            solve_via(item, current_a=1, refinement=1)
    for ports in ((None, None), ((0.0, 0.0), (0.0, 1.0))):
        with pytest.raises(ValueError):
            solve_via(S, current_a=1, refinement=1, ports=ports)


def _control_volume(section, n, contacts):
    """Separate cell-centred flux network, no use of production mesher/shape functions.
    Top rim sector 60..120 degrees and bottom 240..300 degrees.
    Uniform (not FEM graded) axial spacing. Returns port R and region bond energies at 1 A.
    """
    from scipy.sparse import coo_matrix
    from scipy.sparse.linalg import spsolve

    s = section
    r0, rw, rf = 1e-3 * np.array([s.drill_mm / 2 - s.plating_mm, s.drill_mm / 2, s.pad_mm / 2])
    nt = 12 * n
    dt = 2 * math.pi / nt
    r = np.r_[np.linspace(r0, rw, n + 1), np.linspace(rw, rf, 2 * n + 1)[1:]]
    z = (
        1e-3
        * np.r_[
            np.linspace(-s.top_mm, 0, n + 1)[:-1],
            np.linspace(0, s.gap_mm, 8 * n + 1),
            np.linspace(s.gap_mm, s.gap_mm + s.bottom_mm, n + 1)[1:],
        ]
    )
    rc = (r[1:] + r[:-1]) / 2
    dz = np.diff(z)
    cells = {
        (i, t, k): None
        for i in range(3 * n)
        for t in range(nt)
        for k in range(10 * n)
        if i < n or k < n or k >= 9 * n
    }
    cells = {key: j for j, key in enumerate(cells)}
    row, col, conduct = [], [], []
    feed = np.zeros(len(cells))
    wires = [[], []]

    def put(a, b, val):
        row.append(a)
        col.append(b)
        conduct.append(val)

    def connect(a, b, g):
        put(a, a, g)
        put(b, b, g)
        put(a, b, -g)
        put(b, a, -g)

    for (i, t, k), a in cells.items():
        sigma = s.barrel_s_m if i < n else s.foil_s_m
        arc_log = math.log(r[i + 1] / r[i])
        connect(a, cells[i, (t + 1) % nt, k], sigma * dz[k] * arc_log / dt)
        if (i, t, k + 1) in cells:
            gz = sigma * (r[i + 1] ** 2 - r[i] ** 2) * dt / (dz[k] + dz[k + 1])
            connect(a, cells[i, t, k + 1], gz)
        if (i + 1, t, k) in cells:
            sj = s.barrel_s_m if i + 1 < n else s.foil_s_m
            rz = math.log(r[i + 1] / rc[i]) / sigma + math.log(rc[i + 1] / r[i + 1]) / sj
            side = 0 if k < n else 1
            if i == n - 1:
                rz += contacts[side] / r[i + 1]
            g = dt * dz[k] / rz
            b = cells[i + 1, t, k]
            connect(a, b, g)
            if i == n - 1:
                wires[side].append((a, b, g, dt * dz[k] * r[i + 1]))
        if i == 3 * n - 1:
            side = 0 if k < n else 1
            centre = math.pi / 2 if side == 0 else -math.pi / 2
            if math.cos((t + 0.5) * dt - centre) > math.cos(math.pi / 6):
                g = sigma * dt * dz[k] / math.log(rf / rc[i])
                put(a, a, g)
                if side == 0:
                    feed[a] = g
    m = coo_matrix((conduct, (row, col)), shape=(len(feed), len(feed))).tocsr()
    v = spsolve(m, feed, permc_spec="MMD_AT_PLUS_A")
    current = feed @ (1 - v)
    bond_w = []
    for rho, edges in zip(contacts, wires, strict=True):
        bond_w.append(
            sum((g * (v[a] - v[b]) / current) ** 2 * rho / area for a, b, g, area in edges)
        )
    return 1 / current, bond_w


def test_independent_nonuniform_volume_flux():
    # Material contrast, opposite sectors and asymmetric bonds; not the annular 1D limit.
    contacts = (5e-11, 1e-11)
    ports = ((math.pi / 2, math.pi / 6), (-math.pi / 2, math.pi / 6))
    errs = []
    for n in (1, 2, 4):
        r = solve_via(S, current_a=1, refinement=n, ports=ports, contact_rho_ohm_m2=contacts)
        ctrl, powers = _control_volume(S, n, contacts)
        errs.append(abs(r["resistance_ohm"] / ctrl - 1))
        assert abs(r["finite_interfaces"]["top"]["land_to_barrel_a"] - 1) < 1e-7
        assert abs(r["finite_interfaces"]["bottom"]["land_to_barrel_a"] + 1) < 1e-7
        assert r["bulk_loss_w"] + r["contact_loss_w"] == pytest.approx(
            r["resistance_ohm"], rel=1e-8
        )
        if n == 4:
            for label, p in zip(("top", "bottom"), powers, strict=True):
                assert r["finite_interfaces"][label]["loss_w"] == pytest.approx(p, rel=0.03)
    assert errs[0] > errs[1] > errs[2]
    assert errs[-1] < 0.015


def test_contact_geometry_and_peak_not_signoff():
    ports = ((0.0, math.pi / 6), (-2 * math.pi, math.pi / 6))
    folded = ((0.0, math.pi / 6),) * 2
    a = solve_via(S, current_a=1, refinement=1, ports=folded)
    b = solve_via(S, current_a=1, refinement=1, ports=ports)
    assert a["resistance_ohm"] == pytest.approx(b["resistance_ohm"], rel=1e-10)
    # One zero-resistance contact keeps shared nodes, the other has a true jump.
    r = solve_via(S, current_a=2, refinement=2, contact_rho_ohm_m2=(0.0, 1e-11), fields=True)
    q = r["finite_interfaces"]["bottom"]
    f = r["fields"]["finite_interfaces"]["bottom"]
    assert q["area_m2"] == pytest.approx(math.pi * S.drill_mm * S.bottom_mm * 1e-6)
    assert q["land_to_barrel_a"] == pytest.approx(-2.0, rel=1e-8)
    assert q["loss_w"] >= 0.999999 * 4e-11 / q["area_m2"]  # Jensen lower bound
    assert sum(f["loss_w"]) == pytest.approx(q["loss_w"])
    assert sum(f["land_to_barrel_a"]) == pytest.approx(-2.0, rel=1e-8)
    assert "top" not in r["finite_interfaces"]
    bn, fn = np.asarray(f["barrel_face_nodes"]), np.asarray(f["land_face_nodes"])
    xyz = np.asarray(r["fields"]["r_theta_z_m_rad_m"])
    assert np.array_equal(xyz[bn], xyz[fn]) and np.all(bn != fn)


@pytest.mark.parametrize(
    "rc",
    [None, (0.0, None), (True, 0.0), (float("nan"), 0.0), (-1e-9, 0.0), (1e-20, 0.0), (1e-4, 0.0)],
)
def test_invalid_bond_fails_closed(rc):
    with pytest.raises(ValueError):
        solve_via(S, current_a=1, refinement=1, contact_rho_ohm_m2=rc)


def test_no_interface_on_shell():
    with pytest.raises(ValueError):
        solve_via(S, current_a=1, refinement=1, shell_only=True, contact_rho_ohm_m2=(1e-11, 0.0))


def test_board_assumed_contacts(demo):
    via_idx, via_net = _demo_via_target(demo)
    q = study(
        demo,
        via_index=via_idx,
        net=via_net,
        levels=(1,),
        assumed_contact_rho_ohm_m2=(1e-11, 0.0),
        fields=True,
    )
    assert q["assumptions"]["contact_rho_ohm_m2"] == [1e-11, 0.0]
    assert q["net"] == via_net and len(q["layers"]) == 2
    assert "top" in q["levels"][0]["finite_interfaces"]


# ---------------------------------------------------------------------------
# M5a: Multilayer, Filled, Blind/Buried, Multi-Branch/Plane & Self-Heating
# ---------------------------------------------------------------------------


def test_provenance_and_convergence_on_legacy_api(demo):
    res = study(demo)
    assert res["provenance"]["model_basis"] == "numerical"
    assert res["provenance"]["conservation"]["passed"] is True
    assert res["provenance"]["conservation"]["kcl_rel_error"] < 1e-6
    assert res["convergence"]["status"] == "converged"
    assert res["convergence"]["observed_order"] > 0.5
    assert res["convergence"]["gci_rel"] < 0.02

    shell = solve_via(S, current_a=1.0, refinement=2, shell_only=True)
    assert shell["provenance"]["model_basis"] == "numerical"
    assert shell["provenance"]["conservation"]["passed"] is True


@pytest.mark.parametrize("fill_sigma", [0.0, 1.0e6, 1.2e7, 5.8e7])
def test_filled_vs_hollow_analytical_parallel_conductance(fill_sigma):
    layers = (
        ViaLayerConfig("Top", 0.035, 5.8e7, full_plane=True),
        ViaLayerConfig("Bot", 0.035, 5.8e7, full_plane=True),
    )
    sec = MultilayerViaSection(
        drill_mm=0.30,
        plating_mm=0.02,
        pad_mm=0.50,
        barrel_s_m=4.0e7,
        layers=layers,
        dielectric_gaps_mm=(1.50,),
        fill_sigma_s_per_m=fill_sigma,
    )
    res = solve_multilayer_via(sec, refinement=2, current_a=2.0, shell_only=True, fields=True)
    r_drill = 0.15e-3
    r_inner = 0.13e-3
    length_m = (0.035 + 1.50 + 0.035) * 1e-3
    g_barrel = 4.0e7 * math.pi * (r_drill**2 - r_inner**2) / length_m
    g_fill = fill_sigma * math.pi * (r_inner**2) / length_m
    expected_r = 1.0 / (g_barrel + g_fill)
    assert res["resistance_ohm"] == pytest.approx(expected_r, rel=1e-6)
    assert res["loss_w"] == pytest.approx(4.0 * expected_r, rel=1e-6)
    assert res["kcl_rel"] < 1e-9
    assert res["energy_rel"] < 1e-9
    f = res["fields"]
    z = np.asarray(f["r_theta_z_m_rad_m"])[:, 2]
    np.testing.assert_allclose(
        f["potential_v"], 2.0 * expected_r * (1.0 - z / length_m), atol=1e-11
    )
    if fill_sigma > 0.0:
        assert res["region_w"]["fill"] > 0.0
        assert res["region_w"]["fill"] / res["region_w"]["barrel"] == pytest.approx(
            g_fill / g_barrel, rel=1e-6
        )


def test_sector_union_and_near_coincident_angles():
    full, secs = sector_union([(0.0, 0.4), (0.5, 0.4)])
    assert not full
    assert len(secs) == 1
    assert secs[0][1] == pytest.approx(0.65, rel=1e-6)

    # Wrap-around merge across 0 / 2*pi
    full_w, secs_w = sector_union([(0.1, 0.3), (math.tau - 0.1, 0.3)])
    assert not full_w
    assert len(secs_w) == 1
    assert secs_w[0][1] == pytest.approx(0.4, rel=1e-6)

    # Complete ring union
    full_all, _ = sector_union([(0.0, 1.8), (math.pi, 1.8)])
    assert full_all

    # Near-coincident cuts (< 1e-5 rad) across layers must not raise
    layers = (
        ViaLayerConfig("L1", 0.035, 5.8e7, ports=((0.5, 0.3), (0.5 + 0.6 + 2e-6, 0.3))),
        ViaLayerConfig("L2", 0.035, 5.8e7, ports=((0.5 - 3e-6, 0.3),)),
    )
    sec = MultilayerViaSection(0.3, 0.02, 0.55, 4.0e7, layers, (0.5,))
    res = solve_multilayer_via(sec, refinement=2, current_a=1.0)
    assert res["kcl_rel"] < 1e-8
    assert res["energy_rel"] < 1e-8


def _control_volume_multilayer(
    section: MultilayerViaSection,
    n: int,
    port_currents: dict[int, float],
):
    """Independent cell-centered 3D cylindrical control-volume network for 4-layer split test.

    No shared mesher or Q1 shape functions with production code. Uses uniform axial spacing
    and logarithmic radial resistances across barrel and annular pads.
    """
    from scipy.sparse import coo_matrix
    from scipy.sparse.linalg import spsolve

    s = section
    r0 = (s.drill_mm / 2.0 - s.plating_mm) * 1e-3
    rw = (s.drill_mm / 2.0) * 1e-3
    rf = (s.pad_mm / 2.0) * 1e-3
    nt = 24 * n
    dt = math.tau / nt

    nr_barrel = n
    nr_pad = 2 * n
    r = np.r_[np.linspace(r0, rw, nr_barrel + 1), np.linspace(rw, rf, nr_pad + 1)[1:]]
    rc = 0.5 * (r[1:] + r[:-1])

    z_pts = [0.0]
    cu_idx: list[int] = []
    for l_idx, layer in enumerate(s.layers):
        z_cu = np.linspace(z_pts[-1], z_pts[-1] + layer.thickness_mm, n + 1)[1:]
        cu_idx.extend([l_idx] * n)
        z_pts.extend(z_cu.tolist())
        if l_idx < len(s.layers) - 1:
            gap_n = 4 * n
            z_g = np.linspace(z_pts[-1], z_pts[-1] + s.dielectric_gaps_mm[l_idx], gap_n + 1)[1:]
            cu_idx.extend([-1] * gap_n)
            z_pts.extend(z_g.tolist())
    z = np.asarray(z_pts, dtype=float) * 1e-3
    dz = np.diff(z)

    cells: dict[tuple[int, int, int], int] = {}
    for k, c_l in enumerate(cu_idx):
        for i in range(nr_barrel + nr_pad):
            if i >= nr_barrel and (c_l < 0 or not s.layers[c_l].has_pad):
                continue
            for t in range(nt):
                cells[(i, t, k)] = len(cells)

    row, col, cond = [], [], []

    def put(a: int, b: int, val: float) -> None:
        row.append(a)
        col.append(b)
        cond.append(val)

    def connect(a: int, b: int, g: float) -> None:
        put(a, a, g)
        put(b, b, g)
        put(a, b, -g)
        put(b, a, -g)

    port_conductances: dict[int, list[tuple[int, float]]] = {}
    for l_idx, layer in enumerate(s.layers):
        if layer.full_plane or layer.ports:
            port_conductances[l_idx] = []

    for (i, t, k), a in cells.items():
        c_l = cu_idx[k]
        sigma = s.barrel_s_m if i < nr_barrel else s.layers[c_l].foil_s_m
        # Azimuthal conductance
        arc_log = math.log(r[i + 1] / r[i])
        connect(a, cells[(i, (t + 1) % nt, k)], sigma * dz[k] * arc_log / dt)
        # Axial conductance
        if (i, t, k + 1) in cells:
            c_next = cu_idx[k + 1]
            s_next = s.barrel_s_m if i < nr_barrel else s.layers[c_next].foil_s_m
            area_z = 0.5 * (r[i + 1] ** 2 - r[i] ** 2) * dt
            rz = 0.5 * dz[k] / (sigma * area_z) + 0.5 * dz[k + 1] / (s_next * area_z)
            connect(a, cells[(i, t, k + 1)], 1.0 / rz)
        # Radial conductance
        if (i + 1, t, k) in cells:
            sj = s.barrel_s_m if i + 1 < nr_barrel else s.layers[c_l].foil_s_m
            rz = math.log(r[i + 1] / rc[i]) / sigma + math.log(rc[i + 1] / r[i + 1]) / sj
            if i == nr_barrel - 1 and c_l >= 0 and s.layers[c_l].contact_rho_ohm_m2 > 0:
                rz += s.layers[c_l].contact_rho_ohm_m2 / r[i + 1]
            connect(a, cells[(i + 1, t, k)], dt * dz[k] / rz)
        # Outer rim boundary conductances to port electrodes
        if i == nr_barrel + nr_pad - 1 and c_l in port_conductances:
            layer = s.layers[c_l]
            th_c = (t + 0.5) * dt
            in_port = layer.full_plane or any(
                math.cos(th_c - cen) >= math.cos(half) for cen, half in layer.ports
            )
            if in_port:
                g_ext = sigma * dt * dz[k] / math.log(rf / rc[i])
                put(a, a, g_ext)
                port_conductances[c_l].append((a, g_ext))

    m_mat = coo_matrix((cond, (row, col)), shape=(len(cells), len(cells))).tocsr()
    active = sorted(port_conductances.keys())
    k_ports = len(active)
    y_cv = np.zeros((k_ports, k_ports), dtype=float)
    for col_i, l_k in enumerate(active):
        rhs = np.zeros(len(cells), dtype=float)
        for cell_id, g_ext in port_conductances[l_k]:
            rhs[cell_id] += g_ext
        v_cell = spsolve(m_mat, rhs, permc_spec="MMD_AT_PLUS_A")
        for row_i, l_m in enumerate(active):
            i_in = sum(
                g_ext * ((1.0 if row_i == col_i else 0.0) - v_cell[cell_id])
                for cell_id, g_ext in port_conductances[l_m]
            )
            y_cv[row_i, col_i] = i_in

    i_vec = np.array([port_currents[l_idx] for l_idx in active], dtype=float)
    v_vec = np.zeros(k_ports, dtype=float)
    v_vec[:-1] = np.linalg.solve(y_cv[:-1, :-1], i_vec[:-1])
    power_w = float(np.dot(i_vec, v_vec))
    return power_w, v_vec, y_cv


def test_independent_4layer_split_current_control_volume():
    """4-layer split-current benchmark: Top in, L2 inner full plane + Bottom dual-branch out."""
    layers = (
        ViaLayerConfig("Top", 0.035, 5.8e7, has_pad=True, ports=((math.pi / 2, math.pi / 6),)),
        ViaLayerConfig("Inner1", 0.035, 5.8e7, has_pad=False),  # antipad isolation
        ViaLayerConfig("Inner2", 0.035, 5.8e7, has_pad=True, full_plane=True),
        ViaLayerConfig(
            "Bot",
            0.035,
            5.8e7,
            has_pad=True,
            ports=((0.0, math.pi / 8), (math.pi, math.pi / 8)),
        ),
    )
    sec = MultilayerViaSection(
        drill_mm=0.30,
        plating_mm=0.02,
        pad_mm=0.55,
        barrel_s_m=4.0e7,
        layers=layers,
        dielectric_gaps_mm=(0.20, 0.80, 0.20),
    )
    currents = {0: 1.0, 2: -0.4, 3: -0.6}
    errs = []
    for n in (1, 2, 4):
        res = solve_multilayer_via(sec, refinement=n, port_currents_a=currents)
        cv_power, cv_v, _ = _control_volume_multilayer(sec, n, currents)
        errs.append(abs(res["loss_w"] / cv_power - 1.0))
        assert res["y_symmetry_rel"] < 1e-8
        assert res["y_rowsum_rel"] < 1e-8
        assert res["kcl_rel"] < 1e-6
        assert res["interior_l1_rel"] < 1e-6
        assert res["energy_rel"] < 1e-6
        assert res["max_gap_flux_rel"] < 1e-6
        assert res["gap_mid_cuts_a"]["0"] == pytest.approx(1.0, rel=1e-6)
        assert res["gap_mid_cuts_a"]["1"] == pytest.approx(1.0, rel=1e-6)
        assert res["gap_mid_cuts_a"]["2"] == pytest.approx(0.6, rel=1e-6)
        if n == 4:
            v_err_norm = float(
                np.max(np.abs(np.asarray(res["port_voltages_v"]) - cv_v)) / np.max(np.abs(cv_v))
            )
            assert v_err_norm < 0.015
    assert errs[0] > errs[1] > errs[2]
    assert errs[-1] < 0.015

    # Verify voltage-prescribed & mixed BC consistency against Y_port
    finest = solve_multilayer_via(sec, refinement=2, port_currents_a=currents, fields=True)
    res_v = solve_multilayer_via(
        sec,
        refinement=2,
        port_voltages_v={0: finest["port_voltages_v"][0], 2: finest["port_voltages_v"][1], 3: 0.0},
    )
    np.testing.assert_allclose(res_v["port_currents_a"], [1.0, -0.4, -0.6], atol=1e-9)
    res_mix = solve_multilayer_via(
        sec,
        refinement=2,
        port_currents_a={0: 1.0, 2: -0.4},
        port_voltages_v={3: 0.0},
    )
    np.testing.assert_allclose(res_mix["port_voltages_v"], finest["port_voltages_v"], rtol=1e-9)


def test_blind_buried_and_nfp_vs_antipad():
    base_layers = [
        ViaLayerConfig("L1", 0.035, 5.8e7, ports=((0.0, math.pi / 4),)),
        ViaLayerConfig("L2", 0.035, 5.8e7, has_pad=False),
        ViaLayerConfig("L3", 0.035, 5.8e7, full_plane=True),
        ViaLayerConfig("L4", 0.035, 5.8e7, ports=((math.pi, math.pi / 4),)),
    ]
    # Blind via L1..L3
    sec_blind = MultilayerViaSection(
        0.25, 0.02, 0.50, 4.0e7, tuple(base_layers), (0.15, 0.50, 0.15), 0, 2
    )
    rb = solve_multilayer_via(sec_blind, refinement=2, current_a=1.0)
    assert rb["active_layer_indices"] == [0, 2]
    assert rb["kcl_rel"] < 1e-8 and rb["energy_rel"] < 1e-8

    # NFP vs antipad on L2 for through via L1..L4
    nfp_layers = tuple(
        ViaLayerConfig("L2", 0.035, 5.8e7, has_pad=True) if i == 1 else cfg
        for i, cfg in enumerate(base_layers)
    )
    sec_anti = MultilayerViaSection(0.25, 0.02, 0.50, 4.0e7, tuple(base_layers), (0.2, 0.5, 0.2))
    sec_nfp = MultilayerViaSection(0.25, 0.02, 0.50, 4.0e7, nfp_layers, (0.2, 0.5, 0.2))
    r_anti = solve_multilayer_via(
        sec_anti, refinement=2, port_currents_a={0: 1.0, 2: -0.5, 3: -0.5}
    )
    r_nfp = solve_multilayer_via(sec_nfp, refinement=2, port_currents_a={0: 1.0, 2: -0.5, 3: -0.5})
    assert r_nfp["region_w"]["pad:L2"] > 0.0
    assert r_anti["region_w"]["pad:L2"] == 0.0
    assert r_nfp["effective_resistance_ohm"] < r_anti["effective_resistance_ohm"]


def test_coupled_self_heating_monotonicity_and_bounds():
    layers = (
        ViaLayerConfig("Top", 0.035, 5.8e7, ports=((0.0, math.pi / 4),)),
        ViaLayerConfig("Mid", 0.035, 5.8e7, full_plane=True),
        ViaLayerConfig("Bot", 0.035, 5.8e7, ports=((math.pi, math.pi / 4),)),
    )
    sec = MultilayerViaSection(0.30, 0.02, 0.55, 4.0e7, layers, (0.30, 0.30))

    dts = []
    r_hots = []
    for cur in (1.0, 3.0, 6.0):
        res = solve_multilayer_via(
            sec,
            refinement=2,
            port_currents_a={0: cur, 1: -0.4 * cur, 2: -0.6 * cur},
            coupled_thermal=True,
            ambient_temp_c=25.0,
        )
        assert res["coupled_thermal"] is True
        assert res["thermal"]["converged"] is True
        assert res["thermal"]["thermal_balance_rel"] < 1e-8
        assert res["hot_resistance_ohm"] > res["cold_resistance_ohm"]
        assert res["provenance"]["conservation"]["passed"] is True
        dts.append(res["delta_t_via_k"])
        r_hots.append(res["hot_resistance_ohm"])

    assert 0.0 < dts[0] < dts[1] < dts[2]
    assert r_hots[0] < r_hots[1] < r_hots[2]

    # Full-plane outer ports cool better than trace-only ports at equal current
    plane_layers = (
        ViaLayerConfig("Top", 0.035, 5.8e7, full_plane=True),
        ViaLayerConfig("Bot", 0.035, 5.8e7, full_plane=True),
    )
    trace_layers = (
        ViaLayerConfig("Top", 0.035, 5.8e7, ports=((0.0, math.pi / 8),)),
        ViaLayerConfig("Bot", 0.035, 5.8e7, ports=((math.pi, math.pi / 8),)),
    )
    r_plane = solve_multilayer_via(
        MultilayerViaSection(0.30, 0.02, 0.55, 4.0e7, plane_layers, (1.0,)),
        refinement=2,
        current_a=4.0,
        coupled_thermal=True,
    )
    r_trace = solve_multilayer_via(
        MultilayerViaSection(0.30, 0.02, 0.55, 4.0e7, trace_layers, (1.0,)),
        refinement=2,
        current_a=4.0,
        coupled_thermal=True,
    )
    assert r_plane["delta_t_via_k"] < r_trace["delta_t_via_k"]

    # Excessive current triggers domain protection (> 250 C)
    with pytest.raises(ValueError, match="copper domain"):
        solve_multilayer_via(
            MultilayerViaSection(0.30, 0.02, 0.55, 4.0e7, trace_layers, (1.0,)),
            refinement=1,
            current_a=30.0,
            coupled_thermal=True,
        )


def test_board_via_study_multilayer_extraction_and_convergence():
    from eprjphys.core.ir import (
        BoardGeometry,
        CopperPolygon,
        StackupLayer,
        TraceSegment,
        Via,
    )

    stackup = [
        StackupLayer("Top", 0, "copper", 35e-6, material="copper"),
        StackupLayer("Prepreg1", 1, "dielectric", 200e-6, material="FR4"),
        StackupLayer("Inner1", 2, "copper", 35e-6, material="copper"),
        StackupLayer("Core", 3, "dielectric", 800e-6, material="FR4"),
        StackupLayer("Inner2", 4, "copper", 35e-6, material="copper"),
        StackupLayer("Prepreg2", 5, "dielectric", 200e-6, material="FR4"),
        StackupLayer("Bot", 6, "copper", 35e-6, material="copper"),
    ]
    via = Via(
        net="VCC",
        x_mm=10.0,
        y_mm=10.0,
        drill_mm=0.30,
        pad_mm=0.60,
        start_layer="Top",
        end_layer="Bot",
        plating_m=20e-6,
        hole_type="through",
        fill_sigma_s_per_m=1.0e6,
    )
    traces = [
        # Two overlapping/adjacent branches on Top
        TraceSegment("VCC", "Top", (10.0, 10.0), (14.0, 10.0), 0.30),
        TraceSegment("VCC", "Top", (10.0, 10.0), (12.0, 13.4641), 0.25),
        # One branch on Bot
        TraceSegment("VCC", "Bot", (10.0, 10.0), (6.0, 10.0), 0.30),
    ]
    # Solid copper plane on Inner2 covering the via
    polygons = [
        CopperPolygon(
            net="VCC",
            layer="Inner2",
            exterior_mm=((0.0, 0.0), (20.0, 0.0), (20.0, 20.0), (0.0, 20.0), (0.0, 0.0)),
        )
    ]
    board = BoardGeometry(
        name="multilayer_test",
        stackup=stackup,
        vias=[via],
        traces=traces,
        polygons=polygons,
    )

    res = board_via_study_multilayer(
        board,
        via_index=0,
        net="VCC",
        assumed_barrel_s_m=4.0e7,
        port_currents_a={0: 2.0, 2: -0.8, 3: -1.2},
        levels=(1, 2, 4),
        unconnected_inner_pads="antipad",
        coupled_thermal=True,
        fields=True,
    )
    assert verify_structured_dict(res).surface == "cli"
    assert res["active_layer_names"] == ["Top", "Inner2", "Bot"]
    assert res["inner_pad_isolation"] == {"Inner1": "antipad"}
    assert res["fill_sigma_s_per_m"] == pytest.approx(1.0e6)
    assert res["coupled_thermal"] is True
    assert res["provenance"]["conservation"]["passed"] is True
    assert res["convergence"]["status"] == "converged"
    assert 0.5 < res["convergence"]["observed_order"] < 2.5
    assert res["convergence"]["gci_rel"] < 0.03

    finest = res["levels"][-1]
    assert "fields" in finest
    assert finest["delta_t_via_k"] > 0.0
    assert finest["hot_resistance_ohm"] > finest["cold_resistance_ohm"]
    assert finest["kcl_rel"] < 1e-6
    assert finest["energy_rel"] < 1e-6
    assert finest["max_gap_flux_rel"] < 1e-6
