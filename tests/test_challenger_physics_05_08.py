"""Adversarial regression probes for Directions 05-08 and M6 Bridge integration."""

from __future__ import annotations

import json
import math
import sys
import threading
import urllib.error
import urllib.request
from dataclasses import replace
from pathlib import Path
from typing import Any

import numpy as np
import pytest
import shapely

from eprjphys.adapters import load_board
from eprjphys.adapters.step_faces import (
    StepFoot,
    _classify_face_rings,
    read_step_contact_faces,
    read_step_feet,
)
from eprjphys.core.ir import (
    BoardGeometry,
    BoardOutline,
    Component,
    CopperPolygon,
    Pad,
    StackupLayer,
    TraceSegment,
    Via,
)
from eprjphys.core.vault_crypto import local_client_scope
from eprjphys.demo import demo_board_path
from eprjphys.server.bridge.server import BridgeServer
from eprjphys.services.step_contact import (
    Bond,
    PadContactPatch,
    StepContactInterface,
    suggest_step_alignment_and_selection,
)
from eprjphys.solvers.ibis_parser import parse_ibis
from eprjphys.solvers.ibis_static import (
    solve_board_ibis_boundary,
    solve_ibis_dc_operating_point,
)
from eprjphys.solvers.thermal_25d import (
    ThermalLayerSpec,
    ThermalMaterialProps,
    solve_thermal_25d,
)
from eprjphys.solvers.thermal_volume import board_roi_thermal_3d
from eprjphys.solvers.via_fem_3d import (
    MultilayerViaSection,
    ViaLayerConfig,
    board_via_study_multilayer,
    solve_multilayer_via,
)

_COMPLEX_IBIS_72 = """\
[IBIS Ver]      7.2
[File Name]     adversarial_complex.ibs
[File Rev]      2.1
[Date]          2026-12-30
[Component]     U_SOC_COMPLEX
[Manufacturer]  Test Foundry
[Package]
R_pkg   0.180ohm   NA         0.260ohm
L_pkg   1.4nH      0.9nH      NA
C_pkg   0.55pF     0.35pF     0.85pF
[Pin] signal_name model_name R_pin L_pin C_pin
B1    SIG_FAST    SEL_BUS    0.05  NA    0.2p
B2    SIG_OD      OD_DRV     NA    NA    NA
B3    SIG_IN      CLAMP_IN   0.10  1.0n  0.3p

[Model Selector] SEL_BUS
BUS_IO_DESC   Descending-voltage I/O model
BUS_IO_ALT    Alternative I/O model

[Model]         BUS_IO_DESC
Model_type      I/O
Polarity        Non-Inverting
Enable          Active-High
Vinl = 0.8V
Vinh = 2.0V
Vmeas = 1.65V
C_comp          2.5pF     NA        3.5pF
[Voltage Range] 3.3V      3.0V      3.6V
[Pullup Reference]      3.3V   3.0V   3.6V
[Pulldown Reference]    0.0V   0.0V   0.0V
[POWER Clamp Reference] 3.3V   3.0V   3.6V
[GND Clamp Reference]   0.0V   0.0V   0.0V
[Pullup]
6.6V    -110mA   NA       -140mA
3.3V    -75mA    -55mA    NA
1.5V    -45mA    -32mA    -58mA
0.0V    0.0A     0.0A     0.0A
-1.5V   60mA     45mA     75mA
[Pulldown]
6.6V    125mA    95mA     NA
3.3V    82mA     NA       102mA
1.5V    50mA     36mA     64mA
0.0V    0.0A     0.0A     0.0A
-1.5V   -75mA    -58mA    -92mA
[GND Clamp]
3.3V    0.0      0.0      0.0
0.0V    0.0      NA       0.0
-0.7V   -12mA    -8mA     NA
-2.0V   -1.2A    -0.9A    -1.5A
[POWER Clamp]
3.3V    0.0      0.0      0.0
0.0V    0.0      0.0      NA
-0.7V   12mA     NA       16mA
-2.0V   1.2A     0.9A     1.5A
[Ramp]
dV/dt_r 1.98/0.5n  NA         2.16/0.35n
dV/dt_f 1.98/0.45n 1.80/0.7n  NA
R_load = 50ohm

[Model]         BUS_IO_ALT
Model_type      Output
[Voltage Range] 3.3V 3.0V 3.6V
[Pullup]
0.0 0.0 0.0 0.0
3.3 -60m -45m -75m
[Pulldown]
0.0 0.0 0.0 0.0
3.3 65m 50m 80m

[Model]         OD_DRV
Model_type      Open_drain
C_comp          1.8pF    NA       NA
[Voltage Range] 3.3V     3.0V     3.6V
[Pulldown]
3.3V    110mA   85mA     135mA
0.8V    75mA    55mA     95mA
0.0V    0.0A    0.0A     0.0A
-0.8V   -50mA   NA       -65mA
[GND Clamp]
-1.5V   -1.0A   -0.8A    -1.2A
-0.6V   -5mA    -3mA     -7mA
0.0V    0.0     0.0      0.0
4.0V    0.0     0.0      0.0

[Model]         CLAMP_IN
Model_type      Input
Vinl = 0.8V
Vinh = 2.0V
[Voltage Range] 3.3V 3.0V 3.6V
[GND Clamp]
-2.0V   -1.5A   -1.2A    -1.8A
-0.6V   -5mA    -3mA     -8mA
0.0V    0.0     0.0      0.0
4.0V    0.0     0.0      0.0
[POWER Clamp]
-2.0V   1.5A    1.2A     1.8A
-0.6V   5mA     3mA      8mA
0.0V    0.0     0.0      0.0
4.0V    0.0     0.0      0.0

[Model]         GND_ONLY_IN
Model_type      Input
[GND Clamp]
-1.5V   -1.0A   -0.8A    -1.2A
-0.5V   -2mA    -1.5mA   -3mA
0.0V    0.0     0.0      0.0
5.0V    0.0     0.0      0.0
[End]
"""


def _http_post_json(
    base_url: str, path: str, payload: Any
) -> tuple[int, dict[str, Any]]:
    req = urllib.request.Request(
        f"{base_url}{path}",
        data=json.dumps(payload).encode("utf-8"),
        method="POST",
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=30.0) as resp:
            return int(resp.status), json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as err:
        return int(err.code), json.loads(err.read().decode("utf-8"))


def test_dir05_complex_ibis_extremes_kcl_and_monotonicity():
    doc = parse_ibis(_COMPLEX_IBIS_72)
    m_sel, _, _, notes = doc.resolve_model(component_name="U_SOC_COMPLEX", pin_name="B1")
    assert m_sel.name == "BUS_IO_DESC"
    assert any("model_selector:SEL_BUS" in n for n in notes)
    assert m_sel.pulldown is not None
    assert m_sel.pulldown.voltages == (-1.5, 0.0, 1.5, 3.3, 6.6)
    assert m_sel.fallbacks_for_corner("min")
    assert m_sel.fallbacks_for_corner("max")

    loads = [1e-4, 1e-2, 1.0, 50.0, 1e3, 1e6, 1e9, math.inf]
    v_oh_vs_load = []
    v_ol_vs_load = []
    for r_l in loads:
        for r_s in (0.0, 10.0, 1e3, 1e6):
            for corner in ("min", "typ", "max"):
                res = solve_ibis_dc_operating_point(
                    doc,
                    model_name="BUS_IO_DESC",
                    corner=corner,
                    load_ohm=r_l,
                    load_v=0.0,
                    series_r_ohm=r_s,
                    receiver_clamp_model=doc.models["CLAMP_IN"],
                )
                assert res["provenance"]["conservation"]["passed"] is True
                assert res["max_kcl_residual_a"] < 1e-11
                if r_s == 0.0 and corner == "typ":
                    v_oh_vs_load.append(res["v_rx_oh_v"])
        res_pu = solve_ibis_dc_operating_point(
            doc,
            model_name="BUS_IO_DESC",
            corner="typ",
            load_ohm=r_l,
            load_v=3.3,
            series_r_ohm=0.0,
            receiver_clamp_model=doc.models["CLAMP_IN"],
        )
        v_ol_vs_load.append(res_pu["v_rx_ol_v"])

    assert all(b >= a - 1e-12 for a, b in zip(v_oh_vs_load, v_oh_vs_load[1:], strict=False))
    assert all(b <= a + 1e-12 for a, b in zip(v_ol_vs_load, v_ol_vs_load[1:], strict=False))

    # Open_drain with external pullup and GND-only Input clamp receiver
    r_od = solve_ibis_dc_operating_point(
        doc.models["OD_DRV"],
        corner="typ",
        load_ohm=1000.0,
        load_v=3.3,
        series_r_ohm=2.0,
        receiver_clamp_model=doc.models["GND_ONLY_IN"],
    )
    assert r_od["states"]["high"]["is_high_z"] is True
    assert r_od["v_rx_oh_v"] == pytest.approx(3.3, abs=1e-12)
    assert r_od["max_kcl_residual_a"] < 1e-12

    board = load_board(demo_board_path())
    b_res = solve_board_ibis_boundary(
        board,
        "USB_D+_PA12",
        doc,
        component_name="U_SOC_COMPLEX",
        pin_name="B1",
        receiver_model=doc.models["CLAMP_IN"],
    )
    assert b_res["provenance"]["conservation"]["passed"] is True
    assert b_res["corner_fallbacks"]


def test_dir06_6layer_blind_buried_filled_near_coincident_and_thermal():
    stackup = [
        StackupLayer("L1", 0, "copper", 35e-6, material="copper"),
        StackupLayer("D1", 1, "dielectric", 150e-6, material="FR4"),
        StackupLayer("L2", 2, "copper", 35e-6, material="copper"),
        StackupLayer("D2", 3, "dielectric", 300e-6, material="FR4"),
        StackupLayer("L3", 4, "copper", 35e-6, material="copper"),
        StackupLayer("D3", 5, "dielectric", 500e-6, material="FR4"),
        StackupLayer("L4", 6, "copper", 35e-6, material="copper"),
        StackupLayer("D4", 7, "dielectric", 300e-6, material="FR4"),
        StackupLayer("L5", 8, "copper", 35e-6, material="copper"),
        StackupLayer("D5", 9, "dielectric", 150e-6, material="FR4"),
        StackupLayer("L6", 10, "copper", 35e-6, material="copper"),
    ]
    via = Via(
        net="PWR_CORE",
        x_mm=10.0,
        y_mm=10.0,
        drill_mm=0.30,
        pad_mm=0.60,
        start_layer="L1",
        end_layer="L6",
        plating_m=20e-6,
        hole_type="through",
        fill_sigma_s_per_m=1.5e7,
        fill_k_w_per_mk=150.0,
    )
    ang_l6 = 3e-6  # Near-coincident (< 1e-5 rad) with L1 branch at 0 rad
    traces = [
        TraceSegment("PWR_CORE", "L1", (10.0, 10.0), (14.0, 10.0), 0.25),
        TraceSegment("PWR_CORE", "L1", (10.0, 10.0), (8.0, 13.4641), 0.25),
        TraceSegment("PWR_CORE", "L1", (10.0, 10.0), (8.0, 6.5359), 0.25),
        TraceSegment("PWR_CORE", "L5", (10.0, 10.0), (14.0, 10.0), 0.25),
        TraceSegment(
            "PWR_CORE",
            "L6",
            (10.0, 10.0),
            (10.0 + 4.0 * math.cos(ang_l6), 10.0 + 4.0 * math.sin(ang_l6)),
            0.25,
        ),
        TraceSegment("PWR_CORE", "L6", (10.0, 10.0), (6.0, 10.0), 0.20),
    ]
    polygons = [
        CopperPolygon(
            "PWR_CORE",
            "L3",
            ((0.0, 0.0), (20.0, 0.0), (20.0, 20.0), (0.0, 20.0), (0.0, 0.0)),
        )
    ]
    b6 = BoardGeometry(
        name="board_6l_via",
        stackup=stackup,
        vias=[via],
        traces=traces,
        polygons=polygons,
        outline=BoardOutline(((0.0, 0.0), (20.0, 0.0), (20.0, 20.0), (0.0, 20.0))),
    )
    res_cur = board_via_study_multilayer(
        b6,
        via_index=0,
        net="PWR_CORE",
        assumed_barrel_s_m=4.0e7,
        port_currents_a={0: 3.0, 2: -1.2, 4: -0.7, 5: -1.1},
        levels=(1, 2),
        coupled_thermal=True,
    )
    fin = res_cur["levels"][-1]
    assert fin["active_layer_names"] == ["L1", "L3", "L5", "L6"]
    assert fin["y_symmetry_rel"] < 1e-8
    assert fin["y_rowsum_rel"] < 1e-8
    assert fin["kcl_rel"] < 1e-6
    assert fin["energy_rel"] < 1e-6
    assert fin["max_gap_flux_rel"] < 1e-6
    assert fin["region_w"]["fill"] > 0.0

    # Blind L1..L5 and high-current thermal domain guard
    b_blind = replace(b6, vias=[replace(via, hole_type="blind", start_layer="L1", end_layer="L5")])
    res_blind = board_via_study_multilayer(
        b_blind,
        via_index=0,
        net="PWR_CORE",
        assumed_barrel_s_m=4.0e7,
        port_currents_a={0: 2.0, 2: -0.8, 4: -1.2},
        levels=(1,),
        coupled_thermal=True,
    )
    assert res_blind["levels"][0]["max_gap_flux_rel"] < 1e-6

    layers_hi = (
        ViaLayerConfig("Top", 0.035, 5.8e7, ports=((0.0, 0.2),)),
        ViaLayerConfig("Bot", 0.035, 5.8e7, ports=((math.pi, 0.2),)),
    )
    with pytest.raises(ValueError, match="copper domain"):
        solve_multilayer_via(
            MultilayerViaSection(0.3, 0.02, 0.6, 4.0e7, layers_hi, (1.0,)),
            refinement=1,
            current_a=40.0,
            coupled_thermal=True,
        )


def test_dir07_6layer_thermal_volume_vias_epad_radiation_and_robin():
    ext = ((0.0, 0.0), (30.0, 0.0), (30.0, 30.0), (0.0, 30.0))
    cu_names = ("L1", "L2", "L3", "L4", "L5", "L6")
    stack = []
    idx = 0
    for i, name in enumerate(cu_names):
        stack.append(
            StackupLayer(
                name,
                idx,
                "copper",
                35e-6,
                "copper",
                thermal_k_xy_w_per_mk=395.0,
                thermal_k_z_w_per_mk=395.0,
            )
        )
        idx += 1
        if i < 5:
            stack.append(
                StackupLayer(
                    f"D{i + 1}",
                    idx,
                    "dielectric",
                    250e-6,
                    "FR4",
                    thermal_k_xy_w_per_mk=0.8,
                    thermal_k_z_w_per_mk=0.3,
                )
            )
            idx += 1
    polys = [CopperPolygon("GND", name, ext) for name in cu_names]
    pads = [
        Pad("U1", "EP", "GND", "L1", 10.0, 10.0, 3.0, 3.0),
        Pad("U1", "1", "VCC", "L1", 7.8, 10.0, 0.6, 1.0),
        Pad("U1", "2", "OUT", "L1", 12.2, 10.0, 0.6, 1.0),
    ]
    vias = [
        Via(
            "GND",
            10.0 + dx,
            10.0 + dy,
            0.30,
            0.50,
            "L1",
            "L6",
            plating_m=20e-6,
            fill_k_w_per_mk=12.0,
        )
        for dx in (-0.8, 0.0, 0.8)
        for dy in (-0.8, 0.0, 0.8)
    ]
    board = BoardGeometry(
        name="thermal_6l_test",
        stackup=stack,
        polygons=polys,
        pads=pads,
        vias=vias,
        outline=BoardOutline(ext),
    )
    res_r = board_roi_thermal_3d(
        board,
        refdes="U1",
        bounds_mm=(5.0, 5.0, 15.0, 15.0),
        pad_powers_w={"EP": 1.0, "1": 0.2, "2": 0.2},
        lateral_bc="robin_25d",
        include_radiation=True,
        emissivity=0.85,
        levels=(1, 2),
        nx_base=8,
    )
    res_a = board_roi_thermal_3d(
        board,
        refdes="U1",
        bounds_mm=(5.0, 5.0, 15.0, 15.0),
        pad_powers_w={"EP": 1.0, "1": 0.2, "2": 0.2},
        lateral_bc="adiabatic",
        include_radiation=True,
        emissivity=0.85,
        levels=(1, 2),
        nx_base=8,
    )
    fin_r = res_r["levels"][-1]
    assert fin_r["energy_rel"] < 1e-6
    assert fin_r["cut_rel"] < 1e-6
    assert fin_r["residual_l1_rel"] < 1e-6
    assert fin_r["top_rad_w"] > 0.0
    assert fin_r["lateral_out_w"] > 0.5
    assert res_r["peak_temp_c"] < res_a["peak_temp_c"]


def test_dir08_step_rings_mirror_void_and_3pad_energy(monkeypatch):
    step_fixture = Path(__file__).parent / "fixtures" / "public" / "thermal_feet.step"
    monkeypatch.setitem(sys.modules, "OCP", None)
    with pytest.raises(RuntimeError, match="cadquery-ocp-novtk"):
        read_step_feet(step_fixture)
    with pytest.raises(RuntimeError, match="cadquery-ocp-novtk"):
        read_step_contact_faces(step_fixture, allow_curved_edges=True)

    # Depth-3 non-convex rings
    c_outer = ((0, 0), (12, 0), (12, 3), (4, 3), (4, 9), (12, 9), (12, 12), (0, 12))
    hole_1 = ((0.5, 0.5), (3.5, 0.5), (3.5, 11.5), (0.5, 11.5))
    island_2 = ((1.0, 1.0), (3.0, 1.0), (3.0, 11.0), (1.0, 11.0))
    hole_3 = ((1.5, 2.0), (2.5, 2.0), (2.5, 10.0), (1.5, 10.0))
    bay_island = ((6.0, 5.0), (9.0, 5.0), (9.0, 7.0), (6.0, 7.0))
    polys = _classify_face_rings([hole_3, bay_island, hole_1, c_outer, island_2])
    assert sorted(p.area for p in polys) == pytest.approx([6.0, 12.0, 63.0])

    # Bottom-layer mirror_y=True auto-alignment
    ang = 35.0
    rad = math.radians(ang)
    c, s = math.cos(rad), math.sin(rad)

    def place_bot(lx: float, ly: float) -> tuple[float, float]:
        return (15.0 + lx * c - (-ly) * s, 12.0 + lx * s + (-ly) * c)

    def box_poly(cx: float, cy: float, w: float, h: float) -> tuple[tuple[float, float], ...]:
        return tuple(
            place_bot(cx + dx, cy + dy)
            for dx, dy in ((-w / 2, -h / 2), (w / 2, -h / 2), (w / 2, h / 2), (-w / 2, h / 2))
        )

    b_bot = BoardGeometry(
        name="bot_mir",
        stackup=[
            StackupLayer("Top", 0, "copper", 35e-6),
            StackupLayer("D1", 1, "dielectric", 1.5e-3, material="FR4"),
            StackupLayer("Bot", 2, "copper", 35e-6),
        ],
        outline=BoardOutline(((0, 0), (30, 0), (30, 30), (0, 30))),
        components=[Component("U9", "u9", "Bot", 15.0, 12.0, ang)],
        pads=[
            Pad(
                "U9",
                "1",
                "N1",
                "Bot",
                *place_bot(-1.2, -0.4),
                0.6,
                0.5,
                copper_polygons=(CopperPolygon("N1", "Bot", box_poly(-1.2, -0.4, 0.6, 0.5)),),
            ),
            Pad(
                "U9",
                "2",
                "N2",
                "Bot",
                *place_bot(0.8, 0.7),
                0.8,
                0.4,
                copper_polygons=(CopperPolygon("N2", "Bot", box_poly(0.8, 0.7, 0.8, 0.4)),),
            ),
        ],
    )
    feet = (
        StepFoot(1, 0.0, shapely.box(-1.5, -0.65, -0.9, -0.15), is_coplanar_lowest=True),
        StepFoot(2, 0.0, shapely.box(0.4, 0.5, 1.2, 0.9), is_coplanar_lowest=True),
    )
    sug = suggest_step_alignment_and_selection(b_bot, "U9", feet, bond_thickness_mm=0.05)
    assert sug.is_bottom is True and sug.placement.mirror_y is True
    assert sug.draft_selection.solid_pins == ((1, "1"), (2, "2"))

    for bad_vf in (-1e-6, 0.5, 0.8, float("nan")):
        with pytest.raises(ValueError, match="void_fraction"):
            Bond("solder", 50.0, 50.0, void_fraction=bad_vf).effective_specific_m2k_w()

    # 3-pad non-isothermal heat splitting energy conservation
    r_spec = 2.5e-6
    g_pads = [
        ("1", shapely.box(0.0, 0.0, 0.5, 0.6), 0.3),
        ("2", shapely.box(1.0, 0.0, 1.7, 1.0), 0.7),
        ("3", shapely.box(2.0, 0.0, 3.5, 1.0), 1.5),
    ]
    patches = tuple(
        PadContactPatch(pin, geom, area, area * 1e-6 / r_spec, r_spec / (area * 1e-6), r_spec)
        for pin, geom, area in g_pads
    )
    iface = StepContactInterface(
        refdes="U3",
        layer="Top",
        region=shapely.union_all([g for _, g, _ in g_pads]),
        resistance_k_w=r_spec / 2.5e-6,
        power_w=5.0,
        pad_patches=patches,
        total_specific_m2k_w=r_spec,
    )
    x_g = np.array([0.5, 1.5, 2.5, 3.5])
    y_g = np.array([0.5])
    srcs = iface.to_per_pad_heat_sources(
        ["Top"], x_g, y_g, 1.0, 1.0, pad_temps_c={"1": 32.0, "2": 31.0, "3": 30.0}
    )
    sim = solve_thermal_25d(
        [ThermalLayerSpec("Top", 35e-6, 1.0)],
        x_g,
        y_g,
        1.0,
        1.0,
        heat_sources=list(srcs),
        materials=ThermalMaterialProps(include_radiation=False),
    )
    assert abs(sim.heat_balance_error_w) < 1e-9


@pytest.fixture(scope="module")
def challenger_bridge():
    with local_client_scope(enabled=True):
        server = BridgeServer("127.0.0.1", 0, quiet=True)
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
        thread.start()
        host, port = server.server_address
        base_url = f"http://{host}:{port}"
        try:
            st, insp = _http_post_json(base_url, "/api/v1/inspect", {"sample": "builtin"})
            assert st == 200 and insp["ok"] is True
            yield base_url, insp["board_token"]
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5.0)


@pytest.mark.integration
def test_bridge_via_3d_json_string_keys_port_excitations(challenger_bridge):
    """Regression: JSON object keys for port_currents_a / port_voltages_v are strings.

    POST /api/v1/study/via-3d forwards JSON-decoded Mapping[str, float] directly into
    via_fem_3d._normalize_port_excitations, which expects integer layer indices and
    rejects string keys like {"0": 1.0, "1": -1.0} with HTTP 400.
    """
    base_url, token = challenger_bridge
    st_cur, resp_cur = _http_post_json(
        base_url,
        "/api/v1/study/via-3d",
        {
            "board_token": token,
            "via_index": 17,
            "net": "$1N2054",
            "assume_nominal_copper": True,
            "port_currents_a": {"0": 1.0, "1": -1.0},
            "levels": [1],
        },
    )
    assert st_cur == 200, resp_cur
    assert resp_cur["ok"] is True

    st_vol, resp_vol = _http_post_json(
        base_url,
        "/api/v1/study/via-3d",
        {
            "board_token": token,
            "via_index": 17,
            "net": "$1N2054",
            "assume_nominal_copper": True,
            "port_voltages_v": {"0": 0.01, "1": 0.0},
            "levels": [1],
        },
    )
    assert st_vol == 200, resp_vol
    assert resp_vol["ok"] is True


@pytest.mark.integration
def test_bridge_step_contact_solid_pins_validation_no_500(challenger_bridge):
    """Regression: malformed or dict solid_pins must not cause HTTP 500 IndexError/KeyError.

    POST /api/v1/study/step-contact passes solid_pins directly to
    power_service.run_power_step_contact_on_board, which raises unhandled IndexError/KeyError
    (HTTP 500) on dict {"1": "1"}, string "1=1", or incomplete object [{"solid_id": 1}].
    """
    base_url, token = challenger_bridge
    pre_faces = [
        {"solid_id": 1, "z_mm": 0.0, "box_mm": [-1.15, -0.35, -0.55, 0.35]},
        {"solid_id": 2, "z_mm": 0.0, "box_mm": [0.45, -0.35, 1.05, 0.35]},
    ]
    for bad_sp in ({"1": "1"}, "1=1", [{"solid_id": 1}]):
        st, resp = _http_post_json(
            base_url,
            "/api/v1/study/step-contact",
            {
                "board_token": token,
                "refdes": "LED1",
                "pre_extracted_faces": pre_faces,
                "solid_pins": bad_sp,
            },
        )
        assert st < 500, (bad_sp, st, resp)
        if bad_sp == {"1": "1"}:
            # Either cleanly supported (200) or rejected as client error (400), never 500
            assert st in (200, 400)
        else:
            assert st == 400 and resp["ok"] is False
