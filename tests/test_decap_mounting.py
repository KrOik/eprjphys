"""Mounting paths, partial inductance, return-port stamping and PDN consistency."""

import json
from dataclasses import replace
from pathlib import Path

import numpy as np
import pytest
from shapely.geometry import LineString, Point, Polygon, box

from eprjphys.adapters import load_board
from eprjphys.core.intent import PowerIntent, PowerRailIntent, draft_power_intent_from_board
from eprjphys.core.ir import (
    BoardGeometry,
    Component,
    CopperPolygon,
    NetInfo,
    Pad,
    StackupLayer,
    TraceSegment,
    Via,
)
from eprjphys.core.telemetry import reset_default_tracker
from eprjphys.solvers import ReturnStudy
from eprjphys.solvers.gnd_return import (
    GndReturnScanConfig,
    NoiseAggressorSpec,
    NoiseVictimSpec,
    _auto_detect_decaps,
    _build_gnd_mesh,
    parse_gnd_scan_config,
)
from eprjphys.solvers.pdn_ic_target import evaluate_pdn_targets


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


def test_collinear_trace_width_step_preserves_both_filament_radii():
    board = coupon(False)
    board.traces[:1] = [
        TraceSegment("VCC", "S", (4, 4), (4, 4.4), 0.12),
        TraceSegment("VCC", "S", (4, 4.4), (4, 5), 0.30),
    ]
    path = detected(board).mounting["power"][0]
    assert path["width_mm"] == (0.12, 0.30)
    assert path["fanout_mm"] == pytest.approx(1.0)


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


def test_stm32_detects_real_fanout_and_preserves_unresolved_part():
    board = load_board(
        Path(__file__).parents[1] / "src" / "eprjphys" / "demo" / "eprjphys_demo.epro2"
    )
    intent = draft_power_intent_from_board(board)
    caps = _auto_detect_decaps(
        board, "GND", [layer.name for layer in board.copper_layers()], intent=intent
    )
    assert len(caps) == 9
    assert sum(c.mounting["method"] == "coupled_copper" for c in caps) == 8
    by_ref = {c.refdes: c for c in caps}
    assert by_ref["C22"].mounting["method"] == "package_only"
    c15 = by_ref["C15"]
    assert all(len(c15.mounting[k]) == 2 for k in ("power", "ground"))
    assert c15.mounting_esl_h * 1e9 == pytest.approx(1.97, abs=0.01)
    targets = evaluate_pdn_targets(board, intent, step_a=0.2)
    data = [c for x in targets["ics"] for c in x["capacitors"]]
    assert data
    for x in data:
        assert x["mounting"] == by_ref[x["refdes"]].mounting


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


def test_cache_respects_bias_and_assembly_and_seals_for_each_surface(tmp_path):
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
