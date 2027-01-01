"""Equivalence and invalidation tests for board-scoped physical intermediates."""

from dataclasses import asdict, replace
from types import SimpleNamespace

import pytest

from eprjphys.core.intent import PowerIntent
from eprjphys.core.interface_profiles import GENERIC
from eprjphys.core.performance_mode import performance_budget_scope
from eprjphys.solvers import board_studies as studies
from eprjphys.solvers import decap_mounting as mounts
from eprjphys.solvers import layout_pitfalls as review
from eprjphys.solvers import si_channel
from eprjphys.solvers.copper_inputs import CopperInputs
from eprjphys.solvers.layout_copper import CopperAtlas, layout_pads
from eprjphys.solvers.si_line_rlgc import LineSpec
from eprjphys.solvers.si_route import Lane
from helpers.board_builders import coupon
from test_layout_pitfalls import _spokes
from test_progressive_bridge_jobs import _request
from test_progressive_bridge_jobs import server as live_server

server = live_server


def lane(name="D1", pair=False):
    modes = [[("line", LineSpec(45)), ("line", LineSpec(13))]]
    if pair:
        modes.append([("line", LineSpec(58))])
    return Lane((name, name + "N") if pair else (name,), modes, 0.0, [], [], [])


@pytest.mark.parametrize("pair", [False, True])
def test_incremental_receiver_is_identical_to_fresh_full_solution(pair):
    route = lane(pair=pair)
    changes = [
        dict(max_loss_db=0.01, min_return_db=12),
        dict(equalization="auto", ctle_max_db=6, dfe_taps=2),
        dict(rj_ps=1, dj_ps=4, eye_ber=1e-10),
        dict(min_eye_mv=120, min_eye_ui=0.1),
        dict(swing_mv=610, max_scd21_db=-70),
        dict(rx_pf=0.28, tx_ohm=58, rx_ohm=63),
        dict(rate_gbps=1.9, rise_ps=65),
    ]
    profile = GENERIC
    old = None
    for edit in [{}] + changes:
        profile = replace(profile, **edit)
        options = dict(points=257, spectrum=False)
        current = studies._solve_channels([route], [profile], options, previous=old, keep=True)
        assert current[0].result == si_channel.analyze_channel(route, profile, **options)
        old = current


@pytest.fixture(scope="module")
def coupon_board():
    return coupon()


@pytest.fixture(scope="module")
def spokes_board():
    return _spokes()


@pytest.fixture(scope="module")
def demo_bytes() -> bytes:
    from eprjphys.demo import demo_board_bytes

    return demo_board_bytes()


def test_cache_keys_and_detached_results(monkeypatch, coupon_board):
    b = coupon_board
    c = studies.ChannelCache()
    scans = []
    solves = []

    def scan(board, **kw):
        scans.append(kw)
        return SimpleNamespace()

    monkeypatch.setattr(studies, "scan_board_impedance", scan)

    def extract(board, report, config):
        return [lane()], [studies._profile(board, "D1", config)], []

    monkeypatch.setattr(studies, "_lanes", extract)
    real = si_channel.lane_scattering

    def scattering(*a, **kw):
        solves.append(1)
        return real(*a, **kw)

    monkeypatch.setattr(si_channel, "lane_scattering", scattering)

    def run(**kw):
        return studies.run_study(b, PowerIntent(), "channel", dict(spectrum=False, **kw))

    with c.scope(b):
        first = run()
        first["lanes"][0]["tdr"]["rho"].clear()
        assert run()["lanes"][0]["tdr"]["rho"]
        run(rj_ps=2)
        run(profile_overrides={"rx_ohm": 62})
        assert len(scans) == len(solves) == 1
        run(points=257)
        assert (len(scans), len(solves)) == (1, 2)
        run(points=257, ref=51)
        assert len(solves) == 3
        run(roughness="smooth")
        assert len(scans) == 2 and len(solves) == 4
        with pytest.raises(ValueError):
            run(roughness="smooth", equalization="invalid")
        assert run(roughness="smooth")["lanes"][0]["tdr"]["rho"]
        assert len(solves) == 4
    with c.scope(coupon()):
        run()
    assert len(scans) == 3
    with c.scope(b):
        for law, rq in (("groisse", 0.5), ("hammerstad", 0.5), ("hammerstad", 1.0)):
            options = dict(roughness_model=law, rq_um=rq)
            result = run(**options)
            assert result["copper_model"] == dict(roughness="measured", **options)
            assert run(**options) == result
        assert len(scans) == 6


def test_layout_measurements_replay_only_pure_limits(monkeypatch, spokes_board):
    board = spokes_board
    cache = review.LayoutCache()
    contexts = []
    original = review.LayoutContext

    def new(*args):
        contexts.append(1)
        return original(*args)

    monkeypatch.setattr(review, "LayoutContext", new)

    def run(**limits):
        return review.audit_layout(board, layout_limit_overrides=limits)

    with cache.scope(board):
        first = run()
        first.findings.clear()
        assert run().findings
        updated = run(LAY_PAD_SPOKES=0.1)
        assert not updated.findings
        assert len(contexts) == 1
        run(LAY_POUR_NECK=0.35)
        assert len(contexts) == 2
        run(LAY_PAD_SPOKES=False)
        assert len(contexts) == 3
    assert updated == run(LAY_PAD_SPOKES=0.1)


def test_mounting_and_layout_share_only_raw_geometry(spokes_board):
    board = spokes_board
    cache = mounts.MountingCache()
    with cache.scope(board):
        index = mounts.MountingIndex(board, {"F.Cu": 0, "B.Cu": 1})
        index._layer("3V3", "F.Cu")
        atlas = CopperAtlas(board, layout_pads(board))
        assert atlas._inputs is index.inputs
        assert id(board.polygons[0]) in atlas._inputs._shapes
        assert CopperInputs.current(coupon()) is None
        assert atlas.plane("3V3", "F.Cu").area > 0
    assert CopperInputs.current(board) is None


def test_overlapping_mounting_batches_extend_same_index(coupon_board):
    board = coupon_board
    z = {"S": 0, "G": 0.2, "P": 1}
    p, g = board.pads[:2]
    pairs = [(replace(p, refdes=f"C{i}"), replace(g, refdes=f"C{i}")) for i in range(30)]
    expected = mounts.extract_mountings(board, z, pairs)
    cache = mounts.MountingCache()
    with cache.scope(board), performance_budget_scope(True, ratio=0.95):
        assert mounts.extract_mountings(board, z, pairs[:2]) == expected[:2]
        index = cache._index
        assert mounts.extract_mountings(board, z, pairs) == expected
        assert cache._index is index
        mounts.extract_mountings(board, {**z, "P": 0.98}, pairs[:1])
        assert cache._index is not index


def test_dynamic_batches_preserve_order_and_all_receiver_fields():
    routes = [lane(str(i), i % 4 == 0) for i in range(49)]
    opts = dict(points=257, spectrum=False)
    profiles = [GENERIC] * len(routes)
    changed = [replace(GENERIC, equalization="auto", rj_ps=1, dfe_taps=1, ctle_max_db=3)] * len(
        routes
    )
    expected = studies._solve_channels(routes, changed, opts)
    with performance_budget_scope(True, ratio=0.95):
        states = studies._solve_channels(routes, profiles, opts, keep=True)
        actual = studies._solve_channels(routes, changed, opts, previous=states, keep=True)
    assert [state.result for state in actual] == expected
    assert all(
        asdict(p) == state.result["profile"] for state, p in zip(actual, changed, strict=True)
    )


def test_cancelled_mounting_drops_unfinished_work(coupon_board):
    from threading import Event

    from eprjphys.solvers.worker_runner import SolverWorkerError, current_cancel

    b = coupon_board
    z = {"S": 0, "G": 0.2, "P": 1}
    p, g = b.pads[:2]
    pairs = [(replace(p, refdes=f"C{i}"), replace(g, refdes=f"C{i}")) for i in range(26)]
    expected = mounts.extract_mountings(b, z, pairs)
    cache = mounts.MountingCache()
    stop = Event()
    token = current_cancel.set(stop)
    try:
        with cache.scope(b), performance_budget_scope(True, ratio=0.95):

            def cancel(done, total):
                stop.set()

            with pytest.raises(SolverWorkerError):
                mounts.extract_mountings(b, z, pairs, progress=cancel)
            assert cache._index is None and not cache._paths
            stop.clear()
            assert mounts.extract_mountings(b, z, pairs) == expected
    finally:
        current_cancel.reset(token)


def test_server_cache_used_on_receiver_edit_and_cleared(server, monkeypatch, demo_bytes):
    calls = []
    original = studies._lanes

    def count(*a, **kw):
        calls.append(1)
        return original(*a, **kw)

    monkeypatch.setattr(studies, "_lanes", count)
    t = _request(server, "inspect?filename=demo.epro2", demo_bytes)["board_token"]
    req = dict(board_token=t, force_refresh=True)

    def run(jitter):
        cfg = {"spectrum": False, "points": 129, "rj_ps": jitter}
        return _request(server, "signal/channel", dict(req, config=cfg))["lanes"]

    first = run(0.0)
    second = run(1.0)
    assert first and second and first[0]["profile"] != second[0]["profile"]
    assert calls == [1]
    _request(server, "cache/clear", {"board_token": t})
    assert run(1.0) == second
    assert calls == [1, 1]
