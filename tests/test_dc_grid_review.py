"""DC verification: analytical end-face strip, barrel crowding and public demo."""

import json
from dataclasses import replace

import pytest
from shapely.geometry import LineString

from eprjphys.cli.main import main
from eprjphys.core.ir import Pad
from eprjphys.core.watermark import verify_structured_dict
from eprjphys.demo import demo_board_path
from eprjphys.server.http_bridge import create_bridge_server
from eprjphys.solvers import TerminalSpec, copper_resistivity
from eprjphys.solvers import dc_grid_review as grid
from test_bridge_v03 import _post_json, _serve
from test_field_studies import board_case


def coupon(via=False, **options):
    board = board_case()
    if not via:
        board.vias.clear()
        board.stackup = board.stackup[:1]
        board.polygons = board.polygons[:1]
    src = TerminalSpec("source", "Top", LineString([(0, 0), (0, 8)]), voltage_v=3.3)
    load = TerminalSpec(
        "load", "Bot" if via else "Top", LineString([(16, 0), (16, 8)]), current_a=1
    )
    return grid.review_dc_grid(board, "GND", [src], [load], **options)


def test_strip_physical_and_cell_centre_answers():
    result = coupon(levels=4)
    assert result["status"] == "stable"
    exact = 1e3 * copper_resistivity(25) * 16 / (8 * 35e-6)
    errors = []
    for row in result["levels"]:
        value = row["values"]["port/load"]
        assert value == pytest.approx(exact * (16 - row["dx_mm"]) / 16, rel=1e-7)
        errors.append(abs(value - exact))
    assert errors == pytest.approx([exact / n for n in (32, 64, 128, 256)], rel=1e-5)


def test_barrel_current_and_drop_do_not_certify_density():
    result = coupon(via=True, levels=4)
    assert all(row["balance"]["passed"] and row["residual"] < 1e-8 for row in result["levels"])
    assert all(row["values"]["via/0"] == pytest.approx(1.0) for row in result["levels"])
    assert result["metrics"]["max_ir_drop_mv"]["status"] == "stable"
    assert result["metrics"]["peak_current_density_a_per_mm2"]["status"] != "stable"
    assert result["status"] == "unstable"


def test_budget_keeps_partial_evidence():
    result = coupon(max_grid_cells=2500)
    assert len(result["levels"]) == 2
    assert result["status"] == "unknown" and result["stop_dx_mm"] == 0.125


@pytest.mark.parametrize(
    "options",
    [
        {"levels": 2},
        {"levels": 7},
        {"levels": True},
        {"relative_tolerance": float("nan")},
        {"max_grid_cells": 500001},
        {"dx_mm": 0},
        {"temp_c": float("inf")},
    ],
)
def test_reject_invalid(options):
    with pytest.raises(ValueError):
        coupon(**options)


@pytest.mark.parametrize(
    ("delta", "expected"),
    [
        ([0.2, -0.1, 0.02], "oscillating"),
        ([0.01, 0.04], "growing"),
        ([0.6, 0.01], "outside"),
        ([0.1], "unknown"),
        ([0.1, 0.04], "stable"),
    ],
)
def test_trend(delta, expected):
    assert grid._trend([dict(delta=d, within=abs(d) < 0.5) for d in delta], 0.01) == expected


@pytest.mark.parametrize(
    ("fault", "expected"),
    [
        ("topology", "incomparable"),
        ("residual", "failed"),
        ("missing", "unknown"),
        ("balance", "failed"),
        ("failure", "failed"),
    ],
)
def test_interrupted_series(monkeypatch, fault, expected):
    original = grid._sample

    def changed(*args):
        row, metrics, domain, signature = original(*args)
        if row["dx_mm"] < 0.5:
            if fault == "topology":
                signature = ()
            elif fault == "missing":
                row["balance"] = None
            elif fault == "residual":
                row["residual"] = 0.1
            elif fault == "balance":
                row["balance"]["passed"] = False
            else:
                raise RuntimeError("solver")
        return row, metrics, domain, signature

    monkeypatch.setattr(grid, "_sample", changed)
    result = coupon()
    assert result["status"] == expected
    assert len(result["levels"]) <= 2
    assert all(m["status"] == "unknown" for m in result["metrics"].values())


@pytest.mark.integration
def test_demo_http_and_cli(tmp_path, monkeypatch, capsys):
    monkeypatch.setenv("EPRJPHYS_HOME", str(tmp_path))
    monkeypatch.setenv("EPRJPHYS_TELEMETRY", "0")
    req = dict(
        net="+5V",
        source_refs=["USB1"],
        sink_refs=["LDO1"],
        current_a=1.0,
        voltage_v=5.0,
        ambient_temp_c=25.0,
        dx_mm=0.5,
        grid_review={"levels": 3},
    )
    cfg = tmp_path / "config.json"
    cfg.write_text(json.dumps(req), encoding="utf8")
    assert main(["power", "via-study", str(demo_board_path()), "--config", str(cfg)]) == 0
    cli = json.loads(capsys.readouterr().out)
    assert verify_structured_dict(cli).surface == "cli"
    server = create_bridge_server(port=0, quiet=True, cache_dir=tmp_path / "cache")
    with _serve(server) as (_, url):
        status, meta = _post_json(url + "/api/v1/inspect", {"sample": "builtin"})
        assert status == 200
        endpoint = url + "/api/v1/study/dc-via/preview"
        req["board_token"] = meta["board_token"]
        status, http = _post_json(endpoint, req)
        assert status == 200
        assert verify_structured_dict(http).surface == "ext_ui"
        for bad in (
            {"grid_review": {"levels": 2}},
            {"port_radius_mm": 0.1},
            {"candidate_vias": []},
            {"reference_voltage_v": 4.9},
        ):
            assert _post_json(endpoint, {**req, **bad})[0] == 400
    for result in (cli, http):
        g = result["grid_review"]
        assert g["status"] == "unstable"
        assert [r["grid_cells"] for r in g["levels"]] == [4784, 19136, 76544]
        assert g["load_pins_a"] == {"LDO1.1": 0.5, "LDO1.3": 0.5}
        key = "max_ir_drop_mv"
        assert [r["values"][key] for r in g["levels"]] == pytest.approx(
            [9.31588, 8.75955, 8.53785], abs=0.001
        )
        assert not g["levels"][1]["differences"][key]["within"]
        assert g["levels"][2]["differences"][key]["within"]
        assert g["metrics"][key]["status"] == "outside"


@pytest.mark.parametrize("series", [(100, 104, 108), (100, 102, 104, 106)])
def test_small_steps_cannot_hide_accumulated_drift(monkeypatch, series):
    original = grid._sample

    def sample(*args):
        row, metrics, domain, sig = original(*args)
        value = series[{0.5: 0, 0.25: 1, 0.125: 2, 0.0625: 3}[row["dx_mm"]]]
        key = "max_ir_drop_mv"
        metrics[key] = (value, "mV", 0.01)
        row["values"][key] = value
        return row, metrics, domain, sig

    monkeypatch.setattr(grid, "_sample", sample)
    report = coupon(levels=len(series))
    rule = report["metrics"]["max_ir_drop_mv"]
    assert report["status"] == "unstable" and rule["status"] == "drifting"
    assert all(r["differences"]["max_ir_drop_mv"]["within"] for r in report["levels"][1:])
    assert rule["span"]["delta"] == max(series) - min(series)
    assert rule["span"]["relative"] == pytest.approx(rule["span"]["delta"] / max(series))


@pytest.mark.parametrize("fault", ["source_refs", "sink_refs", "sink_currents", "sink_weights"])
def test_requested_missing_term_or_pin_is_not_silently_redistributed(fault):
    b = board_case()
    b.pads = [Pad("J1", "1", "GND", "Top", 1, 1, 1, 1), Pad("U1", "2", "GND", "Top", 10, 3, 1, 1)]
    opts = dict(source_refs=["J1"], sink_refs=["U1"], v_source=3.3, total_current_a=1)
    if fault.endswith("refs"):
        opts[fault].append("X_MISSING")
    else:
        opts[fault] = {"U1.99": 1}
    with pytest.raises(ValueError, match="未在该网络"):
        grid.review_dc_grid(b, "GND", **opts)


@pytest.mark.parametrize("fault", ["absent", "wrong-location", "permanently-disconnected"])
def test_missing_or_wrong_via_never_counts_as_stable(monkeypatch, fault):
    original = grid.CachedDCIRModel.solve_with_temperature

    def broken(self, **kwargs):
        result = original(self, **kwargs)
        v = result.via_currents[0]
        if fault == "absent":
            result.via_currents = []
        elif fault == "wrong-location":
            result.via_currents = [replace(v, x_mm=v.x_mm + 1)]
        else:
            result.via_currents = [replace(v, connected=False)]
        return result

    monkeypatch.setattr(grid.CachedDCIRModel, "solve_with_temperature", broken)
    result = coupon(via=True)
    assert result["status"] == "incomparable"
    assert all(m["status"] == "unknown" for m in result["metrics"].values())


def test_layer_tap_reports_each_via_segment():
    b = board_case()
    top, core, bot = b.stackup
    b.stackup = [
        top,
        core,
        replace(top, name="Mid", index=2),
        replace(core, name="Core2", index=3),
        replace(bot, index=4),
    ]
    b.polygons.append(replace(b.polygons[0], layer="Mid"))
    src = [TerminalSpec("s", "Top", (1.5, 3.5), voltage_v=3.3)]
    sinks = [
        TerminalSpec("tap", "Mid", (10.5, 3.5), current_a=0.7),
        TerminalSpec("end", "Bot", (14.5, 3.5), current_a=0.3),
    ]
    r = grid.review_dc_grid(b, "GND", src, sinks)
    assert len(r["levels"]) == 3
    pairs = {tuple(pair): f"via/0/segment/{i}" for i, pair in enumerate(r["vias"][0]["segments"])}
    assert set(pairs) == {("Top", "Mid"), ("Mid", "Bot")}
    for row in r["levels"]:
        assert row["values"][pairs["Top", "Mid"]] == pytest.approx(1)
        assert row["values"][pairs["Mid", "Bot"]] == pytest.approx(0.3)
        assert row["balance"]["passed"]


def test_negative_supply_reports_positive_loss_of_magnitude():
    b = board_case()
    src = [TerminalSpec("s", "Top", (1.5, 3.5), voltage_v=-3.3)]
    sinks = [TerminalSpec("k", "Bot", (14.5, 3.5), current_a=1)]
    r = grid.review_dc_grid(b, "GND", src, sinks)
    assert len(r["levels"]) == 3
    for row in r["levels"]:
        assert row["values"]["port/k"] > 0
        assert row["values"]["port/k"] == pytest.approx(row["values"]["sink_avg_ir_drop_mv"])


def test_missing_design_via_despite_consistent_mesh_and_solver(monkeypatch):
    board = board_case()
    original = grid.CachedDCIRModel.from_board

    def omit_via(b, *args, **kwargs):
        return original(replace(b, vias=[]), *args, **kwargs)

    monkeypatch.setattr(grid.CachedDCIRModel, "from_board", staticmethod(omit_via))
    src = [TerminalSpec("s", "Top", (1.5, 3.5), voltage_v=3.3)]
    loads = [TerminalSpec("k", "Top", (14.5, 3.5), current_a=1)]
    r = grid.review_dc_grid(board, "GND", src, loads)
    assert r["status"] == "incomparable" and not r["levels"]


def test_strip_multilevel_convergence_order_and_richardson():
    result = coupon(levels=4)
    exact = 1e3 * copper_resistivity(25) * 16 / (8 * 35e-6)
    conv = result["metrics"]["port/load"]["convergence"]
    assert conv["status"] == "converged"
    assert 0.95 <= conv["observed_order"] <= 1.05
    assert abs(conv["richardson_extrapolated"] - exact) / exact < 5e-4
    assert conv["gci_rel"] >= 0.0
    prov = result["provenance"]
    assert prov["model_basis"] == "numerical"
    assert prov["confidence_level"] == "verified"
    assert prov["conservation"]["passed"] is True


def test_loop_gnd_review_tracks_dual_nets_and_conservation():
    from eprjphys.core.ir import BoardGeometry, CopperPolygon, NetInfo, StackupLayer, Via

    board = BoardGeometry(
        name="dual_loop",
        stackup=[
            StackupLayer("Top", 0, "copper", 35e-6),
            StackupLayer("Core", 1, "dielectric", 1.5e-3),
            StackupLayer("Bot", 2, "copper", 35e-6),
        ],
        nets={"+5V": NetInfo("+5V"), "GND": NetInfo("GND")},
        polygons=[
            CopperPolygon("+5V", "Top", ((0, 0), (16, 0), (16, 8), (0, 8), (0, 0))),
            CopperPolygon("+5V", "Bot", ((10, 0), (16, 0), (16, 8), (10, 8), (10, 0))),
            CopperPolygon("GND", "Bot", ((0, 0), (16, 0), (16, 8), (0, 8), (0, 0))),
            CopperPolygon("GND", "Top", ((0, 0), (6, 0), (6, 8), (0, 8), (0, 0))),
        ],
        pads=[
            Pad("J1", "1", "+5V", "Top", 1.0, 4.0, 1.0, 2.0),
            Pad("J1", "2", "GND", "Bot", 1.0, 4.0, 1.0, 2.0),
            Pad("U1", "1", "+5V", "Bot", 14.5, 4.0, 1.0, 2.0),
            Pad("U1", "2", "GND", "Top", 14.5, 4.0, 1.0, 2.0),
        ],
        vias=[
            Via("+5V", 12.0, 4.0, 0.3, 0.6, "Top", "Bot"),
            Via("GND", 4.0, 4.0, 0.3, 0.6, "Top", "Bot"),
        ],
    )
    # Give U1 a GND pad on Bot and J1 a GND pad on Top too? Actually U1.2 is on Top,
    # so add a GND polygon around U1 on Top and a via to Bot so GND return via carries current!
    board.polygons.append(
        CopperPolygon("GND", "Top", ((12, 0), (16, 0), (16, 8), (12, 8), (12, 0)))
    )
    board.vias.append(Via("GND", 13.0, 4.0, 0.3, 0.6, "Top", "Bot"))

    r = grid.review_dc_grid(
        board,
        "+5V",
        source_refs=["J1"],
        sink_refs=["U1"],
        v_source=5.0,
        total_current_a=2.0,
        dx_mm=1.0,
        levels=3,
        include_loop_gnd=True,
    )
    assert r["include_loop_gnd"] is True
    assert r["gnd_net"] == "GND"
    assert r["reference_voltages_v"] == {"power": 5.0, "gnd": 0.0}
    assert len(r["levels"]) == 3
    assert "port/pwr/U1.1" in r["metrics"]
    assert "port/gnd/U1__GND__U1.2" in r["metrics"]
    assert "via/pwr/0" in r["metrics"]
    assert "via/gnd/0" in r["metrics"]
    assert "convergence" in r["metrics"]["loop_drop_mv"]
    assert all(row["balance"]["passed"] for row in r["levels"])
    assert r["provenance"]["conservation"]["passed"] is True


def test_review_thermal_grid_multilevel_convergence_and_provenance():
    from eprjphys.solvers.field_verification import review_thermal_grid
    from eprjphys.solvers.thermal_25d import HeatSourceSpec, ThermalMaterialProps

    board = board_case()
    board.vias.clear()
    sources = [
        HeatSourceSpec(
            name="U1",
            layer="Top",
            region=(7.0, 3.0, 2.0, 2.0),
            power_w=0.6,
            theta_jb_c_per_w=8.0,
            tj_max_c=125.0,
        ),
        HeatSourceSpec(
            name="R1",
            layer="Top",
            region=(2.0, 2.0, 1.5, 1.5),
            power_w=0.2,
        ),
    ]
    mats = ThermalMaterialProps(include_radiation=False)
    r = review_thermal_grid(
        board,
        heat_sources=sources,
        dx_mm=1.0,
        levels=3,
        materials=mats,
        relative_tolerance=0.1,
        abs_tol_c=0.5,
    )
    assert len(r["levels"]) == 3
    assert r["device_models"] == {"R1": "surface", "U1": "2r"}
    assert all(row["boundary_converged"] and row["heat_balance_ok"] for row in r["levels"])
    for key in ("peak_temp_rise_c", "junction_rise_c/U1", "board_rise_c/R1"):
        assert key in r["metrics"]
        assert "convergence" in r["metrics"][key]
    assert r["provenance"]["model_basis"] == "numerical"
    assert r["provenance"]["conservation"]["passed"] is True
    with pytest.raises(ValueError):
        review_thermal_grid(board, heat_sources=sources, levels=2)
    with pytest.raises(ValueError):
        review_thermal_grid(board, heat_sources=sources, dx_mm=True)


@pytest.mark.parametrize(
    ("series", "expected_conv"),
    [
        ((10.0, 10.10, 10.25), "diverging"),
        ((10.0, 10.20, 10.15), "oscillating"),
        ((10.0, 10.20, 10.20), "non_asymptotic"),
    ],
)
def test_review_thermal_grid_never_certifies_non_convergent_series(
    monkeypatch, series, expected_conv
):
    from eprjphys.solvers import field_verification as fv

    board = board_case()
    board.vias.clear()
    heater = [fv.HeatSourceSpec("R1", "Top", (2.0, 2.0, 1.5, 1.5), 0.2)]
    mats = fv.ThermalMaterialProps(include_radiation=False)
    orig = fv.solve_thermal_25d

    def fake_solve(*args, **kwargs):
        res = orig(*args, **kwargs)
        idx = {1.0: 0, 0.5: 1, 0.25: 2}[float(kwargs["dx_mm"])]
        target_rise = series[idx]
        res.peak_temp_rise_c = target_rise
        res.peak_temp_c = res.ambient_temp_c + target_rise
        return res

    monkeypatch.setattr(fv, "solve_thermal_25d", fake_solve)
    report = fv.review_thermal_grid(
        board,
        heat_sources=heater,
        dx_mm=1.0,
        levels=3,
        materials=mats,
        relative_tolerance=0.05,
        abs_tol_c=0.5,
    )
    metric = report["metrics"]["peak_temp_rise_c"]
    assert metric["convergence"]["status"] == expected_conv
    assert metric["status"] != "stable"
    assert report["status"] == "unstable"
    assert report["provenance"]["confidence_level"] != "verified"
