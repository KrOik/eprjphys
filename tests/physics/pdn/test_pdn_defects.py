"""PDN decoupling mounting, escape routing, and switching-loop commutation defect tests."""

from __future__ import annotations

import json
import math
from dataclasses import replace
from types import SimpleNamespace

import numpy as np
import pytest
import shapely as sh
from shapely.geometry import LineString, Point, Polygon, box

from eprjphys.adapters import load_board
from eprjphys.cli.main import main
from eprjphys.core.intent import PowerIntent, PowerRailIntent, draft_power_intent_from_board
from eprjphys.core.ir import (
    BoardGeometry,
    BoardOutline,
    Component,
    CopperPolygon,
    KeepoutRegion,
    NetInfo,
    Pad,
    StackupLayer,
    TraceSegment,
    Via,
)
from eprjphys.core.telemetry import reset_default_tracker
from eprjphys.solvers import ReturnStudy, decap_escape, native_audit
from eprjphys.solvers.assembly_check import check_assembly, read_root
from eprjphys.solvers.commutation import _leg, _trials, optimize
from eprjphys.solvers.gnd_return import (
    GndReturnScanConfig,
    NoiseAggressorSpec,
    NoiseVictimSpec,
    _auto_detect_decaps,
    _build_gnd_mesh,
    parse_gnd_scan_config,
)
from eprjphys.solvers.layout_audit import audit, compare
from eprjphys.solvers.layout_gate import _issues
from eprjphys.solvers.layout_model import LayoutContext
from eprjphys.solvers.pdn_ic_target import evaluate_pdn_targets

# ===========================================================================
# Source: test_decap_mounting.py
# ===========================================================================


@pytest.mark.numerical
def test_dense_fanout_clips_before_traversing_landing_connections():
    import shapely

    from eprjphys.solvers.decap_mounting import MountingIndex

    # The arms are connected outside the window. Only the near arm reaches
    # the pad through the chain of two via lands inside it.
    copper = (
        LineString([(0, 0), (0, 8), (4, 8), (4, 0)]).buffer(0.2),
        box(1.4, -0.2, 2.2, 0.2),
        box(20, 20, 21, 21),
    )
    bounds = box(-6, -6, 6, 6)
    disks = [Point(x, 0).buffer(0.4) for x in (0.5, 1.1, 4.3)]
    start = (0, 0)
    index = shapely.STRtree(shapely.get_parts(copper))
    local = index.geometries[np.sort(index.query(bounds))]
    actual = MountingIndex._island(start, bounds, local, disks)
    reference = MountingIndex._island(start, bounds, copper, disks)
    assert actual.equals(reference)
    assert actual.covers(Point(2, 0))
    assert not actual.covers(Point(4, 0))
    assert MountingIndex._island((5, 5), bounds, local, disks) is None


@pytest.fixture(autouse=True)
def isolate(monkeypatch, tmp_path):
    monkeypatch.setenv("EPRJPHYS_HOME", str(tmp_path))
    monkeypatch.setenv("DO_NOT_TRACK", "1")
    reset_default_tracker()
    yield
    reset_default_tracker()


def coupon(double=True):
    outline = ((0, 0), (12, 0), (12, 8), (0, 8))
    board = BoardGeometry(
        "cap_fanout",
        stackup=[
            StackupLayer("S", 0, "copper", 35e-6),
            StackupLayer("D", 1, "dielectric", 0.15e-3, permittivity=4.1),
            StackupLayer("G", 2, "copper", 35e-6),
            StackupLayer("Core", 3, "dielectric", 0.8e-3, permittivity=4.1),
            StackupLayer("P", 4, "copper", 35e-6),
        ],
        nets={"GND": NetInfo("GND", is_ground=True), "VCC": NetInfo("VCC", is_power=True)},
        components=[Component("C1", "cap", "S", 5, 4, footprint="0402", value="100nF")],
        polygons=[CopperPolygon("GND", "G", outline), CopperPolygon("VCC", "P", outline)],
        pads=[
            Pad("C1", "1", "VCC", "S", 4, 4, 0.45, 0.45),
            Pad("C1", "2", "GND", "S", 6, 4, 0.45, 0.45),
            Pad("U1", "1", "VCC", "S", 10, 4, 0.45, 0.45),
        ],
    )
    for x, net, layer in [(4, "VCC", "P"), (6, "GND", "G")]:
        for y in [5, 3] if double else [5]:
            board.traces.append(TraceSegment(net, "S", (x, 4), (x, y), 0.2))
            board.vias.append(Via(net, x, y, 0.3, 0.6, "S", layer))
    return board


def detected(board):
    (cap,) = _auto_detect_decaps(board, "GND", ["S", "G", "P"])
    return cap


@pytest.mark.numerical
@pytest.mark.parametrize("double", [False, True])
def test_plane_images_split_the_barrel_and_respect_reference_slots(double):
    from eprjphys.solvers.decap_mounting import MountingIndex, extract_mounting
    from eprjphys.solvers.mesh_25d import _board_layer_z_positions_mm

    board = coupon(double)
    z = _board_layer_z_positions_mm(board)

    def solve(enabled):
        index = MountingIndex(board, z, plane_images=enabled)
        return extract_mounting(index, *board.pads[:2])

    free = solve(False)[0]
    value, *_, details = solve(True)
    assert 0 < value < free
    assert details["reference_layer"] == "G"
    assert details["magnetic_model"] == "pec_images"
    matrix = np.array(details["partial_inductance_nh"])
    assert np.linalg.eigvalsh(matrix).min() > 0
    np.testing.assert_allclose(matrix, matrix.T)
    for name in ("power", "ground"):
        assert sum(p["current_fraction"] for p in details[name]) == pytest.approx(1)
    slot = ((4.9, 3.5), (5.1, 3.5), (5.1, 5.5), (4.9, 5.5))
    board.polygons[0] = replace(board.polygons[0], holes_mm=(slot,))
    split, *_, details = solve(True)
    assert details["magnetic_model"] == "free_space"
    assert split == pytest.approx(free, rel=1e-10, abs=1e-18)


@pytest.mark.numerical
@pytest.mark.parametrize("double", [False, True])
def test_local_plane_short_has_reciprocal_spreading_and_no_second_lower_barrel(double):
    from eprjphys.solvers.decap_mounting import MountingIndex, PlaneShort, extract_mounting
    from eprjphys.solvers.mesh_25d import _board_layer_z_positions_mm

    board = coupon(double)
    z = _board_layer_z_positions_mm(board)
    index = MountingIndex(board, z)

    def fixture(radius):
        return extract_mounting(index, *board.pads[:2], plane_short=PlaneShort(5, 4, radius))

    ordinary = extract_mounting(index, *board.pads[:2])
    value, *_, details = fixture(0.3)
    spread = np.asarray(details["plane_matrix_nh"])
    np.testing.assert_allclose(spread, spread.T)
    assert np.linalg.eigvalsh(spread).min() > 0
    # The 1/r magnetic field integrates to mu0*h/(2*pi) times a log ratio.
    per_log = 0.2 * abs(z["P"] - z["G"])
    assert spread[0, 0] == pytest.approx(per_log * np.log(2 / 0.3**2))
    if double:
        assert spread[0, 1] == pytest.approx(per_log * np.log(2 / (2 * 0.3)))
    assert (fixture(0.15)[0] - value) * 1e9 == pytest.approx(per_log * np.log(2))
    assert value * 1e9 > details["plane_spreading_nh"] > 0
    assert extract_mounting(index, *board.pads[:2]) == ordinary
    with pytest.raises(ValueError, match="short"):
        extract_mounting(index, *board.pads[:2], plane_short=PlaneShort(5, -2, 0.3))
    with pytest.raises(ValueError, match="positive"):
        PlaneShort(5, 4, 0)

    # Vary only the lower plane spacing. The upper fanout contribution is invariant.
    deep = MountingIndex(board, dict(z, P=z["P"] + 0.6))
    changed, *_, other = extract_mounting(deep, *board.pads[:2], plane_short=PlaneShort(5, 4, 0.3))
    assert (changed - value) * 1e9 == pytest.approx(
        other["plane_spreading_nh"] - details["plane_spreading_nh"]
    )


@pytest.mark.numerical
def test_port_preview_defers_mounting_and_reuses_full_extraction(monkeypatch):
    from eprjphys.solvers import gnd_return as gnd

    board = coupon()
    intent = draft_power_intent_from_board(board)
    cache = gnd.GndPortCache()
    original = gnd.extract_mountings
    calls = []

    def counted(*args, **kwargs):
        calls.append(1)
        return original(*args, **kwargs)

    monkeypatch.setattr(gnd, "extract_mountings", counted)
    quick = cache.identify(board, gnd_net=None, intent=intent, preview=True)
    assert not calls and len(quick.decaps) == 1
    assert quick.decaps[0].mounting is None
    full = cache.identify(board, gnd_net="GND", intent=intent)
    expected = full.to_dict()
    full.decaps.clear()
    assert cache.identify(board, gnd_net=None, intent=intent).to_dict() == expected
    assert len(calls) == 1
    assert gnd.auto_identify_gnd_noise_setup(board, intent=intent).to_dict() == expected
    cache.identify(board, gnd_net="GND", intent=intent, default_board_thickness_mm=2.0)
    assert len(calls) == 3


@pytest.mark.numerical
def test_mirrored_vias_meet_power_constraints_and_recover_the_loop_energy():
    single = detected(coupon(False))
    board = coupon()
    # Closer, but not actually connected to the pad. A blind via that
    # stops before the VCC plane is not a substitute either.
    board.vias.extend(
        [Via("VCC", 3.25, 4, 0.3, 0.6, "S", "P"), Via("VCC", 4, 4, 0.3, 0.6, "S", "G")]
    )
    cap = detected(board)
    result = cap.mounting
    assert result["method"] == "coupled_copper"
    paths = result["power"] + result["ground"]
    assert [r["contact"] for r in paths] == [("P", 4, 3), ("P", 4, 5), ("G", 6, 3), ("G", 6, 5)]
    assert all(path["method"] == "trace" for path in paths)
    weight = np.array([p["current_fraction"] for p in paths])
    np.testing.assert_allclose(weight, 0.5, atol=1e-10)
    partial = np.array(result["partial_inductance_nh"])
    assert np.min(np.linalg.eigvalsh(partial)) > 0
    np.testing.assert_allclose(partial, partial.T)
    weight[2:] *= -1
    loop = cap.mounting_esl_h * 1e9
    assert loop == pytest.approx(weight @ partial @ weight)
    assert loop == pytest.approx(result["uncoupled_nh"] + result["mutual_nh"])
    assert 0 < cap.mounting_esl_h < single.mounting_esl_h
    assert cap.mounting_esl_h / single.mounting_esl_h != pytest.approx(0.5, rel=0.01)
    assert cap.srf_hz > single.srf_hz
    assert detected(replace(board, vias=board.vias[::-1])).mounting == result
    # Round-trip explicitly provided total ESL as-is, not package+2*mounting.
    raw = json.loads(json.dumps(cap.to_dict()))
    (copy,) = parse_gnd_scan_config({"decaps": [raw]}).decaps
    assert copy.esl_h == pytest.approx(cap.esl_h, abs=1e-15)
    assert copy.mounting_esl_h == pytest.approx(cap.mounting_esl_h, abs=1e-15)
    assert copy.mounting == raw["mounting"]


@pytest.mark.numerical
def test_true_trace_detour_and_visibility_around_a_pour_slot():
    b = coupon(False)
    baseline = detected(b)
    path = [(4, 4), (3, 4), (3, 5), (4, 5)]
    b.traces[:1] = [
        TraceSegment("VCC", "S", a, z, 0.2) for a, z in zip(path, path[1:], strict=False)
    ]
    bent = detected(b)
    assert bent.mounting["power"][0]["fanout_mm"] == pytest.approx(3.0)
    assert bent.mounting["power"][0]["path_mm"] == tuple(path)
    assert bent.mounting_esl_h > baseline.mounting_esl_h
    b.traces = b.traces[-1:]
    b.vias[0] = replace(b.vias[0], y_mm=6)
    slot = ((3.6, 4.7), (4.4, 4.7), (4.4, 5.3), (3.6, 5.3))
    b.polygons.append(CopperPolygon("VCC", "S", ((3, 3), (5, 3), (5, 7), (3, 7)), (slot,)))
    result = detected(b).mounting["power"][0]
    assert result["method"] == "pour" and result["fanout_mm"] > 2
    assert Polygon(b.polygons[-1].exterior_mm, [slot]).covers(LineString(result["path_mm"]))


@pytest.mark.numerical
def test_collinear_trace_width_step_preserves_both_filament_radii():
    board = coupon(False)
    board.traces[:1] = [
        TraceSegment("VCC", "S", (4, 4), (4, 4.4), 0.12),
        TraceSegment("VCC", "S", (4, 4.4), (4, 5), 0.30),
    ]
    path = detected(board).mounting["power"][0]
    assert path["width_mm"] == (0.12, 0.30)
    assert path["fanout_mm"] == pytest.approx(1.0)


@pytest.mark.numerical
def test_observed_break_or_missing_annulus_never_takes_a_shortcut():
    b = coupon(False)
    b.traces[0] = replace(b.traces[0], start_mm=(4, 4.65))
    cap = detected(b)
    assert cap.mounting["method"] == "package_only" and cap.mounting_esl_h == 0
    assert cap.mounting["power_status"] == "disconnected_copper"
    broken_mesh = _build_gnd_mesh(b, "GND", [cap], {}, GndReturnScanConfig(dx_mm=0.25))
    assert len(broken_mesh.decap_specs) == 0
    b.traces.clear()
    assert detected(b).mounting["method"] == "estimated_fanout"
    # Copper lying entirely inside a drill hole is not an electrical connection.
    b.polygons[1] = CopperPolygon(
        "VCC", "P", ((3.95, 4.95), (4.05, 4.95), (4.05, 5.05), (3.95, 5.05))
    )
    assert detected(b).mounting["power_status"] == "no_landing"
    b.polygons[1] = replace(coupon().polygons[1], holes_mm=(b.polygons[1].exterior_mm,))
    assert detected(b).mounting["power_status"] == "ok"


@pytest.mark.numerical
def test_one_rank_one_cap_not_four_independent_caps_and_edit_matches_remesh():
    board = coupon()
    cap = detected(board)
    cfg = GndReturnScanConfig(
        gnd_net="GND",
        dx_mm=0.25,
        reference_point=("G", 1.5, 3.5),
        aggressors=[NoiseAggressorSpec("a", "a", "custom", "G", 10.5, 3.5, associated_net="VCC")],
        victims=[NoiseVictimSpec("b", "b", "custom", "G", 6.5, 4.5)],
        decaps=[cap],
        sweep_solver="direct",
    )
    mesh = _build_gnd_mesh(board, "GND", [cap], {}, cfg)
    ports = mesh.decap_ports
    row = ports.incidence.getrow(0)
    assert len(row.indices) == 4
    np.testing.assert_allclose(np.sort(row.data), [-0.5, -0.5, 0.5, 0.5])
    # Compare the actual two-node stamps on the four contact submatrix.
    nodes = np.sort(row.indices)
    branch = np.eye(4)[np.searchsorted(nodes, ports.u)] - np.eye(4)[np.searchsorted(nodes, ports.v)]
    y = np.array([0.7 + 1.3j])
    stamped = branch.T @ np.diag(ports.admittances(y)) @ branch
    np.testing.assert_allclose(stamped, y[0] * np.outer(row.data, row.data), atol=1e-12)
    assert np.linalg.matrix_rank(stamped) == 1
    study = ReturnStudy(board, 17e6, cfg)
    edit = study.preview(capacitance_f={"C1": 22e-9})
    new = replace(cfg, decaps=[replace(cap, capacitance_f=22e-9)])
    fresh = ReturnStudy(board, 17e6, new).preview()
    assert edit.residual < 1e-8
    assert not np.allclose(edit.baseline_loop_ohm, edit.updated_loop_ohm)
    np.testing.assert_allclose(edit.updated_loop_ohm, fresh.baseline_loop_ohm, rtol=1e-7)
    np.testing.assert_allclose(edit.updated_transfer_ohm, fresh.baseline_transfer_ohm, rtol=1e-7)


@pytest.mark.numerical
def test_pdn_and_return_share_the_mounting_and_one_capacitance(monkeypatch):
    from eprjphys.solvers import decap_mounting

    original = decap_mounting.extract_mounting
    calls = []

    def counted(*args):
        calls.append(1)
        return original(*args)

    monkeypatch.setattr(decap_mounting, "extract_mounting", counted)
    b = coupon()
    intent = PowerIntent(
        rails=[PowerRailIntent("VCC", 3.3, 1, load_refs=["U1"])], c_at_bias={"C1": 1e-7}
    )
    with decap_mounting.MountingCache().scope(b):
        cap = detected(b)
        (load,) = evaluate_pdn_targets(b, intent, points=37)["ics"]
        assert len(calls) == 1
    (item,) = load["capacitors"]
    assert item["mounting"] == cap.mounting
    assert item["mounting_esl_nh"] == pytest.approx(cap.mounting_esl_h * 1e9, abs=1e-6)
    # The landed planes are separated by the core, not the thin top prepreg.
    assert item["spreading_gap_mm"] == pytest.approx(0.8)
    kernel = 2e-7 * 0.8e-3
    spread = kernel * (np.log1p(np.hypot(6, 1) / 0.2) - 0.25 * np.log1p(2 / 0.2))
    assert item["spreading_nh"] == pytest.approx(spread * 1e9)
    s = 2j * np.pi * np.array(load["frequency_hz"])
    expected = 1 / (
        1 / (0.01 + s * 1e-9)
        + 1 / (cap.esr_ohm + s * (cap.esl_h + spread) + 1 / (s * cap.capacitance_f))
    )
    np.testing.assert_allclose(np.array(load["z_ri_ohm"]) @ [1, 1j], expected, rtol=1e-10)


@pytest.fixture(scope="module")
def demo_board():
    from _demo_board_helpers import demo_board_path

    return load_board(demo_board_path())


@pytest.mark.integration
def test_stm32_detects_real_fanout_and_preserves_unresolved_part(demo_board):
    from _demo_board_helpers import find_decoupling_capacitors

    board = demo_board
    intent = draft_power_intent_from_board(board)
    caps = _auto_detect_decaps(
        board, "GND", [layer.name for layer in board.copper_layers()], intent=intent
    )
    assert len(caps) == len(find_decoupling_capacitors(board))
    coupled = [c for c in caps if c.mounting["method"] == "coupled_copper"]
    package_only = [c for c in caps if c.mounting["method"] == "package_only"]
    assert len(coupled) >= 1 and len(package_only) >= 1
    assert len(coupled) + len(package_only) == len(caps)
    by_ref = {c.refdes: c for c in caps}
    for cap in coupled:
        assert len(cap.mounting["power"]) >= 1 and len(cap.mounting["ground"]) >= 1
        assert 0.5 < cap.mounting_esl_h * 1e9 < 10.0
    targets = evaluate_pdn_targets(board, intent, step_a=0.2)
    data = [c for x in targets["ics"] for c in x["capacitors"]]
    assert data
    for x in data:
        assert x["mounting"] == by_ref[x["refdes"]].mounting


@pytest.mark.numerical
def test_trace_landing_reaches_the_real_contact_not_the_next_pour():
    board = coupon(False)
    board.polygons[1] = CopperPolygon("VCC", "P", ((8, 0), (12, 0), (12, 8), (8, 8)))
    board.traces.append(TraceSegment("VCC", "P", (4, 5), (9, 5), 0.35))
    cap = detected(board)
    assert cap.mounting["power"][0]["landing"] == "trace"
    mesh = _build_gnd_mesh(board, "GND", [cap], {}, GndReturnScanConfig(dx_mm=0.25))
    (node,) = mesh.decap_v
    layer, r, c = mesh.planes.coords[node - mesh.n_gnd_nodes]
    assert mesh.layer_names[layer] == "P"
    assert np.hypot(mesh.x_coords_mm[c] - 4, mesh.y_coords_mm[r] - 5) < 0.25
    # Neither a stale contact nor a freshly re-detected open via may jump a gap to a distant pour.
    board.traces.pop()
    blank = _build_gnd_mesh(board, "GND", [cap], {}, GndReturnScanConfig(dx_mm=0.25))
    assert len(blank.decap_specs) == 0
    unlanded = detected(board)
    assert unlanded.mounting["method"] == "package_only"
    rechecked = _build_gnd_mesh(board, "GND", [unlanded], {}, GndReturnScanConfig(dx_mm=0.25))
    assert len(rechecked.decap_specs) == 0
    # A same-layer pour connected directly on the pad layer still binds cleanly without vias.
    coplanar = coupon(False)
    coplanar.vias.clear()
    coplanar.polygons.extend(
        [
            CopperPolygon("VCC", "S", ((3.2, 3.2), (4.6, 3.2), (4.6, 5.5), (3.2, 5.5))),
            CopperPolygon("GND", "S", ((5.4, 3.2), (6.8, 3.2), (6.8, 5.5), (5.4, 5.5))),
        ]
    )
    direct = detected(coplanar)
    assert direct.mounting["method"] == "package_only"
    coplanar_mesh = _build_gnd_mesh(coplanar, "GND", [direct], {}, GndReturnScanConfig(dx_mm=0.25))
    assert len(coplanar_mesh.decap_specs) == 1


@pytest.mark.numerical
def test_cache_respects_bias_and_assembly_and_seals_for_each_surface(
    enable_auto_watermark, tmp_path
):
    from eprjphys.core.watermark import extract_watermark, verify_structured_dict
    from eprjphys.pipeline import run_gnd_noise_scan

    board = coupon()
    config = GndReturnScanConfig(
        gnd_net="GND",
        dx_mm=0.5,
        n_points=7,
        max_refinement_points=0,
        reference_point=("G", 1.5, 3.5),
        aggressors=[NoiseAggressorSpec("a", "a", "custom", "G", 10.5, 3.5, associated_net="VCC")],
        victims=[NoiseVictimSpec("b", "b", "custom", "G", 6.5, 4.5)],
    )
    intent = PowerIntent(rails=[PowerRailIntent("VCC", 3.3, 1)], c_at_bias={"C1": 1e-7})
    path = tmp_path / "return.json"
    first = run_gnd_noise_scan(
        board, config=config, intent=intent, force_refresh=True, out_json=path, cache_dir=tmp_path
    )
    assert first["decaps"][0]["capacitance_nf"] == 100
    assert extract_watermark(path).mac_valid
    cached = run_gnd_noise_scan(
        board, config=config, intent=intent, surface="ext_ui", cache_dir=tmp_path
    )
    assert cached["cache_hit"] and verify_structured_dict(cached).surface == "ext_ui"
    intent.c_at_bias["C1"] = 5e-8
    biased = run_gnd_noise_scan(board, config=config, intent=intent, cache_dir=tmp_path)
    assert not biased["cache_hit"] and biased["decaps"][0]["capacitance_nf"] == 50
    board.components[0] = replace(board.components[0], dnp=True)
    unmounted = run_gnd_noise_scan(board, config=config, intent=intent, cache_dir=tmp_path)
    assert not unmounted["cache_hit"] and not unmounted["decaps"]


# ===========================================================================
# Source: test_decap_escape.py
# ===========================================================================


def _four_layer_board():
    board = BoardGeometry(
        "synthetic_mlcc",
        stackup=[
            StackupLayer("F.Cu", 0, "copper", 35e-6),
            StackupLayer("D1", 1, "dielectric", 200e-6, permittivity=4.4),
            StackupLayer("In1.Cu", 2, "copper", 35e-6),
            StackupLayer("D2", 3, "dielectric", 1000e-6, permittivity=4.4),
            StackupLayer("In2.Cu", 4, "copper", 35e-6),
            StackupLayer("D3", 5, "dielectric", 200e-6, permittivity=4.4),
            StackupLayer("B.Cu", 6, "copper", 35e-6),
        ],
    )
    board.polygons = [
        CopperPolygon("GND", "In1.Cu", ((-5, -5), (45, -5), (45, 25), (-5, 25))),
        CopperPolygon("VDD_CORE", "In2.Cu", ((-5, -5), (45, -5), (45, 25), (-5, 25))),
    ]
    board.components = [
        Component(
            "U1",
            "BGA_SYN",
            "F.Cu",
            5,
            5,
            pin_functions={"A1": "VDD", "A2": "GND"},
        )
    ]
    board.pads = [
        Pad("U1", "A1", "VDD_CORE", "F.Cu", 5, 5, 0.4, 0.4),
        Pad("U1", "A2", "GND", "F.Cu", 6, 5, 0.4, 0.4),
    ]
    board.vias = [
        Via("VDD_CORE", 5, 5, 0.2, 0.45, "F.Cu", "B.Cu"),
        Via("GND", 6, 5, 0.2, 0.45, "F.Cu", "B.Cu"),
    ]
    return board


def _add_cap(board, ref, x, y, *, layer="B.Cu", pad_w=0.6, pad_h=0.6, pitch=1.2):
    board.components.append(Component(ref, "C_0402", layer, x, y, value="100n"))
    board.pads.extend(
        [
            Pad(ref, "1", "VDD_CORE", layer, x - pitch / 2, y, pad_w, pad_h),
            Pad(ref, "2", "GND", layer, x + pitch / 2, y, pad_w, pad_h),
        ]
    )


def _pad_row(report, pad_id):
    return next(p for p in report["pads"] if p["pad"] == pad_id)


def _cap_row(report, ref):
    return next(c for c in report["capacitors"] if c["ref"] == ref)


@pytest.mark.numerical
def test_five_decap_connection_classes_and_metrics():
    b = _four_layer_board()

    # C1: via_in_pad on both pads (clean pass, zero edge length)
    _add_cap(b, "C1", 2.0, 2.0)
    b.vias.extend(
        [
            Via("VDD_CORE", 1.4, 2.0, 0.2, 0.45, "F.Cu", "B.Cu"),
            Via("GND", 2.6, 2.0, 0.2, 0.45, "F.Cu", "B.Cu"),
        ]
    )

    # C2: coplanar_pour on GND pad + short direct trace_to_via on VDD pad (both pass)
    _add_cap(b, "C2", 10.0, 2.0)
    b.polygons.append(
        CopperPolygon("GND", "B.Cu", ((9.8, 0.5), (13.0, 0.5), (13.0, 3.5), (9.8, 3.5)))
    )
    b.vias.extend(
        [
            Via("VDD_CORE", 8.6, 2.0, 0.2, 0.5, "F.Cu", "B.Cu"),
            Via("GND", 11.4, 2.0, 0.2, 0.5, "F.Cu", "B.Cu"),
        ]
    )
    # Pad 1 at (9.4, 2.0), size 0.6 -> edge at 9.1. Via at (8.6, 2.0), dia 0.5 -> edge at 8.85.
    # center_to_via = 0.8 mm, edge_to_via = 0.8 - 0.3 - 0.25 = 0.25 mm <= 0.6 mm (pass).
    b.traces.append(TraceSegment("VDD_CORE", "B.Cu", (9.4, 2.0), (8.6, 2.0), 0.25))

    # C3: long serpentine trace to remote via on VDD pad + short via on GND pad
    _add_cap(b, "C3", 18.0, 2.0)
    # Pad 1 at (17.4, 2.0). Serpentine path length = 6.0 mm center.
    # Edge length = 6.0 - 0.3 (pad) - 0.25 (via) = 5.45 mm > 0.6 mm => review!
    b.vias.extend(
        [
            Via("VDD_CORE", 15.4, 2.0, 0.2, 0.5, "F.Cu", "B.Cu"),
            Via("GND", 19.4, 2.0, 0.2, 0.5, "F.Cu", "B.Cu"),
        ]
    )
    b.traces.extend(
        [
            TraceSegment("VDD_CORE", "B.Cu", (17.4, 2.0), (17.4, 4.0), 0.15),
            TraceSegment("VDD_CORE", "B.Cu", (17.4, 4.0), (15.4, 4.0), 0.15),
            TraceSegment("VDD_CORE", "B.Cu", (15.4, 4.0), (15.4, 2.0), 0.15),
            TraceSegment("GND", "B.Cu", (18.6, 2.0), (19.4, 2.0), 0.25),
        ]
    )

    # C4 & C5: shared GND via + C5.1 missing effective layer-transition via (floating stub via)
    _add_cap(b, "C4", 26.0, 2.0)
    _add_cap(b, "C5", 29.0, 2.0)
    # Shared GND via at (27.5, 2.0) between C4.2 (26.6, 2.0) and C5.2 (28.4, 2.0)
    b.pads[-2] = Pad("C5", "1", "VDD_CORE", "B.Cu", 29.6, 2.0, 0.6, 0.6)
    b.pads[-1] = Pad("C5", "2", "GND", "B.Cu", 28.4, 2.0, 0.6, 0.6)
    b.vias.extend(
        [
            Via("VDD_CORE", 24.6, 2.0, 0.2, 0.5, "F.Cu", "B.Cu"),
            Via("GND", 27.5, 2.0, 0.2, 0.5, "F.Cu", "B.Cu"),
            # Blind stub via on B.Cu only reaching B.Cu -> not an effective transition via
            Via("VDD_CORE", 30.4, 2.0, 0.2, 0.5, "B.Cu", "B.Cu"),
        ]
    )
    b.traces.extend(
        [
            TraceSegment("VDD_CORE", "B.Cu", (25.4, 2.0), (24.6, 2.0), 0.25),
            TraceSegment("GND", "B.Cu", (26.6, 2.0), (27.5, 2.0), 0.25),
            TraceSegment("GND", "B.Cu", (28.4, 2.0), (27.5, 2.0), 0.25),
            TraceSegment("VDD_CORE", "B.Cu", (29.6, 2.0), (30.4, 2.0), 0.25),
        ]
    )

    report = decap_escape.evaluate(LayoutContext(b))

    # C1: via_in_pad
    c1_1, c1_2 = _pad_row(report, "C1.1"), _pad_row(report, "C1.2")
    assert c1_1["connection_kind"] == "via_in_pad" and c1_1["status"] == "pass"
    assert c1_1["center_to_via_mm"] == 0.0 and c1_1["edge_to_via_mm"] == 0.0
    assert "In2.Cu" in c1_1["landing_layers"]
    assert "In1.Cu" in c1_2["landing_layers"]
    assert _cap_row(report, "C1")["via_pair_pitch_mm"] == pytest.approx(1.2)

    # C2: short trace_to_via + coplanar_pour -> both pass with zero noise
    c2_1, c2_2 = _pad_row(report, "C2.1"), _pad_row(report, "C2.2")
    assert c2_1["connection_kind"] == "trace_to_via" and c2_1["status"] == "pass"
    assert c2_1["center_to_via_mm"] == pytest.approx(0.8, abs=1e-4)
    assert c2_1["edge_to_via_mm"] == pytest.approx(0.25, abs=1e-3)
    assert c2_1["escape_width_mm"] == pytest.approx(0.25)
    assert c2_2["connection_kind"] == "coplanar_pour" and c2_2["status"] == "pass"
    assert c2_2["edge_to_via_mm"] == 0.0
    assert _cap_row(report, "C2")["status"] == "pass"
    assert _cap_row(report, "C2")["via_pair_pitch_mm"] == pytest.approx(2.8, abs=1e-4)

    # C3: long serpentine trace -> review; short GND -> pass
    c3_1, c3_2 = _pad_row(report, "C3.1"), _pad_row(report, "C3.2")
    assert c3_1["connection_kind"] == "trace_to_via" and c3_1["status"] == "review"
    assert c3_1["center_to_via_mm"] == pytest.approx(6.0, abs=1e-4)
    assert c3_1["edge_to_via_mm"] == pytest.approx(5.45, abs=2e-3)
    assert c3_1["escape_width_mm"] == pytest.approx(0.15)
    assert c3_2["status"] == "pass"
    assert _cap_row(report, "C3")["via_pair_pitch_mm"] == pytest.approx(4.0, abs=1e-4)

    # C4 & C5: shared_via + no_local_via
    c4_2, c5_2 = _pad_row(report, "C4.2"), _pad_row(report, "C5.2")
    assert c4_2["shared_via"] is True and c4_2["shared_with"] == ["C5.2"]
    assert c5_2["shared_via"] is True and c5_2["shared_with"] == ["C4.2"]
    assert c4_2["status"] == "pass" and c5_2["status"] == "pass"
    c5_1 = _pad_row(report, "C5.1")
    assert c5_1["connection_kind"] == "no_local_via" and c5_1["status"] == "review"
    assert c5_1["edge_to_via_mm"] is None
    assert _cap_row(report, "C5")["via_pair_pitch_mm"] is None


@pytest.mark.numerical
def test_same_layer_direct_does_not_walk_past_ic_to_remote_via():
    b = _four_layer_board()
    b.components.append(Component("C1", "C_0402", "F.Cu", 3.0, 5.0, value="100n"))
    b.pads.extend(
        [
            Pad("C1", "1", "VDD_CORE", "F.Cu", 3.6, 5.0, 0.6, 0.6),
            Pad("C1", "2", "GND", "F.Cu", 2.4, 5.0, 0.6, 0.6),
        ]
    )
    # Remove U1's local VDD via and put a distant VDD via 15 mm past U1.
    b.vias = [
        Via("VDD_CORE", 20.0, 5.0, 0.2, 0.5, "F.Cu", "B.Cu"),
        Via("GND", 1.6, 5.0, 0.2, 0.5, "F.Cu", "B.Cu"),
    ]
    b.traces = [
        TraceSegment("VDD_CORE", "F.Cu", (3.6, 5.0), (5.0, 5.0), 0.25),
        TraceSegment("VDD_CORE", "F.Cu", (5.0, 5.0), (20.0, 5.0), 0.25),
        TraceSegment("GND", "F.Cu", (2.4, 5.0), (1.6, 5.0), 0.25),
    ]
    res = audit(b)
    c1_1 = _pad_row(res["decap_escape"], "C1.1")
    c1_2 = _pad_row(res["decap_escape"], "C1.2")
    assert c1_1["connection_kind"] == "same_layer_direct" and c1_1["status"] == "pass"
    assert "decap_escape/C1.1" not in res["metrics"]
    assert c1_2["connection_kind"] == "trace_to_via" and c1_2["status"] == "pass"
    assert res["metrics"]["decap_escape/C1.2"] == pytest.approx(0.25, abs=2e-3)


@pytest.mark.numerical
def test_audit_decap_escape_regression_and_hard_limit():
    b = _four_layer_board()
    _add_cap(b, "C1", 10.0, 2.0)
    b.vias.extend(
        [
            Via("VDD_CORE", 8.6, 2.0, 0.2, 0.5, "F.Cu", "B.Cu"),
            Via("GND", 11.4, 2.0, 0.2, 0.5, "F.Cu", "B.Cu"),
        ]
    )
    b.traces.extend(
        [
            TraceSegment("VDD_CORE", "B.Cu", (9.4, 2.0), (8.6, 2.0), 0.25),
            TraceSegment("GND", "B.Cu", (10.6, 2.0), (11.4, 2.0), 0.25),
        ]
    )
    baseline = audit(b)
    assert baseline["decap_escape"]["status"] == "pass"
    assert not any("decap_escape" in f for f in baseline["functional_findings"])
    assert baseline["metrics"]["decap_escape/C1.1"] == pytest.approx(0.25, abs=2e-3)

    # Regress C1.1 by moving its via farther away.
    b_reg = replace(
        b,
        vias=[*b.vias[:-2], Via("VDD_CORE", 7.4, 2.0, 0.2, 0.5, "F.Cu", "B.Cu"), b.vias[-1]],
        traces=[TraceSegment("VDD_CORE", "B.Cu", (9.4, 2.0), (7.4, 2.0), 0.25), b.traces[1]],
    )
    reg = audit(b_reg, baseline=baseline)
    assert "decap_escape/C1.1" in reg["functional_findings"]
    cmp_out = reg["comparison"]
    assert any(m["metric"] == "decap_escape/C1.1" for m in cmp_out["regressed"])
    assert cmp_out["decision"] in {"keep_baseline", "review_tradeoff"}

    # Improving from the long escape back to short escape is detected as improved.
    imp = compare(audit(b_reg), baseline)
    assert any(m["metric"] == "decap_escape/C1.1" for m in imp["improved"])

    # Explicit max_escape_mm turns violation into blocking route_limit.
    strict_res = audit(b_reg, decap_escape_max_mm=0.5)
    assert "route_limit/decap_escape/C1.1" in strict_res["functional_findings"]
    assert strict_res["decap_escape"]["status"] == "blocked"

    with pytest.raises(ValueError):
        audit(b, decap_escape_max_mm=0.0)


@pytest.mark.integration
def test_cli_decap_escape_max_mm_blocks_gate(tmp_path, monkeypatch, capsys):
    pcb = tmp_path / "mlcc.kicad_pcb"
    pcb.write_text(
        """(kicad_pcb
      (layers
        (0 "F.Cu" signal)
        (1 "In1.Cu" power)
        (2 "In2.Cu" power)
        (31 "B.Cu" signal))
      (setup (stackup
        (layer "F.Cu" (type "copper") (thickness 0.035))
        (layer "dielectric 1" (type "prepreg") (thickness 0.2) (epsilon_r 4.4))
        (layer "In1.Cu" (type "copper") (thickness 0.035))
        (layer "dielectric 2" (type "core") (thickness 1.0) (epsilon_r 4.4))
        (layer "In2.Cu" (type "copper") (thickness 0.035))
        (layer "dielectric 3" (type "prepreg") (thickness 0.2) (epsilon_r 4.4))
        (layer "B.Cu" (type "copper") (thickness 0.035))))
      (net 1 "VDD_CORE")
      (net 2 "GND")
      (footprint "C_0402" (layer "B.Cu") (at 10 5) (uuid "C1-id")
        (property "Reference" "C1") (property "Value" "100n")
        (fp_rect (start -1.0 -0.5) (end 1.0 0.5) (layer "B.Fab"))
        (fp_rect (start -1.2 -0.7) (end 1.2 0.7) (layer "B.CrtYd"))
        (pad "1" smd rect (at -0.6 0) (size 0.6 0.6) (layers "B.Cu") (net 1 "VDD_CORE"))
        (pad "2" smd rect (at 0.6 0) (size 0.6 0.6) (layers "B.Cu") (net 2 "GND")))
      (segment (start 9.4 5) (end 7.4 5) (width 0.2) (layer "B.Cu") (net 1))
      (segment (start 10.6 5) (end 11.4 5) (width 0.2) (layer "B.Cu") (net 2))
      (via (at 7.4 5) (size 0.5) (drill 0.2) (layers "F.Cu" "B.Cu") (net 1))
      (via (at 11.4 5) (size 0.5) (drill 0.2) (layers "F.Cu" "B.Cu") (net 2))
      (zone (net 2) (net_name "GND") (layer "In1.Cu")
        (polygon (pts (xy 0 0) (xy 20 0) (xy 20 10) (xy 0 10)))
        (filled_polygon (layer "In1.Cu") (pts (xy 0 0) (xy 20 0) (xy 20 10) (xy 0 10))))
      (zone (net 1) (net_name "VDD_CORE") (layer "In2.Cu")
        (polygon (pts (xy 0 0) (xy 20 0) (xy 20 10) (xy 0 10)))
        (filled_polygon (layer "In2.Cu") (pts (xy 0 0) (xy 20 0) (xy 20 10) (xy 0 10))))
      (gr_rect (start 0 0) (end 20 10) (layer "Edge.Cuts")))""",
        encoding="utf8",
    )
    pcb.with_suffix(".kicad_pro").write_text(
        json.dumps({"board": {"design_settings": {"rule_severities": {}}}}), encoding="utf8"
    )

    def clean(board_copy, output, *, save):
        return dict(
            kicad_version="10",
            source=board_copy.name,
            ignored_checks=[],
            violations=[],
            included_severities=["error", "warning"],
            unconnected_items=[],
        )

    monkeypatch.setattr(native_audit, "_run", clean)
    rc = main(
        [
            "board",
            "layout-audit",
            str(pcb),
            "--decap-escape-max-mm",
            "0.5",
            "--gate",
        ]
    )
    report = json.loads(capsys.readouterr().out)
    assert rc == 1 and report["status"] == "blocked"
    assert "route_limit/decap_escape/C1.1" in report["functional_findings"]
    assert report["decap_escape"]["pads"][0]["edge_to_via_mm"] == pytest.approx(1.45, abs=2e-3)
    assert math.isclose(report["conditions"]["decap_escape_max_mm"], 0.5)


# ===========================================================================
# Source: test_commutation.py
# ===========================================================================


def setup_parts():
    a = Pad("X", "out", "pulse", "F.Cu", 0, 0, 1, 1)
    b = replace(a, refdes="Y", x_mm=9)
    board = BoardGeometry(
        "lab", pads=[a, b], outline=BoardOutline(((-12, -12), (12, -12), (12, 12), (-12, 12)))
    )
    placements = {
        p.refdes: dict(
            anchor=(p.x_mm, 0),
            angle=0,
            locked=p is a,
            shapes={("F", k): sh.box(p.x_mm - 1, -1, p.x_mm + 1, 1) for k in ["fab", "courtyard"]},
        )
        for p in (a, b)
    }
    return board, placements, a, b


@pytest.mark.numerical
@pytest.mark.parametrize(
    ("value", "state"), [(9, "pass"), (10.8, "pass"), (10.81, "blocked"), (None, "unchecked")]
)
def test_detour_budget_and_missing_route(value, state):
    _, _, a, b = setup_parts()
    atlas = SimpleNamespace(
        route_exact=lambda *_: SimpleNamespace(length=value, hops=0) if value else None
    )
    assert _leg(atlas, "switch", a, b)["status"] == state
    assert _leg(atlas, "switch", a, replace(b, layer="B.Cu"))["status"] == "unchecked"


@pytest.mark.numerical
def test_trials_enforce_locks_keepouts_and_board():
    board, places, a, b = setup_parts()
    board.keepouts = [
        KeepoutRegion(
            "F.Cu", ((0, -12), (12, -12), (12, 12), (0, 12)), prohibit_types=("FOOTPRINTS",)
        )
    ]
    result = _trials(board, places, a, b, None, {})
    assert result["candidates"] and result["conflicts"][0]["locked"]
    for row in result["candidates"]:
        assert row["x_mm"] < -1 and row["dominant"]
        assert max(abs(row["x_mm"]), abs(row["y_mm"])) <= 11
    places["Y"]["locked"] = True
    assert not _trials(board, places, a, b, None, {})["candidates"]


@pytest.mark.numerical
def test_shorter_gap_cannot_hide_longer_return():
    board, places, a, b = setup_parts()
    # The second terminal already points toward its peer. No rotation
    # can recover the distance lost by moving the first terminal inward.
    peer = (replace(b, x_mm=10), replace(a, x_mm=11))
    result = _trials(board, places, a, b, peer, {})
    assert result["candidates"] and not any(c["dominant"] for c in result["candidates"])


@pytest.mark.numerical
def test_three_legs_and_nonwaivable_spacing():
    board, places, a, b = setup_parts()
    x = replace(a, pin="s", net="supply", y_mm=1)
    y = replace(x, refdes="Z", y_mm=2)
    p = replace(b, pin="g", net="ret", y_mm=1)
    q = replace(y, pin="g", net="ret", y_mm=3)
    stage = SimpleNamespace(ref="X", high_side="X", src="supply", ground_in="ret")
    ctx = SimpleNamespace(
        board=board,
        stages={"X": stage},
        pads_for=lambda ref, net: [p if ref == "Y" else q],
        copper=SimpleNamespace(
            route_exact=lambda u, v: SimpleNamespace(
                hops=0, length=sh.Point(u.x_mm, u.y_mm).distance(sh.Point(v.x_mm, v.y_mm))
            )
        ),
    )
    pairs = {("commutation", "X.out", "Y.out"): (a, b), ("input_bypass", "X.s", "Z.s"): (x, y)}
    loop = optimize(ctx, pairs, places, {})["loops"][0]
    assert loop["complete"] and len(loop["legs"]) == 3
    assert loop["legs"][0]["avoidable_spacing"] and loop["legs"][0]["status"] == "blocked"
    empty = dict(unknown=[], findings=[])
    issues = list(
        _issues(
            dict(
                assembly=empty,
                copper_loops=empty,
                native_drc={"failure": "mock"},
                ampacity=None,
                functional_findings=["critical_loop/switch/X.out/Y.out"],
                functional_unknown=[],
            )
        )
    )
    assert ("layout", "blocked", "critical_loop/switch/X.out/Y.out") in issues


@pytest.mark.integration
def test_native_lock_and_back_face_anchor(tmp_path):
    board = tmp_path / "sample.kicad_pcb"
    board.write_text("""(kicad_pcb (footprint "pkg" (layer "B.Cu") (locked yes) (at 12 7 90)
        (property "Reference" "Y") (fp_rect (start -1 -2) (end 1 2) (layer "B.Fab"))
        (fp_rect (start -2 -3) (end 2 3) (layer "B.CrtYd"))))""")
    places = {}
    check_assembly(read_root(board), placement=places)
    assert places["Y"]["locked"] and places["Y"]["anchor"] == (12, -7)
    assert places["Y"]["shapes"]["B", "courtyard"].bounds == pytest.approx((9, -9, 15, -5))
