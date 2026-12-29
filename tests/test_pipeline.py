"""Unit and integration tests for the unified `eprjphys.pipeline` orchestration layer."""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path
from typing import Any

from eprjphys.adapters.base import DrcIssue, DrcReport
from eprjphys.adapters.lceda_cli import LcedaCliClient
from eprjphys.core.ir import (
    BoardGeometry,
    BoardOutline,
    CopperPolygon,
    NetInfo,
    Pad,
    StackupLayer,
    TraceSegment,
    Via,
)
from eprjphys.core.units import oz_to_m
from eprjphys.patching.models import AdditivePatch
from eprjphys.pipeline import (
    BoardGeometryCache,
    apply_patches_transactionally,
    build_before_after_comparison,
    compute_geometry_hash,
    generate_patches_for_bundle,
    inject_virtual_vias,
    inspect_rail_roles,
    intent_from_dict,
    intent_to_dict,
    invalidate_board_cache,
    load_board_cached,
    load_or_draft_intent,
    render_comparison_html,
    run_board_analysis,
    run_patch,
    run_recheck,
    run_what_if,
    save_intent,
    scan_all_rails,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
MINI_4LAYER = REPO_ROOT / "tests" / "fixtures" / "public" / "mini_4layer.eprj3"


def _make_two_rail_board() -> BoardGeometry:
    """Synthetic 2-layer board with two power rails (+3V3, +5V0) and GND return plane."""
    stackup = [
        StackupLayer(name="TopLayer", index=0, kind="copper", thickness_m=oz_to_m(1.0)),
        StackupLayer(name="Core", index=1, kind="dielectric", thickness_m=1.5e-3, material="FR4"),
        StackupLayer(name="BottomLayer", index=2, kind="copper", thickness_m=oz_to_m(1.0)),
    ]
    nets = {
        "+3V3": NetInfo(name="+3V3", is_power=True),
        "+5V0": NetInfo(name="+5V0", is_power=True),
        "GND": NetInfo(name="GND", is_ground=True),
    }
    outline = BoardOutline(exterior_mm=((0.0, 0.0), (40.0, 0.0), (40.0, 20.0), (0.0, 20.0)))
    # +3V3: narrow trace through 1 via from TopLayer to BottomLayer -> high IR drop + via load
    # +5V0: wide trace on TopLayer -> low IR drop
    # GND: solid polygon on BottomLayer connecting J1, U1, U2
    traces = [
        TraceSegment(
            net="+3V3", layer="TopLayer", start_mm=(4.0, 6.0), end_mm=(20.0, 6.0), width_mm=0.5
        ),
        TraceSegment(
            net="+3V3", layer="BottomLayer", start_mm=(20.0, 6.0), end_mm=(36.0, 6.0), width_mm=0.5
        ),
        TraceSegment(
            net="+5V0", layer="TopLayer", start_mm=(4.0, 14.0), end_mm=(36.0, 14.0), width_mm=3.0
        ),
    ]
    vias = [
        Via(
            net="+3V3",
            x_mm=20.0,
            y_mm=6.0,
            drill_mm=0.25,
            pad_mm=0.55,
            start_layer="TopLayer",
            end_layer="BottomLayer",
        ),
        Via(
            net="GND",
            x_mm=4.0,
            y_mm=2.0,
            drill_mm=0.3,
            pad_mm=0.6,
            start_layer="TopLayer",
            end_layer="BottomLayer",
        ),
        Via(
            net="GND",
            x_mm=36.0,
            y_mm=2.0,
            drill_mm=0.3,
            pad_mm=0.6,
            start_layer="TopLayer",
            end_layer="BottomLayer",
        ),
    ]
    polygons = [
        CopperPolygon(
            net="GND",
            layer="BottomLayer",
            exterior_mm=((1.0, 1.0), (39.0, 1.0), (39.0, 4.0), (1.0, 4.0)),
        ),
        CopperPolygon(
            net="+3V3",
            layer="TopLayer",
            exterior_mm=((18.0, 4.5), (22.0, 4.5), (22.0, 7.5), (18.0, 7.5)),
        ),
        CopperPolygon(
            net="+3V3",
            layer="BottomLayer",
            exterior_mm=((18.0, 4.5), (22.0, 4.5), (22.0, 7.5), (18.0, 7.5)),
        ),
    ]
    pads = [
        Pad(
            refdes="J1",
            pin="1",
            net="+3V3",
            layer="TopLayer",
            x_mm=4.0,
            y_mm=6.0,
            width_mm=1.2,
            height_mm=1.2,
        ),
        Pad(
            refdes="R1",
            pin="1",
            net="+3V3",
            layer="BottomLayer",
            x_mm=30.0,
            y_mm=6.0,
            width_mm=1.2,
            height_mm=1.2,
        ),
        Pad(
            refdes="R2",
            pin="1",
            net="+3V3",
            layer="BottomLayer",
            x_mm=36.0,
            y_mm=6.0,
            width_mm=1.2,
            height_mm=1.2,
        ),
        Pad(
            refdes="J1",
            pin="2",
            net="+5V0",
            layer="TopLayer",
            x_mm=4.0,
            y_mm=14.0,
            width_mm=1.5,
            height_mm=1.5,
        ),
        Pad(
            refdes="R1",
            pin="2",
            net="+5V0",
            layer="TopLayer",
            x_mm=36.0,
            y_mm=14.0,
            width_mm=1.5,
            height_mm=1.5,
        ),
        Pad(
            refdes="J1",
            pin="3",
            net="GND",
            layer="BottomLayer",
            x_mm=4.0,
            y_mm=2.0,
            width_mm=1.5,
            height_mm=1.5,
        ),
        Pad(
            refdes="R1",
            pin="3",
            net="GND",
            layer="BottomLayer",
            x_mm=30.0,
            y_mm=2.0,
            width_mm=1.5,
            height_mm=1.5,
        ),
        Pad(
            refdes="R2",
            pin="3",
            net="GND",
            layer="BottomLayer",
            x_mm=36.0,
            y_mm=2.0,
            width_mm=1.5,
            height_mm=1.5,
        ),
    ]
    return BoardGeometry(
        name="synthetic_two_rail",
        stackup=stackup,
        nets=nets,
        polygons=polygons,
        traces=traces,
        vias=vias,
        pads=pads,
        outline=outline,
    )


def _write_minimal_epcb2(epcb2_path: Path) -> Path:
    records = [
        ({"type": "DOCHEAD", "ticket": 1}, {"docType": "FOOTPRINT", "uuid": "fp1"}),
        (
            {"type": "PAD", "ticket": 2, "id": "p1"},
            {
                "layerId": 1,
                "num": "1",
                "centerX": 0,
                "centerY": 0,
                "defaultPad": {"padType": "RECT", "width": 40, "height": 40},
                "hole": None,
                "plated": True,
            },
        ),
        (
            {"type": "DOCHEAD", "ticket": 10},
            {"docType": "PCB", "uuid": "pcb_tx_test", "editVersion": "4.1.126"},
        ),
        ({"type": "META", "ticket": 11, "id": "META"}, {"title": "tx_test_board"}),
        (
            {"type": "LAYER", "ticket": 12, "id": '["LAYER",1]'},
            {"layerId": 1, "layerType": "TOP", "layerName": "TopLayer", "use": True},
        ),
        (
            {"type": "LAYER", "ticket": 13, "id": '["LAYER",2]'},
            {"layerId": 2, "layerType": "BOTTOM", "layerName": "BottomLayer", "use": True},
        ),
        (
            {"type": "LAYER_PHYS", "ticket": 14, "id": '["LAYER_PHYS",1]'},
            {"zIndex": 1000, "thickness": 1.378, "material": "", "permittivity": 0},
        ),
        (
            {"type": "LAYER_PHYS", "ticket": 15, "id": '["LAYER_PHYS",361]'},
            {"zIndex": 1001, "thickness": 60.0, "material": "FR4", "permittivity": 4.5},
        ),
        (
            {"type": "LAYER_PHYS", "ticket": 16, "id": '["LAYER_PHYS",2]'},
            {"zIndex": 1002, "thickness": 1.378, "material": "", "permittivity": 0},
        ),
        ({"type": "NET", "ticket": 20, "id": '["NET","+3V3"]'}, {}),
        ({"type": "NET", "ticket": 21, "id": '["NET","GND"]'}, {}),
        (
            {"type": "LINE", "ticket": 30, "id": "l1"},
            {
                "layerId": 1,
                "netName": "+3V3",
                "startX": 100,
                "startY": 300,
                "endX": 1000,
                "endY": 300,
                "width": 20,
            },
        ),
        ({"type": "COMPONENT", "ticket": 40, "id": "c_j1"}, {"layerId": 1, "x": 100, "y": 300}),
        (
            {"type": "ATTR", "ticket": 41, "id": "a1"},
            {"parentId": "c_j1", "key": "Designator", "value": "J1"},
        ),
        (
            {"type": "ATTR", "ticket": 42, "id": "a2"},
            {"parentId": "c_j1", "key": "Footprint", "value": "fp1"},
        ),
        (
            {"type": "PAD_NET", "ticket": 43, "id": '["PAD_NET","c_j1","1","p1"]'},
            {"padNet": "+3V3"},
        ),
        ({"type": "COMPONENT", "ticket": 44, "id": "c_u1"}, {"layerId": 1, "x": 1000, "y": 300}),
        (
            {"type": "ATTR", "ticket": 45, "id": "a3"},
            {"parentId": "c_u1", "key": "Designator", "value": "U1"},
        ),
        (
            {"type": "ATTR", "ticket": 46, "id": "a4"},
            {"parentId": "c_u1", "key": "Footprint", "value": "fp1"},
        ),
        (
            {"type": "PAD_NET", "ticket": 47, "id": '["PAD_NET","c_u1","1","p1"]'},
            {"padNet": "+3V3"},
        ),
    ]
    lines = [
        f"{json.dumps(hdr, separators=(',', ':'))}||{json.dumps(pay, separators=(',', ':'))}|"
        for hdr, pay in records
    ]
    epcb2_path.parent.mkdir(parents=True, exist_ok=True)
    epcb2_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return epcb2_path


def test_board_geometry_cache_hit_mtime_invalidation_and_clear(tmp_path: Path) -> None:
    epcb2 = _write_minimal_epcb2(tmp_path / "cache_board.epcb2")
    cache = BoardGeometryCache(max_entries=4)

    b1 = cache.get_or_load(epcb2)
    b2 = cache.get_or_load(epcb2)
    assert b1 is b2
    assert cache.stats()["hits"] == 1
    assert cache.stats()["misses"] == 1
    assert compute_geometry_hash(b1) == compute_geometry_hash(b2)

    # Touching file mtime invalidates cached signature automatically.
    st = epcb2.stat()
    os.utime(epcb2, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000_000))
    b3 = cache.get_or_load(epcb2)
    assert b3 is not b1
    assert cache.stats()["misses"] == 2

    # Explicit invalidation removes entry.
    assert cache.invalidate(epcb2) == 1
    assert len(cache) == 0

    # Global helper works cleanly.
    invalidate_board_cache()
    g1 = load_board_cached(MINI_4LAYER)
    g2 = load_board_cached(MINI_4LAYER)
    assert g1 is g2
    assert invalidate_board_cache(MINI_4LAYER) == 1


def test_intent_roundtrip_roles_weighted_sinks_and_device_heat(tmp_path: Path) -> None:
    board = _make_two_rail_board()
    roles = inspect_rail_roles(board, net="+3V3")
    assert roles["net"] == "+3V3"
    assert roles["source_refs"] == ["J1"]
    assert set(roles["sink_refs"]) == {"R1", "R2"}
    assert len(roles["components"]) == 3

    intent_yaml = tmp_path / "power-intent.yaml"
    intent_payload = {
        "schema_version": "0.1",
        "ambient_temp_c": 25.0,
        "ground_nets": ["GND"],
        "rails": [
            {
                "net": "+3V3",
                "nominal_voltage_v": 3.3,
                "max_current_a": 2.0,
                "max_ir_drop_mv": 50.0,
                "source_refs": ["J1"],
                "sink_refs": ["R1", "R2"],
                "sink_currents": {"R1": 0.2, "R2": 1.8},
                "sink_weights": {"R1": 1.0, "R2": 9.0},
                "return_gnd_net": "GND",
                "confirmed": True,
            }
        ],
        "devices": [
            {"refdes": "R2", "dissipation_w": 2.5, "confirmed": True},
        ],
    }
    saved = save_intent(intent_payload, intent_yaml, board=board)
    assert intent_yaml.is_file()
    assert len(saved.devices) == 1

    loaded, src = load_or_draft_intent(board, intent_path=intent_yaml)
    assert src == "file"
    assert loaded.devices[0].refdes == "R2"
    assert loaded.devices[0].dissipation_w == 2.5

    parsed, extras = intent_from_dict(intent_payload)
    as_dict = intent_to_dict(parsed, extra_rail_fields=extras)
    rail_d = next(r for r in as_dict["rails"] if r["net"] == "+3V3")
    assert rail_d["sink_currents"] == {"R1": 0.2, "R2": 1.8}
    assert rail_d["sink_weights"] == {"R1": 1.0, "R2": 9.0}

    # Weighted current pushed to far sink R2 should yield higher IR drop than equal split.
    b_equal = run_board_analysis(
        board,
        net="+3V3",
        source_refs=["J1"],
        sink_refs=["R1", "R2"],
        voltage_v=3.3,
        current_a=2.0,
        dx_mm=0.5,
        skip_return_path=True,
    )
    b_far = run_board_analysis(
        board,
        net="+3V3",
        source_refs=["J1"],
        sink_refs=["R1", "R2"],
        voltage_v=3.3,
        current_a=2.0,
        sink_currents={"R1": 0.1, "R2": 1.9},
        dx_mm=0.5,
        skip_return_path=True,
        include_loop_gnd=True,
    )
    assert b_far.ir_result.max_ir_drop_v > b_equal.ir_result.max_ir_drop_v
    assert b_far.loop_ir_result is not None

    # Real device heat power should noticeably raise coupled peak temperature.
    b_no_dev = run_board_analysis(
        board,
        net="+3V3",
        source_refs=["J1"],
        sink_refs=["R1", "R2"],
        voltage_v=3.3,
        current_a=1.0,
        dx_mm=1.0,
        coupled=True,
        skip_return_path=True,
    )
    b_with_dev = run_board_analysis(
        board,
        net="+3V3",
        source_refs=["J1"],
        sink_refs=["R1", "R2"],
        voltage_v=3.3,
        current_a=1.0,
        device_powers_w={"R2": 3.0},
        dx_mm=1.0,
        coupled=True,
        skip_return_path=True,
    )
    assert b_no_dev.coupled_result is not None and b_with_dev.coupled_result is not None
    assert b_with_dev.coupled_result.peak_temp_c > b_no_dev.coupled_result.peak_temp_c + 1.0


def test_what_if_virtual_via_injection_recheck_and_comparison_html() -> None:
    board = _make_two_rail_board()
    orig_via_count = len(board.vias)

    # Inject parallel vias near the bottleneck via at (20, 6) mm in-memory only.
    candidates = [
        {"x_mm": 19.2, "y_mm": 6.0, "drill_mm": 0.3, "pad_mm": 0.6, "net": "+3V3"},
        {"x_mm": 20.8, "y_mm": 6.0, "drill_mm": 0.3, "pad_mm": 0.6, "net": "+3V3"},
        {"x_mm": 20.0, "y_mm": 5.2, "drill_mm": 0.3, "pad_mm": 0.6, "net": "+3V3"},
    ]
    cloned, injected = inject_virtual_vias(board, candidates, default_net="+3V3")
    assert len(board.vias) == orig_via_count  # Original board must never be mutated!
    assert len(cloned.vias) == orig_via_count + 3
    assert len(injected) == 3

    wf = run_what_if(
        board,
        candidates,
        net="+3V3",
        source_refs=["J1"],
        sink_refs=["R1", "R2"],
        voltage_v=3.3,
        current_a=2.5,
        dx_mm=0.5,
        skip_return_path=True,
    )
    assert len(board.vias) == orig_via_count
    assert wf.after_metrics["max_drop_mv"] < wf.before_metrics["max_drop_mv"]
    assert wf.delta_metrics["max_drop_mv"] < 0.0
    assert wf.after_metrics["via_max_utilization"] < wf.before_metrics["via_max_utilization"]

    # Recheck & offline HTML comparison report (reusing precomputed after_bundle).
    recheck = run_recheck(
        wf.before_bundle,
        cloned,
        after_bundle=wf.after_bundle,
        patch_entries=[
            {
                "patch_id": "p_via_1",
                "kind": "add_current_via",
                "net": "+3V3",
                "layer": "TopLayer",
                "status": "applied",
                "new_drc_errors": 0,
                "summary": "Added 3 parallel stitch vias near (20, 6) mm",
            }
        ],
    )
    assert recheck.after_bundle is wf.after_bundle
    assert recheck.delta_metrics["max_drop_mv"] < 0.0
    comp = build_before_after_comparison(wf.before_bundle, recheck.after_bundle)
    assert comp.after_max_ir_drop_mv < comp.before_max_ir_drop_mv

    html_doc = render_comparison_html(
        wf.before_bundle,
        recheck.after_bundle,
        patch_entries=recheck.comparison.patch_entries,
    )
    assert "<!doctype html>" in html_doc.lower()
    assert "Before vs After Patch Comparison" in html_doc
    assert "p_via_1" in html_doc
    assert "http://" not in html_doc and "https://" not in html_doc


def test_scan_all_rails_ranks_worst_rail_first() -> None:
    board = _make_two_rail_board()
    report = scan_all_rails(board, dx_mm=0.5, coupled=False)
    assert report.board_name == "synthetic_two_rail"
    assert len(report.rails) == 2
    assert report.rails[0].rank == 1
    assert report.rails[1].rank == 2
    # +3V3 has a narrow 0.5mm trace + single via, so it must rank worse than wide 3.0mm +5V0.
    assert report.rails[0].net == "+3V3"
    assert report.rails[0].max_drop_mv > report.rails[1].max_drop_mv


class _MockBoardAdapter:
    def __init__(self, *, fail_drc: bool = False) -> None:
        self.fail_drc = fail_drc
        self.applied_patches: list[str] = []
        self.rolled_back_patches: list[str] = []
        self._drc_calls = 0

    def load_board(self, project_path: Path) -> BoardGeometry:
        return load_board_cached(project_path)

    def apply_patch(self, patch: AdditivePatch) -> None:
        self.applied_patches.append(patch.patch_id)

    def rollback_patch(self, patch: AdditivePatch) -> None:
        self.rolled_back_patches.append(patch.patch_id)

    def run_drc(self) -> DrcReport:
        self._drc_calls += 1
        if self.fail_drc and self._drc_calls % 2 == 0:
            return DrcReport(
                passed=False,
                issues=[DrcIssue(rule="CLEARANCE", severity="error", message="Too close")],
            )
        return DrcReport(passed=True, issues=[])


def test_transactional_patch_apply_and_rollback_never_preview_only(
    enable_trace_widening, tmp_path: Path
) -> None:
    epcb2 = _write_minimal_epcb2(tmp_path / "tx_board.epcb2")

    # 1. Dry-run returns dry_run_only.
    dry = run_patch(
        epcb2,
        net="+3V3",
        source_refs=["J1"],
        sink_refs=["U1"],
        current_a=2.0,
        dx_mm=0.5,
        apply=False,
    )
    assert dry["dry_run"] is True
    assert dry["applied"] is False
    assert dry["apply_status"] == "dry_run_only"
    assert dry["proposed_count"] >= 1

    # 2. Apply with passing adapter applies patches cleanly.
    ok_adapter = _MockBoardAdapter(fail_drc=False)
    applied = run_patch(
        epcb2,
        net="+3V3",
        source_refs=["J1"],
        sink_refs=["U1"],
        current_a=2.0,
        dx_mm=0.5,
        apply=True,
        adapter=ok_adapter,
    )
    assert applied["dry_run"] is False
    assert applied["applied"] is True
    assert applied["apply_status"] == "applied"
    assert applied["applied_count"] >= 1
    assert len(ok_adapter.applied_patches) == applied["applied_count"]
    assert ok_adapter.rolled_back_patches == []

    # 3. Apply with DRC-failing adapter rolls back cleanly.
    bad_adapter = _MockBoardAdapter(fail_drc=True)
    rolled = run_patch(
        epcb2,
        net="+3V3",
        source_refs=["J1"],
        sink_refs=["U1"],
        current_a=2.0,
        dx_mm=0.5,
        apply=True,
        adapter=bad_adapter,
    )
    assert rolled["dry_run"] is False
    assert rolled["applied"] is False
    assert rolled["apply_status"] == "rolled_back"
    assert rolled["rolled_back_count"] >= 1
    assert len(bad_adapter.rolled_back_patches) == rolled["rolled_back_count"]

    # 4. Real LcedaCliClient transactional runner (mocked subprocess) verifies full gate.
    calls: list[list[str]] = []

    def _fake_runner(cmd: list[str], **_kwargs: Any) -> subprocess.CompletedProcess[str]:
        calls.append(cmd)
        sub = cmd[1] if len(cmd) > 1 else ""
        if sub == "open":
            out = {"ok": True, "value": {"sessionId": "sess-1"}}
        elif sub == "format":
            out = {
                "ok": True,
                "value": {"ok": True, "summary": {"error": 0, "warning": 0}, "problems": []},
            }
        elif sub == "session":
            out = {"ok": True, "value": True}
        elif sub == "invoke":
            code_arg = cmd[cmd.index("--code") + 1] if "--code" in cmd else ""
            if "--code-file" in cmd:
                code_arg = Path(cmd[cmd.index("--code-file") + 1]).read_text(encoding="utf-8")
            if "waitForDocumentReady" in code_arg:
                out = {"ok": True, "value": True}
            elif "pcb_PrimitiveLine" in code_arg:
                # A generic "applied": true is no longer proof of a LINE write.
                args = json.loads(cmd[cmd.index("--args") + 1])
                assert args["uuid"] == "pcb_tx_test"
                # Persist the complete generated LINE/FILL ledger for native readback.
                assert [op["before"][4] for op in args["ops"] if op["before"]] == [20]
                records = [
                    row
                    for row in epcb2.read_text(encoding="utf-8").splitlines()
                    if '"id":"l1"' not in row
                ]

                def append_record(kind, ident, **geometry):
                    hdr = dict(type=kind, ticket=100 + len(records), id=ident)
                    body = dict(layerId=1, netName="+3V3", **geometry)
                    records.append(f"{json.dumps(hdr)}||{json.dumps(body)}|")

                ops, fills = [], []
                for i, op in enumerate(args["ops"], 1):
                    ident = "l1" if op["before"] else f"new{i}"
                    x, y, u, v, w = op["after"]
                    append_record("LINE", ident, startX=x, startY=y, endX=u, endY=v, width=w)
                    ops.append(dict(id=ident, **op))
                for i, points in enumerate(args.get("fills", [])):
                    path = [*points[0], "L", *(c for pt in points[1:] for c in pt), *points[0]]
                    append_record("FILL", f"f{i}", path=[path], fillStyle="SOLID")
                    fills.append(dict(id=f"f{i}", points=points))
                epcb2.write_text("\n".join(records) + "\n", encoding="utf-8")
                out = {
                    "ok": True,
                    "value": {
                        "applied": True,
                        "kind": args["kind"],
                        "uuid": args["uuid"],
                        "ops": ops,
                        "fills": fills,
                    },
                }
            elif "checkDetailed" in code_arg:
                out = {"ok": True, "value": {"state": "passed", "failedItems": 0, "violations": []}}
            elif "rebuildAllCopperRegions" in code_arg:
                out = {"ok": True, "value": {"count": 1}}
            else:
                out = {"ok": True, "value": {"applied": True}}
        else:
            out = {"ok": True, "value": {}}
        return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(out), stderr="")

    mock_cli = LcedaCliClient(runner=_fake_runner)
    bundle = run_board_analysis(
        epcb2, net="+3V3", source_refs=["J1"], sink_refs=["U1"], current_a=2.0
    )
    patches = generate_patches_for_bundle(bundle).patches
    tx = apply_patches_transactionally(epcb2, patches[:1], apply=True, client=mock_cli)
    assert tx["applied"] is True
    assert tx["apply_status"] == "applied"
    assert tx["applied_count"] == 1
    assert any("open" in c for c in calls)
    assert any("format" in c for c in calls)


def test_invalidate_board_cache_evicts_eprj3_file_in_geometry_and_draft_caches(
    tmp_path: Path,
) -> None:
    import shutil

    from eprjphys.orchestration import board_cache as bc

    proj_dir = tmp_path / "proj_eprj3"
    shutil.copytree(MINI_4LAYER.parent, proj_dir)
    eprj3_file = proj_dir / MINI_4LAYER.name

    invalidate_board_cache()
    b1 = load_board_cached(eprj3_file)
    assert load_board_cached(eprj3_file) is b1
    draft_calls = 0

    def fake_draft(board, path):
        nonlocal draft_calls
        draft_calls += 1
        return {"calls": draft_calls}

    assert bc._INTENT_DRAFT_CACHE.get_or_draft(b1, eprj3_file, fake_draft) == {"calls": 1}
    assert bc._INTENT_DRAFT_CACHE.get_or_draft(b1, eprj3_file, fake_draft) == {"calls": 1}

    # Invalidating by the .eprj3 file path must evict both geometry & draft caches
    # even though _path_signature keys unsealed .eprj3 files by their parent directory.
    assert invalidate_board_cache(eprj3_file) == 1
    b2 = load_board_cached(eprj3_file)
    assert b2 is not b1
    assert bc._INTENT_DRAFT_CACHE.get_or_draft(b2, eprj3_file, fake_draft) == {"calls": 2}


def test_run_integrity_discovers_power_intent_inside_directory_input(
    tmp_path: Path, monkeypatch
) -> None:
    from eprjphys.orchestration import integrity as integ

    proj_dir = tmp_path / "board_dir"
    proj_dir.mkdir()
    intent_file = proj_dir / "power-intent.yaml"
    intent_file.write_text("schema_version: '0.1'\nambient_temp_c: 42.0\n", encoding="utf-8")

    seen: dict[str, Any] = {}
    board = _make_two_rail_board()
    monkeypatch.setattr(integ, "_ensure_board", lambda _p: board)

    def fake_analyze(_board, _action, intent, _config):
        seen["ambient"] = intent.ambient_temp_c if intent is not None else None
        return {"profiles": []}

    monkeypatch.setattr("eprjphys.solvers.integrity.analyze", fake_analyze)
    res = integ.run_integrity(proj_dir, "zprofile")
    assert res["ok"] is True
    assert seen["ambient"] == 42.0
