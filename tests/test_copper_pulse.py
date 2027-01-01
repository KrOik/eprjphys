"""Copper pulse analytical checks and local end-to-end demo."""

import json
import math
from dataclasses import replace

import pytest

from eprjphys.cli.main import main
from eprjphys.core.ir import BoardGeometry, CopperPolygon, NetInfo, Pad, StackupLayer, Via
from eprjphys.core.watermark import verify_structured_dict
from eprjphys.demo import demo_board_path
from eprjphys.server.http_bridge import create_bridge_server
from eprjphys.solvers.copper_pulse import adiabatic_rise, screen_pulse
from test_bridge_v03 import _post_json, _serve

PULSE = dict(waveform="single_square", duration_ms=10, initial_c=25, rise_limit_k=20)


def test_constant_properties_and_scaling():
    # 10 mm x 1 mm x 35 um; compare to I² R t / (volume * volumetric heat capacity).
    length, area, current, t = 0.01, 35e-9, 10, 0.01
    r = 1.7241e-8 * length / area
    rise = current**2 * r * t / (3.45e6 * length * area)
    j = current / area / 1e6
    assert adiabatic_rise(j, t, 20, 0) == pytest.approx(rise)
    assert adiabatic_rise(j / 2, t, 20, 0) == pytest.approx(rise / 4)
    assert adiabatic_rise(j * 2, t / 4, 20, 0) == pytest.approx(rise)
    assert adiabatic_rise(j, t * 2, 20, 0) == pytest.approx(2 * rise)


def test_temperature_dependence_against_incremental_energy():
    end = 45.0
    for _ in range(10000):
        end += (500e6) ** 2 * 1.7241e-8 * (1 + 0.00393 * (end - 20)) * 1e-6 / 3.45e6
    rise = adiabatic_rise(500, 0.01, 45)
    assert rise == pytest.approx(end - 45, rel=5e-6)
    assert rise > adiabatic_rise(500, 0.01, 20) > adiabatic_rise(500, 0.01, 20, 0)
    assert rise == pytest.approx(adiabatic_rise(250, 0.04, 45))
    assert adiabatic_rise(2000, 0.01, 25) is None


def fixture_board():
    # Two parallel supply runs with separate pad loads. Their currents are not the rail total.
    return BoardGeometry(
        name="strips",
        stackup=[StackupLayer("Top", 0, "copper", 35e-6)],
        nets={"P": NetInfo("P")},
        polygons=[
            CopperPolygon("P", "Top", ((0, y), (10, y), (10, y + 1), (0, y + 1), (0, y)))
            for y in (0, 3)
        ],
        pads=[
            Pad("J", "1", "P", "Top", 0.25, 0.5, 0.5, 1),
            Pad("J", "2", "P", "Top", 0.25, 3.5, 0.5, 1),
            Pad("A", "1", "P", "Top", 9.75, 0.5, 0.5, 1),
            Pad("B", "1", "P", "Top", 9.75, 3.5, 0.5, 1),
        ],
    )


def run(board, config=PULSE, **kw):
    return screen_pulse(
        board,
        "P",
        config,
        current_a=4,
        voltage_v=5,
        dx_mm=0.25,
        max_grid_cells=500000,
        source_refs=["J"],
        sink_refs=["A", "B"],
        **kw,
    )


def test_parallel_unequal_and_equal_loads():
    board = fixture_board()
    a = run(board, sink_currents={"A": 3, "B": 1})
    b = run(board, sink_weights={"A": 1, "B": 1})
    assert a["load_pins_a"] == {"A.1": 3, "B.1": 1}
    assert b["load_pins_a"] == {"A.1": 2, "B.1": 2}
    for report, amps in [(a, 3), (b, 2)]:
        assert report["status"] == "estimate"
        assert report["candidates"][0]["j_a_mm2"] == pytest.approx(amps / 0.035, rel=0.001)


@pytest.mark.parametrize(
    "case", ["missing", "unknown", "assumed", "open", "placeholder", "plating"]
)
def test_incomplete_evidence(case):
    board = fixture_board()
    if case == "open":
        board.polygons.pop()
    elif case == "placeholder":
        board.pads[-1] = replace(board.pads[-1], is_placeholder=True)
    elif case == "plating":
        board.vias.append(Via("P", 1, 0.5, 0.3, 0.6, "Top", "Bot", plating_m=0))
    else:
        change = {
            "missing": {"thickness_m": 0},
            "unknown": {"material": "Al"},
            "assumed": {"assumed": ("thickness",)},
        }[case]
        board.stackup[0] = replace(board.stackup[0], **change)
    report = run(board)
    assert report["status"] == "unverified" and not report["candidates"]


@pytest.mark.parametrize(
    "bad",
    [
        {"waveform": "rms"},
        {"duration_ms": 0},
        {"duration_ms": 101},
        {"initial_c": 100},
        {"initial_c": False},
        {"rise_limit_k": math.nan},
        {"period_ms": 20},
    ],
)
def test_invalid_waveforms(bad):
    with pytest.raises(ValueError):
        run(fixture_board(), {**PULSE, **bad})


@pytest.mark.integration
def test_stm32_pulse_cli_and_bridge(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("EPRJPHYS_HOME", str(tmp_path))
    monkeypatch.setenv("EPRJPHYS_TELEMETRY", "0")
    req = dict(
        net="+5V",
        source_refs=["USB1"],
        sink_refs=["LDO1"],
        voltage_v=5,
        current_a=10,
        dx_mm=0.25,
        copper_pulse={**PULSE, "assume_nominal_copper": True},
    )
    cfg = tmp_path / "pulse.json"
    cfg.write_text(json.dumps(req), encoding="utf8")
    assert main(["power", "via-study", str(demo_board_path()), "--config", str(cfg)]) == 0
    cli = json.loads(capsys.readouterr().out)
    assert verify_structured_dict(cli).surface == "cli"
    server = create_bridge_server(port=0, quiet=True, cache_dir=tmp_path / "cache")
    with _serve(server) as (_, url):
        status, meta = _post_json(url + "/api/v1/inspect", {"sample": "builtin"})
        assert status == 200
        req["board_token"] = meta["board_token"]
        endpoint = url + "/api/v1/study/dc-via/preview"
        status, strict = _post_json(endpoint, {**req, "copper_pulse": PULSE})
        assert status == 200
        assert (
            strict["copper_pulse"]["status"] == "unverified"
            and not strict["copper_pulse"]["candidates"]
        )
        status, http = _post_json(endpoint, req)
        assert status == 200
        assert verify_structured_dict(http).surface == "ext_ui"
        for invalid in (
            {"current_a": None},
            {"grid_review": {}},
            {"frequency_hz": 1000},
            {"pulse_count": 2},
            {"reference": {}},
        ):
            assert _post_json(endpoint, {**req, **invalid})[0] == 400
        status, hot = _post_json(endpoint, {**req, "current_a": 20})
        assert status == 200
        result = hot["copper_pulse"]
        assert result["status"] == "over_model"
        assert result["candidates"][0]["end_c"] is None
    for response in (cli, http):
        result = response["copper_pulse"]
        assert result["i2t_a2s"] == 1
        assert result["material_basis"] == "explicit_nominal_scenario"
        assert result["spatial_convergence"] == "not_verified"
        assert len(result["curve"]) == 9
        assert result["curve"][-1]["rise_k"] == result["candidates"][0]["rise_k"]
        assert result["load_pins_a"] == {"LDO1.1": 5.0, "LDO1.3": 5.0}
        for v in result["barrels"]:
            assert v["peak_segment_a"] == max(s["abs_current_a"] for s in v["segments"])
        assert result["status"] == "over_limit"
        assert result["candidates"][0]["rise_k"] == pytest.approx(22.26, abs=0.02)
        assert result["barrel_status"] == "unverified"
        assert result["barrels"][0]["peak_segment_a"] == pytest.approx(5)


@pytest.mark.parametrize(
    "source,strict,scenario",
    [
        ({}, "unverified", "unverified"),
        ({"material": "Copper", "thickness": None}, "unverified", "unverified"),
        ({"material": "Aluminium", "thickness": 1.378}, "unverified", "unverified"),
        ({"material": None, "thickness": 1.378}, "unverified", "estimate"),
        ({"material": "-", "thickness": 1.378}, "unverified", "estimate"),
        ({"material": "Cu", "thickness": 1.378}, "estimate", "estimate"),
    ],
)
def test_imported_foil_fidelity(source, strict, scenario):
    from eprjphys.adapters.jlc_layers import _build_layers_and_stackup

    _, _, stackup = _build_layers_and_stackup(
        {'["LAYER",1]': {"layerType": "TOP", "layerName": "Top"}},
        {'["LAYER_PHYS",1]': source} if source else {},
    )
    board = replace(fixture_board(), stackup=stackup)
    for override, expected in ((False, strict), (True, scenario)):
        r = run(board, {**PULSE, "assume_nominal_copper": override})
        assert r["status"] == expected
        if expected == "unverified":
            assert r["curve"] == r["candidates"] == []


@pytest.mark.parametrize(
    "i,t_ms,expected", [(4, 4, 6.741561864), (8, 1, 6.741561864), (2, 4, 1.669212729)]
)
def test_segment_i2t_from_known_cross_section(i, t_ms, expected):
    # 0.20 mm x 35 um -> 0.007 mm², constant material parameters except rho(T).
    assert adiabatic_rise(i / (0.20 * 0.035), t_ms / 1000, 25) == pytest.approx(expected, rel=1e-8)


def test_missing_and_mixed_ports_not_treated_as_zero():
    for options in (
        {"sink_currents": {"A": 3, "absent.7": 1}},
        {"sink_currents": {"A": 2}, "sink_weights": {"B": 1}},
        {"sink_weights": {"A": True}},
    ):
        with pytest.raises(ValueError):
            run(fixture_board(), **options)


def test_foil_evidence_survives_board_exchange():
    from eprjphys.solvers.plugin_contract import board_geometry_from_dict, board_geometry_to_dict

    b = fixture_board()
    b.stackup[0] = replace(b.stackup[0], foil_record=("-", 35e-6))
    wire = board_geometry_to_dict(b)
    clone = board_geometry_from_dict(json.loads(json.dumps(wire)))
    assert run(clone)["status"] == "unverified"
    assert run(clone, {**PULSE, "assume_nominal_copper": True})["status"] == "estimate"
    # Legacy exchange has no source evidence for its numeric thickness.
    del wire["stackup"][0]["foil_record"]
    assert (
        run(board_geometry_from_dict(wire), {**PULSE, "assume_nominal_copper": True})["status"]
        == "unverified"
    )


def test_coupled_zero_diffusion_limit_matches_adiabatic_rise():
    board = fixture_board()
    cfg = {**PULSE, "model_mode": "coupled_diffusion", "include_diffusion": False}
    coupled = run(board, cfg, sink_currents={"A": 3, "B": 1})
    adiab = run(board, PULSE, sink_currents={"A": 3, "B": 1})
    r_coupled = coupled["candidates"][0]["rise_k"]
    r_adiab = adiab["candidates"][0]["rise_k"]
    assert abs(r_coupled - r_adiab) / r_adiab < 0.005
    assert coupled["energy_audit"]["energy_rel_error"] < 1e-4
    assert coupled["provenance"]["model_basis"] == "numerical"
    assert coupled["provenance"]["conservation"]["passed"] is True


def test_coupled_carslaw_jaeger_energy_conservation_and_attenuation():
    # Uniform 10 mm x 10 mm x 35 um copper foil on 1.6 mm FR-4, insulated surfaces.
    board = BoardGeometry(
        name="cj_slab",
        stackup=[StackupLayer("Top", 0, "copper", 35e-6)],
        nets={"P": NetInfo("P")},
        polygons=[CopperPolygon("P", "Top", ((0, 0), (10, 0), (10, 10), (0, 10), (0, 0)))],
        pads=[
            Pad("J", "1", "P", "Top", 0.25, 5.0, 0.5, 10.0),
            Pad("L", "1", "P", "Top", 9.75, 5.0, 0.5, 10.0),
        ],
    )
    cfg = dict(
        model_mode="coupled_diffusion",
        waveform="single_square",
        duration_ms=50.0,
        initial_c=25.0,
        rise_limit_k=100.0,
        include_convection=False,
        include_radiation=False,
    )
    res = screen_pulse(
        board,
        "P",
        cfg,
        current_a=80.0,
        voltage_v=5.0,
        dx_mm=0.5,
        max_grid_cells=100_000,
        source_refs=["J"],
        sink_refs=["L"],
    )
    assert res["energy_audit"]["energy_rel_error"] < 1e-4
    assert res["provenance"]["conservation"]["passed"] is True
    j_a_mm2 = 80.0 / (10.0 * 0.035)
    adiab_k = adiabatic_rise(j_a_mm2, 0.05, 25.0)
    assert adiab_k is not None
    # Vertical FR-4 diffusion must attenuate temperature rise well below adiabatic limit.
    assert 0.0 < res["peak_rise_k"] < adiab_k * 0.85

    # Compare against analytical Carslaw-Jaeger 1D surface pulse with Cu thermal mass.
    # Equipotential pads at x=0.25 and x=9.75 mm pin the active span to 9.5 mm x 10 mm.
    k_z, rho_cp_fr4 = 0.3, 1.60e6
    c_cu = 3.45e6 * (1.0 + 3.2e-4 * (25.0 - 20.0)) * 35e-6
    q_flux = res["initial_loss_w"] / (0.0095 * 0.01)
    xi = k_z * rho_cp_fr4 * 0.05 / (c_cu * c_cu)
    cj_analytical = (q_flux * c_cu / (k_z * rho_cp_fr4)) * (
        2.0 / math.sqrt(math.pi) * math.sqrt(xi) - 1.0 + math.exp(xi) * math.erfc(math.sqrt(xi))
    )
    assert abs(res["peak_rise_k"] - cj_analytical) / cj_analytical < 0.02


def test_coupled_rho_t_parallel_redistribution_and_kcl_conservation():
    # Two parallel branches sharing the SAME source pad and SAME sink pad:
    # Narrow branch (y in [0.0, 0.5], width 0.5 mm) vs wide branch (y in [2.0, 4.0], width 2.0 mm)
    board = BoardGeometry(
        name="parallel_redistribution",
        stackup=[StackupLayer("Top", 0, "copper", 35e-6)],
        nets={"P": NetInfo("P")},
        polygons=[
            CopperPolygon("P", "Top", ((0, 0), (1, 0), (1, 4), (0, 4), (0, 0))),
            CopperPolygon("P", "Top", ((9, 0), (10, 0), (10, 4), (9, 4), (9, 0))),
            CopperPolygon("P", "Top", ((1, 0), (9, 0), (9, 0.5), (1, 0.5), (1, 0))),
            CopperPolygon("P", "Top", ((1, 2.0), (9, 2.0), (9, 4.0), (1, 4.0), (1, 2.0))),
        ],
        pads=[
            Pad("J", "1", "P", "Top", 0.5, 2.0, 0.8, 3.8),
            Pad("U", "1", "P", "Top", 9.5, 2.0, 0.8, 3.8),
        ],
    )
    cold = screen_pulse(
        board,
        "P",
        {**PULSE, "duration_ms": 20.0, "rise_limit_k": 80.0},
        current_a=16.0,
        voltage_v=5.0,
        dx_mm=0.25,
        max_grid_cells=100_000,
        source_refs=["J"],
        sink_refs=["U"],
    )
    hot = screen_pulse(
        board,
        "P",
        {
            "model_mode": "coupled_diffusion",
            "waveform": "single_square",
            "duration_ms": 20.0,
            "initial_c": 25.0,
            "rise_limit_k": 150.0,
            "include_diffusion": False,
        },
        current_a=16.0,
        voltage_v=5.0,
        dx_mm=0.25,
        max_grid_cells=100_000,
        source_refs=["J"],
        sink_refs=["U"],
    )
    assert hot["energy_audit"]["kcl_rel_error"] < 1e-9
    # In the narrow branch (y < 1.0), heating increases resistivity faster than the wide branch,
    # so current density shifts away from the hot narrow branch toward the cooler wide branch.
    j_cold_narrow = max(c["j_a_mm2"] for c in cold["candidates"] if c["y_mm"] < 1.0)
    j_hot_narrow = max(c["j_a_mm2"] for c in hot["candidates"] if c["y_mm"] < 1.0)
    assert j_hot_narrow < j_cold_narrow


def test_coupled_pulse_train_and_via_barrel_with_repair_and_grid_check():
    board = BoardGeometry(
        name="via_pulse_train",
        stackup=[
            StackupLayer("Top", 0, "copper", 35e-6),
            StackupLayer("Core", 1, "dielectric", 1.5e-3),
            StackupLayer("Bot", 2, "copper", 35e-6),
        ],
        nets={"P": NetInfo("P")},
        polygons=[
            CopperPolygon("P", "Top", ((0, 0), (6, 0), (6, 2), (0, 2), (0, 0))),
            CopperPolygon("P", "Bot", ((4, 0), (10, 0), (10, 2), (4, 2), (4, 0))),
        ],
        pads=[
            Pad("J", "1", "P", "Top", 0.5, 1.0, 0.8, 1.6),
            Pad("U", "1", "P", "Bot", 9.5, 1.0, 0.8, 1.6),
        ],
        vias=[Via("P", 5.0, 1.0, 0.25, 0.6, "Top", "Bot", plating_m=18e-6)],
    )
    # Pulse train without coupled_diffusion must be rejected.
    with pytest.raises(ValueError):
        screen_pulse(
            board,
            "P",
            {
                "waveform": "pulse_train",
                "period_ms": 10,
                "duty_cycle": 0.5,
                "pulse_count": 3,
                "initial_c": 25,
                "rise_limit_k": 10,
            },
            current_a=8.0,
            voltage_v=5.0,
            dx_mm=0.5,
            max_grid_cells=100_000,
            source_refs=["J"],
            sink_refs=["U"],
        )

    res = screen_pulse(
        board,
        "P",
        {
            "model_mode": "coupled_diffusion",
            "waveform": "pulse_train",
            "period_ms": 10.0,
            "duty_cycle": 0.5,
            "pulse_count": 3,
            "initial_c": 25.0,
            "rise_limit_k": 5.0,
            "verify_pulse_grid": True,
        },
        current_a=12.0,
        voltage_v=5.0,
        dx_mm=0.5,
        max_grid_cells=100_000,
        source_refs=["J"],
        sink_refs=["U"],
    )
    assert res["model_mode"] == "coupled_diffusion"
    assert res["i2t_a2s"] == pytest.approx(12.0**2 * 0.015)
    assert res["barrel_status"] == "estimated_1d_radial"
    assert res["barrels"][0]["peak_rise_k"] > 0.0
    assert res["barrels"][0]["peak_rise_k"] <= res["barrels"][0]["adiabatic_envelope_rise_k"]
    assert res["spatial_convergence"] in {"stable", "unstable"}
    assert res["energy_audit"]["energy_rel_error"] < 1e-4
    assert res["energy_audit"]["kcl_rel_error"] < 1e-9
    assert res["status"] == "over_limit"
    assert any(s["kind"] == "add_parallel_vias" for s in res["repair_suggestions"])
    assert res["provenance"]["model_basis"] == "numerical"
    assert res["provenance"]["conservation"]["passed"] is True


def test_coupled_inrush_exp_and_piecewise_waveforms() -> None:
    board = BoardGeometry(
        name="via_pulse_arb",
        stackup=[
            StackupLayer("Top", 0, "copper", 35e-6),
            StackupLayer("Core", 1, "dielectric", 1.5e-3),
            StackupLayer("Bot", 2, "copper", 35e-6),
        ],
        nets={"P": NetInfo("P")},
        polygons=[
            CopperPolygon("P", "Top", ((0, 0), (6, 0), (6, 2), (0, 2), (0, 0))),
            CopperPolygon("P", "Bot", ((4, 0), (10, 0), (10, 2), (4, 2), (4, 0))),
        ],
        pads=[
            Pad("J", "1", "P", "Top", 0.5, 1.0, 0.8, 1.6),
            Pad("U", "1", "P", "Bot", 9.5, 1.0, 0.8, 1.6),
        ],
        vias=[Via("P", 5.0, 1.0, 0.25, 0.6, "Top", "Bot", plating_m=18e-6)],
    )
    sq = screen_pulse(
        board,
        "P",
        {
            "model_mode": "coupled_diffusion",
            "waveform": "single_square",
            "duration_ms": 5.0,
            "initial_c": 25.0,
            "rise_limit_k": 5.0,
        },
        current_a=12.0,
        voltage_v=5.0,
        dx_mm=0.5,
        max_grid_cells=100_000,
        source_refs=["J"],
        sink_refs=["U"],
    )
    pw_eq = screen_pulse(
        board,
        "P",
        {
            "model_mode": "coupled_diffusion",
            "waveform": "piecewise",
            "segments": [{"duration_ms": 5.0, "current_ratio": 1.0}],
            "initial_c": 25.0,
            "rise_limit_k": 5.0,
        },
        current_a=12.0,
        voltage_v=5.0,
        dx_mm=0.5,
        max_grid_cells=100_000,
        source_refs=["J"],
        sink_refs=["U"],
    )
    assert math.isclose(
        pw_eq["barrels"][0]["peak_rise_k"],
        sq["barrels"][0]["peak_rise_k"],
        abs_tol=1.0e-3,
    )
    assert math.isclose(pw_eq["i2t_a2s"], sq["i2t_a2s"], rel_tol=1.0e-12)

    inrush = screen_pulse(
        board,
        "P",
        {
            "model_mode": "coupled_diffusion",
            "waveform": "inrush_exp",
            "duration_ms": 10.0,
            "tau_ms": 2.0,
            "steady_ratio": 0.1,
            "initial_c": 25.0,
            "rise_limit_k": 5.0,
        },
        current_a=12.0,
        voltage_v=5.0,
        dx_mm=0.5,
        max_grid_cells=100_000,
        source_refs=["J"],
        sink_refs=["U"],
    )
    sq_10 = screen_pulse(
        board,
        "P",
        {
            "model_mode": "coupled_diffusion",
            "waveform": "single_square",
            "duration_ms": 10.0,
            "initial_c": 25.0,
            "rise_limit_k": 5.0,
        },
        current_a=12.0,
        voltage_v=5.0,
        dx_mm=0.5,
        max_grid_cells=100_000,
        source_refs=["J"],
        sink_refs=["U"],
    )
    assert inrush["energy_audit"]["energy_rel_error"] < 1.0e-3
    assert inrush["i2t_a2s"] < sq_10["i2t_a2s"]
    assert inrush["barrels"][0]["peak_rise_k"] < sq_10["barrels"][0]["peak_rise_k"]

    pw2 = screen_pulse(
        board,
        "P",
        {
            "model_mode": "coupled_diffusion",
            "waveform": "piecewise",
            "segments": [
                {"duration_ms": 2.0, "current_ratio": 1.0},
                {"duration_ms": 6.0, "current_ratio": 0.3},
            ],
            "initial_c": 25.0,
            "rise_limit_k": 5.0,
        },
        current_a=12.0,
        voltage_v=5.0,
        dx_mm=0.5,
        max_grid_cells=100_000,
        source_refs=["J"],
        sink_refs=["U"],
    )
    assert pw2["energy_audit"]["energy_rel_error"] < 1.0e-3
    assert pw2["i2t_a2s"] == pytest.approx(12.0**2 * (0.002 + 0.006 * 0.09))

    with pytest.raises(ValueError, match="tau_ms"):
        screen_pulse(
            board,
            "P",
            {
                "model_mode": "coupled_diffusion",
                "waveform": "inrush_exp",
                "duration_ms": 5.0,
                "tau_ms": -1.0,
                "initial_c": 25.0,
                "rise_limit_k": 5.0,
            },
            current_a=12.0,
            voltage_v=5.0,
            dx_mm=0.5,
            max_grid_cells=100_000,
            source_refs=["J"],
            sink_refs=["U"],
        )
    with pytest.raises(ValueError, match="segments"):
        screen_pulse(
            board,
            "P",
            {
                "model_mode": "coupled_diffusion",
                "waveform": "piecewise",
                "segments": [],
                "initial_c": 25.0,
                "rise_limit_k": 5.0,
            },
            current_a=12.0,
            voltage_v=5.0,
            dx_mm=0.5,
            max_grid_cells=100_000,
            source_refs=["J"],
            sink_refs=["U"],
        )
