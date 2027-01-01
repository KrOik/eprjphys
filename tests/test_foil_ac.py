"""Check real slab dissipation independently by integrating rho |J|²."""

import math

import numpy as np
import pytest

from eprjphys.core.watermark import verify_structured_dict
from eprjphys.server.http_bridge import create_bridge_server
from eprjphys.solvers.foil_ac import foil_ac
from test_bridge_v03 import _post_json, _serve

CASE = dict(width_mm=10, thickness_um=70, gap_um=200, frequency_hz=1e6, current_rms_a=3)


@pytest.mark.parametrize("f", [0, 1e-25, 1, 10000, 1e6, 1e8])
def test_volume_loss(f):
    r = foil_ac(dict(CASE, frequency_hz=f))
    assert r["rdc_ohm_m"] == pytest.approx(1.724e-8 / (0.01 * 70e-6))
    assert r["parallel"]["ratio"] >= r["isolated"]["ratio"] >= 1
    assert r["loop_loss_w_m"] == 2 * r["parallel"]["loss_w_m"]
    if not f:
        assert r["skin_depth_um"] is None
        assert r["parallel"]["ratio"] == r["isolated"]["ratio"] == 1
        return
    # Midpoint quadrature through the whole foil. Normalize the local J to 3 A.
    t = 70e-6
    x = (np.arange(40000) + 0.5) * t / 40000
    k = np.sqrt(1j * 2 * math.pi * f * 4e-7 * math.pi / 1.724e-8)
    for case, origin in [("isolated", t / 2), ("parallel", 0)]:
        profile = np.cosh(k * (x - origin))
        j = 3 * profile / (0.01 * t * profile.mean())
        power = 1.724e-8 * 0.01 * t * np.mean(abs(j) ** 2)
        assert r[case]["loss_w_m"] == pytest.approx(power, rel=1e-7)
        assert r[case]["rac_ohm_m"] == pytest.approx(power / 9, rel=1e-7)


def test_deep_skin_and_gap():
    p = dict(CASE, frequency_hz=1e8, thickness_um=500)
    r = foil_ac(p)
    assert r["parallel"]["ratio"] == pytest.approx(500 / r["skin_depth_um"])
    assert r["parallel"]["ratio"] == pytest.approx(2 * r["isolated"]["ratio"])
    assert foil_ac(dict(p, gap_um=50))["parallel"] == r["parallel"]
    assert foil_ac(dict(p, current_rms_a=0))["loop_loss_w_m"] == 0


@pytest.mark.parametrize(
    "bad",
    [
        {},
        dict(CASE, gap_um=501),
        dict(CASE, thickness_um=None),
        dict(CASE, current_rms_a=True),
        dict(CASE, frequency_hz=-1),
        dict(CASE, width_mm=math.nan),
        dict(CASE, material="unknown"),
    ],
)
def test_invalid(bad):
    with pytest.raises(ValueError):
        foil_ac(bad)


@pytest.mark.integration
def test_bridge(tmp_path, monkeypatch):
    monkeypatch.setenv("EPRJPHYS_HOME", str(tmp_path))
    monkeypatch.setenv("EPRJPHYS_TELEMETRY", "0")
    server = create_bridge_server(port=0, quiet=True, cache_dir=tmp_path / "cache")
    with _serve(server) as (_, url):
        endpoint = url + "/api/v1/impedance"
        status, data = _post_json(endpoint, {"foil_ac": CASE})
        assert status == 200
        assert data["foil_ac"] == foil_ac(CASE)
        assert verify_structured_dict(data).surface == "ext_ui"
        assert _post_json(endpoint, {"foil_ac": CASE, "board_token": "unknown"})[0] == 400
        assert _post_json(endpoint, {"foil_ac": dict(CASE, gap_um=0)})[0] == 400
        for invalid in [dict(CASE, material="Al"), dict(CASE, current_rms_a=1e-200)]:
            code, payload = _post_json(endpoint, {"foil_ac": invalid})
            assert code == 400 and "foil_ac" not in payload

def _fd_witness(params, faces, cells, phase=1):
    """Solve H''=(+/-j omega mu/rho)H; fixed sheet current at faces, not fitted J."""
    from scipy.linalg import solve_banded

    width = params["width_mm"] * 1e-3
    step = params["thickness_um"] * 1e-6 / cells
    current = params["current_rms_a"]
    rho = 1.724e-8
    k_squared = phase * 1j * 2 * np.pi * params["frequency_hz"] * (4e-7 * np.pi) / rho
    h0, ht = np.asarray(faces) * (current / width)
    bands = np.full((3, cells - 1), -1, dtype=complex)
    bands[1, :] = 2 + k_squared * step**2
    rhs = np.zeros(cells - 1, complex)
    rhs[0], rhs[-1] = h0, ht
    h = np.r_[h0, solve_banded((1, 1), bands, rhs), ht]
    j_mid = np.diff(h) / step
    net = width * step * j_mid.sum()
    watts_per_m = rho * width * step * np.vdot(j_mid, j_mid).real
    return net, float(watts_per_m)


@pytest.mark.parametrize("f,thickness", [(0, 70), (1e3, 70), (1e6, 70), (1e8, 500)])
@pytest.mark.parametrize("case,faces", [("isolated", (-0.5, 0.5)), ("parallel", (0, 1))])
def test_face_field_diffusion(f, thickness, case, faces):
    p = dict(CASE, frequency_hz=f, thickness_um=thickness)
    exact = foil_ac(p)[case]["loss_w_m"]
    current, power = _fd_witness(p, faces, 8192)
    opposite_phase, opposite_power = _fd_witness(p, faces, 8192, phase=-1)
    assert current == pytest.approx(p["current_rms_a"], abs=1e-12)
    assert opposite_phase == pytest.approx(current.conjugate(), abs=1e-12)
    assert opposite_power == pytest.approx(power, rel=1e-13)
    assert power == pytest.approx(exact, rel=3e-5)


def test_input_record_and_current_scaling():
    p = dict(CASE)
    three = foil_ac(p)
    p["current_rms_a"] = 6
    six = foil_ac(p)
    assert three["inputs"]["current_rms_a"] == 3
    assert six["parallel"]["rac_ohm_m"] == three["parallel"]["rac_ohm_m"]
    assert six["loop_loss_w_m"] == pytest.approx(4 * three["loop_loss_w_m"])
    assert foil_ac(dict(CASE, current_rms_a=0))["isolated"]["loss_w_m"] == 0


@pytest.mark.parametrize("value", [1e-200, float("inf"), 10**400])
def test_outside_reliable_current_range(value):
    with pytest.raises(ValueError):
        foil_ac(dict(CASE, current_rms_a=value))


def test_foil_ac_provenance_metadata():
    res = foil_ac(CASE)
    prov = res["provenance"]
    assert prov["model_basis"] == "analytical"
    assert prov["governing_equation"] == "1D_MQS_Magnetodiffusion_Slab"
    assert prov["confidence_level"] == "verified"
    assert prov["conservation"]["checked"] is True
    assert prov["conservation"]["passed"] is True


@pytest.mark.parametrize("freq_hz", [0.0, 1.0e4, 1.0e6, 1.0e7, 1.0e8])
def test_2d_wide_foil_closed_return_matches_1d_analytical(freq_hz):
    from eprjphys.solvers.foil_ac_2d import Conductor2D, solve_2d_eddy_cross_section

    w_mm, t_um, gap_um, i_rms = 20.0, 70.0, 50.0, 2.0
    t_mm, gap_mm = t_um * 1e-3, gap_um * 1e-3
    ref = foil_ac(
        dict(
            width_mm=w_mm,
            thickness_um=t_um,
            gap_um=gap_um,
            frequency_hz=freq_hz,
            current_rms_a=i_rms,
        )
    )
    res = solve_2d_eddy_cross_section(
        [
            Conductor2D("top", -w_mm / 2, w_mm / 2, 0.0, t_mm, current_rms_a=i_rms),
            Conductor2D(
                "bottom",
                -w_mm / 2,
                w_mm / 2,
                -gap_mm - t_mm,
                -gap_mm,
                role="return",
                current_rms_a=-i_rms,
            ),
        ],
        frequency_hz=freq_hz,
        temp_c=20.0,
        roughness_model="smooth",
        roughness="smooth",
        cells_per_skin=5.0,
        include_proximity_breakdown=False,
    )
    assert res["closed_loop"] is True
    assert res["return_closure_mode"] == "closed_loop"
    assert res["energy_rel_error"] < 1e-6
    assert res["kcl_rel_error"] < 1e-6
    ratio_2d = res["conductors"][0]["rac_ohm_m"] / res["conductors"][0]["rdc_ohm_m"]
    ratio_1d = ref["parallel"]["ratio"]
    assert abs(ratio_2d - ratio_1d) / ratio_1d < 0.015


def test_2d_proximity_effect_and_passive_victim_eddy_loss():
    from eprjphys.solvers.foil_ac_2d import Conductor2D, solve_2d_eddy_cross_section

    def pair_solve(gap_mm: float):
        w_mm, t_mm = 0.25, 0.035
        return solve_2d_eddy_cross_section(
            [
                Conductor2D("sig", -w_mm / 2, w_mm / 2, 0.0, t_mm, current_rms_a=1.0),
                Conductor2D(
                    "ret",
                    w_mm / 2 + gap_mm,
                    w_mm / 2 + gap_mm + w_mm,
                    0.0,
                    t_mm,
                    role="return",
                    current_rms_a=-1.0,
                ),
            ],
            frequency_hz=50e6,
            temp_c=25.0,
            roughness_model="smooth",
            roughness="smooth",
        )

    tight = pair_solve(0.06)
    loose = pair_solve(0.80)
    prox = tight["proximity_breakdown"]
    assert prox["coupled_total_loss_w_m"] > prox["isolated_total_loss_w_m"]
    assert prox["proximity_excess_loss_w_m"] > 0.0
    assert tight["joule_power_w_m"] > loose["joule_power_w_m"]

    # Passive coplanar victim (I = 0) experiences circulating eddy loss.
    with_victim = solve_2d_eddy_cross_section(
        [
            Conductor2D("sig", -0.15, 0.15, 0.0, 0.035, current_rms_a=1.0),
            Conductor2D("gnd", -1.5, 1.5, -0.235, -0.200, role="return", current_rms_a=-1.0),
            Conductor2D("victim", 0.25, 0.55, 0.0, 0.035, role="victim", current_rms_a=0.0),
        ],
        frequency_hz=80e6,
        temp_c=25.0,
        roughness_model="smooth",
        roughness="smooth",
        include_proximity_breakdown=False,
    )
    assert with_victim["conductors"][2]["loss_w_m"] > 0.0
    assert with_victim["energy_rel_error"] < 1e-6


@pytest.mark.parametrize("freq_hz", [0.0, 1e6, 50e6])
def test_2d_impedance_matrix_reciprocity(freq_hz):
    from eprjphys.solvers.foil_ac_2d import Conductor2D, solve_2d_eddy_cross_section

    res = solve_2d_eddy_cross_section(
        [
            Conductor2D("a", -0.2, 0.0, 0.0, 0.035, current_rms_a=1.0),
            Conductor2D("b", 0.15, 0.55, 0.02, 0.090, role="aggressor", current_rms_a=-1.0),
        ],
        frequency_hz=freq_hz,
        temp_c=25.0,
        roughness_model="smooth",
        roughness="smooth",
        include_proximity_breakdown=False,
    )
    z_re = np.asarray(res["z_real_ohm_m"])
    z_im = np.asarray(res["z_imag_ohm_m"])
    z_mat = z_re + 1j * z_im
    assert z_mat.shape == (2, 2)
    assert abs(z_mat[0, 1] - z_mat[1, 0]) / abs(z_mat[0, 0]) < 1e-8
    assert res["z_reciprocity_rel_error"] < 1e-8
    l_mat = np.asarray(res["l_matrix_h_m"])
    assert abs(l_mat[0, 1] - l_mat[1, 0]) / abs(l_mat[0, 0]) < 1e-8


def test_2d_edge_mesh_convergence_three_levels():
    from eprjphys.solvers.foil_ac_2d import Conductor2D, solve_2d_eddy_cross_section

    res = solve_2d_eddy_cross_section(
        [
            Conductor2D("sig", -0.25, 0.25, 0.0, 0.070, current_rms_a=1.0),
            Conductor2D("ret", -1.5, 1.5, -0.270, -0.200, role="return", current_rms_a=-1.0),
        ],
        frequency_hz=50e6,
        temp_c=25.0,
        roughness_model="huray",
        roughness="hvlp",
        cells_per_skin=4.0,
        include_proximity_breakdown=False,
        convergence_levels=3,
    )
    conv_r = res["convergence"]["rac_ohm_m"]
    assert conv_r["levels"] == 3
    assert conv_r["converged"] is True
    assert conv_r["observed_order"] > 0.0
    assert conv_r["gci_rel"] < 0.01


def test_2d_temperature_and_roughness_models():
    from eprjphys.solvers.foil_ac_2d import Conductor2D, solve_2d_eddy_cross_section
    from eprjphys.solvers.multiphysics_core.materials import copper_resistivity

    conds = [
        Conductor2D("sig", -0.2, 0.2, 0.0, 0.035, current_rms_a=1.0),
        Conductor2D("ret", -1.5, 1.5, -0.235, -0.200, role="return", current_rms_a=-1.0),
    ]
    r20 = solve_2d_eddy_cross_section(
        conds, frequency_hz=0.0, temp_c=20.0, roughness_model="smooth", roughness="smooth",
        include_proximity_breakdown=False,
    )
    r100 = solve_2d_eddy_cross_section(
        conds, frequency_hz=0.0, temp_c=100.0, roughness_model="smooth", roughness="smooth",
        include_proximity_breakdown=False,
    )
    assert r20["rho_ohm_m"] == pytest.approx(copper_resistivity(20.0))
    assert r100["rho_ohm_m"] == pytest.approx(copper_resistivity(100.0))
    assert r100["rdc_ohm_m"] / r20["rdc_ohm_m"] == pytest.approx(1.0 + 0.00393 * 80.0, rel=1e-9)

    smooth_ac = solve_2d_eddy_cross_section(
        conds, frequency_hz=100e6, temp_c=25.0, roughness_model="smooth", roughness="smooth",
        include_proximity_breakdown=False,
    )
    huray_ac = solve_2d_eddy_cross_section(
        conds, frequency_hz=100e6, temp_c=25.0, roughness_model="huray", roughness="standard_ed",
        include_proximity_breakdown=False,
    )
    groisse_ac = solve_2d_eddy_cross_section(
        conds, frequency_hz=100e6, temp_c=25.0, roughness_model="groisse", roughness="standard_ed",
        include_proximity_breakdown=False,
    )
    assert huray_ac["rac_ohm_m"] > smooth_ac["rac_ohm_m"]
    assert groisse_ac["rac_ohm_m"] > smooth_ac["rac_ohm_m"]
    assert huray_ac["energy_rel_error"] < 1e-6
    assert groisse_ac["energy_rel_error"] < 1e-6
    # Midpoint quadrature (1-pt/cell) agrees within a few percent at cps=5 while exact
    # FEM conservation holds to < 1e-6.
    mid_err = (
        abs(huray_ac["joule_power_midpoint_w_m"] - huray_ac["port_real_power_w_m"])
        / huray_ac["port_real_power_w_m"]
    )
    assert mid_err < 0.05


def test_2d_isolated_conductor_return_box_disclosure():
    from eprjphys.solvers.foil_ac_2d import Conductor2D, solve_2d_eddy_cross_section

    res = solve_2d_eddy_cross_section(
        [Conductor2D("solo", -0.5, 0.5, 0.0, 0.070, current_rms_a=1.0)],
        frequency_hz=10e6,
        temp_c=25.0,
        roughness_model="smooth",
        roughness="smooth",
    )
    assert res["closed_loop"] is False
    assert res["return_closure_mode"] == "asymptotic_return_box"
    assert res["box_scale_actual"] >= 10.0
    assert res["energy_rel_error"] < 1e-6
    prov = res["provenance"]
    assert prov["confidence_level"] == "screen_only"
    bounds_text = prov["validity_bounds"] + prov["failure_conditions"]
    assert any("external L" in s or "inductance" in s.lower() for s in bounds_text)


def test_2d_board_trace_ac_study_demo_board():
    from eprjphys.adapters import load_board
    from eprjphys.demo import demo_board_path
    from eprjphys.solvers.foil_ac_2d import board_trace_ac_study

    board = load_board(demo_board_path())
    res = board_trace_ac_study(
        board,
        "USB_D+_PA12",
        frequency_hz=50e6,
        current_rms_a=1.0,
        temp_c=55.0,
        roughness_model="huray",
        include_fields=True,
    )
    assert res["net"] == "USB_D+_PA12"
    assert res["has_explicit_return"] is True
    assert res["closed_loop"] is True
    assert res["nearby_victim_count"] >= 1
    assert res["trace_rac_ohm_m"] > res["trace_rdc_ohm_m"]
    assert res["energy_rel_error"] < 1e-6
    assert res["kcl_rel_error"] < 1e-6
    assert res["conservation"]["passed"] is True
    assert res["provenance"]["model_basis"] == "numerical"
    assert res["temperature_comparison"]["temp_rac_delta_pct"] > 0.0
    assert res["fields"]["j_max_a_per_mm2"] > 0.0
    assert len(res["fields"]["x_edges_mm"]) >= 10


def test_2d_validation_rejects_bad_inputs():
    from eprjphys.adapters import load_board
    from eprjphys.demo import demo_board_path
    from eprjphys.solvers.foil_ac_2d import (
        Conductor2D,
        board_trace_ac_study,
        solve_2d_eddy_cross_section,
    )

    with pytest.raises(ValueError):
        solve_2d_eddy_cross_section([], frequency_hz=1e6)
    with pytest.raises(ValueError):
        solve_2d_eddy_cross_section(
            [Conductor2D("a", 0, 1, 0, 1, current_rms_a=1.0)],
            frequency_hz=1e6,
            temp_c=-300.0,
        )
    with pytest.raises(ValueError):
        solve_2d_eddy_cross_section(
            [Conductor2D("a", 0, 1, 0, 1, current_rms_a=1.0)],
            frequency_hz=1e6,
            box_scale=5.0,
        )
    with pytest.raises(ValueError):
        solve_2d_eddy_cross_section(
            [
                Conductor2D("a", 0, 1, 0, 1, current_rms_a=1.0),
                Conductor2D("b", 0.5, 1.5, 0.2, 0.8, current_rms_a=-1.0),
            ],
            frequency_hz=1e6,
        )
    board = load_board(demo_board_path())
    with pytest.raises(ValueError):
        board_trace_ac_study(board, "NO_SUCH_NET_XYZ", frequency_hz=1e6)


def test_2d_port_group_parallel_return_rdc_consistency():
    from eprjphys.solvers.foil_ac_2d import Conductor2D, solve_2d_eddy_cross_section

    conds = [
        Conductor2D("sig", -0.1, 0.1, 0.0, 0.035, current_rms_a=1.0),
        Conductor2D(
            "ret_sliver",
            0.2,
            0.25,
            0.0,
            0.035,
            role="return",
            current_rms_a=-1.0,
            port_group="ret",
        ),
        Conductor2D(
            "ret_plane",
            -5.0,
            5.0,
            -0.235,
            -0.200,
            role="return",
            current_rms_a=0.0,
            port_group="ret",
        ),
    ]
    res_dc = solve_2d_eddy_cross_section(
        conds,
        frequency_hz=0.0,
        roughness_model="smooth",
        roughness="smooth",
        include_proximity_breakdown=False,
    )
    res_ac = solve_2d_eddy_cross_section(
        conds,
        frequency_hz=50e6,
        roughness_model="huray",
        roughness="hvlp",
        include_proximity_breakdown=False,
    )
    assert res_dc["rac_ohm_m"] == pytest.approx(res_dc["rdc_ohm_m"], rel=1e-12)
    assert res_dc["ac_to_dc_ratio"] == pytest.approx(1.0, rel=1e-12)
    assert res_ac["ac_to_dc_ratio"] >= 1.0 - 1e-12


@pytest.mark.parametrize("net", ["PB3", "PA6", "PA8", "PC13"])
def test_2d_demo_board_nets_dc_unity_and_ac_monotonic(net):
    from eprjphys.adapters import load_board
    from eprjphys.demo import demo_board_path
    from eprjphys.solvers.foil_ac_2d import board_trace_ac_study

    board = load_board(demo_board_path())
    res_dc = board_trace_ac_study(
        board, net, frequency_hz=0.0, current_rms_a=1.0, include_fields=False
    )
    res_ac = board_trace_ac_study(
        board, net, frequency_hz=100e6, current_rms_a=1.0, include_fields=False
    )
    assert res_dc["rac_ohm_m"] == pytest.approx(res_dc["rdc_ohm_m"], rel=1e-9)
    assert res_dc["ac_to_dc_ratio"] == pytest.approx(1.0, rel=1e-9)
    assert res_ac["ac_to_dc_ratio"] >= 1.0 - 1e-9
