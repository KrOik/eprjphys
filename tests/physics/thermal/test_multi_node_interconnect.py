"""Analytical benchmarks and unit tests for the compact multi-node interconnect network."""

from __future__ import annotations

import json
import math
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest
import shapely

from eprjphys.core.intent import DevicePowerIntent, PowerIntent
from eprjphys.core.ir import (
    BoardGeometry,
    Component,
    CopperPolygon,
    Pad,
    StackupLayer,
    ThermalEdgeClamp,
    Via,
)
from eprjphys.core.thermal_packages import resolve_component_thermal_spec
from eprjphys.solvers.thermal_25d import (
    LEADFRAME_K_ALLOY42_W_PER_MK,
    LEADFRAME_K_COPPER_W_PER_MK,
    SOLDER_K_SAC305_W_PER_MK,
    CachedThermalModel,
    HeatSourceSpec,
    InterconnectConfig,
    ThermalLayerSpec,
    ThermalMaterialProps,
    compute_bga_ball_resistance_c_per_w,
    compute_lead_resistance_c_per_w,
    compute_solder_resistance_c_per_w,
    detect_epad_pad,
    extract_device_heat_sources_from_board,
    extract_typed_pad_contacts,
    solve_thermal_25d,
)
from eprjphys.solvers.thermal_escape import (
    compute_epad_via_wick_fraction,
)
from eprjphys.solvers.thermal_escape import (
    evaluate as evaluate_thermal_escape,
)

pytestmark = pytest.mark.unit


def _make_qfn_pads(cx: float = 10.0, cy: float = 10.0, n_per_side: int = 4) -> list[Pad]:
    """Create a symmetric QFN-16 pad array with a 3x3 mm center EPAD and 16 peripheral leads."""
    pads = [Pad("U1", "17", "GND", "Top", cx, cy, 3.0, 3.0)]
    pin = 1
    offsets = np.linspace(-1.5, 1.5, n_per_side)
    for off in offsets:
        pads.append(Pad("U1", str(pin), f"S{pin}", "Top", cx + float(off), cy - 2.4, 0.35, 0.8))
        pin += 1
        pads.append(Pad("U1", str(pin), f"S{pin}", "Top", cx + float(off), cy + 2.4, 0.35, 0.8))
        pin += 1
        pads.append(Pad("U1", str(pin), f"S{pin}", "Top", cx - 2.4, cy + float(off), 0.8, 0.35))
        pin += 1
        pads.append(Pad("U1", str(pin), f"S{pin}", "Top", cx + 2.4, cy + float(off), 0.8, 0.35))
        pin += 1
    return pads


def _make_bga_pads(
    cx: float = 10.0, cy: float = 10.0, grid_n: int = 6, pitch_mm: float = 0.8, pad_d_mm: float = 0.36
) -> list[Pad]:
    """Create an NxN BGA pad array centered at (cx, cy)."""
    pads: list[Pad] = []
    coords = (np.arange(grid_n) - 0.5 * (grid_n - 1)) * pitch_mm
    idx = 1
    for r, dy in enumerate(coords):
        for c, dx in enumerate(coords):
            pads.append(
                Pad(
                    "U1",
                    f"R{r}C{c}",
                    "GND" if (1 <= r <= grid_n - 2 and 1 <= c <= grid_n - 2) else f"IO{idx}",
                    "Top",
                    cx + float(dx),
                    cy + float(dy),
                    pad_d_mm,
                    pad_d_mm,
                )
            )
            idx += 1
    return pads


def _make_soic_pads(cx: float = 10.0, cy: float = 10.0, n_per_side: int = 4) -> list[Pad]:
    """Create an SOIC-8 gull-wing pad array."""
    pads: list[Pad] = []
    ys = np.linspace(cy - 1.905, cy + 1.905, n_per_side)
    pin = 1
    for y in ys:
        pads.append(Pad("U1", str(pin), "GND" if pin in (1, 2) else f"S{pin}", "Top", cx - 2.6, float(y), 1.4, 0.6))
        pin += 1
    for y in ys:
        pads.append(Pad("U1", str(pin), f"S{pin}", "Top", cx + 2.6, float(y), 1.4, 0.6))
        pin += 1
    return pads


def _clamped_isothermal_model(
    sources: list[HeatSourceSpec],
    *,
    ambient_temp_c: float = 25.0,
    size_mm: float = 20.0,
    dx_mm: float = 0.5,
) -> CachedThermalModel:
    """Create a 1-layer board clamped uniformly to ambient_temp_c for exact analytical benchmarks."""
    x = np.arange(0.5 * dx_mm, size_mm, dx_mm)
    y = np.arange(0.5 * dx_mm, size_mm, dx_mm)
    layers = [
        ThermalLayerSpec(
            name="Top",
            z_mm=0.0,
            copper_thickness_m=35.0e-6,
            copper_fill=np.ones((len(y), len(x)), dtype=np.float64),
        )
    ]
    clamp = ThermalEdgeClamp(
        start_mm=(0.0, 0.5 * size_mm),
        end_mm=(size_mm, 0.5 * size_mm),
        strip_width_mm=size_mm,
        temperature_c=ambient_temp_c,
    )
    mats = ThermalMaterialProps(
        include_radiation=False,
        edge_clamps=(clamp,),
    )
    return CachedThermalModel.from_specs(
        layers=layers,
        x_coords_mm=x,
        y_coords_mm=y,
        dx_mm=dx_mm,
        dy_mm=dx_mm,
        heat_sources=sources,
        ambient_temp_c=ambient_temp_c,
        materials=mats,
    )


def test_from_specs_preserves_separate_epad_and_leads_and_honors_legacy_flag() -> None:
    """from_specs keeps epad_region separate from peripheral leads unless jesd51_footprint_coupling=True."""
    pads = _make_qfn_pads()
    epad = detect_epad_pad(pads)
    assert epad is not None
    pg = extract_typed_pad_contacts(pads, epad, footprint="QFN-16-EP")
    assert pg.package_kind == "epad_leads"
    assert pg.epad_wkb_hex is not None
    assert pg.lead_wkb_hex is not None
    assert pg.lead_count == 16

    full_contact = shapely.union_all(
        [shapely.from_wkb(pg.epad_wkb_hex), shapely.from_wkb(pg.lead_wkb_hex)]
    ).wkb_hex

    # Multi-node mode (default jesd51_footprint_coupling=False): separates EPAD from leads.
    src_mn = HeatSourceSpec(
        name="U1",
        layer="Top",
        region=(10.0, 10.0, 5.0, 5.0),
        power_w=2.0,
        theta_jb_c_per_w=12.0,
        theta_jc_c_per_w=20.0,
        epad_region=(10.0, 10.0, 3.0, 3.0),
        contact_wkb_hex=full_contact,
        jesd51_footprint_coupling=False,
    )
    model_mn = _clamped_isothermal_model([src_mn])
    j_mn = model_mn.junction_specs[0]
    assert j_mn.network_topology == "epad_leads"
    assert len(j_mn.board_branches) == 2
    assert {b.branch_kind for b in j_mn.board_branches} == {"epad", "leads"}
    # Bound internal nodes per component <= 4.
    assert 1 + len(j_mn.internal_node_indices) <= 4
    # EPAD cells and lead cells are disjoint on the grid.
    ep_cells = set(j_mn.board_branches[0].cell_ids.tolist())
    ld_cells = set(j_mn.board_branches[1].cell_ids.tolist())
    assert ep_cells.isdisjoint(ld_cells)

    # Legacy 2R mode (jesd51_footprint_coupling=True): single junction node over full footprint.
    src_2r = HeatSourceSpec(
        name="U1",
        layer="Top",
        region=(10.0, 10.0, 5.0, 5.0),
        power_w=2.0,
        theta_jb_c_per_w=12.0,
        theta_jc_c_per_w=20.0,
        epad_region=(10.0, 10.0, 3.0, 3.0),
        contact_wkb_hex=full_contact,
        jesd51_footprint_coupling=True,
    )
    model_2r = _clamped_isothermal_model([src_2r])
    j_2r = model_2r.junction_specs[0]
    assert j_2r.network_topology == "legacy_2r"
    assert len(j_2r.board_branches) == 0
    assert len(j_2r.internal_node_indices) == 0
    assert j_2r.g_jb == pytest.approx(1.0 / 12.0)


@pytest.mark.parametrize("r_j_leads_int", [0.0, 15.0])
def test_analytical_parallel_epad_and_leads_divider_benchmark(r_j_leads_int: float) -> None:
    """Parallel EPAD + N leads + top heatsink divider matches exact closed-form solution within 0.5%."""
    pads = _make_qfn_pads()
    epad = detect_epad_pad(pads)
    pg = extract_typed_pad_contacts(pads, epad, footprint="QFN-16-EP")
    assert pg.lead_count == 16

    p_in = 3.0
    t_amb = 25.0
    r_epad = 4.0  # C/W total EPAD branch (R_j_epad + R_solder)
    r_lead_pin = 320.0  # C/W per lead -> 16 leads in parallel = 20.0 C/W
    r_leads_tot = r_j_leads_int + r_lead_pin / pg.lead_count
    theta_jc_top = 10.0
    r_hs = 15.0
    r_top_tot = theta_jc_top + r_hs  # 25.0 C/W

    g_tot = (1.0 / r_epad) + (1.0 / r_leads_tot) + (1.0 / r_top_tot)
    t_j_exact = t_amb + p_in / g_tot
    q_epad_exact = (t_j_exact - t_amb) / r_epad
    q_leads_exact = (t_j_exact - t_amb) / r_leads_tot
    q_top_exact = (t_j_exact - t_amb) / r_top_tot
    t_case_exact = t_j_exact - q_top_exact * theta_jc_top

    src = HeatSourceSpec(
        name="U1",
        layer="Top",
        region=(10.0, 10.0, 5.0, 5.0),
        power_w=p_in,
        theta_jb_c_per_w=12.0,
        theta_jc_c_per_w=theta_jc_top,
        heatsink_rth_c_per_w=r_hs,
        pad_groups=pg,
        interconnect=InterconnectConfig(
            r_epad_branch_c_per_w=r_epad,
            r_lead_per_pin_c_per_w=r_lead_pin,
            r_j_to_leads_internal_c_per_w=r_j_leads_int,
        ),
    )
    model = _clamped_isothermal_model([src], ambient_temp_c=t_amb)
    assert 1 + len(model.junction_specs[0].internal_node_indices) <= 4
    res = model.solve_with_joule()
    dev = res.device_results[0]

    assert dev.network_topology == "epad_leads"
    assert dev.junction_temp_c == pytest.approx(t_j_exact, rel=5e-3)
    assert dev.case_top_temp_c == pytest.approx(t_case_exact, rel=5e-3)
    assert dev.heat_to_epad_w == pytest.approx(q_epad_exact, rel=5e-3)
    assert dev.heat_to_leads_w == pytest.approx(q_leads_exact, rel=5e-3)
    assert dev.heat_to_top_w == pytest.approx(q_top_exact, rel=5e-3)
    assert dev.heat_to_epad_w > dev.heat_to_leads_w
    assert dev.energy_balance_rel_err is not None and dev.energy_balance_rel_err < 1e-6
    assert abs(p_in - (dev.heat_to_epad_w + dev.heat_to_leads_w + dev.heat_to_top_w)) / p_in < 1e-6


def test_bga_radial_and_axial_ball_array_benchmark() -> None:
    """BGA die-shadow vs perimeter ball benchmark matches reference 4-node network within 1%."""
    pads = _make_bga_pads(grid_n=6, pitch_mm=0.8, pad_d_mm=0.36)
    pg = extract_typed_pad_contacts(pads, None, footprint="BGA-36", die_shadow_ratio=0.5)
    assert pg.package_kind == "bga"
    assert pg.bga_inner_count > 0
    assert pg.bga_outer_count > 0
    assert pg.bga_inner_count + pg.bga_outer_count == 36

    p_in = 5.0
    t_amb = 25.0
    r_j_sub = 1.8
    r_spread = 6.0
    theta_jc_top = 8.0
    r_hs = 12.0
    r_pad_mm = 0.18
    r_mid_mm = 0.22
    h_ball_mm = 0.25

    r_ball = compute_bga_ball_resistance_c_per_w(
        ball_height_mm=h_ball_mm,
        pad_radius_mm=r_pad_mm,
        mid_radius_mm=r_mid_mm,
        solder_k_w_per_mk=SOLDER_K_SAC305_W_PER_MK,
    )
    assert r_ball == pytest.approx(
        (h_ball_mm * 1e-3) / (SOLDER_K_SAC305_W_PER_MK * math.pi * (r_pad_mm * 1e-3) * (r_mid_mm * 1e-3))
    )

    # Exact 4-node analytical reference resistor network (isothermal board at t_amb):
    r_in_bank = r_ball / pg.bga_inner_count
    r_out_bank = r_ball / pg.bga_outer_count
    r_outer_path = r_spread + r_out_bank
    r_sub_to_board = 1.0 / (1.0 / r_in_bank + 1.0 / r_outer_path)
    r_bot_tot = r_j_sub + r_sub_to_board
    r_top_tot = theta_jc_top + r_hs
    t_j_exact = t_amb + p_in / (1.0 / r_bot_tot + 1.0 / r_top_tot)
    q_top_exact = (t_j_exact - t_amb) / r_top_tot
    q_bot_exact = p_in - q_top_exact
    t_s_inner_exact = t_j_exact - q_bot_exact * r_j_sub
    q_inner_exact = (t_s_inner_exact - t_amb) / r_in_bank
    q_outer_exact = (t_s_inner_exact - t_amb) / r_outer_path

    src = HeatSourceSpec(
        name="U1",
        layer="Top",
        region=(10.0, 10.0, 6.0, 6.0),
        power_w=p_in,
        theta_jb_c_per_w=8.0,
        theta_jc_c_per_w=theta_jc_top,
        theta_jc_bottom_c_per_w=r_j_sub,
        heatsink_rth_c_per_w=r_hs,
        pad_groups=pg,
        interconnect=InterconnectConfig(
            bga_ball_height_mm=h_ball_mm,
            bga_pad_radius_mm=r_pad_mm,
            bga_mid_radius_mm=r_mid_mm,
            bga_substrate_r_spread_c_per_w=r_spread,
        ),
    )
    model = _clamped_isothermal_model([src], ambient_temp_c=t_amb, dx_mm=0.25)
    assert 1 + len(model.junction_specs[0].internal_node_indices) == 4
    res = model.solve_with_joule()
    dev = res.device_results[0]

    assert dev.network_topology == "bga"
    assert dev.junction_temp_c == pytest.approx(t_j_exact, rel=1e-2)
    assert dev.heat_to_balls_inner_w == pytest.approx(q_inner_exact, rel=1e-2)
    assert dev.heat_to_balls_outer_w == pytest.approx(q_outer_exact, rel=1e-2)
    assert dev.heat_to_top_w == pytest.approx(q_top_exact, rel=1e-2)
    # Die-shadow balls carry higher heat flux per ball than perimeter balls.
    flux_per_inner_ball = dev.heat_to_balls_inner_w / pg.bga_inner_count
    flux_per_outer_ball = dev.heat_to_balls_outer_w / pg.bga_outer_count
    assert flux_per_inner_ball > flux_per_outer_ball
    assert dev.energy_balance_rel_err is not None and dev.energy_balance_rel_err < 1e-6
    assert (
        abs(p_in - (dev.heat_to_balls_inner_w + dev.heat_to_balls_outer_w + dev.heat_to_top_w))
        / p_in
        < 1e-6
    )


def test_solder_voiding_sweep_and_uncapped_via_in_pad_wicking() -> None:
    """Voiding sweep (0%, 15%, 30%) and uncapped via wicking from thermal_escape raise R_solder and Tj."""
    pads = _make_qfn_pads()
    epad = detect_epad_pad(pads)
    pg = extract_typed_pad_contacts(pads, epad, footprint="QFN-16-EP")

    # 1. Analytical R_solder voiding sweep on isothermal board (no top/lead bypass).
    void_levels = [0.0, 0.15, 0.30]
    tjs: list[float] = []
    r_solders: list[float] = []
    p_in = 4.0
    t_amb = 25.0
    theta_jc_bot = 3.0
    for fv in void_levels:
        r_sol = compute_solder_resistance_c_per_w(
            pg.epad_area_mm2,
            standoff_mm=0.075,
            solder_k_w_per_mk=SOLDER_K_SAC305_W_PER_MK,
            stencil_coverage=0.75,
            void_fraction=fv,
        )
        r_solders.append(r_sol)
        src = HeatSourceSpec(
            name="U1",
            layer="Top",
            region=(10.0, 10.0, 5.0, 5.0),
            power_w=p_in,
            theta_jb_c_per_w=10.0,
            theta_jc_c_per_w=None,
            theta_jc_bottom_c_per_w=theta_jc_bot,
            pad_groups=pg,
            interconnect=InterconnectConfig(
                void_fraction=fv,
                r_lead_per_pin_c_per_w=1.0e9,  # isolate EPAD solder path
                r_j_to_leads_internal_c_per_w=1.0e9,
            ),
        )
        res = _clamped_isothermal_model([src], ambient_temp_c=t_amb).solve_with_joule()
        tjs.append(float(res.device_results[0].junction_temp_c))

    assert tjs[0] < tjs[1] < tjs[2]
    for tj, r_sol in zip(tjs, r_solders, strict=True):
        assert tj == pytest.approx(t_amb + p_in * (theta_jc_bot + r_sol), rel=1e-3)

    # 2. Safe floor clamp prevents singular conductances at extreme voiding + wicking.
    r_extreme = compute_solder_resistance_c_per_w(
        pg.epad_area_mm2,
        void_fraction=0.99,
        via_wick_fraction=0.99,
        min_effective_fraction=0.05,
    )
    r_floor = compute_solder_resistance_c_per_w(
        pg.epad_area_mm2,
        void_fraction=0.95,
        via_wick_fraction=0.0,
        min_effective_fraction=0.05,
    )
    assert math.isfinite(r_extreme) and r_extreme == pytest.approx(r_floor)

    # 3. Integration with thermal_escape.evaluate drill_area_fraction -> uncapped via wicking.
    vias = [
        Via("GND", 9.3, 9.3, 0.35, 0.6, "Top", "Bot"),
        Via("GND", 10.7, 9.3, 0.35, 0.6, "Top", "Bot"),
        Via("GND", 9.3, 10.7, 0.35, 0.6, "Top", "Bot"),
        Via("GND", 10.7, 10.7, 0.35, 0.6, "Top", "Bot"),
    ]
    plane = shapely.box(0.0, 0.0, 20.0, 20.0)
    atlas = SimpleNamespace(
        layers=["Top", "Bot"],
        spans={"GND": [(v, ["Top", "Bot"]) for v in vias]},
        z={"Top": 0.0, "Bot": 1.6},
        solid=lambda *_: plane,
        plane=lambda *_: plane,
    )
    esc_ctx = SimpleNamespace(
        board=SimpleNamespace(stackup=[], pads=[pads[0]]),
        parts={"U1": SimpleNamespace(kind="power_converter")},
        copper=atlas,
        grounds_for=lambda ref: [pads[0]] if ref == "U1" else [],
        function=lambda p: "EP" if p is pads[0] else "IO",
    )
    esc = evaluate_thermal_escape(esc_ctx)
    assert len(esc) == 1
    drill_frac = float(esc[0]["drill_area_fraction"])
    assert drill_frac > 0.03
    assert esc[0]["uncapped_wick_fraction"] == pytest.approx(compute_epad_via_wick_fraction(drill_frac))
    assert compute_epad_via_wick_fraction(drill_frac, capped_or_plugged=True) == 0.0

    # Uncapped wicking raises Tj relative to capped/plugged vias.
    src_capped = HeatSourceSpec(
        name="U1",
        layer="Top",
        region=(10.0, 10.0, 5.0, 5.0),
        power_w=p_in,
        theta_jb_c_per_w=10.0,
        theta_jc_c_per_w=None,
        theta_jc_bottom_c_per_w=theta_jc_bot,
        pad_groups=pg,
        interconnect=InterconnectConfig(via_wick_fraction=0.0, r_lead_per_pin_c_per_w=1.0e9),
    )
    src_uncapped = HeatSourceSpec(
        name="U1",
        layer="Top",
        region=(10.0, 10.0, 5.0, 5.0),
        power_w=p_in,
        theta_jb_c_per_w=10.0,
        theta_jc_c_per_w=None,
        theta_jc_bottom_c_per_w=theta_jc_bot,
        pad_groups=pg,
        interconnect=InterconnectConfig(
            via_wick_fraction=float(esc[0]["uncapped_wick_fraction"]),
            r_lead_per_pin_c_per_w=1.0e9,
        ),
    )
    tj_capped = _clamped_isothermal_model([src_capped]).solve_with_joule().device_results[0].junction_temp_c
    tj_uncapped = _clamped_isothermal_model([src_uncapped]).solve_with_joule().device_results[0].junction_temp_c
    assert tj_uncapped > tj_capped


def test_leaded_gull_wing_alloy42_vs_copper_and_energy_conservation() -> None:
    """Copper leadframe runs cooler than Alloy-42 on SOIC-8; energy conservation < 1e-6."""
    r_cu = compute_lead_resistance_c_per_w(lead_style="gull_wing", leadframe_alloy="copper")
    r_a42 = compute_lead_resistance_c_per_w(lead_style="gull_wing", leadframe_alloy="alloy42")
    assert r_a42 > r_cu * 5.0
    assert compute_lead_resistance_c_per_w(lead_style="j_lead", leadframe_alloy="copper") > 0.0
    assert compute_lead_resistance_c_per_w(lead_style="qfn", leadframe_alloy="copper") > 0.0

    # Verify exact formula R_lead = L/(k*w*t) + R_solder_fillet
    r_check = compute_lead_resistance_c_per_w(
        leadframe_k_w_per_mk=LEADFRAME_K_COPPER_W_PER_MK,
        lead_length_mm=1.0,
        lead_width_mm=0.4,
        lead_thickness_mm=0.2,
        solder_fillet_rth_c_per_w=5.0,
    )
    assert r_check == pytest.approx(1e-3 / (LEADFRAME_K_COPPER_W_PER_MK * 0.4e-3 * 0.2e-3) + 5.0)
    r_check_a42 = compute_lead_resistance_c_per_w(
        leadframe_k_w_per_mk=LEADFRAME_K_ALLOY42_W_PER_MK,
        lead_length_mm=1.0,
        lead_width_mm=0.4,
        lead_thickness_mm=0.2,
        solder_fillet_rth_c_per_w=5.0,
    )
    assert r_check_a42 == pytest.approx(
        1e-3 / (LEADFRAME_K_ALLOY42_W_PER_MK * 0.4e-3 * 0.2e-3) + 5.0
    )

    pads = _make_soic_pads()
    pg = extract_typed_pad_contacts(pads, None, footprint="SOIC-8")
    assert pg.package_kind == "leaded"
    assert pg.lead_count == 8

    src_cu = HeatSourceSpec(
        name="U1",
        layer="Top",
        region=(10.0, 10.0, 6.0, 5.0),
        power_w=1.5,
        theta_jb_c_per_w=35.0,
        theta_jc_c_per_w=40.0,
        pad_groups=pg,
        interconnect=InterconnectConfig(leadframe_alloy="copper", lead_style="gull_wing"),
    )
    src_a42 = HeatSourceSpec(
        name="U1",
        layer="Top",
        region=(10.0, 10.0, 6.0, 5.0),
        power_w=1.5,
        theta_jb_c_per_w=35.0,
        theta_jc_c_per_w=40.0,
        pad_groups=pg,
        interconnect=InterconnectConfig(leadframe_alloy="alloy42", lead_style="gull_wing"),
    )
    res_cu = _clamped_isothermal_model([src_cu]).solve_with_joule()
    res_a42 = _clamped_isothermal_model([src_a42]).solve_with_joule()
    d_cu = res_cu.device_results[0]
    d_a42 = res_a42.device_results[0]
    assert d_cu.network_topology == "leaded"
    assert d_a42.junction_temp_c > d_cu.junction_temp_c
    assert d_cu.energy_balance_rel_err is not None and d_cu.energy_balance_rel_err < 1e-6
    assert d_a42.energy_balance_rel_err is not None and d_a42.energy_balance_rel_err < 1e-6


def test_evidence_db_resolution_populates_all_jc_bottom_psi_jt_psi_jb_and_preserves_v1_v3() -> None:
    """All 49 theta_jc_bottom, 19 psi_jt, and 15 psi_jb records flow into ResolvedThermalSpec."""
    db_path = Path("src/eprjphys/core/data/thermal_evidence_db.json")
    entries = json.loads(db_path.read_text(encoding="utf-8"))["entries"]

    # Spot-check DRV8701ERGER and TPS2372-4RGWR explicitly.
    drv = Component(
        "U1", "C1", "Top", 10.0, 10.0, value="DRV8701ERGER", footprint_name="QFN-24-4x4-EP"
    )
    res_drv = resolve_component_thermal_spec(drv.footprint_name, component=drv, has_large_center_pad=True)
    assert res_drv is not None
    assert res_drv.theta_jc_bottom_c_per_w == pytest.approx(3.7)
    assert res_drv.psi_jt_c_per_w == pytest.approx(0.6)
    assert res_drv.psi_jb_c_per_w == pytest.approx(12.2)
    assert res_drv.theta_jc_bottom_provenance is not None
    assert res_drv.psi_jt_provenance is not None
    assert res_drv.psi_jb_provenance is not None

    tps = Component(
        "U2", "C2", "Top", 20.0, 10.0, value="TPS2372-4RGWR", footprint_name="VQFN-20-EP"
    )
    res_tps = resolve_component_thermal_spec(tps.footprint_name, component=tps, has_large_center_pad=True)
    assert res_tps is not None
    assert res_tps.theta_jc_bottom_c_per_w is not None
    assert res_tps.psi_jt_c_per_w is not None
    assert res_tps.psi_jb_c_per_w is not None

    # Audit every single record in thermal_evidence_db.json.
    resolved_jcb = 0
    resolved_pjt = 0
    resolved_pjb = 0
    for rec in entries.values():
        mpn = str(rec["mpn"])
        fp = str(rec.get("canonical_package") or "")
        comp = Component("U_TEST", "CT", "Top", 0.0, 0.0, value=mpn, footprint_name=fp)
        spec = resolve_component_thermal_spec(fp, component=comp)
        if spec is None:
            continue
        if rec.get("theta_jc_bottom_c_per_w") is not None:
            assert spec.theta_jc_bottom_c_per_w == pytest.approx(float(rec["theta_jc_bottom_c_per_w"]))
            resolved_jcb += 1
        if rec.get("psi_jt_c_per_w") is not None:
            assert spec.psi_jt_c_per_w == pytest.approx(float(rec["psi_jt_c_per_w"]))
            resolved_pjt += 1
        if rec.get("psi_jb_c_per_w") is not None:
            assert spec.psi_jb_c_per_w == pytest.approx(float(rec["psi_jb_c_per_w"]))
            resolved_pjb += 1
        # V1 & V3 guardrails must never fabricate 2R parameters.
        if rec.get("thermal_model_status") in {"theta_ja_only_no_2r", "pad_heat_only"} or rec.get("is_passive"):
            assert spec.theta_jb_c_per_w is None
            assert spec.theta_jc_top_c_per_w is None
            assert spec.pad_heat_only is True

    assert resolved_jcb == 49
    assert resolved_pjt == 19
    assert resolved_pjb == 15


def test_full_board_qfn_soic_bga_energy_conservation_and_psi_crosscheck() -> None:
    """Full-board solves for QFN (DRV8701ERGER), SOIC, and BGA conserve energy within 1e-6."""
    qfn_pads = _make_qfn_pads(cx=10.0, cy=10.0)
    soic_pads = [
        Pad("U2", p.pin, p.net, p.layer, p.x_mm + 15.0, p.y_mm, p.width_mm, p.height_mm)
        for p in _make_soic_pads(cx=10.0, cy=10.0)
    ]
    bga_pads = [
        Pad("U3", p.pin, p.net, p.layer, p.x_mm + 30.0, p.y_mm, p.width_mm, p.height_mm)
        for p in _make_bga_pads(cx=10.0, cy=10.0, grid_n=6)
    ]
    board = BoardGeometry(
        name="multi_pkg_board",
        stackup=[
            StackupLayer("Top", 0, "copper", 35e-6),
            StackupLayer("Core", 1, "dielectric", 1.5e-3),
            StackupLayer("Bot", 2, "copper", 35e-6),
        ],
        components=[
            Component(
                "U1", "C1", "Top", 10.0, 10.0, value="DRV8701ERGER", footprint_name="QFN-24-4x4-EP"
            ),
            Component("U2", "C2", "Top", 25.0, 10.0, value="SOIC8_IC", footprint_name="SOIC-8"),
            Component("U3", "C3", "Top", 40.0, 10.0, value="BGA36_SOC", footprint_name="BGA-36"),
        ],
        pads=qfn_pads + soic_pads + bga_pads,
        polygons=[
            CopperPolygon("GND", "Bot", ((0.0, 0.0), (50.0, 0.0), (50.0, 20.0), (0.0, 20.0))),
        ],
    )
    intent = PowerIntent(
        ambient_temp_c=25.0,
        devices=[
            DevicePowerIntent(refdes="U1", dissipation_w=2.0),
            DevicePowerIntent(
                refdes="U2",
                dissipation_w=1.0,
                package_family="SOIC-8",
                theta_jb_c_per_w=35.0,
                theta_jc_c_per_w=40.0,
            ),
            DevicePowerIntent(
                refdes="U3",
                dissipation_w=3.0,
                package_family="BGA-64",
                theta_jb_c_per_w=10.0,
                theta_jc_c_per_w=12.0,
            ),
        ],
    )
    sources = extract_device_heat_sources_from_board(board, intent=intent)
    by_src = {s.name: s for s in sources}
    assert by_src["U1"].theta_jc_bottom_c_per_w == pytest.approx(3.7)
    assert by_src["U1"].psi_jt_c_per_w == pytest.approx(0.6)
    assert by_src["U1"].psi_jb_c_per_w == pytest.approx(12.2)

    x = np.arange(0.25, 50.0, 0.5)
    y = np.arange(0.25, 20.0, 0.5)
    layers = [
        ThermalLayerSpec(
            name="Top",
            z_mm=0.0,
            copper_thickness_m=35.0e-6,
            copper_fill=np.full((len(y), len(x)), 0.25, dtype=np.float64),
        ),
        ThermalLayerSpec(
            name="Bot",
            z_mm=1.6,
            copper_thickness_m=35.0e-6,
            copper_fill=np.ones((len(y), len(x)), dtype=np.float64),
        ),
    ]
    res = solve_thermal_25d(
        layers=layers,
        x_coords_mm=x,
        y_coords_mm=y,
        dx_mm=0.5,
        dy_mm=0.5,
        heat_sources=sources,
        ambient_temp_c=25.0,
    )
    assert res.heat_balance_error_w / res.total_power_w < 1e-6

    by_dev = {d.refdes: d for d in res.device_results}
    assert by_dev["U1"].network_topology == "epad_leads"
    assert by_dev["U1"].psi_jt_spec_c_per_w == pytest.approx(0.6)
    assert by_dev["U1"].psi_jb_spec_c_per_w == pytest.approx(12.2)
    assert by_dev["U1"].psi_jt_implied_c_per_w is not None
    assert by_dev["U1"].psi_jb_implied_c_per_w is not None
    assert by_dev["U1"].heat_to_epad_w is not None and by_dev["U1"].heat_to_leads_w is not None
    assert by_dev["U1"].heat_to_epad_w > by_dev["U1"].heat_to_leads_w

    assert by_dev["U2"].network_topology == "leaded"
    assert by_dev["U2"].heat_to_leads_w is not None

    assert by_dev["U3"].network_topology == "bga"
    assert by_dev["U3"].heat_to_balls_inner_w is not None
    assert by_dev["U3"].heat_to_balls_outer_w is not None

    for ref in ("U1", "U2", "U3"):
        d = by_dev[ref]
        assert d.energy_balance_rel_err is not None and d.energy_balance_rel_err < 1e-6
        assert abs(d.power_w - (d.heat_to_board_w + d.heat_to_top_w)) / d.power_w < 1e-6
