"""Comprehensive tests for semantic PCB diff, physics attribution, and 2D visual diff workbench."""

from __future__ import annotations

import copy
import csv
import io
import json
import re
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

import pytest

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


def test_semantic_diff_noise_suppression_ring_rotation_and_summary() -> None:
    base_board = _make_sample_board()
    base_board.pours.append(
        PourRegion(
            net="GND",
            layer="BottomLayer",
            pour_id="pour_gnd_1",
            exterior_mm=((0.0, 0.0), (40.0, 0.0), (40.0, 30.0), (0.0, 30.0)),
        )
    )
    base_board.keepouts.append(
        KeepoutRegion(
            layer="TopLayer",
            exterior_mm=((5.0, 5.0), (10.0, 5.0), (10.0, 10.0), (5.0, 10.0)),
        )
    )

    # Rotate pour vertices cyclically + reverse keepout winding + add sub-0.0002mm jitter
    head_board = copy.deepcopy(base_board)
    head_board.pours[-1] = PourRegion(
        net="GND",
        layer="BottomLayer",
        pour_id="pour_gnd_1",
        exterior_mm=((40.0, 30.0), (0.0, 30.0), (0.0, 0.0), (40.0, 0.0)),
    )
    head_board.keepouts[-1] = KeepoutRegion(
        layer="TopLayer",
        exterior_mm=tuple(reversed(base_board.keepouts[-1].exterior_mm)),
    )
    if head_board.traces:
        t0 = head_board.traces[0]
        head_board.traces[0] = TraceSegment(
            net=t0.net,
            layer=t0.layer,
            start_mm=(t0.start_mm[0] + 0.0001, t0.start_mm[1]),
            end_mm=t0.end_mm,
            width_mm=t0.width_mm,
        )

    diff_noop = compute_semantic_diff(
        snapshot_from_board_geometry(base_board),
        snapshot_from_board_geometry(head_board),
    )
    assert diff_noop["summary"]["total_changes"] == 0
    ai_noop = to_ai_summary(diff_noop)
    assert ai_noop["headline"].startswith("No engineering changes detected")
    assert ai_noop["category_counts"] == {}

    # Add a real trace change and verify headline + category_counts + markdown summary line.
    head_changed = copy.deepcopy(base_board)
    head_changed.traces.append(
        TraceSegment("SIG_TX", "TopLayer", (2.0, 2.0), (12.0, 2.0), 0.25)
    )
    diff_real = compute_semantic_diff(
        snapshot_from_board_geometry(base_board),
        snapshot_from_board_geometry(head_changed),
    )
    ai_real = to_ai_summary(diff_real)
    assert ai_real["category_counts"]["routing"] >= 1
    assert "geometry +1" in ai_real["headline"]
    md = render_ecn_markdown(diff_real)
    assert "**Summary:**" in md


def test_semantic_diff_large_board_spatial_matching_and_visual_culling() -> None:
    base = _make_sample_board()
    base.traces = [
        TraceSegment(
            f"NET_{i % 20}",
            "TopLayer" if i % 2 == 0 else "BottomLayer",
            (float((i % 30) * 3.0), float((i // 30) * 2.0)),
            (float((i % 30) * 3.0 + 2.0), float((i // 30) * 2.0)),
            0.2,
        )
        for i in range(600)
    ]
    base.vias = [
        Via(
            f"NET_{i % 20}",
            float((i % 20) * 4.0 + 0.5),
            float((i // 20) * 4.0 + 0.5),
            0.3,
            0.6,
            "TopLayer",
            "BottomLayer",
        )
        for i in range(200)
    ]

    head = copy.deepcopy(base)
    # Modify 4 traces in-place (width change), remove 1, add 2
    for idx in (10, 120, 333, 555):
        t = head.traces[idx]
        head.traces[idx] = TraceSegment(t.net, t.layer, t.start_mm, t.end_mm, 0.35)
    head.traces.pop(50)
    head.traces.append(
        TraceSegment("SIG_NEW_A", "TopLayer", (150.0, 150.0), (160.0, 150.0), 0.2)
    )
    head.traces.append(
        TraceSegment("SIG_NEW_B", "BottomLayer", (165.0, 150.0), (175.0, 150.0), 0.2)
    )
    # Move 2 vias slightly (within spatial near-match window)
    head.vias[15] = Via(
        head.vias[15].net,
        head.vias[15].x_mm + 0.15,
        head.vias[15].y_mm,
        0.3,
        0.6,
        "TopLayer",
        "BottomLayer",
    )
    head.vias[99] = Via(
        head.vias[99].net,
        head.vias[99].x_mm,
        head.vias[99].y_mm + 0.15,
        0.3,
        0.6,
        "TopLayer",
        "BottomLayer",
    )

    base_snap = snapshot_from_board_geometry(base)
    head_snap = snapshot_from_board_geometry(head)
    diff = compute_semantic_diff(base_snap, head_snap)
    total_tr_mod = sum(len(ld["traces"]["modified"]) for ld in diff["layer_diff"].values())
    total_tr_rem = sum(len(ld["traces"]["removed"]) for ld in diff["layer_diff"].values())
    total_tr_add = sum(len(ld["traces"]["added"]) for ld in diff["layer_diff"].values())
    total_via_mod = sum(len(ld["vias"]["modified"]) for ld in diff["layer_diff"].values())
    assert (total_tr_mod, total_tr_rem, total_tr_add, total_via_mod) == (4, 1, 2, 2)
    assert sum(1 for e in diff["ecn_items"] if e["category"] == "routing") == 7
    assert sum(1 for e in diff["ecn_items"] if e["category"] == "via") == 2

    html_doc = render_visual_diff_html(diff, base_label="rev1", head_label="rev2")
    assert "scheduleDraw" in html_doc
    assert "bboxInView" in html_doc
    assert "http://" not in html_doc and "https://" not in html_doc


def test_semantic_diff_ring_key_spatial_boundaries_and_multipad_tiebreak() -> None:
    from eprjphys.vcs.semantic_diff_match import (
        _canonical_ring_key,
        _match_geometry_category,
    )

    # 1. `_canonical_ring_key` collapses consecutive duplicates, seam duplicates, -0.0,
    #    and degenerate all-identical rings cleanly.
    rect = [(0.0, 0.0), (10.0, 0.0), (10.0, 5.0), (0.0, 5.0)]
    dup_rect = [
        (-0.0, 0.0),
        (0.0, 0.0),
        (10.0, 0.0),
        (10.0, 0.0),
        (10.0, 5.0),
        (0.0, 5.0),
        (0.0, 0.0),
    ]
    assert _canonical_ring_key(rect) == _canonical_ring_key(dup_rect)
    assert _canonical_ring_key([(1.0, 2.0)] * 20) == ((1.0, 2.0),)
    assert _canonical_ring_key([]) == ()

    # 2. Exact spatial grid boundary stress: via at x = -1e-17 vs x = 0.5 (dist == 0.5).
    base_vias = [
        {
            "id": "v1",
            "net": "GND",
            "x_mm": -1e-17,
            "y_mm": 0.0,
            "drill_mm": 0.3,
            "outer_mm": 0.6,
            "layers": ["TopLayer", "BottomLayer"],
            "layer": "Multi-Layer",
            "bbox_mm": [-0.3, -0.3, 0.3, 0.3],
        }
    ]
    head_vias = [
        {
            "id": "v1",
            "net": "GND",
            "x_mm": 0.5,
            "y_mm": 0.0,
            "drill_mm": 0.3,
            "outer_mm": 0.6,
            "layers": ["TopLayer", "BottomLayer"],
            "layer": "Multi-Layer",
            "bbox_mm": [0.2, -0.3, 0.8, 0.3],
        }
    ]
    via_match = _match_geometry_category(base_vias, head_vias, kind="vias")
    assert len(via_match["modified"]) == 1
    assert via_match["added"] == [] and via_match["removed"] == []

    # 3. Multi-pad pins sharing `(refdes, pin)` (e.g. U1.EP split pads) must pair with
    #    their nearest shifted counterpart even when head list order is reversed.
    base_pads = [
        {
            "id": "p1", "refdes": "U1", "pin": "EP", "net": "GND", "layer": "TopLayer",
            "x_mm": 10.0, "y_mm": 10.0, "w_mm": 1.0, "h_mm": 1.0,
            "bbox_mm": [9.5, 9.5, 10.5, 10.5],
        },
        {
            "id": "p2", "refdes": "U1", "pin": "EP", "net": "GND", "layer": "TopLayer",
            "x_mm": 20.0, "y_mm": 10.0, "w_mm": 1.0, "h_mm": 1.0,
            "bbox_mm": [19.5, 9.5, 20.5, 10.5],
        },
    ]
    head_pads_reversed = [
        {
            "id": "p2h", "refdes": "U1", "pin": "EP", "net": "GND", "layer": "TopLayer",
            "x_mm": 20.1, "y_mm": 10.0, "w_mm": 1.0, "h_mm": 1.0,
            "bbox_mm": [19.6, 9.5, 20.6, 10.5],
        },
        {
            "id": "p1h", "refdes": "U1", "pin": "EP", "net": "GND", "layer": "TopLayer",
            "x_mm": 10.1, "y_mm": 10.0, "w_mm": 1.0, "h_mm": 1.0,
            "bbox_mm": [9.6, 9.5, 10.6, 10.5],
        },
    ]
    pad_match = _match_geometry_category(base_pads, head_pads_reversed, kind="pads")
    assert len(pad_match["modified"]) == 2
    for mod in pad_match["modified"]:
        assert abs(mod["head"]["x_mm"] - mod["base"]["x_mm"]) < 0.2


@pytest.mark.node
def test_visual_diff_js_empty_single_point_zoom_extremes_in_node() -> None:
    import shutil
    import subprocess

    from eprjphys.vcs.visual_diff_assets import _WORKBENCH_JS

    node = shutil.which("node")
    if not node:
        return

    harness = r"""
const vm = require("vm");
const workbenchJs = process.env.WORKBENCH_JS;

function runCase(payload, rectW, rectH, afterHook) {
  const listeners = {};
  const drawn = { gridLines: 0, strokes: 0 };
  const fakeCtx = {
    save() {}, restore() {}, setLineDash() {}, beginPath() {}, closePath() {},
    moveTo() { drawn.gridLines += 1; }, lineTo() {}, stroke() { drawn.strokes += 1; },
    fill() {}, fillRect() {}, strokeRect() {}, arc() {}, fillText() {},
    rect() {}, clip() {}, fillText() {}, setTransform() {},
  };
  function makeEl(id) {
    const el = {
      id, textContent: id === "eprjphys-diff-data" ? JSON.stringify(payload) : "",
      innerHTML: "", style: {}, dataset: {}, width: rectW, height: rectH,
      classList: { toggle() {}, add() {}, remove() {} },
      setAttribute() {}, appendChild() {}, removeChild() {}, click() {},
      getBoundingClientRect: () => ({ left: 0, top: 0, width: rectW, height: rectH }),
      getContext: () => fakeCtx,
      querySelector: () => makeEl(""),
      querySelectorAll: () => [],
      addEventListener(ev, fn) { (listeners[id + ":" + ev] ||= []).push(fn); },
    };
    return el;
  }
  const els = new Map();
  const doc = {
    documentElement: { dataset: { theme: "light" } },
    body: makeEl("body"),
    getElementById(id) {
      if (!els.has(id)) els.set(id, makeEl(id));
      return els.get(id);
    },
    createElement: (tag) => makeEl(tag),
    createDocumentFragment: () => makeEl("frag"),
    querySelectorAll: () => [],
  };
  const rafQueue = [];
  const sandbox = {
    document: doc,
    window: {
      devicePixelRatio: 1,
      addEventListener(ev, fn) { (listeners["window:" + ev] ||= []).push(fn); },
    },
    getComputedStyle: () => ({ getPropertyValue: () => "" }),
    requestAnimationFrame: (fn) => { rafQueue.push(fn); return rafQueue.length; },
    setInterval: () => 1,
    setTimeout: (fn) => { fn(); return 1; },
    performance: { now: () => 0 },
    Math, Number, Object, Array, Set, Map, JSON, String, Boolean, isFinite, parseFloat,
  };
  vm.runInNewContext(workbenchJs, sandbox);
  while (rafQueue.length) rafQueue.shift()();
  if (afterHook) afterHook({ els, listeners, rafQueue, drawn });
  return { els, drawn };
}

// 1. Empty board
const emptyRes = runCase({
  base_meta: { bbox_mm: [0, 0, 0, 0] },
  head_meta: { bbox_mm: [0, 0, 0, 0] },
  base_geometry: {},
  head_geometry: {},
  layer_diff: { TopLayer: { traces: { added: [], removed: [], modified: [] } } },
  ecn_items: [],
}, 800, 600);
if (!emptyRes.els.get("status-zoom").textContent.includes("%")) {
  throw new Error("Empty board failed to render zoom status");
}

// 2. Single-point board at (100, 200) -> clamped fitBbox still centers on (100, 200)
const singleRes = runCase({
  base_meta: { bbox_mm: [0, 0, 0, 0] },
  head_meta: { bbox_mm: [100, 200, 100, 200] },
  base_geometry: {},
  head_geometry: {
    vias: [{
      id: "v1", net: "GND", layer: "Multi-Layer",
      x_mm: 100, y_mm: 200, bbox_mm: [100, 200, 100, 200],
    }],
  },
  layer_diff: {},
  ecn_items: [],
}, 4000, 3000, ({ els, listeners, rafQueue }) => {
  // Move cursor to canvas center (2000, 1500): must map right back to X=100, Y=200
  // even when scale was clamped to 180!
  for (const fn of (listeners["cv-main:mousemove"] || [])) {
    fn({ clientX: 2000, clientY: 1500 });
  }
  while (rafQueue.length) rafQueue.shift()();
});
const coordText = singleRes.els.get("status-coord").textContent;
if (!coordText.includes("100.000") || !coordText.includes("200.000")) {
  throw new Error("Single-point clamped fitBbox off-center: " + coordText);
}

// 3. Extreme zoom out on huge 4K canvas -> drawGrid stays bounded (< 2000 lines)
const hugeRes = runCase({
  base_meta: { bbox_mm: [-5000, -5000, 5000, 5000] },
  head_meta: { bbox_mm: [-5000, -5000, 5000, 5000] },
  base_geometry: {},
  head_geometry: {},
  layer_diff: {},
  ecn_items: [],
}, 3840, 2160, ({ listeners, rafQueue }) => {
  // Zero-width swipe drag guard (must not produce NaN)
  for (const fn of (listeners["swipe-handle:mousedown"] || [])) fn({ stopPropagation() {} });
  for (const fn of (listeners["window:mousemove"] || [])) fn({ clientX: 50 });
  while (rafQueue.length) rafQueue.shift()();
});
if (hugeRes.drawn.gridLines > 2000) {
  throw new Error("drawGrid exceeded safe line bound: " + hugeRes.drawn.gridLines);
}
console.log("JS_EDGE_OK");
"""
    import os

    proc = subprocess.run(
        [node, "-e", harness],
        env={**os.environ, "WORKBENCH_JS": _WORKBENCH_JS},
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    assert proc.returncode == 0, f"Node harness failed: {proc.stderr}\n{proc.stdout}"
    assert "JS_EDGE_OK" in proc.stdout


def _extract_embedded_viewer_data(html_doc: str) -> dict[str, Any]:
    match = re.search(
        r'<script id="eprjphys-diff-data" type="application/json">(.*?)</script>',
        html_doc,
        flags=re.DOTALL,
    )
    assert match is not None
    raw_json = match.group(1).replace("<\\/", "</")
    return json.loads(raw_json)


def _reconstruct_geometry(
    shared: dict[str, Any],
    only: dict[str, Any],
) -> dict[str, list[Any]]:
    keys = ("traces", "vias", "pads", "pours", "keepouts", "components", "outline")
    out: dict[str, list[Any]] = {}
    for k in keys:
        items = list(shared.get(k) or []) + list(only.get(k) or [])
        if items:
            out[k] = items
    return out


def _sorted_canonical_items(items: list[Any]) -> list[str]:
    return sorted(
        json.dumps(it, ensure_ascii=False, separators=(",", ":"), sort_keys=True)
        for it in items
    )


def test_visual_diff_geometry_deduplication_identical_modified_empty_and_multiset() -> None:
    from eprjphys.vcs.visual_diff import _GEOMETRY_PARTITION_KEYS, _prepare_viewer_data

    # 1. Identical board: all primitives land in shared_geometry; base/head snapshots omitted.
    base = _make_base_snapshot()
    head_same = copy.deepcopy(base)
    diff_same = compute_semantic_diff(base, head_same)
    html_same = render_visual_diff_html(diff_same, base_label="rev1", head_label="rev1")
    parsed_same = _extract_embedded_viewer_data(html_same)

    assert "base_geometry" not in parsed_same
    assert "head_geometry" not in parsed_same
    assert parsed_same["base_only_geometry"] == {}
    assert parsed_same["head_only_geometry"] == {}
    for key in _GEOMETRY_PARTITION_KEYS:
        expected = list(diff_same["base_geometry"].get(key) or [])
        assert _sorted_canonical_items(parsed_same["shared_geometry"].get(key, [])) == (
            _sorted_canonical_items(expected)
        )

    # 2. Modified board: unchanged primitives stay shared, changed ones go to base_only / head_only.
    head_mod = copy.deepcopy(base)
    head_mod["geometry"]["traces"][0]["width_mm"] = 0.35
    head_mod["geometry"]["vias"] = head_mod["geometry"]["vias"][:1]
    head_mod["geometry"]["keepouts"].append(
        {
            "id": "K00099",
            "layer": "TopLayer",
            "points": [[1.0, 1.0], [3.0, 1.0], [3.0, 3.0], [1.0, 3.0]],
        }
    )
    diff_mod = compute_semantic_diff(base, head_mod)
    html_mod = render_visual_diff_html(diff_mod, base_label="rev1", head_label="rev2")
    parsed_mod = _extract_embedded_viewer_data(html_mod)

    assert "base_geometry" not in parsed_mod
    assert "head_geometry" not in parsed_mod
    recon_base = _reconstruct_geometry(
        parsed_mod["shared_geometry"], parsed_mod["base_only_geometry"]
    )
    recon_head = _reconstruct_geometry(
        parsed_mod["shared_geometry"], parsed_mod["head_only_geometry"]
    )
    for key in _GEOMETRY_PARTITION_KEYS:
        assert _sorted_canonical_items(recon_base.get(key, [])) == _sorted_canonical_items(
            list(diff_mod["base_geometry"].get(key) or [])
        )
        assert _sorted_canonical_items(recon_head.get(key, [])) == _sorted_canonical_items(
            list(diff_mod["head_geometry"].get(key) or [])
        )
    assert len(parsed_mod["shared_geometry"]["traces"]) == 1
    assert len(parsed_mod["base_only_geometry"]["traces"]) == 1
    assert len(parsed_mod["head_only_geometry"]["traces"]) == 1
    assert len(parsed_mod["base_only_geometry"]["vias"]) == 1
    assert len(parsed_mod["head_only_geometry"]["keepouts"]) == 1

    # 3. Empty diff: clean empty partitions.
    empty_viewer = _prepare_viewer_data(
        {"base_geometry": {}, "head_geometry": {}},
        base_label="emptyA",
        head_label="emptyB",
        history_ledger=None,
    )
    assert empty_viewer["shared_geometry"] == {}
    assert empty_viewer["base_only_geometry"] == {}
    assert empty_viewer["head_only_geometry"] == {}

    # 4. Multiset duplicate identical primitives within one revision must not be dropped.
    dup_trace = {
        "id": "T_DUP",
        "net": "VDD_3V3",
        "layer": "TopLayer",
        "points": [[1.0, 2.0], [5.0, 2.0]],
        "width_mm": 0.25,
        "bbox_mm": [1.0, 1.875, 5.0, 2.125],
    }
    dup_via = {
        "id": "V_DUP",
        "net": "GND",
        "layer": "Multi-Layer",
        "x_mm": 10.0,
        "y_mm": 10.0,
        "drill_mm": 0.3,
        "outer_mm": 0.6,
        "layers": ["TopLayer", "BottomLayer"],
        "bbox_mm": [9.7, 9.7, 10.3, 10.3],
    }
    multiset_diff = {
        "base_geometry": {
            "traces": [copy.deepcopy(dup_trace), copy.deepcopy(dup_trace)],
            "vias": [copy.deepcopy(dup_via), copy.deepcopy(dup_via)],
        },
        "head_geometry": {
            "traces": [
                copy.deepcopy(dup_trace),
                copy.deepcopy(dup_trace),
                copy.deepcopy(dup_trace),
            ],
            "vias": [copy.deepcopy(dup_via)],
        },
    }
    ms_viewer = _prepare_viewer_data(
        multiset_diff,
        base_label="msA",
        head_label="msB",
        history_ledger=None,
    )
    assert len(ms_viewer["shared_geometry"]["traces"]) == 2
    assert "traces" not in ms_viewer["base_only_geometry"]
    assert len(ms_viewer["head_only_geometry"]["traces"]) == 1
    assert len(ms_viewer["shared_geometry"]["vias"]) == 1
    assert len(ms_viewer["base_only_geometry"]["vias"]) == 1
    assert "vias" not in ms_viewer["head_only_geometry"]


@pytest.mark.node
def test_visual_diff_js_hydrates_partitioned_geometry_in_node() -> None:
    import os
    import shutil
    import subprocess

    from eprjphys.vcs.visual_diff_assets import _WORKBENCH_JS

    node = shutil.which("node")
    if not node:
        return

    base = _make_base_snapshot()
    head = copy.deepcopy(base)
    head["geometry"]["traces"][0]["width_mm"] = 0.3
    diff = compute_semantic_diff(base, head)
    html_doc = render_visual_diff_html(diff, base_label="v1", head_label="v2")
    viewer_payload = _extract_embedded_viewer_data(html_doc)

    harness = r"""
const vm = require("vm");
const workbenchJs = process.env.WORKBENCH_JS;
const payload = JSON.parse(process.env.VIEWER_PAYLOAD);

const fakeCtx = {
  save() {}, restore() {}, setLineDash() {}, beginPath() {}, closePath() {},
  moveTo() {}, lineTo() {}, stroke() {}, fill() {}, fillRect() {}, strokeRect() {},
  arc() {}, fillText() {}, rect() {}, clip() {}, setTransform() {},
};
function makeEl(id) {
  return {
    id, textContent: id === "eprjphys-diff-data" ? JSON.stringify(payload) : "",
    innerHTML: "", style: {}, dataset: {}, width: 800, height: 600,
    classList: { toggle() {}, add() {}, remove() {} },
    setAttribute() {}, appendChild() {}, removeChild() {}, click() {},
    getBoundingClientRect: () => ({ left: 0, top: 0, width: 800, height: 600 }),
    getContext: () => fakeCtx,
    querySelector: () => makeEl(""),
    querySelectorAll: () => [],
    addEventListener() {},
  };
}
const els = new Map();
const doc = {
  documentElement: { dataset: { theme: "light" } },
  body: makeEl("body"),
  getElementById(id) {
    if (!els.has(id)) els.set(id, makeEl(id));
    return els.get(id);
  },
  createElement: (tag) => makeEl(tag),
  createDocumentFragment: () => makeEl("frag"),
  querySelectorAll: () => [],
};
const rafQueue = [];
const sandbox = {
  document: doc,
  window: { devicePixelRatio: 1, addEventListener() {} },
  getComputedStyle: () => ({ getPropertyValue: () => "" }),
  requestAnimationFrame: (fn) => { rafQueue.push(fn); return rafQueue.length; },
  setInterval: () => 1,
  setTimeout: (fn) => { fn(); return 1; },
  performance: { now: () => 0 },
  Math, Number, Object, Array, Set, Map, JSON, String, Boolean, isFinite, parseFloat,
};
// Capture hydrated DATA via JSON export button click
let exportedJson = null;
sandbox.Blob = function(parts) { exportedJson = parts.join(""); };
sandbox.URL = { createObjectURL: () => "blob:mock", revokeObjectURL() {} };
const origGet = doc.getElementById.bind(doc);
const clickHandlers = new Map();
doc.getElementById = (id) => {
  const el = origGet(id);
  if (!el._wrapped) {
    el._wrapped = true;
    el.addEventListener = (ev, fn) => {
      if (ev === "click") clickHandlers.set(id, fn);
    };
  }
  return el;
};

vm.runInNewContext(workbenchJs, sandbox);
while (rafQueue.length) rafQueue.shift()();
clickHandlers.get("btn-export-json")();
const hydrated = JSON.parse(exportedJson);
if (!hydrated.base_geometry || !hydrated.head_geometry) {
  throw new Error("Hydration did not populate base_geometry / head_geometry");
}
if (hydrated.base_geometry.traces.length !== 2 || hydrated.head_geometry.traces.length !== 2) {
  throw new Error("Trace count mismatch after hydration");
}
if (
  hydrated.base_geometry.components.length !== 4
  || hydrated.head_geometry.components.length !== 4
) {
  throw new Error("Component count mismatch after hydration");
}
if (hydrated.base_geometry.outline.length !== 1 || hydrated.head_geometry.outline.length !== 1) {
  throw new Error("Outline count mismatch after hydration");
}
console.log("HYDRATION_OK");
"""
    proc = subprocess.run(
        [node, "-e", harness],
        env={
            **os.environ,
            "WORKBENCH_JS": _WORKBENCH_JS,
            "VIEWER_PAYLOAD": json.dumps(viewer_payload),
        },
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    assert proc.returncode == 0, f"Node hydration harness failed: {proc.stderr}\n{proc.stdout}"
    assert "HYDRATION_OK" in proc.stdout


def test_visual_diff_zero_change_board_html_size_reduction() -> None:
    from eprjphys.vcs.visual_diff import _safe_json_for_script

    board = _make_sample_board()
    board.traces = [
        TraceSegment(
            f"NET_{i % 32}",
            "TopLayer" if i % 2 == 0 else "BottomLayer",
            (float((i % 50) * 2.0), float((i // 50) * 1.5)),
            (float((i % 50) * 2.0 + 1.5), float((i // 50) * 1.5)),
            0.2,
        )
        for i in range(3000)
    ]
    snap = snapshot_from_board_geometry(board, source_path="large_board.epro2")
    diff = compute_semantic_diff(snap, copy.deepcopy(snap))

    dedup_html = render_visual_diff_html(diff, base_label="v1", head_label="v1")
    assert "http://" not in dedup_html.lower()
    assert "https://" not in dedup_html.lower()

    parsed = _extract_embedded_viewer_data(dedup_html)
    assert parsed["base_only_geometry"] == {}
    assert parsed["head_only_geometry"] == {}
    assert len(parsed["shared_geometry"]["traces"]) == 3000

    # Compare against non-deduplicated payload with full base_geometry + head_geometry.
    legacy_payload = dict(parsed)
    legacy_payload.pop("shared_geometry", None)
    legacy_payload.pop("base_only_geometry", None)
    legacy_payload.pop("head_only_geometry", None)
    legacy_payload["base_geometry"] = diff["base_geometry"]
    legacy_payload["head_geometry"] = diff["head_geometry"]

    dedup_json_bytes = len(_safe_json_for_script(parsed).encode("utf-8"))
    legacy_json_bytes = len(_safe_json_for_script(legacy_payload).encode("utf-8"))
    dedup_html_bytes = len(dedup_html.encode("utf-8"))
    legacy_html_bytes = dedup_html_bytes - dedup_json_bytes + legacy_json_bytes

    reduction = 1.0 - (dedup_html_bytes / legacy_html_bytes)
    assert reduction >= 0.40, (
        f"Expected >= 40% HTML size reduction on zero-change board, got {reduction:.1%} "
        f"(dedup={dedup_html_bytes} B, legacy={legacy_html_bytes} B)"
    )


def test_semantic_diff_pour_keepout_spatial_equivalence_and_raw_normalization(
    monkeypatch,
) -> None:

    import eprjphys.vcs.semantic_diff_match as sdm
    from eprjphys.core.ir import CopperPolygon

    def _all_pairs_reference(
        kind: str,
        unmatched_base: list[dict[str, Any]],
        unmatched_head: list[dict[str, Any]],
    ) -> list[tuple[float, int, int, list[str]]]:
        pairs: list[tuple[float, int, int, list[str]]] = []
        for bi, b in enumerate(unmatched_base):
            for hi, h in enumerate(unmatched_head):
                score, changes = sdm._pair_similarity(kind, b, h)
                if score is not None:
                    pairs.append((score, bi, hi, changes))
        return pairs

    # Build a board with a large board-spanning ground plane (> 64 4mm grid cells) and cutouts.
    holes = tuple(
        (
            ((i % 10) * 6.0 + 2.0, (i // 10) * 6.0 + 2.0),
            ((i % 10) * 6.0 + 4.0, (i // 10) * 6.0 + 2.0),
            ((i % 10) * 6.0 + 4.0, (i // 10) * 6.0 + 4.0),
            ((i % 10) * 6.0 + 2.0, (i // 10) * 6.0 + 4.0),
        )
        for i in range(40)
    )
    board = BoardGeometry(
        name="pour_equiv",
        source_eda="jlc-eprj3",
        stackup=[
            StackupLayer(name="TopLayer", index=0, kind="copper", thickness_m=35e-6),
            StackupLayer(name="BottomLayer", index=1, kind="copper", thickness_m=35e-6),
        ],
        polygons=[
            CopperPolygon(
                net="GND",
                layer="BottomLayer",
                exterior_mm=((0.0, 0.0), (120.0, 0.0), (120.0, 100.0), (0.0, 100.0)),
                holes_mm=holes,
            )
        ],
        keepouts=[
            KeepoutRegion(
                layer="TopLayer",
                exterior_mm=((0.0, 0.0), (80.0, 0.0), (80.0, 80.0), (0.0, 80.0)),
            ),
            KeepoutRegion(
                layer="TopLayer",
                exterior_mm=((90.0, 10.0), (94.0, 10.0), (94.0, 14.0), (90.0, 14.0)),
            ),
        ],
        outline=BoardOutline(exterior_mm=((0.0, 0.0), (120.0, 0.0), (120.0, 100.0), (0.0, 100.0))),
    )
    base = snapshot_from_board_geometry(board)
    head = copy.deepcopy(base)
    head["canonical_sha256"] = "abcd1234" * 8

    # 1. Shift large ground plane (> 64 cells) + shift half the GND#cutout holes
    for p in head["geometry"]["pours"]:
        if p["net"] == "GND":
            p["points"] = [[0.0, 0.0], [118.0, 0.0], [118.0, 100.0], [0.0, 100.0]]
            p["bbox_mm"] = [0.0, 0.0, 118.0, 100.0]
        elif p["net"] == "GND#cutout" and p["id"].endswith(("1", "3", "5", "7", "9")):
            p["points"] = [[pt[0] + 0.2, pt[1]] for pt in p["points"]]
            p["bbox_mm"] = [
                p["bbox_mm"][0] + 0.2,
                p["bbox_mm"][1],
                p["bbox_mm"][2] + 0.2,
                p["bbox_mm"][3],
            ]

    # 2. Same-ID pours moved <= 5.0 mm (non-overlapping, must match) and > 5.0 mm (must not match),
    #    plus raw/unquantized coords (-0.0, 0.1+0.2, NaN, tuple points, whitespace, missing bbox)
    base["geometry"]["pours"].extend(
        [
            {
                "id": "  SAME_NEAR  ",
                "net": " VDD_3V3 ",
                "layer": " TopLayer ",
                "points": ((-0.0, 0.1 + 0.2), (2.0, 0.3), (2.0, 2.3), (0.0, 2.3)),
            },
            {
                "id": "SAME_FAR",
                "net": "VDD_3V3",
                "layer": "TopLayer",
                "points": [[10.0, 10.0], [12.0, 10.0], [12.0, 12.0], [10.0, 12.0]],
                "bbox_mm": [10.0, 10.0, 12.0, 12.0],
            },
            {
                "id": "SAME_DIFF_NET",
                "net": "SIG_A",
                "layer": "TopLayer",
                "points": [[30.0, 10.0], [32.0, 10.0], [32.0, 12.0], [30.0, 12.0]],
                "bbox_mm": [30.0, 10.0, 32.0, 12.0],
            },
            {
                "id": "WIDE_VS_SMALL",
                "net": "SIG_WIDE",
                "layer": "TopLayer",
                "points": [[0.0, 0.0], [50.0, 0.0], [50.0, 50.0], [0.0, 50.0]],
                "bbox_mm": [0.0, 0.0, 50.0, 50.0],
            },
            {
                "id": "NAN_FALLBACK",
                "net": "SIG_NAN",
                "layer": "",
                "points": [[float("nan"), float("inf")], [1.0, 0.0], [1.0, 1.0]],
                "bbox_mm": [float("nan"), 0.0, 1.0, 1.0],
            },
        ]
    )
    head["geometry"]["pours"].extend(
        [
            {
                "id": "SAME_NEAR",
                "net": "VDD_3V3",
                "layer": "TopLayer",
                "points": [[6.5, 0.3], [8.5, 0.3], [8.5, 2.3], [6.5, 2.3]],
                "bbox_mm": [6.5, 0.3, 8.5, 2.3],  # bbox distance == 4.5 mm <= 5.0 mm
            },
            {
                "id": "SAME_FAR",
                "net": "VDD_3V3",
                "layer": "TopLayer",
                "points": [[17.5, 10.0], [19.5, 10.0], [19.5, 12.0], [17.5, 12.0]],
                "bbox_mm": [17.5, 10.0, 19.5, 12.0],  # bbox distance == 5.5 mm > 5.0 mm
            },
            {
                "id": "SAME_DIFF_NET",
                "net": "SIG_B",
                "layer": "TopLayer",
                "points": [[30.1, 10.0], [32.1, 10.0], [32.1, 12.0], [30.1, 12.0]],
                "bbox_mm": [30.1, 10.0, 32.1, 12.0],
            },
            {
                "id": "WIDE_VS_SMALL_H",
                "net": "SIG_WIDE",
                "layer": "TopLayer",
                "points": [[0.0, 0.0], [26.0, 0.0], [26.0, 26.0], [0.0, 26.0]],
                "bbox_mm": [0.0, 0.0, 26.0, 26.0],  # IoU = 676 / 2500 = 0.2704 >= 0.2
            },
            {
                "id": "NAN_FALLBACK",
                "net": "SIG_NAN",
                "layer": "TopLayer",
                "points": [[0.0, 0.0], [1.0, 0.0], [1.0, 1.0]],
                "bbox_mm": [0.0, 0.0, 1.0, 1.0],
            },
        ]
    )

    # 3. Keepouts: large (> 64 cells) modified, same-ID moved <= 5.0 mm, same-ID moved > 5.0 mm,
    #    and degenerate point-bbox keepout within 1e-6 mm.
    head["geometry"]["keepouts"][0]["points"] = [
        [0.0, 0.0],
        [78.0, 0.0],
        [78.0, 80.0],
        [0.0, 80.0],
    ]
    head["geometry"]["keepouts"][1]["points"] = [
        [98.8, 10.0],
        [102.8, 10.0],
        [102.8, 14.0],
        [98.8, 14.0],
    ]  # same id K00002, distance == 4.8 mm <= 5.0 mm
    base["geometry"]["keepouts"].extend(
        [
            {
                "id": "KO_FAR",
                "layer": "TopLayer",
                "points": [[20.0, 20.0], [22.0, 20.0], [22.0, 22.0], [20.0, 22.0]],
            },
            {
                "id": "KO_DEGEN_B",
                "layer": "TopLayer",
                "points": [[5.0, 5.0]],
            },
        ]
    )
    head["geometry"]["keepouts"].extend(
        [
            {
                "id": "KO_FAR",
                "layer": "TopLayer",
                "points": [[28.0, 20.0], [30.0, 20.0], [30.0, 22.0], [28.0, 22.0]],
            },
            {
                "id": "KO_DEGEN_H",
                "layer": "TopLayer",
                "points": [[5.0, 5.0]],
            },
        ]
    )

    diff_spatial = compute_semantic_diff(base, head)

    orig_fn = sdm._candidate_pairs_spatial
    try:
        sdm._candidate_pairs_spatial = _all_pairs_reference
        diff_all_pairs = compute_semantic_diff(base, head)
    finally:
        sdm._candidate_pairs_spatial = orig_fn

    assert diff_spatial == diff_all_pairs

    # Verify expected edge-case match outcomes explicitly
    top_pours = diff_spatial["layer_diff"]["TopLayer"]["pours"]
    mod_pour_ids = {(m["base"]["id"], m["head"]["id"]) for m in top_pours["modified"]}
    assert ("SAME_NEAR", "SAME_NEAR") in mod_pour_ids
    assert ("WIDE_VS_SMALL", "WIDE_VS_SMALL_H") in mod_pour_ids
    assert ("SAME_FAR", "SAME_FAR") not in mod_pour_ids
    assert ("SAME_DIFF_NET", "SAME_DIFF_NET") not in mod_pour_ids
    # Raw NaN/Inf pour normalized identically to [0.0, 0.0], so NAN_FALLBACK is unchanged
    assert ("NAN_FALLBACK", "NAN_FALLBACK") not in mod_pour_ids

    top_kos = diff_spatial["layer_diff"]["TopLayer"]["keepouts"]
    mod_ko_ids = {(m["base"]["id"], m["head"]["id"]) for m in top_kos["modified"]}
    assert ("K00001", "K00001") in mod_ko_ids
    assert ("K00002", "K00002") in mod_ko_ids
    assert ("KO_FAR", "KO_FAR") not in mod_ko_ids

    # 4. Near-linear scaling check up to 2500 shifted <net>#cutout pour holes
    def _bench_cutouts(n_holes: int) -> tuple[float, int]:
        cutouts = tuple(
            (
                ((i % 50) * 4.0 + 1.0, (i // 50) * 4.0 + 1.0),
                ((i % 50) * 4.0 + 3.0, (i // 50) * 4.0 + 1.0),
                ((i % 50) * 4.0 + 3.0, (i // 50) * 4.0 + 3.0),
                ((i % 50) * 4.0 + 1.0, (i // 50) * 4.0 + 3.0),
            )
            for i in range(n_holes)
        )
        b_geom = BoardGeometry(
            name=f"scale_{n_holes}",
            source_eda="jlc-eprj3",
            stackup=[StackupLayer(name="BottomLayer", index=0, kind="copper", thickness_m=35e-6)],
            polygons=[
                CopperPolygon(
                    net="GND",
                    layer="BottomLayer",
                    exterior_mm=((0.0, 0.0), (210.0, 0.0), (210.0, 210.0), (0.0, 210.0)),
                    holes_mm=cutouts,
                )
            ],
            outline=BoardOutline(
                exterior_mm=((0.0, 0.0), (210.0, 0.0), (210.0, 210.0), (0.0, 210.0))
            ),
        )
        s1 = snapshot_from_board_geometry(b_geom)
        s2 = copy.deepcopy(s1)
        for p in s2["geometry"]["pours"]:
            if p["net"].endswith("#cutout"):
                p["points"] = [[round(pt[0] + 0.1, 3), pt[1]] for pt in p["points"]]
                p["bbox_mm"] = [
                    round(p["bbox_mm"][0] + 0.1, 3),
                    p["bbox_mm"][1],
                    round(p["bbox_mm"][2] + 0.1, 3),
                    p["bbox_mm"][3],
                ]
        from eprjphys.vcs import semantic_diff_match

        iou_calls = 0
        orig_iou = semantic_diff_match._bbox_iou

        def _counted_iou(a, b):
            nonlocal iou_calls
            iou_calls += 1
            return orig_iou(a, b)

        monkeypatch.setattr(semantic_diff_match, "_bbox_iou", _counted_iou)
        d = compute_semantic_diff(s1, s2)
        n_mod = len(d["layer_diff"]["BottomLayer"]["pours"]["modified"])
        assert d["layer_diff"]["BottomLayer"]["pours"]["added"] == []
        assert d["layer_diff"]["BottomLayer"]["pours"]["removed"] == []
        return iou_calls, n_mod

    calls500, mod500 = _bench_cutouts(500)
    calls2500, mod2500 = _bench_cutouts(2500)
    assert mod500 == 500
    assert mod2500 == 2500
    assert calls500 > 0
    # 5x more cutouts must scale linearly (<= 7x pairwise IoU checks, vs 25x for O(N^2)).
    assert calls2500 / calls500 < 7.0, (
        f"Non-linear matching work: 500 cutouts={calls500} IoU calls, "
        f"2500 cutouts={calls2500} IoU calls"
    )


def test_visual_diff_blink_rate_cap_reduced_motion_and_manual_step() -> None:
    """Standalone HTML diff report caps blink at 2.0 Hz, honors reduced motion, and offers manual A/B flip."""
    base_snap = _make_base_snapshot()
    head_snap = copy.deepcopy(base_snap)
    head_snap["geometry"]["traces"][0]["width_mm"] = 0.35
    diff = compute_semantic_diff(base_snap, head_snap)

    html_doc = render_visual_diff_html(
        diff,
        title="Blink Safety Check",
        base_label="v1.0",
        head_label="v1.1",
    )

    # Offline zero-URL guardrail remains intact
    assert "http://" not in html_doc.lower()
    assert "https://" not in html_doc.lower()

    # Slider attributes: 0.5-2.0 Hz range, 0.25 step, 1.0 default, Hz readout
    assert 'id="blink-speed" type="range" min="0.5" max="2.0" step="0.25" value="1.0"' in html_doc
    assert '<span id="blink-hz-val">1.0 Hz</span>' in html_doc
    assert 'max="4.0"' not in html_doc

    # Toggle aria-pressed and manual A/B flip button beside #blink-toggle
    assert 'id="blink-toggle" class="btn" aria-pressed="true"' in html_doc
    assert 'id="blink-step" class="btn"' in html_doc

    # Shared safety constants, clamping, reduced-motion, and visibilitychange hooks in embedded JS
    for token in (
        "const BLINK_MIN_HZ = 0.5;",
        "const BLINK_DEFAULT_HZ = 1.0;",
        "const BLINK_MAX_HZ = 2.0;",
        "const BLINK_STEP_HZ = 0.25;",
        "const BLINK_MIN_HALF_CYCLE_MS = 250;",
        "(prefers-reduced-motion: reduce)",
        "blinkHalfCycleMs(state.blinkHz)",
        'addEventListener("visibilitychange"',
    ):
        assert token in html_doc


@pytest.mark.node
def test_visual_diff_blink_runtime_cap_and_reduced_motion_in_node() -> None:
    """Execute embedded standalone viewer JS in Node to verify 2 Hz cap, reduced-motion pause, and A/B step."""
    import os
    import shutil
    import subprocess

    from eprjphys.vcs.visual_diff_assets import _WORKBENCH_JS

    node = shutil.which("node")
    if not node:
        return

    base = _make_base_snapshot()
    head = copy.deepcopy(base)
    head["geometry"]["traces"][0]["width_mm"] = 0.35
    diff = compute_semantic_diff(base, head)
    html_doc = render_visual_diff_html(diff, base_label="v1", head_label="v2")
    viewer_payload = _extract_embedded_viewer_data(html_doc)

    harness = r"""
const vm = require("vm");
const workbenchJs = process.env.WORKBENCH_JS;
const payload = JSON.parse(process.env.VIEWER_PAYLOAD);

function runScenario(initialReducedMotion) {
  let nowMs = 1000;
  let reducedMotion = initialReducedMotion;
  const mqlListeners = new Set();
  const docListeners = new Map();
  const intervals = [];
  const attrs = new Map();

  const fakeCtx = {
    save() {}, restore() {}, setLineDash() {}, beginPath() {}, closePath() {},
    moveTo() {}, lineTo() {}, stroke() {}, fill() {}, fillRect() {}, strokeRect() {},
    arc() {}, fillText() {}, rect() {}, clip() {}, setTransform() {},
  };
  function makeEl(id) {
    const elAttrs = {};
    attrs.set(id, elAttrs);
    const listeners = new Map();
    return {
      id,
      value: "",
      className: "",
      textContent: id === "eprjphys-diff-data" ? JSON.stringify(payload) : "",
      innerHTML: "", style: {}, dataset: {}, width: 800, height: 600,
      classList: { toggle() {}, add() {}, remove() {} },
      setAttribute(k, v) { elAttrs[k] = String(v); },
      getAttribute(k) { return elAttrs[k]; },
      appendChild() {}, removeChild() {}, click() {},
      getBoundingClientRect: () => ({ left: 0, top: 0, width: 800, height: 600 }),
      getContext: () => fakeCtx,
      querySelector: () => makeEl(""),
      querySelectorAll: () => [],
      addEventListener(ev, fn) {
        if (!listeners.has(ev)) listeners.set(ev, []);
        listeners.get(ev).push(fn);
      },
      _emit(ev, payloadEv) {
        for (const fn of (listeners.get(ev) || [])) fn(payloadEv || { currentTarget: this, target: this });
      },
    };
  }
  const els = new Map();
  const modeBtns = ["overlay", "swipe", "blink", "side-by-side"].map((m) => {
    const b = makeEl("mode-" + m);
    b.dataset.mode = m;
    return b;
  });
  const doc = {
    hidden: false,
    documentElement: { dataset: { theme: "light" } },
    body: makeEl("body"),
    getElementById(id) {
      if (!els.has(id)) els.set(id, makeEl(id));
      return els.get(id);
    },
    createElement: (tag) => makeEl(tag),
    createDocumentFragment: () => makeEl("frag"),
    querySelectorAll: (sel) => (sel === ".mode-btn" ? modeBtns : []),
    addEventListener(ev, fn) {
      if (!docListeners.has(ev)) docListeners.set(ev, []);
      docListeners.get(ev).push(fn);
    },
  };
  const sandbox = {
    document: doc,
    window: {
      devicePixelRatio: 1,
      addEventListener() {},
      matchMedia() {
        return {
          get matches() { return reducedMotion; },
          addEventListener(ev, fn) { if (ev === "change") mqlListeners.add(fn); },
          removeEventListener(ev, fn) { if (ev === "change") mqlListeners.delete(fn); },
        };
      },
    },
    getComputedStyle: () => ({ getPropertyValue: () => "" }),
    requestAnimationFrame: () => 1,
    setInterval: (fn) => { intervals.push(fn); return intervals.length; },
    setTimeout: (fn) => { fn(); return 1; },
    performance: { now: () => nowMs },
    Math, Number, Object, Array, Set, Map, JSON, String, Boolean, isFinite, parseFloat,
  };

  vm.runInNewContext(workbenchJs, sandbox);
  const toggleBtn = doc.getElementById("blink-toggle");
  const stepBtn = doc.getElementById("blink-step");
  const speedEl = doc.getElementById("blink-speed");
  const hzValEl = doc.getElementById("blink-hz-val");
  const sideEl = doc.getElementById("blink-side");
  const blinkModeBtn = modeBtns[2];
  const tickBlink = () => { for (const fn of intervals) fn(); };

  return {
    doc, toggleBtn, stepBtn, speedEl, hzValEl, sideEl, blinkModeBtn, tickBlink,
    advance(ms) { nowMs += ms; tickBlink(); },
    setReducedMotion(next) {
      reducedMotion = Boolean(next);
      mqlListeners.forEach((fn) => fn({ matches: reducedMotion }));
    },
    setHidden(next) {
      doc.hidden = Boolean(next);
      for (const fn of (docListeners.get("visibilitychange") || [])) fn({});
    },
  };
}

// 1. Reduced-motion load starts paused, manual A/B flip toggles while paused
const rm = runScenario(true);
rm.blinkModeBtn._emit("click");
if (rm.toggleBtn.textContent !== "播放" || rm.toggleBtn.getAttribute("aria-pressed") !== "false") {
  throw new Error("Expected paused Play button under reduced motion");
}
if (rm.sideEl.textContent !== "B") throw new Error("Expected initial side B");
rm.advance(2000);
if (rm.sideEl.textContent !== "B") throw new Error("Paused viewer must not auto-flip");
rm.stepBtn._emit("click");
if (rm.sideEl.textContent !== "A" || rm.toggleBtn.getAttribute("aria-pressed") !== "false") {
  throw new Error("Manual A/B step failed to flip to A while paused");
}
rm.stepBtn._emit("click");
if (rm.sideEl.textContent !== "B" || rm.toggleBtn.getAttribute("aria-pressed") !== "false") {
  throw new Error("Manual A/B step failed to flip back to B while paused");
}

// 2. Standard mode clamps > 2.0 Hz input to 2.0 Hz (>= 250ms half-cycle) and pauses on hidden / reduced-motion
const std = runScenario(false);
std.blinkModeBtn._emit("click");
if (std.toggleBtn.textContent !== "暂停" || std.toggleBtn.getAttribute("aria-pressed") !== "true") {
  throw new Error("Expected active Pause button under standard motion");
}
std.speedEl.value = "10.0";
std.speedEl._emit("input", { target: std.speedEl });
if (std.speedEl.value !== "2.0" || std.hzValEl.textContent !== "2.0 Hz") {
  throw new Error("Expected speed slider clamped to 2.0 Hz, got " + std.hzValEl.textContent);
}
std.advance(240);
if (std.sideEl.textContent !== "B") throw new Error("Flipped before 250ms minimum half-cycle");
std.advance(20);
if (std.sideEl.textContent !== "A") throw new Error("Did not flip after 260ms >= 250ms");

std.setHidden(true);
if (std.toggleBtn.textContent !== "播放" || std.toggleBtn.getAttribute("aria-pressed") !== "false") {
  throw new Error("visibilitychange hidden=true did not pause playback");
}
std.setHidden(false);
std.toggleBtn._emit("click");
if (std.toggleBtn.getAttribute("aria-pressed") !== "true") throw new Error("Failed to resume playback");
std.setReducedMotion(true);
if (std.toggleBtn.textContent !== "播放" || std.toggleBtn.getAttribute("aria-pressed") !== "false") {
  throw new Error("Runtime prefers-reduced-motion change did not pause playback");
}
console.log("BLINK_RUNTIME_OK");
"""
    proc = subprocess.run(
        [node, "-e", harness],
        env={
            **os.environ,
            "WORKBENCH_JS": _WORKBENCH_JS,
            "VIEWER_PAYLOAD": json.dumps(viewer_payload),
        },
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    assert proc.returncode == 0, f"Blink runtime harness failed: {proc.stderr}\n{proc.stdout}"
    assert "BLINK_RUNTIME_OK" in proc.stdout


class _VisualDiffA11yParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.h1_count = 0
        self.h2_count = 0
        self.h3_count = 0
        self.elements_by_id: dict[str, tuple[str, dict[str, str | None]]] = {}
        self.tablists: list[dict[str, str | None]] = []
        self.tabs: list[dict[str, str | None]] = []
        self.tabpanels: dict[str, dict[str, str | None]] = {}
        self.ecn_chips: list[dict[str, str | None]] = []
        self.bom_chips: list[dict[str, str | None]] = []
        self._in_ecn_chips = False
        self._in_bom_chips = False
        self._chip_div_depth = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr_map = dict(attrs)
        elem_id = attr_map.get("id")
        if elem_id:
            self.elements_by_id[elem_id] = (tag, attr_map)
        if tag == "h1":
            self.h1_count += 1
        elif tag == "h2":
            self.h2_count += 1
        elif tag == "h3":
            self.h3_count += 1

        role = attr_map.get("role")
        if role == "tablist":
            self.tablists.append(attr_map)
        elif role == "tab":
            self.tabs.append(attr_map)
        elif role == "tabpanel" and elem_id:
            self.tabpanels[elem_id] = attr_map

        if tag == "div" and elem_id == "ecn-chips":
            self._in_ecn_chips = True
            self._chip_div_depth = 1
        elif tag == "div" and elem_id == "bom-chips":
            self._in_bom_chips = True
            self._chip_div_depth = 1
        elif tag == "div" and (self._in_ecn_chips or self._in_bom_chips):
            self._chip_div_depth += 1
        elif tag == "button" and "chip" in (attr_map.get("class") or "").split():
            if self._in_ecn_chips:
                self.ecn_chips.append(attr_map)
            elif self._in_bom_chips:
                self.bom_chips.append(attr_map)

    def handle_endtag(self, tag: str) -> None:
        if tag == "div" and (self._in_ecn_chips or self._in_bom_chips):
            self._chip_div_depth -= 1
            if self._chip_div_depth <= 0:
                self._in_ecn_chips = False
                self._in_bom_chips = False


def _make_sample_visual_diff_for_a11y() -> dict[str, Any]:
    base = _make_base_snapshot()
    head = copy.deepcopy(base)
    head["canonical_sha256"] = "cafebabe" * 8
    for comp in head["bom"]:
        if comp["refdes"] == "C12":
            comp["value"] = "10nF"
            comp["x_mm"] = 24.4
        elif comp["refdes"] == "R1":
            comp["layer"] = "BottomLayer"
    head["netlist"]["VDD_3V3"].remove("U1.1")
    head["netlist"]["GND"].append("U1.1")
    return compute_semantic_diff(base, head)


def test_visual_diff_html_wcag22_aria_semantics_and_offline_contract() -> None:
    from eprjphys.vcs.visual_diff_assets import _WORKBENCH_CSS

    diff = _make_sample_visual_diff_for_a11y()
    doc = render_visual_diff_html(diff, title="A11y Visual Diff", base_label="rev1", head_label="rev2")

    parser = _VisualDiffA11yParser()
    parser.feed(doc)

    # Requirement 4: Single <h1>, semantic <h2>/<h3> panel headers, full :focus-visible rules
    assert parser.h1_count == 1
    assert parser.h2_count >= 3
    assert parser.h3_count >= 5
    for selector in (
        "button:focus-visible",
        "input:focus-visible",
        "textarea:focus-visible",
        "select:focus-visible",
        "summary:focus-visible",
        "[tabindex]:focus-visible",
        "canvas:focus-visible",
    ):
        assert selector in _WORKBENCH_CSS
    assert ".search-box:focus { border-color: var(--int-focus); outline: none; }" not in _WORKBENCH_CSS

    # Requirement 1: WAI-ARIA tablists, tabs (roving tabindex + aria-selected + aria-controls), and tabpanels
    assert len(parser.tablists) == 2
    mode_tab_ids = ["mode-tab-overlay", "mode-tab-swipe", "mode-tab-blink", "mode-tab-side-by-side"]
    for idx, tab_id in enumerate(mode_tab_ids):
        tag, attrs = parser.elements_by_id[tab_id]
        assert tag == "button"
        assert attrs.get("role") == "tab"
        assert attrs.get("aria-controls") == "canvas-stage"
        assert attrs.get("aria-selected") == ("true" if idx == 0 else "false")
        assert attrs.get("tabindex") == ("0" if idx == 0 else "-1")
    assert parser.tabpanels["canvas-stage"].get("aria-labelledby") == "mode-tab-overlay"

    drawer_pairs = [
        ("tab-btn-ecn", "tab-ecn"),
        ("tab-btn-bom", "tab-bom"),
        ("tab-btn-netlist", "tab-netlist"),
        ("tab-btn-physics", "tab-physics"),
        ("tab-btn-review", "tab-review"),
    ]
    for idx, (tab_id, panel_id) in enumerate(drawer_pairs):
        tag, attrs = parser.elements_by_id[tab_id]
        assert tag == "button"
        assert attrs.get("role") == "tab"
        assert attrs.get("aria-controls") == panel_id
        assert attrs.get("aria-selected") == ("true" if idx == 0 else "false")
        assert attrs.get("tabindex") == ("0" if idx == 0 else "-1")
        assert parser.tabpanels[panel_id].get("role") == "tabpanel"
        assert parser.tabpanels[panel_id].get("aria-labelledby") == tab_id

    # Requirement 2: aria-pressed / aria-expanded on all 10 toggle control groups
    expected_pressed = {
        "btn-theme": "false",
        "blink-toggle": "true",
        "btn-grid": "true",
        "btn-diff-only": "false",
        "btn-labels": "true",
        "btn-pin-mode": "false",
    }
    for btn_id, expected_val in expected_pressed.items():
        assert parser.elements_by_id[btn_id][1].get("aria-pressed") == expected_val
    assert len(parser.ecn_chips) == 5
    assert [c.get("aria-pressed") for c in parser.ecn_chips] == ["true", "false", "false", "false", "false"]
    assert len(parser.bom_chips) == 5
    assert [c.get("aria-pressed") for c in parser.bom_chips] == ["true", "false", "false", "false", "false"]
    ins_attrs = parser.elements_by_id["btn-toggle-inspector"][1]
    assert ins_attrs.get("aria-expanded") == "true"
    assert ins_attrs.get("aria-controls") == "inspector-panel"
    drw_attrs = parser.elements_by_id["btn-toggle-drawer"][1]
    assert drw_attrs.get("aria-expanded") == "true"
    assert drw_attrs.get("aria-controls") == "drawer-body"

    # Requirement 3: Programmatic accessible labels on all 5 form inputs
    for input_id in ("tree-search", "blink-speed", "pin-composer-input", "ecn-search", "bom-search"):
        _, attrs = parser.elements_by_id[input_id]
        assert (attrs.get("aria-label") or "").strip() != ""

    # Requirement 5: Swipe handle slider semantics + single-pointer non-dragging controls
    _, swipe_attrs = parser.elements_by_id["swipe-handle"]
    assert swipe_attrs.get("role") == "slider"
    assert swipe_attrs.get("tabindex") == "0"
    assert (swipe_attrs.get("aria-label") or "").strip() != ""
    assert swipe_attrs.get("aria-valuemin") == "3"
    assert swipe_attrs.get("aria-valuemax") == "97"
    assert swipe_attrs.get("aria-valuenow") == "50"
    assert "50%" in (swipe_attrs.get("aria-valuetext") or "")
    for ctrl_id in ("swipe-left", "swipe-right", "swipe-center", "btn-zoom-out", "btn-zoom-in"):
        _, ctrl_attrs = parser.elements_by_id[ctrl_id]
        assert (ctrl_attrs.get("aria-label") or "").strip() != ""

    # Requirement 6: Focusable canvases with role="img" and aria-label
    for cv_id in ("cv-main", "cv-base", "cv-head"):
        tag, cv_attrs = parser.elements_by_id[cv_id]
        assert tag == "canvas"
        assert cv_attrs.get("role") == "img"
        assert cv_attrs.get("tabindex") == "0"
        assert (cv_attrs.get("aria-label") or "").strip() != ""

    # Requirement 7: Polite live status regions on sel/mode/zoom, non-live on coord
    for status_id in ("status-sel", "status-mode", "status-zoom"):
        _, st_attrs = parser.elements_by_id[status_id]
        assert st_attrs.get("role") == "status"
        assert st_attrs.get("aria-live") == "polite"
    _, coord_attrs = parser.elements_by_id["status-coord"]
    assert coord_attrs.get("role") is None
    assert coord_attrs.get("aria-live") is None

    # Guardrail: 100% offline zero-external-URL contract preserved
    assert "http://" not in doc.lower()
    assert "https://" not in doc.lower()


@pytest.mark.browser
def test_visual_diff_keyboard_and_aria_interactions_in_chromium(tmp_path: Path) -> None:
    chrome = Path("/usr/bin/google-chrome")
    if not chrome.exists():
        pytest.skip("google-chrome not installed")
    playwright = pytest.importorskip("playwright.sync_api")

    diff = _make_sample_visual_diff_for_a11y()
    html_text = render_visual_diff_html(diff, title="A11y Browser Diff", base_label="rev1", head_label="rev2")
    out_path = tmp_path / "visual_diff_a11y.html"
    out_path.write_text(html_text, encoding="utf-8")

    with playwright.sync_playwright() as p:
        browser = p.chromium.launch(
            executable_path=str(chrome),
            headless=True,
            args=["--no-sandbox"],
        )
        page = browser.new_page(viewport={"width": 1280, "height": 900})
        page.goto(out_path.as_uri(), wait_until="load")

        # 1. Mode tablist keyboard navigation (ArrowRight, End, Home, ArrowLeft)
        overlay_tab = page.locator("#mode-tab-overlay")
        overlay_tab.focus()
        page.keyboard.press("ArrowRight")
        assert page.locator("#mode-tab-swipe").get_attribute("aria-selected") == "true"
        assert page.locator("#mode-tab-swipe").get_attribute("tabindex") == "0"
        assert overlay_tab.get_attribute("aria-selected") == "false"
        assert overlay_tab.get_attribute("tabindex") == "-1"
        assert page.locator("#canvas-stage").get_attribute("aria-labelledby") == "mode-tab-swipe"
        assert "SWIPE" in page.locator("#status-mode").inner_text()

        # 2. Swipe slider keyboard controls + single-pointer non-dragging controls
        swipe_handle = page.locator("#swipe-handle")
        swipe_handle.focus()
        page.keyboard.press("ArrowRight")
        assert swipe_handle.get_attribute("aria-valuenow") == "52"
        page.keyboard.press("PageUp")
        assert swipe_handle.get_attribute("aria-valuenow") == "62"
        page.keyboard.press("PageDown")
        assert swipe_handle.get_attribute("aria-valuenow") == "52"
        page.keyboard.press("Home")
        assert swipe_handle.get_attribute("aria-valuenow") == "3"
        page.keyboard.press("End")
        assert swipe_handle.get_attribute("aria-valuenow") == "97"
        page.locator("#swipe-center").click()
        assert swipe_handle.get_attribute("aria-valuenow") == "50"
        page.locator("#swipe-left").click()
        assert swipe_handle.get_attribute("aria-valuenow") == "45"
        page.locator("#swipe-right").click()
        assert swipe_handle.get_attribute("aria-valuenow") == "50"

        # Navigate mode tablist to Blink and toggle blink playback aria-pressed
        page.locator("#mode-tab-swipe").focus()
        page.keyboard.press("ArrowRight")
        assert page.locator("#mode-tab-blink").get_attribute("aria-selected") == "true"
        blink_btn = page.locator("#blink-toggle")
        assert blink_btn.get_attribute("aria-pressed") == "true"
        blink_btn.click()
        assert blink_btn.get_attribute("aria-pressed") == "false"

        # End -> Side-by-Side, Home -> Overlay
        page.locator("#mode-tab-blink").focus()
        page.keyboard.press("End")
        assert page.locator("#mode-tab-side-by-side").get_attribute("aria-selected") == "true"
        page.keyboard.press("Home")
        assert overlay_tab.get_attribute("aria-selected") == "true"

        # 3. Drawer tablist keyboard navigation
        ecn_tab = page.locator("#tab-btn-ecn")
        ecn_tab.focus()
        page.keyboard.press("ArrowRight")
        assert page.locator("#tab-btn-bom").get_attribute("aria-selected") == "true"
        assert "active" in (page.locator("#tab-bom").get_attribute("class") or "")
        page.keyboard.press("End")
        assert page.locator("#tab-btn-review").get_attribute("aria-selected") == "true"
        page.keyboard.press("Home")
        assert ecn_tab.get_attribute("aria-selected") == "true"

        # 4. Toggle buttons aria-pressed / aria-expanded synchronization
        for btn_id in ("btn-grid", "btn-diff-only", "btn-labels", "btn-theme"):
            btn = page.locator(f"#{btn_id}")
            before = btn.get_attribute("aria-pressed")
            btn.click()
            assert btn.get_attribute("aria-pressed") == ("false" if before == "true" else "true")
            btn.click()
            assert btn.get_attribute("aria-pressed") == before

        ins_btn = page.locator("#btn-toggle-inspector")
        assert ins_btn.get_attribute("aria-expanded") == "true"
        ins_btn.click()
        assert ins_btn.get_attribute("aria-expanded") == "false"
        ins_btn.click()
        assert ins_btn.get_attribute("aria-expanded") == "true"

        drw_btn = page.locator("#btn-toggle-drawer")
        assert drw_btn.get_attribute("aria-expanded") == "true"
        drw_btn.click()
        assert drw_btn.get_attribute("aria-expanded") == "false"
        drw_btn.click()
        assert drw_btn.get_attribute("aria-expanded") == "true"

        ecn_high = page.locator("#ecn-chips .chip[data-sev='high']")
        ecn_high.click()
        assert ecn_high.get_attribute("aria-pressed") == "true"
        assert page.locator("#ecn-chips .chip[data-sev='all']").get_attribute("aria-pressed") == "false"
        page.locator("#ecn-chips .chip[data-sev='all']").click()

        # 5. Canvas keyboard pan, zoom, reset + single-pointer zoom buttons
        cv_main = page.locator("#cv-main")
        cv_main.focus()
        zoom_before = page.locator("#status-zoom").inner_text()
        page.keyboard.press("+")
        zoom_after_plus = page.locator("#status-zoom").inner_text()
        assert zoom_after_plus != zoom_before
        assert zoom_after_plus.replace("缩放 ", "") in (cv_main.get_attribute("aria-label") or "")
        page.keyboard.press("-")
        assert page.locator("#status-zoom").inner_text() != zoom_after_plus
        page.keyboard.press("ArrowRight")
        page.keyboard.press("ArrowDown")
        page.keyboard.press("0")
        assert page.locator("#status-zoom").inner_text() == zoom_before

        page.locator("#btn-zoom-in").click()
        assert page.locator("#status-zoom").inner_text() != zoom_before
        page.locator("#btn-zoom-out").click()

        # 6. Pin mode via keyboard + Escape to close pin composer
        pin_btn = page.locator("#btn-pin-mode")
        pin_btn.click()
        assert pin_btn.get_attribute("aria-pressed") == "true"
        cv_main.focus()
        page.keyboard.press("Enter")
        assert "visible" in (page.locator("#pin-composer").get_attribute("class") or "")
        page.keyboard.press("Escape")
        assert "visible" not in (page.locator("#pin-composer").get_attribute("class") or "")
        pin_btn.click()
        assert pin_btn.get_attribute("aria-pressed") == "false"

        # 7. ECN and BOM table rows keyboard activation
        ecn_rows = page.locator("#ecn-tbody tr.clickable")
        assert ecn_rows.count() > 0
        target_row = ecn_rows.last
        assert target_row.get_attribute("tabindex") == "0"
        target_row.focus()
        page.keyboard.press("Enter")
        assert "已选" in page.locator("#status-sel").inner_text()

        page.locator("#tab-btn-bom").click()
        bom_rows = page.locator("#bom-tbody tr.clickable")
        assert bom_rows.count() > 0
        assert bom_rows.first.get_attribute("tabindex") == "0"
        bom_rows.first.focus()
        page.keyboard.press("Space")

        # 8. Visible focus indicator in both light and dark themes (keyboard modality)
        for theme in ("light", "dark"):
            if theme == "dark":
                page.locator("#btn-theme").focus()
                page.keyboard.press("Enter")
            for selector in ("#tree-search", "#cv-main", "#mode-tab-overlay"):
                page.locator(selector).focus()
                outline_style = page.evaluate("getComputedStyle(document.activeElement).outlineStyle")
                outline_width = page.evaluate("getComputedStyle(document.activeElement).outlineWidth")
                assert outline_style != "none", f"Missing focus outline on {selector} in {theme}"
                assert outline_width != "0px", f"Zero focus outline width on {selector} in {theme}"

        # 9. Automated WCAG 2.2 DOM audit (zero violations)
        audit = page.evaluate(
            """() => {
              const violations = [];
              if (document.querySelectorAll('h1').length !== 1) violations.push('h1-count');
              document.querySelectorAll('input, textarea, select').forEach(el => {
                const labelled = Boolean(
                  (el.getAttribute('aria-label') || '').trim() ||
                  (el.getAttribute('aria-labelledby') || '').trim() ||
                  el.closest('label') ||
                  (el.id && document.querySelector('label[for="' + el.id + '"]'))
                );
                if (!labelled) violations.push('unlabelled-input:' + (el.id || el.name || el.type));
              });
              document.querySelectorAll('canvas').forEach(cv => {
                const okRole = cv.getAttribute('role') === 'img';
                const okLabel = (cv.getAttribute('aria-label') || '').trim().length > 0;
                if (!okRole || cv.tabIndex < 0 || !okLabel) {
                  violations.push('canvas-a11y:' + cv.id);
                }
              });
              document.querySelectorAll('[role="tablist"]').forEach(tl => {
                const tabs = tl.querySelectorAll('[role="tab"]');
                if (!tabs.length) violations.push('empty-tablist');
                const selected = Array.from(tabs).filter(t => t.getAttribute('aria-selected') === 'true');
                if (selected.length !== 1) violations.push('tablist-selected-count');
              });
              return violations;
            }"""
        )
        assert audit == [], f"Accessibility audit violations: {audit}"

        browser.close()





