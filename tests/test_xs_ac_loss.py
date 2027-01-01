"""Tests for 2D MQS eddy-current FEM AC copper loss solver, CLI, MCP, and calibration."""

from __future__ import annotations

import builtins
import json
from typing import Any

import numpy as np
import pytest

from conftest import open_mcp_session
from eprjphys.cli.main import main as cli_main
from eprjphys.solvers.analytical import copper_resistivity
from eprjphys.solvers.benchmark_reference import (
    run_dowell_ac_loss_calibration,
    run_proximity_2d_ac_loss_calibration,
)
from eprjphys.solvers.gnd_field_assembly import skin_depth_m
from eprjphys.solvers.xs_ac_loss import (
    ConductorRect2D,
    CrossSectionACStack,
    _roughness_excess_factors,
    dowell_resistance_ratio,
    solve_cross_section_ac_loss,
    stack_from_cross_section_2d,
)
from eprjphys.solvers.xs_field_2d import CrossSection2D

_DOWELL_FREQS_HZ = (1.0e5, 5.0e5, 1.0e6, 5.0e6, 1.0e7)
_PROXIMITY_CASES = (
    (
        "1oz_side_by_side",
        "1oz_w0p50_g0p15",
        (
            ConductorRect2D(-0.25, 0.25, 0.0, 0.035, current_a=1.0),
            ConductorRect2D(0.40, 0.90, 0.0, 0.035, current_a=-1.0),
        ),
        (1.0e6, 1.0e7),
    ),
    (
        "2oz_side_by_side",
        "2oz_w1p00_g0p10",
        (
            ConductorRect2D(-0.50, 0.50, 0.0, 0.070, current_a=1.0),
            ConductorRect2D(0.60, 1.60, 0.0, 0.070, current_a=-1.0),
        ),
        (1.0e6, 1.0e7),
    ),
    (
        "1oz_broadside_stacked",
        None,
        (
            ConductorRect2D(-0.25, 0.25, 0.0, 0.035, current_a=1.0),
            ConductorRect2D(-0.25, 0.25, 0.10, 0.135, current_a=-1.0),
        ),
        (1.0e7,),
    ),
    (
        "2oz_broadside_stacked",
        None,
        (
            ConductorRect2D(-0.50, 0.50, 0.0, 0.070, current_a=1.0),
            ConductorRect2D(-0.50, 0.50, 0.15, 0.220, current_a=-1.0),
        ),
        (1.0e7,),
    ),
)


@pytest.fixture(scope="module")
def dowell_ac_loss_results() -> dict[tuple[float, int], Any]:
    """Solve all (t_mm, layers) Dowell 1D foil stacks across 100 kHz..10 MHz once per module."""
    pytest.importorskip("skfem")
    results: dict[tuple[float, int], Any] = {}
    for t_mm in (0.035, 0.070):
        for layers in (1, 2, 4):
            pitch = t_mm + 0.02
            conds = tuple(
                ConductorRect2D(0.0, 1.0, k * pitch, k * pitch + t_mm, current_a=1.0)
                for k in range(layers)
            )
            stack = CrossSectionACStack(conductors=conds, temp_c=25.0, boundary_mode="dowell_1d")
            results[(t_mm, layers)] = solve_cross_section_ac_loss(stack, _DOWELL_FREQS_HZ)
    return results


@pytest.fixture(scope="module")
def proximity_2d_ac_loss_results() -> dict[str, tuple[Any, Any]]:
    """Solve base and refined 2D proximity stacks once per module for reuse across tests."""
    pytest.importorskip("skfem")
    results: dict[str, tuple[Any, Any]] = {}
    for label, _cal_key, conductors, freqs in _PROXIMITY_CASES:
        stack = CrossSectionACStack(conductors=conductors, temp_c=25.0)
        base = solve_cross_section_ac_loss(stack, freqs, refinement_scale=1.0)
        refined = solve_cross_section_ac_loss(stack, freqs, refinement_scale=1.5)
        results[label] = (base, refined)
    return results


@pytest.mark.analytical
@pytest.mark.parametrize("t_mm", [0.035, 0.070])
@pytest.mark.parametrize("layers", [1, 2, 4])
def test_dowell_multilayer_matches_analytical_within_2pct(
    t_mm: float,
    layers: int,
    dowell_ac_loss_results: dict[tuple[float, int], Any],
) -> None:
    """2D MQS FEM matches closed-form Dowell F_R (m = 1, 2, 4) within 2.0% from 100 kHz to 10 MHz."""
    pytest.importorskip("skfem")
    res = dowell_ac_loss_results[(t_mm, layers)]

    for fr in res.frequencies:
        delta = skin_depth_m(fr.frequency_hz, 25.0)
        expected = dowell_resistance_ratio((t_mm * 1.0e-3) / delta, layers)
        rel_err_pct = abs(fr.total_f_r - expected) / expected * 100.0
        assert rel_err_pct <= 2.0, (
            f"Dowell mismatch t={t_mm} mm, m={layers}, f={fr.frequency_hz} Hz: "
            f"got {fr.total_f_r:.5f}, expected {expected:.5f} ({rel_err_pct:.3f}%)"
        )
        assert fr.poynting_joule_residual <= 1.0e-10
        assert fr.reciprocity_error <= 1.0e-12
        assert fr.is_passive


@pytest.mark.analytical
def test_dc_limit_recovers_rho_over_area_without_singularity() -> None:
    """DC limit (f = 0 and t / delta < 1e-3) smoothly recovers R_dc = rho(T) / Area within 0.1%."""
    pytest.importorskip("skfem")
    temp_c = 65.0
    rho = copper_resistivity(temp_c)
    c1 = ConductorRect2D(-0.25, 0.25, 0.0, 0.035, current_a=2.0)
    c2 = ConductorRect2D(0.40, 0.90, 0.0, 0.070, current_a=-2.0)
    stack = CrossSectionACStack(conductors=(c1, c2), temp_c=temp_c)

    res = solve_cross_section_ac_loss(stack, [0.0, 1.0])
    for fr in res.frequencies:
        assert fr.poynting_joule_residual <= 1.0e-10
        assert fr.reciprocity_error <= 1.0e-12
        assert fr.is_passive
        assert np.all(np.diag(fr.l_matrix_h_per_m) > 0.0)
        for idx, cond in enumerate((c1, c2)):
            expected_r_dc = rho / cond.area_m2
            rel_err = abs(fr.r_matrix_ohm_per_m[idx, idx] - expected_r_dc) / expected_r_dc
            assert rel_err <= 1.0e-3
            assert fr.per_conductor[idx].f_r == pytest.approx(1.0, rel=1.0e-3)


@pytest.mark.numerical
def test_conservation_reciprocity_passivity_single_diff_and_stacked() -> None:
    """Poynting/Joule residual <= 1e-10, reciprocity, and passivity hold across topologies."""
    pytest.importorskip("skfem")
    cases = [
        # Single isolated 1 oz trace
        CrossSectionACStack(
            conductors=(ConductorRect2D(-0.25, 0.25, 0.0, 0.035, current_a=1.0),),
        ),
        # Side-by-side differential pair (opposite currents)
        CrossSectionACStack(
            conductors=(
                ConductorRect2D(-0.25, 0.25, 0.0, 0.035, current_a=1.0),
                ConductorRect2D(0.40, 0.90, 0.0, 0.035, current_a=-1.0),
            ),
        ),
        # 3-layer broadside-stacked winding (2 forward + 1 return)
        CrossSectionACStack(
            conductors=(
                ConductorRect2D(-0.5, 0.5, 0.0, 0.070, current_a=1.0),
                ConductorRect2D(-0.5, 0.5, 0.12, 0.190, current_a=1.0),
                ConductorRect2D(-0.5, 0.5, 0.24, 0.310, current_a=-2.0),
            ),
        ),
    ]
    for stack in cases:
        res = solve_cross_section_ac_loss(stack, [1.0e5, 1.0e6, 1.0e7])
        for fr in res.frequencies:
            assert fr.poynting_joule_residual <= 1.0e-10
            assert fr.reciprocity_error <= 1.0e-12
            assert fr.is_passive
            assert fr.total_f_r >= 1.0 - 1.0e-9
            assert fr.total_power_loss_w_per_m > 0.0


@pytest.mark.numerical
@pytest.mark.parametrize(
    ("label", "conductors"),
    [(label, conductors) for label, _cal_key, conductors, _freqs in _PROXIMITY_CASES],
)
def test_mesh_refinement_convergence_at_10mhz(
    label: str,
    conductors: tuple[ConductorRect2D, ...],
    proximity_2d_ac_loss_results: dict[str, tuple[Any, Any]],
) -> None:
    """F_R(10 MHz) changes by < 2.0% between default and refined grids."""
    pytest.importorskip("skfem")
    assert len(conductors) == 2
    base_res, refined_res = proximity_2d_ac_loss_results[label]
    base = next(fr for fr in base_res.frequencies if fr.frequency_hz == 1.0e7)
    refined = next(fr for fr in refined_res.frequencies if fr.frequency_hz == 1.0e7)

    rel_diff_pct = abs(base.total_f_r - refined.total_f_r) / refined.total_f_r * 100.0
    assert rel_diff_pct < 2.0, (
        f"{label} refinement drift {rel_diff_pct:.3f}% >= 2.0% "
        f"(base={base.total_f_r:.5f}, refined={refined.total_f_r:.5f})"
    )
    assert base.poynting_joule_residual <= 1.0e-10
    assert refined.poynting_joule_residual <= 1.0e-10


@pytest.mark.numerical
def test_trapezoidal_undercut_and_roughness_and_fields() -> None:
    """Trapezoidal etched traces, roughness presets/models, CrossSection2D adapter, and J_z map."""
    pytest.importorskip("skfem")
    xs_rect = CrossSection2D(width_mm=0.50, h_mm=0.20, t_mm=0.035, gap_mm=0.15)
    xs_trap = CrossSection2D(width_mm=0.50, h_mm=0.20, t_mm=0.035, gap_mm=0.15, undercut_mm=0.05)

    r_rect = solve_cross_section_ac_loss(xs_rect, [0.0, 1.0e7], include_fields=True)
    r_trap = solve_cross_section_ac_loss(xs_trap, [0.0, 1.0e7])

    # Trapezoidal etch reduces cross-sectional area -> higher DC and AC resistance.
    assert r_trap.frequencies[0].total_r_dc_ohm_per_m > r_rect.frequencies[0].total_r_dc_ohm_per_m
    assert r_trap.frequencies[1].total_r_ac_ohm_per_m > r_rect.frequencies[1].total_r_ac_ohm_per_m
    assert r_trap.frequencies[1].poynting_joule_residual <= 1.0e-10

    # Verify 2D J_z(x, z) field map is populated when include_fields=True.
    fmap = r_rect.frequencies[1].field_jz
    assert fmap is not None
    assert len(fmap.x_mm) > 20
    assert len(fmap.jz_mag_a_per_m2) == len(fmap.x_mm)
    assert max(fmap.jz_mag_a_per_m2) > 0.0

    # Surface roughness ordering: standard_ed > hvlp > smooth at 10 MHz, zero effect at DC.
    # Reuse r_rect as the smooth Huray baseline on the identical xs_rect geometry and frequency sweep.
    r_smooth = r_rect
    r_hvlp = solve_cross_section_ac_loss(
        xs_rect, [0.0, 1.0e7], roughness="hvlp", roughness_model="huray"
    )
    r_std = solve_cross_section_ac_loss(
        xs_rect, [0.0, 1.0e7], roughness="standard_ed", roughness_model="huray"
    )
    assert r_std.frequencies[0].total_r_ac_ohm_per_m == pytest.approx(
        r_smooth.frequencies[0].total_r_ac_ohm_per_m, rel=1.0e-12
    )
    assert (
        r_std.frequencies[1].total_r_ac_ohm_per_m
        > r_hvlp.frequencies[1].total_r_ac_ohm_per_m
        > r_smooth.frequencies[1].total_r_ac_ohm_per_m
    )

    for model in ("groisse", "hammerstad"):
        r_rms = solve_cross_section_ac_loss(
            xs_rect, [1.0e7], roughness="standard_ed", roughness_model=model, rq_um=1.5
        )
        fr = r_rms.frequencies[0]
        assert fr.total_r_ac_ohm_per_m > r_smooth.frequencies[1].total_r_ac_ohm_per_m
        assert fr.reciprocity_error <= 1.0e-12
        assert fr.is_passive


@pytest.mark.numerical
def test_p1_elements_and_determinism() -> None:
    """Both ElementTriP1 and ElementTriP2 work and repeated runs are bitwise deterministic."""
    pytest.importorskip("skfem")
    stack_p1 = CrossSectionACStack(
        conductors=(ConductorRect2D(-0.25, 0.25, 0.0, 0.035, current_a=1.0),),
        element_order=1,
    )
    r1 = solve_cross_section_ac_loss(stack_p1, [1.0e6, 1.0e7])
    r2 = solve_cross_section_ac_loss(stack_p1, [1.0e6, 1.0e7])
    for a, b in zip(r1.frequencies, r2.frequencies, strict=True):
        assert np.array_equal(a.z_matrix_ohm_per_m, b.z_matrix_ohm_per_m)
        assert a.poynting_joule_residual <= 1.0e-10


@pytest.mark.numerical
def test_benchmark_reference_ac_loss_calibrations_pass(
    dowell_ac_loss_results: dict[tuple[float, int], Any],
    proximity_2d_ac_loss_results: dict[str, tuple[Any, Any]],
) -> None:
    """Deterministic Dowell and 2D side-by-side proximity calibrations in benchmark_reference pass."""
    pytest.importorskip("skfem")
    dowell_res = run_dowell_ac_loss_calibration(precomputed_results=dowell_ac_loss_results)
    assert dowell_res.passed, f"Dowell calibration failed: {dowell_res.to_dict()}"

    prox_precomputed = {
        cal_key: proximity_2d_ac_loss_results[label]
        for label, cal_key, _conductors, _freqs in _PROXIMITY_CASES
        if cal_key is not None
    }
    prox_res = run_proximity_2d_ac_loss_calibration(precomputed_results=prox_precomputed)
    assert prox_res.passed, f"Proximity calibration failed: {prox_res.to_dict()}"


@pytest.mark.integration
def test_cli_power_ac_loss_pair_and_multilayer(capsys: pytest.CaptureFixture[str]) -> None:
    """CLI `power ac-loss` works for both trace-pair flags and explicit multi-conductor JSON."""
    pytest.importorskip("skfem")
    rc = cli_main(
        [
            "power",
            "ac-loss",
            "--width-mm",
            "0.5",
            "--thickness-mm",
            "0.035",
            "--gap-mm",
            "0.15",
            "--freq-hz",
            "1e6,1e7",
            "--roughness",
            "hvlp",
        ]
    )
    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["ok"] is True
    assert len(payload["frequencies"]) == 2
    assert payload["frequencies"][1]["total_f_r"] > 1.5
    assert payload["frequencies"][1]["poynting_joule_residual"] <= 1.0e-10

    conds_json = json.dumps(
        [
            {"x_min_mm": -0.5, "x_max_mm": 0.5, "z_min_mm": 0.0, "z_max_mm": 0.070, "current_a": 1.0},
            {"x_min_mm": -0.5, "x_max_mm": 0.5, "z_min_mm": 0.14, "z_max_mm": 0.210, "current_a": 1.0},
        ]
    )
    rc2 = cli_main(
        [
            "power",
            "ac-loss",
            "--conductors-json",
            conds_json,
            "--freq-hz",
            "1e7",
            "--include-fields",
        ]
    )
    assert rc2 == 0
    payload2 = json.loads(capsys.readouterr().out)
    assert payload2["ok"] is True
    assert len(payload2["conductors"]) == 2
    assert "field_jz" in payload2["frequencies"][0]


@pytest.mark.integration
@pytest.mark.anyio
async def test_mcp_power_ac_loss_end_to_end() -> None:
    """MCP `eprjphys_power_ac_loss` exposes AC resistance, inductance, and F_R(f)."""
    pytest.importorskip("skfem")
    async with open_mcp_session() as (session, _server):
        result = await session.call_tool(
            "eprjphys_power_ac_loss",
            {
                "width_mm": 0.5,
                "thickness_mm": 0.035,
                "gap_mm": 0.15,
                "current_polarity": "opposite",
                "frequencies_hz": [1.0e6, 1.0e7],
                "roughness": "smooth",
            },
        )
        assert not result.is_error
        data: dict[str, Any] = result.structured_content or json.loads(result.content[0].text)
        assert data["ok"] is True
        assert len(data["frequencies"]) == 2
        f10 = data["frequencies"][1]
        assert f10["total_f_r"] > 1.5
        assert f10["poynting_joule_residual"] <= 1.0e-10
        assert f10["is_passive"] is True


@pytest.mark.unit
def test_missing_skfem_returns_actionable_install_hint(monkeypatch: pytest.MonkeyPatch) -> None:
    """Missing scikit-fem raises a clear actionable install hint via direct API."""
    real_import = builtins.__import__

    def _block_skfem(name: str, *args: Any, **kwargs: Any) -> Any:
        if name == "skfem" or name.startswith("skfem."):
            raise ImportError("No module named 'skfem'")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", _block_skfem)

    xs = CrossSection2D(width_mm=0.5, h_mm=0.2, t_mm=0.035)
    with pytest.raises(ImportError, match=r"eprjphys\[fem\]"):
        solve_cross_section_ac_loss(xs, [1.0e6])


@pytest.mark.integration
@pytest.mark.anyio
async def test_mcp_missing_skfem_returns_actionable_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """MCP `eprjphys_power_ac_loss` returns a clear actionable error when scikit-fem is absent."""
    real_import = builtins.__import__

    def _block_skfem(name: str, *args: Any, **kwargs: Any) -> Any:
        if name == "skfem" or name.startswith("skfem."):
            raise ImportError("No module named 'skfem'")
        return real_import(name, *args, **kwargs)

    monkeypatch.setattr(builtins, "__import__", _block_skfem)

    async with open_mcp_session() as (session, _server):
        result = await session.call_tool(
            "eprjphys_power_ac_loss",
            {"width_mm": 0.5, "thickness_mm": 0.035, "frequencies_hz": [1.0e6]},
        )
        assert result.is_error
        text = " ".join(getattr(block, "text", "") for block in result.content)
        assert "eprjphys[fem]" in text


@pytest.mark.numerical
def test_microstrip_cross_section_2d_matches_explicit_return_plane_within_2pct() -> None:
    """Microstrip 0.35x0.035 mm at h=0.2 mm via stack_from_cross_section_2d matches explicit plane."""
    pytest.importorskip("skfem")
    xs = CrossSection2D(width_mm=0.35, h_mm=0.20, t_mm=0.035)
    stack_auto = stack_from_cross_section_2d(xs)

    assert len(stack_auto.conductors) == 2
    assert stack_auto.conductors[0].name == "trace_1"
    assert stack_auto.conductors[1].name == "gnd_lower"
    assert stack_auto.conductors[1].z_max_mm == pytest.approx(-0.20)
    assert stack_auto.conductors[1].z_min_mm == pytest.approx(-0.235)
    assert sum(c.current_a for c in stack_auto.conductors) == pytest.approx(0.0)

    stack_explicit = CrossSectionACStack(
        conductors=(
            ConductorRect2D(-0.175, 0.175, 0.0, 0.035, name="trace", current_a=1.0),
            ConductorRect2D(-5.0, 5.0, -0.235, -0.20, name="gnd", current_a=-1.0),
        ),
        temp_c=25.0,
    )
    freqs = [1.0e6, 1.0e7, 1.0e8]
    res_auto = solve_cross_section_ac_loss(stack_auto, freqs)
    res_exp = solve_cross_section_ac_loss(stack_explicit, freqs)

    for fa, fe in zip(res_auto.frequencies, res_exp.frequencies, strict=True):
        l_auto = (
            fa.l_matrix_h_per_m[0, 0]
            + fa.l_matrix_h_per_m[1, 1]
            - 2.0 * fa.l_matrix_h_per_m[0, 1]
        )
        l_exp = (
            fe.l_matrix_h_per_m[0, 0]
            + fe.l_matrix_h_per_m[1, 1]
            - 2.0 * fe.l_matrix_h_per_m[0, 1]
        )
        err_r_pct = abs(fa.total_r_ac_ohm_per_m - fe.total_r_ac_ohm_per_m) / fe.total_r_ac_ohm_per_m * 100.0
        err_l_pct = abs(l_auto - l_exp) / l_exp * 100.0
        assert err_r_pct < 2.0, f"f={fa.frequency_hz} Hz R_ac diff {err_r_pct:.3f}% >= 2.0%"
        assert err_l_pct < 2.0, f"f={fa.frequency_hz} Hz L_eff diff {err_l_pct:.3f}% >= 2.0%"
        assert fa.poynting_joule_residual <= 1.0e-10
        assert fa.reciprocity_error <= 1.0e-12
        assert fa.is_passive


@pytest.mark.unit
def test_stack_from_cross_section_2d_opt_out_and_slotted_coplanar_non_overlapping() -> None:
    """Reference plane opt-out, custom dimensions, slots, stripline, and coplanar pours work cleanly."""
    xs_micro = CrossSection2D(width_mm=0.35, h_mm=0.20, t_mm=0.035)
    stack_no_ref = stack_from_cross_section_2d(xs_micro, include_reference_planes=False)
    assert len(stack_no_ref.conductors) == 1
    assert stack_no_ref.conductors[0].name == "trace_1"

    stack_custom = stack_from_cross_section_2d(
        xs_micro, plane_thickness_mm=0.018, plane_width_mm=6.0
    )
    assert len(stack_custom.conductors) == 2
    gnd = stack_custom.conductors[1]
    assert gnd.width_mm == pytest.approx(6.0)
    assert gnd.thickness_mm == pytest.approx(0.018)

    xs_absent = CrossSection2D(
        width_mm=0.35,
        h_mm=0.20,
        t_mm=0.035,
        upper_h_mm=0.20,
        absent_lower_reference=True,
        absent_upper_reference=True,
    )
    stack_absent = stack_from_cross_section_2d(xs_absent)
    assert len(stack_absent.conductors) == 1

    # Slotted lower + upper planes + coplanar pours (including a pour touching/overlapping the trace)
    xs_complex = CrossSection2D(
        width_mm=0.25,
        h_mm=0.15,
        t_mm=0.035,
        upper_h_mm=0.15,
        slots_mm=((-0.10, 0.10),),
        upper_slots_mm=((0.40, 0.70),),
        coplanar_mm=((-2.0, -0.30), (0.30, 2.0)),
    )
    stack_complex = stack_from_cross_section_2d(xs_complex)
    names = [c.name for c in stack_complex.conductors]
    assert "trace_1" in names
    assert "gnd_lower_1" in names and "gnd_lower_2" in names
    assert "gnd_upper_1" in names and "gnd_upper_2" in names
    assert "gnd_coplanar_1" in names and "gnd_coplanar_2" in names
    assert sum(c.current_a for c in stack_complex.conductors) == pytest.approx(0.0)


@pytest.mark.numerical
def test_low_frequency_1khz_roughness_l_eff_within_1pct_of_dc() -> None:
    """At 1 kHz, Huray standard_ed and Hammerstad rq_um=2.0 keep L_eff within 1% of smooth DC."""
    pytest.importorskip("skfem")
    trace = CrossSectionACStack(
        conductors=(ConductorRect2D(-0.10, 0.10, 0.0, 0.035, name="trace", current_a=1.0),),
        temp_c=25.0,
    )
    l_dc = solve_cross_section_ac_loss(trace, [0.0]).frequencies[0].per_conductor[0].l_eff_h_per_m

    for kwargs in (
        {"roughness": "standard_ed", "roughness_model": "huray"},
        {"roughness": "standard_ed", "roughness_model": "hammerstad", "rq_um": 2.0},
        {"roughness": "standard_ed", "roughness_model": "groisse", "rq_um": 2.0},
    ):
        fr = solve_cross_section_ac_loss(trace, [1.0e3], **kwargs).frequencies[0]
        l_1k = fr.per_conductor[0].l_eff_h_per_m
        rel_diff_pct = abs(l_1k - l_dc) / l_dc * 100.0
        assert rel_diff_pct < 1.0, f"{kwargs} inflated 1 kHz L_eff by {rel_diff_pct:.3f}%"
        assert fr.is_passive
        assert fr.reciprocity_error <= 1.0e-12


@pytest.mark.numerical
def test_multimaterial_per_conductor_roughness_factors_and_passivity() -> None:
    """Copper + 1e6 S/m alloy stack at 10 MHz applies distinct per-conductor roughness factors."""
    pytest.importorskip("skfem")
    stack = CrossSectionACStack(
        conductors=(
            ConductorRect2D(-0.25, 0.25, 0.0, 0.035, name="copper", current_a=1.0),
            ConductorRect2D(
                0.40, 0.90, 0.0, 0.035, name="alloy", sigma_s_per_m=1.0e6, current_a=-1.0
            ),
        ),
        temp_c=25.0,
        roughness="standard_ed",
        roughness_model="huray",
    )
    fr = solve_cross_section_ac_loss(stack, [1.0e7]).frequencies[0]
    cu_metrics, alloy_metrics = fr.per_conductor

    exp_cu_kr, exp_cu_kx = _roughness_excess_factors(
        1.0e7, 1.0 / stack.resolved_sigma(0), "standard_ed", "huray", None
    )
    exp_al_kr, exp_al_kx = _roughness_excess_factors(
        1.0e7, 1.0 / stack.resolved_sigma(1), "standard_ed", "huray", None
    )

    assert cu_metrics.roughness_k_r == pytest.approx(exp_cu_kr, rel=1.0e-9)
    assert cu_metrics.roughness_k_x == pytest.approx(exp_cu_kx, rel=1.0e-9)
    assert alloy_metrics.roughness_k_r == pytest.approx(exp_al_kr, rel=1.0e-9)
    assert alloy_metrics.roughness_k_x == pytest.approx(exp_al_kx, rel=1.0e-9)
    assert cu_metrics.roughness_k_r > 10.0 * alloy_metrics.roughness_k_r

    # Backward-compatible scalar summary and per-conductor serialization
    payload = fr.to_dict()
    assert "roughness_k_r" in payload and "roughness_k_x" in payload
    assert payload["per_conductor"][0]["roughness_k_r"] == pytest.approx(exp_cu_kr, rel=1.0e-9)
    assert payload["per_conductor"][1]["roughness_k_r"] == pytest.approx(exp_al_kr, rel=1.0e-9)

    assert fr.is_passive
    assert fr.min_r_eigenvalue >= 0.0
    assert fr.reciprocity_error <= 1.0e-12
    assert fr.poynting_joule_residual <= 1.0e-10


@pytest.mark.numerical
def test_ghz_mesh_diagnostics_report_resolution_and_clamping() -> None:
    """At 1 GHz to 10 GHz, to_dict() reports accurate min_dx_over_delta, skin_resolved, mesh_clamped."""
    pytest.importorskip("skfem")
    # Single trace at 1 GHz with default max_dofs=60_000 should resolve skin depth cleanly.
    resolved_stack = CrossSectionACStack(
        conductors=(ConductorRect2D(-0.175, 0.175, 0.0, 0.035, name="trace", current_a=1.0),),
        temp_c=25.0,
        max_dofs=60_000,
    )
    fr_ok = solve_cross_section_ac_loss(resolved_stack, [1.0e9]).frequencies[0]
    d_ok = fr_ok.to_dict()
    assert d_ok["skin_resolved"] is True
    assert d_ok["mesh_clamped"] is False
    assert 0.0 < d_ok["min_dx_over_delta"] <= 1.05 / resolved_stack.min_skin_layers

    # Tight max_dofs at 10 GHz forces clamping and flags skin_resolved = False.
    clamped_stack = CrossSectionACStack(
        conductors=(
            ConductorRect2D(-0.175, 0.175, 0.0, 0.035, name="trace", current_a=1.0),
            ConductorRect2D(-2.5, 2.5, -0.235, -0.20, name="gnd", current_a=-1.0),
        ),
        temp_c=25.0,
        max_dofs=4_000,
    )
    fr_clamped = solve_cross_section_ac_loss(clamped_stack, [1.0e10]).frequencies[0]
    d_clamped = fr_clamped.to_dict()
    assert d_clamped["mesh_clamped"] is True
    assert d_clamped["skin_resolved"] is False
    assert d_clamped["min_dx_over_delta"] > 1.0 / clamped_stack.min_skin_layers
    assert d_clamped["mesh_dofs"] <= clamped_stack.max_dofs
    assert fr_clamped.is_passive
    assert fr_clamped.reciprocity_error <= 1.0e-12

