"""Isolated EPV1 round-trips for complete field and board-study results."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest

from eprjphys import pipeline
from eprjphys.adapters import load_board
from eprjphys.core.intent import PowerIntent, draft_power_intent_from_board
from eprjphys.core.ir import BoardGeometry, Component, NetInfo, Pad
from eprjphys.core.payload import dumps_canonical
from eprjphys.core.performance_mode import performance_budget_scope
from eprjphys.core.telemetry import TelemetryTracker, reset_default_tracker
from eprjphys.core.vault_crypto import vault_key_scope
from eprjphys.core.watermark import verify_structured_dict
from eprjphys.result_cache import _FallbackSolverDiskCache, _resolve_cache_ttl_seconds
from eprjphys.server import board_studies as studies

DEMO = Path(__file__).resolve().parents[1] / "src" / "eprjphys" / "demo" / "eprjphys_demo.epro2"
SWEEP = {"n_points": 7, "dx_mm": 2.0, "max_refinement_points": 0}
KEY = bytes(range(32))


def restart():
    pipeline._GND_RETURN_SCAN_CACHE.clear()
    studies._BOARD_STUDY_CACHE.clear()


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    restart()
    for name in ("USERPROFILE", "HOME", "EPRJPHYS_HOME"):
        monkeypatch.setenv(name, str(tmp_path))
    monkeypatch.setenv("EPRJPHYS_LOCAL_VAULT_KEY_PATH", str(tmp_path / "user.key"))
    monkeypatch.setenv("DO_NOT_TRACK", "1")
    monkeypatch.setenv("EPRJPHYS_TELEMETRY", "0")
    monkeypatch.delenv("EPRJPHYS_CACHE_TTL_HOURS", raising=False)
    reset_default_tracker()
    try:
        yield
    finally:
        restart()
        reset_default_tracker()


@pytest.fixture
def counted(monkeypatch):
    counts = {"gnd": 0, "study": 0}

    def scan(*args, **kwargs):
        counts["gnd"] += 1
        value = {"curves": {"z": [counts["gnd"]]}}
        return SimpleNamespace(to_dict=lambda: value)

    def study(*args, **kwargs):
        counts["study"] += 1
        return {"lanes": [{"value": counts["study"]}]}

    monkeypatch.setattr(pipeline, "solve_gnd_return_noise_scan", scan)
    monkeypatch.setattr(studies, "run_study", study)
    return counts


def pair(board, root, **kwargs):
    gnd = pipeline.run_gnd_noise_scan(board, cache_dir=root, **kwargs)
    study = studies.study_payload(
        board, PowerIntent(), "channel", {}, "ext_ui", cache_dir=root, **kwargs
    )
    return gnd["cache_source"], study["cache"]["source"]


def test_real_gnd_disk_to_lru_and_reseal(tmp_path, monkeypatch):
    board = load_board(DEMO)
    with vault_key_scope(KEY):
        first = pipeline.run_gnd_noise_scan(
            board, config=SWEEP, cache_dir=tmp_path, out_json=tmp_path / "first.json"
        )
        assert not first["cache_hit"] and first["cache_source"] == "computed"
        assert verify_structured_dict(first).surface == "cli"
        expected = dumps_canonical(first["curves"])
        assert first["field_snapshots"]["frames"]
        first["curves"].clear()
        restart()

        def no_solve(*args, **kwargs):
            pytest.fail("cache hit should not invoke a solver")

        monkeypatch.setattr(pipeline, "solve_gnd_return_noise_scan", no_solve)
        board.name = "renamed"
        board.parse_warnings = ["current parse"]
        for surface, source in [("ext_ui", "disk"), ("mcp", "memory")]:
            result = pipeline.run_gnd_noise_scan(
                board, config=SWEEP, cache_dir=tmp_path, surface=surface
            )
            assert result["cache_hit"] and result["cache_source"] == source
            assert verify_structured_dict(result).surface == surface
            assert result["board_name"] == "renamed"
            assert result["parse_warnings"] == ["current parse"]
            assert "out_json" not in result
            assert dumps_canonical(result["curves"]) == expected
            assert result["field_snapshots"] == first["field_snapshots"]
            result["curves"].clear()


def test_audit_cache_tracks_footprint_and_route_changes_only_for_affected_studies(monkeypatch):
    from eprjphys.core.ir import FootprintGraphic

    board = load_board(DEMO)
    intent = draft_power_intent_from_board(board)
    mark = FootprintGraphic("Top Silkscreen Layer", (((1, 2), (1, 3)),), 0.15)
    part = board.components[0]
    revised = replace(part, footprint_graphics=(*part.footprint_graphics, mark))
    updated = replace(board, components=[revised, *board.components[1:]])
    cache = studies.BoardStudyCache()

    def keys(source):
        return [
            cache.key("same-copper", source, intent, "readiness", {"category": cat}, "cli")
            for cat in ("all", "power", "channel")
        ]

    current = keys(board)
    different = keys(updated)
    assert [a != b for a, b in zip(current, different, strict=True)] == [True, True, False]
    # Reconstruct the pre-endpoint key. Only results that include an audit expire.
    monkeypatch.setattr(studies, "_includes_layout", lambda *args: False)
    assert [a != b for a, b in zip(current, keys(board), strict=True)] == [True, True, False]


@pytest.mark.parametrize("action", ["pdntarget", "channel", "readiness", "xtalk"])
def test_real_study_disk_and_memory_keep_complete_report(tmp_path, action, monkeypatch):
    board = load_board(DEMO)
    intent = draft_power_intent_from_board(board)
    cfg = {"points": 65, "top_n": 3, "compare": False}

    def fetch():
        return studies.study_payload(board, intent, action, cfg, "ext_ui", cache_dir=tmp_path)

    first = fetch()
    assert first.pop("cache") == {"hit": False, "source": "computed"}
    if action == "readiness":
        loops = first["layout_audit"]["decoupling_loops"]
        assert loops and all(
            row["capacitor_power_pin"] != row["capacitor_ground_pin"] for row in loops
        )
    if action == "xtalk":
        assert "suggested_patches" in first
    first.pop("integrity_seal")
    restart()

    def unexpected(*args, **kwargs):
        pytest.fail("warm report should include all expensive postprocessing")

    for name in ("run_study", "run_layout_audit", "signal_patches"):
        monkeypatch.setattr(studies, name, unexpected)
    for source in ("disk", "memory"):
        warm = fetch()
        assert warm.pop("cache") == {"hit": True, "source": source}
        assert verify_structured_dict(warm).surface == "ext_ui"
        warm.pop("integrity_seal")
        assert dumps_canonical(warm) == dumps_canonical(first)


def test_real_process_restart_with_same_vault(tmp_path):
    with vault_key_scope(KEY):
        board = load_board(DEMO)
        before = pipeline.run_gnd_noise_scan(board, config=SWEEP, cache_dir=tmp_path)
        study = studies.study_payload(
            board, PowerIntent(), "readiness", {"category": "channel"}, "cli", cache_dir=tmp_path
        )
        restart()
    code = """
import json, sys
from eprjphys.adapters import load_board
from eprjphys.core.intent import PowerIntent
from eprjphys.core.vault_crypto import vault_key_scope
from eprjphys.pipeline import run_gnd_noise_scan
from eprjphys.server.board_studies import study_payload
board = load_board(sys.argv[1])
with vault_key_scope(bytes(range(32))):
    gnd = run_gnd_noise_scan(board, config=json.loads(sys.argv[3]), cache_dir=sys.argv[2])
    study = study_payload(board, PowerIntent(), 'readiness', {'category':'channel'},
                          'cli', cache_dir=sys.argv[2])
    print(json.dumps([gnd['cache_source'], study['cache']['source'],
                      gnd['frequencies_hz'], study['items']]))
"""
    proc = subprocess.run(
        [sys.executable, "-c", code, str(DEMO), str(tmp_path), json.dumps(SWEEP)],
        check=True,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert json.loads(proc.stdout) == ["disk", "disk", before["frequencies_hz"], study["items"]]


def test_refresh_and_canonical_parameters(tmp_path, counted):
    board = BoardGeometry("test", components=[Component("C1", "", "T", 1, 2, value="1uF")])
    assert pair(board, tmp_path) == ("computed", "computed")
    assert pair(board, tmp_path) == ("memory", "memory")
    assert pair(board, tmp_path, force_refresh=True) == ("computed", "computed")
    restart()
    refreshed = pipeline.run_gnd_noise_scan(board, cache_dir=tmp_path)
    assert refreshed["cache_source"] == "disk" and refreshed["curves"]["z"] == [2]
    refreshed["curves"]["z"][0] = 999
    assert pipeline.run_gnd_noise_scan(board, cache_dir=tmp_path)["curves"]["z"] == [2]

    def fetch(config, surface="ext_ui", action="channel", intent=None):
        return studies.study_payload(
            board, intent or PowerIntent(), action, config, surface, cache_dir=tmp_path
        )

    disk = fetch({})
    assert disk["cache"]["source"] == "disk" and disk["lanes"][0]["value"] == 2
    disk["lanes"].clear()
    assert fetch({})["lanes"][0]["value"] == 2
    assert fetch({"board_token": "new", "force_refresh": False})["cache"]["hit"]
    config = {"points": 65, "profile_overrides": {"rise_ps": 1, "tx_ohm": 50}}
    assert not fetch(config)["cache"]["hit"]
    assert fetch({"profile_overrides": {"tx_ohm": 50, "rise_ps": 1}, "points": 65})["cache"]["hit"]
    assert not fetch(config, "cli")["cache"]["hit"]
    assert not fetch(config, action="waveform")["cache"]["hit"]
    other = PowerIntent(c_at_bias={"C1": 3e-7})
    assert not fetch(config, intent=other)["cache"]["hit"]
    with performance_budget_scope(True):
        assert not fetch(config)["cache"]["hit"]
        assert fetch(config)["cache"]["hit"]
    assert fetch(config)["cache"]["hit"]
    assert not pipeline.run_gnd_noise_scan(board, config=SWEEP, cache_dir=tmp_path)["cache_hit"]
    assert not pipeline.run_gnd_noise_scan(board, cache_dir=tmp_path, intent=other)["cache_hit"]
    before = pipeline.compute_geometry_hash(board)
    board.components[0] = replace(board.components[0], dnp=True)
    assert pipeline.compute_geometry_hash(board) == before
    assert pair(board, tmp_path) == ("computed", "computed")
    assert counted == {"gnd": 5, "study": 8}


def test_milled_slot_changes_invalidate_equal_diameter_results(tmp_path, counted):
    pad = Pad("J1", "1", "GND", "Top", 0, 0, 2.0, 2.0, drill_mm=0.5)
    board = BoardGeometry("slot", pads=[pad])
    assert pair(board, tmp_path) == ("computed", "computed")
    restart()
    board.pads[0] = replace(
        pad, drill_outline_mm=((-0.8, -0.25), (0.8, -0.25), (0.8, 0.25), (-0.8, 0.25))
    )
    assert pair(board, tmp_path) == ("computed", "computed")
    restart()
    board.pads[0] = pad
    assert pair(board, tmp_path) == ("disk", "disk")
    assert counted == {"gnd": 2, "study": 2}


def test_selective_clear_cold_disk_and_vault_isolation(tmp_path, counted):
    a = BoardGeometry("private-board-A")
    b = BoardGeometry("private-board-B", nets={"V": NetInfo("V")})
    gh = pipeline.compute_geometry_hash(a)
    with vault_key_scope(KEY):
        assert pair(a, tmp_path) == ("computed", "computed")
        assert pair(b, tmp_path) == ("computed", "computed")
    with vault_key_scope(KEY[::-1]):
        assert pair(a, tmp_path) == ("computed", "computed")
    restart()
    for namespace in ("board_study", "gnd_return"):
        files = list((tmp_path / namespace).iterdir())
        assert len(files) == 3
        for path in files:
            assert path.suffix == ".enc" and len(path.stem) == 64 and gh not in path.name
            blob = path.read_bytes()
            assert blob.startswith(b"EPV1")
            assert all(mark not in blob for mark in (gh.encode(), b"private-board", b'"entry"'))
    with vault_key_scope(KEY):
        assert pipeline.clear_gnd_scan_cache(gh, cache_dir=tmp_path) == 1
        assert studies.clear_board_study_cache(gh, cache_dir=tmp_path) == 1
        assert len(list(tmp_path.glob("*/*.enc"))) == 4
        assert pair(b, tmp_path) == ("disk", "disk")
        assert pair(a, tmp_path) == ("computed", "computed")
    with vault_key_scope(KEY[::-1]):
        assert pair(a, tmp_path) == ("disk", "disk")
        pipeline.clear_gnd_scan_cache(cache_dir=tmp_path)
        studies.clear_board_study_cache(cache_dir=tmp_path)
        assert len(list(tmp_path.glob("*/*.enc"))) == 4
    with vault_key_scope(KEY):
        assert pair(a, tmp_path) == ("memory", "memory")
    assert counted == {"gnd": 4, "study": 4}


def test_default_path_explicit_memory_and_known_roots(tmp_path, counted):
    board = BoardGeometry("test")
    assert not pipeline.run_gnd_noise_scan(board)["cache_hit"]
    default = studies.study_payload(board, PowerIntent(), "channel", {}, "ext_ui")
    assert not default["cache"]["hit"]
    assert pair(board, None) == ("computed", "computed")
    assert pair(board, tmp_path) == ("computed", "computed")
    assert counted == {"gnd": 3, "study": 3}  # Three independent stores per service.

    pipeline.clear_gnd_scan_cache(cache_dir=None)
    studies.clear_board_study_cache(cache_dir=None)
    assert pair(board, None) == ("computed", "computed")
    assert pair(board, tmp_path) == ("memory", "memory")
    assert counted == {"gnd": 4, "study": 4}  # Only the memory-only store recomputed.
    restart()  # Drain shared-backend writes before inspecting the directories.
    root = tmp_path / ".cache" / "eprjphys" / "bridge_cache"
    for ns in ("gnd_return", "board_study"):
        assert len(list((root / ns).glob("*.enc"))) == 1
        assert len(list((tmp_path / ns).glob("*.enc"))) == 1
    assert pair(board, tmp_path) == ("disk", "disk")
    gh = pipeline.compute_geometry_hash(board)
    pipeline.clear_gnd_scan_cache(gh)
    studies.clear_board_study_cache(gh)
    assert not list(tmp_path.rglob("*.enc"))
    assert counted == {"gnd": 4, "study": 4}


def test_ttl_zero_expiry_and_tamper(tmp_path, counted, monkeypatch):
    board = BoardGeometry("test")
    monkeypatch.setenv("EPRJPHYS_CACHE_TTL_HOURS", "0")
    for _ in range(2):
        assert pair(board, tmp_path) == ("computed", "computed")
    assert not list(tmp_path.rglob("*.enc"))
    assert pair(board, tmp_path, ttl_seconds=60) == ("computed", "computed")
    assert pair(board, tmp_path, ttl_seconds=60) == ("memory", "memory")
    restart()
    for path in tmp_path.rglob("*.enc"):
        os.utime(path, (1, 1))
    assert pair(board, tmp_path, ttl_seconds=60) == ("computed", "computed")
    restart()
    for path in tmp_path.rglob("*.enc"):
        blob = path.read_bytes()
        path.write_bytes(blob[:-1] + bytes([blob[-1] ^ 1]))
    assert pair(board, tmp_path, ttl_seconds=60) == ("computed", "computed")
    assert counted == {"gnd": 5, "study": 5}


def test_fallback_authenticated_storage_and_defaults(tmp_path, monkeypatch):
    assert _resolve_cache_ttl_seconds(True) == 30 * 86400
    assert _resolve_cache_ttl_seconds(False) == 86400
    monkeypatch.setenv("EPRJPHYS_CACHE_TTL_HOURS", "nan")
    assert _resolve_cache_ttl_seconds(True) == 30 * 86400
    cache = _FallbackSolverDiskCache("gnd_return", cache_dir=tmp_path, max_entries=1)
    cache.put("first", {"value": [1]}, geometry_hash="a")
    cache.put("second", {"value": [2]}, geometry_hash="b")
    assert cache.get("first") == ({"value": [1]}, "disk")
    assert cache.get("first") == ({"value": [1]}, "memory")
    assert cache.stats()["hits"] == 2
    assert cache.clear(geometry_hash="a") == 1
    assert cache.get("first") == (None, "computed")
    assert cache.get("second") == ({"value": [2]}, "disk")


def test_bad_disk_degrades_and_clear_during_solve(tmp_path, counted, monkeypatch):
    board = BoardGeometry("test")
    target = tmp_path / "not-a-directory"
    target.write_bytes(b"unchanged")
    assert pair(board, target) == ("computed", "computed")
    assert pair(board, target) == ("memory", "memory")
    assert target.read_bytes() == b"unchanged"
    started, resume = threading.Event(), threading.Event()
    original = studies.run_study

    def paused(*args, **kwargs):
        started.set()
        assert resume.wait(10)
        return original(*args, **kwargs)

    monkeypatch.setattr(studies, "run_study", paused)
    with ThreadPoolExecutor(max_workers=1) as pool:
        future = pool.submit(
            studies.study_payload, board, PowerIntent(), "channel", {}, "cli", cache_dir=tmp_path
        )
        try:
            assert started.wait(10)
            studies.clear_board_study_cache(
                pipeline.compute_geometry_hash(board), cache_dir=tmp_path
            )
        finally:
            resume.set()
        assert not future.result()["cache"]["hit"]
    assert not list(tmp_path.rglob("*.enc"))


def test_cache_events_omit_request_data(tmp_path, counted, monkeypatch):
    events = []

    def capture(self, event, **kwargs):
        if event == "solver.result_cache":
            events.append(kwargs["properties"])
        return True

    monkeypatch.setattr(TelemetryTracker, "track", capture)
    board = BoardGeometry("private-project")
    pair(board, tmp_path)
    pair(board, tmp_path)
    assert events == [
        {"study": ns, "cache_source": source}
        for source in ("computed", "memory")
        for ns in ("gnd_return", "board_study")
    ]
