"""Comprehensive tests for semantic PCB diff, physics attribution, and 2D visual diff workbench."""

from __future__ import annotations

import copy
import csv
import io
import json
import re
from pathlib import Path
from typing import Any

from eprjphys.core.ir import (
    BoardGeometry,
    BoardOutline,
    Component,
    KeepoutRegion,
    NetInfo,
    Pad,
    PourRegion,
    StackupLayer,
    TraceSegment,
    Via,
)
from eprjphys.report.board_diff import compute_board_diff
from eprjphys.vcs.semantic_diff import (
    SCHEMA_DIFF_V1,
    SCHEMA_SNAPSHOT_V1,
    attach_physics_diff,
    compute_semantic_diff,
    compute_semantic_diff_from_files,
    render_ecn_csv,
    render_ecn_markdown,
    snapshot_from_board_geometry,
    to_ai_summary,
)
from eprjphys.vcs.visual_diff import (
    render_qor_sparklines_svg,
    render_visual_diff_html,
)

_FIXTURES_DIR = Path(__file__).resolve().parent / "fixtures" / "public"


def _make_sample_board() -> BoardGeometry:
    return BoardGeometry(
        name="demo_rev1",
        source_eda="jlc-eprj3",
        stackup=[
            StackupLayer(name="TopLayer", index=0, kind="copper", thickness_m=35e-6),
            StackupLayer(
                name="Core1",
                index=1,
                kind="dielectric",
                thickness_m=1.5e-3,
                material="FR4",
                permittivity=4.4,
            ),
            StackupLayer(name="BottomLayer", index=2, kind="copper", thickness_m=35e-6),
        ],
        nets={
            "VDD_3V3": NetInfo(name="VDD_3V3", is_power=True),
            "GND": NetInfo(name="GND", is_ground=True),
            "SIG_TX": NetInfo(name="SIG_TX"),
        },
        components=[
            Component(
                refdes="U1",
                component_id="cmp_u1",
                layer="TopLayer",
                x_mm=15.0,
                y_mm=15.0,
                angle_deg=0.0,
                footprint="QFN-32",
                value="STM32G0",
                part_class="IC",
            ),
            Component(
                refdes="C12",
                component_id="cmp_c12",
                layer="TopLayer",
                x_mm=22.0,
                y_mm=15.0,
                angle_deg=90.0,
                footprint="C0402",
                value="100nF",
                part_class="Capacitor",
            ),
            Component(
                refdes="R1",
                component_id="cmp_r1",
                layer="TopLayer",
                x_mm=30.0,
                y_mm=10.0,
                angle_deg=350.0,
                footprint="R0402",
                value="10k",
                part_class="Resistor",
            ),
            Component(
                refdes="R2",
                component_id="cmp_r2",
                layer="TopLayer",
                x_mm=35.0,
                y_mm=10.0,
                angle_deg=0.0,
                footprint="R0402",
                value="4.7k",
                part_class="Resistor",
            ),
        ],
        pads=[
            Pad("U1", "1", "VDD_3V3", "TopLayer", 14.0, 15.0, 0.5, 0.5),
            Pad("U1", "2", "GND", "TopLayer", 16.0, 15.0, 0.5, 0.5),
            Pad("U1", "3", "SIG_TX", "TopLayer", 15.0, 16.5, 0.5, 0.5),
            Pad("C12", "1", "VDD_3V3", "TopLayer", 21.5, 15.0, 0.6, 0.6),
            Pad("C12", "2", "GND", "TopLayer", 22.5, 15.0, 0.6, 0.6),
            Pad("R1", "1", "SIG_TX", "TopLayer", 29.5, 10.0, 0.5, 0.5),
            Pad("R1", "2", "GND", "TopLayer", 30.5, 10.0, 0.5, 0.5),
            Pad("R2", "1", "VDD_3V3", "TopLayer", 34.5, 10.0, 0.5, 0.5),
            Pad("R2", "2", "SIG_TX", "TopLayer", 35.5, 10.0, 0.5, 0.5),
        ],
        traces=[
            TraceSegment("VDD_3V3", "TopLayer", (14.0, 15.0), (21.5, 15.0), 0.5),
            TraceSegment("SIG_TX", "TopLayer", (15.0, 16.5), (29.5, 10.0), 0.2),
        ],
        vias=[
            Via("VDD_3V3", 20.0, 15.0, 0.3, 0.6, "TopLayer", "BottomLayer"),
            Via("GND", 23.0, 15.0, 0.3, 0.6, "TopLayer", "BottomLayer"),
        ],
        pours=[
            PourRegion(
                pour_id="PR1",
                net="GND",
                layer="BottomLayer",
                exterior_mm=((0.0, 0.0), (50.0, 0.0), (50.0, 40.0), (0.0, 40.0)),
            )
        ],
        keepouts=[
            KeepoutRegion(
                layer="TopLayer",
                exterior_mm=((42.0, 32.0), (48.0, 32.0), (48.0, 38.0), (42.0, 38.0)),
            )
        ],
        outline=BoardOutline(
            exterior_mm=((0.0, 0.0), (50.0, 0.0), (50.0, 40.0), (0.0, 40.0)),
        ),
    )


def _make_base_snapshot() -> dict[str, Any]:
    snap = snapshot_from_board_geometry(_make_sample_board(), source_path="demo_rev1.epro2")
    # Enrich BOM with LCSC/MPN fields as archive.py does
    for item in snap["bom"]:
        if item["refdes"] == "C12":
            item["lcsc_part"] = "C1525"
            item["mpn"] = "CL05B104KO5NNNC"
        elif item["refdes"] == "U1":
            item["lcsc_part"] = "C432211"
    return snap


def test_snapshot_from_board_geometry_deterministic_and_unchanged_diff() -> None:
    board = _make_sample_board()
    snap_a = snapshot_from_board_geometry(board, source_path="nested/dir/demo_rev1.epro2")
    snap_b = snapshot_from_board_geometry(board, source_path="other/demo_rev1.epro2")

    assert snap_a["schema_version"] == SCHEMA_SNAPSHOT_V1
    assert snap_a["source_path"] == "demo_rev1.epro2"
    assert snap_a["canonical_sha256"] == snap_b["canonical_sha256"]
    assert snap_a["board_meta"]["width_mm"] == 50.0
    assert snap_a["board_meta"]["height_mm"] == 40.0

    # Reversing trace endpoint order should still match exactly as unchanged
    snap_rev = copy.deepcopy(snap_b)
    snap_rev["geometry"]["traces"][0]["points"] = list(
        reversed(snap_rev["geometry"]["traces"][0]["points"])
    )
    diff = compute_semantic_diff(snap_a, snap_rev)
    assert diff["schema_version"] == SCHEMA_DIFF_V1
    assert diff["summary"]["unchanged_canonical"] is True
    assert diff["summary"]["total_changes"] == 0
    assert diff["ecn_items"] == []
    assert diff["physics_attribution"] == []


def test_bom_placement_netlist_stackup_layer_diff_and_4tier_risks() -> None:
    base = _make_base_snapshot()
    head = copy.deepcopy(base)
    head["canonical_sha256"] = "deadbeef" * 8

    # 1. Critical: DNP flip on active IC U1 + outline area +20% + stackup core thickness edit
    for comp in head["bom"]:
        if comp["refdes"] == "U1":
            comp["dnp"] = True
        elif comp["refdes"] == "C12":
            # High: passive value & LCSC change + Medium: moved by +2.4 mm
            comp["value"] = "10nF"
            comp["lcsc_part"] = "C15195"
            comp["x_mm"] = 24.4
        elif comp["refdes"] == "R1":
            # High: side flip + wrap-around rotation 350 -> 10 (+20 deg)
            comp["layer"] = "BottomLayer"
            comp["rotation_deg"] = 10.0
        elif comp["refdes"] == "R2":
            # Low: minor coordinate nudge <= 0.2 mm + cosmetic part_class tweak
            comp["x_mm"] = 35.12
            comp["part_class"] = "ThickFilmResistor"

    # Add a new passive C99
    head["bom"].append(
        {
            "refdes": "C99",
            "value": "1uF",
            "footprint": "C0603",
            "part_class": "Capacitor",
            "lcsc_part": "C15849",
            "manufacturer": "Samsung",
            "mpn": "CL10A105KB8NNNC",
            "dnp": False,
            "x_mm": 10.0,
            "y_mm": 10.0,
            "rotation_deg": 0.0,
            "layer": "TopLayer",
        }
    )

    # Critical netlist change: reassign U1.1 from VDD_3V3 to GND
    head["netlist"]["VDD_3V3"].remove("U1.1")
    head["netlist"]["GND"].append("U1.1")
    head["netlist"]["NEW_SIG"] = ["C99.1"]

    # Critical outline & stackup edit
    head["geometry"]["outline"] = [[[0.0, 0.0], [60.0, 0.0], [60.0, 40.0], [0.0, 40.0]]]
    head["stackup"][1]["thickness_mm"] = 1.2

    # High routing edits: narrow VDD_3V3 trace + remove VDD_3V3 via + add keepout
    for tr in head["geometry"]["traces"]:
        if tr["net"] == "VDD_3V3":
            tr["width_mm"] = 0.2
    head["geometry"]["vias"] = [v for v in head["geometry"]["vias"] if v["net"] != "VDD_3V3"]
    head["geometry"]["keepouts"].append(
        {
            "id": "K00002",
            "layer": "TopLayer",
            "points": [[5.0, 5.0], [9.0, 5.0], [9.0, 9.0], [5.0, 9.0]],
        }
    )
    # Modify GND pour shape (cut a slot)
    head["geometry"]["pours"][0]["points"] = [
        [0.0, 0.0],
        [45.0, 0.0],
        [45.0, 40.0],
        [0.0, 40.0],
    ]

    diff = compute_semantic_diff(base, head, move_tolerance_mm=0.05)
    summary = diff["summary"]
    assert summary["unchanged_canonical"] is False
    assert summary["bom_added"] == 1
    assert summary["bom_modified"] == 3  # U1, C12, R2
    assert summary["placement_moved"] == 3  # C12, R1, R2
    assert summary["net_added"] == 1
    assert summary["pin_reassignments"] == 1

    # Check angle wrap-around & side flip on R1
    r1_mv = next(m for m in diff["placement_diff"] if m["refdes"] == "R1")
    assert r1_mv["side_flipped"] is True
    assert r1_mv["drot_deg"] == 20.0

    # Check stackup & outline area delta (+20%)
    sdiff = diff["stackup_diff"]
    assert sdiff["changed"] is True
    assert sdiff["outline_changed"] is True
    assert abs(sdiff["area_delta_pct"] - 20.0) < 0.01
    assert len(sdiff["modified_layers"]) == 1

    # Check layer geometry diff
    top_diff = diff["layer_diff"]["TopLayer"]
    assert len(top_diff["traces"]["modified"]) == 1
    assert len(top_diff["keepouts"]["added"]) == 1
    multi_diff = diff["layer_diff"]["Multi-Layer"]
    assert len(multi_diff["vias"]["removed"]) == 1
    bot_diff = diff["layer_diff"]["BottomLayer"]
    assert len(bot_diff["pours"]["modified"]) == 1

    # Check 4-tier ECN classification and strict severity ordering
    ecns = diff["ecn_items"]
    sevs = [e["severity"] for e in ecns]
    order = {"critical": 0, "high": 1, "medium": 2, "low": 3}
    assert [order[s] for s in sevs] == sorted(order[s] for s in sevs)
    assert summary["risk_counts"]["critical"] >= 4
    assert summary["risk_counts"]["high"] >= 4
    assert summary["risk_counts"]["medium"] >= 2
    assert summary["risk_counts"]["low"] >= 2
    assert ecns[0]["id"] == "ECN-001"
    assert all(e["id"].startswith("ECN-") for e in ecns)


def test_attach_physics_diff_with_board_diff_report_and_ai_exports() -> None:
    base = _make_base_snapshot()
    head = copy.deepcopy(base)
    head["canonical_sha256"] = "11223344" * 8

    # Narrow VDD_3V3 trace, remove VDD_3V3 via, shift C12 (connected to VDD_3V3), edit GND pour
    for tr in head["geometry"]["traces"]:
        if tr["net"] == "VDD_3V3":
            tr["width_mm"] = 0.2
    head["geometry"]["vias"] = [v for v in head["geometry"]["vias"] if v["net"] != "VDD_3V3"]
    for comp in head["bom"]:
        if comp["refdes"] == "C12":
            comp["x_mm"] = 24.4
    head["geometry"]["pours"][0]["points"] = [
        [0.0, 0.0],
        [40.0, 0.0],
        [40.0, 40.0],
        [0.0, 40.0],
    ]

    diff = compute_semantic_diff(base, head)

    before_scan = {
        "board_name": "demo_rev1",
        "rails": [
            {
                "net": "VDD_3V3",
                "max_drop_mv": 42.1,
                "peak_temp_c": 51.0,
                "overloaded_vias_count": 0,
                "health_level": "ok",
            }
        ],
    }
    after_scan = {
        "board_name": "demo_rev2",
        "rails": [
            {
                "net": "VDD_3V3",
                "max_drop_mv": 60.5,
                "peak_temp_c": 58.2,
                "overloaded_vias_count": 2,
                "health_level": "error",
            }
        ],
    }
    physics_report = compute_board_diff(
        before_scan,
        after_scan,
        before_return_crossings=1,
        after_return_crossings=3,
        before_impedance_violations=0,
        after_impedance_violations=2,
    )

    attached = attach_physics_diff(diff, physics_report)
    assert attached is diff
    attrs = diff["physics_attribution"]
    assert len(attrs) >= 5

    ir_attr = next(a for a in attrs if a["metric"] == "ir_drop_mv" and a["target"] == "VDD_3V3")
    assert ir_attr["status"] == "regressed"
    assert ir_attr["base_value"] == 42.1
    assert ir_attr["head_value"] == 60.5
    assert abs(ir_attr["delta"] - 18.4) < 0.01
    assert ir_attr["bbox_mm"] is not None
    cause_titles = [c["title"] for c in ir_attr["suspected_causes"]]
    assert any("VDD_3V3" in t for t in cause_titles)
    assert any("C12" in t for t in cause_titles)

    rp_attr = next(a for a in attrs if a["metric"] == "return_path_crossings")
    assert rp_attr["status"] == "regressed"
    assert rp_attr["delta"] == 2
    assert any("GND" in c["title"] for c in rp_attr["suspected_causes"])

    # Low-token AI summary strips heavy geometry arrays and caps top_k
    ai_sum = to_ai_summary(diff, top_k=2)
    assert "base_geometry" not in ai_sum
    assert "head_geometry" not in ai_sum
    assert "layer_diff" not in ai_sum
    assert "layer_diff_summary" in ai_sum
    assert len(ai_sum["ecn_items"]) == 2
    assert ai_sum["ecn_items_omitted"] == len(diff["ecn_items"]) - 2
    assert len(ai_sum["physics_attribution"]) == 2

    # Markdown & CSV exports
    md = render_ecn_markdown(diff)
    assert "## Hardware ECN Semantic Diff:" in md
    assert "### Physics-Attributed Regressions & Deltas" in md
    assert "VDD_3V3" in md

    csv_text = render_ecn_csv(diff)
    rows = list(csv.DictReader(io.StringIO(csv_text)))
    assert len(rows) == len(diff["ecn_items"])
    assert rows[0]["id"] == "ECN-001"
    assert "bbox_mm" in rows[0]


def test_compute_semantic_diff_from_real_public_fixtures() -> None:
    board_2l = _FIXTURES_DIR / "mini_2layer.epro2"
    board_4l = _FIXTURES_DIR / "mini_4layer.eprj3"
    assert board_2l.is_file()
    assert board_4l.is_dir()

    same_diff = compute_semantic_diff_from_files(board_2l, board_2l)
    assert same_diff["summary"]["unchanged_canonical"] is True
    assert same_diff["summary"]["total_changes"] == 0

    cross_diff = compute_semantic_diff_from_files(board_2l, board_4l)
    assert cross_diff["summary"]["unchanged_canonical"] is False
    assert cross_diff["summary"]["total_changes"] > 0
    assert cross_diff["stackup_diff"]["changed"] is True


def test_visual_diff_html_offline_zero_urls_modes_and_sparklines() -> None:
    base = _make_base_snapshot()
    head = copy.deepcopy(base)
    head["bom"][0]["value"] = "STM32G0B1</script><script>alert(1)</script>"
    head["geometry"]["traces"][0]["width_mm"] = 0.25
    diff = compute_semantic_diff(base, head)

    # Also test attaching a plain dict physics payload
    attach_physics_diff(
        diff,
        {
            "power_rails": [
                {
                    "net": "VDD_3V3",
                    "before_drop_mv": 30.0,
                    "after_drop_mv": 44.5,
                    "status": "regressed",
                }
            ],
            "return_path": {"before": 0, "after": 2, "status": "regressed"},
            "impedance": {"before": 1, "after": 0, "status": "improved"},
        },
    )

    ledger = [
        {
            "commit_id": "a1b2c3d4",
            "metrics": {
                "worst_ir_drop_mv": 28.0,
                "peak_temp_c": 46.5,
                "return_path_crossings": 0,
            },
        },
        {
            "commit_id": "e5f60718",
            "metrics": {
                "worst_ir_drop_mv": 31.2,
                "peak_temp_c": 48.0,
                "return_path_crossings": 1,
            },
        },
        {
            "commit_id": "99887766",
            "metrics": {
                "worst_ir_drop_mv": 44.5,
                "peak_temp_c": 54.1,
                "return_path_crossings": 2,
            },
        },
    ]

    html_doc = render_visual_diff_html(
        diff,
        title="Rev1 vs Rev2 https://should-strip.example",
        base_label="v1.0",
        head_label="v1.1",
        history_ledger=ledger,
    )

    # Hard offline guardrail: ZERO http:// or https:// anywhere in HTML!
    assert "http://" not in html_doc.lower()
    assert "https://" not in html_doc.lower()

    # Verify all 4 inspection modes & linked drawer tabs exist
    for token in (
        'data-mode="overlay"',
        'data-mode="swipe"',
        'data-mode="blink"',
        'data-mode="side-by-side"',
        'data-tab="ecn"',
        'data-tab="bom"',
        'data-tab="netlist"',
        'data-tab="physics"',
        'id="btn-export-csv"',
        'id="btn-export-json"',
        'id="swipe-handle"',
        'id="blink-speed"',
        'class="qor-sparkline"',
    ):
        assert token in html_doc

    # Verify embedded JSON script integrity & safe </script> escaping
    match = re.search(
        r'<script id="eprjphys-diff-data" type="application/json">(.*?)</script>',
        html_doc,
        flags=re.DOTALL,
    )
    assert match is not None
    raw_json = match.group(1).replace("<\\/", "</")
    parsed = json.loads(raw_json)
    assert parsed["schema_version"] == SCHEMA_DIFF_V1
    assert parsed["base_label"] == "v1.0"
    assert parsed["head_label"] == "v1.1"
    assert len(parsed["physics_attribution"]) == 3
    assert len(parsed["qor_series"]) == 3

    # Direct sparkline helper check
    spark_svg = render_qor_sparklines_svg(ledger)
    assert "<svg " in spark_svg
    assert "<polyline " in spark_svg
    assert "http://" not in spark_svg.lower()
    assert render_qor_sparklines_svg([]) == ""


def test_visual_diff_eds_tokens_layout_and_trend_polarity() -> None:
    from eprjphys.report.design_tokens import EDS_TOKENS_CSS, extract_token_block

    base = _make_base_snapshot()
    head = copy.deepcopy(base)
    head["bom"][0]["value"] = "22uF"
    head["geometry"]["traces"][0]["width_mm"] = 0.35
    diff = compute_semantic_diff(base, head)

    ledger = [
        {
            "commit_id": "3a3ba4f0",
            "tag": "v1.0.0",
            "conditions_hash": "aaaa1111bbbb2222",
            "scope": "board",
            "metrics": {
                "worst_ir_drop_mv": 18.245,
                "worst_temp_rise_c": 43.7,
                "peak_temp_c": 68.7,
                "components": 4,
            },
        },
        {
            "commit_id": "ef8ec1a4",
            "conditions_hash": "aaaa1111bbbb2222",
            "scope": "board",
            "metrics": {
                "worst_ir_drop_mv": 40.735,
                "worst_temp_rise_c": 46.0,
                "peak_temp_c": 71.0,
                "components": 4,
            },
        },
        {
            "commit_id": "9f2ea7f5",
            "conditions_hash": "cccc3333dddd4444",
            "scope": "board",
            "metrics": {
                "worst_ir_drop_mv": 15.776,
                "worst_temp_rise_c": 29.03,
                "peak_temp_c": 54.03,
                "components": 5,
            },
        },
    ]
    gates = {"max_ir_drop_mv": 60.0, "max_temp_rise_c": 50.0}

    html_doc = render_visual_diff_html(
        diff,
        title="EDS Review",
        base_label="v1.0.0",
        head_label="HEAD",
        history_ledger=ledger,
        gates=gates,
    )

    # Exact EDS token block embedded, light theme default, no slate dark-navy tokens
    assert extract_token_block(html_doc) == EDS_TOKENS_CSS
    assert 'data-theme="light"' in html_doc
    assert 'id="btn-theme"' in html_doc
    assert "--bg-deep" not in html_doc
    assert "#0b1120" not in html_doc.lower()
    assert "#38bdf8" not in html_doc.lower()

    # EDS layout structure: left object tree, centre hero, right inspector, bottom ECN drawer
    for marker in (
        'id="object-tree"',
        'id="inspector-panel"',
        'id="bottom-drawer"',
        'class="role-badge role-a"',
        'class="role-badge role-b"',
        "change-added",
        "change-removed",
        "change-modified",
    ):
        assert marker in html_doc

    # TrendChart semantics via metric_catalog.quality_direction
    svg_html = render_qor_sparklines_svg(ledger, gates=gates)
    assert 'data-metric="components" data-direction="neutral"' in svg_html
    assert 'data-metric="worst_ir_drop_mv" data-direction="improved"' in svg_html
    assert 'data-metric="worst_temp_rise_c" data-direction="improved"' in svg_html
    assert "最大温升 ΔT" in svg_html
    assert "(K)" in svg_html
    assert "Tmax" in svg_html
    assert "(°C)" in svg_html
    assert "阈值 60 mV" in svg_html
    assert "阈值 50 K" in svg_html
    assert "工况变更" in svg_html
    assert "HEAD" in svg_html
    assert "v1.0.0" in svg_html
    assert "9f2ea7f5" in svg_html
    # Physics metrics split on conditions_hash (3 * 2 = 6 polylines),
    # while structural count 'components' stays continuous (1 polyline) -> total 7.
    assert svg_html.count("<polyline ") == 7
    cards_by_metric = {
        m.group(1): m.group(0)
        for m in re.finditer(
            r'<div class="spark-card" data-metric="([^"]+)"[\s\S]*?</svg>',
            svg_html,
        )
    }
    assert cards_by_metric["worst_ir_drop_mv"].count("<polyline ") == 2
    assert "工况变更" in cards_by_metric["worst_ir_drop_mv"]
    assert cards_by_metric["components"].count("<polyline ") == 1
    assert "工况变更" not in cards_by_metric["components"]


def test_visual_diff_condition_breaks_suppression_and_integer_ticks() -> None:
    # 8 commits with distinct conditions_hash on every point -> 7 consecutive breaks
    # spaced ~42px apart (< 52px min label gap) to exercise label collision suppression,
    # plus constant-0, constant-2, and 0..1 integer metrics to exercise Y-axis tick dedup.
    ledger = [
        {
            "commit_id": f"c000000{i}",
            "conditions_hash": f"condhash{i:08d}",
            "metrics": {
                "worst_ir_drop_mv": 10.0 + i * 1.5,
                "copper_layers": 2,
                "diff_geometry_errors": 0,
                "diff_geometry_warnings": i % 2,
            },
        }
        for i in range(8)
    ]

    svg_html = render_qor_sparklines_svg(ledger)
    cards = {
        m.group(1): m.group(0)
        for m in re.finditer(
            r'<div class="spark-card" data-metric="([^"]+)"[\s\S]*?</svg>',
            svg_html,
        )
    }

    # 1. Condition-sensitive metric keeps all 7 dashed break lines & 8 polylines,
    #    but suppresses colliding "工况变更" text labels so none overlap.
    ir_card = cards["worst_ir_drop_mv"]
    assert ir_card.count("<polyline ") == 8
    assert ir_card.count('stroke-dasharray="3 3"') == 7
    break_xs = [
        float(x)
        for x in re.findall(
            r'<text x="([0-9.]+)"[^>]*>工况变更</text>',
            ir_card,
        )
    ]
    assert 1 <= len(break_xs) < 7
    for a, b in zip(break_xs, break_xs[1:], strict=False):
        assert (b - a) >= 52.0

    # 2. Non-condition-sensitive metrics emit NO breaks or "工况变更" labels.
    for non_cond_key in ("copper_layers", "diff_geometry_errors", "diff_geometry_warnings"):
        card = cards[non_cond_key]
        assert card.count("<polyline ") == 1
        assert 'stroke-dasharray="3 3"' not in card
        assert "工况变更" not in card

    # 3. Integer Y-axis ticks have no duplicate rounded labels or fractional artifacts.
    def _extract_y_ticks(card_svg: str) -> list[str]:
        return re.findall(
            r'<text x="42\.0" y="[0-9.]+" text-anchor="end" '
            r'font-size="11" fill="var\(--text-muted\)">([^<]+)</text>',
            card_svg,
        )

    for int_key in ("copper_layers", "diff_geometry_errors", "diff_geometry_warnings"):
        ticks = _extract_y_ticks(cards[int_key])
        assert len(ticks) == 3
        assert len(set(ticks)) == len(ticks), f"Duplicate Y ticks for {int_key}: {ticks}"
        assert all("." not in t for t in ticks), f"Fractional Y tick for {int_key}: {ticks}"

    assert _extract_y_ticks(cards["diff_geometry_errors"]) == ["2", "1", "0"]
    assert _extract_y_ticks(cards["copper_layers"]) == ["3", "2", "1"]
    assert _extract_y_ticks(cards["diff_geometry_warnings"]) == ["2", "1", "0"]
    assert "差分几何错误" in cards["diff_geometry_errors"]
    assert "差分几何警告" in cards["diff_geometry_warnings"]

