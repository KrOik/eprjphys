"""Regression tests for VCS snapshot DNP pass-through and JLC multi-board metadata isolation."""

from __future__ import annotations

import json
import zipfile
from pathlib import Path

import pytest

from eprjphys.adapters import load_board
from eprjphys.vcs.archive import _JlcMetadataScanner, extract_board_bom, extract_board_snapshot
from eprjphys.vcs.ci_runner import evaluate_constraints, run_ci_pipeline
from eprjphys.vcs.manifest import ConstraintsConfig, default_manifest
from eprjphys.vcs.semantic_diff import compute_semantic_diff
from eprjphys.vcs.semantic_diff_snapshot import snapshot_from_board_geometry

pytestmark = pytest.mark.unit


def _jlc_record(kind: str, rid: str | list, payload: dict) -> str:
    header = {"type": kind, "id": json.dumps(rid) if isinstance(rid, list) else rid}
    return f"{json.dumps(header)}||{json.dumps(payload)}|\n"


def _make_kicad_pcb(*, r1_dnp: bool) -> str:
    dnp_attr = "\n    (attr smd dnp)" if r1_dnp else "\n    (attr smd)"
    return f"""(kicad_pcb (version 20240108) (generator "eprjphys_snapshot_bom_test")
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
  (segment (start 2 5) (end 10 5) (width 0.5) (layer "F.Cu") (net 1))
  (footprint "Resistor_SMD:R_0603" (layer "F.Cu") (at 10 5 0){dnp_attr}
    (property "Reference" "R1")
    (property "Value" "10k")
    (pad "1" smd rect (at -0.8 0) (size 0.8 0.9) (layers "F.Cu") (net 1 "VDD_3V3"))
    (pad "2" smd rect (at 0.8 0) (size 0.8 0.9) (layers "F.Cu") (net 2 "GND"))
  )
)
""".strip()


def _make_jlc_pcb_section(
    *,
    doc_uuid: str,
    title: str,
    comp_id: str,
    refdes: str,
    value: str,
    lcsc_part: str,
    mpn: str,
    manufacturer: str,
    dnp: bool,
    attr_prefix: str = "a",
) -> str:
    dnp_str = "yes" if dnp else "no"
    lines = [
        _jlc_record("DOCHEAD", "", {"docType": "PCB", "uuid": doc_uuid}),
        _jlc_record("META", "m1", {"title": title}),
        _jlc_record("LAYER", "1", {"id": 1, "name": "TopLayer", "type": "SIGNAL"}),
        _jlc_record("LAYER", "2", {"id": 2, "name": "BottomLayer", "type": "SIGNAL"}),
        _jlc_record(
            "LINE",
            "out1",
            {"layer": 11, "x1": 0, "y1": 0, "x2": 1000, "y2": 0, "width": 5},
        ),
        _jlc_record(
            "LINE",
            "out2",
            {"layer": 11, "x1": 1000, "y1": 0, "x2": 1000, "y2": 500, "width": 5},
        ),
        _jlc_record(
            "LINE",
            "out3",
            {"layer": 11, "x1": 1000, "y1": 500, "x2": 0, "y2": 500, "width": 5},
        ),
        _jlc_record(
            "LINE",
            "out4",
            {"layer": 11, "x1": 0, "y1": 500, "x2": 0, "y2": 0, "width": 5},
        ),
        _jlc_record(
            "COMPONENT",
            comp_id,
            {
                "layer": 1,
                "x": 200,
                "y": 200,
                "rotation": 0,
                "attrs": {
                    "Designator": refdes,
                    "Value": value,
                    "Footprint": "R0603",
                    "Supplier Part": lcsc_part,
                    "DNP": dnp_str,
                },
            },
        ),
        _jlc_record(
            "ATTR",
            f"{attr_prefix}1",
            {"parentId": comp_id, "key": "Manufacturer Part", "value": mpn},
        ),
        _jlc_record(
            "ATTR",
            f"{attr_prefix}2",
            {"parentId": comp_id, "key": "Manufacturer", "value": manufacturer},
        ),
        _jlc_record(
            "PAD",
            "p1",
            {
                "layer": 1,
                "net": "VDD_3V3",
                "x": 180,
                "y": 200,
                "width": 30,
                "height": 30,
                "number": "1",
                "parentId": comp_id,
            },
        ),
    ]
    return "".join(lines)


def _make_large_sch_epru(filler_lines: int = 80) -> str:
    lines = [_jlc_record("DOCHEAD", "", {"docType": "SCH", "uuid": "sch-only-uuid"})]
    for idx in range(filler_lines):
        lines.append(
            _jlc_record(
                "WIRE",
                f"w{idx}",
                {"points": [[0, idx * 10], [500, idx * 10]], "note": "schematic-filler" * 6},
            )
        )
    return "".join(lines)


def test_kicad_dnp_passthrough_in_snapshots_semantic_diff_and_ci_gate(tmp_path: Path) -> None:
    base_pcb = tmp_path / "base.kicad_pcb"
    head_pcb = tmp_path / "head.kicad_pcb"
    base_pcb.write_text(_make_kicad_pcb(r1_dnp=False), encoding="utf-8")
    head_pcb.write_text(_make_kicad_pcb(r1_dnp=True), encoding="utf-8")

    # 1. extract_board_snapshot preserves Component.dnp
    base_snap = extract_board_snapshot(base_pcb)
    head_snap = extract_board_snapshot(head_pcb)
    assert base_snap["bom"][0]["refdes"] == "R1"
    assert base_snap["bom"][0]["dnp"] is False
    assert head_snap["bom"][0]["refdes"] == "R1"
    assert head_snap["bom"][0]["dnp"] is True

    # 2. snapshot_from_board_geometry preserves Component.dnp
    head_board = load_board(head_pcb)
    geom_snap = snapshot_from_board_geometry(head_board, source_path=str(head_pcb))
    assert geom_snap["bom"][0]["refdes"] == "R1"
    assert geom_snap["bom"][0]["dnp"] is True

    # 3. compute_semantic_diff detects BOM dnp change and emits ECN
    diff = compute_semantic_diff(base_snap, head_snap)
    assert diff["summary"]["total_changes"] > 0
    assert diff["summary"]["bom_modified"] == 1
    bom_modified = diff["bom_diff"]["modified"]
    assert any(
        entry.get("refdes") == "R1"
        and entry.get("fields", {}).get("dnp") == {"base": False, "head": True}
        for entry in bom_modified
    )
    assert len(diff["ecn_items"]) > 0

    # 4. VCS CI disallowed_dnp_nets gate catches KiCad DNP on protected net
    cfg = ConstraintsConfig(disallowed_dnp_nets=["VDD_3V3"])
    constraint_violations = evaluate_constraints(head_board, cfg, bom=head_snap["bom"])
    assert any(
        v["rule_id"] == "CONSTRAINT_DISALLOWED_DNP_NET"
        and v["refdes"] == "R1"
        and v["net"] == "VDD_3V3"
        for v in constraint_violations
    )

    manifest = default_manifest(project_name="kicad-dnp-gate")
    manifest.constraints.disallowed_dnp_nets = ["VDD_3V3"]
    manifest.targets["pr-fast"].stages = ["bom_netlist"]
    ci_report = run_ci_pipeline(head_pcb, manifest=manifest, target="pr-fast")
    assert ci_report["status"] == "fail"
    assert any(
        f["rule_id"] == "BOM_DISALLOWED_DNP_NET"
        and f["refdes"] == "R1"
        and f["net"] == "VDD_3V3"
        for f in ci_report["findings"]
    )


def test_jlc_multi_board_epru_isolates_metadata_by_pcb_ordinal(tmp_path: Path) -> None:
    epru_path = tmp_path / "multi_board.epru"
    pcb1 = _make_jlc_pcb_section(
        doc_uuid="pcb-uuid-1",
        title="MainBoard",
        comp_id="c1",
        refdes="R1",
        value="10k",
        lcsc_part="C111111",
        mpn="RC0603FR-0710KL",
        manufacturer="YAGEO",
        dnp=False,
        attr_prefix="a",
    )
    pcb2 = _make_jlc_pcb_section(
        doc_uuid="pcb-uuid-2",
        title="DaughterBoard",
        comp_id="c1",
        refdes="R1",
        value="4.7k",
        lcsc_part="C222222",
        mpn="ERJ-3EKF4701V",
        manufacturer="Panasonic",
        dnp=True,
        attr_prefix="a",
    )
    epru_path.write_text(pcb1 + pcb2, encoding="utf-8")

    # Default snapshot (PCB 1) must not be polluted by PCB 2 even with identical comp_id/attr IDs.
    snap1 = extract_board_snapshot(epru_path)
    assert len(snap1["bom"]) == 1
    row1 = snap1["bom"][0]
    assert row1["refdes"] == "R1"
    assert row1["lcsc_part"] == "C111111"
    assert row1["mpn"] == "RC0603FR-0710KL"
    assert row1["manufacturer"] == "YAGEO"
    assert row1["dnp"] is False
    assert snap1["board_meta"]["section_inventory"]["PCB"] > 0

    # Explicit pcb_ordinal=2 must extract PCB 2 metadata without contamination from PCB 1.
    snap2 = extract_board_snapshot(epru_path, pcb_ordinal=2)
    assert len(snap2["bom"]) == 1
    row2 = snap2["bom"][0]
    assert row2["refdes"] == "R1"
    assert row2["lcsc_part"] == "C222222"
    assert row2["mpn"] == "ERJ-3EKF4701V"
    assert row2["manufacturer"] == "Panasonic"
    assert row2["dnp"] is True


def test_jlc_metadata_scanner_preserves_split_dochead_with_same_uuid() -> None:
    stream = [
        _jlc_record("DOCHEAD", "", {"docType": "PCB", "uuid": "same-pcb"}).encode(),
        _jlc_record(
            "COMPONENT",
            "c1",
            {"attrs": {"Designator": "R1", "Supplier Part": "C100001"}},
        ).encode(),
        _jlc_record("DOCHEAD", "", {"docType": "FOOTPRINT", "uuid": "fp-1"}).encode(),
        _jlc_record("DOCHEAD", "", {"docType": "PCB", "uuid": "same-pcb"}).encode(),
        _jlc_record(
            "ATTR",
            "a1",
            {"parentId": "c1", "key": "Manufacturer Part", "value": "MPN-1"},
        ).encode(),
        _jlc_record("DOCHEAD", "", {"docType": "PCB", "uuid": "other-pcb"}).encode(),
        _jlc_record(
            "ATTR",
            "a1",
            {"parentId": "c1", "key": "Manufacturer Part", "value": "MPN-2-CONTAMINATED"},
        ).encode(),
    ]
    scanner = _JlcMetadataScanner()
    scanner.ingest_stream(stream, default_doc_type=None, member="split.epru")
    exts = scanner.build_component_extensions()
    assert exts["c1"]["lcsc_part"] == "C100001"
    assert exts["c1"]["mpn"] == "MPN-1"


def test_jlc_archive_with_larger_schematic_epru_selects_pcb_member(tmp_path: Path) -> None:
    pcb_epru = _make_jlc_pcb_section(
        doc_uuid="pcb-in-zip",
        title="SensorBoard",
        comp_id="c1",
        refdes="R1",
        value="1k",
        lcsc_part="C987654",
        mpn="RC0603FR-071KL",
        manufacturer="YAGEO",
        dnp=True,
    )
    big_sch_epru = _make_large_sch_epru(filler_lines=100)
    assert len(big_sch_epru) > len(pcb_epru)

    for ext in (".epro2", ".zip"):
        archive_path = tmp_path / f"project{ext}"
        with zipfile.ZipFile(archive_path, "w") as zf:
            zf.writestr("schematic_large.epru", big_sch_epru)
            zf.writestr("board_small.epru", pcb_epru)

        snap = extract_board_snapshot(archive_path)
        assert len(snap["bom"]) == 1
        row = snap["bom"][0]
        assert row["refdes"] == "R1"
        assert row["lcsc_part"] == "C987654"
        assert row["mpn"] == "RC0603FR-071KL"
        assert row["manufacturer"] == "YAGEO"
        assert row["dnp"] is True


def test_jlc_directory_with_larger_schematic_epru_selects_pcb_file(tmp_path: Path) -> None:
    proj_dir = tmp_path / "multi_epru_dir"
    proj_dir.mkdir()
    pcb_epru = _make_jlc_pcb_section(
        doc_uuid="pcb-in-dir",
        title="DirBoard",
        comp_id="c1",
        refdes="R1",
        value="2.2k",
        lcsc_part="C555555",
        mpn="RC0603FR-072K2L",
        manufacturer="UNI-ROYAL",
        dnp=False,
    )
    big_sch_epru = _make_large_sch_epru(filler_lines=100)
    assert len(big_sch_epru) > len(pcb_epru)

    (proj_dir / "schematic_large.epru").write_text(big_sch_epru, encoding="utf-8")
    (proj_dir / "board_small.epru").write_text(pcb_epru, encoding="utf-8")

    snap = extract_board_snapshot(proj_dir)
    assert len(snap["bom"]) == 1
    row = snap["bom"][0]
    assert row["refdes"] == "R1"
    assert row["lcsc_part"] == "C555555"
    assert row["mpn"] == "RC0603FR-072K2L"
    assert row["manufacturer"] == "UNI-ROYAL"
    assert row["dnp"] is False


def test_jlc_archive_with_sch_only_epru_falls_back_to_epcb2(tmp_path: Path) -> None:
    pcb_epcb2 = _make_jlc_pcb_section(
        doc_uuid="epcb2-board",
        title="FallbackBoard",
        comp_id="c1",
        refdes="R1",
        value="100k",
        lcsc_part="C333333",
        mpn="RC0603FR-07100KL",
        manufacturer="YAGEO",
        dnp=False,
    )
    big_sch_epru = _make_large_sch_epru(filler_lines=80)
    archive_path = tmp_path / "sch_plus_epcb2.epro2"
    with zipfile.ZipFile(archive_path, "w") as zf:
        zf.writestr("schematic.epru", big_sch_epru)
        zf.writestr("board.epcb2", pcb_epcb2)

    board = load_board(archive_path)
    bom = extract_board_bom(archive_path, board)
    assert len(bom) == 1
    assert bom[0]["lcsc_part"] == "C333333"
    assert bom[0]["mpn"] == "RC0603FR-07100KL"
    assert bom[0]["manufacturer"] == "YAGEO"
