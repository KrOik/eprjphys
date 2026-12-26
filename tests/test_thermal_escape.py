from types import SimpleNamespace

import pytest
import shapely as sh

from eprjphys.core.ir import Pad, Via
from eprjphys.solvers.assembly_check import check_assembly, read_root
from eprjphys.solvers.thermal_escape import _barrel, evaluate


def test_parallel_barrels_require_destination_fill():
    pad = Pad("A", "9", "0V", "front", 0, 0, 3, 2)
    plane = sh.box(-5, -5, 5, 5)
    vias = [Via("0V", x, 0, 0.25, 0.5, "front", "rear") for x in [-0.5, 0.5, 3]]
    atlas = SimpleNamespace(
        layers=["front", "rear"],
        spans={"0V": [(v, ["front", "rear"]) for v in vias]},
        z={"front": 0, "rear": 1},
        solid=lambda *_: plane,
        plane=lambda *_: plane,
    )
    ctx = SimpleNamespace(
        board=SimpleNamespace(stackup=[]),
        parts={"A": SimpleNamespace(kind="power_converter")},
        copper=atlas,
        grounds_for=lambda ref: [pad],
        function=lambda p: "EP",
    )
    (row,) = evaluate(ctx)
    assert row["inside_count"] == row["connected_count"] == 2
    assert row["via_centroid_offset_mm"] == 0
    assert row["minimum_pitch_mm"] == 1
    assert row["drill_area_fraction"] == pytest.approx(0.01636, abs=0.00001)
    assert row["assumed_stackup"]
    assert row["sinks"][0]["parallel_k_w"] == pytest.approx(
        _barrel(0.25, 20e-6, 1)["theta_k_w"] / 2
    )
    atlas.plane = lambda *_: sh.box(0, 0, 0.1, 0.1)
    (row,) = evaluate(ctx)
    assert row["connected_count"] == 0 and row["status"] == "review"
    assert _barrel(0.25, 0, 1) is None


@pytest.mark.parametrize(
    "option,ok",
    [
        ("(property pad_prop_testpoint)", True),
        ("", False),
        ("(property pad_prop_testpoint) (layers F.Paste)", False),
    ],
)
def test_only_explicit_bare_contact_has_no_fab(tmp_path, option, ok):
    p = tmp_path / "a.kicad_pcb"
    p.write_text(f"""(kicad_pcb (footprint "probe" (layer "F.Cu") (at 0 0)
    (property "Reference" "X") (attr exclude_from_bom exclude_from_pos_files)
    (fp_rect (start -1 -1) (end 1 1) (layer "F.CrtYd"))
    (pad "1" smd circle {option} (size 1 1))))""")
    row, _ = check_assembly(read_root(p))
    assert bool(row["no_body"]) is ok
    assert row["coverage"]["courtyard"]["checked"] == 1
    assert (row["status"] == "pass") is ok


def test_padless_inner_plane_via_and_zero_area_pad_guard():
    pad = Pad("A", "9", "GND", "front", 0, 0, 3, 2)
    plane = sh.box(-5, -5, 5, 5)
    # Via with pad_mm == drill_mm (e.g. non-functional pad removal on inner plane)
    padless_via = Via("GND", 0.0, 0.0, 0.3, 0.3, "front", "inner")
    atlas = SimpleNamespace(
        layers=["front", "inner"],
        spans={"GND": [(padless_via, ["front", "inner"])]},
        z={"front": 0.0, "inner": 0.2},
        solid=lambda *_: plane,
        plane=lambda *_: plane,
    )
    ctx = SimpleNamespace(
        board=SimpleNamespace(stackup=[]),
        parts={"A": SimpleNamespace(kind="power_converter")},
        copper=atlas,
        grounds_for=lambda ref: [pad],
        function=lambda p: "EP",
    )
    (row,) = evaluate(ctx)
    assert row["connected_count"] == 1
    assert row["status"] == "pass"

    # Zero-area degenerate pad must not raise ZeroDivisionError
    zero_pad = Pad("A", "10", "GND", "front", 0, 0, 0.0, 0.0)
    ctx_zero = SimpleNamespace(
        board=SimpleNamespace(stackup=[]),
        parts={"A": SimpleNamespace(kind="power_converter")},
        copper=atlas,
        grounds_for=lambda ref: [zero_pad],
        function=lambda p: "EP",
    )
    (row_zero,) = evaluate(ctx_zero)
    assert row_zero["drill_area_fraction"] == 0.0
