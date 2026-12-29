"""DC continuous-neck ampacity invariants and CLI integration checks."""

from __future__ import annotations

from dataclasses import replace

import pytest

from eprjphys.core.ir import (
    BoardGeometry,
    Component,
    CopperPolygon,
    Pad,
    StackupLayer,
    TraceSegment,
    Via,
)
from eprjphys.solvers.ampacity import screen_board

# ===========================================================================
# Source: test_ampacity.py
# ===========================================================================


def board():
    return BoardGeometry(
        "fixture",
        stackup=[
            StackupLayer(name, i, "copper", 35e-6)
            for i, name in enumerate(("top", "inner", "bottom"))
        ],
    )


def pad(ref, pin, net, x, y=0):
    return Pad(ref, str(pin), net, "top", x, y, 2, 2)


def line(net, x, x2, width, y=0):
    return TraceSegment(net, "top", (x, y), (x2, y), width)


def rail():
    b = board()
    b.pads = [pad("J8", 1, "bus", 0), pad("J9", 1, "bus", 16)]
    b.traces = [line("bus", 0, 6, 2), line("bus", 6, 10, 0.35), line("bus", 10, 16, 2)]
    return b


def explicit(b, amps=2):
    return screen_board(b, paths=[("J8.1", "J9.1", amps)])["paths"][0]


@pytest.mark.analytical
def test_neck_continuous_not_nominal_width():
    b = rail()
    r = explicit(b)
    assert r["status"] == "fail"
    assert r["width_mm"] == pytest.approx(0.35, abs=0.001)
    assert 6 < r["neck_hint_mm"][0] < 10
    b.traces.extend(b.traces.copy())
    assert explicit(b)["width_mm"] == r["width_mm"]
    b.polygons.append(CopperPolygon("bus", "top", ((4, -1), (12, -1), (12, 1), (4, 1))))
    assert explicit(b)["status"] == "pass"
    b.polygons[0] = replace(b.polygons[0], holes_mm=(((7, -0.8), (9, -0.8), (9, 0.8), (7, 0.8)),))
    assert explicit(b)["status"] == "fail"


@pytest.mark.analytical
def test_drill_void_and_layer_derating():
    b = rail()
    b.traces = [line("bus", 0, 16, 1)]
    assert explicit(b)["status"] == "pass"
    b.vias = [Via("bus", 8, 0, 0.5, 1, "top", "bottom")]
    assert explicit(b)["status"] == "fail"
    b.vias = []
    b.pads = [replace(p, layer="inner") for p in b.pads]
    b.traces = [replace(b.traces[0], layer="inner")]
    assert explicit(b)["status"] == "fail"
    b.pads[-1] = replace(b.pads[-1], layer="bottom")
    assert explicit(b)["status"] == "unknown"


@pytest.mark.analytical
def test_not_evaluated_is_not_pass():
    b = rail()
    assert screen_board(b)["status"] == "unknown"
    b.traces.clear()
    assert explicit(b)["status"] == "unknown"
    for invalid in [0, -1, float("nan"), float("inf")]:
        with pytest.raises(ValueError):
            explicit(b, invalid)
    with pytest.raises(ValueError):
        screen_board(b, paths=[("J8.1", "J9.2", 1)])


@pytest.mark.analytical
def test_disk_rim_at_small_pad_cannot_certify_a_flare():
    b = rail()
    b.pads[0] = replace(b.pads[0], width_mm=0.25, height_mm=0.25)
    b.traces = [line("bus", 0, 2, 0.2), line("bus", 1.05, 16, 2)]
    row = explicit(b)
    assert row["margin_a"] > 0
    assert row["status"] == "unknown"
    assert "flare" in row["reason"]


@pytest.mark.analytical
def test_series_connector_and_return():
    b = board()
    b.components = [
        Component(r, r, "top", 0, 0, value=v)
        for r, v in [("J8", "Conn_01x02"), ("R23", "0R"), ("J9", "Conn_01x02")]
    ]
    b.pads = [
        pad("J8", 1, "raw", 0),
        pad("R23", 1, "raw", 4),
        pad("R23", 2, "rail", 7),
        pad("J9", 1, "rail", 12),
        pad("J8", 2, "GND", 0, 5),
        pad("J9", 2, "GND", 12, 5),
    ]
    b.traces = [line("raw", 0, 4, 2), line("rail", 7, 12, 2), line("GND", 0, 12, 2, 5)]
    result = screen_board(b, ratings={"J8": 2}, loads={"J9": 1})
    assert result["status"] == "pass", result
    assert [r["role"] for r in result["paths"]] == ["series", "load", "return"]
    assert screen_board(b, ratings={"J8": 1}, loads={"J9": 2})["status"] == "fail"


def regulator():
    b = board()
    b.components = [
        Component(
            "U7", "a", "top", 0, 0, value="LDO", pin_functions={"1": "VIN", "2": "VOUT", "3": "GND"}
        ),
        Component("C97", "b", "top", 8, 0, value="1u"),
        Component("C22", "c", "top", 8, 5, value="1u"),
    ]
    b.pads = [
        pad("U7", 1, "raw", 0),
        pad("U7", 2, "rail", 0, 5),
        pad("U7", 3, "GND", 0, 10),
        pad("C97", 1, "raw", 8),
        pad("C97", 2, "GND", 8, 10),
        pad("C22", 1, "rail", 8, 5),
        pad("C22", 2, "GND", 13, 10),
    ]
    b.traces = [line("raw", 0, 8, 2), line("rail", 0, 8, 0.3, 5), line("GND", 0, 13, 2, 10)]
    return b


@pytest.mark.analytical
def test_parallel_named_sources_keep_full_load_and_exclude_straps():
    b = regulator()
    b.components[0] = replace(
        b.components[0], pin_functions={"1": "VIN", "2": "VOUT", "3": "GND", "4": "VIN", "5": "EN"}
    )
    b.pads.extend([pad("U7", 4, "raw", 2), pad("U7", 5, "raw", 4)])
    result = screen_board(b, ratings={"U7": 0.2})
    candidates = [row for row in result["paths"] if row["role"] == "input"]
    assert {p["from"] for p in candidates} == {"U7.1", "U7.4"}
    assert all(p["demand_a"] == 0.2 and len(p["parallel_terminals"]) == 2 for p in candidates)
    b.components[0] = replace(
        b.components[0], pin_functions={**b.components[0].pin_functions, "5": "UNKNOWN"}
    )
    assert any(
        "ambiguous source" in issue for issue in screen_board(b, ratings={"U7": 0.2})["unresolved"]
    )


@pytest.mark.analytical
def test_missing_load_conditional_and_conflicting_evidence():
    b = regulator()
    assert screen_board(b)["status"] == "unknown"
    report = screen_board(b, descriptions={"U7": "1800mA LDO regulator"})
    assert report["stages"][0]["missing_load"]
    assert report["stages"][0]["rating_a"] == 1.8
    assert report["status"] == "fail"
    assert report["paths"][0]["to"] == "C22.1"
    assert screen_board(b, ratings={"U7": 0.2})["status"] == "pass"
    assert screen_board(b, descriptions={"U7": "2A peak regulator"})["status"] == "unknown"


@pytest.mark.analytical
def test_reservoir_reranked_after_edit():
    b = regulator()
    b.components.append(Component("C44", "d", "top", 4, 5, value="1u"))
    b.pads.extend([pad("C44", 1, "rail", 4, 5), pad("C44", 2, "GND", 4, 10)])
    b.traces.append(line("rail", 0, 4, 2, 5))
    report = screen_board(b, ratings={"U7": 2})
    assert report["paths"][0]["to"] == "C44.1"
    assert report["status"] == "pass"


@pytest.mark.integration
@pytest.mark.parametrize(
    ("rating", "status", "code"),
    [("200mA", "pass", 0), ("3A", "fail", 1), ("2A peak", "unknown", 2)],
)
def test_cli_strict_adjacent_sheet(tmp_path, monkeypatch, capsys, rating, status, code):
    import json

    from eprjphys.adapters import jlc_schematic
    from eprjphys.cli.main import main

    (tmp_path / "supply.kicad_sch").write_text(f'''(kicad_sch
      (lib_symbols (symbol "Power:Reg" (property "Description" "{rating} LDO regulator")))
      (symbol (lib_id "Power:Reg") (property "Reference" "U7") (property "Value" "LDO")))''')
    monkeypatch.setattr("eprjphys.adapters.load_board", lambda _: regulator())
    monkeypatch.setattr(jlc_schematic, "extract_project_pinout", lambda *args, **kwargs: None)
    assert (
        main(
            [
                "board",
                "ampacity",
                str(tmp_path / "demo.kicad_pcb"),
                "--sheet",
                "supply.kicad_sch",
                "--strict",
            ]
        )
        == code
    )
    assert json.loads(capsys.readouterr().out)["status"] == status


@pytest.mark.analytical
def test_unmatched_sheet_does_not_supply_a_rating(tmp_path):
    from eprjphys.solvers.ampacity import _sheet_ratings

    p = tmp_path / "unrelated.kicad_sch"
    p.write_text("""(kicad_sch (symbol (property "Reference" "U7")
       (property "Value" "another part") (property "Description" "1A LDO regulator")))""")
    assert not _sheet_ratings(regulator(), p)


def _isolated_stage_board():
    b = board()
    b.components = [
        Component(
            "U1",
            "iso_dc",
            "top",
            8,
            0,
            value="ISO_DCDC",
            pin_functions={"1": "VIN", "2": "GND_IN", "3": "VOUT", "4": "GND_OUT"},
        ),
        Component("J1", "conn_in", "top", 0, 0, value="Conn_01x02"),
        Component("C2", "cap_out", "top", 16, 0, value="10u"),
    ]
    b.pads = [
        pad("J1", 1, "PRI_5V", 0, 0),
        pad("J1", 2, "GND_IN", 0, 5),
        pad("U1", 1, "PRI_5V", 8, 0),
        pad("U1", 2, "GND_IN", 8, 5),
        pad("U1", 3, "SEC_5V", 10, 0),
        pad("U1", 4, "GND_OUT", 10, 5),
        pad("C2", 1, "SEC_5V", 16, 0),
        pad("C2", 2, "GND_OUT", 16, 5),
    ]
    b.traces = [
        line("PRI_5V", 0, 8, 2.0, 0),
        line("GND_IN", 0, 8, 2.0, 5),
        line("SEC_5V", 10, 16, 2.0, 0),
        line("GND_OUT", 10, 16, 2.0, 5),
    ]
    return b


@pytest.mark.analytical
def test_isolated_converter_explicit_input_paths():
    b = _isolated_stage_board()
    base = screen_board(b, ratings={"U1": 1.0})
    assert base["status"] == "unknown"
    assert any("input current needs conversion ratio" in g for g in base["unresolved"])

    partial = screen_board(b, ratings={"U1": 1.0}, paths=[("J1.1", "U1.1", 1.2)])
    assert partial["status"] == "unknown"
    assert any("GND_IN" in g for g in partial["unresolved"])
    assert "input_coverage" not in partial["stages"][0]

    # Reversed endpoint ordering on the return leg must still resolve input coverage.
    full = screen_board(
        b,
        ratings={"U1": 1.0},
        paths=[("J1.1", "U1.1", 1.2), ("U1.2", "J1.2", 1.2)],
    )
    assert full["status"] == "pass", full
    assert not full["unresolved"]
    assert full["stages"][0]["input_coverage"] == "explicit_paths"
    assert len(full["stages"][0]["explicit_input_paths"]) == 2

    # Insufficient copper on an explicit input path must still fail.
    b.traces[0] = line("PRI_5V", 0, 8, 0.15, 0)
    failed = screen_board(
        b,
        ratings={"U1": 1.0},
        paths=[("J1.1", "U1.1", 1.2), ("U1.2", "J1.2", 1.2)],
    )
    assert failed["status"] == "fail"
    assert failed["stages"][0]["input_coverage"] == "explicit_paths"


@pytest.mark.analytical
def test_boost_converter_explicit_input_paths():
    b = board()
    b.components = [
        Component(
            "U2",
            "boost_ic",
            "top",
            10,
            0,
            value="MT3608",
            pin_functions={"1": "SW", "2": "GND", "3": "VIN", "4": "VOUT"},
        ),
        Component("L1", "ind", "top", 5, 0, value="4.7uH"),
        Component(
            "D1",
            "diode",
            "top",
            14,
            0,
            value="SS34",
            pin_functions={"1": "A", "2": "K"},
        ),
        Component("J1", "conn", "top", 0, 0, value="Conn_01x02"),
        Component("C3", "cap", "top", 20, 0, value="10u"),
    ]
    b.pads = [
        pad("J1", 1, "VIN", 0, 0),
        pad("J1", 2, "GND", 0, 6),
        pad("L1", 1, "VIN", 4, 0),
        pad("L1", 2, "SW", 7, 0),
        pad("U2", 1, "SW", 10, 0),
        pad("U2", 2, "GND", 10, 6),
        pad("U2", 3, "VIN", 10, -4),
        pad("D1", 1, "SW", 13, 0),
        pad("D1", 2, "VOUT", 16, 0),
        pad("C3", 1, "VOUT", 20, 0),
        pad("C3", 2, "GND", 20, 6),
    ]
    b.traces = [
        line("VIN", 0, 4, 2.5, 0),
        line("SW", 7, 13, 2.5, 0),
        line("VOUT", 16, 20, 2.5, 0),
        line("GND", 0, 20, 2.5, 6),
    ]
    missing_all = screen_board(b, ratings={"U2": 1.0})
    assert missing_all["stages"][0]["kind"] == "boost"
    assert missing_all["status"] == "unknown"
    assert any("input current needs conversion ratio" in g for g in missing_all["unresolved"])

    missing_sw = screen_board(
        b,
        ratings={"U2": 1.0},
        paths=[("J1.1", "L1.1", 2.0), ("U2.2", "J1.2", 2.0)],
    )
    assert missing_sw["status"] == "unknown"
    assert any("SW" in g for g in missing_sw["unresolved"])

    covered = screen_board(
        b,
        ratings={"U2": 1.0},
        paths=[("J1.1", "L1.1", 2.0), ("U2.2", "J1.2", 2.0), ("U2.1", "L1.2", 2.0)],
    )
    assert covered["status"] == "pass", covered
    assert not covered["unresolved"]
    assert covered["stages"][0]["input_coverage"] == "explicit_paths"


@pytest.mark.analytical
def test_multipad_equipotential_terminal_and_inner_pth_only():
    b = board()
    # Multi-pad SMD terminal M1.3 (4 same-net pads) to single-pad J1.1 with local heating.
    b.pads = [Pad("M1", "3", "bus_a", "top", 0, y, 1.5, 0.7) for y in (-1.5, -0.5, 0.5, 1.5)] + [
        Pad("J1", "1", "bus_a", "top", 10, 0, 2.0, 4.0)
    ]
    b.polygons = [CopperPolygon("bus_a", "top", ((-1, -2.2), (11, -2.2), (11, 2.2), (-1, 2.2)))]
    report = screen_board(b, paths=[("M1.3", "J1.1", 3.0)], heating=True)
    row = report["paths"][0]
    assert row["status"] == "pass", row
    assert row["terminal_pads"] == [4, 1]
    assert row["connected_pads"] == [4, 1]
    assert row["local_heating"]["status"] in {"review", "blocked"}
    assert all("squares" in m for m in row["local_heating"]["meshes"])

    # Disconnecting one pad in M1.3 updates connected_pads accurately.
    b.pads[0] = replace(b.pads[0], y_mm=-6.0)
    partial = screen_board(b, paths=[("M1.3", "J1.1", 3.0)])["paths"][0]
    assert partial["terminal_pads"] == [4, 1]
    assert partial["connected_pads"] == [3, 1]

    # Mixed SMD + PTH terminal: inner layer must only credit real PTH annular rings, never SMD.
    b2 = board()
    b2.pads = [
        Pad("M1", "2", "bus_b", "top", 0, 0, 4.0, 6.0),
        *(
            Pad("M1", "2", "bus_b", "top", dx, dy, 0.7, 0.7, drill_mm=0.3, plated=True)
            for dx in (-1.0, 0.0, 1.0)
            for dy in (1.6, 2.4)
        ),
        Pad("M2", "2", "bus_b", "top", 14, 0, 4.0, 6.0),
        *(
            Pad("M2", "2", "bus_b", "top", 14 + dx, dy, 0.7, 0.7, drill_mm=0.3, plated=True)
            for dx in (-1.0, 0.0, 1.0)
            for dy in (1.6, 2.4)
        ),
    ]
    b2.traces = [TraceSegment("bus_b", "top", (0, 0), (14, 0), 0.5)]
    # Inner polygon sits strictly under the surface SMD pads (y in [-2.5, -0.5]), missing all PTHs.
    b2.polygons = [
        CopperPolygon("bus_b", "inner", ((-1.5, -2.5), (15.5, -2.5), (15.5, -0.5), (-1.5, -0.5)))
    ]
    no_inner = screen_board(b2, paths=[("M1.2", "M2.2", 4.0)])["paths"][0]
    assert no_inner["terminal_pads"] == [7, 7]
    assert [br["layer"] for br in no_inner["multilayer"]["branches"]] == ["top"]

    # Adding inner copper that actually contacts the PTH rings enables the inner parallel branch.
    b2.polygons.append(
        CopperPolygon("bus_b", "inner", ((-1.5, 1.0), (15.5, 1.0), (15.5, 3.0), (-1.5, 3.0)))
    )
    with_inner = screen_board(b2, paths=[("M1.2", "M2.2", 4.0)])["paths"][0]
    assert {br["layer"] for br in with_inner["multilayer"]["branches"]} == {"top", "inner"}

    # Same pin number on distinct nets must still raise ValueError.
    b3 = rail()
    b3.pads.append(Pad("J8", "1", "other_net", "top", 0, 4, 2, 2))
    with pytest.raises(ValueError):
        screen_board(b3, paths=[("J8.1", "J9.1", 1.0)])


@pytest.mark.analytical
def test_pad_gap_mm_single_and_multipad_terminals():
    # Single-pad terminal: compact vs stretched spacing preserves width/status while updating gap.
    compact = board()
    compact.pads = [pad("J10", 1, "bus_s", 0, 0), pad("J11", 1, "bus_s", 5, 0)]
    compact.traces = [line("bus_s", 0, 5, 2.0)]
    row_compact = screen_board(compact, paths=[("J10.1", "J11.1", 2.0)])["paths"][0]
    assert row_compact["status"] == "pass"
    assert row_compact["pad_gap_mm"] == pytest.approx(3.0, abs=1e-3)

    stretched = board()
    stretched.pads = [pad("J10", 1, "bus_s", 0, 0), pad("J11", 1, "bus_s", 14, 0)]
    stretched.traces = [line("bus_s", 0, 14, 2.0)]
    row_stretched = screen_board(stretched, paths=[("J10.1", "J11.1", 2.0)])["paths"][0]
    assert row_stretched["status"] == "pass"
    assert row_stretched["width_mm"] == row_compact["width_mm"]
    assert row_stretched["margin_a"] == row_compact["margin_a"]
    assert row_stretched["pad_gap_mm"] == pytest.approx(12.0, abs=1e-3)
    assert row_stretched["pad_gap_mm"] > row_compact["pad_gap_mm"]

    # Diagonal offset and unrouted path still report exact edge-to-edge distance.
    diag = board()
    diag.pads = [pad("J10", 1, "bus_s", 0, 0), pad("J11", 1, "bus_s", 5, 4)]
    row_diag = screen_board(diag, paths=[("J10.1", "J11.1", 2.0)])["paths"][0]
    assert row_diag["status"] == "unknown"
    assert row_diag["pad_gap_mm"] == pytest.approx(3.606, abs=1e-3)

    # Multi-pad equipotential terminals use the full pad-shape union for nearest edge distance.
    mp_compact = board()
    mp_compact.pads = [
        Pad("T1", "1", "bus_m", "top", 0.0, -1.5, 1.0, 0.8),
        Pad("T1", "1", "bus_m", "top", 0.0, 0.0, 1.0, 0.8),
        Pad("T1", "1", "bus_m", "top", 1.5, 1.5, 1.0, 0.8),
        Pad("T2", "1", "bus_m", "top", 5.0, -1.5, 1.0, 0.8),
        Pad("T2", "1", "bus_m", "top", 5.0, 1.5, 1.0, 0.8),
    ]
    mp_compact.polygons = [
        CopperPolygon("bus_m", "top", ((-1.0, -2.5), (6.0, -2.5), (6.0, 2.5), (-1.0, 2.5)))
    ]
    row_mp_compact = screen_board(mp_compact, paths=[("T1.1", "T2.1", 2.5)])["paths"][0]
    assert row_mp_compact["status"] == "pass"
    assert row_mp_compact["terminal_pads"] == [3, 2]
    assert row_mp_compact["pad_gap_mm"] == pytest.approx(2.5, abs=1e-3)

    mp_stretched = board()
    mp_stretched.pads = [
        Pad("T1", "1", "bus_m", "top", 0.0, -1.5, 1.0, 0.8),
        Pad("T1", "1", "bus_m", "top", 0.0, 0.0, 1.0, 0.8),
        Pad("T1", "1", "bus_m", "top", 1.5, 1.5, 1.0, 0.8),
        Pad("T2", "1", "bus_m", "top", 9.0, -1.5, 1.0, 0.8),
        Pad("T2", "1", "bus_m", "top", 9.0, 1.5, 1.0, 0.8),
    ]
    mp_stretched.polygons = [
        CopperPolygon("bus_m", "top", ((-1.0, -2.5), (10.0, -2.5), (10.0, 2.5), (-1.0, 2.5)))
    ]
    row_mp_stretched = screen_board(mp_stretched, paths=[("T1.1", "T2.1", 2.5)])["paths"][0]
    assert row_mp_stretched["status"] == "pass"
    assert row_mp_stretched["pad_gap_mm"] == pytest.approx(6.5, abs=1e-3)

    # Touching edges report zero gap.
    mp_touch = board()
    mp_touch.pads = [
        Pad("T1", "1", "bus_m", "top", 1.5, 1.5, 1.0, 0.8),
        Pad("T2", "1", "bus_m", "top", 2.5, 1.5, 1.0, 0.8),
    ]
    mp_touch.traces = [line("bus_m", 1.5, 2.5, 0.8, 1.5)]
    row_mp_touch = screen_board(mp_touch, paths=[("T1.1", "T2.1", 1.0)])["paths"][0]
    assert row_mp_touch["pad_gap_mm"] == 0.0
