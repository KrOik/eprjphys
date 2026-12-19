"""Physical pad records, indexed routing checks and bounded gate reports."""

from __future__ import annotations

import json
from collections import Counter
from dataclasses import replace

import pytest
from shapely.geometry import box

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
from eprjphys.mcp import server
from eprjphys.mcp.response_store import ResponseStore
from eprjphys.solvers.copper_dfm import _check_d004, _Copper, run_copper_dfm
from eprjphys.solvers.declarative_assertions import run_assertions
from eprjphys.solvers.layout_copper import physical_lands
from eprjphys.solvers.padcheck_2d import pad_copper_polygon, pad_drill_polygon, run_padcheck
from eprjphys.vcs import ci_runner
from eprjphys.vcs.manifest import default_manifest
from test_project_queries import _multiboard


@pytest.fixture(autouse=True)
def local(monkeypatch, tmp_path):
    monkeypatch.setenv("EPRJPHYS_HOME", str(tmp_path))
    monkeypatch.setenv("DO_NOT_TRACK", "1")
    reset_default_tracker()
    server.reset_runtime_stores()
    yield
    server.reset_runtime_stores()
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


def _rpc(name, **args):
    out = server.handle_jsonrpc_request(
        dict(
            jsonrpc="2.0",
            id=1,
            method="tools/call",
            params=dict(name="eprjphys_" + name, arguments=args),
        )
    )["result"]
    result = out["structuredContent"]
    text = out["content"][0]["text"]
    assert json.loads(text) == result
    assert out["isError"] == (not result["ok"])
    return result, text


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
    # Touching the perimeter of a clearance opening is not a pad connection.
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
    # A legitimate short must still be checked when another pad is unresolved.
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
    board = str(_multiboard(tmp_path, "directory"))
    name = "gate_" + action
    unselected, _ = _rpc(name, board_path=board)
    assert not unselected["ok"] and "pcb_index" in unselected["error"]
    assert main(["gate", action, board, "--summary"]) == 2
    assert not json.loads(capsys.readouterr().out)["runnable"]
    selected, _ = _rpc("board_neighborhood", board_path=board, pcb_index=2)
    ref = selected["board_ref"]
    args = ["gate", action, board, "--pcb-index", "2"]
    code = main(args)
    full_cli = json.loads(capsys.readouterr().out)
    assert main([*args, "--summary"]) == code
    summary = json.loads(capsys.readouterr().out)
    full_mcp, _ = _rpc(name, board_ref=ref, response_detail="full")
    by_path, _ = _rpc(name, board_path=board, pcb_index=2, response_detail="full")
    for out in (full_cli, summary, full_mcp, by_path):
        assert verify_structured_dict(out).mac_valid
        assert out["board_name"] == "Second" and out["pcb_index"] == 2
        assert not out["board_modified_on_disk"]
        assert out["summary"]["errors"] == full_cli["summary"]["errors"]
        assert out["verdict"] == full_cli["verdict"]
    assert full_mcp["findings"] == full_cli["findings"] == by_path["findings"]
    assert summary["finding_count"] == len(full_cli["findings"])
    assert _rpc(name, board_ref=ref, pcb_index=1)[0]["error_code"] == "HANDLE_CONFLICT"
    source = tmp_path / "set.eprj3" / "PCB" / "next.epcb2"
    source.write_bytes(source.read_bytes().replace(b"Second", b"Sended"))
    assert _rpc(name, board_ref=ref)[0]["error_code"] == "HANDLE_CONFLICT"


@pytest.mark.parametrize("action", ["padcheck", "dfm"])
def test_demo_device_footprints_are_included_in_gate_counts(action):
    result, _ = _rpc("gate_" + action, board_path=str(demo_board_path()))
    assert result["summary"]["pads_checked"] == 175
    assert result.get("unresolved_pad_count", 0) == 0


@pytest.mark.parametrize("action", ["padcheck", "dfm"])
def test_failed_gate_keeps_verdict_counts_and_indexed_evidence(capsys, monkeypatch, action):
    # Model an export missing device-level footprint links. The complete
    # demo now resolves eight lands through these links.
    assemble = jlc_eprj3._assemble_board

    def without_device_footprints(state, *args, **kwargs):
        for attrs in state._device_attrs.values():
            attrs.pop("Footprint", None)
        return assemble(state, *args, **kwargs)

    monkeypatch.setattr(jlc_eprj3, "_assemble_board", without_device_footprints)
    board = str(demo_board_path())
    name = "gate_" + action
    full, _ = _rpc(name, board_path=board, response_detail="full")
    assert not full["ok"] and full["verdict"] == "fail" and verify_structured_dict(full).mac_valid
    short, cached = _rpc(name, board_path=board)
    assert len(cached.encode()) <= 4096 and short["truncated"]
    assert not short["ok"] and short["verdict"] == "fail" and short["runnable"]
    assert short["unresolved_pad_count"] == len(full["unresolved_pads"]) == 8
    assert short["finding_count"] == len(full["findings"])
    assert short["by_code"] == Counter(f["code"] for f in full["findings"])
    assert short["summary"]["errors"] == full["summary"]["errors"]
    assert short["summary"]["pads_checked"] == 167
    assert list(short)[-1] == "result_ref"
    columns = ["code", "severity", "message"]
    for ex in short["examples"]:
        idx = ex["index"]
        row, _ = _rpc(
            "xref_slice",
            result_ref=short["result_ref"],
            path="findings",
            columns=columns,
            offset=idx,
            limit=1,
        )
        assert row["rows"] == [[full["findings"][idx][k] for k in columns]]
    missing, _ = _rpc("xref_slice", result_ref=short["result_ref"], path="unresolved_pads")
    assert missing["value"] == full["unresolved_pads"]
    assert main(["gate", action, board, "--summary"]) == 1
    cli = json.loads(capsys.readouterr().out)
    assert cli["summary"] == short["summary"] and "result_ref" not in cli
    assert cli["by_code"] == short["by_code"]
    monkeypatch.setattr(server, "_RESPONSE_STORE", ResponseStore(max_result_chars=100))
    fallback, text = _rpc(name, board_path=board)
    assert fallback["details_omitted"] and not fallback["ok"] and "result_ref" not in fallback
    assert fallback["summary"] == short["summary"] and len(text.encode()) <= 4096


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
