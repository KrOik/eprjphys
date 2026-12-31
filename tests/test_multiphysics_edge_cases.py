"""Regression probes for 3D voxel multiphysics workflows (parameter forwarding, GCI edge cases, recompute digest stability, and cancellation).

Covers:
1. Boundary, cross-EDA, conservation, cancellation, and validation contracts.
2. Edge-case regression probes:
   - Bundle3d parameter drop (`t_on_s`, `segments`, `h_top_w_m2k`/`h_bot_w_m2k` to redesign)
   - GCI `_estimate_observed_order` `ValueError: math domain error` on repeated grid levels
   - Recompute `case_digest` drift on imperial-coordinate components & clipped near-edge regions
   - Recompute silently upgrading `auto_exploratory` ports to `explicit` / `rail_verified=True`
   - Recompute crashing on `bundle3d` with `demo_synthetic=True`
   - Recompute accepting empty `{}` / schema-less `{"foo": "bar"}` case specs
   - Standalone MCP `ToolCallContext.cancel_event` not cancelling multiphysics runs
"""

from __future__ import annotations

import json
import math
import threading
from pathlib import Path

import pytest

from eprjphys.adapters import load_board
from eprjphys.core.ir import (
    BoardGeometry,
    BoardOutline,
    Component,
    NetInfo,
    Pad,
    PourRegion,
    StackupLayer,
    TraceSegment,
    Via,
)
from eprjphys.mcp.context import McpRuntimeContext
from eprjphys.mcp.middleware import McpToolError, ToolCallContext
from eprjphys.mcp.routers.power import handle_power_multiphysics
from eprjphys.mcp.schemas.power import PowerMultiphysicsRequest
from eprjphys.services.board_voxel_3d_case import InputValidationError
from eprjphys.services.board_voxel_3d_grid_convergence import run_board_voxel_3d_grid_convergence
from eprjphys.services.power_service import (
    recompute_power_multiphysics_case,
    run_power_multiphysics,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
MINI_2 = REPO_ROOT / "tests" / "fixtures" / "public" / "mini_2layer.epro2"
DAPLINK = REPO_ROOT / "tests" / "fixtures" / "public" / "tutorial_demo" / "daplink_sanitized.epro2"


def _make_board(
    *,
    kicad: bool = False,
    reverse_stackup: bool = False,
    lx: float = 40.0,
    ly: float = 20.0,
) -> BoardGeometry:
    top = "F.Cu" if kicad else "TopLayer"
    bot = "B.Cu" if kicad else "BottomLayer"
    in1 = "In1.Cu" if kicad else "Inner1"
    in2 = "In2.Cu" if kicad else "Inner2"
    stackup = [
        StackupLayer(name=bot, index=1, kind="copper", thickness_m=35e-6),
        StackupLayer(name="D1", index=2, kind="dielectric", thickness_m=2e-4),
        StackupLayer(name=in1, index=3, kind="copper", thickness_m=35e-6),
        StackupLayer(name="D2", index=4, kind="dielectric", thickness_m=8e-4),
        StackupLayer(name=in2, index=5, kind="copper", thickness_m=35e-6),
        StackupLayer(name="D3", index=6, kind="dielectric", thickness_m=2e-4),
        StackupLayer(name=top, index=7, kind="copper", thickness_m=35e-6),
    ]
    if reverse_stackup:
        stackup = [
            StackupLayer(name=top, index=1, kind="copper", thickness_m=35e-6),
            StackupLayer(name="D3", index=2, kind="dielectric", thickness_m=2e-4),
            StackupLayer(name=in2, index=3, kind="copper", thickness_m=35e-6),
            StackupLayer(name="D2", index=4, kind="dielectric", thickness_m=8e-4),
            StackupLayer(name=in1, index=5, kind="copper", thickness_m=35e-6),
            StackupLayer(name="D1", index=6, kind="dielectric", thickness_m=2e-4),
            StackupLayer(name=bot, index=7, kind="copper", thickness_m=35e-6),
        ]
    return BoardGeometry(
        name="probe_kicad" if kicad else "probe_jlc",
        source_eda="kicad-pcb" if kicad else "jlc-epro2",
        outline=BoardOutline(exterior_mm=((0.0, 0.0), (lx, 0.0), (lx, ly), (0.0, ly), (0.0, 0.0))),
        stackup=stackup,
        nets={"VCC": NetInfo(name="VCC"), "GND": NetInfo(name="GND")},
        pours=[
            PourRegion(
                pour_id="gnd",
                net="GND",
                layer=bot,
                exterior_mm=((1.0, 1.0), (lx - 1.0, 1.0), (lx - 1.0, ly - 1.0), (1.0, ly - 1.0), (1.0, 1.0)),
            ),
            PourRegion(
                pour_id="vcc",
                net="VCC",
                layer=top,
                exterior_mm=((2.0, 2.0), (lx - 2.0, 2.0), (lx - 2.0, ly - 2.0), (2.0, ly - 2.0), (2.0, 2.0)),
            ),
        ],
        traces=[
            TraceSegment(
                net="VCC",
                layer=top,
                start_mm=(4.0, ly * 0.5),
                end_mm=(lx - 4.0, ly * 0.5),
                width_mm=1.0,
            )
        ],
        pads=[
            Pad(refdes="J1", pin="1", net="VCC", layer=top, x_mm=4.0, y_mm=ly * 0.5, width_mm=2.0, height_mm=2.0),
            Pad(refdes="U1", pin="1", net="VCC", layer=top, x_mm=lx - 4.0, y_mm=ly * 0.5, width_mm=2.0, height_mm=2.0),
            Pad(refdes="U2", pin="1", net="GND", layer=bot, x_mm=lx * 0.5, y_mm=ly * 0.5, width_mm=2.0, height_mm=2.0),
        ],
        vias=[
            Via(net="VCC", x_mm=lx * 0.5, y_mm=ly * 0.5, drill_mm=0.2, pad_mm=0.4, start_layer=in1, end_layer=top)
        ],
        components=[
            Component(refdes="U1", component_id="C1", layer=top, x_mm=lx - 4.0, y_mm=ly * 0.5),
            Component(refdes="U2", component_id="C2", layer=bot, x_mm=lx * 0.5, y_mm=ly * 0.5),
        ],
    )


def test_kicad_vs_jlc_bottom_layer_and_zero_power_parity() -> None:
    b_jlc = _make_board(kicad=False)
    b_kic = _make_board(kicad=True)
    b_rev = _make_board(kicad=True, reverse_stackup=True)

    r_jlc = run_power_multiphysics(
        b_jlc, workflow="steady_thermal", component_powers_w={"U2": 2.0}, h_top_w_m2k=50.0, h_bot_w_m2k=5.0, nx=12, ny=8
    )
    r_kic = run_power_multiphysics(
        b_kic, workflow="steady_thermal", component_powers_w={"U2": 2.0}, h_top_w_m2k=50.0, h_bot_w_m2k=5.0, nx=12, ny=8
    )
    r_rev = run_power_multiphysics(
        b_rev, workflow="steady_thermal", component_powers_w={"U2": 2.0}, h_top_w_m2k=50.0, h_bot_w_m2k=5.0, nx=12, ny=8
    )
    assert r_kic["result"]["peak_voxel"][2] == 0
    assert r_rev["result"]["peak_voxel"][2] == 0
    assert math.isclose(r_jlc["result"]["t_max_c"], r_kic["result"]["t_max_c"], rel_tol=1e-9)
    assert math.isclose(r_rev["result"]["t_max_c"], r_kic["result"]["t_max_c"], rel_tol=1e-9)

    r_zero = run_power_multiphysics(
        b_kic, workflow="steady_thermal", component_powers_w={"U1": 0.0}, t_amb_c=33.5, nx=10, ny=10
    )
    assert r_zero["ok"] is True
    assert r_zero["result"]["total_power_w"] == 0.0
    assert math.isclose(r_zero["result"]["t_max_c"], 33.5, abs_tol=1e-12)


def test_dc_ir_matches_electrothermal_at_zero_tcr() -> None:
    b = _make_board(kicad=False)
    ports = [
        {"kind": "source", "net": "VCC", "layer": "TopLayer", "x_mm": 4.0, "y_mm": 10.0},
        {"kind": "sink", "net": "VCC", "layer": "TopLayer", "x_mm": 36.0, "y_mm": 10.0},
    ]
    r_dc = run_power_multiphysics(
        b, workflow="dc_ir", ports=ports, current_a=3.0, t_amb_c=40.0, materials={"t_ref_c": 25.0}, nx=16, ny=12
    )
    r_et = run_power_multiphysics(
        b,
        workflow="electrothermal",
        ports=ports,
        current_a=3.0,
        t_amb_c=40.0,
        materials={"t_ref_c": 25.0, "tcr_cu_per_k": 0.0},
        nx=16,
        ny=12,
    )
    assert math.isclose(r_dc["result"]["v_drop_v"], r_et["result"]["v_drop_v"], rel_tol=1e-12)
    assert math.isclose(r_dc["result"]["r_dc_ohm"], r_et["result"]["r_dc_ohm"], rel_tol=1e-12)
    assert math.isclose(r_dc["result"]["p_joule_w"], r_et["result"]["p_joule_w"], rel_tol=1e-12)


def test_bundle3d_forwards_pulse_t_on_segments_and_asymmetric_h() -> None:
    """Defect probe: bundle3d dropped t_on_s, segments (crashing on piecewise), and h_top/h_bot in redesign."""
    b = _make_board(kicad=False)
    ports = [
        {"kind": "source", "net": "VCC", "layer": "TopLayer", "x_mm": 4.0, "y_mm": 10.0},
        {"kind": "sink", "net": "VCC", "layer": "TopLayer", "x_mm": 36.0, "y_mm": 10.0},
    ]
    r_tr = run_power_multiphysics(
        b,
        workflow="transient_thermal",
        component_powers_w={"U1": 1.2},
        t_amb_c=42.0,
        t_init_c=42.0,
        h_top_w_m2k=27.5,
        h_bot_w_m2k=9.5,
        waveform="pulse",
        t_end_s=10.0,
        n_steps=10,
        t_on_s=2.0,
        time_scheme="crank_nicolson",
        nx=10,
        ny=8,
    )
    r_b = run_power_multiphysics(
        b,
        workflow="bundle3d",
        component_powers_w={"U1": 1.2},
        ports=ports,
        current_a=2.5,
        t_amb_c=42.0,
        t_init_c=42.0,
        h_top_w_m2k=27.5,
        h_bot_w_m2k=9.5,
        waveform="pulse",
        t_end_s=10.0,
        n_steps=10,
        t_on_s=2.0,
        time_scheme="crank_nicolson",
        nx=10,
        ny=8,
    )
    assert math.isclose(r_b["result"]["transient"]["e_in_j"], r_tr["result"]["e_in_j"], rel_tol=1e-9)
    assert math.isclose(r_b["result"]["transient"]["t_end_max_c"], r_tr["result"]["t_end_max_c"], rel_tol=1e-9)
    assert math.isclose(
        r_b["result"]["redesign"]["baseline_t_max_c"],
        r_b["result"]["steady"]["t_max_voxel_c"],
        rel_tol=1e-9,
    )

    r_pw = run_power_multiphysics(
        b,
        workflow="bundle3d",
        component_powers_w={"U1": 1.2},
        ports=ports,
        current_a=2.0,
        waveform="piecewise",
        segments=[{"t_start_s": 0.0, "t_end_s": 2.0, "scale": 1.0}],
        t_end_s=4.0,
        n_steps=4,
        nx=8,
        ny=8,
    )
    assert r_pw["ok"] is True


def test_gci_repeated_grid_levels_does_not_raise_math_domain_error() -> None:
    """Defect probe: repeated coarse grid levels (e.g. bundle3d nx=4,ny=4) caused math.log(0.0)."""
    b = _make_board(kicad=False)
    res = run_board_voxel_3d_grid_convergence(
        b, grids=((4, 4), (4, 4), (8, 8)), component_powers_w={"U1": 1.0}
    )
    assert res["all_conservation_passed"] is True
    assert res["gci_comparable"] is False


def test_recompute_digest_invariant_for_imperial_components_and_near_edge_regions() -> None:
    """Defect probe: 1-ULP footprint width drift and clipped region re-clipping broke recompute matches_digest."""
    b_dap = load_board(DAPLINK)
    ref0 = b_dap.components[0].refdes  # J1 at (5.08, 15.24)
    r_comp = run_power_multiphysics(
        DAPLINK, workflow="steady_thermal", component_powers_w={ref0: 0.8}, nx=10, ny=10
    )
    re_comp = recompute_power_multiphysics_case(DAPLINK, r_comp)
    assert re_comp["comparison"]["matches_digest"] is True

    b_simple = _make_board(kicad=False, lx=20.0, ly=20.0)
    r_edge = run_power_multiphysics(
        b_simple,
        workflow="steady_thermal",
        heat_sources=[
            {"id": "R_EDGE", "layer": "TopLayer", "x_mm": 0.5, "y_mm": 10.0, "width_mm": 4.0, "height_mm": 4.0, "power_w": 2.0}
        ],
        nx=16,
        ny=16,
    )
    re_edge = recompute_power_multiphysics_case(b_simple, r_edge)
    assert math.isclose(
        r_edge["result"]["applied_source_area_mm2"],
        re_edge["result"]["applied_source_area_mm2"],
        rel_tol=1e-9,
    )
    assert re_edge["comparison"]["matches_digest"] is True


def test_recompute_preserves_auto_exploratory_port_mode_and_supports_demo_bundle3d() -> None:
    """Defect probe: recompute upgraded auto_exploratory ports to explicit/verified and crashed on demo bundle3d."""
    r_dc = run_power_multiphysics(
        MINI_2, workflow="dc_ir", allow_auto_ports=True, current_a=2.0, nx=8, ny=8
    )
    re_dc = recompute_power_multiphysics_case(MINI_2, r_dc)
    assert re_dc["result"]["port_mode"] == "auto_exploratory"
    assert re_dc["result"]["rail_verified"] is False
    assert re_dc["comparison"]["matches_digest"] is True

    r_b3 = run_power_multiphysics(
        MINI_2,
        workflow="bundle3d",
        demo_synthetic=True,
        power_w=2.0,
        allow_auto_ports=True,
        current_a=1.5,
        nx=8,
        ny=8,
        n_steps=4,
        t_end_s=4.0,
    )
    re_b3 = recompute_power_multiphysics_case(MINI_2, r_b3)
    assert re_b3["ok"] is True
    assert re_b3["comparison"]["matches_digest"] is True


def test_recompute_rejects_empty_and_corrupted_case_specs() -> None:
    """Defect probe: empty/schema-less dicts silently ran 3W demo_synthetic and corrupt JSON raised raw JSONDecodeError."""
    with pytest.raises(InputValidationError):
        recompute_power_multiphysics_case(MINI_2, {})
    with pytest.raises(InputValidationError):
        recompute_power_multiphysics_case(MINI_2, {"foo": "bar"})
    with pytest.raises(InputValidationError):
        recompute_power_multiphysics_case(MINI_2, "{corrupt_json")


def test_mcp_standalone_cancel_event_cancels_solve() -> None:
    """Defect probe: standalone ToolCallContext.cancel_event was ignored when scheduler was None."""
    rt = McpRuntimeContext()
    ctx = ToolCallContext(
        tool_name="eprjphys_power_multiphysics",
        correlation_id="probe-cancel",
        session_id="probe-sess",
        cancel_event=threading.Event(),
    )
    ctx.cancel_event.set()
    res = handle_power_multiphysics(
        PowerMultiphysicsRequest(
            board_path=str(MINI_2),
            workflow="transient_thermal",
            demo_synthetic=True,
            nx=8,
            ny=8,
            n_steps=4,
        ),
        rt,
        ctx,
    )
    assert res["ok"] is False
    assert res["run_state"] == "cancelled"


def test_recompute_exported_explicit_component_case_matches_original_temperature() -> None:
    """Exporting and recomputing an explicit_component case on daplink_sanitized must match temperatures."""
    r1 = run_power_multiphysics(
        DAPLINK,
        workflow="steady_thermal",
        component_powers_w={"U1": 1.2},
        heat_sources=[{"id": "U1", "provenance": "explicit_component", "refdes": "U1", "power_w": 1.2}],
        nx=10,
        ny=10,
    )
    assert r1["ok"] is True

    r2 = recompute_power_multiphysics_case(
        DAPLINK,
        {"case_spec": r1["case_spec"], "case_digest": r1["case_digest"], "result_summary": r1["result"]},
    )
    assert r2["ok"] is True
    assert r2["comparison"]["matches_digest"] is True
    assert abs(r2["comparison"]["deltas"]["peak_temp_c"]) < 1e-9


def test_electrothermal_accepts_demo_synthetic_when_explicitly_opted_in() -> None:
    """run_power_multiphysics(workflow='electrothermal', demo_synthetic=True) must forward demo_synthetic."""
    res = run_power_multiphysics(
        DAPLINK,
        workflow="electrothermal",
        heat_sources=[{"id": "demo_center_patch", "provenance": "demo_synthetic", "power_w": 3.0, "layer": "TopLayer"}],
        demo_synthetic=True,
        current_a=1.5,
        port_mode="auto_exploratory",
        allow_auto_ports=True,
        nx=10,
        ny=10,
    )
    assert res["ok"] is True
    assert res["run_state"] == "completed"
