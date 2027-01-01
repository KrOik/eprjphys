"""Unit and integration tests for `eprjphys.vcs.archive` and `eprjphys.vcs.store`."""

from __future__ import annotations

import hashlib
import json
import zipfile
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest

from eprjphys.vcs.archive import (
    SNAPSHOT_SCHEMA_VERSION,
    canonicalize_snapshot_bytes,
    compute_file_sha256,
    extract_board_snapshot,
)
from eprjphys.vcs.store import (
    HardwareRepo,
    IntegrityError,
    LockConflictError,
    RefNotFoundError,
    RepoNotInitializedError,
    StaleBaseError,
    TagGateError,
    VcsError,
)

pytestmark = pytest.mark.unit

FIXTURES_DIR = Path(__file__).parent / "fixtures" / "public"
MINI_2LAYER_EPRO2 = FIXTURES_DIR / "mini_2layer.epro2"
MINI_4LAYER_EPRJ3 = FIXTURES_DIR / "mini_4layer.eprj3"
MINI_4LAYER_EPCB2 = MINI_4LAYER_EPRJ3 / "PCB" / "board.epcb2"

SYNTHETIC_KICAD_PCB = """
(kicad_pcb (version 20240108) (generator "pcbnew")
  (general (thickness 1.6))
  (layers
    (0 "F.Cu" signal)
    (31 "B.Cu" signal)
    (44 "Edge.Cuts" user)
  )
  (setup
    (stackup
      (layer "F.Cu" (type "copper") (thickness 0.035))
      (layer "dielectric 1" (type "core") (thickness 1.53) (material "FR4") (epsilon_r 4.5))
      (layer "B.Cu" (type "copper") (thickness 0.035))
    )
  )
  (net 0 "")
  (net 1 "VDD_3V3")
  (net 2 "GND")
  (gr_rect (start 0 0) (end 20 10) (layer "Edge.Cuts"))
  (segment (start 2 5) (end 12 5) (width 0.5) (layer "F.Cu") (net 1))
  (via (at 12 5) (size 0.8) (drill 0.4) (layers "F.Cu" "B.Cu") (net 1))
  (footprint "Resistor_SMD:R_0603_1608Metric" (layer "F.Cu") (at 6 5 90)
    (property "Reference" "R1")
    (property "Value" "10k")
    (pad "1" smd rect (at -0.8 0) (size 0.8 0.9) (layers "F.Cu") (net 1 "VDD_3V3"))
    (pad "2" smd rect (at 0.8 0) (size 0.8 0.9) (layers "F.Cu") (net 2 "GND"))
  )
)
""".strip()


def _write_epro2(
    path: Path,
    epru_lines: list[str],
    *,
    zip_dt: tuple[int, int, int, int, int, int],
) -> Path:
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        info = zipfile.ZipInfo("board.epru", date_time=zip_dt)
        info.compress_type = zipfile.ZIP_DEFLATED
        zf.writestr(info, ("\n".join(epru_lines) + "\n").encode("utf-8"))
    return path


def _rec(header: dict[str, object], payload: dict[str, object] | None) -> str:
    h = json.dumps(header, separators=(",", ":"))
    if payload is None:
        return f"{h}|||"
    p = json.dumps(payload, separators=(",", ":"))
    return f"{h}||{p}|"


def _sample_jlc_epru_lines(
    *,
    trace_width_mil: int = 20,
    ticket_offset: int = 0,
    reverse_trace: bool = False,
) -> list[str]:
    sx, sy, ex, ey = (900, 100, 100, 100) if reverse_trace else (100, 100, 900, 100)
    t = ticket_offset
    pad_rect = {"padType": "RECT", "width": 20, "height": 20}
    return [
        _rec({"type": "DOCHEAD", "ticket": 1 + t}, {"docType": "SCH", "uuid": "sch1"}),
        _rec({"type": "WIRE", "ticket": 2 + t, "id": "w1"}, {"net": "VDD"}),
        _rec({"type": "DOCHEAD", "ticket": 3 + t}, {"docType": "SYMBOL", "uuid": "sym1"}),
        _rec({"type": "DOCHEAD", "ticket": 4 + t}, {"docType": "FOOTPRINT", "uuid": "fp_r"}),
        _rec(
            {"type": "PAD", "ticket": 5 + t, "id": "p1"},
            {
                "layerId": 1,
                "num": "1",
                "centerX": -20,
                "centerY": 0,
                "defaultPad": pad_rect,
                "hole": None,
                "plated": True,
            },
        ),
        _rec(
            {"type": "PAD", "ticket": 6 + t, "id": "p2"},
            {
                "layerId": 1,
                "num": "2",
                "centerX": 20,
                "centerY": 0,
                "defaultPad": pad_rect,
                "hole": None,
                "plated": True,
            },
        ),
        _rec(
            {"type": "DOCHEAD", "ticket": 10 + t},
            {"docType": "PCB", "uuid": "pcb_1", "editVersion": "4.1.126"},
        ),
        _rec({"type": "META", "ticket": 11 + t, "id": "META"}, {"title": "demo_vcs_board"}),
        _rec(
            {"type": "LAYER", "ticket": 12 + t, "id": '["LAYER",1]'},
            {"layerId": 1, "layerType": "TOP", "layerName": "TopLayer", "use": True},
        ),
        _rec(
            {"type": "LAYER", "ticket": 13 + t, "id": '["LAYER",2]'},
            {"layerId": 2, "layerType": "BOTTOM", "layerName": "BottomLayer", "use": True},
        ),
        _rec(
            {"type": "LAYER_PHYS", "ticket": 14 + t, "id": '["LAYER_PHYS",1]'},
            {"thickness": 1.378, "material": "", "zIndex": 1000},
        ),
        _rec(
            {"type": "LAYER_PHYS", "ticket": 15 + t, "id": '["LAYER_PHYS",361]'},
            {"thickness": 62.992, "material": "FR4", "permittivity": 4.5, "zIndex": 1001},
        ),
        _rec(
            {"type": "LAYER_PHYS", "ticket": 16 + t, "id": '["LAYER_PHYS",2]'},
            {"thickness": 1.378, "material": "", "zIndex": 1002},
        ),
        _rec(
            {"type": "POLY", "ticket": 20 + t, "id": "out1"},
            {
                "layerId": 11,
                "width": 10,
                "polyType": "BOARD_OUTLINE",
                "path": ["R", 0, 1000, 1000, 1000, 0, 0],
            },
        ),
        _rec(
            {"type": "LINE", "ticket": 21 + t, "id": "l1"},
            {
                "netName": "VDD_3V3",
                "layerId": 1,
                "startX": sx,
                "startY": sy,
                "endX": ex,
                "endY": ey,
                "width": trace_width_mil,
            },
        ),
        _rec(
            {"type": "VIA", "ticket": 22 + t, "id": "v1"},
            {
                "netName": "GND",
                "centerX": 500,
                "centerY": 500,
                "holeDiameter": 8,
                "viaDiameter": 14,
            },
        ),
        _rec(
            {"type": "COMPONENT", "ticket": 25 + t, "id": "c_u1"},
            {
                "layerId": 1,
                "x": 300,
                "y": 400,
                "angle": 360,
                "attrs": {"JLCPCB Part Class": "Basic Part"},
            },
        ),
        _rec(
            {"type": "ATTR", "ticket": 26 + t, "id": "a1"},
            {"parentId": "c_u1", "key": "Designator", "value": "R1"},
        ),
        _rec(
            {"type": "ATTR", "ticket": 27 + t, "id": "a2"},
            {"parentId": "c_u1", "key": "Footprint", "value": "fp_r"},
        ),
        _rec(
            {"type": "ATTR", "ticket": 28 + t, "id": "a3"},
            {"parentId": "c_u1", "key": "Value", "value": "10k"},
        ),
        _rec(
            {"type": "ATTR", "ticket": 29 + t, "id": "a4"},
            {"parentId": "c_u1", "key": "Supplier Part", "value": "C25804"},
        ),
        _rec(
            {"type": "ATTR", "ticket": 30 + t, "id": "a5"},
            {"parentId": "c_u1", "key": "Manufacturer", "value": "YAGEO"},
        ),
        _rec(
            {"type": "ATTR", "ticket": 31 + t, "id": "a6"},
            {"parentId": "c_u1", "key": "Manufacturer Part", "value": "RC0603FR-0710KL"},
        ),
        _rec(
            {"type": "ATTR", "ticket": 32 + t, "id": "a7"},
            {"parentId": "c_u1", "key": "Add into BOM", "value": "Yes"},
        ),
        _rec(
            {"type": "COMPONENT", "ticket": 33 + t, "id": "c_dnp"},
            {"layerId": 1, "x": 600, "y": 400, "angle": 90},
        ),
        _rec(
            {"type": "ATTR", "ticket": 34 + t, "id": "a8"},
            {"parentId": "c_dnp", "key": "Designator", "value": "R2"},
        ),
        _rec(
            {"type": "ATTR", "ticket": 35 + t, "id": "a9"},
            {"parentId": "c_dnp", "key": "Footprint", "value": "fp_r"},
        ),
        _rec(
            {"type": "ATTR", "ticket": 36 + t, "id": "a10"},
            {"parentId": "c_dnp", "key": "LCSC", "value": "C99999"},
        ),
        _rec(
            {"type": "ATTR", "ticket": 37 + t, "id": "a11"},
            {"parentId": "c_dnp", "key": "MPN", "value": "DNP-RES"},
        ),
        _rec(
            {"type": "ATTR", "ticket": 38 + t, "id": "a12"},
            {"parentId": "c_dnp", "key": "Add into BOM", "value": "No"},
        ),
        _rec(
            {"type": "ATTR", "ticket": 39 + t, "id": "a_del"},
            {"parentId": "c_u1", "key": "DNP", "value": "Yes"},
        ),
        _rec({"type": "ATTR", "ticket": 40 + t, "id": "a_del"}, None),
        _rec(
            {"type": "PAD_NET", "ticket": 41 + t, "id": '["PAD_NET","c_u1","1","p1"]'},
            {"padNet": "VDD_3V3"},
        ),
        _rec(
            {"type": "PAD_NET", "ticket": 42 + t, "id": '["PAD_NET","c_u1","2","p2"]'},
            {"padNet": "GND"},
        ),
    ]


# ---------------------------------------------------------------------------
# 1. archive.py tests
# ---------------------------------------------------------------------------


def test_extract_snapshot_public_jlc_fixtures_and_read_only() -> None:
    before_epro2 = compute_file_sha256(MINI_2LAYER_EPRO2)
    snap2 = extract_board_snapshot(MINI_2LAYER_EPRO2)
    assert compute_file_sha256(MINI_2LAYER_EPRO2) == before_epro2

    assert snap2["schema_version"] == SNAPSHOT_SCHEMA_VERSION
    assert snap2["source_path"] == "mini_2layer.epro2"
    assert "/" not in snap2["source_path"] and "\\" not in snap2["source_path"]
    assert snap2["source_format"] == "jlc-epro2"
    assert snap2["source_sha256"] == before_epro2
    canon_digest = hashlib.sha256(canonicalize_snapshot_bytes(snap2)).hexdigest()
    assert canon_digest == snap2["canonical_sha256"]

    meta2 = snap2["board_meta"]
    assert meta2["name"] == "mini_2layer_demo"
    assert meta2["layer_count"] == 2
    assert meta2["component_count"] == 2
    assert meta2["track_count"] >= 1
    assert meta2["via_count"] == 1
    assert meta2["section_inventory"]["SYMBOL"] >= 1
    assert meta2["section_inventory"]["FOOTPRINT"] >= 1
    assert meta2["section_inventory"]["PCB"] >= 1

    # .eprj3 directory & raw .epcb2 file
    snap4_dir = extract_board_snapshot(MINI_4LAYER_EPRJ3)
    assert snap4_dir["source_format"] == "jlc-eprj3"
    assert snap4_dir["board_meta"]["layer_count"] == 4
    assert snap4_dir["board_meta"]["component_count"] == 4
    # The source outline, resolved fill and cutout are separate geometry
    # records, in addition to the solid power fill.
    pours = snap4_dir["geometry"]["pours"]
    assert snap4_dir["board_meta"]["pour_count"] == len(pours) == 4
    assert sorted(p["net"] for p in pours) == ["PGND", "PGND", "PGND#cutout", "VDD_CPU_L"]
    resolved = next(p for p in pours if p["net"] == "PGND" and p.get("holes"))
    cutout = next(p for p in pours if p["net"] == "PGND#cutout")
    assert resolved["holes"] == [cutout["points"]]
    assert len(snap4_dir["geometry"]["keepouts"]) == 1

    snap4_epcb = extract_board_snapshot(MINI_4LAYER_EPCB2)
    assert snap4_epcb["source_format"] == "jlc-epcb2"
    assert snap4_epcb["board_meta"]["layer_count"] == 4


def test_extract_snapshot_extended_bom_sections_and_canonical_invariance(tmp_path: Path) -> None:
    a_path = _write_epro2(
        tmp_path / "board_a.epro2",
        _sample_jlc_epru_lines(trace_width_mil=20, ticket_offset=0, reverse_trace=False),
        zip_dt=(2025, 1, 2, 3, 4, 6),
    )
    b_path = _write_epro2(
        tmp_path / "board_renamed_copy.epro2",
        _sample_jlc_epru_lines(trace_width_mil=20, ticket_offset=500, reverse_trace=True),
        zip_dt=(2026, 6, 7, 8, 9, 10),
    )
    c_path = _write_epro2(
        tmp_path / "board_modified.epro2",
        _sample_jlc_epru_lines(trace_width_mil=40, ticket_offset=0, reverse_trace=False),
        zip_dt=(2025, 1, 2, 3, 4, 6),
    )

    snap_a = extract_board_snapshot(a_path)
    snap_b = extract_board_snapshot(b_path)
    snap_c = extract_board_snapshot(c_path)

    # Raw bytes differ (zip timestamps, tickets, trace direction), canonical payload is identical.
    assert snap_a["source_sha256"] != snap_b["source_sha256"]
    assert snap_a["canonical_sha256"] == snap_b["canonical_sha256"]
    assert canonicalize_snapshot_bytes(snap_a) == canonicalize_snapshot_bytes(snap_b)
    # Real engineering change (trace width 20 -> 40 mil) changes canonical hash.
    assert snap_a["canonical_sha256"] != snap_c["canonical_sha256"]

    # Extended BOM fields & tombstoned DNP attribute handling.
    bom_by_ref = {item["refdes"]: item for item in snap_a["bom"]}
    assert list(bom_by_ref) == ["R1", "R2"]
    assert bom_by_ref["R1"]["lcsc_part"] == "C25804"
    assert bom_by_ref["R1"]["manufacturer"] == "YAGEO"
    assert bom_by_ref["R1"]["mpn"] == "RC0603FR-0710KL"
    assert bom_by_ref["R1"]["part_class"] == "Basic Part"
    assert bom_by_ref["R1"]["dnp"] is False  # Tombstoned DNP ATTR must not leak
    assert bom_by_ref["R1"]["rotation_deg"] == 0.0  # 360 normalized to 0.0

    assert bom_by_ref["R2"]["lcsc_part"] == "C99999"
    assert bom_by_ref["R2"]["mpn"] == "DNP-RES"
    assert bom_by_ref["R2"]["dnp"] is True

    # Section inventory covers all four JLC document types.
    inv = snap_a["board_meta"]["section_inventory"]
    assert inv["SCH"] >= 2
    assert inv["SYMBOL"] >= 1
    assert inv["FOOTPRINT"] >= 3
    assert inv["PCB"] >= 10

    # Netlist contains deterministic sorted pin references.
    assert snap_a["netlist"]["VDD_3V3"] == ["R1.1"]
    assert snap_a["netlist"]["GND"] == ["R1.2"]


def test_extract_snapshot_kicad_and_zip_slip_guard(tmp_path: Path) -> None:
    kicad_file = tmp_path / "sample.kicad_pcb"
    kicad_file.write_text(SYNTHETIC_KICAD_PCB, encoding="utf-8")

    snap = extract_board_snapshot(kicad_file)
    assert snap["schema_version"] == SNAPSHOT_SCHEMA_VERSION
    assert snap["source_format"] == "kicad-pcb"
    assert snap["source_path"] == "sample.kicad_pcb"
    assert snap["board_meta"]["layer_count"] == 2
    assert snap["board_meta"]["component_count"] == 1
    assert snap["bom"][0]["refdes"] == "R1"
    assert snap["bom"][0]["value"] == "10k"
    assert snap["netlist"]["VDD_3V3"] == ["R1.1"]
    assert snap["netlist"]["GND"] == ["R1.2"]
    assert snap["geometry"]["vias"][0]["layers"] == ["F.Cu", "B.Cu"]

    # Malicious zip-slip member rejected by reused JLC archive guard.
    bad_zip = tmp_path / "evil.epro2"
    with zipfile.ZipFile(bad_zip, "w") as zf:
        zf.writestr("../escape.epru", '{"type":"DOCHEAD"}||{"docType":"PCB"}|\n')
    with pytest.raises(ValueError, match="Zip-slip"):
        extract_board_snapshot(bad_zip)


# ---------------------------------------------------------------------------
# 2. store.py tests: CAS, commits, branches, checkout
# ---------------------------------------------------------------------------


def test_repo_init_commit_dedup_cas_status_and_byte_exact_checkout(tmp_path: Path) -> None:
    repo_root = tmp_path / "hw_repo"
    repo_root.mkdir()
    repo = HardwareRepo(repo_root)

    with pytest.raises(RepoNotInitializedError):
        repo.list_branches()

    init_res = repo.init(default_branch="main")
    assert init_res["initialized"] is True
    assert init_res["created"] is True
    assert init_res["branch"] == "main"
    # Idempotent init
    assert repo.init()["created"] is False

    board_v1 = _write_epro2(
        repo_root / "board.epro2",
        _sample_jlc_epru_lines(trace_width_mil=20),
        zip_dt=(2025, 1, 1, 0, 0, 0),
    )

    st0 = repo.status(board_v1)
    assert st0["state"] == "untracked"
    assert st0["head_commit_id"] is None

    c1 = repo.commit(board_v1, "Initial 2-layer board", author="alice", metadata={"rev": "A"})
    assert c1["parent_ids"] == []
    assert c1["branch"] == "main"
    assert c1["board_relpath"] == "board.epro2"
    assert c1["metadata"] == {"rev": "A"}
    assert repo.status(board_v1)["state"] == "clean"

    # Committing exact same bytes again deduplicates CAS blobs.
    blobs_before = list((repo.objects_dir).rglob("*"))
    blobs_before = [p for p in blobs_before if p.is_file()]
    assert len(blobs_before) == 2  # 1 raw_blob + 1 snapshot_blob

    c2 = repo.commit(board_v1, "Duplicate snapshot check", author="alice")
    blobs_after = [p for p in repo.objects_dir.rglob("*") if p.is_file()]
    assert len(blobs_after) == 2
    assert c2["raw_blob"] == c1["raw_blob"]
    assert c2["snapshot_blob"] == c1["snapshot_blob"]
    assert c2["parent_ids"] == [c1["commit_id"]]

    # Metadata-only archive change (different zip timestamp, same canonical payload).
    _write_epro2(
        board_v1,
        _sample_jlc_epru_lines(trace_width_mil=20, ticket_offset=100),
        zip_dt=(2026, 2, 3, 4, 5, 6),
    )
    st_meta = repo.status(board_v1)
    assert st_meta["state"] == "metadata_only_change"
    assert st_meta["raw_changed"] is True
    assert st_meta["canonical_changed"] is False

    # Engineering modification (widen trace 20 -> 40 mil).
    _write_epro2(
        board_v1,
        _sample_jlc_epru_lines(trace_width_mil=40),
        zip_dt=(2026, 2, 3, 4, 5, 6),
    )
    assert repo.status(board_v1)["state"] == "modified"
    c3 = repo.commit(board_v1, "Widen VDD trace to 40 mil", author="alice")

    # Log & ref resolution (HEAD, HEAD~1, prefix).
    history = repo.log()
    assert [c["commit_id"] for c in history] == [c3["commit_id"], c2["commit_id"], c1["commit_id"]]
    assert repo.resolve_ref("HEAD~1") == c2["commit_id"]
    assert repo.resolve_ref("HEAD~2") == c1["commit_id"]
    assert repo.resolve_ref(c1["commit_id"][:8]) == c1["commit_id"]

    # Byte-exact checkout of c1 and c3 with SHA-256 verification.
    restored_c1 = tmp_path / "restored" / "v1.epro2"
    chk = repo.checkout(c1["commit_id"], restored_c1)
    assert chk["verified"] is True
    assert compute_file_sha256(restored_c1) == c1["source_sha256"]
    assert repo.load_snapshot(c1["commit_id"])["canonical_sha256"] == c1["canonical_sha256"]

    # Corrupting a CAS blob is caught by IntegrityError on checkout.
    raw_obj = repo.objects_dir / c1["raw_blob"][:2] / c1["raw_blob"][2:]
    raw_obj.write_bytes(raw_obj.read_bytes() + b"corrupt")
    with pytest.raises(IntegrityError):
        repo.checkout(c1["commit_id"], tmp_path / "corrupt_out.epro2")


def test_repo_directory_eprj3_checkout_and_branches(tmp_path: Path) -> None:
    repo = HardwareRepo(tmp_path / "eprj3_repo")
    repo.init()

    c_main = repo.commit(MINI_4LAYER_EPRJ3, "Import 4-layer eprj3 directory", author="lead")
    assert c_main["summary"]["raw_kind"] == "directory_zip"

    # Byte-exact directory restore roundtrip.
    out_dir = tmp_path / "restored_4layer.eprj3"
    res = repo.checkout("HEAD", out_dir)
    assert res["verified"] is True
    assert compute_file_sha256(out_dir) == compute_file_sha256(MINI_4LAYER_EPRJ3)
    assert (out_dir / "PCB" / "board.epcb2").is_file()
    assert (out_dir / "FOOTPRINT" / "fp_ic.efoo2").is_file()

    # Branch creation, switching, and isolated branch commits.
    repo.create_branch("exp/2oz-copper")
    repo.switch_branch("exp/2oz-copper")
    c_exp = repo.commit(MINI_2LAYER_EPRO2, "Try 2-layer variant", author="lead")
    assert c_exp["branch"] == "exp/2oz-copper"
    assert c_exp["parent_ids"] == [c_main["commit_id"]]

    branches = {b["name"]: b for b in repo.list_branches()}
    assert branches["main"]["commit_id"] == c_main["commit_id"]
    assert branches["main"]["is_current"] is False
    assert branches["exp/2oz-copper"]["commit_id"] == c_exp["commit_id"]
    assert branches["exp/2oz-copper"]["is_current"] is True

    repo.switch_branch("main")
    assert repo.resolve_ref("HEAD") == c_main["commit_id"]
    with pytest.raises(RefNotFoundError):
        repo.switch_branch("does-not-exist")


# ---------------------------------------------------------------------------
# 3. SVN-style Lock Leases & Stale Base Conflict Detection
# ---------------------------------------------------------------------------


def test_svn_lock_conflict_expiry_force_and_stale_base(tmp_path: Path) -> None:
    repo_root = tmp_path / "lock_repo"
    repo_root.mkdir()
    repo = HardwareRepo(repo_root)
    repo.init()

    board_file = _write_epro2(
        repo_root / "main_board.epro2",
        _sample_jlc_epru_lines(trace_width_mil=20),
        zip_dt=(2025, 1, 1, 0, 0, 0),
    )
    c1 = repo.commit(board_file, "Base revision", author="alice")

    # require_lock=True fails when no lock is held.
    with pytest.raises(LockConflictError):
        repo.commit(board_file, "Unlocked commit", author="alice", require_lock=True)

    # Alice acquires lock pinned to c1's source_sha256.
    lock_a = repo.acquire_lock(
        board_file,
        "alice",
        base_sha256=c1["source_sha256"],
        reason="Routing DDR bus",
        ttl_seconds=1800,
    )
    assert lock_a["target"] == "main_board.epro2"
    assert len(repo.list_locks()) == 1

    # Bob cannot acquire lock, verify write, release lock, or commit while Alice holds lock.
    with pytest.raises(LockConflictError) as exc_info:
        repo.acquire_lock("main_board.epro2", "bob")
    assert exc_info.value.lock is not None
    assert exc_info.value.lock["owner"] == "alice"

    with pytest.raises(LockConflictError):
        repo.verify_lock_for_write("main_board.epro2", "bob")
    with pytest.raises(LockConflictError):
        repo.commit(board_file, "Bob sneaks in", author="bob")
    with pytest.raises(LockConflictError):
        repo.release_lock("main_board.epro2", owner="bob")

    # Stale base detection when caller supplies drifted base_sha256.
    with pytest.raises(StaleBaseError):
        repo.verify_lock_for_write(
            "main_board.epro2",
            "alice",
            base_sha256="0" * 64,
            lock_token=lock_a["lock_id"],
        )

    # Alice edits board and commits cleanly under her valid lock_token.
    _write_epro2(
        board_file,
        _sample_jlc_epru_lines(trace_width_mil=30),
        zip_dt=(2025, 1, 2, 0, 0, 0),
    )
    c2 = repo.commit(
        board_file,
        "Widened trace under lock",
        author="alice",
        owner="alice",
        lock_token=lock_a["lock_id"],
        require_lock=True,
    )
    assert c2["parent_ids"] == [c1["commit_id"]]

    # After Alice's own commit, her active lock automatically advances its base_sha256 to c2
    # so she can continue committing under the same lock without releasing/re-acquiring (BUG-07).
    verified_lock = repo.verify_lock_for_write(
        "main_board.epro2", "alice", lock_token=lock_a["lock_id"]
    )
    assert verified_lock is not None
    assert verified_lock["base_sha256"] == c2["source_sha256"]

    # Supplying an outdated base_sha256 (c1) against updated lock (c2) raises StaleBaseError.
    with pytest.raises(StaleBaseError) as stale_exc:
        repo.verify_lock_for_write(
            "main_board.epro2",
            "alice",
            base_sha256=c1["source_sha256"],
            lock_token=lock_a["lock_id"],
        )
    assert stale_exc.value.expected_sha256 == c2["source_sha256"]
    assert stale_exc.value.actual_sha256 == c1["source_sha256"]

    # Force-steal by Bob succeeds and records stolen_from.
    lock_b = repo.acquire_lock(
        "main_board.epro2",
        "bob",
        base_sha256=c2["source_sha256"],
        force=True,
    )
    assert lock_b["stolen_from"] == "alice"

    # Simulate expiry of Bob's lock: hidden by default, shown with include_expired.
    locks_payload = json.loads(repo.locks_file.read_text(encoding="utf-8"))
    past = (datetime.now(UTC) - timedelta(minutes=5)).isoformat().replace("+00:00", "Z")
    locks_payload["locks"][0]["expires_at_utc"] = past
    repo.locks_file.write_text(json.dumps(locks_payload), encoding="utf-8")

    assert repo.list_locks(include_expired=False) == []
    expired_list = repo.list_locks(include_expired=True)
    assert len(expired_list) == 1 and expired_list[0]["expired"] is True

    lock_c = repo.acquire_lock("main_board.epro2", "carol", base_sha256=c2["source_sha256"])
    assert lock_c["owner"] == "carol"
    released = repo.release_lock("main_board.epro2", owner="carol")
    assert released is not None and released["lock_id"] == lock_c["lock_id"]
    assert repo.list_locks() == []


# ---------------------------------------------------------------------------
# 4. Protected Release Tag Gate + Waiver, Metric Ledger, Experiments
# ---------------------------------------------------------------------------


def test_protected_tag_gate_and_waiver_bypass(tmp_path: Path) -> None:
    repo = HardwareRepo(tmp_path / "tag_repo")
    repo.init()
    c1 = repo.commit(MINI_2LAYER_EPRO2, "Release candidate 1", author="releng")

    # Protected tag fails when no checks have been recorded.
    with pytest.raises(TagGateError) as exc1:
        repo.create_tag("release/v1.0.0", require_checks_passed=True)
    assert exc1.value.missing_checks == ["<any_check>"]

    # Record passing + failing checks.
    repo.record_check_status("HEAD", "integrity", "pass", {"warnings": 0})
    repo.record_check_status("HEAD", "pdn-ir", "fail", {"max_drop_mv": 62.5})

    with pytest.raises(TagGateError) as exc2:
        repo.create_tag(
            "release/v1.0.0",
            require_checks_passed=True,
            required_checks=["integrity", "pdn-ir"],
        )
    assert exc2.value.failed_checks == ["pdn-ir"]

    # Expired waiver is rejected.
    with pytest.raises(TagGateError):
        repo.create_tag(
            "release/v1.0.0",
            require_checks_passed=True,
            waiver={
                "approved_by": "principal-ee",
                "reason": "Bench test waiver",
                "expires_on": "2020-01-01",
            },
        )

    # Valid waiver bypasses gate and records audit trail.
    future_date = (datetime.now(UTC).date() + timedelta(days=30)).isoformat()
    waived_tag = repo.create_tag(
        "release/v1.0.0-waived",
        require_checks_passed=True,
        required_checks=["integrity", "pdn-ir"],
        waiver={
            "approved_by": "principal-ee",
            "reason": "Proto bring-up spin only",
            "expires_on": future_date,
        },
    )
    assert waived_tag["checks_verified"] is False
    assert waived_tag["waiver"]["approved_by"] == "principal-ee"
    assert waived_tag["waiver"]["waived_failed_checks"] == ["pdn-ir"]

    # Updating pdn-ir to pass allows clean protected release tag.
    repo.record_check_status(c1["commit_id"], "pdn-ir", "pass", {"max_drop_mv": 29.1})
    clean_tag = repo.create_tag(
        "release/v1.0.0",
        require_checks_passed=True,
        required_checks=["integrity", "pdn-ir"],
    )
    assert clean_tag["checks_verified"] is True
    assert clean_tag["waiver"] is None
    assert repo.resolve_ref("release/v1.0.0") == c1["commit_id"]

    tags = {t["name"]: t for t in repo.list_tags()}
    assert set(tags) == {"release/v1.0.0", "release/v1.0.0-waived"}


def test_qor_metric_ledger_and_whatif_experiments(tmp_path: Path) -> None:
    repo = HardwareRepo(tmp_path / "metrics_repo")
    repo.init()
    c1 = repo.commit(MINI_2LAYER_EPRO2, "Baseline layout", author="ee")

    repo.append_ledger({"stage": "physics", "max_ir_drop_mv": 48.2, "return_splits": 2})
    repo.append_ledger({"stage": "physics", "max_ir_drop_mv": 41.0, "return_splits": 1})

    repo.create_branch("exp/2oz")
    repo.switch_branch("exp/2oz")
    c2 = repo.commit(MINI_4LAYER_EPRJ3, "4-layer 2oz trial", author="ee")
    repo.append_ledger({"stage": "physics", "max_ir_drop_mv": 19.5, "return_splits": 0})

    all_entries = repo.read_ledger()
    assert len(all_entries) == 3
    assert len(repo.read_ledger(branch="main")) == 2
    assert len(repo.read_ledger(branch="exp/2oz")) == 1
    assert len(repo.read_ledger(commit_id=c1["commit_id"])) == 2
    assert len(repo.read_ledger(commit_id=c2["commit_id"])) == 1
    assert len(repo.read_ledger(limit=2)) == 2

    # Lightweight DVC-style experiment tracking & comparison.
    e1 = repo.record_experiment(
        "baseline_1oz",
        "main",
        params={"copper_oz": 1.0, "trace_width_mm": 0.5},
        metrics={"max_ir_drop_mv": 48.2, "temp_rise_c": 18.5},
        notes="Default JLC 1oz stackup",
    )
    e2 = repo.record_experiment(
        "heavy_2oz",
        "exp/2oz",
        params={"copper_oz": 2.0, "trace_width_mm": 0.8},
        metrics={"max_ir_drop_mv": 21.4, "temp_rise_c": 9.2},
        notes="2oz outer copper + wider VDD",
    )

    exps = repo.list_experiments()
    assert [e["exp_id"] for e in exps] == [e1["exp_id"], e2["exp_id"]]

    cmp = repo.compare_experiments([e1["exp_id"], "heavy_2oz"])
    assert cmp["baseline_exp_id"] == e1["exp_id"]
    assert cmp["param_keys"] == ["copper_oz", "trace_width_mm"]
    assert cmp["metric_keys"] == ["max_ir_drop_mv", "temp_rise_c"]
    assert cmp["metric_deltas"][e2["exp_id"]]["max_ir_drop_mv"] == pytest.approx(-26.8)
    assert cmp["best_by_metric"]["max_ir_drop_mv"]["min"]["exp_id"] == e2["exp_id"]
    assert cmp["best_by_metric"]["temp_rise_c"]["max"]["exp_id"] == e1["exp_id"]

    with pytest.raises(VcsError):
        repo.compare_experiments(["nonexistent_exp"])


# ---------------------------------------------------------------------------
# 5. Security, integrity, and edge-case regression tests
# ---------------------------------------------------------------------------


def test_resolve_ref_and_commit_id_reject_path_traversal(tmp_path: Path) -> None:
    repo_root = tmp_path / "sec_repo"
    repo_root.mkdir()
    repo = HardwareRepo(repo_root)
    repo.init()
    board = _write_epro2(
        repo_root / "board.epro2",
        _sample_jlc_epru_lines(trace_width_mil=20),
        zip_dt=(2025, 1, 2, 3, 4, 6),
    )
    c1 = repo.commit(board, "Initial commit", author="ee")

    # Outside JSON file must never be readable via resolve_ref / get_commit.
    secret = tmp_path / "secret.json"
    secret.write_text('{"secret": true}\n', encoding="utf-8")

    for bad_ref in (
        "../config",
        "../../secret",
        "refs/heads/../../config.json",
        "refs/tags/../../HEAD",
        str(secret),
        "refs/heads/main\x00",
        "a\\b",
    ):
        with pytest.raises(RefNotFoundError):
            repo.resolve_ref(bad_ref)
        with pytest.raises(RefNotFoundError):
            repo.get_commit(bad_ref)

    # Corrupted HEAD pointing outside refs/ must not escape .eprjphys/refs/.
    (repo.vcs_dir / "HEAD").write_text("ref: ../../secret.json\n", encoding="utf-8")
    assert repo._try_resolve_head() is None

    # Restore valid HEAD and verify normal resolution still works.
    (repo.vcs_dir / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
    assert repo.resolve_ref("HEAD") == c1["commit_id"]


def test_ref_name_validation_and_hierarchical_conflicts(tmp_path: Path) -> None:
    repo = HardwareRepo(tmp_path / "ref_repo")
    repo.init()
    board = _write_epro2(
        tmp_path / "ref_repo" / "board.epro2",
        _sample_jlc_epru_lines(trace_width_mil=20),
        zip_dt=(2025, 1, 2, 3, 4, 6),
    )
    repo.commit(board, "Initial", author="ee")

    # Reject leading dash, leading dot segment, .lock suffix, @, and Windows illegal chars.
    bad_names = (
        "-evil", "--force", ".hidden", "feat/.hidden", "feat.lock",
        "a/b.lock", "@", "a<b", 'a"b', "a|b",
    )
    for bad_name in bad_names:
        with pytest.raises(VcsError) as exc_info:
            repo.create_branch(bad_name)
        assert exc_info.value.error_code == "VCS_INVALID_REF"
        with pytest.raises(VcsError) as tag_exc:
            repo.create_tag(bad_name)
        assert tag_exc.value.error_code == "VCS_INVALID_REF"

    # Hierarchical ref conflict: `feat` vs `feat/sub` must raise clean VCS_REF_CONFLICT.
    repo.create_branch("feat")
    with pytest.raises(VcsError) as conflict1:
        repo.create_branch("feat/sub")
    assert conflict1.value.error_code == "VCS_REF_CONFLICT"

    repo.delete_branch("feat")
    repo.create_branch("feat/sub")
    with pytest.raises(VcsError) as conflict2:
        repo.create_branch("feat", force=True)
    assert conflict2.value.error_code == "VCS_REF_CONFLICT"

    # Deleting `feat/sub` prunes empty parent dir so `feat` can be created again.
    repo.delete_branch("feat/sub")
    assert not (repo.refs_heads_dir / "feat").exists()
    repo.create_branch("feat")


def test_normalize_target_prevents_lock_bypass_via_dotdot(tmp_path: Path) -> None:
    repo_root = tmp_path / "lock_repo"
    repo_root.mkdir()
    (repo_root / "sub").mkdir()
    board = _write_epro2(
        repo_root / "board.epro2",
        _sample_jlc_epru_lines(trace_width_mil=20),
        zip_dt=(2025, 1, 2, 3, 4, 6),
    )
    repo = HardwareRepo(repo_root)
    repo.init()
    repo.commit(board, "Init", author="alice")
    repo.acquire_lock("board.epro2", "alice")

    # Bob must not bypass Alice's lock using `sub/../board.epro2`.
    assert repo._normalize_target("sub/../board.epro2") == "board.epro2"
    with pytest.raises(LockConflictError):
        repo.verify_lock_for_write("sub/../board.epro2", "bob")


def test_checkout_directory_zip_in_place_removes_stale_files(tmp_path: Path) -> None:
    import shutil

    repo_root = tmp_path / "dir_repo"
    repo_root.mkdir()
    board_dir = repo_root / "proj.eprj3"
    shutil.copytree(MINI_4LAYER_EPRJ3, board_dir)

    repo = HardwareRepo(repo_root)
    repo.init()
    c1 = repo.commit(board_dir, "v1 directory", author="ee")

    # Add an extra file in v2 and commit.
    extra_file = board_dir / "extra_note.txt"
    extra_file.write_text("added in v2\n", encoding="utf-8")
    c2 = repo.commit(board_dir, "v2 with extra file", author="ee")
    assert c1["source_sha256"] != c2["source_sha256"]

    # In-place checkout back to v1 must remove `extra_note.txt` and pass SHA-256 verification.
    res = repo.checkout(c1["commit_id"], board_dir)
    assert res["verified"] is True
    assert not extra_file.exists()
    assert compute_file_sha256(board_dir) == c1["source_sha256"]


def test_savepoint_unborn_stale_head_and_lock_owner_isolation(tmp_path: Path) -> None:
    from eprjphys.vcs.lifecycle import event
    from eprjphys.vcs.report_queries import page
    from eprjphys.vcs.savepoint import savepoint

    repo_root = tmp_path / "sp_repo"
    repo_root.mkdir()
    board = _write_epro2(
        repo_root / "board.epro2",
        _sample_jlc_epru_lines(trace_width_mil=20),
        zip_dt=(2025, 1, 2, 3, 4, 6),
    )
    repo = HardwareRepo(repo_root)
    repo.init()

    # Unborn repo with wrong expected_head must return STALE_HEAD cleanly
    # instead of crashing on resolve_ref("HEAD").
    res = savepoint(
        {
            "repo_root": str(repo_root),
            "board_path": str(board),
            "action": "commit",
            "expected_head": "deadbeef12345678",
            "message": "should detect stale head",
            "author": "alice",
        }
    )
    assert res["ok"] is False
    assert res["error_code"] == "STALE_HEAD"
    assert res["head_commit_id"] is None

    # Multi-owner scoped locks: alice running savepoint must NOT steal bob's active lock.
    repo.acquire_lock(board, "alice", scope="net:VDD")
    repo.acquire_lock(board, "bob", scope="net:GND")
    with pytest.raises(LockConflictError):
        savepoint(
            {
                "repo_root": str(repo_root),
                "board_path": str(board),
                "action": "commit",
                "expected_head": "unborn",
                "message": "must not steal bob lock",
                "author": "alice",
            }
        )
    # Bob's lock is still intact.
    active_owners = {lk["owner"] for lk in repo.list_locks()}
    assert "bob" in active_owners

    # lifecycle.event rejects path traversal in txid.
    with pytest.raises(ValueError, match="Invalid transaction identifier"):
        event(repo, "../escape", state="bad")

    # report_queries.page clamps negative offset/limit.
    paged = page([1, 2, 3], {"offset": -5, "limit": 2})
    assert paged["offset"] == 0
    assert paged["items"] == [1, 2]


def test_encrypted_commit_preserves_safe_restore_hex_metadata(tmp_path: Path) -> None:
    key = b"k" * 32
    repo_root = tmp_path / "enc_repo"
    repo_root.mkdir()
    board = _write_epro2(
        repo_root / "board.epro2",
        _sample_jlc_epru_lines(trace_width_mil=20),
        zip_dt=(2025, 1, 2, 3, 4, 6),
    )
    repo = HardwareRepo(repo_root, vault_key=key)
    repo.init(encrypted=True)
    c1 = repo.commit(
        board,
        "Restore commit",
        author="ee",
        metadata={
            "reverts": "19619d2f2f869150",
            "restored_from": "1978592c4b20468b",
            "before_restore": "abcdef1234567890",
            "sensitive_note": "must-be-stripped",
        },
    )
    assert c1["metadata"] == {
        "reverts": "19619d2f2f869150",
        "restored_from": "1978592c4b20468b",
        "before_restore": "abcdef1234567890",
    }


def test_savepoint_revert_skip_revalidation_option(tmp_path: Path) -> None:
    from eprjphys.vcs.savepoint import savepoint

    repo_root = tmp_path / "sp_reval_repo"
    repo_root.mkdir()
    board = _write_epro2(
        repo_root / "board.epro2",
        _sample_jlc_epru_lines(trace_width_mil=20),
        zip_dt=(2025, 1, 2, 3, 4, 6),
    )
    repo = HardwareRepo(repo_root)
    repo.init()
    c1 = repo.commit(board, "v1", author="ee")
    _write_epro2(
        board,
        _sample_jlc_epru_lines(trace_width_mil=40),
        zip_dt=(2025, 1, 2, 3, 4, 8),
    )
    c2 = repo.commit(board, "v2", author="ee")

    res = savepoint(
        {
            "repo_root": str(repo_root),
            "board_path": str(board),
            "action": "revert",
            "expected_head": c2["commit_id"],
            "ref": c1["commit_id"],
            "author": "ee",
            "revalidate": False,
        }
    )
    assert res["ok"] is True
    assert res["revalidation"] == {
        "passed": None,
        "skipped_by_policy": False,
        "skipped_by_request": True,
    }
    rev_commit = repo.get_commit(res["commit_id"])
    assert rev_commit["checks"] == {}
    assert rev_commit["metadata"]["restored_from"] == c1["commit_id"]


def test_guard_upload_accepts_reexported_board_with_section_inventory_churn(tmp_path: Path) -> None:
    from eprjphys.vcs.lifecycle import fence_path, guard_upload
    from eprjphys.vcs.store import _atomic_write_json

    key = b"k" * 32
    repo_root = tmp_path / "fence_repo"
    repo_root.mkdir()
    board = repo_root / "PCB.epro2"
    repo = HardwareRepo(repo_root, vault_key=key)
    repo.init(encrypted=True)

    # Commit v1 (20 mil trace) and v2 (40 mil trace).
    _write_epro2(
        board,
        _sample_jlc_epru_lines(trace_width_mil=20),
        zip_dt=(2025, 1, 2, 3, 4, 6),
    )
    c1 = repo.commit(board, "v1", author="ee")
    _write_epro2(
        board,
        _sample_jlc_epru_lines(trace_width_mil=40),
        zip_dt=(2025, 1, 2, 3, 4, 8),
    )
    c2 = repo.commit(board, "v2", author="ee")

    # Simulate restore of v1 onto disk + pending editor-restore.json fence
    # (even without reverts metadata).
    repo.checkout(c1["commit_id"], board)
    c3 = repo.commit(board, "Revert to v1", author="ee")
    _atomic_write_json(
        fence_path(repo),
        {
            "board": "PCB.epro2",
            "from_sha": c2["source_sha256"],
            "to_sha": c1["source_sha256"],
            "transaction_id": "tx-abc",
        },
    )

    # Simulate EasyEDA Pro saving restored v1 with extra volatile non-engineering records
    # (changes raw bytes AND section_inventory["PCB"] -> different canonical_sha256,
    #  but identical engineering geometry/BOM/netlist/stackup).
    lines_reexport = [
        *_sample_jlc_epru_lines(trace_width_mil=20),
        _rec({"type": "CANVAS", "ticket": 999, "id": "cv1"}, {"zoom": 1.25}),
    ]
    reexport_path = _write_epro2(
        tmp_path / "reexport.epro2",
        lines_reexport,
        zip_dt=(2026, 5, 6, 7, 8, 10),
    )
    reexport_bytes = reexport_path.read_bytes()
    reexport_snap = extract_board_snapshot(reexport_path)
    assert reexport_snap["canonical_sha256"] != c3["canonical_sha256"]

    # guard_upload must accept the re-exported target board, while still rejecting stale v2 bytes!
    assert guard_upload(repo, board, reexport_bytes, lambda b: hashlib.sha256(b).digest()) is True

    stale_v2_path = _write_epro2(
        tmp_path / "stale_v2.epro2",
        _sample_jlc_epru_lines(trace_width_mil=40),
        zip_dt=(2026, 5, 6, 7, 8, 12),
    )
    with pytest.raises(ValueError, match="EDITOR_SYNC_PENDING"):
        guard_upload(
            repo, board, stale_v2_path.read_bytes(), lambda b: hashlib.sha256(b).digest()
        )


def test_store_read_ledger_streaming_tail_utf8_and_config_cache(tmp_path: Path) -> None:
    repo = HardwareRepo(tmp_path / "ledger_tail_repo")
    repo.init(encrypted=False)

    # Append 120 UTF-8 ledger rows (> 25 KiB total, spanning multiple 8 KiB reverse-read chunks).
    rows: list[dict[str, object]] = []
    for i in range(120):
        branch = "main" if i % 3 != 0 else "feat-电源"
        row: dict[str, object] = {
            "schema": "eprjphys.vcs.ledger.v1",
            "commit_id": f"{i:040x}",
            "branch": branch,
            "timestamp": f"2026-01-01T00:{i // 60:02d}:{i % 60:02d}+00:00",
            "note": f"第{i}次回归检查-压降与阻抗-" + ("铜箔" * 20),
            "metrics": {"worst_ir_drop_mv": float(10.0 + i * 0.1)},
        }
        rows.append(row)

    ledger_path = repo.vcs_dir / "ledger.jsonl"
    ledger_path.write_text(
        "\n".join(json.dumps(r, ensure_ascii=False) for r in rows) + "\n",
        encoding="utf-8",
    )
    assert ledger_path.stat().st_size > 16384

    full = repo.read_ledger(limit=0)
    assert len(full) == 120
    assert repo.read_ledger(limit=15) == full[-15:]
    assert repo.read_ledger(limit=1) == full[-1:]
    assert repo.read_ledger(limit=200) == full

    feat_full = repo.read_ledger(branch="feat-电源", limit=0)
    assert len(feat_full) == 40
    assert repo.read_ledger(branch="feat-电源", limit=7) == feat_full[-7:]

    target_cid = rows[42]["commit_id"]
    expected_row = dict(rows[42], scope="board", conditions_hash=None)
    assert repo.read_ledger(commit_id=str(target_cid), limit=5) == [expected_row]

    # Config stat cache reflects external modifications immediately when size/mtime changes.
    cfg_before = repo._read_config()
    cfg_updated = dict(cfg_before)
    cfg_updated["custom_forward_field"] = "v0.5-extra"
    repo.config_file.write_text(
        json.dumps(cfg_updated, indent=2) + "\n",
        encoding="utf-8",
    )
    cfg_after = repo._read_config()
    assert cfg_after.get("custom_forward_field") == "v0.5-extra"


def test_store_jsonl_reverse_multibyte_bom_crlf_corrupt_tail_and_same_mtime_config(
    tmp_path: Path,
) -> None:
    import os

    from eprjphys.vcs.store_io import _iter_jsonl_lines_reverse

    repo = HardwareRepo(tmp_path / "edge_store_repo")
    repo.init(encrypted=False)

    # 1. Stress `_iter_jsonl_lines_reverse` across every tiny chunk size with BOM,
    #    CRLF, blank lines, 3-byte CJK, and 4-byte emoji straddling chunk boundaries.
    records = [
        {"idx": 0, "branch": "main", "note": "首行-BOM-电源轨⚡"},
        {"idx": 1, "branch": "main", "note": "中行-阻抗-🔥-" + ("铜" * 17)},
        {"idx": 2, "branch": "dev", "note": "末行-中文-🧪-ok"},
    ]
    raw_lines = [json.dumps(r, ensure_ascii=False) for r in records]
    ledger_path = repo.ledger_file
    # Mix BOM on line 1, CRLF, extra blank lines, and a crash-truncated corrupt tail
    # containing both invalid JSON and a torn multi-byte UTF-8 sequence.
    payload_bytes = (
        b"\xef\xbb\xbf"
        + (raw_lines[0] + "\r\n\r\n" + raw_lines[1] + "\n   \r\n" + raw_lines[2] + "\r\n").encode(
            "utf-8"
        )
        + b'{"idx": 99, "note": "\xe4\xb8'
    )
    ledger_path.write_bytes(payload_bytes)

    for chunk_size in (1, 2, 3, 5, 7, 13, 64, 65536):
        streamed = list(_iter_jsonl_lines_reverse(ledger_path, chunk_size=chunk_size))
        # First line yielded is the corrupt tail (with replacement char), followed by 3 valid rows.
        assert streamed[1:] == list(reversed(raw_lines))

    with pytest.raises(ValueError, match="chunk_size"):
        list(_iter_jsonl_lines_reverse(ledger_path, chunk_size=0))

    # Both reverse (`limit > 0`) and forward (`limit == 0`) reads skip the torn trailing line
    # and decode BOM + CRLF identically.
    fwd = repo.read_ledger(limit=0)
    rev_all = repo.read_ledger(limit=10)
    rev_tail = repo.read_ledger(limit=2)
    assert [r["idx"] for r in fwd] == [0, 1, 2]
    assert rev_all == fwd
    assert rev_tail == fwd[-2:]
    assert repo.read_ledger(branch="main", limit=1) == [fwd[1]]

    # 2. `_read_config()` must NOT serve stale data on Windows same-mtime / same-size in-place
    #    overwrites, and mutating the returned dict must NOT poison the cache.
    cfg1 = repo._read_config()
    cfg1["default_branch"] = "mutated-in-memory"
    assert repo._read_config()["default_branch"] == "main"

    st_before = repo.config_file.stat()
    raw_before = repo.config_file.read_bytes()
    assert b'"main"' in raw_before
    raw_same_len = raw_before.replace(b'"main"', b'"dev1"', 1)
    assert len(raw_same_len) == len(raw_before)
    repo.config_file.write_bytes(raw_same_len)
    # Pin exact same mtime_ns to reproduce Windows 15.6 ms timestamp-granularity collisions.
    os.utime(repo.config_file, ns=(st_before.st_atime_ns, st_before.st_mtime_ns))
    st_after = repo.config_file.stat()
    assert st_after.st_size == st_before.st_size
    assert st_after.st_mtime_ns == st_before.st_mtime_ns

    assert repo._read_config()["default_branch"] == "dev1"


def test_checkout_blocks_dirty_tracked_working_tree_unless_forced(tmp_path: Path) -> None:
    repo_root = tmp_path / "dirty_checkout_repo"
    repo_root.mkdir()
    board = _write_epro2(
        repo_root / "board.epro2",
        _sample_jlc_epru_lines(trace_width_mil=20),
        zip_dt=(2025, 1, 2, 3, 4, 6),
    )
    v1_bytes = board.read_bytes()

    repo = HardwareRepo(repo_root)
    repo.init()
    c1 = repo.commit(board, "v1", author="ee")

    # Modify tracked board on disk without committing.
    _write_epro2(
        board,
        _sample_jlc_epru_lines(trace_width_mil=45),
        zip_dt=(2025, 1, 2, 3, 4, 8),
    )
    dirty_bytes = board.read_bytes()
    assert dirty_bytes != v1_bytes

    with pytest.raises(VcsError) as exc_info:
        repo.checkout(c1["commit_id"], board)
    assert exc_info.value.error_code == "VCS_DIRTY_WORKING_TREE"
    assert board.read_bytes() == dirty_bytes

    # Exporting to a separate new file inside the repo still succeeds with force=False.
    exported = repo_root / "board_copy.epro2"
    export_res = repo.checkout(c1["commit_id"], exported)
    assert export_res["verified"] is True
    assert exported.read_bytes() == v1_bytes
    assert board.read_bytes() == dirty_bytes

    # Non-parseable raw byte corruption on the tracked board also fails closed.
    raw_dirty_bytes = b"uncommitted-raw-bytes"
    board.write_bytes(raw_dirty_bytes)
    with pytest.raises(VcsError) as corrupt_exc:
        repo.checkout(c1["commit_id"], board)
    assert corrupt_exc.value.error_code == "VCS_DIRTY_WORKING_TREE"
    assert board.read_bytes() == raw_dirty_bytes

    # Explicit force=True overrides the dirty guard and restores v1.
    forced_res = repo.checkout(c1["commit_id"], board, force=True)
    assert forced_res["verified"] is True
    assert board.read_bytes() == v1_bytes






