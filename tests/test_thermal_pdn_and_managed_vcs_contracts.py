"""Regression tests for v0.4.0 backend bugfixes (thermal domain, BUG-01, BUG-02, BUG-06/07)."""

from __future__ import annotations

import hashlib
from pathlib import Path

import pytest

from eprjphys.adapters.jlc_eprj3 import load_jlc_board
from eprjphys.core.intent import draft_power_intent_from_board, load_power_intent
from eprjphys.core.ir import (
    BoardGeometry,
    Component,
    CopperPolygon,
    Pad,
    StackupLayer,
    TraceSegment,
)
from eprjphys.pipeline import load_board, run_layout_audit
from eprjphys.server.http_bridge import _BOARD_BOX, CachedBoardEntry, _snapshot_managed_repair
from eprjphys.solvers.integrity import analyze as analyze_integrity
from eprjphys.solvers.thermal_25d import (
    extract_device_heat_sources_from_board,
    solve_coupled_electro_thermal_from_board,
)
from eprjphys.vcs.store import HardwareRepo, LockConflictError

DEMO_BOARD = (
    Path(__file__).resolve().parents[1] / "src" / "eprjphys" / "demo" / "eprjphys_demo.epro2"
)


def test_thermal_coupled_uses_full_board_bounds_across_nets() -> None:
    """Solving a short net (+5V) vs wide net (3V3) must both use the full PCB thermal domain."""
    board = load_jlc_board(DEMO_BOARD)
    r_5v = solve_coupled_electro_thermal_from_board(
        board,
        "+5V",
        source_refs=["USB1"],
        sink_refs=["LDO1"],
        total_current_a=0.5,
        dx_mm=0.5,
        dy_mm=0.5,
        ambient_temp_c=35.0,
        device_powers={"LDO1": 0.51, "U1": 0.15},
    )
    r_3v3 = solve_coupled_electro_thermal_from_board(
        board,
        "3V3",
        source_refs=["LDO1"],
        sink_refs=["U1"],
        total_current_a=0.3,
        dx_mm=0.5,
        dy_mm=0.5,
        ambient_temp_c=35.0,
        device_powers={"LDO1": 0.51, "U1": 0.15},
    )
    # Both runs must share the full board lattice rather than truncating to the target net's bbox.
    assert r_5v.thermal_result.temperature_c.shape == r_3v3.thermal_result.temperature_c.shape
    assert r_5v.peak_temp_c < 95.0
    assert r_3v3.peak_temp_c < 95.0
    assert abs(r_5v.peak_temp_c - r_3v3.peak_temp_c) < 6.5


def test_extract_device_heat_source_respects_pad_copper_polygons() -> None:
    """Custom asymmetric pads (e.g. SOT-89 keyhole tab) must use polygon extents, not bbox."""
    asym_poly = CopperPolygon(
        net="+3V3",
        layer="Top Layer",
        exterior_mm=((13.0, 1.34), (15.0, 1.34), (15.0, 6.72), (13.0, 6.72)),
    )
    board = BoardGeometry(
        name="asym_pad",
        stackup=[
            StackupLayer(name="Top Layer", index=1, kind="copper", thickness_m=35e-6),
        ],
        components=[
            Component(component_id="c_u4", refdes="U4", layer="Top Layer", x_mm=14.0, y_mm=3.2)
        ],
        pads=[
            Pad(
                refdes="U4",
                pin="2",
                net="+3V3",
                layer="Top Layer",
                x_mm=14.0,
                y_mm=3.22,
                width_mm=2.0,
                height_mm=5.38,
                copper_polygons=(asym_poly,),
            )
        ],
        traces=[
            TraceSegment(
                net="+3V3",
                layer="Top Layer",
                start_mm=(14.0, 2.0),
                end_mm=(20.0, 2.0),
                width_mm=0.5,
            )
        ],
    )
    sources = extract_device_heat_sources_from_board(board, device_powers={"U4": 0.51})
    assert len(sources) == 1
    cx, cy, w_mm, h_mm = sources[0].region
    assert cy == pytest.approx(0.5 * (1.34 + 6.72), abs=1e-3)
    assert h_mm == pytest.approx(6.72 - 1.34, abs=1e-3)
    assert cx == pytest.approx(14.0, abs=1e-3)
    assert w_mm == pytest.approx(2.0, abs=1e-3)


def test_bug01_layout_returns_best_loop_typed_without_starred_tuple() -> None:
    """audit_layout decouple loop solver runs cleanly and produces deterministic loop metrics."""
    board = load_board(DEMO_BOARD)
    intent = load_power_intent(DEMO_BOARD.with_name("power-intent.yaml"))
    summary = run_layout_audit(board, intent)
    assert len(summary["decoupling_loops"]) == 5
    for loop in summary["decoupling_loops"]:
        assert loop["length_mm"] > 0.0
        assert loop["area_mm2"] >= 0.0


def test_bug02_integrity_overrides_step_and_deduplicates_preview_warning() -> None:
    """Explicit step_a/slew_a_per_us overrides suppress preview warnings; fallback warns once."""
    board = load_jlc_board(DEMO_BOARD)
    intent = draft_power_intent_from_board(board)

    res_explicit = analyze_integrity(
        board,
        "zprofile",
        intent=intent,
        config={"net": "3V3", "load_ref": "U1", "step_a": 0.15, "slew_a_per_us": 0.5, "dx_mm": 0.5},
    )
    preview_warns = [w for w in res_explicit.get("warnings", []) if "未配置阶跃" in w]
    assert preview_warns == []

    res_fallback = analyze_integrity(
        board,
        "zprofile",
        intent=intent,
        config={"net": "3V3", "dx_mm": 0.5},
    )
    fallback_warns = [w for w in res_fallback.get("warnings", []) if "未配置阶跃" in w]
    assert len(fallback_warns) <= 1


@pytest.mark.integration
def test_bug06_and_bug07_locked_managed_repair_and_sequential_commit(tmp_path: Path) -> None:
    """Repair auto-snapshot must not self-block on local lock; commit advances lock base_sha256."""
    repo_root = tmp_path / "managed_ws"
    repo_root.mkdir()
    board_file = repo_root / "PCB.epro2"
    v1_bytes = DEMO_BOARD.read_bytes()
    board_file.write_bytes(v1_bytes)

    repo = HardwareRepo(repo_root)
    repo.init()
    c1 = repo.commit(board_file, "v1 baseline", author="8529517A")

    # Acquire lock held by local owner '8529517A'
    lock = repo.acquire_lock(
        board_file,
        "8529517A",
        base_sha256=c1["source_sha256"],
        reason="Editing PCB",
    )

    # Another owner is still blocked
    with pytest.raises(LockConflictError):
        repo.commit(board_file, "Other owner commit", author="other-user")

    # Simulate patch applied to board_file (different bytes -> modified working file)
    v2_bytes = v1_bytes + b"\x00"
    board_file.write_bytes(v2_bytes)

    board = load_jlc_board(DEMO_BOARD)
    intent = draft_power_intent_from_board(board)
    before_entry = CachedBoardEntry(
        board_token="tok_before",
        filename="PCB.epro2",
        board=board,
        intent=intent,
        _sealed_raw=_BOARD_BOX.seal(v1_bytes, aad=b"tok_before"),
        managed_workspace_root=str(repo_root),
        managed_board_path=str(board_file),
    )
    after_entry = CachedBoardEntry(
        board_token="tok_after",
        filename="PCB.epro2",
        board=board,
        intent=intent,
        _sealed_raw=_BOARD_BOX.seal(v2_bytes, aad=b"tok_after"),
        managed_workspace_root=str(repo_root),
        managed_board_path=str(board_file),
    )

    # BUG-06: auto repair snapshot succeeds instead of self-blocking on '8529517A'
    repair_commit = _snapshot_managed_repair(
        after_entry,
        before_entry,
        [{"kind": "widen_trace", "status": "applied", "new_drc_errors": 0}],
        {"before": {"max_drop_mv": 1.0}, "after": {"max_drop_mv": 0.9}},
        {"conditions_hash": hashlib.sha256(b"cond").hexdigest()},
    )
    assert repair_commit is not None
    assert repair_commit["parent_ids"] == [c1["commit_id"]]

    # BUG-07: active lock's base_sha256 advanced to repair_commit, so manual commit v2 succeeds
    v3_bytes = v2_bytes + b"\x01"
    board_file.write_bytes(v3_bytes)
    c3 = repo.commit(
        board_file,
        "Manual v2 commit after repair",
        author="8529517A",
        owner="8529517A",
        lock_token=lock["lock_id"],
        require_lock=True,
    )
    assert c3["parent_ids"] == [repair_commit["commit_id"]]
    active_locks = repo.list_locks()
    assert len(active_locks) == 1
    assert active_locks[0]["base_sha256"] == c3["source_sha256"]


@pytest.mark.integration
def test_cache_schema_version_invalidates_stale_v8_thermal_entries() -> None:
    """CACHE_SCHEMA_VERSION must be >= bridge_v9 so pre-fix thermal disk cache is bypassed."""
    from eprjphys.server.http_bridge import CACHE_SCHEMA_VERSION

    assert int(CACHE_SCHEMA_VERSION.rsplit(":bridge_v", 1)[1]) >= 9


def test_pdn_contact_multipin_selects_dominant_island_instead_of_failing() -> None:
    """A multi-pin port with one auxiliary pin on a sub-island binds to the main copper island."""
    from eprjphys.solvers.dc_ir_25d import TerminalSpec
    from eprjphys.solvers.mesh_25d import BoardDiscretization
    from eprjphys.solvers.pdn_network import _contact

    board = BoardGeometry(
        name="multipin_island",
        stackup=[StackupLayer(name="Top Layer", index=1, kind="copper", thickness_m=35e-6)],
        polygons=[
            CopperPolygon(
                net="+3V3",
                layer="Top Layer",
                exterior_mm=((0.0, 0.0), (10.0, 0.0), (10.0, 10.0), (0.0, 10.0)),
            ),
            CopperPolygon(
                net="+3V3",
                layer="Top Layer",
                exterior_mm=((15.0, 0.0), (16.0, 0.0), (16.0, 1.0), (15.0, 1.0)),
            ),
        ],
    )
    grid = BoardDiscretization(board, 0.5)
    mesh = grid.copper("+3V3")
    terms = [
        TerminalSpec("U1.1", "Top Layer", (2.0, 2.0, 1.0, 1.0)),
        TerminalSpec("U1.9", "Top Layer", (15.5, 0.5, 0.5, 0.5)),
        TerminalSpec("U1.24", "Top Layer", (5.0, 5.0, 1.0, 1.0)),
    ]
    port = _contact(mesh, "+3V3", terms)
    assert port.net == "+3V3"
    assert abs(float(port.weights.sum()) - 1.0) < 1e-9
    # Must bind to the large 10x10 island, not the tiny 1x1 sub-island
    assert len(port.entries) == 2
