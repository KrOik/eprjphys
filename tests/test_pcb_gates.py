"""Physical pad records, indexed routing checks and bounded gate reports."""

from __future__ import annotations

import json
import zipfile
from collections import Counter
from dataclasses import replace
from pathlib import Path

import pytest
from mcp.types import TextContent
from shapely.geometry import box

from conftest import McpSyncTestClient, parse_call_tool_dict
from eprjphys.adapters import jlc_eprj3
from eprjphys.cli.main import main
from eprjphys.core.gate_findings import GateReport
from eprjphys.core.ir import (
    BoardGeometry,
    BoardOutline,
    Component,
    CopperPolygon,
    Pad,
    StackupLayer,
)
from eprjphys.core.telemetry import reset_default_tracker
from eprjphys.demo import demo_board_path
from eprjphys.mcp import project_cache
from eprjphys.mcp.context import McpRuntimeContext
from eprjphys.solvers.copper_dfm import _check_d004, _Copper, run_copper_dfm
from eprjphys.solvers.declarative_assertions import run_assertions
from eprjphys.solvers.layout_copper import physical_lands
from eprjphys.solvers.padcheck_2d import pad_copper_polygon, pad_drill_polygon, run_padcheck
from eprjphys.vcs import ci_runner
from eprjphys.vcs.manifest import default_manifest


def _write_mini_eprj3(board_dir: Path) -> Path:
    pcb_dir = board_dir / "PCB"
    fp_dir = board_dir / "FOOTPRINT"
    pcb_dir.mkdir(parents=True, exist_ok=True)
    fp_dir.mkdir(parents=True, exist_ok=True)
    fp_lines = [
        '{"type":"DOCHEAD","ticket":1}||{"docType":"FOOTPRINT","uuid":"fp_pad"}|',
        '{"type":"PAD","ticket":2,"id":"p1"}||{"layerId":1,"num":"1","centerX":0,"centerY":0,'
        '"defaultPad":{"padType":"RECT","width":40,"height":40},"hole":null,"plated":true}|',
    ]
    (fp_dir / "fp_pad.efoo2").write_text("\n".join(fp_lines) + "\n", encoding="utf-8")
    pcb_lines = [
        '{"type":"DOCHEAD","ticket":10}||{"docType":"PCB","uuid":"pcb_int","editVersion":"4.1.126"}|',
        '{"type":"META","ticket":11,"id":"META"}||{"title":"mcp_cli_int_board"}|',
        '{"type":"LAYER","ticket":12,"id":"[\\"LAYER\\",1]"}||'
        '{"layerId":1,"layerType":"TOP","layerName":"TopLayer","use":true}|',
        '{"type":"LAYER","ticket":13,"id":"[\\"LAYER\\",2]"}||'
        '{"layerId":2,"layerType":"BOTTOM","layerName":"BottomLayer","use":true}|',
        '{"type":"LAYER","ticket":14,"id":"[\\"LAYER\\",11]"}||'
        '{"layerId":11,"layerType":"OUTLINE","layerName":"BoardOutline","use":true}|',
        '{"type":"LAYER_PHYS","ticket":20,"id":"[\\"LAYER_PHYS\\",1]"}||'
        '{"thickness":1.378,"material":"","permittivity":0,"zIndex":1000}|',
        '{"type":"LAYER_PHYS","ticket":21,"id":"[\\"LAYER_PHYS\\",361]"}||'
        '{"thickness":60.0,"material":"FR4","permittivity":4.5,"zIndex":1001}|',
        '{"type":"LAYER_PHYS","ticket":22,"id":"[\\"LAYER_PHYS\\",2]"}||'
        '{"thickness":1.378,"material":"","permittivity":0,"zIndex":1002}|',
        '{"type":"NET","ticket":30,"id":"[\\"NET\\",\\"+3V3\\"]"}||{}|',
        '{"type":"NET","ticket":31,"id":"[\\"NET\\",\\"GND\\"]"}||{}|',
        '{"type":"NET","ticket":32,"id":"[\\"NET\\",\\"USB_DP\\"]"}||{}|',
        '{"type":"POLY","ticket":40,"id":"o1"}||'
        '{"layerId":11,"width":10,"polyType":"BOARD_OUTLINE","path":["R",0,600,1200,600,0,0]}|',
        '{"type":"COMPONENT","ticket":50,"id":"c_j1"}||{"layerId":1,"x":100,"y":300,"angle":0}|',
        '{"type":"ATTR","ticket":51,"id":"a1"}||'
        '{"parentId":"c_j1","key":"Designator","value":"J1"}|',
        '{"type":"ATTR","ticket":52,"id":"a2"}||'
        '{"parentId":"c_j1","key":"Footprint","value":"fp_pad"}|',
        '{"type":"COMPONENT","ticket":53,"id":"c_u1"}||{"layerId":1,"x":1000,"y":300,"angle":0}|',
        '{"type":"ATTR","ticket":54,"id":"a3"}||'
        '{"parentId":"c_u1","key":"Designator","value":"U1"}|',
        '{"type":"ATTR","ticket":55,"id":"a4"}||'
        '{"parentId":"c_u1","key":"Footprint","value":"fp_pad"}|',
        '{"type":"PAD_NET","ticket":60,"id":"[\\"PAD_NET\\",\\"c_j1\\",\\"1\\",\\"p1\\"]"}||'
        '{"padNet":"+3V3"}|',
        '{"type":"PAD_NET","ticket":61,"id":"[\\"PAD_NET\\",\\"c_u1\\",\\"1\\",\\"p1\\"]"}||'
        '{"padNet":"+3V3"}|',
        '{"type":"LINE","ticket":70,"id":"l1"}||'
        '{"netName":"+3V3","layerId":1,"startX":100,"startY":300,'
        '"endX":1000,"endY":300,"width":60}|',
        '{"type":"LINE","ticket":71,"id":"l_hs"}||'
        '{"netName":"USB_DP","layerId":1,"startX":100,"startY":150,'
        '"endX":1000,"endY":150,"width":10}|',
        '{"type":"FILL","ticket":80,"id":"f_gnd1"}||'
        '{"netName":"GND","layerId":2,"fillStyle":"SOLID",'
        '"path":[[0,0,"L",450,0,450,600,0,600,0,0]]}|',
        '{"type":"FILL","ticket":81,"id":"f_gnd2"}||'
        '{"netName":"GND","layerId":2,"fillStyle":"SOLID",'
        '"path":[[650,0,"L",1200,0,1200,600,650,600,650,0]]}|',
    ]
    (pcb_dir / "board.epcb2").write_text("\n".join(pcb_lines) + "\n", encoding="utf-8")
    return board_dir


def _multiboard(tmp_path: Path, kind: str) -> Path:
    source = _write_mini_eprj3(tmp_path / "set.eprj3")
    original = source / "PCB/board.epcb2"
    footprint = source / "FOOTPRINT/fp_pad.efoo2"
    one = original.read_bytes().replace(b"mcp_cli_int_board", b"First")
    two = one.replace(b"First", b"Second").replace(b"pcb_int", b"pcb_two")
    two = two.replace(b'"width":60', b'"width":80')
    if kind == "directory":
        original.write_bytes(one)
        (source / "PCB/next.epcb2").write_bytes(two)
        return source
    if kind == "stream":
        f = tmp_path / "multi.epru"
        f.write_bytes(one + footprint.read_bytes() + two)
        return f
    archive = tmp_path / "multi.epro2"
    with zipfile.ZipFile(archive, "w") as z:
        if kind == "archive":
            z.writestr("project.epru", one + footprint.read_bytes() + two)
        else:
            z.writestr("missing_sheets/fp.efoo2", footprint.read_bytes())
            z.writestr("PCB/second.epcb2", two)
            z.writestr("PCB/first.epcb2", one)
    return archive


@pytest.fixture(autouse=True)
def local(monkeypatch, tmp_path):
    monkeypatch.setenv("EPRJPHYS_HOME", str(tmp_path))
    monkeypatch.setenv("DO_NOT_TRACK", "1")
    reset_default_tracker()
    project_cache.clear_projects()
    yield
    project_cache.clear_projects()
    reset_default_tracker()


def _partial_board():
    top = "Top Layer"
    real = Pad("J1", "1", "VDD", top, 5, 5, 1, 1)
    return BoardGeometry(
        "partial",
        stackup=[StackupLayer(top, 0, "copper", 35e-6)],
        outline=BoardOutline(((0, 0), (10, 0), (10, 10), (0, 10))),
        components=[Component(r, r, top, x, 5) for r, x in (("J1", 5), ("U1", 8))],
        pads=[
            real,
            replace(real, pin="2", net="GND", is_placeholder=True, drill_mm=0.01),
            replace(real, refdes="U1", net="SIGNAL", x_mm=8),
        ],
        parse_warnings=["Footprint library missing for 1 pads"],
    )


def _rpc(client: McpSyncTestClient, name: str, *, resolve_spill: bool = True, **args):
    res = client.call_tool("eprjphys_" + name, args)
    block = next(b for b in res.content if isinstance(b, TextContent))
    text = block.text
    raw_dict = parse_call_tool_dict(res)
    assert json.loads(text) == raw_dict
    if (
        resolve_spill
        and not res.is_error
        and raw_dict.get("truncated") is True
        and isinstance(raw_dict.get("artifact_uri"), str)
    ):
        return client.read_resource_json(raw_dict["artifact_uri"]), text
    return raw_dict, text


def test_route_index_preserves_touch_tolerance_layer_and_overlap_rules():
    top, bottom = "Top Layer", "Bottom Layer"
    layers = frozenset([top])
    left = _Copper("pad", "P", "U1", "1", box(0, 0, 1, 1), layers)
    right = replace(left, refdes="U2", geom=box(2, 0, 3, 1))
    track = _Copper("track", "P", "", "", box(1.00009, 0, 2, 1), layers)

    def check(*extra, pours=()):
        report = GateReport("dfm")
        board = BoardGeometry("test", polygons=list(pours))
        count = _check_d004(report, board, [left, right, *extra], [top, bottom])
        return [item["code"] for item in report.build()["findings"]], count

    assert check(track) == ([], 0)
    assert check(replace(track, geom=box(1.00011, 0, 2, 1))) == (["D004"], 0)
    assert check(replace(track, layers=frozenset([bottom]))) == (["D004"], 0)
    assert check(replace(track, net="GND")) == (["D004"], 0)
    assert check(replace(left, refdes="U3", geom=box(0.5, 0, 2.5, 1))) == (["D004"], 0)
    fill = CopperPolygon("P", top, tuple(box(0, 0, 3, 1).exterior.coords))
    assert check(pours=[fill]) == ([], 2)
    assert check(pours=[replace(fill, layer=bottom)]) == (["D004"], 0)
    ring = replace(
        fill,
        exterior_mm=tuple(box(-1, -1, 4, 2).exterior.coords),
        holes_mm=(tuple(left.geom.exterior.coords),),
    )
    assert check(pours=[ring]) == (["D004"], 1)


@pytest.mark.parametrize("gate", [run_padcheck, run_copper_dfm])
def test_unresolved_footprint_does_not_create_copper_or_remove_a_real_neighbor(gate):
    board = _partial_board()
    real, fake, other = board.pads
    assert physical_lands(board) == [real, other]
    assert pad_copper_polygon(fake) is pad_drill_polygon(fake) is None
    out = gate(board)
    assert out["verdict"] == "conditional"
    assert out["summary"]["unresolved_pad_records"] == 1
    assert out["summary"]["pads_checked"] == 2
    assert out["unresolved_pads"] == [{"pad": "J1.2", "net": "GND"}]
    assert any(row["item"] == "pad_geometry" for row in out["skipped"])
    assert out["findings"] == gate(replace(board, pads=[real, other]))["findings"]
    unsafe = gate(replace(board, pads=[real, fake, replace(other, x_mm=5.6)]))
    assert not unsafe["ok"] and unsafe["summary"]["errors"]
    assert not any("GND" in row.get("nets", ()) for row in unsafe["findings"])


def test_declared_pad_distances_and_body_limits_require_physical_geometry():
    report = run_assertions(
        _partial_board(),
        intent=None,
        review=dict(
            services=[
                {"from": "J1.2", "to": "U1.1", "max_distance_mm": 5},
                {"from": "J1.1", "to": "U1.1", "max_distance_mm": 1},
            ],
            edges=[dict(ref="J1", edge="left", max_inset_mm=10)],
            rows=[dict(refs=["J1", "U1"], axis="x", tolerance_mm=1)],
        ),
    )
    assert Counter(f["code"] for f in report["findings"]) == {"R005": 3, "R003": 1}
    service = next(f for f in report["findings"] if f["code"] == "R003")
    assert service["metrics"]["distance_mm"] == pytest.approx(2)


@pytest.mark.integration
@pytest.mark.watermark
@pytest.mark.parametrize("action", ["pads", "dfm"])
def test_selected_board_is_identical_in_cli_and_mcp_and_cannot_be_rebound(tmp_path, capsys, action):
    from conftest import assert_seal_valid

    client = McpSyncTestClient()
    board = str(_multiboard(tmp_path, "directory"))
    name = "ci_" + action
    unselected, _ = _rpc(client, name, board_path=board)
    assert not unselected["ok"] and "pcb_index" in unselected["message"]
    assert main(["ci", action, board, "--summary"]) == 2
    assert not json.loads(capsys.readouterr().out)["runnable"]
    selected, _ = _rpc(client, "board_inspect", board_path=board, pcb_index=2)
    ref = selected["board_ref"]
    args = ["ci", action, board, "--pcb-index", "2"]
    code = main(args)
    full_cli = json.loads(capsys.readouterr().out)
    assert main([*args, "--summary"]) == code
    summary = json.loads(capsys.readouterr().out)
    full_mcp, _ = _rpc(client, name, board_ref=ref, response_detail="full")
    by_path, _ = _rpc(client, name, board_path=board, pcb_index=2, response_detail="full")
    for out in (full_cli, summary, full_mcp, by_path):
        assert_seal_valid(out)
        assert out["board_name"] == "Second" and out["pcb_index"] == 2
        assert not out["board_modified_on_disk"]
        assert out["summary"]["errors"] == full_cli["summary"]["errors"]
        assert out["verdict"] == full_cli["verdict"]
    assert full_mcp["findings"] == full_cli["findings"] == by_path["findings"]
    assert summary["finding_count"] == len(full_cli["findings"])
    assert _rpc(client, name, board_ref=ref, pcb_index=1)[0]["error_code"] == "HANDLE_CONFLICT"
    assert (
        _rpc(client, name, board_ref=ref, board_path=str(tmp_path / "other.eprj3"))[0]["error_code"]
        == "HANDLE_CONFLICT"
    )
    source = tmp_path / "set.eprj3" / "PCB" / "next.epcb2"
    source.write_bytes(source.read_bytes().replace(b"Second", b"Sended"))
    assert _rpc(client, "board_inspect", board_ref=ref)[0]["error_code"] == "HANDLE_CONFLICT"


@pytest.mark.integration
@pytest.mark.parametrize("action", ["pads", "dfm"])
def test_demo_device_footprints_are_included_in_gate_counts(action):
    from _demo_board_helpers import board_pad_count

    client = McpSyncTestClient()
    result, _ = _rpc(client, "ci_" + action, board_path=str(demo_board_path()))
    assert result["summary"]["pads_checked"] == board_pad_count()
    assert result.get("unresolved_pad_count", 0) == 0


@pytest.mark.integration
@pytest.mark.watermark
@pytest.mark.parametrize("action", ["pads", "dfm"])
def test_failed_gate_keeps_verdict_counts_and_indexed_evidence(capsys, monkeypatch, action):
    from dataclasses import replace

    from _demo_board_helpers import board_pad_count, find_header_connectors
    from conftest import assert_seal_valid

    assemble = jlc_eprj3._assemble_board

    def without_device_footprints(state, *args, **kwargs):
        for attrs in state._device_attrs.values():
            attrs.pop("Footprint", None)
        assembled = assemble(state, *args, **kwargs)
        if not any(p.is_placeholder for p in assembled.pads):
            target_ref = find_header_connectors(assembled)[0].refdes
            assembled = replace(
                assembled,
                pads=[
                    replace(p, is_placeholder=True) if p.refdes == target_ref else p
                    for p in assembled.pads
                ],
            )
        return assembled

    monkeypatch.setattr(jlc_eprj3, "_assemble_board", without_device_footprints)
    board = str(demo_board_path())
    name = "ci_" + action
    client = McpSyncTestClient(runtime=McpRuntimeContext(max_inline_chars=2048))
    full, _ = _rpc(client, name, board_path=board, response_detail="full")
    assert not full["ok"] and full["verdict"] == "fail"
    assert_seal_valid(full)
    expected_total_pads = board_pad_count()
    unresolved_count = len(full["unresolved_pads"])
    assert unresolved_count > 0
    expected_checked = expected_total_pads - unresolved_count
    assert full["summary"]["pads_checked"] == expected_checked

    short, cached = _rpc(client, name, resolve_spill=False, board_path=board)
    assert len(cached.encode()) <= 4096 and short["truncated"] is True
    assert not short["ok"] and short["summary"]["verdict"] == "fail"
    assert short["summary"]["summary"]["errors"] == full["summary"]["errors"]
    assert short["summary"]["summary"]["pads_checked"] == expected_checked
    uri = short["artifact_uri"]
    assert uri.startswith("eprjphys://artifacts/a_")

    first_finding = client.read_resource_json(f"{uri}/slice/findings/0")
    assert first_finding == full["findings"][0]
    missing = client.read_resource_json(f"{uri}/slice/unresolved_pads")
    assert missing["value"] == full["unresolved_pads"]

    assert main(["ci", action, board, "--summary"]) == 1
    cli = json.loads(capsys.readouterr().out)
    assert cli["summary"]["errors"] == full["summary"]["errors"]
    assert cli["summary"]["pads_checked"] == expected_checked
    assert cli["by_code"] == Counter(f["code"] for f in full["findings"])


def test_ci_preserves_real_copper_and_locations_even_with_missing_pads(monkeypatch, tmp_path):
    board = _partial_board()
    board.pads[-1] = replace(board.pads[-1], x_mm=5.6)
    monkeypatch.setattr(ci_runner, "load_board", lambda _: board)
    path = demo_board_path()
    cfg = default_manifest(path.name)
    cfg.gates.enable_padcheck = True
    cfg.gates.enable_dfm_precheck = True
    cfg.targets["pr-fast"].stages = ["constraints"]
    result = ci_runner.run_ci_pipeline(path, manifest=cfg, out_dir=tmp_path / "ci")
    metrics = result["metrics"]
    assert metrics["padcheck_unresolved_pad_records"] == metrics["dfm_unresolved_pad_records"] == 1
    for rule in ("PADCHECK_SHORT", "D001"):
        row = next(r for r in result["findings"] if r["rule_id"] == rule)
        assert set(row["net"].split(",")) == {"VDD", "SIGNAL"}
        assert set(row["refdes"].split(",")) == {"J1", "U1"}
        assert 5 < row["x_mm"] < 6
        assert 4 < row["y_mm"] < 6
    assert result["source_integrity_verified"]


def test_controlled_route_source_selects_one_document_and_never_merges_boards(tmp_path):
    from eprjphys.services.route_dispatch import route_source

    archive = _multiboard(tmp_path, "archive")
    with pytest.raises(ValueError, match="Multiple PCB"):
        route_source(archive)
    first, first_uuid = route_source(archive, 1)
    second, second_uuid = route_source(archive, 2)
    assert (first_uuid, second_uuid) == ("pcb_int", "pcb_two")
    assert first.traces != second.traces


def _make_dual_board_gate_fixture(tmp_path: Path) -> Path:
    """Create a 2-PCB .eprj3 project where PCB #1 ('First') is compliant and PCB #2 ('Second')
    violates placement spacing (~50.0 mm vs ~1.0 mm) and net assignment.
    (EasyEDA .epcb2 coordinates are in mil: 1 unit = 0.0254 mm.)
    """
    source = _write_mini_eprj3(tmp_path / "dual_gates.eprj3")
    base = (source / "PCB" / "board.epcb2").read_text(encoding="utf-8")

    # PCB #1 ("First"): J1 at x=100 (2.54 mm), U1 at x=159 (4.04 mm -> ~1.50 mm apart),
    # both on +3V3, outline 1200x600 (30.48 x 15.24 mm)
    first = (
        base.replace("mcp_cli_int_board", "First")
        .replace(
            '"id":"c_u1"}||{"layerId":1,"x":1000,"y":300',
            '"id":"c_u1"}||{"layerId":1,"x":159,"y":300',
        )
        .replace('"endX":1000,"endY":300', '"endX":159,"endY":300')
    )

    # PCB #2 ("Second"): J1 at x=100 (2.54 mm), U1 at x=2069 (52.55 mm -> ~50.01 mm apart),
    # U1.1 on GND (breaks +3V3), outline 2500x600 (63.5 x 15.24 mm)
    second = (
        base.replace("mcp_cli_int_board", "Second")
        .replace("pcb_int", "pcb_two")
        .replace('"path":["R",0,600,1200,600,0,0]', '"path":["R",0,600,2500,600,0,0]')
        .replace(
            '"id":"c_u1"}||{"layerId":1,"x":1000,"y":300',
            '"id":"c_u1"}||{"layerId":1,"x":2069,"y":300',
        )
        .replace('"endX":1000,"endY":300', '"endX":2069,"endY":300')
        .replace(
            '{"type":"PAD_NET","ticket":61,"id":"[\\"PAD_NET\\",\\"c_u1\\",\\"1\\",\\"p1\\"]"}||'
            '{"padNet":"+3V3"}|',
            '{"type":"PAD_NET","ticket":61,"id":"[\\"PAD_NET\\",\\"c_u1\\",\\"1\\",\\"p1\\"]"}||'
            '{"padNet":"GND"}|',
        )
    )

    (source / "PCB" / "board.epcb2").write_text(first, encoding="utf-8")
    (source / "PCB" / "second.epcb2").write_text(second, encoding="utf-8")

    # Minimal schematic sheet connecting J1.1 and U1.1 on +3V3 so electrical gate passes
    # on PCB #1 ("First") and detects pin-net mismatch (E006 / NET_MISMATCH) on PCB #2 ("Second").
    sym_dir = source / "SYMBOL"
    sheet_dir = source / "SHEET"
    sym_dir.mkdir(parents=True, exist_ok=True)
    sheet_dir.mkdir(parents=True, exist_ok=True)
    (sym_dir / "pin1.esym2").write_text(
        "\n".join(
            [
                '{"type":"DOCHEAD","ticket":1}||{"docType":"SYMBOL","uuid":"SYM_1P"}|',
                '{"type":"PART","ticket":2,"id":"SYM_1P.1"}||{"title":"SYM_1P"}|',
                '{"type":"PIN","ticket":3,"id":"p1"}||'
                '{"partId":"SYM_1P.1","x":0,"y":0,"length":5,"rotation":0,"electric":5}|',
                '{"type":"ATTR","ticket":4,"id":"a1"}||'
                '{"partId":"SYM_1P.1","parentId":"p1","key":"Pin Number","value":"1"}|',
                '{"type":"ATTR","ticket":5,"id":"a2"}||'
                '{"partId":"SYM_1P.1","parentId":"p1","key":"Name","value":"VDD"}|',
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    (sheet_dir / "main.esch2").write_text(
        "\n".join(
            [
                '{"type":"DOCHEAD","ticket":1}||{"docType":"SCH_PAGE","uuid":"pg1"}|',
                '{"type":"META","ticket":2,"id":"m1"}||{"title":"Main"}|',
                '{"type":"COMPONENT","ticket":3,"id":"sc_j1"}||'
                '{"partId":"SYM_1P.1","x":100,"y":100,"rotation":0}|',
                '{"type":"ATTR","ticket":4,"id":"sa1"}||'
                '{"parentId":"sc_j1","key":"Designator","value":"J1"}|',
                '{"type":"COMPONENT","ticket":5,"id":"sc_u1"}||'
                '{"partId":"SYM_1P.1","x":200,"y":100,"rotation":0}|',
                '{"type":"ATTR","ticket":6,"id":"sa2"}||'
                '{"parentId":"sc_u1","key":"Designator","value":"U1"}|',
                '{"type":"WIRE","ticket":7,"id":"sw1"}||'
                '{"dots":[100,100,200,100],"net":"+3V3"}|',
            ]
        )
        + "\n",
        encoding="utf-8",
    )
    return source


def _write_collision_test_obj(
    path: Path, boxes: list[tuple[str, float, float, float, float, float, float]]
) -> Path:
    """Write a minimal OBJ mesh from axis-aligned boxes (name, x0, y0, z0, x1, y1, z1)."""
    lines: list[str] = []
    v_offset = 0
    for name, x0, y0, z0, x1, y1, z1 in boxes:
        lines.append(f"o {name}")
        verts = [
            (x0, y0, z0),
            (x1, y0, z0),
            (x1, y1, z0),
            (x0, y1, z0),
            (x0, y0, z1),
            (x1, y0, z1),
            (x1, y1, z1),
            (x0, y1, z1),
        ]
        lines.extend(f"v {x:.3f} {y:.3f} {z:.3f}" for x, y, z in verts)
        faces = [
            (1, 2, 3, 4),
            (5, 6, 7, 8),
            (1, 2, 6, 5),
            (2, 3, 7, 6),
            (3, 4, 8, 7),
            (4, 1, 5, 8),
        ]
        lines.extend(
            f"f {a + v_offset} {b + v_offset} {c + v_offset} {d + v_offset}"
            for a, b, c, d in faces
        )
        v_offset += 8
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def test_gate_service_propagates_pcb_index_and_preserves_board_ref_metadata(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from eprjphys.services import gate_service

    project = _make_dual_board_gate_fixture(tmp_path)
    runtime = McpRuntimeContext()
    ref_pcb1 = runtime.mint_board_ref(project, pcb_index=1, board_name="First")
    ref_pcb2 = runtime.mint_board_ref(project, pcb_index=2, board_name="Second")

    # 1) run_gate_assertions: First (~1.0 mm) passes, Second (~50.0 mm) fails 2.0 mm limit
    review = {"services": [{"from": "J1.1", "to": "U1.1", "max_distance_mm": 2.0}]}
    res_a1 = gate_service.run_gate_assertions(
        board_ref=ref_pcb1, placement_review=review, runtime=runtime
    )
    res_a2 = gate_service.run_gate_assertions(
        board_ref=ref_pcb2, placement_review=review, runtime=runtime
    )
    assert res_a1["passed"] is True
    assert res_a2["passed"] is False
    assert any(f["code"] == "R003" for f in res_a2["findings"])
    assert runtime.resolve_board_ref(ref_pcb2).payload["board_name"] == "Second"
    assert runtime.resolve_board_ref(ref_pcb2).payload["pcb_index"] == 2

    # Direct pcb_index=2 without board_ref also evaluates Second
    res_a2_idx = gate_service.run_gate_assertions(
        board_path=project, pcb_index=2, placement_review=review
    )
    assert res_a2_idx["passed"] is False

    # 2) run_gate_collision: loads Second, passes board.name="Second" to 3D OBJ exporter,
    #    and preserves ref_pcb2 metadata. OBJ places J1 & U1 at First's coordinates (25.4, 26.4),
    #    so First maps both components cleanly while Second (U1 at 75.4 mm) reports NO_3D_MODEL.
    exported_names: list[str | None] = []
    obj_file = _write_collision_test_obj(
        tmp_path / "bodies.obj",
        [
            ("BOARD", 0.0, 0.0, 0.0, 30.48, 15.24, 1.6),
            ("J1", 2.24, 7.32, 1.6, 2.84, 7.92, 3.0),
            ("U1", 3.74, 7.32, 1.6, 4.34, 7.92, 3.0),
        ],
    )

    def _fake_export(self, project_path: Path, board_name: str | None, out_file: Path):
        exported_names.append(board_name)
        return {"out_path": str(obj_file)}

    monkeypatch.setattr(gate_service.LcedaCliClient, "export_3d_component_obj", _fake_export)
    res_c1 = gate_service.run_gate_collision(
        board_ref=ref_pcb1, strict=True, refresh_3d=True, runtime=runtime
    )
    res_c2 = gate_service.run_gate_collision(
        board_ref=ref_pcb2, strict=True, refresh_3d=True, runtime=runtime
    )
    assert exported_names == ["First", "Second"]
    assert res_c1["passed"] is True
    assert res_c2["passed"] is False
    assert any(f["code"] == "NO_3D_MODEL" for f in res_c2["findings"])
    assert runtime.resolve_board_ref(ref_pcb2).payload["board_name"] == "Second"

    # 3) run_gate_electrical: evaluates Second's pad nets (U1.1 is GND on Second, +3V3 on First)
    res_e1 = gate_service.run_gate_electrical(board_ref=ref_pcb1, runtime=runtime)
    res_e2 = gate_service.run_gate_electrical(board_ref=ref_pcb2, runtime=runtime)
    assert res_e1["passed"] is True
    assert res_e2["passed"] is False
    assert any(f["code"] in {"E006", "NET_MISMATCH"} for f in res_e2["findings"])
    assert runtime.resolve_board_ref(ref_pcb2).payload["board_name"] == "Second"

    # 4) run_ci_signoff: forwards pcb_index into run_ci_pipeline and preserves ref_pcb2 board_name
    manifest_yaml = tmp_path / "eprjphys.yaml"
    manifest_yaml.write_text(
        "version: 1\n"
        "project:\n"
        "  name: dual_gates\n"
        f"  board: {project.as_posix()}\n"
        "constraints:\n"
        "  placement_review:\n"
        "    services:\n"
        "      - from: J1.1\n"
        "        to: U1.1\n"
        "        max_distance_mm: 2.0\n"
        "targets:\n"
        "  pr-fast:\n"
        "    stages: [integrity, constraints]\n",
        encoding="utf-8",
    )
    res_s1 = gate_service.run_ci_signoff(
        board_ref=ref_pcb1, manifest_path=manifest_yaml, target="pr-fast", runtime=runtime
    )
    res_s2 = gate_service.run_ci_signoff(
        board_ref=ref_pcb2, manifest_path=manifest_yaml, target="pr-fast", runtime=runtime
    )
    assert res_s1["passed"] is True
    assert res_s1["exit_code"] == 0
    assert res_s2["passed"] is False
    assert res_s2["exit_code"] == 1
    assert runtime.resolve_board_ref(ref_pcb2).payload["board_name"] == "Second"
    assert runtime.resolve_board_ref(ref_pcb2).payload["pcb_index"] == 2


def test_cli_gates_propagate_pcb_index_and_reject_out_of_bounds(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from eprjphys.services import gate_service

    project = _make_dual_board_gate_fixture(tmp_path)
    design_file = tmp_path / "design.json"
    design_file.write_text(
        json.dumps(
            {
                "nets": {"+3V3": ["J1.1", "U1.1"]},
                "pcb": {
                    "review": {
                        "services": [{"from": "J1.1", "to": "U1.1", "max_distance_mm": 2.0}]
                    }
                },
            }
        ),
        encoding="utf-8",
    )
    obj_file = _write_collision_test_obj(
        tmp_path / "bodies.obj",
        [
            ("BOARD", 0.0, 0.0, 0.0, 30.48, 15.24, 1.6),
            ("J1", 2.24, 7.32, 1.6, 2.84, 7.92, 3.0),
            ("U1", 3.74, 7.32, 1.6, 4.34, 7.92, 3.0),
        ],
    )

    # CLI assertions: PCB #1 passes (0), PCB #2 fails (1)
    assert (
        main(["ci", "assertions", str(project), "--design", str(design_file), "--pcb-index", "1"])
        == 0
    )
    a1_out = json.loads(capsys.readouterr().out)
    assert a1_out["ok"] is True

    assert (
        main(["ci", "assertions", str(project), "--design", str(design_file), "--pcb-index", "2"])
        == 1
    )
    a2_out = json.loads(capsys.readouterr().out)
    assert a2_out["ok"] is False
    assert any(f["code"] == "R003" for f in a2_out["findings"])

    # CLI collision: PCB #1 passes (0), PCB #2 fails (1) on NO_3D_MODEL
    col_cmd = ["ci", "collision", str(project), "--obj", str(obj_file), "--strict", "--pcb-index"]
    assert main([*col_cmd, "1"]) == 0
    c1_out = json.loads(capsys.readouterr().out)
    assert c1_out["ok"] is True

    assert main([*col_cmd, "2"]) == 1
    c2_out = json.loads(capsys.readouterr().out)
    assert c2_out["ok"] is False
    assert any(f["code"] == "NO_3D_MODEL" for f in c2_out["findings"])

    # CLI electrical: PCB #1 passes (0), PCB #2 fails (1) on pin-net parity mismatch
    assert main(["ci", "electrical", str(project), "--pcb-index", "1"]) == 0
    e1_out = json.loads(capsys.readouterr().out)
    assert e1_out["ok"] is True

    assert main(["ci", "electrical", str(project), "--pcb-index", "2"]) == 1
    e2_out = json.loads(capsys.readouterr().out)
    assert e2_out["ok"] is False
    assert any(f["code"] in {"E006", "NET_MISMATCH"} for f in e2_out["findings"])

    # Out-of-bounds pcb_index must fail explicitly across all 3 CLI subcommands and 4 services
    for subcmd, extra in (
        ("collision", ["--obj", str(obj_file)]),
        ("assertions", ["--design", str(design_file)]),
        ("electrical", ["--design", str(design_file)]),
    ):
        for bad_idx in ("0", "99"):
            assert main(["ci", subcmd, str(project), *extra, "--pcb-index", bad_idx]) == 2
            err_out = json.loads(capsys.readouterr().out)
            assert err_out["runnable"] is False
            assert "pcb_index" in json.dumps(err_out)

    for bad_idx in (0, 99):
        with pytest.raises(ValueError, match="pcb_index"):
            gate_service.run_gate_assertions(board_path=project, pcb_index=bad_idx)
        with pytest.raises(ValueError, match="pcb_index"):
            gate_service.run_gate_collision(
                board_path=project, obj_path=str(obj_file), pcb_index=bad_idx
            )
        with pytest.raises(ValueError, match="pcb_index"):
            gate_service.run_gate_electrical(board_path=project, pcb_index=bad_idx)
        with pytest.raises(ValueError, match="pcb_index"):
            gate_service.run_ci_signoff(board_path=project, pcb_index=bad_idx)


def test_cli_assertions_not_runnable_without_declarations(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from eprjphys.cli.main import main
    from eprjphys.core.gate_findings import EXIT_NOT_RUNNABLE

    project = _make_dual_board_gate_fixture(tmp_path)
    code = main(["ci", "assertions", str(project), "--pcb-index", "1"])
    assert code == EXIT_NOT_RUNNABLE
    out = json.loads(capsys.readouterr().out)
    assert out["runnable"] is False
    assert out["ok"] is False
    assert out["passed"] is False
    assert out["verdict"] == "not_runnable"

