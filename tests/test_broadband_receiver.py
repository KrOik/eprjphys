"""End-to-end high-speed receiver, power wave, export, and CI regressions."""

import base64
import io
import itertools
import json
import zipfile
from dataclasses import replace
from pathlib import Path

import numpy as np
import pytest

from eprjphys.core.intent import PowerIntent
from eprjphys.core.interface_profiles import GENERIC, PROFILES
from eprjphys.core.ir import (
    BoardGeometry,
    CopperPolygon,
    NetClassSpec,
    NetInfo,
    StackupLayer,
    TraceSegment,
)
from eprjphys.core.telemetry import reset_default_tracker
from eprjphys.core.touchstone import MIX, parse_touchstone
from eprjphys.core.watermark import extract_watermark
from eprjphys.solvers.board_studies import run_study, study_metrics
from eprjphys.solvers.si_channel import analyze_channel, lane_scattering
from eprjphys.solvers.si_eye import _statistical_gap, receiver_eye
from eprjphys.solvers.si_route import Lane, build_lane
from eprjphys.vcs.manifest import parse_manifest_dict, validate_manifest

PROFILES_HS = ("pcie3", "pcie4", "usb32gen1", "usb32gen2", "10gbasekr", "hdmi20")
DEMO = Path(__file__).parents[1] / "src" / "eprjphys" / "demo" / "eprjphys_demo.epro2"


@pytest.fixture(autouse=True)
def isolate(monkeypatch, tmp_path):
    monkeypatch.setenv("EPRJPHYS_HOME", str(tmp_path))
    monkeypatch.setenv("DO_NOT_TRACK", "1")
    reset_default_tracker()
    yield
    reset_default_tracker()


def channels():
    board = BoardGeometry(
        "six_channels",
        stackup=[
            StackupLayer("S", 0, "copper", 35e-6),
            StackupLayer("D", 1, "dielectric", 0.12e-3, permittivity=4.1, loss_tangent=0.018),
            StackupLayer("G", 2, "copper", 35e-6),
        ],
        nets={"GND": NetInfo("GND", is_ground=True)},
        polygons=[
            CopperPolygon(
                "GND",
                "G",
                ((-1, -1), (135, -1), (135, 30), (-1, 30)),
                (((42, 20.2), (46, 20.2), (46, 21), (42, 21)),),
            )
        ],
    )
    for i, profile in enumerate(PROFILES_HS):
        nets = (f"CH{i}_P", f"CH{i}_N")
        board.net_classes.append(
            NetClassSpec("fast" + str(i), interface_profile=profile, nets=nets)
        )
        for polarity, net in enumerate(nets):
            board.nets[net] = NetInfo(net, is_high_speed=True)
            y = i * 4 + polarity * 0.38
            path = [(0, y), (120, y)]
            if i == 3 and polarity:
                path = [(0, y), (44, y), (45, y + 1), (59, y + 1), (60, y), (120, y)]
            if i == 1 and polarity:
                path[-1] = (126, y)
            width = 0.16 if i == 4 and polarity else 0.20
            for a, b in zip(path, path[1:], strict=False):
                board.traces.append(TraceSegment(net, "S", a, b, width))
    return board


def test_pda_retains_echo_after_prbs_period_and_dfe_subtracts_only_postcursors():
    f = np.linspace(0, 16e9, 4097)
    delay = np.exp(-2j * np.pi * f * 1e-9)
    # The 127-UI echo aliases into the main cursor of a periodic PRBS7.
    h = 1 + 0.2 * delay - 0.15 * delay**2 + 0.1 * delay**127
    cfg = replace(GENERIC, min_eye_mv=500, equalization="auto", ctle_max_db=0, dfe_taps=2)
    data = receiver_eye(f, h, cfg)
    eq = data["equalization"]
    raw = eq["before"]
    best = eq["after"]
    assert raw["height_mv"] == pytest.approx(440.0, abs=0.05)
    assert best["height_mv"] == pytest.approx(720.0, abs=0.1)
    assert best["dfe_taps"] == pytest.approx([0.2, -0.15], abs=0.001)
    assert data["record_ui"] == 256
    assert eq["applied"]
    assert raw["width_ui"] == 0 < best["width_ui"]
    assert len(data["phase_ui"]) == len(best["pda"]["high_mv"]) == 65
    assert receiver_eye(f, h, cfg) == data


def test_statistics_matches_exhaustive_words_with_reported_quantization_bound():
    taps = np.array([0.18, -0.23, 0.08, 0.061, -0.043, 0.001, -0.01, 0.006])
    states = np.array(list(itertools.product([-1.0, 1.0], repeat=len(taps))))
    exact = np.sort(1 + states @ taps)
    for tail in [1e-15, 0.05, 0.1, 0.25, 0.37]:
        measured, error = _statistical_gap(1, taps, tail)
        target = exact[max(0, int(np.ceil(len(states) * tail)) - 1)]
        assert measured <= target + 1e-12
        assert measured + error >= target - 1e-12
        assert error <= 2 * len(taps) * abs(taps).sum() / 4096


def test_jitter_budget_closes_an_eye_and_bypass_is_exact():
    f = np.linspace(0, 12e9, 1025)
    transfer = np.exp(-2j * np.pi * f * 3.2e-9)

    def measure(**kw):
        return receiver_eye(f, transfer, replace(GENERIC, **kw))

    baseline = measure()
    jitter = measure(rj_ps=4, dj_ps=16, eye_ber=1e-12)
    assert jitter["rj_sigma_multiplier"] > 7
    assert jitter["jitter_radius_ui"] == pytest.approx(
        (8 + 4 * jitter["rj_sigma_multiplier"]) / 1000
    )
    eq = jitter["equalization"]
    assert eq["before"] == eq["after"]
    assert 0 < eq["after"]["width_ui"] < baseline["equalization"]["before"]["width_ui"]
    closed = measure(dj_ps=1000)
    assert closed["equalization"]["after"]["width_ui"] == 0
    assert "sampling_jitter_exceeds_ui" in closed["warnings"]
    assert receiver_eye(f, 0 * transfer, GENERIC)["equalization"]["after"]["height_mv"] == 0
    for bad in [
        dict(rj_ps=-1),
        dict(dj_ps=float("nan")),
        dict(eye_ber=0),
        dict(dfe_taps=17),
        dict(equalization="invalid"),
        dict(ctle_max_db=40),
        dict(dfe_limit=1.2),
    ]:
        with pytest.raises(ValueError):
            measure(**bad)


@pytest.mark.parametrize("mask,skew_ps", [(False, 34.247), (True, 37.416)])
def test_six_physical_lanes_jitter_equalization_and_conversion_budgets(mask, skew_ps):
    board = channels()
    cfg = dict(rj_ps=0.4, dj_ps=2.0, points=1025, include_soldermask=mask)
    result = run_study(board, PowerIntent(), "waveform", cfg)
    rows = {lane["profile"]["name"]: lane for lane in result["lanes"]}
    assert set(rows) == set(PROFILES_HS)
    assert not result["skipped"]
    json.dumps(result, allow_nan=False)
    for lane in rows.values():
        eq = lane["equalization"]
        assert eq["mode"] == "auto"
        if mask and lane["profile"]["name"] == "10gbasekr":
            # With mask and unequal trace widths this lane is width-limited.
            # Check the actual optimization target and the remaining vertical margin.
            def margin(eye, profile=lane["profile"]):
                return min(
                    eye["height_mv"] / profile["min_eye_mv"],
                    eye["width_ui"] / profile["min_eye_ui"],
                )

            assert margin(eq["after"]) > margin(eq["before"])
            assert eq["after"]["height_mv"] > 520
            assert eq["after"]["width_ui"] > 0.80
        else:
            assert eq["after"]["height_mv"] > eq["before"]["height_mv"]
        assert eq["after"]["width_ui"] > eq["before"]["width_ui"]
        assert eq["after"]["statistical_eye"]["height_mv"] >= eq["after"]["height_mv"] - 1e-9
        assert lane["max_singular_value"] < 1 + 1e-10
        assert lane["eye_screen"] == "pda" and lane["eye"]["traces_mv"]
        assert lane["partner_route"]
        assert lane["mixed_mode"]["nyquist_covered"]
        assert len([k for k in lane["spectrum"] if k.startswith("s")]) == 16
    skew = rows["pcie4"]
    assert skew["verdict"] == "FAIL"
    assert {"emi_common_mode_conversion", "differential_mode_distortion"} <= set(skew["warnings"])
    assert skew["mixed_mode"]["scd21_db"] > -7
    assert skew["skew_ps"] == pytest.approx(skew_ps, abs=0.01)
    assert skew["equalization"]["after"]["height_mv"] > 600
    assert len(skew["equalization"]["after"]["dfe_taps"]) >= 2
    assert rows["pcie3"]["mixed_mode"]["scd21_db"] < -250
    assert "local_reference_detour_estimate" in rows["hdmi20"]["warnings"]
    for mode in ("hdmi20", "usb32gen2", "10gbasekr"):
        assert rows[mode]["mixed_mode"]["scd21_db"] > -50
    assert result["max_lane_scd21_db"] == skew["mixed_mode"]["scd21_db"]
    # Do not double count length skew as an additional matched tail.
    for name, expected in (("pcie4", 126), ("usb32gen2", 118 + 2 * np.sqrt(2))):
        lane = build_lane(board, rows[name]["nets"], include_soldermask=mask)
        lengths = [
            sum(p.length_mm for kind, p in section.chains[1] if kind == "line")
            for section in lane.sections
        ]
        assert sum(lengths) == pytest.approx(expected)


@pytest.mark.parametrize("rx_pf,depth", [(0.45, 1), (1.0, 2)])
def test_refining_frequency_grid_preserves_eye_and_dfe_depth(rx_pf, depth):
    board = channels()
    lane = build_lane(board, ("CH0_P", "CH0_N"))
    # A heavier load exposes the second postcursor even on the masked stackup.
    profile = replace(PROFILES["pcie3"], rj_ps=0.4, dj_ps=2, rx_pf=rx_pf)
    results = [
        analyze_channel(lane, profile, points=n, spectrum=False)["equalization"]["after"]
        for n in (513, 1025, 2049, 4097)
    ]
    assert {len(r["dfe_taps"]) for r in results} == {depth}
    assert min(r["height_mv"] for r in results) > 750
    assert np.ptp([r["height_mv"] for r in results]) < 1
    assert np.ptp([r["width_ui"] for r in results]) < 0.0002


@pytest.mark.parametrize("ref", [None, 50])
def test_mixed_touchstone_round_trip_reciprocity_and_signed_limits(ref, enable_auto_watermark):
    board = channels()
    cfg = dict(
        nets=["CH3_P", "CH3_N"],
        points=129,
        version="1.1",
        f_max_hz=15e9,
        connector_ends=[dict(loss_db=0.8, delay_ps=21)],
        max_scd21_db=-50,
        max_sdc21_db=-10,
    )
    if ref is not None:
        cfg["ref"] = ref
    exported = run_study(board, PowerIntent(), "netlist", cfg)
    result = run_study(board, PowerIntent(), "channel", cfg)
    mixed = result["lanes"][0]["mixed_mode"]
    assert not mixed["scd21_pass"] and mixed["sdc21_pass"]
    assert exported["fidelity"][0]["mixed_mode"]["scd21_db"] == mixed["scd21_db"]
    assert exported["fidelity"][0]["within_budget"]
    archive = base64.b64decode(exported["zip_base64"])
    assert extract_watermark(archive).mac_valid
    with zipfile.ZipFile(io.BytesIO(archive)) as z:
        physical = z.read("lane1/channel.s4p").decode()
        companion = z.read("lane1/mixed.s4p").decode()
        assert "[Version]" not in physical
        assert "[Mixed-Mode Order] D1,2 C1,2 D3,4 C3,4" in companion
        assert extract_watermark(companion).mac_valid
        assert "Tskew" not in z.read("lane1/lane.lib").decode()
        # USB 3.2 uses 90 ohms differential by default. Compare power waves
        # in the same physical-port reference as the channel spectrum.
        port_ref = 45 if ref is None else ref
        assert exported["reference_impedance_ohm"] == port_ref
        assert mixed["differential_ref_ohm"] == 2 * port_ref
        f, s = parse_touchstone(physical, 4, scattering_ref=port_ref)
        _, back = parse_touchstone(companion, 4, scattering_ref=port_ref)
        np.testing.assert_allclose(s, back, atol=1e-12)
        np.testing.assert_allclose(back, back.transpose(0, 2, 1), atol=1e-11)
        spectrum = result["lanes"][0]["spectrum"]
        np.testing.assert_allclose(f, spectrum["frequency_hz"])
        for key, i, j in [("sdd21", 2, 0), ("sdd11", 0, 0), ("scd21", 3, 0), ("sdc21", 2, 1)]:
            values = np.array(spectrum[key]) @ np.array([1, 1j])
            np.testing.assert_allclose(values, (MIX @ s @ MIX.T)[:, i, j], atol=1e-12)
        with pytest.raises(ValueError, match="Mixed-mode"):
            parse_touchstone(companion.replace("D3,4 C3,4", "C3,4 C3,4"), 4, scattering_ref=50)


def test_import_supports_reordered_and_reversed_differential_ports():
    from eprjphys.solvers.si_export import touchstone

    f = np.array([1e6, 2e6])
    # Deliberately nonsymmetric so a transpose or a sign reversal is observable.
    physical = np.arange(32, dtype=float).reshape(2, 4, 4) / 200 * (1 + 1j)
    transform = np.array([[-1, 0, 1, 0], [0, 1, 0, -1], [1, 0, 1, 0], [0, 1, 0, 1]]) / np.sqrt(2)
    text = touchstone(f, transform @ physical @ transform.T, list("abcd"))
    text = text.replace("[Network Data]", "[Mixed-Mode Order] D3,1 D2,4\nC1,3 C2,4\n[Network Data]")
    _, s = parse_touchstone(text, scattering_ref=50)
    np.testing.assert_allclose(s, physical, atol=1e-12)
    # Direct wave renormalization must also work for an ideal, singular-Z through.
    through = np.repeat(np.roll(np.eye(4), 2, axis=0)[None], 2, axis=0)
    _, renorm = parse_touchstone(
        touchstone(f, through, list("abcd"), ref=45, mixed=True), scattering_ref=50
    )
    np.testing.assert_allclose(renorm, through, atol=1e-12)


def test_skew_only_closed_form_and_nonreciprocal_directional_names():
    from eprjphys.solvers.si_channel import conversion_budget

    f = np.linspace(0, 12e9, 241)
    skew = 12
    ideal = Lane(("P", "N"), [[], []], skew, [], [], [])
    mixed = MIX @ lane_scattering(f, ideal) @ MIX.T
    phase = np.exp(-2j * np.pi * f * skew * 1e-12)
    np.testing.assert_allclose(mixed[:, 2, 0], (1 + phase) / 2, atol=1e-14)
    np.testing.assert_allclose(mixed[:, 3, 0], (1 - phase) / 2, atol=1e-14)
    mixed[:, 2, 1] = 0.01
    result = conversion_budget(f, mixed, PROFILES["pcie4"])
    assert result["sdc21_db"] == pytest.approx(-40)
    assert not result["scd21_pass"] and result["sdc21_pass"]
    partial = conversion_budget(f[:10], mixed[:10], PROFILES["pcie4"])
    assert partial["sdc21_pass"] is None and partial["sdd21_db"] is None


def test_ci_metrics_keep_legacy_prbs_and_no_pair_is_not_a_pass():
    gates = dict(
        max_lane_scd21_db=-20,
        max_lane_sdc21_db=-20,
        min_lane_sdd21_db=-6,
        max_lane_sdd11_db=-10,
        min_lane_pda_height_mv=200,
        min_lane_pda_width_ui=0.5,
    )
    manifest = parse_manifest_dict({"gates": gates})
    assert not validate_manifest(manifest)
    with pytest.raises(ValueError, match=r"gates\.max_lane_scd21_db.*finite"):
        parse_manifest_dict({"gates": {"max_lane_scd21_db": float("nan")}})
    for key, value in [
        ("min_lane_pda_height_mv", -1),
        ("min_lane_pda_width_ui", 1.01),
    ]:
        assert validate_manifest(parse_manifest_dict({"gates": {key: value}}))
    assert all(manifest.gates.to_dict()[key] == value for key, value in gates.items())
    board = channels()
    metrics = study_metrics(board, PowerIntent(), gates)
    assert metrics["max_lane_scd21_db"] > -20
    assert metrics["min_lane_pda_height_mv"] > metrics["min_lane_eye_height_mv"]
    board.traces = board.traces[:1]
    single = run_study(board, PowerIntent(), "channel", dict(nets=["CH0_P"], points=129))
    assert single["max_lane_scd21_db"] is None and single["min_lane_pda_width_ui"] is not None
    assert "mixed_mode" not in single["lanes"][0]


@pytest.mark.integration
def test_demo_named_pair_legacy_mcp_and_cli_overrides(enable_auto_watermark, tmp_path, capsys):
    from _demo_board_helpers import find_usb_diff_pair
    from conftest import McpSyncTestClient
    from eprjphys.cli.main import main

    nets = list(find_usb_diff_pair())
    output = tmp_path / "wave.json"
    assert (
        main(
            [
                "signal",
                "waveform",
                str(DEMO),
                "--nets",
                ",".join(nets),
                "--profile",
                "usb2hs",
                "--points",
                "513",
                "--rj-ps",
                "1",
                "--dj-ps",
                "2",
                "--eye-ber",
                "1e-8",
                "--equalization",
                "off",
                "--out-json",
                str(output),
            ]
        )
        == 0
    )
    data = json.loads(capsys.readouterr().out)
    assert extract_watermark(output).mac_valid
    assert len(data["lanes"]) == 1 and not data["skipped"]
    lane = data["lanes"][0]
    assert lane["profile"]["rj_ps"] == 1 and lane["profile"]["dj_ps"] == 2
    assert lane["eye_screen"] == "prbs7"
    assert -100 < data["max_lane_scd21_db"] < 0
    client = McpSyncTestClient()
    compact = client.call_dict(
        "eprjphys_signal_waveform",
        dict(board_path=str(DEMO), nets=nets, config=dict(points=513, profile="usb2hs")),
    )
    assert compact["ok"]
    assert compact["max_lane_scd21_db"] == pytest.approx(data["max_lane_scd21_db"], abs=1e-5)


def test_broadband_solver_events_are_bucketed_private_and_optional(tmp_path, monkeypatch):
    from eprjphys.core.telemetry import TELEMETRY_SPOOL_FILENAME, get_telemetry_tracker
    from eprjphys.solvers.decap_mounting import extract_mountings

    monkeypatch.setenv("EPRJPHYS_HOME", str(tmp_path))
    for k in [
        "DO_NOT_TRACK",
        "EPRJPHYS_TELEMETRY",
        "EPRJPHYS_TELEMETRY_ENDPOINT",
        "EPRJPHYS_TELEMETRY_PROVIDER",
        "EPRJPHYS_TELEMETRY_KEY",
    ]:
        monkeypatch.delenv(k, raising=False)
    reset_default_tracker()
    tracker = get_telemetry_tracker()
    tracker.set_privacy(enabled=True)
    board = channels()
    lane = build_lane(board, ("CH0_P", "CH0_N"))
    analyze_channel(lane, PROFILES["pcie3"], points=65)
    extract_mountings(board, {}, [])
    run_study(board, PowerIntent(), "netlist", {"nets": ["CH0_P", "CH0_N"], "points": 65})
    raw = (tracker.telemetry_dir / TELEMETRY_SPOOL_FILENAME).read_text("utf-8")
    for name in [
        "solver.si_pda",
        "solver.si_equalizer",
        "solver.si_mixed_mode",
        "solver.si_mixed_export",
        "solver.decap_mounting",
        "samples_bucket",
    ]:
        assert name in raw
    for private in (str(tmp_path), board.name, "CH0_P", "CH0_N", "GND", "contact", "x_mm", "y_mm"):
        assert private not in raw
    count = tracker.spool.pending_count()
    for key, value in [("DO_NOT_TRACK", "1"), ("EPRJPHYS_TELEMETRY", "0")]:
        monkeypatch.setenv(key, value)
        analyze_channel(lane, PROFILES["pcie3"], points=65)
        assert tracker.spool.pending_count() == count
        monkeypatch.delenv(key)
    reset_default_tracker()


def test_asymmetric_barrels_and_interior_route_tap_remain_on_one_leg():
    from eprjphys.core.ir import Via

    board = channels()
    board.stackup.extend(
        [
            StackupLayer("D2", 3, "dielectric", 0.15e-3, permittivity=4.1),
            StackupLayer("B", 4, "copper", 35e-6),
        ]
    )
    # The first via lands 0.5 mm before the physical end of the trace;
    # the remainder is a tap, not an extra through-path delay.
    board.traces = board.traces[:1] + [
        TraceSegment("CH0_N", "S", (0, 0.38), (50.5, 0.38), 0.2),
        TraceSegment("CH0_N", "B", (50, 0.38), (70, 0.38), 0.2),
        TraceSegment("CH0_N", "S", (70, 0.38), (120, 0.38), 0.2),
    ]
    board.vias = [
        Via(net, x, y, 0.25, 0.5, "S", "B")
        for x in (50, 70)
        for net, y in (("CH0_N", 0.38), ("GND", 1.15))
    ]
    pair = build_lane(board, ("CH0_P", "CH0_N"))
    assert [v["net"] for v in pair.vias] == ["CH0_N", "CH0_N"]
    assert sum(kind == "tap" for kind, _ in pair.modes[1]) == 1
    assert sum(p.length_mm for kind, p in pair.modes[1] if kind == "line") == pytest.approx(120)
    f = np.linspace(0, 12e9, 129)
    s = lane_scattering(f, pair)
    mixed = MIX @ s @ MIX.T
    np.testing.assert_allclose(s, s.transpose(0, 2, 1), atol=1e-11)
    assert np.linalg.svd(s, compute_uv=False).max() <= 1 + 1e-10
    assert np.max(abs(mixed[:, 3, 0])) > 1e-2
    # A blind barrel ending at G cannot connect to the trace on B.
    board.vias[0] = replace(board.vias[0], end_layer="G")
    broken = build_lane(board, ("CH0_P", "CH0_N"))
    assert "disconnected_segments" in broken.warnings


def test_demo_ci_reports_signed_band_gate_and_pda_violations_in_sarif():
    from eprjphys.vcs.ci_runner import emit_sarif_210, run_ci_pipeline
    from eprjphys.vcs.manifest import default_manifest

    manifest = default_manifest(board_path=str(DEMO), project_name="mixed-channel")
    manifest.gates.max_lane_scd21_db = -80
    manifest.gates.max_lane_sdc21_db = -15
    manifest.gates.min_lane_pda_height_mv = 900
    manifest.gates.min_lane_pda_width_ui = 0.1
    manifest.gates.min_lane_sdd21_db = -10
    manifest.gates.max_lane_sdd11_db = 0
    result = run_ci_pipeline(DEMO, manifest=manifest, target="tapeout-signoff")
    assert result["exit_code"] == 1 and result["source_integrity_verified"]
    assert -100 < result["metrics"]["max_lane_scd21_db"] < 0
    rows = json.loads(emit_sarif_210(result))["runs"][0]["results"]
    assert {row["ruleId"] for row in rows if "LANE_" in row["ruleId"]} == {
        "GATE_MAX_LANE_SCD21_DB",
        "GATE_MIN_LANE_PDA_HEIGHT_MV",
    }


@pytest.mark.integration
def test_short_sbr_records_edge_guard_translated_barrels_and_mcp_export_watermark(
    enable_auto_watermark,
):
    from conftest import McpSyncTestClient
    from eprjphys.core.ir import Via

    # 1. Short SBR record (span = 4 UI) preserves main cursor; span < 2 UI raises.
    short_f = np.linspace(0, 8e9, 33)
    short = receiver_eye(short_f, np.exp(-2j * np.pi * short_f * 1e-9), GENERIC)
    assert short["record_ui"] == pytest.approx(4.0)
    assert short["equalization"]["after"]["height_mv"] > 700
    assert "sbr_record_check_convergence" in short["warnings"]
    with pytest.raises(ValueError, match="SBR aperture"):
        receiver_eye(np.linspace(0, 32e9, 33), np.ones(33, complex), GENERIC)

    # 2. Last live postcursor lag for span = 20 UI triggers edge convergence warning.
    f20 = np.linspace(0, 5e9, 101)
    echo_edge = np.exp(-2j * np.pi * f20 * 2e-9) * (1 + 0.05 * np.exp(-2j * np.pi * f20 * 14e-9))
    edge_eye = receiver_eye(f20, echo_edge, GENERIC)
    assert edge_eye["record_ui"] == pytest.approx(20.0)
    assert edge_eye["edge_l1_ratio"] > 0.01
    assert "sbr_record_check_convergence" in edge_eye["warnings"]

    # 3. Translated symmetric differential via pairs stay coupled despite float64 ULP jitter.
    def shifted_via_pair(dx):
        b = BoardGeometry(
            "via_shift",
            stackup=[
                StackupLayer("S", 0, "copper", 35e-6),
                StackupLayer("D1", 1, "dielectric", 0.15e-3, permittivity=4.1),
                StackupLayer("G", 2, "copper", 35e-6),
                StackupLayer("D2", 3, "dielectric", 0.15e-3, permittivity=4.1),
                StackupLayer("B", 4, "copper", 35e-6),
            ],
            nets={"GND": NetInfo("GND", is_ground=True)},
            traces=[
                TraceSegment("P", "S", (dx, 0.3), (dx + 10.3, 0.3), 0.2),
                TraceSegment("P", "B", (dx + 10.3, 0.3), (dx + 20.0, 0.3), 0.2),
                TraceSegment("N", "S", (dx, -0.3), (dx + 10.3, -0.3), 0.2),
                TraceSegment("N", "B", (dx + 10.3, -0.3), (dx + 20.0, -0.3), 0.2),
            ],
            vias=[
                Via("P", dx + 10.3, 0.3, 0.25, 0.5, "S", "B"),
                Via("N", dx + 10.3, -0.3, 0.25, 0.5, "S", "B"),
                Via("GND", dx + 10.3, 1.5, 0.25, 0.5, "S", "B"),
                Via("GND", dx + 10.3, -1.5, 0.25, 0.5, "S", "B"),
            ],
        )
        return build_lane(b, ("P", "N"))

    origin_lane = shifted_via_pair(0.0)
    offset_lane = shifted_via_pair(9.1)
    assert sum(s.basis is not None for s in offset_lane.sections) == sum(
        s.basis is not None for s in origin_lane.sections
    )
    grid = np.linspace(0, 12e9, 65)
    np.testing.assert_allclose(
        lane_scattering(grid, origin_lane), lane_scattering(grid, offset_lane), atol=1e-12
    )

    # 4. Stripline missing one exported reference plane reports detour estimate.
    stripline = BoardGeometry(
        "stripline_missing_ref",
        stackup=[
            StackupLayer("G1", 0, "copper", 35e-6),
            StackupLayer("D1", 1, "dielectric", 0.15e-3, permittivity=4.1),
            StackupLayer("S", 2, "copper", 35e-6),
            StackupLayer("D2", 3, "dielectric", 0.15e-3, permittivity=4.1),
            StackupLayer("G2", 4, "copper", 35e-6),
        ],
        nets={"GND": NetInfo("GND", is_ground=True)},
        polygons=[CopperPolygon("GND", "G1", ((0, -2), (20, -2), (20, 2), (0, 2)))],
        traces=[
            TraceSegment("P", "S", (0, 0.2), (20, 0.2), 0.18),
            TraceSegment("N", "S", (0, -0.2), (20, -0.2), 0.18),
        ],
    )
    assert "local_reference_detour_estimate" in build_lane(stripline, ("P", "N")).warnings

    # 5. MCP netlist export stamps "mcp" surface watermarks in ZIP and Touchstone files.
    from _demo_board_helpers import find_usb_diff_pair

    client = McpSyncTestClient()
    mcp_export = client.call_dict(
        "eprjphys_signal_netlist",
        dict(
            board_path=str(DEMO),
            nets=list(find_usb_diff_pair()),
            config=dict(points=65, profile="usb2hs"),
            response_detail="full",
        ),
    )
    raw_zip = base64.b64decode(mcp_export["zip_base64"])
    assert extract_watermark(raw_zip).surface == "mcp"
    with zipfile.ZipFile(io.BytesIO(raw_zip)) as zf:
        assert extract_watermark(zf.read("lane1/mixed.s4p").decode()).surface == "mcp"
