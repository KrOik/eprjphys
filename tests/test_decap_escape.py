"""Synthetic multilayer decoupling escape length, via sharing, and regression tests."""

from __future__ import annotations

import json
import math
from dataclasses import replace

import pytest

from eprjphys.cli.main import main
from eprjphys.core.ir import (
    BoardGeometry,
    Component,
    CopperPolygon,
    Pad,
    StackupLayer,
    TraceSegment,
    Via,
)
from eprjphys.solvers import decap_escape, native_audit
from eprjphys.solvers.layout_audit import audit, compare
from eprjphys.solvers.layout_model import LayoutContext


def _four_layer_board():
    board = BoardGeometry(
        "synthetic_mlcc",
        stackup=[
            StackupLayer("F.Cu", 0, "copper", 35e-6),
            StackupLayer("D1", 1, "dielectric", 200e-6, permittivity=4.4),
            StackupLayer("In1.Cu", 2, "copper", 35e-6),
            StackupLayer("D2", 3, "dielectric", 1000e-6, permittivity=4.4),
            StackupLayer("In2.Cu", 4, "copper", 35e-6),
            StackupLayer("D3", 5, "dielectric", 200e-6, permittivity=4.4),
            StackupLayer("B.Cu", 6, "copper", 35e-6),
        ],
    )
    board.polygons = [
        CopperPolygon("GND", "In1.Cu", ((-5, -5), (45, -5), (45, 25), (-5, 25))),
        CopperPolygon("VDD_CORE", "In2.Cu", ((-5, -5), (45, -5), (45, 25), (-5, 25))),
    ]
    board.components = [
        Component(
            "U1",
            "BGA_SYN",
            "F.Cu",
            5,
            5,
            pin_functions={"A1": "VDD", "A2": "GND"},
        )
    ]
    board.pads = [
        Pad("U1", "A1", "VDD_CORE", "F.Cu", 5, 5, 0.4, 0.4),
        Pad("U1", "A2", "GND", "F.Cu", 6, 5, 0.4, 0.4),
    ]
    board.vias = [
        Via("VDD_CORE", 5, 5, 0.2, 0.45, "F.Cu", "B.Cu"),
        Via("GND", 6, 5, 0.2, 0.45, "F.Cu", "B.Cu"),
    ]
    return board


def _add_cap(board, ref, x, y, *, layer="B.Cu", pad_w=0.6, pad_h=0.6, pitch=1.2):
    board.components.append(Component(ref, "C_0402", layer, x, y, value="100n"))
    board.pads.extend(
        [
            Pad(ref, "1", "VDD_CORE", layer, x - pitch / 2, y, pad_w, pad_h),
            Pad(ref, "2", "GND", layer, x + pitch / 2, y, pad_w, pad_h),
        ]
    )


def _pad_row(report, pad_id):
    return next(p for p in report["pads"] if p["pad"] == pad_id)


def _cap_row(report, ref):
    return next(c for c in report["capacitors"] if c["ref"] == ref)


def test_five_decap_connection_classes_and_metrics():
    b = _four_layer_board()

    # C1: via_in_pad on both pads (clean pass, zero edge length)
    _add_cap(b, "C1", 2.0, 2.0)
    b.vias.extend(
        [
            Via("VDD_CORE", 1.4, 2.0, 0.2, 0.45, "F.Cu", "B.Cu"),
            Via("GND", 2.6, 2.0, 0.2, 0.45, "F.Cu", "B.Cu"),
        ]
    )

    # C2: coplanar_pour on GND pad + short direct trace_to_via on VDD pad (both pass)
    _add_cap(b, "C2", 10.0, 2.0)
    b.polygons.append(
        CopperPolygon("GND", "B.Cu", ((9.8, 0.5), (13.0, 0.5), (13.0, 3.5), (9.8, 3.5)))
    )
    b.vias.extend(
        [
            Via("VDD_CORE", 8.6, 2.0, 0.2, 0.5, "F.Cu", "B.Cu"),
            Via("GND", 11.4, 2.0, 0.2, 0.5, "F.Cu", "B.Cu"),
        ]
    )
    # Pad 1 at (9.4, 2.0), size 0.6 -> edge at 9.1. Via at (8.6, 2.0), dia 0.5 -> edge at 8.85.
    # center_to_via = 0.8 mm, edge_to_via = 0.8 - 0.3 - 0.25 = 0.25 mm <= 0.6 mm (pass).
    b.traces.append(TraceSegment("VDD_CORE", "B.Cu", (9.4, 2.0), (8.6, 2.0), 0.25))

    # C3: long serpentine trace to remote via on VDD pad + short via on GND pad
    _add_cap(b, "C3", 18.0, 2.0)
    # Pad 1 at (17.4, 2.0). Serpentine path length = 6.0 mm center.
    # Edge length = 6.0 - 0.3 (pad) - 0.25 (via) = 5.45 mm > 0.6 mm => review!
    b.vias.extend(
        [
            Via("VDD_CORE", 15.4, 2.0, 0.2, 0.5, "F.Cu", "B.Cu"),
            Via("GND", 19.4, 2.0, 0.2, 0.5, "F.Cu", "B.Cu"),
        ]
    )
    b.traces.extend(
        [
            TraceSegment("VDD_CORE", "B.Cu", (17.4, 2.0), (17.4, 4.0), 0.15),
            TraceSegment("VDD_CORE", "B.Cu", (17.4, 4.0), (15.4, 4.0), 0.15),
            TraceSegment("VDD_CORE", "B.Cu", (15.4, 4.0), (15.4, 2.0), 0.15),
            TraceSegment("GND", "B.Cu", (18.6, 2.0), (19.4, 2.0), 0.25),
        ]
    )

    # C4 & C5: shared GND via + C5.1 missing effective layer-transition via (floating stub via)
    _add_cap(b, "C4", 26.0, 2.0)
    _add_cap(b, "C5", 29.0, 2.0)
    # Shared GND via at (27.5, 2.0) between C4.2 (26.6, 2.0) and C5.2 (28.4, 2.0)
    b.pads[-2] = Pad("C5", "1", "VDD_CORE", "B.Cu", 29.6, 2.0, 0.6, 0.6)
    b.pads[-1] = Pad("C5", "2", "GND", "B.Cu", 28.4, 2.0, 0.6, 0.6)
    b.vias.extend(
        [
            Via("VDD_CORE", 24.6, 2.0, 0.2, 0.5, "F.Cu", "B.Cu"),
            Via("GND", 27.5, 2.0, 0.2, 0.5, "F.Cu", "B.Cu"),
            # Blind stub via on B.Cu only reaching B.Cu -> not an effective transition via
            Via("VDD_CORE", 30.4, 2.0, 0.2, 0.5, "B.Cu", "B.Cu"),
        ]
    )
    b.traces.extend(
        [
            TraceSegment("VDD_CORE", "B.Cu", (25.4, 2.0), (24.6, 2.0), 0.25),
            TraceSegment("GND", "B.Cu", (26.6, 2.0), (27.5, 2.0), 0.25),
            TraceSegment("GND", "B.Cu", (28.4, 2.0), (27.5, 2.0), 0.25),
            TraceSegment("VDD_CORE", "B.Cu", (29.6, 2.0), (30.4, 2.0), 0.25),
        ]
    )

    report = decap_escape.evaluate(LayoutContext(b))

    # C1: via_in_pad
    c1_1, c1_2 = _pad_row(report, "C1.1"), _pad_row(report, "C1.2")
    assert c1_1["connection_kind"] == "via_in_pad" and c1_1["status"] == "pass"
    assert c1_1["center_to_via_mm"] == 0.0 and c1_1["edge_to_via_mm"] == 0.0
    assert "In2.Cu" in c1_1["landing_layers"]
    assert "In1.Cu" in c1_2["landing_layers"]
    assert _cap_row(report, "C1")["via_pair_pitch_mm"] == pytest.approx(1.2)

    # C2: short trace_to_via + coplanar_pour -> both pass with zero noise
    c2_1, c2_2 = _pad_row(report, "C2.1"), _pad_row(report, "C2.2")
    assert c2_1["connection_kind"] == "trace_to_via" and c2_1["status"] == "pass"
    assert c2_1["center_to_via_mm"] == pytest.approx(0.8, abs=1e-4)
    assert c2_1["edge_to_via_mm"] == pytest.approx(0.25, abs=1e-3)
    assert c2_1["escape_width_mm"] == pytest.approx(0.25)
    assert c2_2["connection_kind"] == "coplanar_pour" and c2_2["status"] == "pass"
    assert c2_2["edge_to_via_mm"] == 0.0
    assert _cap_row(report, "C2")["status"] == "pass"
    assert _cap_row(report, "C2")["via_pair_pitch_mm"] == pytest.approx(2.8, abs=1e-4)

    # C3: long serpentine trace -> review; short GND -> pass
    c3_1, c3_2 = _pad_row(report, "C3.1"), _pad_row(report, "C3.2")
    assert c3_1["connection_kind"] == "trace_to_via" and c3_1["status"] == "review"
    assert c3_1["center_to_via_mm"] == pytest.approx(6.0, abs=1e-4)
    assert c3_1["edge_to_via_mm"] == pytest.approx(5.45, abs=2e-3)
    assert c3_1["escape_width_mm"] == pytest.approx(0.15)
    assert c3_2["status"] == "pass"
    assert _cap_row(report, "C3")["via_pair_pitch_mm"] == pytest.approx(4.0, abs=1e-4)

    # C4 & C5: shared_via + no_local_via
    c4_2, c5_2 = _pad_row(report, "C4.2"), _pad_row(report, "C5.2")
    assert c4_2["shared_via"] is True and c4_2["shared_with"] == ["C5.2"]
    assert c5_2["shared_via"] is True and c5_2["shared_with"] == ["C4.2"]
    assert c4_2["status"] == "pass" and c5_2["status"] == "pass"
    c5_1 = _pad_row(report, "C5.1")
    assert c5_1["connection_kind"] == "no_local_via" and c5_1["status"] == "review"
    assert c5_1["edge_to_via_mm"] is None
    assert _cap_row(report, "C5")["via_pair_pitch_mm"] is None


def test_same_layer_direct_does_not_walk_past_ic_to_remote_via():
    b = _four_layer_board()
    b.components.append(Component("C1", "C_0402", "F.Cu", 3.0, 5.0, value="100n"))
    b.pads.extend(
        [
            Pad("C1", "1", "VDD_CORE", "F.Cu", 3.6, 5.0, 0.6, 0.6),
            Pad("C1", "2", "GND", "F.Cu", 2.4, 5.0, 0.6, 0.6),
        ]
    )
    # Remove U1's local VDD via and put a distant VDD via 15 mm past U1.
    b.vias = [
        Via("VDD_CORE", 20.0, 5.0, 0.2, 0.5, "F.Cu", "B.Cu"),
        Via("GND", 1.6, 5.0, 0.2, 0.5, "F.Cu", "B.Cu"),
    ]
    b.traces = [
        TraceSegment("VDD_CORE", "F.Cu", (3.6, 5.0), (5.0, 5.0), 0.25),
        TraceSegment("VDD_CORE", "F.Cu", (5.0, 5.0), (20.0, 5.0), 0.25),
        TraceSegment("GND", "F.Cu", (2.4, 5.0), (1.6, 5.0), 0.25),
    ]
    res = audit(b)
    c1_1 = _pad_row(res["decap_escape"], "C1.1")
    c1_2 = _pad_row(res["decap_escape"], "C1.2")
    assert c1_1["connection_kind"] == "same_layer_direct" and c1_1["status"] == "pass"
    assert "decap_escape/C1.1" not in res["metrics"]
    assert c1_2["connection_kind"] == "trace_to_via" and c1_2["status"] == "pass"
    assert res["metrics"]["decap_escape/C1.2"] == pytest.approx(0.25, abs=2e-3)


def test_audit_decap_escape_regression_and_hard_limit():
    b = _four_layer_board()
    _add_cap(b, "C1", 10.0, 2.0)
    b.vias.extend(
        [
            Via("VDD_CORE", 8.6, 2.0, 0.2, 0.5, "F.Cu", "B.Cu"),
            Via("GND", 11.4, 2.0, 0.2, 0.5, "F.Cu", "B.Cu"),
        ]
    )
    b.traces.extend(
        [
            TraceSegment("VDD_CORE", "B.Cu", (9.4, 2.0), (8.6, 2.0), 0.25),
            TraceSegment("GND", "B.Cu", (10.6, 2.0), (11.4, 2.0), 0.25),
        ]
    )
    baseline = audit(b)
    assert baseline["decap_escape"]["status"] == "pass"
    assert not any("decap_escape" in f for f in baseline["functional_findings"])
    assert baseline["metrics"]["decap_escape/C1.1"] == pytest.approx(0.25, abs=2e-3)

    # Regress C1.1 by moving its via farther away.
    b_reg = replace(
        b,
        vias=[*b.vias[:-2], Via("VDD_CORE", 7.4, 2.0, 0.2, 0.5, "F.Cu", "B.Cu"), b.vias[-1]],
        traces=[TraceSegment("VDD_CORE", "B.Cu", (9.4, 2.0), (7.4, 2.0), 0.25), b.traces[1]],
    )
    reg = audit(b_reg, baseline=baseline)
    assert "decap_escape/C1.1" in reg["functional_findings"]
    cmp_out = reg["comparison"]
    assert any(m["metric"] == "decap_escape/C1.1" for m in cmp_out["regressed"])
    assert cmp_out["decision"] in {"keep_baseline", "review_tradeoff"}

    # Improving from the long escape back to short escape is detected as improved.
    imp = compare(audit(b_reg), baseline)
    assert any(m["metric"] == "decap_escape/C1.1" for m in imp["improved"])

    # Explicit max_escape_mm turns violation into blocking route_limit.
    strict_res = audit(b_reg, decap_escape_max_mm=0.5)
    assert "route_limit/decap_escape/C1.1" in strict_res["functional_findings"]
    assert strict_res["decap_escape"]["status"] == "blocked"

    with pytest.raises(ValueError):
        audit(b, decap_escape_max_mm=0.0)


def test_cli_decap_escape_max_mm_blocks_gate(tmp_path, monkeypatch, capsys):
    pcb = tmp_path / "mlcc.kicad_pcb"
    pcb.write_text(
        """(kicad_pcb
      (layers
        (0 "F.Cu" signal)
        (1 "In1.Cu" power)
        (2 "In2.Cu" power)
        (31 "B.Cu" signal))
      (setup (stackup
        (layer "F.Cu" (type "copper") (thickness 0.035))
        (layer "dielectric 1" (type "prepreg") (thickness 0.2) (epsilon_r 4.4))
        (layer "In1.Cu" (type "copper") (thickness 0.035))
        (layer "dielectric 2" (type "core") (thickness 1.0) (epsilon_r 4.4))
        (layer "In2.Cu" (type "copper") (thickness 0.035))
        (layer "dielectric 3" (type "prepreg") (thickness 0.2) (epsilon_r 4.4))
        (layer "B.Cu" (type "copper") (thickness 0.035))))
      (net 1 "VDD_CORE")
      (net 2 "GND")
      (footprint "C_0402" (layer "B.Cu") (at 10 5) (uuid "C1-id")
        (property "Reference" "C1") (property "Value" "100n")
        (fp_rect (start -1.0 -0.5) (end 1.0 0.5) (layer "B.Fab"))
        (fp_rect (start -1.2 -0.7) (end 1.2 0.7) (layer "B.CrtYd"))
        (pad "1" smd rect (at -0.6 0) (size 0.6 0.6) (layers "B.Cu") (net 1 "VDD_CORE"))
        (pad "2" smd rect (at 0.6 0) (size 0.6 0.6) (layers "B.Cu") (net 2 "GND")))
      (segment (start 9.4 5) (end 7.4 5) (width 0.2) (layer "B.Cu") (net 1))
      (segment (start 10.6 5) (end 11.4 5) (width 0.2) (layer "B.Cu") (net 2))
      (via (at 7.4 5) (size 0.5) (drill 0.2) (layers "F.Cu" "B.Cu") (net 1))
      (via (at 11.4 5) (size 0.5) (drill 0.2) (layers "F.Cu" "B.Cu") (net 2))
      (zone (net 2) (net_name "GND") (layer "In1.Cu")
        (polygon (pts (xy 0 0) (xy 20 0) (xy 20 10) (xy 0 10)))
        (filled_polygon (layer "In1.Cu") (pts (xy 0 0) (xy 20 0) (xy 20 10) (xy 0 10))))
      (zone (net 1) (net_name "VDD_CORE") (layer "In2.Cu")
        (polygon (pts (xy 0 0) (xy 20 0) (xy 20 10) (xy 0 10)))
        (filled_polygon (layer "In2.Cu") (pts (xy 0 0) (xy 20 0) (xy 20 10) (xy 0 10))))
      (gr_rect (start 0 0) (end 20 10) (layer "Edge.Cuts")))""",
        encoding="utf8",
    )
    pcb.with_suffix(".kicad_pro").write_text(
        json.dumps({"board": {"design_settings": {"rule_severities": {}}}}), encoding="utf8"
    )

    def clean(board_copy, output, *, save):
        return dict(
            kicad_version="10",
            source=board_copy.name,
            ignored_checks=[],
            violations=[],
            included_severities=["error", "warning"],
            unconnected_items=[],
        )

    monkeypatch.setattr(native_audit, "_run", clean)
    rc = main(
        [
            "board",
            "layout-audit",
            str(pcb),
            "--decap-escape-max-mm",
            "0.5",
            "--gate",
        ]
    )
    report = json.loads(capsys.readouterr().out)
    assert rc == 1 and report["status"] == "blocked"
    assert "route_limit/decap_escape/C1.1" in report["functional_findings"]
    assert report["decap_escape"]["pads"][0]["edge_to_via_mm"] == pytest.approx(1.45, abs=2e-3)
    assert math.isclose(report["conditions"]["decap_escape_max_mm"], 0.5)
