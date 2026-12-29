"""Tests for deferred baseline commits, VCS snapshot caching, and canonical JSON fast paths."""

from __future__ import annotations

import base64
import copy
import hashlib
from pathlib import Path
from typing import Any

import pytest

from eprjphys.core.envelope import EnvelopeError, canonical_json
from eprjphys.core.ir import (
    BoardGeometry,
    CopperPolygon,
    NetInfo,
    PourRegion,
    StackupLayer,
)
from eprjphys.server import http_bridge as bridge
from eprjphys.server.bridge import vcs_helpers
from eprjphys.vcs.archive import (
    SNAPSHOT_SCHEMA_VERSION,
    _build_geometry,
    _strip_volatile,
    canonicalize_snapshot_bytes,
    extract_board_snapshot,
    read_board_bytes,
)
from eprjphys.vcs.store import HardwareRepo
from test_vcs_bridge import (
    KICAD_BASE_BOARD,
    KICAD_HEAD_BOARD,
    _post_json,
    _running_bridge,
)

DEMO_BOARD = Path(__file__).resolve().parents[1] / "src/eprjphys/demo/eprjphys_demo.epro2"
DEMO_EXPECTED_CANON_SHA256 = (
    "c1e380277bab10b481392367913f9d07722e221d709db8fb2e1df23cceca6206"
)


def _reference_canonicalize_snapshot_bytes(snapshot: dict[str, Any]) -> bytes:
    if "geometry" in snapshot or "board_meta" in snapshot:
        core_keys = ("schema_version", "board_meta", "stackup", "bom", "netlist", "geometry")
        payload = {k: _strip_volatile(snapshot[k]) for k in core_keys if k in snapshot}
    else:
        payload = _strip_volatile(snapshot)
    return canonical_json(payload, assume_string_keys=False).encode("utf-8")


def test_canonicalize_snapshot_bytes_matches_reference_on_demo_board() -> None:
    snap = extract_board_snapshot(DEMO_BOARD)
    fast_bytes = canonicalize_snapshot_bytes(snap)
    ref_bytes = _reference_canonicalize_snapshot_bytes(snap)
    assert fast_bytes == ref_bytes
    digest = hashlib.sha256(fast_bytes).hexdigest()
    assert digest == DEMO_EXPECTED_CANON_SHA256
    assert snap["canonical_sha256"] == DEMO_EXPECTED_CANON_SHA256

    # Nested volatile metadata must still be stripped identically.
    dirty = copy.deepcopy(snap)
    dirty["board_meta"]["timestamp"] = "2026-12-29T00:00:00Z"
    dirty["board_meta"]["elapsed_ms"] = 123.4
    assert canonicalize_snapshot_bytes(dirty) == fast_bytes


def test_build_geometry_and_canonicalize_with_polygon_holes_and_neg_zero() -> None:
    outer = [(-0.0, 0.0), (10.0, -0.0), (10.0, 10.0), (0.0, 10.0), (-0.0, 0.0)]
    hole_a = [(2.0, 2.0), (4.0, 2.0), (4.0, 4.0), (2.0, 4.0), (2.0, 2.0)]
    hole_b = [(6.0, 6.0), (8.0, 6.0), (8.0, 8.0), (6.0, 8.0), (6.0, 6.0)]
    board = BoardGeometry(
        name="synthetic_holes",
        stackup=[
            StackupLayer(name="TopLayer", index=0, kind="copper", thickness_m=35e-6),
            StackupLayer(name="BottomLayer", index=1, kind="copper", thickness_m=35e-6),
        ],
        nets={"GND": NetInfo(name="GND")},
        polygons=[
            CopperPolygon(
                layer="TopLayer", net="GND", exterior_mm=outer, holes_mm=[hole_b, hole_a]
            ),
            # Duplicate polygon with same exterior and holes in reversed order -> deduplicated.
            CopperPolygon(
                layer="TopLayer", net="GND", exterior_mm=outer, holes_mm=[hole_a, hole_b]
            ),
            # Solid polygon with no holes.
            CopperPolygon(layer="BottomLayer", net="GND", exterior_mm=outer, holes_mm=[]),
        ],
        pours=[
            # Duplicate of the solid BottomLayer polygon -> deduplicated.
            PourRegion(pour_id="p1", layer="BottomLayer", net="GND", exterior_mm=outer),
            # Distinct pour on TopLayer (no holes) -> kept.
            PourRegion(pour_id="p2", layer="TopLayer", net="GND", exterior_mm=outer),
        ],
    )
    geom = _build_geometry(board)
    pours = geom["pours"]
    # 1 TopLayer polygon (2 holes) + 2 cutout rings + 1 BottomLayer solid + 1 TopLayer pour = 5
    assert len(pours) == 5
    with_holes = [p for p in pours if "holes" in p]
    assert len(with_holes) == 1
    assert len(with_holes[0]["holes"]) == 2
    cutouts = [p for p in pours if p["net"] == "GND#cutout"]
    assert len(cutouts) == 2

    snap = {
        "schema_version": SNAPSHOT_SCHEMA_VERSION,
        "source_path": "synthetic.kicad_pcb",
        "source_sha256": "0" * 64,
        "board_meta": {"name": "synthetic_holes", "offset_mm": -0.0},
        "stackup": [],
        "bom": [],
        "netlist": [],
        "geometry": geom,
    }
    fast_bytes = canonicalize_snapshot_bytes(snap)
    ref_bytes = _reference_canonicalize_snapshot_bytes(snap)
    assert fast_bytes == ref_bytes
    assert b"-0.0" not in fast_bytes
    assert hashlib.sha256(fast_bytes).hexdigest() == hashlib.sha256(ref_bytes).hexdigest()


def test_canonical_json_rejects_invalid_inputs_and_normalizes_neg_zero() -> None:
    assert canonical_json({"v": [-0.0, "-0.0"]}) == '{"v":[0.0,"-0.0"]}'
    assert canonical_json({"v": [-0.0, "-0.0"]}, assume_string_keys=True) == '{"v":[0.0,"-0.0"]}'

    # External untrusted calls must reject non-string keys (top-level and nested).
    for bad_keys in ({1: "a"}, {"nested": [{2: "b"}]}, {None: "c"}):
        with pytest.raises(EnvelopeError):
            canonical_json(bad_keys)

    # Both default and fast-path calls must reject non-finite floats and non-JSON types.
    for assume in (False, True):
        for bad_val in (
            {"x": float("nan")},
            {"x": float("inf")},
            {"x": float("-inf")},
            {"bad_set": {1, 2}},
        ):
            with pytest.raises(EnvelopeError):
                canonical_json(bad_val, assume_string_keys=assume)

        cyclic_list: list[Any] = []
        cyclic_list.append(cyclic_list)
        with pytest.raises(EnvelopeError):
            canonical_json(cyclic_list, assume_string_keys=assume)

        cyclic_dict: dict[str, Any] = {}
        cyclic_dict["self"] = cyclic_dict
        with pytest.raises(EnvelopeError):
            canonical_json(cyclic_dict, assume_string_keys=assume)


@pytest.mark.integration
def test_inspect_defers_baseline_and_materializes_on_commit_diff_and_replacement(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("EPRJPHYS_WORKSPACES_DIR", str(tmp_path / "managed"))
    monkeypatch.setenv("EPRJPHYS_LOCAL_VAULT_KEY_PATH", str(tmp_path / "key"))

    def b64(text: str) -> str:
        return base64.b64encode(text.encode("utf-8")).decode("ascii")

    with _running_bridge(tmp_path) as url:
        # 1) Small board inspect defers baseline commit (marker present, 0 commits).
        st, _, res1 = _post_json(
            url,
            "/api/v1/inspect",
            {
                "filename": "small.kicad_pcb",
                "content_base64": b64(KICAD_BASE_BOARD),
                "project_uuid": "proj-defer-1",
                "document_uuid": "doc-defer-1",
            },
        )
        assert st == 200, res1
        ws1 = res1["workspace"]
        repo1 = HardwareRepo(ws1["repo_root"])
        assert repo1.log() == []
        assert (repo1.vcs_dir / bridge._DEFERRED_BASELINE_MARKER).is_file()

        # Subsequent VCS diff materializes baseline without losing history.
        st, _, diff_res = _post_json(
            url,
            "/api/v1/vcs/diff",
            {
                "board_token": res1["board_token"],
                "base_ref": "HEAD",
            },
        )
        assert st == 200, diff_res
        commits1 = repo1.log()
        assert len(commits1) == 1
        assert not (repo1.vcs_dir / bridge._DEFERRED_BASELINE_MARKER).exists()
        assert repo1.get_blob(commits1[0]["raw_blob"]) == KICAD_BASE_BOARD.encode("utf-8")

        # 2) Replacement upload before any VCS call preserves the first export as baseline.
        st, _, res2 = _post_json(
            url,
            "/api/v1/inspect",
            {
                "filename": "replace.kicad_pcb",
                "content_base64": b64(KICAD_BASE_BOARD),
                "project_uuid": "proj-defer-2",
                "document_uuid": "doc-defer-2",
            },
        )
        assert st == 200, res2
        ws2 = res2["workspace"]
        repo2 = HardwareRepo(ws2["repo_root"])
        assert repo2.log() == []

        st, _, res2_next = _post_json(
            url,
            "/api/v1/inspect",
            {
                "filename": "replace.kicad_pcb",
                "content_base64": b64(KICAD_HEAD_BOARD),
                "project_uuid": "proj-defer-2",
                "document_uuid": "doc-defer-2",
            },
        )
        assert st == 200, res2_next
        commits2 = repo2.log()
        assert len(commits2) == 1
        assert repo2.get_blob(commits2[0]["raw_blob"]) == KICAD_BASE_BOARD.encode("utf-8")
        assert read_board_bytes(Path(ws2["board_path"])) == KICAD_HEAD_BOARD.encode("utf-8")

        # Subsequent commit records the replacement on top of the materialized baseline.
        st, _, commit_res = _post_json(
            url,
            "/api/v1/vcs/commit",
            {
                "repo_root": ws2["repo_root"],
                "board_path": ws2["board_path"],
                "message": "updated board",
            },
        )
        assert st == 200, commit_res
        assert len(repo2.log()) == 2


@pytest.mark.integration
def test_vcs_diff_caches_snapshots_and_parses_each_archive_at_most_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("EPRJPHYS_WORKSPACES_DIR", str(tmp_path / "managed"))
    monkeypatch.setenv("EPRJPHYS_LOCAL_VAULT_KEY_PATH", str(tmp_path / "key"))
    vcs_helpers._clear_vcs_diff_caches()

    base_file = tmp_path / "base.kicad_pcb"
    head_file = tmp_path / "head.kicad_pcb"
    base_bytes = KICAD_BASE_BOARD.encode("utf-8")
    head_bytes = KICAD_HEAD_BOARD.encode("utf-8")
    base_file.write_bytes(base_bytes)
    head_file.write_bytes(head_bytes)

    parse_counts: dict[str, int] = {}
    orig_vcs_load = vcs_helpers.load_board
    import eprjphys.orchestration.rail_scan as rail_scan_mod

    orig_rail_load = rail_scan_mod.load_board_cached

    def counting_vcs_load(path: str | Path, *args: Any, **kwargs: Any) -> Any:
        sha = hashlib.sha256(Path(path).read_bytes()).hexdigest()
        parse_counts[sha] = parse_counts.get(sha, 0) + 1
        return orig_vcs_load(path, *args, **kwargs)

    def counting_rail_load(path: str | Path, *args: Any, **kwargs: Any) -> Any:
        sha = hashlib.sha256(Path(path).read_bytes()).hexdigest()
        parse_counts[sha] = parse_counts.get(sha, 0) + 1
        return orig_rail_load(path, *args, **kwargs)

    monkeypatch.setattr(vcs_helpers, "load_board", counting_vcs_load)
    monkeypatch.setattr(rail_scan_mod, "load_board_cached", counting_rail_load)

    base_sha = hashlib.sha256(base_bytes).hexdigest()
    head_sha = hashlib.sha256(head_bytes).hexdigest()

    with _running_bridge(tmp_path) as url:
        # Inspect base_file first so its BoardGeometry is already in server.board_cache.
        st, _, inspected = _post_json(
            url,
            "/api/v1/inspect",
            {
                "filename": "base.kicad_pcb",
                "content_base64": base64.b64encode(base_bytes).decode("ascii"),
            },
        )
        assert st == 200, inspected
        assert parse_counts.get(base_sha, 0) == 0

        # Run /api/v1/vcs/diff with include_physics=True twice.
        for _ in range(2):
            st, _, diff_resp = _post_json(
                url,
                "/api/v1/vcs/diff",
                {
                    "base_path": str(base_file),
                    "head_path": str(head_file),
                    "include_physics": True,
                    "dx_mm": 2.0,
                },
            )
            assert st == 200, diff_resp
            assert diff_resp["ok"] is True
            assert diff_resp["base_meta"]["source_sha256"] == base_sha
            assert diff_resp["head_meta"]["source_sha256"] == head_sha

        # base_file was reused from board_cache (0 parses in diff/physics),
        # and head_file was parsed at most once across both diff+physics calls.
        assert parse_counts.get(base_sha, 0) == 0
        assert parse_counts.get(head_sha, 0) == 1

        # Modify head_file bytes on disk -> cache must invalidate and re-parse once.
        head_bytes_v2 = KICAD_HEAD_BOARD.replace("(size 0.8 0.9)", "(size 0.9 0.9)").encode("utf-8")
        assert head_bytes_v2 != head_bytes
        head_sha_v2 = hashlib.sha256(head_bytes_v2).hexdigest()
        head_file.write_bytes(head_bytes_v2)

        st, _, diff_v2 = _post_json(
            url,
            "/api/v1/vcs/diff",
            {
                "base_path": str(base_file),
                "head_path": str(head_file),
                "include_physics": True,
                "dx_mm": 2.0,
            },
        )
        assert st == 200, diff_v2
        assert diff_v2["head_meta"]["source_sha256"] == head_sha_v2
        assert parse_counts.get(head_sha_v2, 0) == 1
        assert parse_counts.get(base_sha, 0) == 0
