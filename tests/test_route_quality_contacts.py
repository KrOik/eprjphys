"""Physical contacts for terminals identified by a virtual layer in board archives."""

from dataclasses import replace

import pytest

from eprjphys.core.ir import BoardGeometry, Pad, StackupLayer, TraceSegment, Via
from eprjphys.solvers.layout_model import LayoutContext
from eprjphys.solvers.route_quality import evaluate


def board(layer):
    return BoardGeometry(
        "contacts",
        stackup=[StackupLayer(n, i, "copper", 35e-6) for i, n in enumerate(("A", "B", "C"))],
        pads=[
            Pad("J1", "1", "SIG", "Multi-Layer", 0, 0, 1, 1, drill_mm=0.4),
            Pad("U1", "1", "SIG", layer, 8, 0, 1, 1),
        ],
        traces=[TraceSegment("SIG", layer, (0, 0), (8, 0), 0.2)],
    )


def trunk(b, ends=("J1.1", "U1.1")):
    return evaluate(LayoutContext(b), trunks=[ends])["trunks"][0]


@pytest.mark.parametrize("layer", ["A", "B", "C"])
def test_plated_terminal_uses_routed_layer_in_either_direction(layer):
    b = board(layer)
    for ends in [("J1.1", "U1.1"), ("U1.1", "J1.1")]:
        row = trunk(b, ends)
        assert row["status"] == "pass"
        assert row["length_mm"] == 8
        assert row["layer_sequence"] == [layer]
        assert row["layer_changes"] == row["via_count"] == 0


def test_multilayer_branch_and_disconnected_pad():
    b = board("C")
    b.pads.append(replace(b.pads[0], refdes="R1", x_mm=4, y_mm=2))
    assert trunk(b)["status"] == "unchecked"
    b.traces.append(TraceSegment("SIG", "C", (4, 0), (4, 2), 0.2))
    row = trunk(b)
    assert row["status"] == "review"
    assert row["branches"][0]["stub_mm"] == 2
    assert row["branches"][0]["layer_changes"] == 0


def test_virtual_layer_does_not_connect_gaps_or_span_blind_via():
    b = board("C")
    b.traces[0] = replace(b.traces[0], start_mm=(1, 0))
    assert trunk(b)["status"] == "unchecked"
    b.traces.append(TraceSegment("SIG", "A", (0, 0), (1, 0), 0.2))
    b.vias = [Via("SIG", 1, 0, 0.2, 0.5, "A", "B")]
    assert trunk(b)["status"] == "unchecked"
    b.vias[0] = replace(b.vias[0], end_layer="C")
    row = trunk(b)
    assert row["via_count"] == row["layer_changes"] == 1
    assert row["layer_sequence"] == ["A", "C"]


def test_surface_pad_cannot_use_other_layers():
    b = board("C")
    for layer in ("Multi-Layer", "A"):
        b.pads[0] = replace(b.pads[0], layer=layer, drill_mm=0)
        assert trunk(b)["status"] == "unchecked"


def test_unknown_layer_and_unplated_hole_are_not_barrel_terminals():
    b = board("C")
    b.pads[0] = replace(b.pads[0], layer="unknown")
    assert trunk(b)["status"] == "unchecked"
    b.pads[0] = replace(b.pads[0], layer="Multi-Layer", plated=False)
    with pytest.raises(ValueError, match="unique pads"):
        trunk(b)
