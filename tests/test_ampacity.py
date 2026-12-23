"""Synthetic boards, independent of vendor parts and public benchmarks."""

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


def test_disk_rim_at_small_pad_cannot_certify_a_flare():
    b = rail()
    b.pads[0] = replace(b.pads[0], width_mm=0.25, height_mm=0.25)
    b.traces = [line("bus", 0, 2, 0.2), line("bus", 1.05, 16, 2)]
    row = explicit(b)
    assert row["margin_a"] > 0
    assert row["status"] == "unknown"
    assert "flare" in row["reason"]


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


def test_reservoir_reranked_after_edit():
    b = regulator()
    b.components.append(Component("C44", "d", "top", 4, 5, value="1u"))
    b.pads.extend([pad("C44", 1, "rail", 4, 5), pad("C44", 2, "GND", 4, 10)])
    b.traces.append(line("rail", 0, 4, 2, 5))
    report = screen_board(b, ratings={"U7": 2})
    assert report["paths"][0]["to"] == "C44.1"
    assert report["status"] == "pass"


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


def test_unmatched_sheet_does_not_supply_a_rating(tmp_path):
    from eprjphys.solvers.ampacity import _sheet_ratings

    p = tmp_path / "unrelated.kicad_sch"
    p.write_text("""(kicad_sch (symbol (property "Reference" "U7")
       (property "Value" "another part") (property "Description" "1A LDO regulator")))""")
    assert not _sheet_ratings(regulator(), p)
