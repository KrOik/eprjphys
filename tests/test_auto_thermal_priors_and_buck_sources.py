"""Regression tests for default unconfirmed thermal priors, Buck inductor/sense roles,
coupled electro-thermal scope contracts, decoupling return anchoring, and Schur ROI necks.
"""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path

from shapely.geometry import box

from eprjphys.adapters import load_board
from eprjphys.core.intent import draft_power_intent_from_board
from eprjphys.core.ir import BoardGeometry, Component, CopperPolygon, Pad, StackupLayer, Via
from eprjphys.core.net_classification import supply_voltage_prior
from eprjphys.core.pinout import PinRecord
from eprjphys.core.topology_parts import _role
from eprjphys.orchestration.analysis import run_board_analysis
from eprjphys.orchestration.summaries import bundle_to_compact_dict
from eprjphys.server import thermal_study as ts
from eprjphys.server.thermal_inputs import _enabled_sources
from eprjphys.solvers.dc_ir_25d import solve_dc_ir_from_board
from eprjphys.solvers.dc_types import TerminalSpec


def _add_comp(
    board: BoardGeometry,
    ref: str,
    value: str,
    contacts: list[tuple[str, str, float, float]],
    *,
    footprint: str = "",
) -> None:
    board.components.append(
        Component(
            ref,
            ref,
            "TopLayer",
            contacts[0][2],
            contacts[0][3],
            value=value,
            footprint_name=footprint,
            pin_functions={str(i): fn for i, (fn, _, _, _) in enumerate(contacts, 1)},
        )
    )
    for i, (_, net, x, y) in enumerate(contacts, 1):
        board.pads.append(Pad(ref, str(i), net, "TopLayer", x, y, 0.8, 0.8))


def test_tier_hierarchy_and_auto_enabled_unconfirmed_heat_sources() -> None:
    """Zero-manual-input thermal catalog auto-enables unconfirmed priors with tier separation."""
    # 1. Built-in demo preserves exact 4 mA teaching point (13.2 mW + 7 mW), unconfirmed
    demo_path = Path("src/eprjphys/demo/eprjphys_demo.epro2")
    demo_board = load_board(demo_path)
    demo_cat = ts.thermal_catalog(demo_board)
    demo_sources = {s["refdes"]: s for s in _enabled_sources(demo_cat, None)}
    assert set(demo_sources) == {"U1", "LDO1"}
    assert abs(demo_sources["U1"]["dissipation_w"] - 0.0132) < 1e-6
    assert abs(demo_sources["LDO1"]["dissipation_w"] - 0.0070) < 1e-6
    assert all(s["power_confirmed"] is False for s in demo_sources.values())

    # 2. Non-demo multi-rail MCU + LDO + pass-through MOSFET/shunt/inductor
    mcu_board = BoardGeometry(
        "mcu_board",
        stackup=[StackupLayer("TopLayer", 1, "copper", 35e-6)],
        polygons=[CopperPolygon("GND", "TopLayer", ((0, 0), (30, 0), (30, 20), (0, 20)))],
    )
    _add_comp(
        mcu_board,
        "U1",
        "STM32G431CBT6",
        [
            ("VDD", "3V3", 10.0, 10.0),
            ("VDDA", "3V3A", 11.0, 10.0),
            ("VBAT", "VBAT", 12.0, 10.0),
            ("VSS", "GND", 10.0, 12.0),
        ],
        footprint="LQFP-48_L7.0-W7.0",
    )
    _add_comp(
        mcu_board,
        "U2",
        "AMS1117-3.3",
        [("VIN", "+5V", 4.0, 10.0), ("VOUT", "3V3", 5.0, 10.0), ("GND", "GND", 4.0, 12.0)],
        footprint="SOT-223",
    )
    _add_comp(
        mcu_board,
        "Q1",
        "AO3400A",
        [("D", "+24V", 20.0, 10.0), ("S", "PHASE_U", 21.0, 10.0), ("G", "DRV_U", 20.0, 12.0)],
        footprint="SOT-23",
    )
    _add_comp(
        mcu_board,
        "R1",
        "5mR",
        [("1", "PHASE_U", 24.0, 10.0), ("2", "GND", 25.0, 10.0)],
        footprint="R1206",
    )
    cat_mcu = ts.thermal_catalog(mcu_board)
    rows_mcu = {r["ref"]: r for r in cat_mcu["components"]}
    assert rows_mcu["U1"]["auto_enable_heat"] is True
    assert rows_mcu["U1"]["power_confirmed"] is False
    assert 0.05 <= rows_mcu["U1"]["estimated_dissipation_w"] <= 0.20
    # Upstream LDO gets self-loss from downstream load draw
    assert rows_mcu["U2"]["auto_enable_heat"] is True
    assert rows_mcu["U2"]["estimated_dissipation_w"] > 0.02
    # Pass-through MOSFET and shunt remain unestimated & disabled when load current is unknown
    assert rows_mcu["Q1"]["estimated_dissipation_w"] is None
    assert rows_mcu["Q1"]["auto_enable_heat"] is False
    assert rows_mcu["R1"]["estimated_dissipation_w"] is None
    assert rows_mcu["R1"]["auto_enable_heat"] is False

    # 3. High-power Application SoC (RK3588, FCBGA-1088) must sit far above STM32F103
    soc_board = replace(
        mcu_board,
        components=[
            Component(
                "U100",
                "U100",
                "TopLayer",
                15.0,
                10.0,
                value="RK3588",
                footprint_name="FCBGA-1088_L23.0-W23.0",
                pin_functions={"1": "VDD_CPU_BIG0_S0", "2": "VDD_GPU_S0", "3": "VSS"},
            )
        ],
        pads=[
            Pad("U100", "1", "VDD_CPU_BIG0_S0", "TopLayer", 14.0, 10.0, 0.4, 0.4),
            Pad("U100", "2", "VDD_GPU_S0", "TopLayer", 15.0, 10.0, 0.4, 0.4),
            Pad("U100", "3", "GND", "TopLayer", 16.0, 10.0, 0.4, 0.4),
        ],
    )
    cat_soc = ts.thermal_catalog(soc_board)
    soc_row = cat_soc["components"][0]
    assert soc_row["family"] == "FCBGA-1088"
    assert soc_row["auto_enable_heat"] is True
    assert soc_row["power_confirmed"] is False
    assert soc_row["estimated_dissipation_w"] >= 3.0
    assert soc_row["estimated_dissipation_w"] > 15.0 * rows_mcu["U1"]["estimated_dissipation_w"]


def test_buck_u_prefixed_inductor_and_kelvin_sense_exclusion() -> None:
    """2-terminal U*/PL* inductors beat PMIC remote VOUT/FB sense pins as rail sources."""
    two_pins = (PinRecord("U8", "1", net="SW"), PinRecord("U8", "2", net="VDD_CPU_BIG0_S0"))
    eight_pins = tuple(PinRecord("U8", str(i), net=f"N{i}") for i in range(8))
    assert _role("U8", two_pins, "IND-SMD") == "inductor_bead"
    assert _role("U8", two_pins, "240nH") == "inductor_bead"
    assert _role("U8", eight_pins, "IND-SMD") != "inductor_bead"
    assert _role("U8", two_pins, "SN74LVC1G08NH") != "inductor_bead"

    assert supply_voltage_prior("VDD_CPU_BIG0_S0") == 0.85
    assert supply_voltage_prior("VDD2_DDR_S3") == 1.1
    assert supply_voltage_prior("VDD_CPU_CLK") is None

    board = BoardGeometry("buck_sense")
    _add_comp(board, "J1", "USB_IN", [("VBUS", "5V", 1.0, 5.0), ("GND", "GND", 1.0, 7.0)])
    _add_comp(
        board,
        "U7",
        "RK860-2",
        [
            ("VIN", "5V", 5.0, 5.0),
            ("SW", "SW_CPU", 6.0, 5.0),
            ("VOUT", "VDD_CPU_BIG0_S0", 6.0, 6.0),
            ("GND", "GND", 5.0, 7.0),
        ],
    )
    _add_comp(
        board,
        "U8",
        "240nH",
        [("1", "SW_CPU", 9.0, 5.0), ("2", "VDD_CPU_BIG0_S0", 11.0, 5.0)],
        footprint="IND_SMD",
    )
    _add_comp(
        board,
        "U139",
        "RK3588",
        [("VDD_CPU", "VDD_CPU_BIG0_S0", 18.0, 5.0), ("VSS", "GND", 18.0, 7.0)],
        footprint="FCBGA-1088",
    )

    intent = draft_power_intent_from_board(board)
    rail = intent.get_rail("VDD_CPU_BIG0_S0")
    assert rail is not None
    assert rail.source_refs == ["U8"]
    assert rail.load_refs == ["U139"]
    assert rail.nominal_voltage_v == 0.85
    assert rail.voltage_inferred is True


def test_coupled_scope_contract_and_same_rail_decap_return_anchoring() -> None:
    """Coupled rail solve reports copper_joule_only and anchors ungrounded FETs."""
    board = BoardGeometry(
        "half_bridge_pgnd",
        stackup=[
            StackupLayer("TopLayer", 1, "copper", 35e-6),
            StackupLayer("Core", 2, "dielectric", 1.5e-3),
            StackupLayer("BottomLayer", 3, "copper", 35e-6),
        ],
        polygons=[
            CopperPolygon("DCBUS", "TopLayer", ((0, 0), (25, 0), (25, 6), (0, 6))),
            CopperPolygon("PGND", "BottomLayer", ((0, 0), (25, 0), (25, 10), (0, 10))),
            CopperPolygon("GND", "TopLayer", ((0, 11), (5, 11), (5, 13), (0, 13))),
        ],
        vias=[
            Via("PGND", 3.0, 8.0, 0.3, 0.6, "TopLayer", "BottomLayer"),
            Via("PGND", 21.0, 8.0, 0.3, 0.6, "TopLayer", "BottomLayer"),
        ],
    )
    # High-side MOSFETs Q1 (input switch) and Q5 (phase high-side) have no ground pins
    _add_comp(board, "Q1", "NMOS", [("S", "VIN", 1.0, 3.0), ("D", "DCBUS", 3.0, 3.0)])
    _add_comp(board, "Q5", "NMOS", [("D", "DCBUS", 21.0, 3.0), ("S", "SW_U", 23.0, 3.0)])
    # Input & bus decoupling capacitors bridge DCBUS <-> PGND near Q1 and Q5
    _add_comp(board, "C1", "10uF", [("1", "DCBUS", 3.0, 5.0), ("2", "PGND", 3.0, 8.0)])
    _add_comp(board, "C2", "10uF", [("1", "DCBUS", 21.0, 5.0), ("2", "PGND", 21.0, 8.0)])

    bundle = run_board_analysis(
        board,
        net="DCBUS",
        current_a=4.0,
        source_refs=["Q1"],
        sink_refs=["Q5"],
        coupled=True,
        include_loop_gnd=True,
        skip_return_path=True,
        dx_mm=0.5,
    )
    assert bundle.loop_ir_result is not None
    assert bundle.loop_ir_result.gnd_net == "PGND"
    assert bundle.loop_ir_result.gnd_result.effective_resistance_ohm < 0.02

    compact = bundle_to_compact_dict(bundle)
    et = compact["electro_thermal"]
    assert et["thermal_scope"] == "copper_joule_only"
    assert et["converged"] is True
    assert bundle.precheck["is_copper_stress"] is False

    demo_path = Path("src/eprjphys/demo/eprjphys_demo.epro2")
    demo_board = load_board(demo_path)
    from eprjphys.orchestration.intent_io import load_or_draft_intent

    demo_intent, _ = load_or_draft_intent(
        demo_board,
        board_path=demo_path,
        intent_path=demo_path.with_name("power-intent.yaml"),
    )
    demo_bundle = run_board_analysis(
        demo_board,
        intent=demo_intent,
        net="3V3",
        coupled=True,
        skip_return_path=True,
        device_powers_w={"U1": 0.1},
    )
    demo_et = bundle_to_compact_dict(demo_bundle)["electro_thermal"]
    assert demo_et["thermal_scope"] == "board_with_devices"
    assert demo_bundle.precheck["is_copper_stress"] is True


def test_schur_roi_covers_subgrid_narrow_neck() -> None:
    """Coarse 0.5 mm solve + 0.1 mm Schur ROI matches full 0.1 mm within 2% on a 0.2 mm neck."""
    copper = [box(0, 0, 14, 6), box(14, 3.1, 16, 3.3), box(16, 0, 30, 6)]
    board = BoardGeometry(
        "neck",
        polygons=[CopperPolygon("N", "T", tuple(p.exterior.coords)) for p in copper],
        stackup=[StackupLayer("T", 1, "copper", 35e-6)],
    )
    srcs = [TerminalSpec("P", "T", box(0, 0, 0.5, 6), voltage_v=1.0)]
    snks = [TerminalSpec("Q", "T", box(29.5, 0, 30, 6), current_a=1.0)]
    ref = solve_dc_ir_from_board(
        board, "N", srcs, snks, dx_mm=0.1, dy_mm=0.1, grid_origin_mm=(0, 0)
    )
    schur = solve_dc_ir_from_board(
        board,
        "N",
        srcs,
        snks,
        dx_mm=0.5,
        dy_mm=0.5,
        grid_origin_mm=(0, 0),
        refine_hotspots=True,
        roi_dx_mm=0.1,
        roi_bc_mode="schur",
    )
    rel_err = abs(schur.max_ir_drop_v / ref.max_ir_drop_v - 1.0)
    assert rel_err < 0.02
    assert schur.balance.passed
