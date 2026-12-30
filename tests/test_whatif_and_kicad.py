"""Tests for virtual what-if patching, JLC parser hardening, lceda layer IDs and KiCad import."""

from __future__ import annotations

import copy
import io
import math
import zipfile
from pathlib import Path

import pytest

from eprjphys.adapters import KicadBoardAdapter, load_board, load_kicad_board
from eprjphys.adapters import jlc_eprj3 as jlc
from eprjphys.adapters.jlc_eprj3 import (
    MAX_ZIP_COMPRESSION_RATIO,
    MAX_ZIP_MEMBER_BYTES,
    MAX_ZIP_TOTAL_BYTES,
    load_jlc_board,
)
from eprjphys.adapters.kicad_pcb import parse_sexpr
from eprjphys.adapters.lceda_cli import (
    LcedaCliAdapter,
    _build_patch_invoke_script,
    _layer_id_from_name,
)
from eprjphys.core.ir import (
    BoardGeometry,
    CopperPolygon,
    Pad,
    StackupLayer,
    TraceSegment,
    Via,
)
from eprjphys.core.units import mm_to_m, oz_to_m
from eprjphys.patching import (
    AdditivePatch,
    PatchKind,
    VirtualPatchSummary,
    apply_patches_to_geometry,
)
from eprjphys.solvers.dc_ir_25d import solve_dc_ir_from_board

FIXTURES_DIR = Path(__file__).parent / "fixtures" / "public"
MINI_EPRJ3 = FIXTURES_DIR / "mini_4layer.eprj3"


# --------------------------------------------------------------------------------------
# Helpers
# --------------------------------------------------------------------------------------


def _two_layer_stackup() -> list[StackupLayer]:
    return [
        StackupLayer("TopLayer", 1, "copper", oz_to_m(1.0)),
        StackupLayer("Core", 2, "dielectric", mm_to_m(1.5), "FR4"),
        StackupLayer("BottomLayer", 3, "copper", oz_to_m(1.0)),
    ]


def _trace_board(width_mm: float = 0.5) -> BoardGeometry:
    return BoardGeometry(
        name="widen_demo",
        stackup=_two_layer_stackup(),
        traces=[
            TraceSegment("VDD", "TopLayer", (0.0, 4.0), (10.0, 4.0), width_mm=width_mm),
            TraceSegment("VDD", "TopLayer", (10.0, 4.0), (20.0, 4.0), width_mm=width_mm),
            TraceSegment("SIG", "TopLayer", (0.0, 8.0), (20.0, 8.0), width_mm=0.2),
        ],
        vias=[Via("GND", 15.0, 1.0, 0.3, 0.6, "TopLayer", "BottomLayer")],
        pads=[
            Pad("U1", "1", "VDD", "TopLayer", 0.0, 4.0, 1.0, 1.0),
            Pad("U2", "1", "VDD", "TopLayer", 20.0, 4.0, 1.0, 1.0),
        ],
    )


def _via_board() -> BoardGeometry:
    """Source pad on top plate, sink pad on bottom plate, one through via in between."""
    plate = ((0.0, 0.0), (10.0, 0.0), (10.0, 8.0), (0.0, 8.0))
    return BoardGeometry(
        name="via_demo",
        stackup=_two_layer_stackup(),
        polygons=[
            CopperPolygon("VDD", "TopLayer", plate),
            CopperPolygon("VDD", "BottomLayer", plate),
        ],
        vias=[Via("VDD", 5.0, 4.0, 0.3, 0.6, "TopLayer", "BottomLayer")],
        pads=[
            Pad("U1", "1", "VDD", "TopLayer", 1.0, 4.0, 1.0, 2.0),
            Pad("U2", "1", "VDD", "BottomLayer", 9.0, 4.0, 1.0, 2.0),
        ],
    )


def _solve(board: BoardGeometry, *, current_a: float, dx_mm: float = 0.25) -> float:
    res = solve_dc_ir_from_board(
        board,
        net="VDD",
        source_refs=["U1"],
        sink_refs=["U2"],
        v_source=1.0,
        total_current_a=current_a,
        dx_mm=dx_mm,
        dy_mm=dx_mm,
    )
    assert math.isclose(res.source_current_a, current_a, rel_tol=1e-6)
    return res.max_ir_drop_v


# --------------------------------------------------------------------------------------
# 1. Virtual patch application
# --------------------------------------------------------------------------------------


def test_widen_trace_by_endpoints_and_by_nearest_point(enable_trace_widening) -> None:
    board = _trace_board()
    snapshot = copy.deepcopy(board)
    patches = [
        AdditivePatch(
            "w_end",
            PatchKind.WIDEN_TRACE,
            "VDD",
            "TopLayer",
            params={"start_mm": (10.0, 4.0), "end_mm": (0.0, 4.0), "target_width_mm": 1.5},
        ),
        AdditivePatch(
            "w_near",
            PatchKind.WIDEN_TRACE,
            "VDD",
            "TopLayer",
            params={"x_mm": 17.0, "y_mm": 4.3, "new_width_mm": 2.0},
        ),
    ]
    patched, summary = apply_patches_to_geometry(board, patches)

    assert summary.applied_patch_ids == ("w_end", "w_near")
    assert summary.skipped_patches == ()
    assert summary.widened_traces == 2
    assert summary.added_vias == 0
    assert summary.invalidated_models == ("dc_ir", "return_path", "thermal")
    assert [t.width_mm for t in patched.traces_on_net("VDD")] == [1.5, 2.0]
    # Geometry other than width is preserved, and the foreign-net trace is untouched.
    assert patched.traces[0].start_mm == (0.0, 4.0)
    assert patched.traces[2] == board.traces[2]
    # Input board was never mutated.
    assert board == snapshot
    assert [t.width_mm for t in board.traces_on_net("VDD")] == [0.5, 0.5]


def test_widen_trace_skips_invalid_width_and_missing_segment(enable_trace_widening) -> None:
    board = _trace_board()
    patches = [
        AdditivePatch("no_w", PatchKind.WIDEN_TRACE, "VDD", "TopLayer", params={"x_mm": 1.0}),
        AdditivePatch(
            "neg_w",
            PatchKind.WIDEN_TRACE,
            "VDD",
            "TopLayer",
            params={"x_mm": 1.0, "y_mm": 4.0, "width_mm": -1.0},
        ),
        AdditivePatch(
            "wrong_layer",
            PatchKind.WIDEN_TRACE,
            "VDD",
            "BottomLayer",
            params={"x_mm": 1.0, "y_mm": 4.0, "target_width_mm": 1.0},
        ),
        AdditivePatch(
            "no_locator",
            PatchKind.WIDEN_TRACE,
            "VDD",
            "TopLayer",
            params={"target_width_mm": 1.0},
        ),
    ]
    patched, summary = apply_patches_to_geometry(board, patches)
    assert summary.applied_patch_ids == ()
    assert dict(summary.skipped_patches) == {
        "no_w": "invalid_width",
        "neg_w": "invalid_width",
        "wrong_layer": "trace_not_found",
        "no_locator": "trace_not_found",
    }
    assert summary.invalidated_models == ()
    assert patched.traces == board.traces


def test_add_all_via_kinds_layers_defaults_and_duplicates() -> None:
    board = BoardGeometry(
        name="vias",
        stackup=[
            StackupLayer("TopLayer", 1, "copper", oz_to_m(1.0)),
            StackupLayer("P1", 2, "dielectric", mm_to_m(0.2)),
            StackupLayer("Inner1_GND", 3, "copper", oz_to_m(0.5)),
            StackupLayer("P2", 4, "dielectric", mm_to_m(1.0)),
            StackupLayer("BottomLayer", 5, "copper", oz_to_m(1.0)),
        ],
        vias=[Via("GND", 3.0, 3.0, 0.3, 0.6, "TopLayer", "BottomLayer")],
    )
    snapshot = copy.deepcopy(board)
    patches = [
        # Thermal via: no explicit layers -> board top/bottom copper, default drill/pad.
        AdditivePatch(
            "t1", PatchKind.ADD_THERMAL_VIA, "GND", "TopLayer", params={"x_mm": 1, "y_mm": 1}
        ),
        # Current via: layers parsed from "A->B" patch.layer.
        AdditivePatch(
            "c1",
            PatchKind.ADD_CURRENT_VIA,
            "VDD",
            "TopLayer->Inner1_GND",
            params={"x_mm": 2.0, "y_mm": 2.0, "drill_mm": 0.4, "pad_mm": 0.8},
        ),
        # Stitching via: explicit params win over patch.layer.
        AdditivePatch(
            "s1",
            PatchKind.ADD_STITCHING_VIA,
            "GND",
            "Inner1_GND",
            params={
                "x_mm": 5.0,
                "y_mm": 5.0,
                "start_layer": "Inner1_GND",
                "end_layer": "BottomLayer",
            },
        ),
        # Duplicate of the pre-existing GND via (within 0.05 mm) -> skipped.
        AdditivePatch(
            "dup_existing",
            PatchKind.ADD_STITCHING_VIA,
            "GND",
            "TopLayer",
            params={"x_mm": 3.03, "y_mm": 3.0},
        ),
        # Duplicate of a via added earlier in the same batch -> skipped.
        AdditivePatch(
            "dup_batch",
            PatchKind.ADD_THERMAL_VIA,
            "GND",
            "TopLayer",
            params={"x_mm": 1.0, "y_mm": 1.04},
        ),
        # Same spot as the GND via but a different net is NOT a duplicate.
        AdditivePatch(
            "other_net",
            PatchKind.ADD_CURRENT_VIA,
            "VDD",
            "TopLayer",
            params={"x_mm": 3.0, "y_mm": 3.0},
        ),
        AdditivePatch("no_xy", PatchKind.ADD_THERMAL_VIA, "GND", "TopLayer", params={}),
        AdditivePatch(
            "bad_layer",
            PatchKind.ADD_CURRENT_VIA,
            "VDD",
            "TopLayer->Inner9",
            params={"x_mm": 9.0, "y_mm": 9.0},
        ),
        AdditivePatch(
            "bad_size",
            PatchKind.ADD_CURRENT_VIA,
            "VDD",
            "TopLayer",
            params={"x_mm": 8.0, "y_mm": 8.0, "drill_mm": 0.5, "pad_mm": 0.3},
        ),
    ]
    patched, summary = apply_patches_to_geometry(board, patches)

    assert isinstance(summary, VirtualPatchSummary)
    assert summary.applied_patch_ids == ("t1", "c1", "s1", "other_net")
    assert dict(summary.skipped_patches) == {
        "dup_existing": "duplicate_via",
        "dup_batch": "duplicate_via",
        "no_xy": "missing_coordinates",
        "bad_layer": "unknown_via_layer",
        "bad_size": "invalid_via_size",
    }
    assert summary.added_vias == 4
    assert summary.widened_traces == 0
    assert summary.invalidated_models == ("dc_ir", "return_path", "thermal", "via_check")

    new = patched.vias[1:]
    assert [(v.net, v.x_mm, v.y_mm) for v in new] == [
        ("GND", 1.0, 1.0),
        ("VDD", 2.0, 2.0),
        ("GND", 5.0, 5.0),
        ("VDD", 3.0, 3.0),
    ]
    assert (new[0].drill_mm, new[0].pad_mm) == (0.3, 0.6)
    assert (new[0].start_layer, new[0].end_layer) == ("TopLayer", "BottomLayer")
    assert (new[1].start_layer, new[1].end_layer) == ("TopLayer", "Inner1_GND")
    assert (new[1].drill_mm, new[1].pad_mm) == (0.4, 0.8)
    assert (new[2].start_layer, new[2].end_layer) == ("Inner1_GND", "BottomLayer")
    assert board == snapshot
    assert len(board.vias) == 1


def test_whatif_widen_trace_reduces_solved_ir_drop(enable_trace_widening) -> None:
    board = _trace_board(width_mm=0.5)
    before = _solve(board, current_a=1.0)
    patches = [
        AdditivePatch(
            f"w{i}",
            PatchKind.WIDEN_TRACE,
            "VDD",
            "TopLayer",
            params={"start_mm": seg.start_mm, "end_mm": seg.end_mm, "target_width_mm": 2.0},
        )
        for i, seg in enumerate(board.traces_on_net("VDD"))
    ]
    patched, summary = apply_patches_to_geometry(board, patches)
    assert summary.widened_traces == 2
    after = _solve(patched, current_a=1.0)

    assert before > 0.0
    # 4x wider copper on the whole path -> well under half the IR drop.
    assert after < 0.5 * before
    # Original board still solves to the original answer.
    assert math.isclose(_solve(board, current_a=1.0), before, rel_tol=1e-9)


def test_whatif_add_current_vias_reduces_solved_ir_drop() -> None:
    board = _via_board()
    before = _solve(board, current_a=5.0)
    patches = [
        AdditivePatch(
            f"v{i}",
            PatchKind.ADD_CURRENT_VIA,
            "VDD",
            "TopLayer->BottomLayer",
            params={"x_mm": x, "y_mm": y, "drill_mm": 0.3, "pad_mm": 0.6},
        )
        for i, (x, y) in enumerate([(5.0, 2.0), (5.0, 6.0), (3.5, 4.0), (6.5, 4.0)])
    ]
    patched, summary = apply_patches_to_geometry(board, patches)
    assert summary.added_vias == 4
    after = _solve(patched, current_a=5.0)

    assert before > 0.0
    assert after < 0.9 * before
    assert len(board.vias) == 1


# --------------------------------------------------------------------------------------
# 2. JLC parser hardening
# --------------------------------------------------------------------------------------

_PCB_HEAD = '{"type":"DOCHEAD"}||{"docType":"PCB"}|\n'


def test_zip_bomb_guard_constants() -> None:
    assert MAX_ZIP_MEMBER_BYTES == 128 * 1024 * 1024
    assert MAX_ZIP_TOTAL_BYTES == 256 * 1024 * 1024
    assert MAX_ZIP_COMPRESSION_RATIO == 100.0


def _bomb_archive(tmp_path: Path, payload_bytes: int = 2 * 1024 * 1024) -> Path:
    # Highly compressible PCB-looking payload: ~2 MiB of padding inflating from a few KiB.
    body = _PCB_HEAD + " " * payload_bytes + "\n"
    target = tmp_path / "bomb.epro2"
    with zipfile.ZipFile(target, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("proj.epru", body)
    return target


def test_zip_bomb_rejected_by_compression_ratio_metadata(tmp_path: Path) -> None:
    target = _bomb_archive(tmp_path)
    with zipfile.ZipFile(target) as zf:
        info = zf.getinfo("proj.epru")
        assert info.file_size / info.compress_size > MAX_ZIP_COMPRESSION_RATIO
    with pytest.raises(ValueError, match="Zip-bomb"):
        load_jlc_board(target)


def test_zip_bomb_rejected_while_streaming_when_metadata_check_bypassed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = _bomb_archive(tmp_path)
    # Simulate forged ZipInfo metadata: pre-flight checks pass, real inflated bytes must not.
    monkeypatch.setattr(jlc, "_check_zip_member_metadata", lambda info: None)
    monkeypatch.setattr(jlc, "_check_zip_archive_metadata", lambda members: None)
    with pytest.raises(ValueError, match="Zip-bomb guard.*while streaming"):
        load_jlc_board(target)


def test_zip_member_size_cap_applies_to_stored_entries(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    target = tmp_path / "big.epro2"
    with zipfile.ZipFile(target, "w", compression=zipfile.ZIP_STORED) as zf:
        zf.writestr("proj.epru", _PCB_HEAD + "x" * 4096 + "\n")
    monkeypatch.setattr(jlc, "MAX_ZIP_MEMBER_BYTES", 1024)
    with pytest.raises(ValueError, match="size cap"):
        load_jlc_board(target)

    # Total cap is enforced on actual streamed bytes across members too.
    monkeypatch.setattr(jlc, "MAX_ZIP_MEMBER_BYTES", 128 * 1024 * 1024)
    monkeypatch.setattr(jlc, "MAX_ZIP_TOTAL_BYTES", 1024)
    with pytest.raises(ValueError, match="total"):
        load_jlc_board(target)


def test_small_compressible_archive_still_loads(tmp_path: Path) -> None:
    # Ratio check only applies above 64 KiB, so tiny repetitive archives stay legal.
    buf = io.BytesIO()
    lines = [
        _PCB_HEAD,
        '{"type":"LAYER","id":"[\\"LAYER\\",1]"}||{"layerId":1,"layerType":"TOP",'
        '"layerName":"TopLayer","use":true}|\n',
        '{"type":"LAYER","id":"[\\"LAYER\\",2]"}||{"layerId":2,"layerType":"BOTTOM",'
        '"layerName":"BottomLayer","use":true}|\n',
        '{"type":"LINE","id":"l1"}||{"netName":"VCC","layerId":1,"startX":0,"startY":0,'
        '"endX":100,"endY":0,"width":10}|\n',
    ]
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("proj.epru", "".join(lines) + " " * 30_000)
    target = tmp_path / "ok.epro2"
    target.write_bytes(buf.getvalue())
    board = load_jlc_board(target)
    assert len(board.traces_on_net("VCC")) == 1
    assert board.parse_warnings == []


def _poured_epcb(poured_path: str) -> str:
    return (
        _PCB_HEAD + '{"type":"LAYER","id":"[\\"LAYER\\",1]"}||{"layerId":1,"layerType":"TOP",'
        '"layerName":"TopLayer","use":true}|\n'
        '{"type":"LAYER","id":"[\\"LAYER\\",2]"}||{"layerId":2,"layerType":"BOTTOM",'
        '"layerName":"BottomLayer","use":true}|\n'
        '{"type":"POUR","id":"pour_gnd"}||{"netName":"GND","layerId":2,"name":"GND",'
        '"path":[[0,0,"L",2000,0,2000,1000,0,1000,0,0]]}|\n'
        '{"type":"POURED","id":"[\\"POURED\\",\\"pour_gnd\\"]"}||{"pourFill":[{"fill":true,'
        f'"path":[{poured_path}]}}]}}|\n'
    )


def test_poured_unit_inference_confident_case_has_no_warning(tmp_path: Path) -> None:
    epcb = tmp_path / "confident.epcb2"
    epcb.write_text(_poured_epcb('[0,0,"L",200,0,200,100,0,100]'), encoding="utf-8")
    board = load_jlc_board(epcb)
    assert board.parse_warnings == []
    # The fixture has a confident pour but no footprint references for C1/R1.
    # Keep the independent pad fallback diagnostic; no pour warning is expected.
    assert load_jlc_board(MINI_EPRJ3).parse_warnings == [
        "Footprint library missing for 4 pads; fell back to component centers. "
        "Export a full .epro2/.eprj3 archive for accurate pad coordinates."
    ]


def test_poured_unit_inference_uses_all_decoded_contours(tmp_path: Path) -> None:
    epcb = tmp_path / "islands.epcb2"
    near_origin_edge = ",".join(f"{i / 4},0" for i in range(1, 41))
    epcb.write_text(
        _poured_epcb(f'[0,0,"L",{near_origin_edge},10,10,0,10],["R",180,90,10,10]'),
        encoding="utf-8",
    )
    board = load_jlc_board(epcb)
    assert board.parse_warnings == []
    copper = board.polygons_on_layer("BottomLayer", net="GND")
    assert len(copper) == 2
    assert max(x for poly in copper for x, _ in poly.exterior_mm) == pytest.approx(48.26)


def test_poured_unit_inference_ambiguous_appends_warning(tmp_path: Path) -> None:
    # A 10x10-unit fill fits inside the 2000x1000 mil pour under BOTH unit readings.
    epcb = tmp_path / "ambiguous.epcb2"
    epcb.write_text(_poured_epcb('[0,0,"L",10,0,10,10,0,10]'), encoding="utf-8")
    board = load_jlc_board(epcb)
    assert len(board.parse_warnings) == 1
    warning = board.parse_warnings[0]
    assert "'pour_gnd'" in warning and "net='GND'" in warning
    assert "fit both 1-mil and 10-mil" in warning
    assert "assumed default 10-mil" in warning
    # Default 10-mil scaling is still applied (100 mil = 2.54 mm square).
    poly = board.polygons_on_layer("BottomLayer", net="GND")[0]
    xs = [p[0] for p in poly.exterior_mm]
    assert math.isclose(max(xs) - min(xs), 2.54, rel_tol=1e-9)
    # Deterministic: re-parsing yields the identical warning list.
    assert load_jlc_board(epcb).parse_warnings == board.parse_warnings


def test_poured_unit_inference_fallback_without_coordinates_warns(tmp_path: Path) -> None:
    epcb = tmp_path / "empty_fill.epcb2"
    epcb.write_text(_poured_epcb('["L"]'), encoding="utf-8")
    board = load_jlc_board(epcb)
    assert board.parse_warnings == [
        "POURED 'pour_gnd' (net='GND', layer='BottomLayer'): poured-copper unit inference "
        "ambiguous (fill paths contain no coordinates); assumed default 10-mil units."
    ]


def test_board_geometry_parse_warnings_default_is_independent() -> None:
    a = BoardGeometry(name="a")
    b = BoardGeometry(name="b")
    a.parse_warnings.append("x")
    assert b.parse_warnings == []


# --------------------------------------------------------------------------------------
# 2b. lceda-pro layer-name -> layer-ID resolution
# --------------------------------------------------------------------------------------


def test_layer_id_resolution_legacy_without_map() -> None:
    assert _layer_id_from_name("TopLayer") == 1
    assert _layer_id_from_name("Top Layer") == 1
    assert _layer_id_from_name("F.Cu") == 1
    assert _layer_id_from_name("bottom_layer") == 2
    assert _layer_id_from_name("B.Cu") == 2
    assert _layer_id_from_name("Inner2_PWR") == 16
    assert _layer_id_from_name("In1.Cu") == 15
    assert _layer_id_from_name("17") == 17
    # Legacy fallback preserved when no board map is known.
    assert _layer_id_from_name("Mystery") == 1


def test_layer_id_resolution_with_board_map() -> None:
    board = load_jlc_board(MINI_EPRJ3)
    mapping = board.layer_id_to_name
    # Board-specific names win over the InnerN numbering heuristic (Inner10 is layerId 15).
    assert _layer_id_from_name("Inner10_GND", mapping) == 15
    assert _layer_id_from_name("inner2 pwr", mapping) == 16
    assert _layer_id_from_name("TopLayer", mapping) == 1
    assert _layer_id_from_name("BottomLayer", mapping) == 2
    with pytest.raises(ValueError, match="Unknown layer name 'Mystery'"):
        _layer_id_from_name("Mystery", mapping)
    with pytest.raises(ValueError, match="Unknown layer name 'Inner7'"):
        _layer_id_from_name("Inner7", mapping)


def test_patch_script_and_adapter_use_board_layer_map(tmp_path: Path) -> None:
    patch = AdditivePatch(
        "w1",
        PatchKind.WIDEN_TRACE,
        "PGND",
        "Inner10_GND",
        params={"start_mm": (0.0, 0.0), "end_mm": (1.0, 0.0), "target_width_mm": 0.5},
    )
    _, legacy_args = _build_patch_invoke_script(patch)
    assert legacy_args["layerId"] == 24  # naive Inner10 -> 14 + 10
    mapping = {1: "TopLayer", 15: "Inner10_GND", 2: "BottomLayer"}
    _, args = _build_patch_invoke_script(patch, mapping)
    assert args["layerId"] == 15

    adapter = LcedaCliAdapter(layer_id_to_name=mapping)
    assert adapter.layer_id_to_name == mapping
    loaded = LcedaCliAdapter()
    assert loaded.layer_id_to_name is None
    board = loaded.load_board(MINI_EPRJ3)
    assert loaded.layer_id_to_name == board.layer_id_to_name
    # A failed load keeps the previous map instead of clobbering it.
    loaded.load_board(tmp_path / "missing.eprj3")
    assert loaded.layer_id_to_name == board.layer_id_to_name


# --------------------------------------------------------------------------------------
# 3. KiCad .kicad_pcb adapter
# --------------------------------------------------------------------------------------

KICAD_2LAYER = """
(kicad_pcb (version 20221018) (generator pcbnew)
  (general (thickness 1.6))
  (layers
    (0 "F.Cu" signal)
    (31 "B.Cu" signal)
    (36 "B.SilkS" user "B.Silkscreen")
    (44 "Edge.Cuts" user)
  )
  (setup (pad_to_mask_clearance 0))
  (net 0 "")
  (net 1 "VCC_3V3")
  (net 2 "GND")
  (net 3 "/usb/USB_DP")
  (footprint "Resistor_SMD:R_0603_1608Metric" (layer "F.Cu")
    (tstamp 1111-aaaa)
    (at 10 5 90)
    (property "Reference" "R1")
    (property "Value" "10k")
    (pad "1" smd roundrect (at -1 0 90) (size 0.8 0.9) (layers "F.Cu" "F.Paste" "F.Mask")
      (net 1 "VCC_3V3"))
    (pad "2" smd roundrect (at 1 0 90) (size 0.8 0.9) (layers "F.Cu" "F.Paste" "F.Mask")
      (net 2 "GND"))
  )
  (segment (start 2 5) (end 9 5) (width 0.5) (layer "F.Cu") (net 1) (tstamp s1))
  (segment (start 2 8) (end 9 8) (width 0.2) (layer "F.SilkS") (net 1) (tstamp s2))
  (arc (start 12 10) (mid 14 12) (end 16 10) (width 0.25) (layer "B.Cu") (net 3))
  (via (at 5 5) (size 0.8) (drill 0.4) (layers "F.Cu" "B.Cu") (net 1) (tstamp v1))
  (zone (net 2) (net_name "GND") (layer "B.Cu") (tstamp z1) (name "GND_POUR")
    (priority 1)
    (polygon (pts (xy 0 0) (xy 30 0) (xy 30 20) (xy 0 20)))
    (filled_polygon (layer "B.Cu")
      (pts (xy 0.5 0.5) (xy 29.5 0.5) (xy 29.5 19.5) (xy 0.5 19.5)))
  )
  (zone (net 0) (net_name "") (layers "F.Cu" "B.Cu") (tstamp k1) (name "NO_ROUTE")
    (keepout (tracks not_allowed) (vias not_allowed) (pads allowed)
      (copperpour not_allowed) (footprints allowed))
    (polygon (pts (xy 20 10) (xy 25 10) (xy 25 15) (xy 20 15)))
  )
  (gr_rect (start 0 0) (end 30 20) (layer "Edge.Cuts") (width 0.1))
  (gr_text "label \\"quoted\\"" (at 1 1) (layer "F.SilkS"))
)
"""

KICAD_4LAYER = """
(kicad_pcb (version 20240108) (generator "pcbnew") (generator_version "8.0")
  (general (thickness 1.6) (legacy_teardrops no))
  (paper "A4")
  (layers
    (0 "F.Cu" signal)
    (1 "In1.Cu" power)
    (2 "In2.Cu" power)
    (31 "B.Cu" signal)
    (44 "Edge.Cuts" user)
  )
  (setup
    (stackup
      (layer "F.SilkS" (type "Top Silk Screen"))
      (layer "F.Cu" (type "copper") (thickness 0.035))
      (layer "dielectric 1" (type "prepreg") (color "FR4 natural") (thickness 0.2)
        (material "FR4") (epsilon_r 4.4) (loss_tangent 0.02))
      (layer "In1.Cu" (type "copper") (thickness 0.0175))
      (layer "dielectric 2" (type "core") (thickness 1.065) (material "FR4") (epsilon_r 4.6))
      (layer "In2.Cu" (type "copper") (thickness 0.0175))
      (layer "dielectric 3" (type "prepreg") (thickness 0.2))
      (layer "B.Cu" (type "copper") (thickness 0.035))
      (layer "B.SilkS" (type "Bottom Silk Screen"))
      (copper_finish "None")
    )
  )
  (net 0 "")
  (net 1 "+5V")
  (net 2 "GND")
  (footprint "Connector:Pad_2x2" (layer "F.Cu") (uuid "aaaa-0001") (at 2 10)
    (property "Reference" "J1" (at 0 -2 0) (layer "F.SilkS"))
    (property "Value" "PWR_IN" (at 0 2 0) (layer "F.Fab"))
    (pad "1" smd rect (at 0 0) (size 2 2) (layers "F.Cu" "F.Mask") (net 1 "+5V"))
  )
  (footprint "Package:Load_2x2" (layer "F.Cu") (uuid "aaaa-0002") (at 28 10)
    (property "Reference" "U1")
    (property "Value" "LOAD")
    (pad "1" smd rect (at 0 0) (size 2 2) (layers "F.Cu" "F.Mask") (net 1 "+5V"))
  )
  (footprint "Connector:TH_1x2" (layer "B.Cu") (uuid "aaaa-0003") (at 15 4 180)
    (fp_text reference "J2" (at 0 0) (layer "B.SilkS"))
    (fp_text value "GND_TP" (at 0 0) (layer "B.Fab"))
    (pad "1" thru_hole circle (at 1.27 0 180) (size 1.7 1.7) (drill 1.0)
      (layers "*.Cu" "*.Mask") (net 2 "GND"))
    (pad "" np_thru_hole circle (at -1.27 0 180) (size 1.0 1.0) (drill 1.0)
      (layers "*.Cu" "*.Mask"))
  )
  (segment (start 2 10) (end 4 10) (width 1.0) (layer "F.Cu") (net 1))
  (segment (start 26 10) (end 28 10) (width 1.0) (layer "F.Cu") (net 1))
  (via (at 4 10) (size 0.8) (drill 0.4) (layers "F.Cu" "B.Cu") (net 1))
  (via (at 26 10) (size 0.8) (drill 0.4) (layers "F.Cu" "B.Cu") (net 1))
  (via blind (at 20 15) (size 0.6) (drill 0.3) (layers "F.Cu" "In1.Cu") (net 2))
  (zone (net 1) (net_name "+5V") (layer "In1.Cu") (uuid "zone-5v") (name "")
    (polygon (pts (xy 1 5) (xy 29 5) (xy 29 15) (xy 1 15)))
    (filled_polygon (layer "In1.Cu")
      (pts (xy 1.5 5.5) (xy 28.5 5.5) (xy 28.5 14.5) (xy 1.5 14.5)))
  )
  (zone (net 2) (net_name "GND") (layers "In2.Cu" "B.Cu") (uuid "zone-gnd")
    (polygon (pts (xy 0 0) (xy 30 0) (xy 30 20) (xy 0 20)))
    (filled_polygon (layer "In2.Cu")
      (pts (xy 0.2 0.2) (xy 29.8 0.2) (xy 29.8 19.8) (xy 0.2 19.8)))
  )
  (gr_line (start 0 0) (end 30 0) (stroke (width 0.1) (type default)) (layer "Edge.Cuts"))
  (gr_line (start 30 0) (end 30 20) (stroke (width 0.1) (type default)) (layer "Edge.Cuts"))
  (gr_line (start 30 20) (end 0 20) (stroke (width 0.1) (type default)) (layer "Edge.Cuts"))
  (gr_line (start 0 20) (end 0 0) (stroke (width 0.1) (type default)) (layer "Edge.Cuts"))
  (gr_circle (center 25 3) (end 26 3) (stroke (width 0.1) (type default)) (fill none)
    (layer "Edge.Cuts"))
)
"""


def _write(tmp_path: Path, name: str, text: str) -> Path:
    path = tmp_path / name
    path.write_text(text, encoding="utf-8")
    return path


def test_parse_sexpr_atoms_strings_and_errors() -> None:
    tree = parse_sexpr('(a "b c" (d 1.5 "x\\"y") e)')
    assert tree == [["a", "b c", ["d", "1.5", 'x"y'], "e"]]
    with pytest.raises(ValueError, match="Unbalanced"):
        parse_sexpr("(a (b)")
    with pytest.raises(ValueError, match="Unbalanced"):
        parse_sexpr("(a))")
    with pytest.raises(ValueError, match="Unterminated"):
        parse_sexpr('(a "oops)')


def test_kicad_two_layer_board(tmp_path: Path) -> None:
    board = load_kicad_board(_write(tmp_path, "demo2.kicad_pcb", KICAD_2LAYER))

    assert board.name == "demo2"
    assert board.source_eda == "kicad"
    assert [layer.name for layer in board.copper_layers()] == ["F.Cu", "B.Cu"]
    # No (stackup ...) -> default 1 oz copper / FR4 filling the 1.6 mm board.
    kinds = [(s.kind, s.material) for s in board.ordered_stackup()]
    assert kinds == [("copper", "copper"), ("dielectric", "FR4"), ("copper", "copper")]
    assert math.isclose(board.copper_layers()[0].thickness_m, oz_to_m(1.0))
    total_mm = sum(s.thickness_m for s in board.stackup) * 1e3
    assert math.isclose(total_mm, 1.6, rel_tol=1e-9)
    assert board.layer_id_to_name[31] == "B.Cu"

    # Nets + classification (hierarchical names classified on their leaf).
    assert sorted(board.nets) == ["/usb/USB_DP", "GND", "VCC_3V3"]
    assert board.nets["GND"].is_ground
    assert board.nets["VCC_3V3"].is_power
    assert board.nets["/usb/USB_DP"].is_high_speed

    # Segments on copper only, Y flipped; arc tessellated through its (flipped) midpoint.
    vcc = board.traces_on_net("VCC_3V3")
    assert len(vcc) == 1
    assert vcc[0].start_mm == (2.0, -5.0) and vcc[0].end_mm == (9.0, -5.0)
    assert vcc[0].layer == "F.Cu" and vcc[0].width_mm == 0.5
    arc = board.traces_on_net("/usb/USB_DP")
    assert len(arc) > 2 and all(t.layer == "B.Cu" for t in arc)
    assert arc[0].start_mm == (12.0, -10.0) and arc[-1].end_mm == (16.0, -10.0)
    assert min(p for t in arc for p in (t.start_mm[1], t.end_mm[1])) == pytest.approx(
        -12.0, abs=0.05
    )

    # Via.
    assert len(board.vias) == 1
    via = board.vias[0]
    assert (via.net, via.x_mm, via.y_mm) == ("VCC_3V3", 5.0, -5.0)
    assert (via.drill_mm, via.pad_mm, via.start_layer, via.end_layer) == (
        0.4,
        0.8,
        "F.Cu",
        "B.Cu",
    )

    # Rotated footprint: R1 at (10, 5) rot 90; pad local (-1, 0) -> KiCad (10, 6) -> IR (10, -6).
    (comp,) = board.components
    assert (comp.refdes, comp.value, comp.layer) == ("R1", "10k", "F.Cu")
    assert (comp.x_mm, comp.y_mm, comp.angle_deg) == (10.0, -5.0, 90.0)
    assert comp.footprint == "Resistor_SMD:R_0603_1608Metric"
    pads = {p.pin: p for p in board.pads}
    assert pads["1"].net == "VCC_3V3" and pads["2"].net == "GND"
    assert pads["1"].x_mm == pytest.approx(10.0, abs=1e-9)
    assert pads["1"].y_mm == pytest.approx(-6.0, abs=1e-9)
    assert pads["2"].x_mm == pytest.approx(10.0, abs=1e-9)
    assert pads["2"].y_mm == pytest.approx(-4.0, abs=1e-9)
    # Pad absolute angle 90 swaps the axis-aligned footprint of a 0.8 x 0.9 pad.
    assert pads["1"].width_mm == pytest.approx(0.9)
    assert pads["1"].height_mm == pytest.approx(0.8)
    assert pads["1"].layer == "F.Cu" and pads["1"].drill_mm == 0.0

    # Filled zone -> CopperPolygon + PourRegion.
    (poly,) = board.polygons_on_layer("B.Cu", net="GND")
    ys = [p[1] for p in poly.exterior_mm]
    assert min(ys) == pytest.approx(-19.5) and max(ys) == pytest.approx(-0.5)
    (pour,) = board.pours
    assert (pour.pour_id, pour.net, pour.layer, pour.name, pour.order) == (
        "z1",
        "GND",
        "B.Cu",
        "GND_POUR",
        1,
    )

    # Keepout on both layers, with prohibit types.
    assert sorted(k.layer for k in board.keepouts) == ["B.Cu", "F.Cu"]
    assert board.keepouts[0].prohibit_types == ("TRACKS", "VIAS", "COPPERPOUR")
    assert board.keepouts[0].reason == "keepout:NO_ROUTE"
    assert board.keepouts[0].exterior_mm[0] == (20.0, -10.0)

    # Edge.Cuts rectangle -> outline in Y-up.
    assert board.outline is not None
    assert board.bounding_box_mm() == pytest.approx((0.0, -20.0, 30.0, 0.0))
    assert board.parse_warnings == []


def test_kicad_four_layer_board_and_solver(tmp_path: Path) -> None:
    board = load_kicad_board(_write(tmp_path, "demo4.kicad_pcb", KICAD_4LAYER))

    copper = board.copper_layers()
    assert [c.name for c in copper] == ["F.Cu", "In1.Cu", "In2.Cu", "B.Cu"]
    assert [c.thickness_m for c in copper] == pytest.approx([35e-6, 17.5e-6, 17.5e-6, 35e-6])
    diel = [s for s in board.ordered_stackup() if s.kind == "dielectric"]
    assert [d.thickness_m for d in diel] == pytest.approx([0.2e-3, 1.065e-3, 0.2e-3])
    assert [d.permittivity for d in diel] == pytest.approx([4.4, 4.6, 4.5])
    assert [s.index for s in board.ordered_stackup()] == list(range(1, 8))

    # Footprints: KiCad 8 `property` and KiCad 6/7 `fp_text` reference styles.
    assert sorted(c.refdes for c in board.components) == ["J1", "J2", "U1"]
    j2 = next(c for c in board.components if c.refdes == "J2")
    assert (j2.layer, j2.value, j2.angle_deg) == ("B.Cu", "GND_TP", 180.0)
    # Bottom footprint rot 180 at (15, 4): local (1.27, 0) -> KiCad (13.73, 4) -> IR (13.73, -4).
    j2_pads = [p for p in board.pads if p.refdes == "J2"]
    tht = next(p for p in j2_pads if p.pin == "1")
    assert tht.x_mm == pytest.approx(13.73) and tht.y_mm == pytest.approx(-4.0)
    assert tht.drill_mm == 1.0 and tht.plated and tht.layer == "Multi-Layer"
    assert [cp.layer for cp in tht.copper_polygons] == ["F.Cu", "In1.Cu", "In2.Cu", "B.Cu"]
    npth = next(p for p in j2_pads if p.pin == "")
    assert npth.x_mm == pytest.approx(16.27) and not npth.plated
    assert not npth.is_conductive and npth.copper_polygons == ()

    # Plated THT pad -> synthetic through via; NPTH does not.
    tht_vias = [v for v in board.vias if v.is_tht_pad]
    assert len(tht_vias) == 1
    assert (tht_vias[0].net, tht_vias[0].start_layer, tht_vias[0].end_layer) == (
        "GND",
        "F.Cu",
        "B.Cu",
    )
    blind = next(v for v in board.vias if v.net == "GND" and not v.is_tht_pad)
    assert (blind.start_layer, blind.end_layer) == ("F.Cu", "In1.Cu")

    # Multi-layer zone: one PourRegion per layer; unfilled B.Cu layer has no polygon.
    gnd_pours = sorted((p.pour_id, p.layer) for p in board.pours if p.net == "GND")
    assert gnd_pours == [("zone-gnd:B.Cu", "B.Cu"), ("zone-gnd:In2.Cu", "In2.Cu")]
    assert len(board.polygons_on_layer("In2.Cu", net="GND")) == 1
    assert board.polygons_on_layer("B.Cu", net="GND") == []
    assert len(board.polygons_on_layer("In1.Cu", net="+5V")) == 1

    # gr_line loop polygonized into the outline; gr_circle mounting hole becomes a cutout.
    assert board.outline is not None
    assert board.bounding_box_mm() == pytest.approx((0.0, -20.0, 30.0, 0.0))
    assert len(board.outline.cutouts_mm) == 1
    hole_ys = [p[1] for p in board.outline.cutouts_mm[0]]
    assert min(hole_ys) == pytest.approx(-4.0, abs=0.01)
    assert max(hole_ys) == pytest.approx(-2.0, abs=0.01)

    # Real DC IR-drop solve on the imported KiCad board: J1 -> via -> In1 plane -> via -> U1.
    res = solve_dc_ir_from_board(
        board,
        net="+5V",
        source_refs=["J1"],
        sink_refs=["U1"],
        v_source=5.0,
        total_current_a=2.0,
        dx_mm=0.5,
        dy_mm=0.5,
    )
    assert math.isclose(res.source_current_a, 2.0, rel_tol=1e-6)
    assert res.max_ir_drop_v > 0.0
    assert res.max_ir_drop_v < 0.1
    assert len(res.via_currents) == 2
    assert all(abs(v.current_a) == pytest.approx(2.0, rel=1e-3) for v in res.via_currents)
    assert float(res.y_coords_mm.max()) <= 0.5  # solved in flipped Y-up coordinates


def test_kicad_adapter_dispatcher_and_read_only(tmp_path: Path) -> None:
    pcb = _write(tmp_path, "demo2.kicad_pcb", KICAD_2LAYER)
    adapter = KicadBoardAdapter()
    assert adapter.load_board(pcb).name == "demo2"
    patch = AdditivePatch("p", PatchKind.ADD_THERMAL_VIA, "GND", "F.Cu", params={})
    with pytest.raises(NotImplementedError, match="read-only"):
        adapter.apply_patch(patch)
    with pytest.raises(NotImplementedError, match="read-only"):
        adapter.rollback_patch(patch)
    with pytest.raises(NotImplementedError, match="read-only"):
        adapter.run_drc()

    assert load_board(pcb).source_eda == "kicad"
    assert load_board(str(pcb)).source_eda == "kicad"
    # Project directory containing only a KiCad board, and a .kicad_pro sibling.
    assert load_board(tmp_path).source_eda == "kicad"
    pro = _write(tmp_path, "demo2.kicad_pro", "{}")
    assert load_board(pro).name == "demo2"
    # JLC formats still route to the JLC parser.
    jlc_board = load_board(MINI_EPRJ3)
    assert jlc_board.source_eda == "jlc-eprj3"
    assert jlc_board.name == "mini_4layer_board"

    not_pcb = _write(tmp_path, "bad.kicad_pcb", "(kicad_sch (version 1))")
    with pytest.raises(ValueError, match="not a KiCad board"):
        load_kicad_board(not_pcb)
    with pytest.raises(FileNotFoundError):
        load_kicad_board(tmp_path / "missing.kicad_pcb")


def test_kicad_patched_board_whatif_roundtrip(enable_trace_widening, tmp_path: Path) -> None:
    """Virtual patches apply to KiCad-imported geometry using KiCad layer names."""
    board = load_kicad_board(_write(tmp_path, "demo4.kicad_pcb", KICAD_4LAYER))
    patched, summary = apply_patches_to_geometry(
        board,
        [
            AdditivePatch(
                "w",
                PatchKind.WIDEN_TRACE,
                "+5V",
                "F.Cu",
                params={"start_mm": (2.0, -10.0), "end_mm": (4.0, -10.0), "width_mm": 2.0},
            ),
            AdditivePatch(
                "v",
                PatchKind.ADD_CURRENT_VIA,
                "+5V",
                "F.Cu->In1.Cu",
                params={"x_mm": 4.0, "y_mm": -11.0},
            ),
        ],
    )
    assert summary.applied_patch_ids == ("w", "v")
    assert patched.traces_on_net("+5V")[0].width_mm == 2.0
    assert patched.vias[-1].end_layer == "In1.Cu"
    assert board.traces_on_net("+5V")[0].width_mm == 1.0


def test_kicad_graceful_degradation_diagnostics_and_sexpr_error_location(tmp_path: Path) -> None:
    from eprjphys.adapters.kicad_pcb import _land_outline, parse_sexpr

    # 1. S-expr syntax errors carry actionable line/col diagnostics.
    with pytest.raises(ValueError, match=r"Unbalanced '\('"):
        parse_sexpr("(kicad_pcb\n  (segment (start 0 0))")
    with pytest.raises(ValueError, match=r"line 2, col 15"):
        parse_sexpr("(kicad_pcb\n  (segment 1)))")
    with pytest.raises(ValueError, match=r"line 1, col 12"):
        parse_sexpr("(kicad_pcb))")

    # 2. Pure-math pad outline supports rect / roundrect / oval / circle with rotation.
    for w, h, radius in ((2.0, 1.0, 0.0), (2.0, 1.0, 0.25), (2.0, 1.0, 0.5), (1.0, 1.0, 0.5)):
        ring = _land_outline(x=10.0, y=-5.0, w=w, h=h, angle=35.0, radius=radius)
        assert ring is not None and len(ring) >= 4
        assert all(math.isfinite(px) and math.isfinite(py) for px, py in ring)

    # 3. Malformed / future-version primitives degrade gracefully with actionable warnings
    #    naming layer / component / primitive context without dropping valid geometry.
    noisy_pcb = """
(kicad_pcb (version 20270101) (generator "pcbnew")
  (general (thickness 1.6))
  (layers
    (0 "F.Cu" signal)
    (31 "B.Cu" signal)
    (44 "Edge.Cuts" user)
  )
  (net 0 "")
  (net 1 "VDD")
  (gr_rect (start 0 0) (end 20 10) (layer "Edge.Cuts"))
  (segment (start 1 2) (end 9 2) (width 0.3) (layer "F.Cu") (net 1))
  (segment (start bad 2) (end 9 2) (width 0.3) (layer "F.Cu") (net 1))
  (via (at bad 5) (size 0.8) (drill 0.4) (layers "F.Cu" "B.Cu") (net 1))
  (footprint "Resistor_SMD:R_0603" (layer "F.Cu") (at 5 5 0)
    (property "Reference" "R_PARTIAL")
    (pad "1" smd rect (at -0.8 0) (size 0.8 0.9) (layers "F.Cu") (net 1 "VDD"))
    (pad "2" smd rect (at bad 0) (size 0.8 0.9) (layers "F.Cu") (net 1 "VDD"))
  )
)
""".strip()
    board = load_kicad_board(_write(tmp_path, "noisy_future.kicad_pcb", noisy_pcb))
    assert len(board.traces_on_net("VDD")) == 1
    assert any(p.refdes == "R_PARTIAL" and p.pin == "1" for p in board.pads)
    joined_warnings = "\n".join(board.parse_warnings)
    assert "segment" in joined_warnings and "F.Cu" in joined_warnings
    assert "R_PARTIAL" in joined_warnings

    # 4. UTF-8 BOM on .kicad_pcb must not emit a stray '\ufeff' atom or break loading.
    bom_text = "\ufeff" + noisy_pcb
    parsed = parse_sexpr(bom_text)
    assert len(parsed) == 1 and isinstance(parsed[0], list) and parsed[0][0] == "kicad_pcb"
    bom_path = tmp_path / "bom_board.kicad_pcb"
    bom_path.write_bytes(b"\xef\xbb\xbf" + noisy_pcb.encode("utf-8"))
    bom_board = load_kicad_board(bom_path)
    assert len(bom_board.traces_on_net("VDD")) == 1


def test_kicad_two_layer_tht_oval_pad_multilayer_ir_and_mesh_continuity(tmp_path: Path) -> None:
    import numpy as np

    from eprjphys.core.net_layers import compute_board_net_layer_profiles, polygon_area
    from eprjphys.solvers.layout_model import LayoutContext
    from eprjphys.solvers.mesh_25d import CopperMesh, build_board_layer_specs
    from eprjphys.solvers.mesh_geometry import is_multilayer_pad, rasterize_board_copper_fill
    from eprjphys.solvers.route_quality import _trunk

    # KiCad 8 two-layer board reproduction:
    # J1 has a 4.0 x 1.6 mm oval THT pad centered at KiCad (20.0, 19.9) -> IR (20.0, -19.9).
    # Left wing extends to x=18.0 mm; B.Cu trace runs from U1 (10.0, -19.9) to (18.4, -19.9),
    # overlapping the oval wing by 0.4 mm.
    pcb_text = """
(kicad_pcb (version 20240108) (generator "pcbnew")
  (general (thickness 1.6))
  (layers
    (0 "F.Cu" signal)
    (31 "B.Cu" signal)
    (44 "Edge.Cuts" user)
  )
  (net 0 "")
  (net 1 "+5V")
  (gr_rect (start 0 0) (end 30 30) (layer "Edge.Cuts"))
  (footprint "Connector:THT_Oval" (layer "F.Cu") (at 20.0 19.9)
    (property "Reference" "J1")
    (property "Value" "PWR_IN")
    (pad "1" thru_hole oval (at 0 0) (size 4.0 1.6) (drill 0.8)
      (layers "*.Cu" "*.Mask") (net 1 "+5V"))
  )
  (footprint "Package:Load_Bot" (layer "B.Cu") (at 10.0 19.9)
    (property "Reference" "U1")
    (property "Value" "LOAD")
    (pad "1" smd rect (at 0 0) (size 1.6 1.6) (layers "B.Cu" "B.Mask") (net 1 "+5V"))
  )
  (segment (start 10.0 19.9) (end 18.4 19.9) (width 0.8) (layer "B.Cu") (net 1))
)
""".strip()
    board = load_kicad_board(_write(tmp_path, "tht_oval_2l.kicad_pcb", pcb_text))
    j1 = next(p for p in board.pads if p.refdes == "J1")
    assert j1.layer == "Multi-Layer"
    assert [cp.layer for cp in j1.copper_polygons] == ["F.Cu", "B.Cu"]

    layer_idx_map = {layer.name: i for i, layer in enumerate(board.copper_layers())}
    assert is_multilayer_pad(j1, layer_idx_map)

    # Net-layer profile: B.Cu has 2 pads (J1 + U1); F.Cu has 1 pad (J1) with single-layer area.
    profiles = compute_board_net_layer_profiles(board)
    stats = {s.layer: s for s in profiles["+5V"].layer_stats}
    single_oval_area = polygon_area(j1.copper_polygons[0])
    assert stats["F.Cu"].pad_count == 1
    assert stats["F.Cu"].pad_area_mm2 == pytest.approx(single_oval_area, rel=1e-6)
    assert stats["B.Cu"].pad_count == 2
    assert stats["B.Cu"].pad_area_mm2 == pytest.approx(single_oval_area + 1.6 * 1.6, rel=1e-6)

    # 2.5D DC mesh must be a single connected component (no false open at B.Cu oval wing).
    layer_specs, net_vias = build_board_layer_specs(board, "+5V")
    mesh = CopperMesh.from_specs(layer_specs, vias=net_vias, dx_mm=0.2, dy_mm=0.2)
    assert mesh.n_comp == 1

    # Copper fill rasterization at oval wing (18.70, -19.90) must be 1.00 on both F.Cu and B.Cu.
    dx = dy = 0.2
    xs = np.arange(17.5, 22.5 + 1e-9, dx)
    ys = np.arange(-21.5, -18.3 + 1e-9, dy)
    fill = rasterize_board_copper_fill(board, ("F.Cu", "B.Cu"), xs, ys, dx, dy)
    ix = int(np.argmin(np.abs(xs - 18.70)))
    iy = int(np.argmin(np.abs(ys - (-19.90))))
    assert fill[0, iy, ix] == pytest.approx(1.0, abs=1e-6)
    assert fill[1, iy, ix] == pytest.approx(1.0, abs=1e-6)

    # Route quality trunk recognizes KiCad THT pad as cross-layer terminal.
    ctx = LayoutContext(board)
    row, _ = _trunk(ctx, "+5V", ("J1.1", "U1.1"), stub_limit=None)
    assert row.get("reason") is None
    assert row["length_mm"] > 0.0


def test_legacy_single_layer_tht_pad_and_npth_defensive_contracts() -> None:
    import numpy as np

    from eprjphys.core.net_layers import compute_board_net_layer_profiles
    from eprjphys.solvers.mesh_25d import build_board_layer_specs
    from eprjphys.solvers.mesh_geometry import is_multilayer_pad, rasterize_board_copper_fill
    from eprjphys.solvers.thermal_25d import _contact_pads

    board = BoardGeometry(
        name="legacy_tht_and_npth",
        stackup=[
            StackupLayer("F.Cu", 1, "copper", oz_to_m(1.0)),
            StackupLayer("Core", 2, "dielectric", mm_to_m(1.5), "FR4"),
            StackupLayer("B.Cu", 3, "copper", oz_to_m(1.0)),
        ],
    )
    legacy_tht = Pad(
        refdes="J1",
        pin="1",
        net="VCC",
        layer="F.Cu",
        x_mm=5.0,
        y_mm=5.0,
        width_mm=2.0,
        height_mm=2.0,
        drill_mm=0.8,
        plated=True,
    )
    npth = Pad(
        refdes="H1",
        pin="",
        net="VCC",
        layer="Multi-Layer",
        x_mm=15.0,
        y_mm=5.0,
        width_mm=2.0,
        height_mm=2.0,
        drill_mm=1.0,
        plated=False,
    )
    board.pads = [legacy_tht, npth]

    layer_idx_map = {"F.Cu": 0, "B.Cu": 1}
    assert is_multilayer_pad(legacy_tht, layer_idx_map)
    assert not npth.is_conductive
    assert not is_multilayer_pad(npth, layer_idx_map)

    # Net-layer profiles count legacy THT on both outer layers and skip NPTH.
    stats = {s.layer: s for s in compute_board_net_layer_profiles(board)["VCC"].layer_stats}
    assert stats["F.Cu"].pad_count == 1 and stats["F.Cu"].pad_area_mm2 == pytest.approx(4.0)
    assert stats["B.Cu"].pad_count == 1 and stats["B.Cu"].pad_area_mm2 == pytest.approx(4.0)

    # 2.5D mesh layer specs include legacy THT on both faces and synthesize its barrel, skipping NPTH.
    layer_specs, net_vias = build_board_layer_specs(board, "VCC")
    assert len(net_vias) == 1 and net_vias[0].x_mm == pytest.approx(5.0)
    assert len(layer_specs[0].polygons) == 1 and len(layer_specs[1].polygons) == 1

    # Copper fill rasterization covers legacy THT on both F.Cu and B.Cu, and leaves NPTH empty.
    dx = dy = 0.25
    xs = np.arange(3.0, 17.0 + 1e-9, dx)
    ys = np.arange(3.0, 7.0 + 1e-9, dy)
    fill = rasterize_board_copper_fill(board, ("F.Cu", "B.Cu"), xs, ys, dx, dy)
    ix_tht = int(np.argmin(np.abs(xs - 5.75)))
    ix_npth = int(np.argmin(np.abs(xs - 15.75)))
    iy = int(np.argmin(np.abs(ys - 5.0)))
    assert fill[0, iy, ix_tht] == pytest.approx(1.0, abs=1e-6)
    assert fill[1, iy, ix_tht] == pytest.approx(1.0, abs=1e-6)
    assert fill[0, iy, ix_npth] == pytest.approx(0.0, abs=1e-6)
    assert fill[1, iy, ix_npth] == pytest.approx(0.0, abs=1e-6)

    # Thermal contact pads select legacy THT on both outer faces and exclude NPTH.
    assert [p.refdes for p in _contact_pads(board.pads, "F.Cu", ("F.Cu", "B.Cu"))] == ["J1"]
    assert [p.refdes for p in _contact_pads(board.pads, "B.Cu", ("F.Cu", "B.Cu"))] == ["J1"]


def test_kicad_four_layer_tht_wildcard_vs_outer_only_pads(tmp_path: Path) -> None:
    import numpy as np

    from eprjphys.core.net_layers import compute_board_net_layer_profiles, polygon_area
    from eprjphys.solvers.mesh_25d import build_board_layer_specs
    from eprjphys.solvers.mesh_geometry import rasterize_board_copper_fill
    from eprjphys.solvers.thermal_25d import _contact_pads

    pcb_text = """
(kicad_pcb (version 20240108) (generator "pcbnew")
  (general (thickness 1.6))
  (layers
    (0 "F.Cu" signal)
    (1 "In1.Cu" signal)
    (2 "In2.Cu" signal)
    (31 "B.Cu" signal)
    (44 "Edge.Cuts" user)
  )
  (net 0 "")
  (net 1 "NET_ALL")
  (net 2 "NET_FB")
  (net 3 "NET_CUSTOM")
  (net 4 "NET_FALLBACK")
  (gr_rect (start 0 0) (end 40 20) (layer "Edge.Cuts"))
  (footprint "Conn:All" (layer "F.Cu") (at 5 10)
    (property "Reference" "J_ALL")
    (pad "1" thru_hole oval (at 0 0) (size 4.0 1.6) (drill 0.8)
      (layers "*.Cu" "*.Mask") (net 1 "NET_ALL"))
  )
  (footprint "Conn:FB" (layer "F.Cu") (at 15 10)
    (property "Reference" "J_FB")
    (pad "1" thru_hole rect (at 0 0) (size 4.0 1.6) (drill 0.8)
      (layers "F&B.Cu" "*.Mask") (net 2 "NET_FB"))
  )
  (footprint "Conn:Custom" (layer "F.Cu") (at 25 10)
    (property "Reference" "J_CUSTOM")
    (pad "1" smd custom (at 0 0) (size 0.8 0.8)
      (layers "*.Cu" "*.Mask") (net 3 "NET_CUSTOM")
      (options (clearance outline) (anchor rect))
      (primitives
        (gr_poly (pts (xy -2.0 -0.8) (xy 2.0 -0.8) (xy 2.0 0.8) (xy -2.0 0.8)) (width 0) (fill yes))
      ))
  )
  (footprint "Conn:Fallback" (layer "F.Cu") (at 35 10)
    (property "Reference" "J_FALLBACK")
    (pad "1" thru_hole circle (at 0 0) (size 2.0 2.0) (drill 0.8)
      (layers "*.Mask") (net 4 "NET_FALLBACK"))
  )
)
""".strip()
    board = load_kicad_board(_write(tmp_path, "tht_4l_variants.kicad_pcb", pcb_text))
    by_ref = {p.refdes: p for p in board.pads}

    assert by_ref["J_ALL"].layer == "Multi-Layer"
    assert [cp.layer for cp in by_ref["J_ALL"].copper_polygons] == [
        "F.Cu",
        "In1.Cu",
        "In2.Cu",
        "B.Cu",
    ]
    assert by_ref["J_FB"].layer == "Multi-Layer"
    assert [cp.layer for cp in by_ref["J_FB"].copper_polygons] == ["F.Cu", "B.Cu"]
    assert by_ref["J_CUSTOM"].layer == "Multi-Layer"
    assert [cp.layer for cp in by_ref["J_CUSTOM"].copper_polygons] == [
        "F.Cu",
        "In1.Cu",
        "In2.Cu",
        "B.Cu",
    ]
    assert by_ref["J_FALLBACK"].layer == "Multi-Layer"
    assert [cp.layer for cp in by_ref["J_FALLBACK"].copper_polygons] == ["F.Cu", "B.Cu"]

    # Net-layer profiles match exact copper layers with single-layer areas.
    profiles = compute_board_net_layer_profiles(board)
    all_stats = {s.layer: s for s in profiles["NET_ALL"].layer_stats}
    assert sorted(all_stats) == ["B.Cu", "F.Cu", "In1.Cu", "In2.Cu"]
    one_all_area = polygon_area(by_ref["J_ALL"].copper_polygons[0])
    assert all(
        s.pad_count == 1 and s.pad_area_mm2 == pytest.approx(one_all_area, rel=1e-6)
        for s in all_stats.values()
    )

    fb_stats = {s.layer: s for s in profiles["NET_FB"].layer_stats}
    assert sorted(fb_stats) == ["B.Cu", "F.Cu"]
    assert all(
        s.pad_count == 1 and s.pad_area_mm2 == pytest.approx(4.0 * 1.6, rel=1e-6)
        for s in fb_stats.values()
    )

    # 2.5D mesh layer specs place *.Cu on all 4 layers and F&B.Cu only on outer layers.
    specs_all, _ = build_board_layer_specs(board, "NET_ALL")
    assert [len(spec.polygons) for spec in specs_all] == [1, 1, 1, 1]
    specs_fb, _ = build_board_layer_specs(board, "NET_FB")
    assert [len(spec.polygons) for spec in specs_fb] == [1, 0, 0, 1]

    # Copper fill rasterization at wing offset (+1.5 mm from center) distinguishes *.Cu vs F&B.Cu.
    dx = dy = 0.25
    xs = np.arange(2.0, 28.0 + 1e-9, dx)
    ys = np.arange(-12.0, -8.0 + 1e-9, dy)
    layers = ("F.Cu", "In1.Cu", "In2.Cu", "B.Cu")
    fill = rasterize_board_copper_fill(board, layers, xs, ys, dx, dy)
    iy = int(np.argmin(np.abs(ys - (-10.0))))
    ix_all = int(np.argmin(np.abs(xs - 6.5)))
    ix_fb = int(np.argmin(np.abs(xs - 16.5)))
    ix_custom = int(np.argmin(np.abs(xs - 26.5)))
    # J_ALL (*.Cu) and J_CUSTOM (*.Cu) have wing copper on all 4 layers.
    for li in range(4):
        assert fill[li, iy, ix_all] == pytest.approx(1.0, abs=1e-6)
        assert fill[li, iy, ix_custom] == pytest.approx(1.0, abs=1e-6)
    # J_FB (F&B.Cu) has wing copper on F.Cu (0) and B.Cu (3), not on In1.Cu (1) or In2.Cu (2).
    assert fill[0, iy, ix_fb] == pytest.approx(1.0, abs=1e-6)
    assert fill[1, iy, ix_fb] == pytest.approx(0.0, abs=1e-6)
    assert fill[2, iy, ix_fb] == pytest.approx(0.0, abs=1e-6)
    assert fill[3, iy, ix_fb] == pytest.approx(1.0, abs=1e-6)

    # Thermal contact pads select all plated THT pads on both outer faces with face-filtered polys.
    for face in ("F.Cu", "B.Cu"):
        contact = _contact_pads(board.pads, face, layers)
        assert sorted(p.refdes for p in contact) == ["J_ALL", "J_CUSTOM", "J_FALLBACK", "J_FB"]
        assert all([cp.layer for cp in p.copper_polygons] == [face] for p in contact)


