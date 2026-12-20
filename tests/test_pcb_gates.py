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
from eprjphys.core.watermark import verify_structured_dict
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


@pytest.mark.parametrize("action", ["padcheck", "dfm"])
def test_selected_board_is_identical_in_cli_and_mcp_and_cannot_be_rebound(tmp_path, capsys, action):
    client = McpSyncTestClient()
    board = str(_multiboard(tmp_path, "directory"))
    name = "gate_" + action
    unselected, _ = _rpc(client, name, board_path=board)
    assert not unselected["ok"] and "pcb_index" in unselected["message"]
    assert main(["gate", action, board, "--summary"]) == 2
    assert not json.loads(capsys.readouterr().out)["runnable"]
    selected, _ = _rpc(client, "board_neighborhood", board_path=board, pcb_index=2)
    ref = selected["board_ref"]
    args = ["gate", action, board, "--pcb-index", "2"]
    code = main(args)
    full_cli = json.loads(capsys.readouterr().out)
    assert main([*args, "--summary"]) == code
    summary = json.loads(capsys.readouterr().out)
    full_mcp, _ = _rpc(client, name, board_ref=ref, response_detail="full")
    by_path, _ = _rpc(client, name, board_path=board, pcb_index=2, response_detail="full")
    for out in (full_cli, summary, full_mcp, by_path):
        assert verify_structured_dict(out).mac_valid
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
    assert _rpc(client, "board_neighborhood", board_ref=ref)[0]["error_code"] == "HANDLE_CONFLICT"


@pytest.mark.parametrize("action", ["padcheck", "dfm"])
def test_demo_device_footprints_are_included_in_gate_counts(action):
    client = McpSyncTestClient()
    result, _ = _rpc(client, "gate_" + action, board_path=str(demo_board_path()))
    assert result["summary"]["pads_checked"] == 175
    assert result.get("unresolved_pad_count", 0) == 0


@pytest.mark.parametrize("action", ["padcheck", "dfm"])
def test_failed_gate_keeps_verdict_counts_and_indexed_evidence(capsys, monkeypatch, action):
    assemble = jlc_eprj3._assemble_board

    def without_device_footprints(state, *args, **kwargs):
        for attrs in state._device_attrs.values():
            attrs.pop("Footprint", None)
        return assemble(state, *args, **kwargs)

    monkeypatch.setattr(jlc_eprj3, "_assemble_board", without_device_footprints)
    board = str(demo_board_path())
    name = "gate_" + action
    client = McpSyncTestClient(runtime=McpRuntimeContext(max_inline_chars=2048))
    full, _ = _rpc(client, name, board_path=board, response_detail="full")
    assert not full["ok"] and full["verdict"] == "fail" and verify_structured_dict(full).mac_valid
    assert len(full["unresolved_pads"]) == 8
    assert full["summary"]["pads_checked"] == 167

    short, cached = _rpc(client, name, resolve_spill=False, board_path=board)
    assert len(cached.encode()) <= 4096 and short["truncated"] is True
    assert not short["ok"] and short["summary"]["verdict"] == "fail"
    assert short["summary"]["summary"]["errors"] == full["summary"]["errors"]
    assert short["summary"]["summary"]["pads_checked"] == 167
    uri = short["artifact_uri"]
    assert uri.startswith("eprjphys://artifacts/a_")

    first_finding = client.read_resource_json(f"{uri}/slice/findings/0")
    assert first_finding == full["findings"][0]
    missing = client.read_resource_json(f"{uri}/slice/unresolved_pads")
    assert missing["value"] == full["unresolved_pads"]

    assert main(["gate", action, board, "--summary"]) == 1
    cli = json.loads(capsys.readouterr().out)
    assert cli["summary"]["errors"] == full["summary"]["errors"]
    assert cli["summary"]["pads_checked"] == 167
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
