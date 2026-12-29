"""Deterministic unit tests for offline V3/V4 JLC format auditing (`jlc_format_audit.py`)."""

from __future__ import annotations

import json
import zipfile
from pathlib import Path

from eprjphys.adapters.jlc_format_audit import (
    audit_jlc_project_format,
    is_no_connect_instance_path,
)

REPO_ROOT = Path(__file__).resolve().parents[1]


def _rec(head: dict[str, object], body: dict[str, object] | None = None) -> str:
    h = json.dumps(head, separators=(",", ":"))
    if body is None:
        return f"{h}|||"
    b = json.dumps(body, separators=(",", ":"))
    return f"{h}||{b}|"


def test_via_enum_checks_only_live_pcb_values(tmp_path: Path) -> None:
    path = tmp_path / "drawn.epcb2"
    rows = [_rec({"type": "DOCHEAD", "ticket": 1}, {"docType": "PCB", "uuid": "a" * 32})]
    for ticket, (rid, kind) in enumerate(
        [
            ("a", "NORMAL"),
            ("b", "BLIND"),
            ("c", "SUTURE"),
            ("bad", "THROUGH"),
            ("fixed", "THROUGH"),
            ("fixed", "NORMAL"),
            ("old", "THROUGH"),
            ("old", None),
        ],
        2,
    ):
        body = {"viaType": kind} if kind else None
        rows.append(_rec({"type": "VIA", "ticket": ticket, "id": rid}, body))
    path.write_text("\n".join(rows) + "\n", encoding="utf-8")
    result = audit_jlc_project_format(path)
    assert not result.ok
    assert [(f.code, f.record_id, f.line_no) for f in result.findings] == [
        ("INVALID_VIA_TYPE", "bad", 5)
    ]


def test_public_fixtures_audit_clean() -> None:
    res4 = audit_jlc_project_format(REPO_ROOT / "tests/fixtures/public/mini_4layer.eprj3")
    assert res4.ok is True
    assert res4.format_version == "v4"
    assert res4.error_count == 0
    assert res4.documents_checked == 2
    compact = res4.to_compact_dict()
    assert compact["ok"] is True

    res2 = audit_jlc_project_format(REPO_ROOT / "tests/fixtures/public/mini_2layer.epro2")
    assert res2.ok is True
    assert res2.format_version == "v4"
    assert res2.error_count == 0


def test_v3_and_v4_dochead_and_path_owner_uuid(tmp_path: Path) -> None:
    # V3 bare DOCHEAD (no ticket) + 16-hex UUID + legacy path-style profile.owner.uuid
    v3_file = tmp_path / "legacy_v3.epcb2"
    v3_file.write_text(
        "\n".join(
            [
                _rec(
                    {"type": "DOCHEAD"},
                    {
                        "docType": "PCB",
                        "uuid": "0123456789abcdef",
                        "profile": {"owner": {"uuid": "org_team/user_legacy"}},
                    },
                ),
                _rec({"type": "NET", "id": '["NET","GND"]'}, {}),
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    res_v3 = audit_jlc_project_format(v3_file)
    assert res_v3.ok is True
    assert res_v3.format_version == "v3"
    assert res_v3.warning_count == 0

    # V4 DOCHEAD with ticket + 32-hex UUID
    v4_file = tmp_path / "modern_v4.epcb2"
    v4_file.write_text(
        "\n".join(
            [
                _rec(
                    {"type": "DOCHEAD", "ticket": 1},
                    {"docType": "PCB", "uuid": "0123456789abcdef0123456789abcdef"},
                ),
                _rec({"type": "NET", "ticket": 2, "id": '["NET","VCC"]'}, {}),
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    res_v4 = audit_jlc_project_format(v4_file)
    assert res_v4.ok is True
    assert res_v4.format_version == "v4"


def test_zero_byte_missing_dochead_and_corrupt_json_after_delimiter(tmp_path: Path) -> None:
    empty_file = tmp_path / "empty.epcb2"
    empty_file.write_bytes(b"")
    res_empty = audit_jlc_project_format(empty_file)
    assert res_empty.ok is False
    assert any(f.code == "EMPTY_DOCUMENT" for f in res_empty.findings)

    no_head = tmp_path / "no_head.epcb2"
    no_head.write_text(_rec({"type": "NET", "ticket": 2, "id": '["NET","GND"]'}, {}) + "\n")
    res_no_head = audit_jlc_project_format(no_head)
    assert res_no_head.ok is False
    assert any(f.code == "MISSING_DOCHEAD" for f in res_no_head.findings)

    corrupt = tmp_path / "corrupt.epcb2"
    corrupt.write_text(
        "\n".join(
            [
                _rec({"type": "DOCHEAD", "ticket": 1}, {"docType": "PCB", "uuid": "pcb_corrupt"}),
                '{"type":"COMPONENT","ticket":2,"id":"c1"}||{not-valid-json|',
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    res_corrupt = audit_jlc_project_format(corrupt)
    assert res_corrupt.ok is False
    assert any(f.code == "CORRUPT_BODY_JSON" for f in res_corrupt.findings)


def test_missing_id_on_component_and_wire(tmp_path: Path) -> None:
    sch = tmp_path / "missing_id.esch2"
    sch.write_text(
        "\n".join(
            [
                _rec({"type": "DOCHEAD", "ticket": 1}, {"docType": "SCH_PAGE", "uuid": "pg1"}),
                _rec({"type": "COMPONENT", "ticket": 2}, {"x": 100, "y": 100}),
                _rec({"type": "WIRE", "ticket": 3}, {"line": [[0, 0], [100, 0]]}),
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    res = audit_jlc_project_format(sch)
    assert res.ok is False
    missing_types = {f.record_type for f in res.findings if f.code == "MISSING_RECORD_ID"}
    assert missing_types == {"COMPONENT", "WIRE"}


def test_ticket_id_pair_uniqueness_allows_shared_and_out_of_order_tickets(tmp_path: Path) -> None:
    # Shared ticket across distinct ids + out-of-order tickets -> valid V4 save.
    good = tmp_path / "shared_tickets.epcb2"
    good.write_text(
        "\n".join(
            [
                _rec({"type": "DOCHEAD", "ticket": 10}, {"docType": "PCB", "uuid": "pcb_ok"}),
                _rec({"type": "COMPONENT", "ticket": 50, "id": "c1"}, {"x": 0, "y": 0}),
                _rec({"type": "COMPONENT", "ticket": 50, "id": "c2"}, {"x": 10, "y": 0}),
                _rec({"type": "NET", "ticket": 20, "id": '["NET","GND"]'}, {}),
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    assert audit_jlc_project_format(good).ok is True

    # Exact duplicate (ticket, id) pair in same document -> DUPLICATE_TICKET_ID error.
    dup = tmp_path / "dup_pair.epcb2"
    dup.write_text(
        "\n".join(
            [
                _rec({"type": "DOCHEAD", "ticket": 10}, {"docType": "PCB", "uuid": "pcb_dup"}),
                _rec({"type": "COMPONENT", "ticket": 50, "id": "c1"}, {"x": 0, "y": 0}),
                _rec({"type": "COMPONENT", "ticket": 50, "id": "c1"}, {"x": 5, "y": 0}),
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    res_dup = audit_jlc_project_format(dup)
    assert res_dup.ok is False
    assert any(f.code == "DUPLICATE_TICKET_ID" for f in res_dup.findings)


def test_attr_parent_id_cross_doc_and_no_connect_instance_path(tmp_path: Path) -> None:
    assert is_no_connect_instance_path("e1234-ie56") is True
    assert is_no_connect_instance_path("e10e20-ie3") is True
    assert is_no_connect_instance_path("bad_parent") is False

    proj = tmp_path / "cross_doc.eprj3"
    (proj / "SHEET").mkdir(parents=True)
    (proj / "SHEET" / "p1.esch2").write_text(
        "\n".join(
            [
                _rec({"type": "DOCHEAD", "ticket": 1}, {"docType": "SCH_PAGE", "uuid": "pg_a"}),
                _rec({"type": "COMPONENT", "ticket": 2, "id": "e100"}, {"x": 0, "y": 0}),
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    (proj / "SHEET" / "p2.esch2").write_text(
        "\n".join(
            [
                _rec({"type": "DOCHEAD", "ticket": 1}, {"docType": "SCH_PAGE", "uuid": "pg_b"}),
                # Cross-doc parentId (`e100` lives in pg_a) -> allowed.
                _rec(
                    {"type": "ATTR", "ticket": 2, "id": "a_cross"},
                    {"parentId": "e100", "key": "Note", "value": "ok"},
                ),
                # NO_CONNECT instance path -> allowed.
                _rec(
                    {"type": "ATTR", "ticket": 3, "id": "a_nc"},
                    {"parentId": "e100-ie12", "key": "NoConnect", "value": "true"},
                ),
                # Non-existent parentId -> error.
                _rec(
                    {"type": "ATTR", "ticket": 4, "id": "a_bad"},
                    {"parentId": "missing_elem_99", "key": "Note", "value": "bad"},
                ),
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    res = audit_jlc_project_format(proj)
    assert res.ok is False
    bad_attrs = [f.record_id for f in res.findings if f.code == "INVALID_ATTR_PARENT"]
    assert bad_attrs == ["a_bad"]


def test_pad_net_broken_links_and_project_index_sch_page_and_embedded_refs(tmp_path: Path) -> None:
    proj = tmp_path / "broken_links.eprj3"
    (proj / "PCB").mkdir(parents=True)
    (proj / "SHEET").mkdir(parents=True)
    (proj / "FOOTPRINT").mkdir(parents=True)

    # Project index declares pg_exists and pg_missing.
    (proj / "project.json").write_text(
        json.dumps(
            {"schematics": {"sch1": {"sheets": [{"uuid": "pg_exists"}, {"uuid": "pg_missing"}]}}}
        ),
        encoding="utf-8",
    )
    (proj / "SHEET" / "pg_exists.esch2").write_text(
        _rec({"type": "DOCHEAD", "ticket": 1}, {"docType": "SCH_PAGE", "uuid": "pg_exists"}) + "\n",
        encoding="utf-8",
    )
    (proj / "FOOTPRINT" / "fp_valid.efoo2").write_text(
        _rec({"type": "DOCHEAD", "ticket": 1}, {"docType": "FOOTPRINT", "uuid": "fp_valid"}) + "\n",
        encoding="utf-8",
    )
    (proj / "PCB" / "main.epcb2").write_text(
        "\n".join(
            [
                _rec({"type": "DOCHEAD", "ticket": 1}, {"docType": "PCB", "uuid": "pcb_1"}),
                _rec({"type": "NET", "ticket": 2, "id": '["NET","GND"]'}, {}),
                _rec({"type": "NET", "ticket": 3, "id": '["NET","DEL_NET"]'}, {}),
                _rec({"type": "NET", "ticket": 4, "id": '["NET","DEL_NET"]'}, None),
                _rec({"type": "COMPONENT", "ticket": 5, "id": "c1"}, {"footprint": "fp_missing"}),
                _rec(
                    {"type": "PAD_NET", "ticket": 6, "id": '["PAD_NET","c1","1","p1"]'},
                    {"padNet": "DEL_NET"},
                ),
                _rec(
                    {"type": "PAD_NET", "ticket": 7, "id": '["PAD_NET","c_ghost","1","p1"]'},
                    {"padNet": "GND"},
                ),
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    res = audit_jlc_project_format(proj)
    assert res.ok is False
    codes = {f.code for f in res.findings}
    assert "MISSING_SCH_PAGE_UUID" in codes
    assert "MISSING_FOOTPRINT_REF" in codes
    assert "PAD_NET_UNKNOWN_NET" in codes
    assert "PAD_NET_ORPHAN_COMPONENT" in codes


def test_package_label_is_local_to_its_footprint(tmp_path: Path) -> None:
    path = tmp_path / "labels.epro2"
    package = "QFN28_4X4"
    missing_id = "f" * 32 + "_e1"
    rows = [
        _rec({"type": "DOCHEAD", "ticket": 1}, {"docType": "FOOTPRINT", "uuid": "a" * 32}),
        _rec({"type": "META", "ticket": 2, "id": "META"}, {"title": "IC123_" + package}),
        _rec(
            {"type": "ATTR", "ticket": 3, "id": "label"},
            {"parentId": "", "key": "Footprint", "value": package},
        ),
        _rec(
            {"type": "ATTR", "ticket": 4, "id": "unrelated"},
            {"parentId": "", "key": "Footprint", "value": "FN28_4X4"},
        ),
        _rec({"type": "DOCHEAD", "ticket": 5}, {"docType": "FOOTPRINT", "uuid": "b" * 32}),
        _rec({"type": "META", "ticket": 6, "id": "META"}, {"title": "IC456_" + missing_id}),
        _rec(
            {"type": "ATTR", "ticket": 7, "id": "unknown"},
            {"parentId": "", "key": "Footprint", "value": missing_id},
        ),
        _rec({"type": "DOCHEAD", "ticket": 8}, {"docType": "PCB", "uuid": "c" * 32}),
        _rec({"type": "COMPONENT", "ticket": 9, "id": "c1"}, {}),
        _rec(
            {"type": "ATTR", "ticket": 10, "id": "instance"},
            {"parentId": "c1", "key": "Footprint", "value": package},
        ),
    ]
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("labels.epru", "\n".join(rows) + "\n")
    result = audit_jlc_project_format(path)
    assert [f.record_id for f in result.findings if f.code == "MISSING_FOOTPRINT_REF"] == [
        "unrelated",
        "unknown",
        "instance",
    ]


def test_epro2_zip_slip_rejected(tmp_path: Path) -> None:
    bad_zip = tmp_path / "evil.epro2"
    with zipfile.ZipFile(bad_zip, "w") as zf:
        zf.writestr(
            "../escape.epcb2",
            _rec({"type": "DOCHEAD", "ticket": 1}, {"docType": "PCB", "uuid": "u1"}),
        )
    res = audit_jlc_project_format(bad_zip)
    assert res.ok is False
    assert any(f.code == "INVALID_ARCHIVE" for f in res.findings)


def _augmented_fixture(tmp_path: Path) -> Path:
    """Copy `mini_4layer.eprj3` and append cutout / mask / silkscreen / 3D-model records."""
    import shutil

    src = REPO_ROOT / "tests/fixtures/public/mini_4layer.eprj3"
    proj = tmp_path / "aug.eprj3"
    shutil.copytree(src, proj, ignore=shutil.ignore_patterns(".tmp"))
    extra_pcb = [
        # Internal cutout (smaller closed ring on Layer 11) inside the 2000x1000 mil outline.
        _rec(
            {"type": "POLY", "ticket": 200, "id": "cut1"},
            {
                "layerId": 11,
                "width": 10,
                "path": [500, 300, "L", 700, 300, 700, 500, 500, 500, 500, 300],
            },
        ),
        # Second cutout drawn as four standalone Layer 11 LINE segments.
        *[
            _rec(
                {"type": "LINE", "ticket": 210 + i, "id": f"cl{i}"},
                {
                    "layerId": 11,
                    "startX": a[0],
                    "startY": a[1],
                    "endX": b[0],
                    "endY": b[1],
                    "width": 10,
                },
            )
            for i, (a, b) in enumerate(
                [
                    ((1200, 300), (1400, 300)),
                    ((1400, 300), (1400, 400)),
                    ((1400, 400), (1200, 400)),
                    ((1200, 400), (1200, 300)),
                ]
            )
        ],
        _rec(
            {"type": "VIA", "ticket": 220, "id": "v_open"},
            {
                "netName": "PGND",
                "centerX": 300,
                "centerY": 300,
                "holeDiameter": 8,
                "viaDiameter": 14,
                "solderMaskExpansion": 4,
            },
        ),
        _rec(
            {"type": "VIA", "ticket": 221, "id": "v_tent"},
            {
                "netName": "PGND",
                "centerX": 350,
                "centerY": 300,
                "holeDiameter": 8,
                "viaDiameter": 14,
                "tented": True,
            },
        ),
        _rec(
            {"type": "RULE", "ticket": 230, "id": '["RULE","OTHER","def"]'},
            {"ruleState": "DEFAULT", "ruleContext": {"holeClearance": 8, "solderMaskExpansion": 3}},
        ),
        _rec(
            {"type": "STRING", "ticket": 240, "id": "s_top"},
            {"layerId": 3, "x": 100, "y": 100, "text": "REV A", "fontSize": 50, "angle": 90},
        ),
        _rec(
            {"type": "STRING", "ticket": 241, "id": "s_cu"},
            {"layerId": 1, "x": 100, "y": 100, "text": "copper text"},
        ),
        _rec(
            {"type": "ATTR", "ticket": 250, "id": "a_dev"},
            {"parentId": "c_u1", "key": "Device", "value": "dev_ic"},
        ),
    ]
    pcb = proj / "PCB" / "board.epcb2"
    pcb.write_text(pcb.read_text(encoding="utf-8") + "\n".join(extra_pcb) + "\n", encoding="utf-8")
    (proj / "DEVICE").mkdir()
    (proj / "DEVICE" / "dev_ic.edev2").write_text(
        "\n".join(
            [
                _rec({"type": "DOCHEAD", "ticket": 1}, {"docType": "DEVICE", "uuid": "dev_ic"}),
                _rec(
                    {"type": "META", "ticket": 2, "id": "META"},
                    {
                        "attributes": {
                            "3D Model": "m3d_qfn",
                            "3D Model Title": "QFN-16",
                            "3D Model Transform": "1,1,1,0,0,0,0,0,0",
                        }
                    },
                ),
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    fp = proj / "FOOTPRINT" / "fp_ic.efoo2"
    fp.write_text(
        fp.read_text(encoding="utf-8").replace(
            '"num":"1","centerX":100', '"num":"1","solderMaskExpansion":-1,"centerX":100'
        ),
        encoding="utf-8",
    )
    return proj


def test_jlc_loader_extracts_cutouts_mask_silkscreen_and_3d_model(tmp_path: Path) -> None:
    from eprjphys.adapters.jlc_eprj3 import (
        DEFAULT_SOLDER_MASK_EXPANSION_MM,
        DEFAULT_VIA_TENT_EXPANSION_MM,
        load_jlc_board,
    )
    from eprjphys.core.units import MIL_TO_MM

    board = load_jlc_board(_augmented_fixture(tmp_path))

    # Largest closed Layer 11 ring is the exterior; every other closed ring is a cutout.
    assert board.outline is not None
    xs = [p[0] for p in board.outline.exterior_mm]
    assert max(xs) - min(xs) > 50.0  # 2000 mil board
    assert len(board.outline.cutouts_mm) == 2

    # Solder-mask expansion: explicit via value, tented flag, and per-pad override.
    vias = {round(v.x_mm / MIL_TO_MM): v for v in board.vias}
    assert abs(vias[300].solder_mask_expansion_mm - 4 * MIL_TO_MM) < 1e-9
    assert vias[350].solder_mask_expansion_mm == DEFAULT_VIA_TENT_EXPANSION_MM
    assert vias[500].solder_mask_expansion_mm is None  # inherits the board rule
    assert abs(DEFAULT_SOLDER_MASK_EXPANSION_MM - 0.0508) < 1e-9
    assert abs(DEFAULT_VIA_TENT_EXPANSION_MM + 25.4 * MIL_TO_MM) < 1e-12

    rules = board.design_rules
    assert rules is not None
    assert abs(rules.solder_mask_expansion_mm - 3 * MIL_TO_MM) < 1e-9
    assert rules.via_solder_mask_expansion_mm == DEFAULT_VIA_TENT_EXPANSION_MM

    u1_pads = {p.pin: p for p in board.pads if p.refdes == "U1"}
    assert abs(u1_pads["1"].solder_mask_expansion_mm + MIL_TO_MM) < 1e-9
    assert u1_pads["2"].solder_mask_expansion_mm is None

    # Only silkscreen-layer STRING records become SilkscreenText.
    assert len(board.silkscreen_texts) == 1
    txt = board.silkscreen_texts[0]
    assert txt.text == "REV A"
    assert txt.angle_deg == 90.0
    assert abs(txt.font_size_mm - 50 * MIL_TO_MM) < 1e-9

    comps = {c.refdes: c for c in board.components}
    assert comps["U1"].model_3d is not None
    assert comps["U1"].model_3d.uuid == "m3d_qfn"
    assert comps["U1"].model_3d.title == "QFN-16"
    assert comps["U1"].model_3d.transform == "1,1,1,0,0,0,0,0,0"
    assert comps["R1"].model_3d is None


def test_jlc_loader_plain_fixture_backward_compatible() -> None:
    from eprjphys.adapters.jlc_eprj3 import load_jlc_board

    board = load_jlc_board(REPO_ROOT / "tests/fixtures/public/mini_4layer.eprj3")
    assert board.outline is not None
    assert board.outline.cutouts_mm == ()
    assert board.silkscreen_texts == []
    assert all(c.model_3d is None for c in board.components)
