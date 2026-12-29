"""V0.3 Wave 2 pipeline tests: impedance scan, board diff, HTML SI, and widen_trace What-If."""

from __future__ import annotations

import json
from pathlib import Path

from eprjphys.core.ir import (
    BoardGeometry,
    BoardOutline,
    CopperPolygon,
    NetInfo,
    Pad,
    StackupLayer,
    TraceSegment,
)
from eprjphys.core.units import mm_to_m, oz_to_m
from eprjphys.patching.models import AdditivePatch, PatchKind
from eprjphys.pipeline import (
    build_html_report_data,
    compute_geometry_hash,
    invalidate_board_cache,
    load_board_cached,
    run_board_analysis,
    run_board_diff,
    run_impedance_scan,
    run_report,
    run_what_if,
)
from eprjphys.report.html_report import render_interactive_html_report
from eprjphys.solvers.impedance import scan_board_impedance

REPO_ROOT = Path(__file__).resolve().parents[1]
MINI_4LAYER = REPO_ROOT / "tests" / "fixtures" / "public" / "mini_4layer.eprj3"


def _write_epcb2_variant(
    epcb2_path: Path,
    *,
    title: str,
    pwr_width_mil: float = 20.0,
    extra_hs_lines: list[tuple[str, float, float, float, float, float]] | None = None,
) -> Path:
    """Write a minimal valid 2-layer .epcb2 board with configurable trace width & HS nets."""
    records: list[tuple[dict[str, object], dict[str, object]]] = [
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
            {"docType": "PCB", "uuid": f"pcb_{title}", "editVersion": "4.1.126"},
        ),
        ({"type": "META", "ticket": 11, "id": "META"}, {"title": title}),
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
            {"zIndex": 1001, "thickness": 7.874, "material": "FR4", "permittivity": 4.2},
        ),
        (
            {"type": "LAYER_PHYS", "ticket": 16, "id": '["LAYER_PHYS",2]'},
            {"zIndex": 1002, "thickness": 1.378, "material": "", "permittivity": 0},
        ),
        ({"type": "NET", "ticket": 20, "id": '["NET","+3V3"]'}, {}),
        ({"type": "NET", "ticket": 21, "id": '["NET","GND"]'}, {}),
        (
            {"type": "LINE", "ticket": 30, "id": "l_pwr"},
            {
                "layerId": 1,
                "netName": "+3V3",
                "startX": 100,
                "startY": 300,
                "endX": 1100,
                "endY": 300,
                "width": pwr_width_mil,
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
        ({"type": "COMPONENT", "ticket": 44, "id": "c_u1"}, {"layerId": 1, "x": 1100, "y": 300}),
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
    ticket = 60
    seen_nets = {"+3V3", "GND"}
    for idx, (net, x0, y0, x1, y1, w_mil) in enumerate(extra_hs_lines or ()):
        if net not in seen_nets:
            seen_nets.add(net)
            records.append(({"type": "NET", "ticket": ticket, "id": f'["NET","{net}"]'}, {}))
            ticket += 1
        records.append(
            (
                {"type": "LINE", "ticket": ticket, "id": f"l_hs_{idx}"},
                {
                    "layerId": 1,
                    "netName": net,
                    "startX": x0,
                    "startY": y0,
                    "endX": x1,
                    "endY": y1,
                    "width": w_mil,
                },
            )
        )
        ticket += 1

    lines = [
        f"{json.dumps(hdr, separators=(',', ':'))}||{json.dumps(pay, separators=(',', ':'))}|"
        for hdr, pay in records
    ]
    epcb2_path.parent.mkdir(parents=True, exist_ok=True)
    epcb2_path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return epcb2_path


def _write_kicad_with_unfilled_zone(path: Path) -> Path:
    """Create a minimal .kicad_pcb file containing an unfilled zone (triggers parse_warnings)."""
    sexpr = """(kicad_pcb (version 20240108) (generator pcbnew)
  (general (thickness 1.6))
  (layers
    (0 "F.Cu" signal)
    (31 "B.Cu" signal)
  )
  (setup
    (stackup
      (layer "F.Cu" (type "copper") (thickness 0.035))
      (layer "dielectric 1" (type "core") (thickness 0.2) (material "FR4") (epsilon_r 4.2))
      (layer "B.Cu" (type "copper") (thickness 0.035))
    )
  )
  (net 0 "")
  (net 1 "GND")
  (net 2 "SYS_CLK")
  (segment (start 0 0) (end 20 0) (width 0.36) (layer "F.Cu") (net 2))
  (zone (net 1) (net_name "GND") (layer "B.Cu")
    (polygon (pts (xy 0 0) (xy 20 0) (xy 20 10) (xy 0 10)))
  )
)
"""
    path.write_text(sexpr, encoding="utf-8")
    return path


def _make_si_and_power_board() -> BoardGeometry:
    """Synthetic 4-layer board with power rail, SE clock, diff pair, and parse_warnings."""
    stackup = [
        StackupLayer("TopLayer", 1, "copper", oz_to_m(1.0)),
        StackupLayer("PP1", 2, "dielectric", mm_to_m(0.2), "PP", permittivity=4.2),
        StackupLayer("Inner1_GND", 3, "copper", oz_to_m(1.0)),
        StackupLayer("Core", 4, "dielectric", mm_to_m(1.0), "FR4", permittivity=4.2),
        StackupLayer("Inner2_PWR", 5, "copper", oz_to_m(1.0)),
        StackupLayer("PP2", 6, "dielectric", mm_to_m(0.2), "PP", permittivity=4.2),
        StackupLayer("BottomLayer", 7, "copper", oz_to_m(1.0)),
    ]
    gnd_poly = CopperPolygon(
        net="GND",
        layer="Inner1_GND",
        exterior_mm=((0.0, 0.0), (40.0, 0.0), (40.0, 30.0), (0.0, 30.0)),
    )
    return BoardGeometry(
        name="si_and_pwr_board",
        stackup=stackup,
        nets={
            "+3V3": NetInfo("+3V3", is_power=True),
            "GND": NetInfo("GND", is_ground=True),
            "SYS_CLK": NetInfo("SYS_CLK"),
            "DS5_DP": NetInfo("DS5_DP"),
            "DS5_DM": NetInfo("DS5_DM"),
        },
        polygons=[gnd_poly],
        traces=[
            TraceSegment("+3V3", "TopLayer", (2.0, 5.0), (38.0, 5.0), width_mm=0.5),
            TraceSegment("SYS_CLK", "TopLayer", (2.0, 15.0), (30.0, 15.0), width_mm=0.36),
            TraceSegment("DS5_DP", "TopLayer", (2.0, 22.0), (30.0, 22.0), width_mm=0.2),
            TraceSegment("DS5_DM", "TopLayer", (2.0, 22.3), (30.0, 22.3), width_mm=0.2),
        ],
        pads=[
            Pad("J1", "1", "+3V3", "TopLayer", 2.0, 5.0, 1.2, 1.2),
            Pad("U1", "1", "+3V3", "TopLayer", 38.0, 5.0, 1.2, 1.2),
        ],
        outline=BoardOutline(exterior_mm=((0.0, 0.0), (40.0, 0.0), (40.0, 30.0), (0.0, 30.0))),
        parse_warnings=["Synthetic test warning: unfilled zone on Inner2_PWR"],
    )


def test_run_impedance_scan_jlc_out_json_and_parse_warnings(tmp_path: Path) -> None:
    invalidate_board_cache()
    out_json = tmp_path / "imp.json"
    res = run_impedance_scan(MINI_4LAYER, out_json=out_json, pretty=True)
    assert res["board"] == "mini_4layer_board"
    assert res["scanned_nets_count"] == 1
    assert len(res["single_ended"]) == 1
    assert res["single_ended"][0]["net"] == "USB_DP"
    assert out_json.is_file()
    parsed = json.loads(out_json.read_text(encoding="utf-8"))
    assert parsed["board"] == "mini_4layer_board"
    assert "out_json" not in parsed
    assert res["out_json"].endswith("imp.json")

    # KiCad board with unfilled zone propagates parse_warnings in run_impedance_scan.
    kicad_path = _write_kicad_with_unfilled_zone(tmp_path / "warn_board.kicad_pcb")
    kicad_res = run_impedance_scan(kicad_path)
    assert kicad_res["passed"] is True
    assert kicad_res["scanned_nets_count"] == 1
    assert kicad_res.get("parse_warnings")


def test_run_board_diff_improved_regressed_and_markdown(tmp_path: Path) -> None:
    invalidate_board_cache()
    before_path = _write_epcb2_variant(
        tmp_path / "rev_a.epcb2",
        title="rev_a",
        pwr_width_mil=10.0,  # narrow trace -> higher IR drop
        extra_hs_lines=[("SYS_CLK", 100, 600, 900, 600, 14.17)],  # ~50 ohm
    )
    after_improved = _write_epcb2_variant(
        tmp_path / "rev_b.epcb2",
        title="rev_b",
        pwr_width_mil=40.0,  # widened trace -> much lower IR drop
        extra_hs_lines=[("SYS_CLK", 100, 600, 900, 600, 14.17)],
    )
    after_si_regressed = _write_epcb2_variant(
        tmp_path / "rev_c.epcb2",
        title="rev_c",
        pwr_width_mil=10.0,  # same IR drop
        extra_hs_lines=[("SYS_CLK", 100, 600, 900, 600, 4.0)],  # ~80 ohm -> impedance violation
    )

    out_md = tmp_path / "diff.md"
    out_json = tmp_path / "diff.json"
    improved = run_board_diff(
        before_path,
        after_improved,
        dx_mm=0.5,
        out_markdown=out_md,
        out_json=out_json,
        pretty=True,
    )
    assert improved["verdict"] == "improved"
    assert improved["regressed"] is False
    assert improved["counts"]["improved"] >= 1
    assert out_md.is_file()
    md_text = out_md.read_text(encoding="utf-8")
    assert "## Board Revision Diff:" in md_text
    assert "IMPROVED" in md_text
    assert out_json.is_file()
    assert json.loads(out_json.read_text(encoding="utf-8"))["verdict"] == "improved"

    # Reversing before/after triggers IR-drop regression.
    regressed = run_board_diff(
        after_improved,
        before_path,
        dx_mm=0.5,
        include_return_path=False,
        include_impedance=False,
    )
    assert regressed["verdict"] == "regressed"
    assert regressed["regressed"] is True
    assert regressed["regression_reasons"]

    # Adding an impedance violation triggers SI regression when include_impedance=True.
    si_reg = run_board_diff(
        before_path,
        after_si_regressed,
        dx_mm=0.5,
        include_return_path=False,
        include_impedance=True,
    )
    assert si_reg["regressed"] is True
    assert any("impedance violations" in r for r in si_reg["regression_reasons"])


def test_build_html_report_data_and_run_report_wire_si_and_parse_warnings(tmp_path: Path) -> None:
    board = _make_si_and_power_board()
    bundle = run_board_analysis(
        board,
        net="+3V3",
        source_refs=["J1"],
        sink_refs=["U1"],
        voltage_v=3.3,
        current_a=1.0,
        dx_mm=0.5,
        skip_return_path=False,
    )
    report_data = build_html_report_data(bundle)
    assert len(report_data.impedance_rows) == 3  # SYS_CLK, DS5_DP, DS5_DM
    assert len(report_data.diff_pair_rows) == 1
    assert report_data.diff_pair_rows[0].pair_name == "DS5"
    assert report_data.diff_pair_rows[0].target_z_diff_ohm == 90.0
    assert report_data.parse_warnings == ["Synthetic test warning: unfilled zone on Inner2_PWR"]

    html_doc = render_interactive_html_report(report_data)
    assert 'id="si-impedance-panel"' in html_doc
    assert 'id="parse-warnings-panel"' in html_doc
    assert "DS5_DP" in html_doc
    assert "Synthetic test warning" in html_doc

    # skip_return_path=True omits SI rows unless impedance_report is explicitly passed.
    bundle_skip = run_board_analysis(
        board,
        net="+3V3",
        source_refs=["J1"],
        sink_refs=["U1"],
        voltage_v=3.3,
        current_a=1.0,
        dx_mm=0.5,
        skip_return_path=True,
    )
    assert build_html_report_data(bundle_skip).impedance_rows == []
    explicit_imp = scan_board_impedance(board)
    explicit_data = build_html_report_data(bundle_skip, impedance_report=explicit_imp)
    assert len(explicit_data.impedance_rows) == 3

    # Full run_report on an .epcb2 file writes SI section into the HTML report.
    epcb2 = _write_epcb2_variant(
        tmp_path / "rep_board.epcb2",
        title="rep_board",
        pwr_width_mil=20.0,
        extra_hs_lines=[("SYS_CLK", 100, 600, 900, 600, 14.17)],
    )
    out_html = tmp_path / "report.html"
    rep = run_report(
        epcb2,
        out_html,
        net="+3V3",
        source_refs=["J1"],
        sink_refs=["U1"],
        current_a=1.0,
        dx_mm=0.5,
    )
    assert out_html.is_file()
    assert rep["impedance_passed"] is True
    assert 'id="si-impedance-panel"' in out_html.read_text(encoding="utf-8")


def test_run_what_if_widen_trace_patch_does_not_mutate_cached_board(
    enable_trace_widening, tmp_path: Path
) -> None:
    invalidate_board_cache()
    epcb2 = _write_epcb2_variant(
        tmp_path / "whatif_widen.epcb2",
        title="whatif_widen",
        pwr_width_mil=12.0,
    )
    cached_board = load_board_cached(epcb2)
    orig_hash = compute_geometry_hash(cached_board)
    orig_width = cached_board.traces_on_net("+3V3")[0].width_mm
    seg = cached_board.traces_on_net("+3V3")[0]

    widen_patch = AdditivePatch(
        patch_id="p_widen_1",
        kind=PatchKind.WIDEN_TRACE,
        net="+3V3",
        layer=seg.layer,
        params={
            "start_mm": seg.start_mm,
            "end_mm": seg.end_mm,
            "target_width_mm": orig_width * 3.0,
        },
        rationale="Widen narrow +3V3 trace to reduce IR drop",
    )

    wf = run_what_if(
        epcb2,
        candidate_patches=[widen_patch],
        net="+3V3",
        source_refs=["J1"],
        sink_refs=["U1"],
        voltage_v=3.3,
        current_a=2.0,
        dx_mm=0.5,
        skip_return_path=True,
    )

    assert wf.widened_traces_count == 1
    assert wf.applied_patches_count == 1
    assert wf.after_metrics["max_drop_mv"] < wf.before_metrics["max_drop_mv"]
    assert wf.delta_metrics["max_drop_mv"] < 0.0

    payload = wf.to_dict()
    assert payload["widened_traces_count"] == 1
    assert payload["applied_patches_count"] == 1
    assert payload["applied_patch_ids"] == ["p_widen_1"]

    # Cached BoardGeometry must NEVER be mutated!
    cached_after = load_board_cached(epcb2)
    assert cached_after is cached_board
    assert cached_after.traces_on_net("+3V3")[0].width_mm == orig_width
    assert compute_geometry_hash(cached_after) == orig_hash

    # Dict-based widen_trace patch payload is also accepted.
    wf_dict = run_what_if(
        cached_board,
        candidate_patches=[
            {
                "patch_id": "p_widen_dict",
                "kind": "widen_trace",
                "net": "+3V3",
                "layer": seg.layer,
                "start_mm": list(seg.start_mm),
                "end_mm": list(seg.end_mm),
                "target_width_mm": orig_width * 3.0,
            }
        ],
        net="+3V3",
        source_refs=["J1"],
        sink_refs=["U1"],
        voltage_v=3.3,
        current_a=2.0,
        dx_mm=0.5,
        skip_return_path=True,
    )
    assert wf_dict.widened_traces_count == 1
    assert wf_dict.after_metrics["max_drop_mv"] == wf.after_metrics["max_drop_mv"]
    assert cached_board.traces_on_net("+3V3")[0].width_mm == orig_width
