"""Tests for the unified multi-physics engineering signoff dossier and R3 gating rules."""

from __future__ import annotations

import numpy as np
import pytest

from eprjphys.core.watermark import verify_structured_dict
from eprjphys.services.multiphysics_signoff import (
    build_multiphysics_signoff_dossier,
    render_signoff_markdown,
)
from eprjphys.solvers.diff_mode_conversion import solve_diff_mode_conversion
from eprjphys.solvers.pdn_sensitivity import PdnDecapPort, optimize_pdn_decaps
from eprjphys.solvers.thermal_stress_cte import (
    LaminateLayer,
    estimate_solder_joint_fatigue,
    solve_stackup_warpage_clpt,
)
from eprjphys.solvers.thermal_via_optimizer import evaluate_thermal_via_array
from eprjphys.solvers.via_fem_3d import MultilayerViaSection, ViaLayerConfig


def _sample_via_section() -> MultilayerViaSection:
    return MultilayerViaSection(
        drill_mm=0.25,
        pad_mm=0.45,
        plating_mm=0.025,
        barrel_s_m=5.8e7,
        layers=(
            ViaLayerConfig(
                name="Top", thickness_mm=0.035, foil_s_m=5.8e7, has_pad=True, full_plane=True
            ),
            ViaLayerConfig(
                name="L2", thickness_mm=0.035, foil_s_m=5.8e7, has_pad=True, full_plane=True
            ),
            ViaLayerConfig(
                name="Bot", thickness_mm=0.035, foil_s_m=5.8e7, has_pad=True, full_plane=True
            ),
        ),
        dielectric_gaps_mm=(0.2, 0.2),
    )


def test_dossier_never_promotes_screen_only_studies_and_verifies_seal() -> None:
    sym_layers = [
        LaminateLayer("L2", 0.035, 117.0, 0.34, 17.0, kind="copper"),
        LaminateLayer("Core", 1.5, 22.0, 0.14, 15.0, kind="dielectric"),
        LaminateLayer("L1", 0.035, 117.0, 0.34, 17.0, kind="copper"),
    ]
    warpage = solve_stackup_warpage_clpt(sym_layers, delta_t_k=80.0)
    solder = estimate_solder_joint_fatigue(dnp_mm=4.0, standoff_mm=0.35, delta_t_k=80.0)
    diff = solve_diff_mode_conversion(
        np.geomspace(1.0e8, 5.0e9, 16), skew_ps=2.0, f_nyquist_hz=5.0e9
    )
    via_eval = evaluate_thermal_via_array(
        _sample_via_section(), [(-0.5, -0.5), (0.5, 0.5)], power_w=1.0
    )
    f_hz = np.geomspace(1.0e5, 3.0e7, 24)
    z_self = 0.05 + 1j * 2.0 * np.pi * f_hz * 1.5e-9
    z_mut = 0.02 + 1j * 2.0 * np.pi * f_hz * 0.8e-9
    z0 = np.zeros((len(f_hz), 2, 2), dtype=complex)
    z0[:, 0, 0] = z_self
    z0[:, 1, 1] = z_self
    z0[:, 0, 1] = z_mut
    z0[:, 1, 0] = z_mut
    pdn = optimize_pdn_decaps(
        f_hz,
        z0,
        [PdnDecapPort(1, "C1", c_f=1.0e-6, esr_ohm=0.02, esl_h=0.6e-9)],
        z_target_ohm=0.35,
    )

    dossier = build_multiphysics_signoff_dossier(
        "demo_board",
        {
            "stackup_warpage": warpage,
            "solder_fatigue": solder,
            "diff_pair_skew": diff,
            "epad_vias": via_eval,
            "pdn_decaps": pdn,
        },
        surface="cli",
        seal_key="test-seal-key-01",
    )
    assert dossier["overall_status"] == "screening_only"
    assert dossier["signoff_eligible"] is False
    assert "stackup_warpage" in dossier["verified_checks"]
    assert "solder_fatigue" in dossier["screen_only_checks"]
    assert verify_structured_dict(dossier, key="test-seal-key-01") is not None

    md = render_signoff_markdown(dossier)
    assert "Multi-Physics Signoff Dossier" in md
    assert "`screening_only`" in md
    assert "Signoff Eligible: **NO**" in md
    assert "solder_fatigue" in md


def test_dossier_verified_pass_only_is_signoff_ready() -> None:
    sym_layers = [
        LaminateLayer("L2", 0.035, 117.0, 0.34, 17.0, kind="copper"),
        LaminateLayer("Core", 1.5, 22.0, 0.14, 15.0, kind="dielectric"),
        LaminateLayer("L1", 0.035, 117.0, 0.34, 17.0, kind="copper"),
    ]
    warpage = solve_stackup_warpage_clpt(sym_layers, delta_t_k=50.0)
    dossier = build_multiphysics_signoff_dossier(
        "sym_board", {"stackup_warpage": warpage}, include_seal=False
    )
    assert dossier["overall_status"] == "signoff_ready"
    assert dossier["signoff_eligible"] is True
    assert dossier["blocking_issues"] == []
    assert dossier["screen_only_checks"] == []


def test_dossier_blocks_on_verified_failure_or_passivity_violation() -> None:
    asym_layers = [
        LaminateLayer("BottomCu", 0.14, 117.0, 0.34, 17.0, kind="copper"),
        LaminateLayer("Core", 0.4, 22.0, 0.14, 15.0, kind="dielectric"),
    ]
    warpage_fail = solve_stackup_warpage_clpt(
        asym_layers, delta_t_k=150.0, span_x_mm=200.0, bow_limit_pct=0.1
    )
    assert warpage_fail["passed"] is False

    dossier = build_multiphysics_signoff_dossier(
        "warped_board",
        {
            "stackup_warpage": warpage_fail,
            "bad_sparam": {
                "model_basis": "numerical",
                "confidence_level": "verified",
                "passivity_ok": False,
                "passed": False,
            },
        },
        include_seal=False,
    )
    assert dossier["overall_status"] == "blocked"
    assert dossier["signoff_eligible"] is False
    assert len(dossier["blocking_issues"]) == 2
    md = render_signoff_markdown(dossier)
    assert "## Blocking Issues" in md


def test_dossier_new_wave_metrics_stay_screen_only() -> None:
    dossier = build_multiphysics_signoff_dossier(
        "full_board",
        {
            "impedance_yield": {
                "model_basis": "numerical",
                "confidence_level": "screen_only",
                "passed": True,
                "yield_pct": 99.85,
            },
            "smps_stability": {
                "model_basis": "analytical",
                "confidence_level": "screen_only",
                "passed": True,
                "middlebrook_margin_db": 8.2,
            },
            "mlcc_derating": {
                "model_basis": "empirical",
                "confidence_level": "screen_only",
                "passed": False,
                "flagged_count": 2,
            },
            "stencil_dfm": {
                "model_basis": "analytical",
                "confidence_level": "screen_only",
                "passed": False,
                "fail_count": 4,
            },
        },
        include_seal=False,
    )
    assert dossier["overall_status"] == "screening_only"
    assert dossier["signoff_eligible"] is False
    assert dossier["summary"]["screen_only_count"] == 4
    md = render_signoff_markdown(dossier)
    assert "yield=99.85%" in md
    assert "margin=8.20 dB" in md
    assert "flagged=2" in md
    assert "fail=4" in md


def test_dossier_rejects_empty_studies() -> None:
    with pytest.raises(ValueError):
        build_multiphysics_signoff_dossier("empty", {})
