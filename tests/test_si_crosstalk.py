from dataclasses import replace

import pytest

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


def _coupled_board(broad):
    stackup = [
        StackupLayer("L1", 0, "copper", 35e-6),
        StackupLayer("prepreg", 1, "dielectric", 0.12e-3, permittivity=4.2, loss_tangent=0.018),
    ]
    if broad:
        stackup.extend(
            [
                StackupLayer("L2", 2, "copper", 35e-6),
                StackupLayer(
                    "core", 3, "dielectric", 0.12e-3, permittivity=4.2, loss_tangent=0.018
                ),
            ]
        )
    stackup.append(StackupLayer("G", 4, "copper", 35e-6))
    y = 0 if broad else 0.36
    return BoardGeometry(
        "pair",
        stackup=stackup,
        traces=[
            TraceSegment("CLK", "L1", (0, 0), (50, 0), 0.18),
            TraceSegment("DATA", "L2" if broad else "L1", (0, y), (50, y), 0.18),
        ],
        polygons=[CopperPolygon("GND", "G", ((-1, -2), (51, -2), (51, 2), (-1, 2)))],
    )


def _scan(board, victim="CLK", **options):
    return scan_crosstalk(board, [victim], rise_ps=50, backend="fvm", **options)["segments"][0]


def test_forward_loss_is_separate_from_local_next_and_tone(tmp_path, monkeypatch):
    monkeypatch.setenv("EPRJPHYS_HOME", str(tmp_path))
    board = _coupled_board(False)
    options = dict(source_swings_mv={"DATA": 800}, source_tones={"DATA": {"frequency_hz": 1e6}})
    free = _scan(board, lossy=False, **options)
    row = _scan(board, **options)
    assert free["tone"] == row["tone"]
    assert row["knee_hz"] == 10e9
    assert row["next_pct"] == free["next_pct"] == pytest.approx(5.9, abs=0.15)
    assert row["fext_pct"] == pytest.approx(22.5, abs=0.5)
    assert row["fext_lossless_pct"] == free["fext_pct"]
    assert row["fext_pct"] == pytest.approx(free["fext_pct"] * row["fext_attenuation"])
    assert row["signed_fext_pct"] < 0 and row["fext_mv"] == pytest.approx(8 * row["fext_pct"])
    assert row["fext_pct"] < _scan(board, loss_tangent=0)["fext_pct"] < free["fext_pct"]
    assert _scan(board, roughness_model="groisse", rq_um=1.5)["fext_pct"] < row["fext_pct"]
    assert _scan(board, threshold_pct=25)["warning"] is False


def test_broadside_outer_air_and_homogeneous_stripline(tmp_path, monkeypatch):
    monkeypatch.setenv("EPRJPHYS_HOME", str(tmp_path))
    board = _coupled_board(True)
    row = _scan(board)
    assert row["reference_layers"] == ["G"] and not row["assumed_reference"]
    assert row["next_pct"] == pytest.approx(25, abs=1)
    assert row["fext_pct"] == pytest.approx(9.5, abs=0.5)
    assert row["modal_skew_ps"] > row["rise_ps"]
    assert _scan(board, "DATA")["fext_pct"] == pytest.approx(row["fext_pct"])
    board.stackup = [replace(s, index=4 - s.index) for s in board.stackup]
    assert _scan(board)["fext_pct"] == pytest.approx(row["fext_pct"])
    board.stackup.extend(
        [
            StackupLayer("cap", 5, "dielectric", 0.12e-3, permittivity=4.2),
            StackupLayer("G2", 6, "copper", 35e-6),
        ]
    )
    board.polygons.append(replace(board.polygons[0], layer="G2"))
    assert _scan(board)["fext_pct"] < 1e-7
    board.stackup[-2] = replace(board.stackup[-2], permittivity=2.5)
    assert _scan(board)["fext_pct"] > 1
    board.stackup[0] = replace(board.stackup[0], thickness_m=18e-6)
    assert _scan(board)["fext_pct"] == pytest.approx(_scan(board, "DATA")["fext_pct"])


def test_broadside_slotted_screen_is_not_a_continuous_plane():
    board = _coupled_board(True)
    board.stackup = [replace(layer, index=layer.index * 2) for layer in board.stackup]
    board.stackup.append(StackupLayer("shield", 3, "copper", 35e-6))
    board.polygons.append(replace(board.polygons[0], layer="shield"))
    assert not scan_crosstalk(board, ["CLK"])["segments"]
    hole = ((4, -1), (6, -1), (6, 1), (4, 1))
    board.polygons[-1] = replace(board.polygons[-1], holes_mm=(hole,))
    assert _scan(board)["fext_pct"] > 0
    # A narrow strip covers both centre lines but leaves copper exposed.
    narrow = ((-1, -0.04), (51, -0.04), (51, 0.04), (-1, 0.04))
    board.polygons[-1] = CopperPolygon("GND", "shield", narrow)
    assert _scan(board)["fext_pct"] > 0
    left = ((-1, -1), (25, -1), (25, 1), (-1, 1))
    right = ((25, -1), (51, -1), (51, 1), (25, 1))
    board.polygons[-1] = CopperPolygon("GND", "shield", left)
    board.polygons.append(CopperPolygon("VCC", "shield", right))
    assert _scan(board)["fext_pct"] > 0
    board.polygons[-1] = replace(board.polygons[-1], net="GND")
    assert not scan_crosstalk(board, ["CLK"])["segments"]
