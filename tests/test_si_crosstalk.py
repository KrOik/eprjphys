from dataclasses import replace

from eprjphys.core.ir import BoardGeometry, CopperPolygon, StackupLayer, TraceSegment
from eprjphys.solvers.si_crosstalk import scan_crosstalk


def test_edge_and_broadside(tmp_path, monkeypatch):
    monkeypatch.setenv("EPRJPHYS_HOME", str(tmp_path))
    a = TraceSegment("CLK", "A", (0, 0), (30, 0), 0.18)
    b = TraceSegment("DATA", "A", (25, 0.26), (5, 0.26), 0.18)
    layers = [
        StackupLayer("A", 0, "copper", 35e-6),
        StackupLayer("fr", 1, "dielectric", 0.2e-3, permittivity=4),
        StackupLayer("B", 2, "copper", 35e-6),
    ]
    board = BoardGeometry("pair", traces=[a, b], stackup=layers)
    result = scan_crosstalk(board, ["CLK"], rise_ps=120)
    row = result["segments"][0]
    assert row["method"] in ("fem", "fvm") and row["length_mm"] == 20
    assert row["next_pct"] > 1 and row["warning"]
    assert scan_crosstalk(board, ["CLK"], rise_ps=1200)["max_next_pct"] < row["next_pct"]
    board.traces = [a, replace(a, net="DATA", layer="B")]
    assert scan_crosstalk(board, ["CLK"], rise_ps=150)["segments"][0]["coupling"] == "broadside"
    board.stackup.append(StackupLayer("shield", 1, "copper", 35e-6))
    board.polygons = [CopperPolygon("GND", "shield", ((-1, -1), (31, -1), (31, 1), (-1, 1)))]
    assert not scan_crosstalk(board, ["CLK"])["segments"]
