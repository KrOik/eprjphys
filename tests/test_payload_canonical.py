"""Unit tests for canonical payload compaction, float quantization, and KV-cache stability."""

from __future__ import annotations

import json
import math
import re
import tempfile
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from eprjphys.adapters.base import DrcIssue
from eprjphys.core import (
    PREC_GRID,
    PREC_MM,
    VOLATILE_KEYS,
    PowerIntent,
    PowerRailIntent,
    canonical_digest,
    compact_value,
    crossing_sort_key,
    drc_issue_sort_key,
    dumps_canonical,
    dumps_canonical_yaml,
    error_envelope,
    hotspot_sort_key,
    normalize_path_str,
    quantize_float,
    quantize_grid,
    sanitize_error_text,
    thermal_hotspot_sort_key,
    truncate_top_n,
    via_sort_key,
)
from eprjphys.patching.gate import GateOutcome
from eprjphys.patching.generator import DowngradedRecommendation, PatchGenerationResult
from eprjphys.patching.models import AdditivePatch, PatchKind
from eprjphys.report.html_report import (
    HotspotEntry,
    HtmlReportData,
    LayerFieldMap,
    ReturnPathOverlay,
    render_interactive_html_report,
)
from eprjphys.report.summary import HotspotSummary


def test_quantize_float_and_grid_suppress_neg_zero_and_non_finite() -> None:
    assert quantize_float(-0.0, 3) == 0.0
    assert not math.copysign(1.0, quantize_float(-0.0, 3) or 0.0) < 0
    assert quantize_float(-1.0e-9, 3) == 0.0
    assert quantize_float(float("nan"), 3) is None
    assert quantize_float(float("inf"), 3) is None
    assert quantize_float(float("-inf"), 3) is None
    assert quantize_float(None, 3) is None
    assert quantize_float(1.23456789, PREC_MM) == 1.235
    assert quantize_float(0.00001, 4, zero_tol=1e-12) == 0.0

    arr = np.array([[1.234, -0.0, np.nan], [np.inf, -1e-7, 2.5]], dtype=np.float64)
    g2d = quantize_grid(arr, decimals=PREC_GRID, flatten=False)
    assert g2d == [[1.23, 0.0, None], [None, 0.0, 2.5]]
    gflat = quantize_grid(arr, decimals=PREC_GRID, flatten=True)
    assert gflat == [1.23, 0.0, None, None, 0.0, 2.5]
    assert "-0.0" not in dumps_canonical(g2d)


def test_normalize_path_and_sanitize_error_text(tmp_path: Path) -> None:
    cwd = Path.cwd()
    missing = cwd / "nested" / "missing.epro2"
    # repr() doubles backslashes for the Windows paths in file errors.
    message = sanitize_error_text(str(FileNotFoundError(2, "not found", str(missing))), base=cwd)
    assert "<cwd>/nested/missing.epro2" in message
    assert str(cwd) not in message and repr(str(cwd))[1:-1] not in message
    rel = normalize_path_str(cwd / "tests" / "fixtures" / "public", base=cwd)
    assert rel == "tests/fixtures/public"
    assert "\\" not in rel

    assert normalize_path_str(tmp_path / "report.html", basename_only=True) == "report.html"
    ext_path = normalize_path_str(tmp_path / "report.html", base=cwd)
    assert "\\" not in ext_path
    assert Path(ext_path).parent == tmp_path

    tmp_file = Path(tempfile.gettempdir()) / "lceda_invoke_ab12cd34.js"
    raw_err = f"Failed reading {cwd / 'board.epcb2'} and {tmp_file} under {Path.home() / 'work'}"
    sanitized = sanitize_error_text(raw_err, base=cwd)
    assert "<cwd>/board.epcb2" in sanitized
    assert "<temp>/lceda_invoke_<tmp>.js" in sanitized
    assert "<home>/work" in sanitized

    env = error_envelope(ValueError(raw_err), base=cwd)
    assert env["ok"] is False
    assert env["error_type"] == "ValueError"
    assert "<cwd>/board.epcb2" in env["error"]


def test_compact_value_and_canonical_serialization() -> None:
    @dataclass
    class _Sample:
        b: float
        a: str | None
        tags: set[str]
        empty_list: list[int]
        flag: bool
        count: int
        elapsed_ms: float

    sample = _Sample(
        b=1.234567,
        a=None,
        tags={"z", "a"},
        empty_list=[],
        flag=False,
        count=0,
        elapsed_ms=12.34,
    )
    comp = compact_value(
        sample,
        omit_none=True,
        omit_empty=True,
        omit_defaults={"count": 0},
        keep_keys=frozenset({"flag"}),
        strip_volatile=True,
        float_decimals=3,
    )
    assert comp == {"b": 1.235, "flag": False, "tags": ["a", "z"]}
    assert "elapsed_ms" not in comp
    assert "elapsed_ms" in VOLATILE_KEYS

    # Key order invariance & compact single-line JSON
    d1 = {"z": 1, "a": {"y": -0.0, "x": np.int64(2)}}
    d2 = {"a": {"x": 2, "y": 0.0}, "z": 1}
    assert dumps_canonical(d1) == '{"a":{"x":2,"y":0.0},"z":1}'
    assert dumps_canonical(d1) == dumps_canonical(d2)
    assert canonical_digest(d1) == canonical_digest(d2)
    assert len(canonical_digest(d1, length=12)) == 12
    assert "\n" in dumps_canonical(d1, pretty=True)
    assert "\r\n" not in dumps_canonical_yaml(d1)


def test_truncate_top_n_and_total_order_sort_keys() -> None:
    hotspots = [
        {
            "layer": "TopLayer",
            "x_mm": 10.0,
            "y_mm": 5.0,
            "current_density_a_mm2": 30.0,
            "drop_mv": 10.0,
        },
        {
            "layer": "BottomLayer",
            "x_mm": 2.0,
            "y_mm": 5.0,
            "current_density_a_mm2": 30.0,
            "drop_mv": 10.0,
        },
        {
            "layer": "TopLayer",
            "x_mm": 1.0,
            "y_mm": 5.0,
            "current_density_a_mm2": 50.0,
            "drop_mv": 20.0,
        },
    ]
    kept, omitted = truncate_top_n(hotspots, 2, sort_key=hotspot_sort_key)
    assert omitted == 1
    assert [h["layer"] for h in kept] == ["TopLayer", "BottomLayer"]

    th = [
        {"layer": "TopLayer", "x_mm": 5.0, "y_mm": 1.0, "temp_c": 80.0, "temp_rise_c": 55.0},
        {"layer": "BottomLayer", "x_mm": 5.0, "y_mm": 1.0, "temp_c": 80.0, "temp_rise_c": 55.0},
    ]
    assert sorted(th, key=thermal_hotspot_sort_key)[0]["layer"] == "BottomLayer"

    vias = [
        {
            "via_id": "v2",
            "net": "VCC",
            "utilization": 1.2,
            "current_a": 2.0,
            "x_mm": 5.0,
            "y_mm": 5.0,
        },
        {
            "via_id": "v1",
            "net": "VCC",
            "utilization": 1.2,
            "current_a": 2.0,
            "x_mm": 5.0,
            "y_mm": 5.0,
        },
    ]
    assert sorted(vias, key=via_sort_key)[0]["via_id"] == "v1"

    crossings = [
        {
            "net": "USB_DP",
            "layer": "TopLayer",
            "ref_layer": "GND",
            "kind": "split_crossing",
            "severity_score": 3.0,
            "start_mm": (5.0, 1.0),
            "end_mm": (8.0, 1.0),
        },
        {
            "net": "CLK",
            "layer": "TopLayer",
            "ref_layer": "GND",
            "kind": "split_crossing",
            "severity_score": 3.0,
            "start_mm": (5.0, 1.0),
            "end_mm": (8.0, 1.0),
        },
    ]
    assert sorted(crossings, key=crossing_sort_key)[0]["net"] == "CLK"

    issues = [
        DrcIssue(rule="silk", severity="warning", message="B", x_mm=2.0, y_mm=2.0, layer="Top"),
        DrcIssue(rule="clearance", severity="error", message="A", x_mm=1.0, y_mm=1.0, layer="Top"),
    ]
    assert sorted(issues, key=drc_issue_sort_key)[0].severity == "error"


def test_model_compact_dicts_and_html_report_determinism() -> None:
    hs = HotspotSummary(
        board_name="demo",
        max_ir_drop_mv=12.34567,
        steady_temp_c=None,
        island_cell_count=0,
        return_path_crossings=0,
        top_findings=["F1", "F2"],
    )
    compact = hs.to_compact_dict(max_findings=1)
    assert compact == {
        "board_name": "demo",
        "max_ir_drop_mv": 12.346,
        "top_findings": ["F1"],
        "top_findings_omitted": 1,
    }
    assert "modeling_scope_note" not in compact

    patch = AdditivePatch(
        patch_id="p_cvia_01",
        kind=PatchKind.ADD_CURRENT_VIA,
        net="VCC_3V3",
        layer="TopLayer->Inner2_PWR",
        params={
            "x_mm": 10.123456,
            "y_mm": -0.0,
            "drill_mm": 0.3,
            "pad_mm": 0.6,
            "start_layer": "TopLayer",
            "end_layer": "Inner2_PWR",
            "refdes": None,
        },
        rationale="Long prose duplicating params",
    )
    pc = patch.to_compact_dict()
    assert "rationale" not in pc and "fallback_advice" not in pc
    assert "start_layer" not in pc["params"] and "refdes" not in pc["params"]
    assert pc["params"]["x_mm"] == 10.123 and pc["params"]["y_mm"] == 0.0

    dg = DowngradedRecommendation(
        candidate_id="widen_01",
        kind=PatchKind.WIDEN_TRACE,
        net="VCC_3V3",
        layer="TopLayer",
        x_mm=15.12345,
        y_mm=24.0,
        blocking_reason="keepout_region:TopLayer",
        advice="Verbose prose",
    )
    res_c = PatchGenerationResult(patches=[patch], downgrade_advice=[dg]).to_compact_dict(top_n=1)
    assert res_c["proposed_count"] == 1
    assert "advice" not in res_c["downgrade_advice"][0]

    gate_ok = GateOutcome(patch_id="p_cvia_01", status="applied").to_compact_dict()
    assert gate_ok == {"patch_id": "p_cvia_01", "status": "applied"}

    intent = PowerIntent(
        ambient_temp_c=25.0,
        ground_nets=["GND", "AGND"],
        rails=[PowerRailIntent(net="VCC_3V3", nominal_voltage_v=3.3000001)],
    )
    ic = intent.to_compact_dict()
    assert ic["ground_nets"] == ["AGND", "GND"]
    assert ic["rails"] == [{"net": "VCC_3V3", "nominal_voltage_v": 3.3}]

    # HTML report is byte-identical regardless of overlay/hotspot input ordering
    grid = np.array([[1.0, -0.0], [np.nan, 2.345]], dtype=float)
    o1 = ReturnPathOverlay(
        net="USB_DP",
        layer="TopLayer",
        ref_layer="Inner1_GND",
        kind="split_crossing",
        start_mm=(1.0, 2.0),
        end_mm=(3.0, 2.0),
        length_mm=2.0,
        suggested_stitching_via_mm=(1.0, 2.5),
        severity_score=3.0,
    )
    o2 = ReturnPathOverlay(
        net="CLK_P",
        layer="TopLayer",
        ref_layer="Inner1_GND",
        kind="split_crossing",
        start_mm=(1.0, 2.0),
        end_mm=(3.0, 2.0),
        length_mm=2.0,
        suggested_stitching_via_mm=(1.0, 2.5),
        severity_score=3.0,
    )
    h1 = HotspotEntry(1, "IR-Drop", "VCC", "TopLayer", 1.0, 2.0, 10.0, "mV")
    h2 = HotspotEntry(2, "IR-Drop", "VCC", "BottomLayer", 1.0, 2.0, 10.0, "mV")

    d_a = HtmlReportData(
        board_name="det_board",
        layers=[LayerFieldMap("TopLayer", 0.0, 10.0, 0.0, 10.0, ir_drop_mv=grid)],
        hotspots=[h1, h2],
        return_path_overlays=[o1, o2],
    )
    d_b = HtmlReportData(
        board_name="det_board",
        layers=[LayerFieldMap("TopLayer", 0.0, 10.0, 0.0, 10.0, ir_drop_mv=grid)],
        hotspots=[h2, h1],
        return_path_overlays=[o2, o1],
    )
    html_a = render_interactive_html_report(d_a)
    html_b = render_interactive_html_report(d_b)
    assert html_a == html_b
    match = re.search(
        r'<script id="eprjphys-data" type="application/json">(.*?)</script>', html_a, re.S
    )
    assert match is not None
    raw_json = match.group(1)
    assert "-0.0" not in raw_json
    assert '": ' not in raw_json  # compact JSON
    embedded = json.loads(raw_json)
    assert "temp_rise_c" not in embedded["layers"][0]["fields"]
    assert embedded["layers"][0]["fields"]["ir_drop_mv"] == [[1.0, 0.0], [None, 2.35]]
