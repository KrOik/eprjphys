"""Physical checks for prescribed component heat, the laminate and exposed faces."""

import numpy as np
import pytest

from eprjphys.core.intent import DevicePowerIntent, PowerIntent
from eprjphys.core.ir import BoardGeometry, BoardOutline, Component, Pad, StackupLayer, Via
from eprjphys.server.thermal_study import _trial_heat_sources, thermal_trial
from eprjphys.solvers.mesh_25d import BoardDiscretization
from eprjphys.solvers.thermal_25d import (
    CachedThermalModel,
    HeatSourceSpec,
    ThermalLayerSpec,
    ThermalMaterialProps,
    compute_board_outline_and_edge,
    extract_board_thermal_vias,
    extract_device_heat_sources_from_board,
)


def _board():
    return BoardGeometry(
        name="bottom heater",
        stackup=[
            StackupLayer("Top", 0, "copper", 35e-6),
            StackupLayer("core", 1, "dielectric", 1e-3),
            StackupLayer("Bot", 2, "copper", 35e-6),
        ],
        outline=BoardOutline(((0.25, 0), (8, 0), (8, 6), (0.25, 6))),
        components=[Component("U1", "ic", "Bottom Layer", 1, 3, footprint_name="LQFP-48")],
    )


def test_uniform_block_on_bottom_no_pads_clips_only_once():
    board = _board()
    dev = DevicePowerIntent("U1", 0.06, footprint_size_mm=(3, 2))
    sources, kinds, areas = _trial_heat_sources(board, [dev], {"U1": {}}, {"U1": {}})
    assert kinds == {"U1": "component_area"}
    assert areas["U1"] == pytest.approx(4.5)
    assert sources[0].layer == "Bot"
    assert sources[0].theta_jb_c_per_w is sources[0].theta_jc_c_per_w is None
    x, y = np.arange(8) + 0.5, np.arange(6) + 0.5
    frac, edge = compute_board_outline_and_edge(board, x, y, 1, 1)
    model = CachedThermalModel.from_specs(
        [ThermalLayerSpec("Top", 35e-6, 0), ThermalLayerSpec("Bot", 35e-6, 0)],
        x,
        y,
        1,
        1,
        heat_sources=sources,
        board_area_fraction=frac,
        edge_perimeter_m=edge,
    )
    # First column is already clipped by x = 0.25 mm. Masking twice would
    # change its 0.75 share to 0.5625 and violate uniform flux density.
    expected = np.zeros((2, 6, 8))
    expected[1, 2:4, :3] = np.array([0.75, 1, 0.5]) * 0.06 / 4.5
    np.testing.assert_allclose(model.device_power_map_w, expected, atol=1e-12)
    result = model.solve_with_joule()
    assert result.device_results[0].junction_temp_c is None
    assert result.temperature_c[1].max() > result.temperature_c[0].max() > 25
    assert result.ambient_heat_w == pytest.approx(0.06, abs=1e-10)
    assert result.edge_heat_w > 0
    with pytest.raises(ValueError, match="焊盘接触"):
        _trial_heat_sources(board, [dev], {"U1": {"pad_heat_only": True}}, {"U1": {}})


@pytest.mark.parametrize("also_via", [True, False])
def test_footprint_via_is_not_a_solder_filled_lead(also_via):
    board = _board()
    slot = ((4, 1.8), (6, 1.8), (6, 2.2), (4, 2.2))
    board.pads = [
        Pad("U1", "via", "G", "Multi", 2, 2, 0.6, 0.6, 0.3, is_footprint_via=True),
        Pad("J1", "1", "P", "Multi", 5, 2, 2.5, 1.0, 0.4, drill_outline_mm=slot),
        Pad("M1", "", "", "Multi", 2, 5, 0, 0, 1, plated=False, is_footprint_via=True),
    ]
    if also_via:
        board.vias = [
            Via("G", 2, 2, 0.3, 0.6, "Top", "Bot", is_tht_pad=True),
            Via("P", 5, 2, 0.4, 2.5, "Top", "Bot", is_tht_pad=True),
        ]
    via, terminal = extract_board_thermal_vias(board)
    assert via.fill_k_w_per_mk == 0
    assert via.plating_m > 0
    assert terminal.fill_k_w_per_mk == 55
    assert terminal.drill_outline_mm == slot


@pytest.mark.parametrize("pitch", [1, 0.5, 0.25])
def test_unplated_hole_and_rim_conserve_material_and_outline(pitch):
    board = _board()
    hole = ((3, 2), (4, 2), (4, 3), (3, 3))
    board.pads.append(
        Pad(
            "M1",
            "",
            "",
            "Multi",
            3.5,
            2.5,
            0,
            0,
            drill_mm=1,
            plated=False,
            drill_outline_mm=hole,
            is_footprint_via=True,
        )
    )
    x = np.arange(pitch / 2, 8, pitch)
    y = np.arange(pitch / 2, 6, pitch)
    for already_in_outline in (False, True):
        if already_in_outline:
            board.outline = BoardOutline(board.outline.exterior_mm, (hole,))
        frac, rim = compute_board_outline_and_edge(board, x, y, pitch, pitch)
        assert frac.sum() * pitch**2 == pytest.approx(7.75 * 6 - 1)
        assert rim.sum() * 1000 == pytest.approx(2 * (7.75 + 6) + 4)
        assert not rim[frac == 0].any()
        assert rim[(y >= 1) & (y < 4), :][:, (x >= 2) & (x < 5)].sum() == pytest.approx(0.004)


@pytest.mark.parametrize("emissivity", [0, 0.85])
def test_isothermal_plate_matches_exact_radiation_and_convection(emissivity):
    """Uniform equal power on both faces gives a known analytic equilibrium."""
    ambient, rise, h = 35, 20, 8
    area = 20e-6
    conv = h * area * rise
    rad = emissivity * 5.670374419e-8 * area * ((328.15**4) - (308.15**4))
    layers = [ThermalLayerSpec(name, 35e-6, 1.0) for name in ("T", "B")]
    sources = [
        HeatSourceSpec(layer.name, layer.name, (2.5, 2, 5, 4), conv + rad) for layer in layers
    ]
    model = CachedThermalModel.from_specs(
        layers,
        np.arange(5) + 0.5,
        np.arange(4) + 0.5,
        1,
        1,
        heat_sources=sources,
        ambient_temp_c=ambient,
        materials=ThermalMaterialProps(
            h_conv_top_w_per_m2k=h,
            h_conv_bottom_w_per_m2k=h,
            emissivity=emissivity,
            include_radiation=bool(emissivity),
        ),
    )
    result = model.solve_with_joule(rad_tol_c=1e-8, rad_max_iter=30)
    assert result.boundary_converged
    np.testing.assert_allclose(result.temperature_c, ambient + rise, atol=1e-6)
    assert result.face_convection_heat_w == pytest.approx(2 * conv)
    assert result.face_radiation_heat_w == pytest.approx(2 * rad)
    assert result.heat_balance_error_w < 1e-10


def test_template_does_not_enable_junction_or_heatsink():
    board = _board()
    dev = dict(
        refdes="U1",
        dissipation_w=0.05,
        package_family="LQFP-48",
        footprint_size_mm=[2, 2],
        theta_jb_c_per_w=26,
        theta_jc_c_per_w=15,
        thermal_model_source="theta_jb, theta_jc_top: package template LQFP-48",
        use_package_model=True,
        power_source="assumed_scenario",
        power_basis="fixture",
    )
    grid = BoardDiscretization(board, 0.5)

    def run(d):
        return thermal_trial(board, dict(devices=[d], ambient_temp_c=35), lambda _: grid)

    result = run(dev)
    row = result["devices"][0]
    assert row["temperature_kind"] == "board_only" and row["heat_source_kind"] == "component_area"
    assert row["junction_temp_c"] is row["margin_c"] is row["junction_rise_c"] is None
    assert row["user_manual_fields"] == []
    assert row["power_source"] == "assumed_scenario" and row["power_basis"] == "fixture"
    assert row["board_rise_c"] == pytest.approx(row["board_temp_c"] - 35)
    assert result["peak_rise_c"] == pytest.approx(result["peak_temp_c"] - 35)
    assert result["heat_balance_ok"]
    assert any("缺少可靠" in r for r in row["review_reasons"])
    with pytest.raises(ValueError, match="θJB"):
        run(dict(dev, heatsink_rth_c_per_w=20))
    manual = run(dict(dev, thermal_model_source="measured"))["devices"][0]
    assert manual["temperature_kind"] == "junction_2r"
    assert manual["junction_temp_c"] > manual["board_temp_c"]


def test_unselected_estimates_do_not_become_heat_sources():
    board = _board()
    intent = PowerIntent(
        devices=[
            DevicePowerIntent(
                "U1", 0.5, power_source="assumed_scenario", estimated_dissipation_w=0.5
            )
        ]
    )
    assert extract_device_heat_sources_from_board(board, intent=intent) == []
    sources = extract_device_heat_sources_from_board(
        board, intent=intent, device_powers={"U1": 0.1}
    )
    assert sources[0].power_w == pytest.approx(0.1)


def test_placement_rotates_block_without_spreading_over_empty_corners():
    board = _board()
    board.components = [Component("U1", "ic", "Bot", 4, 3, angle_deg=45)]
    # Two small lands on a diagonal, plus a distant footprint via.
    board.pads = [
        Pad("U1", "1", "P", "Bot", 3, 2, 1, 1),
        Pad("U1", "2", "G", "Bot", 5, 4, 1, 1),
        Pad("U1", "v", "G", "Bot", 7, 5, 0.6, 0.6, is_footprint_via=True),
    ]
    sources, _, areas = _trial_heat_sources(
        board, [DevicePowerIntent("U1", 0.1)], {"U1": {}}, {"U1": {}}
    )
    assert sources[0].layer == "Bot"
    assert areas["U1"] == pytest.approx(6.0)  # 3√2 by √2


def test_catalog_2r_requires_two_verified_legs_and_a_request():
    dev = DevicePowerIntent("U1", 0.1, footprint_size_mm=(2, 2))
    meta = dict(
        theta_jb=22,
        theta_jc=8,
        theta_jb_source="datasheet_catalog",
        theta_jc_source="datasheet_catalog",
        role="ic",
    )
    board = _board()

    def selected(enabled):
        sources, _, _ = _trial_heat_sources(
            board, [dev], {"U1": dict(use_package_model=enabled)}, {"U1": meta}
        )
        return sources[0]

    assert selected(False).theta_jb_c_per_w is None
    verified = selected(True)
    assert (verified.theta_jb_c_per_w, verified.theta_jc_c_per_w) == (22, 8)
    meta["theta_jc_source"] = "package_template"
    assert selected(True).theta_jb_c_per_w is None


def test_memory_preflight_includes_grid_and_actionable_remedy(monkeypatch):
    from types import SimpleNamespace

    from eprjphys.server import thermal_study

    monkeypatch.setattr(
        thermal_study.psutil, "virtual_memory", lambda: SimpleNamespace(available=512 * 1024**2)
    )
    with pytest.raises(ValueError, match=r"502392.*节点.*MiB.*512 MiB.*步长"):
        thermal_study._check_thermal_workspace(502392, 0.5, True)
    thermal_study._check_thermal_workspace(127000, 1, True)


def test_fast_foil_subdivision_preserves_the_exact_face_graph():
    import shapely

    from eprjphys.solvers.mesh_25d import _foil_graph, _polygon_cell_areas

    # The same physical traces and drilled plane occupy the lower 32 rows.
    # Empty padding switches the larger grid to the accelerated clipper.
    plane = shapely.box(1.1, 3.1, 68.2, 30.8)
    cut = shapely.box(2.1, 8.2, 67.2, 8.63)
    traces = [shapely.box(2.2, 8.29, 67.1, 8.48), shapely.box(1.9, 1.8, 66.1, 1.93)]
    drills = shapely.buffer(shapely.points([(i + 0.5, 22) for i in range(3, 65, 3)]), 0.44)
    copper = shapely.union_all(
        [
            plane.difference(cut).difference(shapely.union_all(drills)),
            *traces,
        ]
    )

    def graph(rows):
        x = np.arange(70) + 0.5
        y = np.arange(rows) + 0.5
        area = _polygon_cell_areas(copper, x, y, 1, 1)
        foil = _foil_graph(copper, area, x, y, 1, 1)
        u = np.where(foil.u < area.size, foil.u, 5000 + foil.u - area.size)
        v = np.where(foil.v < area.size, foil.v, 5000 + foil.v - area.size)
        return foil, dict(zip(zip(u, v, strict=True), foil.width_over_pitch, strict=True))

    exact, exact_edges = graph(35)
    fast, fast_edges = graph(70)
    assert len(exact.secondary_cells) > 50
    np.testing.assert_array_equal(fast.secondary_cells, exact.secondary_cells)
    np.testing.assert_allclose(fast.substrate_factor, exact.substrate_factor, atol=1e-10)
    assert fast_edges == pytest.approx(exact_edges, abs=1e-10)
