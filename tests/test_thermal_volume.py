"""Independent steady conduction witnesses for thermal_volume."""

import math
from dataclasses import replace

import numpy as np
import pytest
import shapely

from conftest import assert_seal_valid
from eprjphys.adapters import load_board
from eprjphys.core.ir import (
    BoardGeometry,
    BoardOutline,
    CopperPolygon,
    Pad,
    StackupLayer,
    Via,
)
from eprjphys.demo import demo_board_path
from eprjphys.solvers.thermal_25d import (
    HeatSourceSpec,
    ThermalLayerSpec,
    ThermalMaterialProps,
    solve_thermal_25d,
)
from eprjphys.solvers.thermal_volume import (
    Slab,
    SurfaceCooling,
    board_pad_study,
    board_roi_thermal_3d,
    solve_coupon,
)

LAYERS = (Slab(0.035, 385, 385), Slab(1.5, 0.8, 0.3), Slab(0.035, 385, 385))
BOUNDS = (0, 0, 6, 6)


def run(**kw):
    return solve_coupon(
        **(
            dict(
                bounds_mm=BOUNDS,
                layers=LAYERS,
                source_mm=shapely.box(*BOUNDS),
                power_w=0.1,
                cooling=SurfaceCooling(25, 0, 0, True),
                refinement=1,
                fields=True,
            )
            | kw
        )
    )


@pytest.mark.parametrize(
    "ht,hb,fixed", [(0, 0, True), (10, 500, False), (0, 100, False), (50, 0, False)]
)
def test_series_and_parallel(ht, hb, fixed):
    r = run(cooling=SurfaceCooling(25, ht, hb, fixed))
    # Top convection in parallel with the entire through-thickness series path.
    area = 0.006**2
    series = (0.000070 / 385 + 0.0015 / 0.3) / area
    down = 1 / series if fixed else 1 / (series + 1 / (area * hb)) if hb else 0
    dt = 0.1 / (ht * area + down)
    assert r["source_surface_c"] == pytest.approx(25 + dt, rel=1e-8)
    np.testing.assert_allclose(r["downward_cut_w"], dt * down, atol=1e-9)
    assert r["top_out_w"] == pytest.approx(dt * ht * area, abs=1e-9)
    assert r["bottom_out_w"] == pytest.approx(dt * down, abs=1e-9)
    f = r["fields"]
    np.testing.assert_allclose(f["bottom_c"], 25 + dt * (1 - down * series), atol=1e-6)
    if down:
        assert np.all(np.diff(r["z_mean_c"]) < 0)
        # Nonzero independent gradients even inside the two thin copper foils.
        for j in (0, -2):
            assert r["z_mean_c"][j] - r["z_mean_c"][j + 1] == pytest.approx(
                dt * down * 0.0000175 / (385 * area), rel=1e-5
            )


def fourier(limit):
    # Insulated sides, centred square of side L/3, fixed bottom. Only even
    # Neumann modes survive. Both injection and averaging integrate the cosine.
    m = np.arange(limit + 1)
    w = np.sinc(m / 3) ** 2 * np.where(m == 0, 1, 2)
    gamma = 2 * np.pi / 0.006 * np.hypot(m[:, None], m) * math.sqrt(2 / 1)
    gamma[0, 0] = 1
    z = np.tanh(gamma * 0.0015) / gamma
    z[0, 0] = 0.0015
    return float((w @ z @ w) / 0.006**2)


def test_spreading_convergence():
    target = fourier(500)
    assert target == pytest.approx(fourier(250), rel=1e-5)
    errors = []
    for n in (1, 2, 4):
        r = run(layers=(Slab(1.5, 2, 1),), source_mm=shapely.box(2, 2, 4, 4), refinement=n)
        errors.append(abs(r["source_to_ambient_k_w"] / target - 1))
        f = r["fields"]
        for axis in "xy":
            q = np.array(f["internal_w"][axis])
            assert q.min() < -1e-5 and q.max() > 1e-5
        assert np.ptp(f["top_c"]) > 2
        assert r["shape_zyx"] == [4 * n, 6 * n, 6 * n]
        assert max(r[k] for k in ("energy_rel", "cut_rel", "residual_l1_rel")) < 1e-8
    assert errors[0] > errors[1] > errors[2]
    assert errors[-1] < 0.03


@pytest.mark.parametrize(
    "kw",
    [
        dict(cooling=SurfaceCooling(25, 0, 0)),
        dict(cooling=SurfaceCooling(25, 1, 10, True)),
        dict(cooling=SurfaceCooling(25, -1, 1)),
        dict(power_w=True),
        dict(power_w=math.nan),
        dict(layers=(Slab(0.1, 0, 1),)),
        dict(source_mm=shapely.box(-1, 0, 2, 1)),
        dict(source_mm=shapely.Polygon()),
        dict(refinement=5),
        dict(layers=(Slab(1, 1, 1),) * 6, refinement=4),
    ],
)
def test_invalid(kw):
    with pytest.raises(ValueError):
        run(**kw)


@pytest.fixture(scope="module")
def board():
    return load_board(demo_board_path())


def study(board, **kw):
    return board_pad_study(
        board,
        **(
            dict(
                refdes="LED1",
                pin="1",
                side_mm=3,
                power_w=0.02,
                cooling=SurfaceCooling(25, 10, 500),
                assume_nominal_materials=True,
            )
            | kw
        ),
    )


@pytest.mark.watermark
def test_real_pad(board):
    r = study(board)
    assert_seal_valid(r, expected_surface="cli")
    assert r["missing_foil_material_indices"] == []
    assert r["source_area_mm2"] == pytest.approx(0.9, abs=1e-4)
    assert r["source_delta_trend"] == "shrinking"
    assert r["spatial_accuracy"] == "unverified"
    for row in r["levels"]:
        assert row["layer_cells_z"] == [
            2 * row["refinement"],
            4 * row["refinement"],
            2 * row["refinement"],
        ]
        assert row["top_out_w"] + row["bottom_out_w"] == pytest.approx(0.02, abs=1e-9)
        np.testing.assert_allclose(row["foil_area_mm2"], [2.959928, 9.0], atol=1e-4)
    assert r["levels"][-1]["source_surface_c"] == pytest.approx(46.5477, abs=0.002)


@pytest.mark.watermark
def test_field_export(board):
    result = study(board, levels=(1, 2), fields=True)
    assert_seal_valid(result, expected_surface="cli")
    a, b = result["levels"]
    assert "fields" not in a
    f = b["fields"]
    assert list(np.shape(f["temperature_c"])) == b["shape_zyx"]
    assert np.sum(f["source_w"]) == pytest.approx(0.02)
    assert f["z_edges_mm"][-1] == pytest.approx(1.67, abs=1e-4)
    assert np.ptp(f["copper_fraction"][0]) > 0.9


def test_board_guards(board):
    for kw in (
        dict(refdes="missing"),
        dict(assume_nominal_materials=False),
        dict(side_mm=0.1),
        dict(side_mm=6),
        dict(levels=(1, 1)),
    ):
        with pytest.raises(ValueError):
            study(board, **kw)
    top, core, bottom = board.stackup
    for layers in (
        [top, bottom],
        [replace(top, foil_record=("cu", None)), core, bottom],
        [replace(top, foil_record=("Al", top.thickness_m)), core, bottom],
        [top, replace(core, assumed=("thickness",)), bottom],
    ):
        with pytest.raises(ValueError):
            study(replace(board, stackup=layers))


@pytest.mark.parametrize(
    "ref,pin,side,direction", [("LED1", "1", 3, "monotone"), ("USB1", "1", 3, "monotone")]
)
def test_shrinking_deltas_are_not_an_accuracy_claim(board, ref, pin, side, direction):
    r = study(board, refdes=ref, pin=pin, side_mm=side)
    assert r["source_delta_trend"] == "shrinking"
    assert r["source_direction"] == direction
    assert r["spatial_accuracy"] == "unverified"


def test_drill_and_outline_refusal(board):
    pad = next(p for p in board.pads if (p.refdes, p.pin) == ("LED1", "1"))
    via = replace(board.vias[0], x_mm=pad.x_mm, y_mm=pad.y_mm)
    for b in (replace(board, vias=[via]), replace(board, outline=None)):
        with pytest.raises(ValueError):
            study(b)


def offset_modes(limit):
    """Continuum layered Neumann modes for an offset rectangle and both films.
    Integrate source AND observation against each cosine. Distinct from the mesh.
    """
    m = np.arange(limit + 1)
    u = m * math.pi

    def footprint(start, end):
        # start and end are fractions of the domain; cos is nonzero at insulated ends.
        return np.cos(u * ((start + end) / 2)) * np.sinc(m * (end - start) / 2)

    norms = np.where(m == 0, 1.0, 2.0)
    wx = norms * footprint(1 / 6, 1 / 2) ** 2
    wy = norms * footprint(1 / 6, 2 / 6) ** 2
    lam = np.hypot(u[:, None] / 0.006, u[None, :] / 0.008)
    lam[0, 0] = 1  # zero mode computed separately
    admittance = np.full_like(lam, 500.0)  # bottom Robin load W/(m2 K)
    for d, kxy, kz in [(0.0012, 2, 0.65), (0.0003, 0.9, 0.4)]:
        g = lam * math.sqrt(kxy / kz)
        characteristic = kz * g
        t = np.tanh(g * d)
        admittance = (
            characteristic * (admittance + characteristic * t) / (characteristic + admittance * t)
        )
    admittance[0, 0] = 1 / (1 / 500 + 0.0012 / 0.65 + 0.0003 / 0.4)
    return float(wy @ (1 / (12 + admittance)) @ wx / (0.008 * 0.006))


def offset_run(n):
    return solve_coupon(
        bounds_mm=(0, 0, 8, 6),
        layers=(Slab(0.3, 0.9, 0.4), Slab(1.2, 2, 0.65)),
        source_mm=shapely.box(8 / 6, 1, 4, 2),
        power_w=0.02,
        cooling=SurfaceCooling(25, 12, 500),
        refinement=n,
        fields=True,
    )


def face_balance(row):
    """Recompute each cell's heat balance from public face fields only."""
    f = row["fields"]
    balance = np.zeros(row["shape_zyx"])
    balance[0] += np.asarray(f["source_w"]) - f["top_out_w"]
    balance[-1] -= f["bottom_out_w"]
    for axis, name in enumerate("zyx"):
        low = [slice(None)] * 3
        high = low.copy()
        low[axis] = slice(None, -1)
        high[axis] = slice(1, None)
        flow = np.array(f["internal_w"][name])
        assert flow.shape == balance[tuple(low)].shape
        balance[tuple(low)] -= flow
        balance[tuple(high)] += flow
    return np.abs(balance).sum() / row["input_w"]


def test_exported_faces_agree_with_gradients_and_cell_balance():
    row = offset_run(2)
    f = row["fields"]
    t = np.asarray(f["temperature_c"])
    dz = np.diff(f["z_edges_mm"])[:, None, None] / 1000
    dx = np.diff(f["x_edges_mm"])[0] / 1000
    dy = np.diff(f["y_edges_mm"])[0] / 1000
    a = tuple(row["layer_cells_z"])
    kxy = np.repeat([0.9, 2], a)[:, None, None]
    kz = np.repeat([0.4, 0.65], a)[:, None, None]
    gz = dx * dy / ((dz[:-1] / kz[:-1] + dz[1:] / kz[1:]) / 2)
    for axis, name, conductance in [
        (0, "z", gz),
        (1, "y", dx * dz * kxy / dy),
        (2, "x", dy * dz * kxy / dx),
    ]:
        np.testing.assert_allclose(
            f["internal_w"][name], -np.diff(t, axis=axis) * conductance, atol=5e-14
        )
    assert face_balance(row) < 2e-9


def test_offset_two_layer_robin_reference():
    exact = offset_modes(960)
    assert exact == pytest.approx(offset_modes(480), rel=2e-5)
    errors = [abs(offset_run(n)["source_to_ambient_k_w"] / exact - 1) for n in (1, 2, 4)]
    assert max(errors[1] / errors[0], errors[2] / errors[1]) < 0.5
    # This more demanding witness converges to about 3.3%, not the 2.4% of the symmetric case.
    assert errors[-1] < 0.04


def test_distant_fill_or_void_is_not_local_pour_evidence(board):
    from eprjphys.core.ir import CopperPolygon, PourRegion

    pad = next(p for p in board.pads if (p.refdes, p.pin) == ("LED1", "1"))
    x, y = pad.x_mm, pad.y_mm

    def rings(poly):
        return tuple(poly.exterior.coords)

    loc = shapely.box(x - 0.5, y - 0.5, x + 0.5, y + 0.5)
    pour = PourRegion("review_unresolved", "witness_only", pad.layer, rings(loc))
    far = CopperPolygon(pour.net, pour.layer, rings(shapely.box(-3, -3, -2, -2)))
    outer = shapely.box(x - 3, y - 3, x + 3, y + 3)
    hole = shapely.box(x - 1, y - 1, x + 1, y + 1)
    hollow = CopperPolygon(pour.net, pour.layer, rings(outer), (rings(hole),))
    for copper in (far, hollow):
        b = replace(board, pours=[*board.pours, pour], polygons=[*board.polygons, copper])
        with pytest.raises(ValueError, match="Unresolved copper pour"):
            study(b, levels=(1,))


def test_local_mixing_sensitivity(board):
    a = study(board, levels=(1,), fields=True)
    result = study(board, levels=(1,), fields=True, compare_foil_mixing=True)
    b = result["levels"][0]
    assert len(result["local_pour_overlap_ids"]) >= 1
    assert b["source_surface_c"] == pytest.approx(a["levels"][0]["source_surface_c"])
    assert any(v > 0 for v in b["mixed_xy_cells_per_foil"])
    assert b["mixing_sensitivity"]["delta_source_k"] > 0.1
    assert b["mixing_sensitivity"]["energy_rel"] < 1e-8
    assert "mixing_sensitivity" not in a["levels"][0]
    assert face_balance(b) < 1e-7
    with pytest.raises(ValueError, match="must be boolean"):
        study(board, levels=(1,), compare_foil_mixing=1)


def test_unmixed_full_copper_has_no_mixing_difference(board):
    pad = next(p for p in board.pads if (p.refdes, p.pin) == ("LED1", "1"))
    x, y = pad.x_mm, pad.y_mm
    rect = tuple(shapely.box(x - 2, y - 2, x + 2, y + 2).exterior.coords)
    b = replace(
        board,
        pads=[pad],
        vias=[],
        traces=[],
        pours=[],
        polygons=[
            CopperPolygon("witness", s.name, rect) for s in (board.stackup[0], board.stackup[2])
        ],
    )
    row = study(b, levels=(1,), compare_foil_mixing=True)["levels"][0]
    assert row["mixed_xy_cells_per_foil"] == [0, 0]
    assert row["mixing_sensitivity"]["delta_source_k"] == pytest.approx(0, abs=1e-7)


def _solve_axisymmetric_rz_via_reference(
    *,
    r_outer_mm: float = 4.0,
    r_drill_mm: float = 0.10,
    t_plat_m: float = 25.0e-6,
    fill_k_w_per_mk: float = 0.0,
    t_cu_mm: float = 0.035,
    t_fr4_mm: float = 1.5,
    k_cu: float = 400.0,
    k_fr4_r: float = 0.8,
    k_fr4_z: float = 0.3,
    r_src_mm: float = 0.5,
    power_w: float = 0.5,
    ambient_c: float = 25.0,
) -> tuple[float, float]:
    """Independent 2D axisymmetric (r, z) finite-difference reference for a central thermal via."""
    from scipy.sparse import coo_matrix
    from scipy.sparse.linalg import spsolve

    r_out = r_outer_mm * 1e-3
    r_drill = r_drill_mm * 1e-3
    r_in = max(r_drill - t_plat_m, 1e-6)
    r_src = r_src_mm * 1e-3
    t_cu = t_cu_mm * 1e-3
    t_fr4 = t_fr4_mm * 1e-3

    r_segments = [
        np.linspace(r_in, r_drill, 10, endpoint=False),
        np.linspace(r_drill, r_src, 35, endpoint=False),
        np.linspace(r_src, r_out, 161),
    ]
    if fill_k_w_per_mk > 0.0 and r_in > 1e-6:
        r_segments.insert(0, np.linspace(1e-7, r_in, 8, endpoint=False))
    r_edges = np.concatenate(r_segments)

    z_edges = np.concatenate(
        [
            np.linspace(0.0, t_cu, 4, endpoint=False),
            np.linspace(t_cu, t_cu + t_fr4, 60, endpoint=False),
            np.linspace(t_cu + t_fr4, 2.0 * t_cu + t_fr4, 5),
        ]
    )
    nr = len(r_edges) - 1
    nz = len(z_edges) - 1
    dz = np.diff(z_edges)
    r_c = 0.5 * (r_edges[:-1] + r_edges[1:])
    area_z = math.pi * (r_edges[1:] ** 2 - r_edges[:-1] ** 2)

    kr = np.empty((nz, nr), dtype=np.float64)
    kz = np.empty((nz, nr), dtype=np.float64)
    for k in range(nz):
        zc = 0.5 * (z_edges[k] + z_edges[k + 1])
        is_cu = (zc < t_cu) or (zc > t_cu + t_fr4)
        for i in range(nr):
            if r_c[i] < r_in:
                kr[k, i] = fill_k_w_per_mk
                kz[k, i] = fill_k_w_per_mk
            elif r_c[i] < r_drill or is_cu:
                kr[k, i] = k_cu
                kz[k, i] = k_cu
            else:
                kr[k, i] = k_fr4_r
                kz[k, i] = k_fr4_z

    ids = np.arange(nz * nr).reshape(nz, nr)
    r_intf = r_edges[1:-1][None, :]
    gr = 1.0 / (
        np.log(r_intf / r_c[:-1][None, :]) / (2.0 * math.pi * kr[:, :-1] * dz[:, None])
        + np.log(r_c[1:][None, :] / r_intf) / (2.0 * math.pi * kr[:, 1:] * dz[:, None])
    )
    gz = 1.0 / (
        (0.5 * dz[:-1, None]) / (kz[:-1, :] * area_z[None, :])
        + (0.5 * dz[1:, None]) / (kz[1:, :] * area_z[None, :])
    )
    u = np.r_[ids[:, :-1].ravel(), ids[:-1, :].ravel()]
    v = np.r_[ids[:, 1:].ravel(), ids[1:, :].ravel()]
    g = np.r_[gr.ravel(), gz.ravel()]
    mat = coo_matrix(
        (np.r_[g, g, -g, -g], (np.r_[u, v, u, v], np.r_[u, v, v, u])), shape=(nz * nr, nz * nr)
    ).tocsr()
    diag = mat.diagonal().reshape(nz, nr).copy()
    rb = 0.5 * dz[-1] / (kz[-1] * area_z)
    diag[-1] += 1.0 / rb
    mat.setdiag(diag.ravel())

    src_area = np.where((r_c >= r_drill) & (r_c <= r_src), area_z, 0.0)
    q = power_w * src_area / src_area.sum()
    rhs = np.zeros((nz, nr), dtype=np.float64)
    rhs[0] = q
    t_rise = spsolve(mat, rhs.ravel()).reshape(nz, nr)
    k_mid = nz // 2
    via_cols = r_c < r_drill
    q_via = float(
        np.sum((t_rise[k_mid, via_cols] - t_rise[k_mid + 1, via_cols]) * gz[k_mid, via_cols])
    )
    src_temp_c = ambient_c + float(np.sum(t_rise[0] * src_area) / src_area.sum())
    return src_temp_c, q_via


def test_single_central_via_matches_axisymmetric_rz_reference():
    t_ref_empty, q_via_ref_empty = _solve_axisymmetric_rz_via_reference(fill_k_w_per_mk=0.0)
    t_ref_filled, q_via_ref_filled = _solve_axisymmetric_rz_via_reference(fill_k_w_per_mk=12.0)
    assert t_ref_filled < t_ref_empty
    assert q_via_ref_filled > q_via_ref_empty

    side_mm = 4.0 * math.sqrt(math.pi)  # Equal-area square to R = 4.0 mm disk
    h_half = 0.5 * side_mm
    ext = ((-h_half, -h_half), (h_half, -h_half), (h_half, h_half), (-h_half, h_half))
    stack = [
        StackupLayer(
            name="Top",
            index=0,
            kind="copper",
            thickness_m=35.0e-6,
            material="copper",
            thermal_k_xy_w_per_mk=400.0,
            thermal_k_z_w_per_mk=400.0,
        ),
        StackupLayer(
            name="Core",
            index=1,
            kind="dielectric",
            thickness_m=1.5e-3,
            material="FR4",
            thermal_k_xy_w_per_mk=0.8,
            thermal_k_z_w_per_mk=0.3,
        ),
        StackupLayer(
            name="Bot",
            index=2,
            kind="copper",
            thickness_m=35.0e-6,
            material="copper",
            thermal_k_xy_w_per_mk=400.0,
            thermal_k_z_w_per_mk=400.0,
        ),
    ]
    polys = [CopperPolygon("GND", "Top", ext), CopperPolygon("GND", "Bot", ext)]
    src_disk = shapely.Point(0.0, 0.0).buffer(0.5, quad_segs=24)

    for fill_k, t_ref, q_ref in (
        (0.0, t_ref_empty, q_via_ref_empty),
        (12.0, t_ref_filled, q_via_ref_filled),
    ):
        via = Via(
            net="GND",
            x_mm=0.0,
            y_mm=0.0,
            drill_mm=0.20,
            pad_mm=0.36,
            start_layer="Top",
            end_layer="Bot",
            plating_m=25.0e-6,
            fill_k_w_per_mk=fill_k,
        )
        b = BoardGeometry(
            name=f"via_bench_{fill_k}",
            stackup=stack,
            polygons=polys,
            vias=[via],
            outline=BoardOutline(exterior_mm=ext),
        )
        res = board_roi_thermal_3d(
            b,
            bounds_mm=(-h_half, -h_half, h_half, h_half),
            source_mm=src_disk,
            power_w=0.5,
            cooling=SurfaceCooling(25.0, 0.0, 0.0, bottom_isothermal=True),
            include_radiation=False,
            lateral_bc="adiabatic",
            levels=(1, 2, 3),
            nx_base=9,
        )
        for lvl in res["levels"]:
            rise_err = abs((lvl["source_surface_c"] - 25.0) / (t_ref - 25.0) - 1.0)
            assert rise_err < 0.03
            assert lvl["energy_rel"] < 1e-6
            assert lvl["cut_rel"] < 1e-6
            assert lvl["residual_l1_rel"] < 1e-6
        assert abs(res["via_heat_w"] / q_ref - 1.0) < 0.03


def test_robin_25d_submodel_consistency_vs_adiabatic_distortion():
    ext = ((-20.0, -20.0), (20.0, -20.0), (20.0, 20.0), (-20.0, 20.0))
    cu_names = ("L1", "L2", "L3", "L4")
    stack = [
        StackupLayer(
            "L1", 0, "copper", 35e-6, "copper",
            thermal_k_xy_w_per_mk=385.0, thermal_k_z_w_per_mk=385.0,
        ),
        StackupLayer(
            "D1", 1, "dielectric", 200e-6, "FR4",
            thermal_k_xy_w_per_mk=0.8, thermal_k_z_w_per_mk=0.3,
        ),
        StackupLayer(
            "L2", 2, "copper", 35e-6, "copper",
            thermal_k_xy_w_per_mk=385.0, thermal_k_z_w_per_mk=385.0,
        ),
        StackupLayer(
            "D2", 3, "dielectric", 1000e-6, "FR4",
            thermal_k_xy_w_per_mk=0.8, thermal_k_z_w_per_mk=0.3,
        ),
        StackupLayer(
            "L3", 4, "copper", 35e-6, "copper",
            thermal_k_xy_w_per_mk=385.0, thermal_k_z_w_per_mk=385.0,
        ),
        StackupLayer(
            "D3", 5, "dielectric", 200e-6, "FR4",
            thermal_k_xy_w_per_mk=0.8, thermal_k_z_w_per_mk=0.3,
        ),
        StackupLayer(
            "L4", 6, "copper", 35e-6, "copper",
            thermal_k_xy_w_per_mk=385.0, thermal_k_z_w_per_mk=385.0,
        ),
    ]
    polys = [CopperPolygon("GND", name, ext) for name in cu_names]
    pad = Pad(
        refdes="U1", pin="1", net="GND", layer="L1",
        x_mm=3.0, y_mm=-2.0, width_mm=4.0, height_mm=4.0,
    )
    board = BoardGeometry(
        name="submodel_4l",
        stackup=stack,
        polygons=polys,
        pads=[pad],
        outline=BoardOutline(exterior_mm=ext),
    )

    # Independent global 2.5D solution on the 40x40 mm board.
    dx_g = 0.5
    xc_g = np.linspace(-20.0 + 0.5 * dx_g, 20.0 - 0.5 * dx_g, 80)
    yc_g = xc_g.copy()
    z_map = [0.0175, 0.2525, 1.2875, 1.5225]
    layers_25d = [
        ThermalLayerSpec(
            name, 35e-6, 1.0, z_mm=zm,
            k_cu_w_per_mk=385.0, k_diel_xy_w_per_mk=0.8, k_diel_z_w_per_mk=0.3,
        )
        for name, zm in zip(cu_names, z_map, strict=True)
    ]
    mats = ThermalMaterialProps(
        k_cu_w_per_mk=385.0,
        k_fr4_xy_w_per_mk=0.8,
        k_fr4_z_w_per_mk=0.3,
        h_conv_top_w_per_m2k=12.0,
        h_conv_bottom_w_per_m2k=12.0,
        include_radiation=False,
    )
    res25 = solve_thermal_25d(
        layers_25d,
        xc_g,
        yc_g,
        dx_g,
        dx_g,
        heat_sources=[HeatSourceSpec("U1", "L1", (3.0, -2.0, 4.0, 4.0), 1.0)],
        ambient_temp_c=25.0,
        materials=mats,
    )
    src_mask = (np.abs(xc_g[None, :] - 3.0) <= 2.0) & (np.abs(yc_g[:, None] + 2.0) <= 2.0)
    t25_src_mean = float(res25.temperature_c[0][src_mask].mean())

    roi_bounds = (-3.0, -8.0, 9.0, 4.0)  # 12x12 mm submodel around off-center source
    res_robin = board_roi_thermal_3d(
        board,
        refdes="U1",
        bounds_mm=roi_bounds,
        power_w=1.0,
        cooling=SurfaceCooling(25.0, 12.0, 12.0),
        include_radiation=False,
        lateral_bc="robin_25d",
        global_result=res25,
        levels=(1, 2, 4),
        nx_base=8,
    )
    res_dirichlet = board_roi_thermal_3d(
        board,
        refdes="U1",
        bounds_mm=roi_bounds,
        power_w=1.0,
        cooling=SurfaceCooling(25.0, 12.0, 12.0),
        include_radiation=False,
        lateral_bc="dirichlet_25d",
        global_result=res25,
        levels=(1, 2),
        nx_base=10,
    )
    res_adiab = board_roi_thermal_3d(
        board,
        refdes="U1",
        bounds_mm=roi_bounds,
        power_w=1.0,
        cooling=SurfaceCooling(25.0, 12.0, 12.0),
        include_radiation=False,
        lateral_bc="adiabatic",
        levels=(1, 2),
        nx_base=10,
    )

    robin_err = abs((res_robin["source_surface_c"] - 25.0) / (t25_src_mean - 25.0) - 1.0)
    dirichlet_err = abs((res_dirichlet["source_surface_c"] - 25.0) / (t25_src_mean - 25.0) - 1.0)
    adiab_err = abs((res_adiab["source_surface_c"] - 25.0) / (t25_src_mean - 25.0) - 1.0)

    assert robin_err < 0.02
    assert dirichlet_err < 0.02
    assert adiab_err > 1.0  # Isolated adiabatic box severely overpredicts (>100% error)
    assert res_robin["levels"][-1]["lateral_out_w"] > 0.5
    assert res_robin["provenance"]["conservation"]["passed"] is True
    assert res_robin["convergence"]["source_surface_c"]["status"] in {
        "converged",
        "exact_or_saturated",
    }


def test_multilayer_12_layer_epad_via_array_radiation_and_convergence():
    cu_names = [f"L{i}" for i in range(1, 13)]
    stack = []
    idx = 0
    for i, name in enumerate(cu_names):
        stack.append(
            StackupLayer(
                name=name,
                index=idx,
                kind="copper",
                thickness_m=35e-6,
                material="copper",
                thermal_k_xy_w_per_mk=400.0,
                thermal_k_z_w_per_mk=400.0,
            )
        )
        idx += 1
        if i < 11:
            stack.append(
                StackupLayer(
                    name=f"D{i + 1}",
                    index=idx,
                    kind="dielectric",
                    thickness_m=120e-6,
                    material="FR4",
                    thermal_k_xy_w_per_mk=0.8,
                    thermal_k_z_w_per_mk=0.3,
                )
            )
            idx += 1
    ext = ((0.0, 0.0), (24.0, 0.0), (24.0, 24.0), (0.0, 24.0))
    polys = [CopperPolygon("GND", name, ext) for name in cu_names]
    pads = [
        Pad(
            refdes="U1", pin="EP", net="GND", layer="L1",
            x_mm=12.0, y_mm=12.0, width_mm=3.0, height_mm=3.0,
        ),
        Pad(
            refdes="U1", pin="1", net="VCC", layer="L1",
            x_mm=9.8, y_mm=12.0, width_mm=0.6, height_mm=1.0,
        ),
        Pad(
            refdes="U1", pin="2", net="OUT", layer="L1",
            x_mm=14.2, y_mm=12.0, width_mm=0.6, height_mm=1.0,
        ),
    ]
    vias = [
        Via(
            net="GND",
            x_mm=12.0 + dx,
            y_mm=12.0 + dy,
            drill_mm=0.3,
            pad_mm=0.5,
            start_layer="L1",
            end_layer="L12",
            plating_m=20e-6,
            fill_k_w_per_mk=12.0,
        )
        for dx in (-0.8, 0.0, 0.8)
        for dy in (-0.8, 0.0, 0.8)
    ]
    b12 = BoardGeometry(
        name="ml12",
        stackup=stack,
        polygons=polys,
        pads=pads,
        vias=vias,
        outline=BoardOutline(exterior_mm=ext),
    )
    res_rad = board_roi_thermal_3d(
        b12,
        refdes="U1",
        side_mm=8.0,
        pad_powers_w={"EP": 1.2, "1": 0.15, "2": 0.15},
        levels=(1, 2, 3),
        nx_base=12,
        max_cells=150_000,
        lateral_bc="robin_25d",
        include_radiation=True,
        emissivity=0.85,
        fields=True,
    )
    res_norad = board_roi_thermal_3d(
        b12,
        refdes="U1",
        side_mm=8.0,
        pad_powers_w={"EP": 1.2, "1": 0.15, "2": 0.15},
        levels=(1, 2),
        nx_base=12,
        max_cells=150_000,
        lateral_bc="robin_25d",
        include_radiation=False,
    )
    assert res_rad["slab_count"] == 23
    assert len(res_rad["copper_layers"]) == 12
    assert res_rad["vias_in_roi"] == 9
    assert res_rad["via_heat_w"] > 0.1
    assert set(res_rad["pad_temperatures_c"]) == {"EP", "1", "2"}
    assert res_rad["peak_temp_c"] < res_norad["peak_temp_c"]
    finest = res_rad["levels"][-1]
    assert finest["cells"] <= 150_000
    assert all(1 <= nz_s <= 3 for nz_s in finest["layer_cells_z"])
    assert finest["top_rad_w"] > 0.0 and finest["bottom_rad_w"] > 0.0
    assert finest["energy_rel"] < 1e-6
    assert finest["cut_rel"] < 1e-6
    assert finest["residual_l1_rel"] < 1e-6
    assert "fields" in finest
    assert res_rad["convergence"]["source_surface_c"]["levels"] == 3
    assert res_rad["provenance"]["model_basis"] == "numerical"
    assert res_rad["provenance"]["conservation"]["passed"] is True


def test_demo_board_roi_allows_vias_and_conserves_energy(board):
    res = board_roi_thermal_3d(
        board,
        refdes="U1",
        side_mm=14.0,
        power_w=0.4,
        assume_nominal_materials=True,
        lateral_bc="robin_25d",
        levels=(1, 2),
        nx_base=10,
    )
    assert res["vias_in_roi"] > 10
    assert res["via_heat_w"] > 0.05
    assert res["provenance"]["material_basis"] == "nominal_assumed"
    assert res["provenance"]["conservation"]["passed"] is True
    assert res["levels"][-1]["energy_rel"] < 1e-6
    assert res["levels"][-1]["residual_l1_rel"] < 1e-6


def test_roi_3d_guards_and_r3_material_refusal(board):
    with pytest.raises(ValueError, match="assume_nominal_materials"):
        board_roi_thermal_3d(board, refdes="U1", side_mm=14.0, power_w=0.2)
    with pytest.raises(ValueError, match="lateral_bc"):
        board_roi_thermal_3d(
            board,
            refdes="U1",
            side_mm=14.0,
            power_w=0.2,
            assume_nominal_materials=True,
            lateral_bc="invalid",  # type: ignore[arg-type]
        )
    with pytest.raises(ValueError, match="no steady heat sink"):
        board_roi_thermal_3d(
            board,
            refdes="U1",
            side_mm=14.0,
            power_w=0.2,
            assume_nominal_materials=True,
            cooling=SurfaceCooling(25.0, 0.0, 0.0, bottom_isothermal=False),
            include_radiation=False,
            lateral_bc="adiabatic",
        )
    with pytest.raises(ValueError, match="fit inside"):
        board_roi_thermal_3d(
            board,
            refdes="U1",
            bounds_mm=(-100.0, -100.0, -90.0, -90.0),
            power_w=0.2,
            assume_nominal_materials=True,
        )
