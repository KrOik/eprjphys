"""Input validation and physical invariant regression tests for 3D voxel multiphysics.

Covers:
1. Heat sources: nonexistent refdes, partial match, duplicate refdes/entries,
   missing/NaN/out-of-bounds coords, negative/NaN/Inf power, valid 0.0 W,
   bottom-layer component mapping (iz=0), and opt-in demo_synthetic marking.
2. Ports & nets: missing source/sink, co-located ports, cross-net ports,
   open-circuit ports, wrong-layer / no-copper ports, coarse-grid shorting
   across adjacent distinct nets, and auto_exploratory port provenance.
3. Bundle vs direct-call fidelity: no silent clamping of nx/ny/n_steps or
   dropping of parameters; requested_params == applied_params.
4. Grid refinement physical source preservation & GCI comparability guard.
5. all_passed truthfulness on non-convergence, empty samples, and partial failure.
"""

from __future__ import annotations

import math
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from eprjphys.adapters import load_board
from eprjphys.core.ir import (
    BoardGeometry,
    BoardOutline,
    Component,
    CopperPolygon,
    NetInfo,
    Pad,
    StackupLayer,
    TraceSegment,
)
from eprjphys.services.board_3d_multiphysics_bundle import run_board_3d_multiphysics_bundle
from eprjphys.services.board_regression_harness import run_public_fixture_regression_harness
from eprjphys.services.board_thermal_redesign_advisor import run_board_thermal_redesign_advisor
from eprjphys.services.board_voxel_3d_case import (
    InputValidationError,
    MemoryBudgetExceededError,
)
from eprjphys.services.board_voxel_3d_electrothermal import solve_board_voxel_3d_electrothermal
from eprjphys.services.board_voxel_3d_grid_convergence import run_board_voxel_3d_grid_convergence
from eprjphys.services.board_voxel_3d_mesh import solve_board_voxel_3d_thermal

DAPLINK_BOARD = "tests/fixtures/public/tutorial_demo/daplink_sanitized.epro2"
MINI_2LAYER_BOARD = "tests/fixtures/public/mini_2layer.epro2"
MINI_4LAYER_BOARD = "tests/fixtures/public/mini_4layer.eprj3"


def _make_two_net_kicad_board(
    tmp_path: Path,
    *,
    gap_mm: float = 3.0,
    disconnected_vcc: bool = False,
    with_bottom_component: bool = False,
) -> Path:
    """Create a minimal deterministic KiCad PCB with two distinct nets."""
    y_vcc = 5.0
    y_gnd = y_vcc + 1.0 + gap_mm  # 1.0 mm trace width -> center-to-center distance
    vcc_traces = (
        '  (segment (start 2 5) (end 7 5) (width 1.0) (layer "F.Cu") (net 1))\n'
        '  (segment (start 13 5) (end 18 5) (width 1.0) (layer "F.Cu") (net 1))\n'
        if disconnected_vcc
        else '  (segment (start 2 5) (end 18 5) (width 1.0) (layer "F.Cu") (net 1))\n'
    )
    bot_comp = (
        '  (footprint "Resistor_SMD:R_0603" (layer "B.Cu") (at 10 12)\n'
        '    (fp_text reference "U_BOT" (at 0 -1) (layer "B.SilkS"))\n'
        '    (pad "1" smd rect (at 0 0) (size 1.0 1.0) (layers "B.Cu") (net 2 "GND"))\n'
        '  )\n'
        if with_bottom_component
        else ""
    )
    src = f"""(kicad_pcb (version 20240108) (generator pcbnew)
  (general (thickness 1.6))
  (layers
    (0 "F.Cu" signal)
    (31 "B.Cu" signal)
    (44 "Edge.Cuts" user)
  )
  (net 0 "")
  (net 1 "VCC")
  (net 2 "GND")
  (gr_rect (start 0 0) (end 20 16) (layer "Edge.Cuts") (width 0.1))
{vcc_traces}  (segment (start 2 {y_gnd:.3f}) (end 18 {y_gnd:.3f}) (width 1.0) (layer "F.Cu") (net 2))
  (footprint "Resistor_SMD:R_0603" (layer "F.Cu") (at 4 5)
    (fp_text reference "U1" (at 0 -1) (layer "F.SilkS"))
    (pad "1" smd rect (at 0 0) (size 1.0 1.0) (layers "F.Cu") (net 1 "VCC"))
  )
  (footprint "Resistor_SMD:R_0603" (layer "F.Cu") (at 16 5)
    (fp_text reference "U2" (at 0 -1) (layer "F.SilkS"))
    (pad "1" smd rect (at 0 0) (size 1.0 1.0) (layers "F.Cu") (net 1 "VCC"))
  )
{bot_comp})
"""
    path = tmp_path / "two_net_test.kicad_pcb"
    path.write_text(src, encoding="utf-8")
    return path


def _make_in_memory_board(
    *,
    components: list[Component] | None = None,
    traces: list[TraceSegment] | None = None,
    polygons: list[CopperPolygon] | None = None,
    pads: list[Pad] | None = None,
    top_first: bool = True,
) -> BoardGeometry:
    """Build an in-memory BoardGeometry for strict validation edge cases."""
    stackup = (
        [
            StackupLayer(name="TopLayer", index=1, kind="copper", thickness_m=35e-6),
            StackupLayer(name="FR4_1", index=2, kind="dielectric", thickness_m=1.53e-3, material="FR4"),
            StackupLayer(name="BottomLayer", index=3, kind="copper", thickness_m=35e-6),
        ]
        if top_first
        else [
            StackupLayer(name="BottomLayer", index=1, kind="copper", thickness_m=35e-6),
            StackupLayer(name="FR4_1", index=2, kind="dielectric", thickness_m=1.53e-3, material="FR4"),
            StackupLayer(name="TopLayer", index=3, kind="copper", thickness_m=35e-6),
        ]
    )
    return BoardGeometry(
        name="synthetic_unit_board",
        source_eda="jlc-eprj3",
        stackup=stackup,
        nets={"VCC": NetInfo(name="VCC", is_power=True), "GND": NetInfo(name="GND", is_ground=True)},
        outline=BoardOutline(exterior_mm=((0.0, 0.0), (20.0, 0.0), (20.0, 16.0), (0.0, 16.0))),
        components=components or [],
        traces=traces or [],
        polygons=polygons or [],
        pads=pads or [],
    )


def _assert_validation_error(exc_info: pytest.ExceptionInfo[ValueError], expected_code: str | None = None) -> None:
    assert isinstance(exc_info.value, InputValidationError)
    if expected_code is not None:
        assert exc_info.value.error_code == expected_code


# ---------------------------------------------------------------------------
# 1. Heat Source Counterexamples
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("powers", "expected_code"),
    [
        ({"NONEXISTENT_REF": 1.5}, "UNMAPPED_COMPONENT"),
        ({"U": 1.5}, "UNMAPPED_COMPONENT"),  # partial match for U1/U2/U3 must fail
        ({"U1": -0.5}, "INVALID_POWER_VALUE"),
        ({"U1": float("nan")}, "INVALID_POWER_VALUE"),
        ({"U1": float("inf")}, "INVALID_POWER_VALUE"),
    ],
)
def test_r1_heat_source_invalid_inputs_raise_explicitly(
    powers: dict[str, float], expected_code: str
) -> None:
    """Explicit invalid heat sources must raise InputValidationError (never 3W fallback)."""
    with pytest.raises(ValueError) as exc_info:
        solve_board_voxel_3d_thermal(DAPLINK_BOARD, nx=12, ny=12, component_powers_w=powers)
    _assert_validation_error(exc_info, expected_code)


def test_r1_heat_source_duplicate_component_on_board_rejected() -> None:
    """Duplicate component refdes on a board must be rejected when targeted."""
    board = _make_in_memory_board(
        components=[
            Component(refdes="U1", component_id="c1", layer="TopLayer", x_mm=6.0, y_mm=8.0),
            Component(refdes="U1", component_id="c2", layer="TopLayer", x_mm=14.0, y_mm=8.0),
        ]
    )
    with pytest.raises(ValueError) as exc_info:
        solve_board_voxel_3d_thermal(board, nx=12, ny=12, component_powers_w={"U1": 1.0})
    _assert_validation_error(exc_info, "DUPLICATE_COMPONENT")


def test_r1_heat_source_duplicate_entries_in_heat_sources_rejected() -> None:
    """Duplicate component entries in heat_sources list must raise InputValidationError."""
    with pytest.raises(ValueError) as exc_info:
        solve_board_voxel_3d_thermal(
            DAPLINK_BOARD,
            nx=12,
            ny=12,
            heat_sources=[
                {"id": "U1", "provenance": "explicit_component", "refdes": "U1", "power_w": 0.5},
                {"id": "U1", "provenance": "explicit_component", "refdes": "U1", "power_w": 0.5},
            ],
        )
    _assert_validation_error(exc_info, "DUPLICATE_COMPONENT")


@pytest.mark.parametrize(
    ("x_mm", "y_mm"),
    [
        (float("nan"), 8.0),
        (10.0, float("inf")),
        (50.0, 8.0),   # outside [0, 20] x [0, 16]
        (-5.0, 8.0),   # outside [0, 20] x [0, 16]
    ],
)
def test_r1_heat_source_missing_or_out_of_bounds_coords_rejected(
    x_mm: float, y_mm: float
) -> None:
    """Components with non-finite or out-of-bounds coordinates must fail loudly."""
    board = _make_in_memory_board(
        components=[
            Component(refdes="U1", component_id="c1", layer="TopLayer", x_mm=x_mm, y_mm=y_mm)
        ]
    )
    with pytest.raises(ValueError) as exc_info:
        solve_board_voxel_3d_thermal(board, nx=12, ny=12, component_powers_w={"U1": 1.0})
    _assert_validation_error(exc_info, "OUT_OF_BOUNDS_COMPONENT")


def test_r1_heat_source_valid_zero_power_preserves_zero_without_fallback() -> None:
    """Valid 0.0 W on an existing component must produce 0 K rise, NOT 3.0 W fallback."""
    res = solve_board_voxel_3d_thermal(
        DAPLINK_BOARD, nx=12, ny=12, t_amb_c=25.0, component_powers_w={"U1": 0.0}
    )
    assert res["mapped_components"] == ["U1"]
    assert res["total_power_w"] == pytest.approx(0.0, abs=1e-15)
    assert res["t_max_voxel_c"] == pytest.approx(25.0, abs=1e-12)
    assert res["energy_err_rel"] == pytest.approx(0.0, abs=1e-15)
    assert res["provenance"]["conservation"]["passed"] is True
    assert res.get("source_mode") != "demo_synthetic"


def test_r1_heat_source_bottom_layer_maps_to_bottom_face_iz_zero(tmp_path: Path) -> None:
    """BottomLayer and B.Cu components must map to iz=0 (bottom face), never top."""
    # 1. Real 4-layer JLC fixture: J1 is on BottomLayer
    res_jlc = solve_board_voxel_3d_thermal(
        MINI_4LAYER_BOARD, nx=16, ny=16, component_powers_w={"J1": 2.0}
    )
    assert res_jlc["mapped_components"] == ["J1"]
    assert res_jlc["peak_voxel"][2] == 0

    # 2. Synthetic KiCad fixture: U_BOT is on B.Cu
    kicad_path = _make_two_net_kicad_board(tmp_path, with_bottom_component=True)
    res_kicad = solve_board_voxel_3d_thermal(
        kicad_path, nx=16, ny=16, component_powers_w={"U_BOT": 2.0}
    )
    assert res_kicad["mapped_components"] == ["U_BOT"]
    assert res_kicad["peak_voxel"][2] == 0


def test_r1_demo_synthetic_opt_in_is_explicitly_marked() -> None:
    """Opt-in demo_synthetic mode must tag source_mode, screen_only, and warning."""
    res = solve_board_voxel_3d_thermal(
        DAPLINK_BOARD, nx=12, ny=12, power_w=2.5, demo_synthetic=True
    )
    assert res["source_mode"] == "demo_synthetic"
    assert res["provenance"]["confidence_level"] == "screen_only"
    assert "demo_synthetic_source" in res.get("warnings", [])
    assert res["case_spec"]["heat_sources"][0]["provenance"] == "demo_synthetic"


# ---------------------------------------------------------------------------
# 2. Port & Net Counterexamples
# ---------------------------------------------------------------------------


def test_r1_ports_missing_source_or_sink_rejected(tmp_path: Path) -> None:
    """Empty ports list or missing source/sink must raise InputValidationError."""
    board_path = _make_two_net_kicad_board(tmp_path)
    for bad_ports in (
        [],
        [{"kind": "source", "net": "VCC", "layer": "F.Cu", "x_mm": 3.0, "y_mm": -5.0}],
        [{"kind": "sink", "net": "VCC", "layer": "F.Cu", "x_mm": 17.0, "y_mm": -5.0}],
    ):
        with pytest.raises(ValueError) as exc_info:
            solve_board_voxel_3d_electrothermal(board_path, nx=12, ny=12, ports=bad_ports)
        _assert_validation_error(exc_info, "MISSING_PORT")


def test_r1_ports_colocated_rejected(tmp_path: Path) -> None:
    """Co-located source and sink ports on same net/layer must be rejected."""
    board_path = _make_two_net_kicad_board(tmp_path)
    ports = [
        {"kind": "source", "net": "VCC", "layer": "F.Cu", "x_mm": 10.0, "y_mm": -5.0},
        {"kind": "sink", "net": "VCC", "layer": "F.Cu", "x_mm": 10.05, "y_mm": -5.0},
    ]
    with pytest.raises(ValueError) as exc_info:
        solve_board_voxel_3d_electrothermal(board_path, nx=12, ny=12, ports=ports)
    _assert_validation_error(exc_info, "COLOCATED_PORTS")


def test_r1_ports_cross_net_rejected(tmp_path: Path) -> None:
    """Source and sink ports belonging to different nets must raise CROSS_NET_PORTS."""
    board_path = _make_two_net_kicad_board(tmp_path, gap_mm=3.0)
    ports = [
        {"kind": "source", "net": "VCC", "layer": "F.Cu", "x_mm": 3.0, "y_mm": -5.0},
        {"kind": "sink", "net": "GND", "layer": "F.Cu", "x_mm": 17.0, "y_mm": -9.0},
    ]
    with pytest.raises(ValueError) as exc_info:
        solve_board_voxel_3d_electrothermal(board_path, nx=12, ny=12, ports=ports)
    _assert_validation_error(exc_info, "CROSS_NET_PORTS")


def test_r1_ports_open_circuit_rejected_not_solved_across_fr4(tmp_path: Path) -> None:
    """Disconnected copper islands on same net must raise OPEN_CIRCUIT_PORTS."""
    board_path = _make_two_net_kicad_board(tmp_path, disconnected_vcc=True)
    ports = [
        {"kind": "source", "net": "VCC", "layer": "F.Cu", "x_mm": 3.0, "y_mm": -5.0},
        {"kind": "sink", "net": "VCC", "layer": "F.Cu", "x_mm": 17.0, "y_mm": -5.0},
    ]
    with pytest.raises(ValueError) as exc_info:
        solve_board_voxel_3d_electrothermal(board_path, nx=16, ny=12, ports=ports)
    _assert_validation_error(exc_info, "OPEN_CIRCUIT_PORTS")


def test_r1_ports_wrong_layer_or_no_copper_rejected(tmp_path: Path) -> None:
    """Ports on nonexistent layer or copper-free layer for that net must fail."""
    board_path = _make_two_net_kicad_board(tmp_path)
    # 1. Invalid layer name
    with pytest.raises(ValueError) as exc_info_1:
        solve_board_voxel_3d_electrothermal(
            board_path,
            nx=12,
            ny=12,
            ports=[
                {"kind": "source", "net": "VCC", "layer": "Inner99", "x_mm": 3.0, "y_mm": -5.0},
                {"kind": "sink", "net": "VCC", "layer": "F.Cu", "x_mm": 17.0, "y_mm": -5.0},
            ],
        )
    _assert_validation_error(exc_info_1, "INVALID_LAYER")

    # 2. Valid layer B.Cu, but VCC has NO copper on B.Cu
    with pytest.raises(ValueError) as exc_info_2:
        solve_board_voxel_3d_electrothermal(
            board_path,
            nx=12,
            ny=12,
            ports=[
                {"kind": "source", "net": "VCC", "layer": "B.Cu", "x_mm": 3.0, "y_mm": -5.0},
                {"kind": "sink", "net": "VCC", "layer": "F.Cu", "x_mm": 17.0, "y_mm": -5.0},
            ],
        )
    _assert_validation_error(exc_info_2, "WRONG_LAYER_OR_NO_COPPER")


def test_r1_coarse_grid_does_not_short_adjacent_distinct_nets() -> None:
    """Two close distinct nets must remain electrically isolated on a coarse grid.

    Case A: Two parallel 1 mm traces on TopLayer (VCC and GND) separated by a
    1.5 mm gap on a 20 mm x 16 mm board at nx=8, ny=8 (dy=2.0 mm). They occupy
    adjacent voxel rows; inter-net faces must use dielectric conductance so
    current in VCC never shunts into GND (resistance matches single-trace R).
    Case B: When two nets are within 0.2 mm and collide inside the same coarse
    voxel, the solver must record multi-net conflict / raise collision error
    instead of silently shorting VCC and GND.
    """
    ports = [
        {"kind": "source", "net": "VCC", "layer": "TopLayer", "x_mm": 2.0, "y_mm": 5.0},
        {"kind": "sink", "net": "VCC", "layer": "TopLayer", "x_mm": 18.0, "y_mm": 5.0},
    ]

    # Reference: single VCC trace alone
    board_single = _make_in_memory_board(
        traces=[TraceSegment(net="VCC", layer="TopLayer", start_mm=(1.0, 5.0), end_mm=(19.0, 5.0), width_mm=1.0)]
    )
    res_single = solve_board_voxel_3d_electrothermal(
        board_single, nx=8, ny=8, current_a=1.0, tcr_cu_per_k=0.0, ports=ports
    )

    # Adjacent distinct net GND in neighboring voxel row (y=7.0 -> iy=3, VCC at y=5.0 -> iy=2)
    board_adj = _make_in_memory_board(
        traces=[
            TraceSegment(net="VCC", layer="TopLayer", start_mm=(1.0, 5.0), end_mm=(19.0, 5.0), width_mm=1.0),
            TraceSegment(net="GND", layer="TopLayer", start_mm=(1.0, 7.0), end_mm=(19.0, 7.0), width_mm=1.0),
        ]
    )
    res_adj = solve_board_voxel_3d_electrothermal(
        board_adj, nx=8, ny=8, current_a=1.0, tcr_cu_per_k=0.0, ports=ports
    )
    assert res_adj["r_cold_ohm"] == pytest.approx(res_single["r_cold_ohm"], rel=1e-6)

    # Same-voxel collision: GND at y=5.2 mm falls in exact same coarse voxel row as VCC at y=5.0 mm
    board_collide = _make_in_memory_board(
        traces=[
            TraceSegment(net="VCC", layer="TopLayer", start_mm=(1.0, 5.0), end_mm=(19.0, 5.0), width_mm=0.5),
            TraceSegment(net="GND", layer="TopLayer", start_mm=(1.0, 5.2), end_mm=(19.0, 5.2), width_mm=0.5),
        ]
    )
    with pytest.raises(ValueError) as exc_info:
        solve_board_voxel_3d_electrothermal(
            board_collide, nx=8, ny=8, current_a=1.0, ports=ports
        )
    _assert_validation_error(exc_info, "COARSE_GRID_NET_COLLISION")


def test_r1_auto_selected_ports_marked_exploratory_never_verified() -> None:
    """Auto-selected ports must be tagged auto_exploratory / screen_only / rail_verified=False."""
    res = solve_board_voxel_3d_electrothermal(
        DAPLINK_BOARD, nx=12, ny=12, current_a=1.5, ports=None, allow_auto_ports=True
    )
    assert res["port_mode"] == "auto_exploratory"
    assert res["rail_verified"] is False
    assert res["provenance"]["confidence_level"] == "screen_only"
    assert "auto_exploratory_ports_not_for_rail_verification" in res.get("warnings", [])


# ---------------------------------------------------------------------------
# 3. Bundle vs Direct-Call Fidelity
# ---------------------------------------------------------------------------


def test_r1_bundle_vs_direct_call_no_silent_clamping_or_param_drop() -> None:
    """run_board_3d_multiphysics_bundle must preserve nx=16, ny=16, power_w=1.5, current_a=1.2."""
    bundle = run_board_3d_multiphysics_bundle(
        DAPLINK_BOARD,
        nx=16,
        ny=16,
        power_w=1.5,
        current_a=1.2,
    )
    assert bundle["requested_params"]["nx"] == 16
    assert bundle["requested_params"]["ny"] == 16
    assert bundle["requested_params"]["power_w"] == pytest.approx(1.5)
    assert bundle["requested_params"]["current_a"] == pytest.approx(1.2)
    assert bundle["applied_params"]["nx"] == bundle["requested_params"]["nx"]
    assert bundle["applied_params"]["ny"] == bundle["requested_params"]["ny"]
    assert bundle["applied_params"]["total_power_w"] == pytest.approx(bundle["requested_params"]["power_w"])
    assert bundle["applied_params"]["current_a"] == pytest.approx(bundle["requested_params"]["current_a"])
    assert bundle["applied_params"]["n_steps"] == bundle["requested_params"]["n_steps"]
    assert bundle["applied_params"]["grids"] == bundle["requested_params"]["grids"]

    assert bundle["steady"]["grid"][:2] == [16, 16]
    assert bundle["transient"]["grid"][:2] == [16, 16]
    assert bundle["electrothermal"]["grid"][:2] == [16, 16]
    assert bundle["electrothermal"]["current_a"] == pytest.approx(1.2)

    direct_steady = solve_board_voxel_3d_thermal(DAPLINK_BOARD, nx=16, ny=16, power_w=1.5)
    direct_et = solve_board_voxel_3d_electrothermal(DAPLINK_BOARD, nx=16, ny=16, current_a=1.2)

    assert bundle["steady"]["total_power_w"] == pytest.approx(direct_steady["total_power_w"], rel=1e-12)
    assert bundle["steady"]["t_max_voxel_c"] == pytest.approx(direct_steady["t_max_voxel_c"], rel=1e-12)
    assert bundle["electrothermal"]["v_drop_hot_v"] == pytest.approx(direct_et["v_drop_hot_v"], rel=1e-12)
    assert bundle["electrothermal"]["t_max_c"] == pytest.approx(direct_et["t_max_c"], rel=1e-12)


# ---------------------------------------------------------------------------
# 4. Grid Refinement Physical Source Preservation & GCI Comparability Guard
# ---------------------------------------------------------------------------


def test_r1_grid_refinement_preserves_physical_source_area_power_and_centroid() -> None:
    """Refining (8,8) -> (16,16) -> (32,32) must preserve physical source geometry and power."""
    levels = []
    for nx, ny in ((8, 8), (16, 16), (32, 32)):
        res = solve_board_voxel_3d_thermal(
            DAPLINK_BOARD,
            nx=nx,
            ny=ny,
            component_powers_w={"U1": 2.0},
        )
        levels.append(res)

    areas = [lv["applied_source_area_mm2"] for lv in levels]
    powers = [lv["total_power_w"] for lv in levels]
    centroids = [
        (lv["heat_sources"][0]["x_mm"], lv["heat_sources"][0]["y_mm"]) for lv in levels
    ]

    for p in powers:
        assert p == pytest.approx(2.0, abs=1e-12)
    assert max(areas) - min(areas) <= 1e-6 * max(areas)
    for cx, cy in centroids[1:]:
        assert math.hypot(cx - centroids[0][0], cy - centroids[0][1]) < 1e-6


def test_r1_gci_stops_comparable_reporting_when_geometry_or_source_drifts() -> None:
    """If copper fraction or source drifts past comparability threshold, GCI stops being comparable."""
    # Narrow 0.15 mm trace on a 40 mm board: coarse 6x6 vs 24x24 causes huge cu_voxel_fraction drift
    board = BoardGeometry(
        name="thin_trace_drift_board",
        source_eda="jlc-eprj3",
        stackup=[
            StackupLayer(name="TopLayer", index=1, kind="copper", thickness_m=35e-6),
            StackupLayer(name="FR4_1", index=2, kind="dielectric", thickness_m=1.53e-3, material="FR4"),
            StackupLayer(name="BottomLayer", index=3, kind="copper", thickness_m=35e-6),
        ],
        nets={"VCC": NetInfo(name="VCC", is_power=True)},
        outline=BoardOutline(exterior_mm=((0.0, 0.0), (40.0, 0.0), (40.0, 40.0), (0.0, 40.0))),
        components=[Component(refdes="U1", component_id="c1", layer="TopLayer", x_mm=20.0, y_mm=20.0)],
        traces=[TraceSegment(net="VCC", layer="TopLayer", start_mm=(2.0, 20.0), end_mm=(38.0, 20.0), width_mm=0.15)],
    )
    rep = run_board_voxel_3d_grid_convergence(
        board,
        grids=((6, 6), (12, 12), (24, 24)),
        component_powers_w={"U1": 2.0},
    )
    assert rep["gci_comparable"] is False
    assert rep["gci_fine_pct"] is None
    assert rep["provenance"]["confidence_level"] != "verified"
    assert "non_comparable_gci" in rep.get("warnings", [])


# ---------------------------------------------------------------------------
# 5. all_passed Truthfulness (Non-Convergence, Empty Samples, Partial Failure)
# ---------------------------------------------------------------------------


def test_r1_all_passed_false_on_empty_samples(tmp_path: Path) -> None:
    """Empty fixture directory must return all_passed=False, never True."""
    rep = run_public_fixture_regression_harness(tmp_path)
    assert rep["total"] == 0
    assert rep["all_passed"] is False


def test_r1_all_passed_false_on_non_convergence() -> None:
    """Non-convergent linear/Picard solve must yield converged=False and all_passed=False."""
    res_th = solve_board_voxel_3d_thermal(
        DAPLINK_BOARD,
        nx=16,
        ny=16,
        component_powers_w={"U1": 2.0},
        linear_max_iter=1,
        linear_tol=1e-15,
    )
    assert res_th["provenance"]["conservation"]["passed"] is False

    res_et = solve_board_voxel_3d_electrothermal(
        DAPLINK_BOARD,
        nx=16,
        ny=16,
        current_a=5.0,
        max_picard=1,
        tol_t_k=1e-12,
        allow_auto_ports=True,
    )
    assert res_et["converged"] is False
    assert res_et["provenance"]["conservation"]["passed"] is False


def test_r1_redesign_advisor_zero_power_and_2oz_physics_contract() -> None:
    """Zero-power redesign sweep preserves 0 K ΔT reduction and uses 2x thickness at k_cu=385."""
    res = run_board_thermal_redesign_advisor(
        DAPLINK_BOARD,
        nx=12,
        ny=12,
        component_powers_w={"U1": 0.0},
    )
    assert res["max_reduction_k"] == pytest.approx(0.0, abs=1e-12)
    assert res["all_conservation_passed"] is True
    assert res["applied_params"]["k_cu"] == pytest.approx(385.0)
    two_oz = [c for c in res["candidates"] if "2oz" in c["action"]]
    assert two_oz and all(c["copper_thickness_scale"] == pytest.approx(2.0) for c in two_oz)


def test_r1_all_passed_false_on_partial_failure(tmp_path: Path) -> None:
    """Partial failure (one valid board + one invalid/corrupt board) must set all_passed=False."""
    import shutil

    shutil.copy2(MINI_2LAYER_BOARD, tmp_path / "valid_board.epro2")
    (tmp_path / "corrupt_board.epro2").write_bytes(b"NOT_A_VALID_EPRO2_ARCHIVE")
    rep = run_public_fixture_regression_harness(tmp_path)
    assert rep["total"] >= 2
    assert rep["passed"] < rep["total"]
    assert rep["all_passed"] is False


def test_r1_memory_budget_gate_and_opt_in_downgrade() -> None:
    """Exceeding memory_budget_mb raises by default; low_precision_opt_in records requested vs applied."""
    with pytest.raises(MemoryBudgetExceededError):
        solve_board_voxel_3d_thermal(
            DAPLINK_BOARD,
            nx=256,
            ny=256,
            component_powers_w={"U1": 1.0},
            memory_budget_mb=1.0,
            low_precision_opt_in=False,
        )

    res = solve_board_voxel_3d_thermal(
        DAPLINK_BOARD,
        nx=64,
        ny=64,
        component_powers_w={"U1": 1.0},
        memory_budget_mb=4.0,
        low_precision_opt_in=True,
    )
    assert res["requested_params"]["nx"] == 64
    assert res["applied_params"]["nx"] < 64
    assert res["provenance"]["confidence_level"] == "screen_only"
    assert "low_precision_opt_in_applied" in res.get("warnings", [])

