"""Library through vias are component geometry, bound by primitive ID only."""

import json
import zipfile

import pytest

from eprjphys.adapters.jlc_eprj3 import load_jlc_board
from eprjphys.core.units import MIL_TO_MM


def _load(tmp_path, *, fields=None, pad_id="v1", pin="v1", collision=False, unassigned=False):
    records = []

    def record(kind, rid, **payload):
        header = {"type": kind, "id": rid}
        records.append(f"{json.dumps(header)}||{json.dumps(payload)}|\n")

    record("DOCHEAD", "", docType="FOOTPRINT", uuid="fp")
    record("CANVAS", "canvas", originX=10, originY=20)
    via = dict(
        centerX=12,
        centerY=28,
        viaType="NORMAL",
        holeDiameter=4,
        viaDiameter=8,
        topSolderExpansion=-1000,
        bottomSolderExpansion=-1000,
        netName="LIBRARY",
    )
    record("VIA", "v1", **{**via, **(fields or {})})
    record("PAD", "v1" if collision else "p1", num="1", centerX=4, centerY=8)
    record("DOCHEAD", "", docType="PCB")
    for ref, side, net in (("U1", 1, "GND"), ("U2", 2, "AGND")):
        record("COMPONENT", ref, x=100, y=200, angle=90, layerId=side, attrs={"Footprint": "fp"})
        record(
            "PAD_NET", json.dumps(["PAD_NET", ref, pin, pad_id]), padNet="" if unassigned else net
        )

    path = tmp_path / "thermal.epro2"
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr("project.epru", "".join(records))
    return load_jlc_board(path)


def test_component_via_uses_instance_net_and_exact_barrel(tmp_path):
    board = _load(tmp_path)
    assert not board.parse_warnings
    assert len(board.vias) == len(board.pads) == 2
    for pad, via, x, net in zip(board.pads, board.vias, (92, 108), ("GND", "AGND"), strict=True):
        assert pad.plated and not pad.is_placeholder and via.is_tht_pad
        assert pad.is_footprint_via and not pad.is_netlist_pin
        assert pad.copper_polygons and pad.drill_outline_mm
        assert (pad.x_mm, pad.y_mm) == pytest.approx((x * MIL_TO_MM, 202 * MIL_TO_MM))
        assert (via.x_mm, via.y_mm) == (pad.x_mm, pad.y_mm)
        assert via.net == pad.net == net
        assert via.drill_mm == pad.drill_mm == 4 * MIL_TO_MM
        assert via.pad_mm == 8 * MIL_TO_MM
        assert via.solder_mask_expansion_mm == pad.solder_mask_expansion_mm == -25.4


@pytest.mark.parametrize(
    "fields",
    [
        {"viaType": "BLIND"},
        {"viaType": None},
        {"bottomSolderExpansion": 2},
        {"startLayerId": 1, "endLayerId": 15},
        {"centerY": None},
        {"viaDiameter": 4},
        {"holeDiameter": 0},
        {"unusedInnerLayers": [15]},
    ],
)
def test_invalid_via_retains_placeholder(tmp_path, fields):
    board = _load(tmp_path, fields=fields)
    assert any("footprint VIA" in w for w in board.parse_warnings)
    assert not board.vias
    assert len(board.pads) == 2 and all(p.is_placeholder for p in board.pads)


@pytest.mark.parametrize("binding", [{"pad_id": "p1"}, {"pin": "1"}, {"collision": True}])
def test_ambiguous_via_never_falls_back_to_numbered_pad(tmp_path, binding):
    board = _load(tmp_path, **binding)
    assert not board.vias
    assert len(board.pads) == 2 and all(p.is_placeholder for p in board.pads)


def test_unassigned_via_does_not_inherit_library_net(tmp_path):
    board = _load(tmp_path, unassigned=True)
    assert len(board.vias) == 2
    assert all(v.is_tht_pad and not v.net for v in board.vias)
    assert all(not p.net for p in board.pads)


def test_bare_footprint_drill_retains_geometry_without_inventing_copper_or_pin(tmp_path):
    fields = {"holeDiameter": 125.9842, "viaDiameter": 125.9842, "netName": ""}
    board = _load(tmp_path, fields=fields, unassigned=True)
    assert len(board.pads) == 2 and not board.vias
    for pad, x in zip(board.pads, (92, 108), strict=True):
        assert pad.drill_mm == pytest.approx(3.2)
        assert (pad.x_mm, pad.y_mm) == pytest.approx((x * MIL_TO_MM, 202 * MIL_TO_MM))
        assert pad.drill_outline_mm and not pad.copper_polygons and not pad.is_placeholder
        assert not pad.is_conductive and not pad.is_netlist_pin
    # A declared net on a ringless hole is ambiguous and must stay visible.
    assigned = _load(tmp_path, fields=fields)
    assert all(p.is_placeholder and p.is_netlist_pin for p in assigned.pads)
    assert any("assigned net" in w for w in assigned.parse_warnings)
