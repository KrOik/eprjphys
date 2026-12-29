import math
import shutil
import subprocess
from types import SimpleNamespace

import pytest

from eprjphys.core.ir import BoardGeometry, Component, CopperPolygon, Pad, StackupLayer, Via
from eprjphys.core.telemetry import reset_default_tracker
from eprjphys.patching.models import PatchKind
from eprjphys.patching.stitch_physics import compare_mounting
from eprjphys.patching.stitch_planner import (
    _splits_foreign_pour_neck,
    plan_four_step_stitch,
    plan_pad_vias,
)
from eprjphys.patching.virtual_apply import apply_patches_to_geometry
from eprjphys.solvers.stitch_coverage import measure_board_return_vias, measure_pour_stitch_coverage


def box(w, h):
    return ((0, 0), (w, 0), (w, h), (0, h))


def board4():
    return BoardGeometry(
        "test",
        stackup=[
            StackupLayer(n, i, "copper", 35e-6) for i, n in enumerate(("Top", "A", "B", "Bottom"))
        ],
        polygons=[
            CopperPolygon(net, n, box(16, 12))
            for net, n in (("GND", "A"), ("GND", "B"), ("VCC", "Top"), ("VCC", "Bottom"))
        ],
        components=[Component("C1", "c", "Top", 5, 5, value="100nF")],
        pads=[
            Pad("C1", "1", "VCC", "Top", 4.3, 5, 0.45, 0.6),
            Pad("C1", "2", "GND", "Top", 5.7, 5, 0.45, 0.6),
        ],
    )


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.setenv("EPRJPHYS_HOME", str(tmp_path))
    monkeypatch.setenv("DO_NOT_TRACK", "1")
    reset_default_tracker()
    yield
    reset_default_tracker()


def test_pad_via_validation_stubs_and_slivers():
    b = board4()
    b.vias = [Via(n, x, 9, 0.3, 0.6, "Top", "Bottom") for n, x in (("VCC", 1), ("GND", 14))]
    plan = plan_pad_vias(b)
    assert len(plan.patches) == 2
    for p in plan.patches:
        assert p.kind == PatchKind.ADD_PAD_VIA
        data = p.params
        assert (data["x_mm"] - 5) * (data["stub_points_mm"][0][0] - 5) > 0
        assert 0.2 <= data["stub_width_mm"] <= 0.4
        assert len(data["stub_points_mm"]) in (2, 3)
        points = data["stub_points_mm"]
        for start, end in zip(points[:-1], points[1:], strict=True):
            assert math.dist(start, end) >= 0.0254 - 1e-7
            for coord in start:
                assert coord / 0.0254 == pytest.approx(round(coord / 0.0254))
    after, summary = apply_patches_to_geometry(b, plan.patches)
    assert 2 <= summary.added_stub_segments <= 4 and summary.added_vias == 2
    assert not b.traces and len(b.vias) == 2 and not plan_pad_vias(after).patches
    assert compare_mounting(b, after, plan.patches, ["GND"])["delta_l_mount_nh"] > 0
    plan.patches[0].params["stub_points_mm"] = [(0, 0), (1, 2)]
    bad, summary = apply_patches_to_geometry(b, plan.patches[:1])
    assert bad == b and summary.skipped_patches
    b.polygons = [
        CopperPolygon("GND", n, ((1, 4.9), (10, 4.9), (10, 5.1), (1, 5.1))) for n in ["A", "B"]
    ]
    assert not plan_pad_vias(b).patches


def test_neck_split():
    b = board4()
    b.polygons = [CopperPolygon("VCC", "Top", box(10, 0.6))]
    assert _splits_foreign_pour_neck(b, "GND", 5, 0.3)
    assert not _splits_foreign_pour_neck(b, "VCC", 5, 0.3)


@pytest.mark.node
def test_offline_plan_preview_and_seal(tmp_path):
    from eprjphys.core.watermark import extract_html_watermark, verify_structured_dict
    from eprjphys.pipeline import run_remedy_stitch

    path = tmp_path / "preview.html"
    board = board4()
    plan = run_remedy_stitch(board, out_html=path, steps="pad,return")
    html = path.read_text(encoding="utf-8")
    assert plan["dry_run"] and plan["patch_count"] >= 2 and not board.vias
    assert verify_structured_dict(plan).surface == "cli"
    assert extract_html_watermark(html)
    assert '"projected":' in html and '"add_pad_via"' in html
    assert "https://" not in html and "http://" not in html
    if shutil.which("node"):
        script = html.split("<script>", 1)[1].split("</script>", 1)[0]
        subprocess.run(["node", "--check"], input=script.encode("utf-8"), check=True)
    with pytest.raises(ValueError, match="distinct"):
        run_remedy_stitch(board, out_html=path, out_json=path)


def test_cascade_and_determinism():
    b = board4()
    plan = plan_four_step_stitch(b, steps="ground,return,power,pad", power_mm=4.0)
    assert list(plan.stages) == ["pad", "power", "return", "ground"]
    power = plan.stages["power"][2]
    assert power
    holes = {(p.params["x_mm"], p.params["y_mm"]) for p in power}
    assert any(p.params["signal_xy_mm"] in holes for p in plan.stages["return"][2])
    assert not measure_board_return_vias(plan.board).unserved
    assert all(a.uncovered_mm2 == 0 for a in measure_pour_stitch_coverage(plan.board, power_mm=4.0))
    assert all(
        math.hypot(a.x_mm - v.x_mm, a.y_mm - v.y_mm) >= (a.pad_mm + v.pad_mm) / 2 + 0.14
        for i, a in enumerate(plan.board.vias)
        for v in plan.board.vias[:i]
    )
    assert plan.patches == plan_four_step_stitch(b, power_mm=4.0).patches
    assert not b.vias and not b.traces


def test_high_current_clusters_densify_only_power():
    board = board4()
    board.pads.clear()
    base = plan_four_step_stitch(board, steps="power")
    via = SimpleNamespace(net="VCC", utilization=0.9, x_mm=8.0, y_mm=6.0)
    load = SimpleNamespace(assessments=[via])
    hot = plan_four_step_stitch(board, steps="power", via_check_report=load)
    assert len(hot.patches) > len(base.patches)
    assert all(p.net == "VCC" for p in hot.patches)
    via.utilization = 0.8
    assert (
        plan_four_step_stitch(board, steps="power", via_check_report=load).patches == base.patches
    )
    dc = SimpleNamespace(
        hotspots=[SimpleNamespace(current_density_a_per_mm2=51.0, x_mm=8.0, y_mm=6.0)]
    )
    assert plan_four_step_stitch(board, steps="power", dc_ir_result=dc).patches == hot.patches
