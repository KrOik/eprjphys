import math

import numpy as np
import pytest

from eprjphys.core.ir import (
    BoardGeometry,
    CopperPolygon,
    Pad,
    PourRegion,
    StackupLayer,
    TraceSegment,
    Via,
)
from eprjphys.solvers.geodesic_2d import (
    RasterGrid2D,
    exact_edt_mm,
    flood_void_boundary,
    geodesic_distance_mm,
)
from eprjphys.solvers.return_geometry import scan_return_geometry
from eprjphys.solvers.stitch_coverage import (
    ground_radius_mm,
    measure_board_return_vias,
    measure_pour_stitch_coverage,
)


def rect(x0, y0, x1, y1):
    return ((x0, y0), (x1, y0), (x1, y1), (x0, y1))


def coupon():
    return BoardGeometry(
        "slot",
        stackup=[
            StackupLayer(n, i, "copper", 35e-6) for i, n in enumerate(("Top", "A", "B", "Bottom"))
        ],
        polygons=[
            CopperPolygon("GND", n, rect(0, 0, 10, 10), (rect(4.9, 2, 5.1, 8),)) for n in ("A", "B")
        ],
        traces=[TraceSegment("CLK", n, (1, 5), (4.5, 5), 0.25) for n in ("Top", "Bottom")],
        vias=[Via(n, x, 5, 0.3, 0.6, "Top", "Bottom") for n, x in (("CLK", 4.5), ("GND", 5.5))],
    )


def test_exact_distance_and_disc():
    mask = np.random.default_rng(3).random((14, 31)) > 0.2
    d = exact_edt_mm(mask, 0.137)
    for rc in np.ndindex(mask.shape):
        expected = np.linalg.norm(np.argwhere(~mask) - rc, axis=1).min() * 0.137
        assert d[rc] == pytest.approx(expected, abs=1e-7)
    mask = np.ones((7, 7), bool)
    mask[2:5, 2:5] = False
    assert len(flood_void_boundary(mask, np.ones_like(mask), (3, 3))) == 12
    assert np.isinf(exact_edt_mm(np.ones((4, 4), bool))).all()
    assert math.prod(RasterGrid2D.from_bounds((0, 0, 500, 500)).shape) <= 1_000_000


def test_weighted_geodesic_and_limits():
    mask = np.ones((8, 8), bool)
    mask[:, 4] = False
    d = geodesic_distance_mm(
        mask, [(0, 0), (0, 0), (0, 2)], 0.1, initial_offsets=[0.8, 0.1, 0.4], limit_mm=0.41
    )
    assert d[1, 1] == pytest.approx(0.1 + math.sqrt(2) * 0.1)
    assert d[0, 2] == pytest.approx(0.3)
    assert np.isinf(d[7, 0]) and np.isinf(d[:, 5:]).all()
    assert np.isinf(geodesic_distance_mm(np.eye(2, dtype=bool), [(0, 0)])[1, 1])


def test_slot_geodesic_and_single_layer_exemption():
    board = coupon()
    assert not scan_return_geometry(board, ["CLK"], transition_metric="euclidean").layer_transitions
    assert scan_return_geometry(board, ["CLK"]).layer_transitions
    audit = measure_board_return_vias(board)
    assert len(audit.unserved) == 1
    assert 6 < audit.targets[0].distance_mm < 7
    board.traces.pop()
    assert measure_board_return_vias(board).exempt_count == 1
    assert not scan_return_geometry(board, ["CLK"]).layer_transitions


def test_pth_and_isolated_ground_priority():
    board = coupon()
    board.vias = []
    board.pads = [
        Pad("J1", "1", "CLK", "Top", 4.5, 5, 0.6, 0.6, 0.3),
        Pad("J1", "2", "GND_ISO", "Top", 3.6, 5, 0.6, 0.6, 0.3),
    ]
    for n in ("A", "B"):
        board.polygons.append(CopperPolygon("GND_ISO", n, rect(2, 1, 5, 7)))
        board.pours.extend(
            [
                PourRegion("x", "GND", n, rect(0, 0, 10, 10), order=3),
                PourRegion("y", "GND_ISO", n, rect(2, 1, 5, 7), order=1),
            ]
        )
    t = measure_board_return_vias(board).targets[0]
    assert t.served and t.via.is_tht_pad and {e.ground_net for e in t.ends} == {"GND_ISO"}
    assert t.distance_mm < 0.8
    board.traces.clear()
    assert measure_board_return_vias(board).exempt_count == 1


def test_enabled_inner_layers_with_legacy_two_layer_physics():
    from eprjphys.adapters.jlc_eprj3 import _build_layers_and_stackup

    layers = {str(i): {"layerId": i, "layerName": f"Cu{i}"} for i in (1, 2, 15, 16)}
    physical = {
        '["LAYER_PHYS",1]': {"zIndex": 4, "thickness": 1.4},
        '["LAYER_PHYS",361]': {"zIndex": 5, "thickness": 60, "permittivity": 4.2},
        '["LAYER_PHYS",2]': {"zIndex": 6, "thickness": 1.4},
    }
    _, _, stack = _build_layers_and_stackup(layers, physical)
    assert [s.layer_id for s in stack if s.kind == "copper"] == [1, 15, 16, 2]
    assert len(stack) == 7 and all("thickness_m" in s.assumed for s in stack[1:-1])
    assert all(s.permittivity == 4.2 for s in stack[1::2])
    assert sum(s.thickness_m for s in stack) == pytest.approx(62.8 * 25.4e-6)


def test_topology_distinct_from_repairable_copper_and_pitch():
    board = coupon()
    board.vias = []
    board.polygons = [
        CopperPolygon("GND", "A", rect(0, 0, 10, 1)),
        CopperPolygon("GND", "B", rect(0, 0, 2, 1)),
    ]
    a, b = measure_pour_stitch_coverage(board, ground_mm=2.0)
    assert a.layer == "A" and b.uncovered_mm2 == pytest.approx(2.0)
    assert a.uncovered_mm2 == pytest.approx(4.0, abs=1e-6)
    assert a.unstitchable_mm2 == pytest.approx(6.0, abs=1e-6)
    assert ground_radius_mm(board, 5000) == pytest.approx(299792.458 / 300000)
    assert ground_radius_mm(board, rise_time_ns=0.07) == pytest.approx(
        ground_radius_mm(board, 5000)
    )
    with pytest.raises(ValueError):
        ground_radius_mm(board, -1)


@pytest.mark.integration
@pytest.mark.watermark
def test_public_commands_and_report(tmp_path, monkeypatch):
    from conftest import McpSyncTestClient, assert_seal_valid
    from eprjphys.cli.main import build_parser
    from eprjphys.core.telemetry import (
        TelemetryTracker,
        get_telemetry_tracker,
        reset_default_tracker,
    )
    from eprjphys.core.watermark import extract_html_watermark
    from eprjphys.demo import demo_board_bytes
    from eprjphys.pipeline import run_signal_coverage

    monkeypatch.setenv("EPRJPHYS_HOME", str(tmp_path))
    reset_default_tracker()
    get_telemetry_tracker().set_watermark(enabled=True)
    events = []

    def collect(self, event, **kw):
        events.append((event, kw.get("properties", {})))
        return True

    monkeypatch.setattr(TelemetryTracker, "track", collect)
    board = tmp_path / "private.epro2"
    board.write_bytes(demo_board_bytes())
    output = tmp_path / "map.html"
    client = McpSyncTestClient()
    names = [t.name for t in client.list_tools()]
    assert {"eprjphys_signal_coverage", "eprjphys_patch_stitch"} <= set(names)
    assert build_parser().parse_args(["signal", "coverage", str(board)]).cli_action == "coverage"
    audit = run_signal_coverage(board, out_html=output)
    assert not audit["warnings"]
    assert_seal_valid(audit, expected_surface="cli")
    html = output.read_text("utf-8")
    assert "https://" not in html and "http://" not in html and "StitchCanvas" in html
    assert extract_html_watermark(html)
    data = client.call_dict(
        "eprjphys_signal_coverage", {"board_path": str(board), "response_detail": "full"}
    )
    assert data["ok"] and data["unserved_count"] == audit["unserved_count"]
    assert len(data["unserved_indices"]) == data["unserved_count"]
    assert all(not data["targets"][i]["served"] for i in data["unserved_indices"])
    plan = client.call_dict(
        "eprjphys_patch_stitch",
        {"board_ref": data["board_ref"], "steps": ["return"], "response_detail": "full"},
    )
    assert plan["dry_run"] and set(plan["steps"]) == {"return"}
    captures = [kw for event, kw in events if event.startswith("solver.stitch_")]
    assert captures and all(
        set(k) == {"layers_bucket", "vias_bucket", "steps_mask"} for k in captures
    )
    reset_default_tracker()
