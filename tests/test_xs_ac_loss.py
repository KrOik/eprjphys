"""Tests for 2D MQS eddy-current FEM AC copper loss solver, CLI, MCP, and calibration."""

from __future__ import annotations

import builtins
import dataclasses
import json
from collections.abc import Callable, Sequence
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
    ACLossFrequencyResult,
    ACLossResult,
    ConductorRect2D,
    CrossSectionACStack,
    dowell_resistance_ratio,
    solve_cross_section_ac_loss,
)
from eprjphys.solvers.xs_field_2d import CrossSection2D


def _freeze_ac_key(value: Any) -> Any:
    if isinstance(value, float):
        return round(value, 12)
    if isinstance(value, complex):
        return (round(value.real, 12), round(value.imag, 12))
    if dataclasses.is_dataclass(value) and not isinstance(value, type):
        return (
            type(value).__name__,
            tuple((f.name, _freeze_ac_key(getattr(value, f.name))) for f in dataclasses.fields(value)),
        )
    if isinstance(value, (list, tuple)):
        return tuple(_freeze_ac_key(v) for v in value)
    return value


@pytest.fixture(scope="module")
def cached_solve_ac_loss() -> Callable[..., ACLossResult]:
    """Module-scoped per-frequency cache so Dowell/proximity tests and calibration wrappers share solves."""
    cache: dict[Any, tuple[ACLossResult, dict[float, ACLossFrequencyResult]]] = {}

    def _solve(
        section: CrossSection2D | CrossSectionACStack,
        frequencies_hz: Sequence[float] | float,
        *,
        currents_a: Sequence[complex] | None = None,
        temp_c: float | None = None,
        roughness: str | None = None,
        roughness_model: str | None = None,
        rq_um: float | None = None,
        include_fields: bool = False,
        refinement_scale: float = 1.0,
    ) -> ACLossResult:
        freq_list = (
            [float(frequencies_hz)]
            if isinstance(frequencies_hz, (int, float))
            else [float(f) for f in frequencies_hz]
        )
        key = _freeze_ac_key(
            (section, currents_a, temp_c, roughness, roughness_model, rq_um, include_fields, refinement_scale)
        )
        entry = cache.get(key)
        if entry is None:
            res = solve_cross_section_ac_loss(
                section,
                freq_list,
                currents_a=currents_a,
                temp_c=temp_c,
                roughness=roughness,
                roughness_model=roughness_model,
                rq_um=rq_um,
                include_fields=include_fields,
                refinement_scale=refinement_scale,
            )
            freq_map = {round(fr.frequency_hz, 6): fr for fr in res.frequencies}
            cache[key] = (res, freq_map)
            return res

        base_res, freq_map = entry
        missing = [f for f in freq_list if round(f, 6) not in freq_map]
        if missing:
            extra = solve_cross_section_ac_loss(
                section,
                missing,
                currents_a=currents_a,
                temp_c=temp_c,
                roughness=roughness,
                roughness_model=roughness_model,
                rq_um=rq_um,
                include_fields=include_fields,
                refinement_scale=refinement_scale,
            )
            for fr in extra.frequencies:
                freq_map[round(fr.frequency_hz, 6)] = fr
        return dataclasses.replace(
            base_res,
            frequencies=tuple(freq_map[round(f, 6)] for f in freq_list),
        )

    return _solve


@pytest.mark.numerical
@pytest.mark.parametrize("t_mm", [0.035, 0.070])
@pytest.mark.parametrize("layers", [1, 2, 4])
def test_dowell_multilayer_matches_analytical_within_2pct(
    t_mm: float,
    layers: int,
    cached_solve_ac_loss: Callable[..., ACLossResult],
) -> None:
    """2D MQS FEM matches closed-form Dowell F_R (m = 1, 2, 4) within 2.0% from 100 kHz to 10 MHz."""
    pytest.importorskip("skfem")
    pitch = t_mm + 0.02
    conds = tuple(
        ConductorRect2D(0.0, 1.0, k * pitch, k * pitch + t_mm, current_a=1.0)
        for k in range(layers)
    )
    stack = CrossSectionACStack(conductors=conds, temp_c=25.0, boundary_mode="dowell_1d")
    freqs = [1.0e5, 5.0e5, 1.0e6, 5.0e6, 1.0e7]
    res = cached_solve_ac_loss(stack, freqs)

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


@pytest.mark.numerical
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
    [
        (
            "1oz_side_by_side",
            (
                ConductorRect2D(-0.25, 0.25, 0.0, 0.035, current_a=1.0),
                ConductorRect2D(0.40, 0.90, 0.0, 0.035, current_a=-1.0),
            ),
        ),
        (
            "2oz_side_by_side",
            (
                ConductorRect2D(-0.50, 0.50, 0.0, 0.070, current_a=1.0),
                ConductorRect2D(0.60, 1.60, 0.0, 0.070, current_a=-1.0),
            ),
        ),
        (
            "1oz_broadside_stacked",
            (
                ConductorRect2D(-0.25, 0.25, 0.0, 0.035, current_a=1.0),
                ConductorRect2D(-0.25, 0.25, 0.10, 0.135, current_a=-1.0),
            ),
        ),
        (
            "2oz_broadside_stacked",
            (
                ConductorRect2D(-0.50, 0.50, 0.0, 0.070, current_a=1.0),
                ConductorRect2D(-0.50, 0.50, 0.15, 0.220, current_a=-1.0),
            ),
        ),
    ],
)
def test_mesh_refinement_convergence_at_10mhz(
    label: str,
    conductors: tuple[ConductorRect2D, ...],
    cached_solve_ac_loss: Callable[..., ACLossResult],
) -> None:
    """F_R(10 MHz) changes by < 2.0% between default and refined grids."""
    pytest.importorskip("skfem")
    stack = CrossSectionACStack(conductors=conductors, temp_c=25.0)
    base = cached_solve_ac_loss(stack, [1.0e7], refinement_scale=1.0).frequencies[0]
    refined = cached_solve_ac_loss(stack, [1.0e7], refinement_scale=1.5).frequencies[0]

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
    r_smooth = solve_cross_section_ac_loss(
        xs_rect, [0.0, 1.0e7], roughness="smooth", roughness_model="huray"
    )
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
    monkeypatch: pytest.MonkeyPatch,
    cached_solve_ac_loss: Callable[..., ACLossResult],
) -> None:
    """Deterministic Dowell and 2D side-by-side proximity calibrations in benchmark_reference pass."""
    pytest.importorskip("skfem")
    import eprjphys.solvers.xs_ac_loss as xs_ac_loss_mod

    monkeypatch.setattr(xs_ac_loss_mod, "solve_cross_section_ac_loss", cached_solve_ac_loss)
    dowell_res = run_dowell_ac_loss_calibration()
    assert dowell_res.passed, f"Dowell calibration failed: {dowell_res.to_dict()}"

    prox_res = run_proximity_2d_ac_loss_calibration()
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
