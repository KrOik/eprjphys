"""End-to-end tests for the unified 3D STEP/OBJ/KiCad thermal conduction pipeline."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path

import numpy as np
import pytest
from pydantic import ValidationError

from eprjphys.adapters.kicad_pcb import load_kicad_board
from eprjphys.cli.physics import _thermal_cli_options
from eprjphys.core.ir import BoardGeometry, BoardOutline, Component, Pad, StackupLayer
from eprjphys.mcp.schemas.power import PowerThermalSolveRequest
from eprjphys.orchestration.thermal_inputs import thermal_options, validate_thermal_3d_paths
from eprjphys.orchestration.thermal_schemas import ThermalSolveOptions
from eprjphys.orchestration.thermal_study import (
    _OPERATORS,
    _thermal_trial,
    prepare_thermal_3d_solids,
)
from eprjphys.services.power_service import run_power_thermal_solve
from eprjphys.solvers.collision_3d import Solid3D, _signed_tetrahedral_volume, check_solid_manifold
from eprjphys.solvers.mesh_25d import BoardDiscretization
from eprjphys.solvers.thermal_3d_mesh_voxel import Solid3DThermalSpec

pytestmark = pytest.mark.unit


def _step_box_entities(
    eid_start: int,
    x0: float,
    y0: float,
    z0: float,
    x1: float,
    y1: float,
    z1: float,
    *,
    solid_name: str,
) -> tuple[list[str], int, int]:
    """Emit pure-Python-parseable ISO 10303-21 MANIFOLD_SOLID_BREP box entities."""
    lines: list[str] = []
    cur = eid_start

    def _emit(body: str) -> int:
        nonlocal cur
        eid = cur
        cur += 1
        lines.append(f"#{eid} = {body};")
        return eid

    corners = [
        (x0, y0, z0), (x1, y0, z0), (x1, y1, z0), (x0, y1, z0),
        (x0, y0, z1), (x1, y0, z1), (x1, y1, z1), (x0, y1, z1),
    ]
    pts = [_emit(f"CARTESIAN_POINT('',({x:.6f},{y:.6f},{z:.6f}))") for x, y, z in corners]
    vtxs = [_emit(f"VERTEX_POINT('',#{p})") for p in pts]
    quads = [
        (0, 3, 2, 1),
        (4, 5, 6, 7),
        (0, 1, 5, 4),
        (1, 2, 6, 5),
        (2, 3, 7, 6),
        (3, 0, 4, 7),
    ]
    face_ids: list[int] = []
    for a, b, c, d in quads:
        loop_edges: list[int] = []
        for u, v in ((a, b), (b, c), (c, d), (d, a)):
            dx = corners[v][0] - corners[u][0]
            dy = corners[v][1] - corners[u][1]
            dz = corners[v][2] - corners[u][2]
            length = float(np.sqrt(dx * dx + dy * dy + dz * dz))
            d_id = _emit(f"DIRECTION('',({dx / length:.6f},{dy / length:.6f},{dz / length:.6f}))")
            vec_id = _emit(f"VECTOR('',#{d_id},{length:.6f})")
            line_id = _emit(f"LINE('',#{pts[u]},#{vec_id})")
            ec_id = _emit(f"EDGE_CURVE('',#{vtxs[u]},#{vtxs[v]},#{line_id},.T.)")
            oe_id = _emit(f"ORIENTED_EDGE('',*,*,#{ec_id},.T.)")
            loop_edges.append(oe_id)
        el_id = _emit(f"EDGE_LOOP('',({','.join(f'#{e}' for e in loop_edges)}))")
        fob_id = _emit(f"FACE_OUTER_BOUND('',#{el_id},.T.)")
        p0 = corners[a]
        ux, uy, uz = corners[b][0] - p0[0], corners[b][1] - p0[1], corners[b][2] - p0[2]
        vx, vy, vz = corners[d][0] - p0[0], corners[d][1] - p0[1], corners[d][2] - p0[2]
        nx, ny, nz = uy * vz - uz * vy, uz * vx - ux * vz, ux * vy - uy * vx
        nlen = float(np.sqrt(nx * nx + ny * ny + nz * nz))
        ulen = float(np.sqrt(ux * ux + uy * uy + uz * uz))
        nd = _emit(f"DIRECTION('',({nx / nlen:.6f},{ny / nlen:.6f},{nz / nlen:.6f}))")
        ud = _emit(f"DIRECTION('',({ux / ulen:.6f},{uy / ulen:.6f},{uz / ulen:.6f}))")
        ax = _emit(f"AXIS2_PLACEMENT_3D('',#{pts[a]},#{nd},#{ud})")
        pl = _emit(f"PLANE('',#{ax})")
        face_ids.append(_emit(f"ADVANCED_FACE('',(#{fob_id}),#{pl},.T.)"))

    shell_id = _emit(f"CLOSED_SHELL('',({','.join(f'#{f}' for f in face_ids)}))")
    brep_id = _emit(f"MANIFOLD_SOLID_BREP('{solid_name}',#{shell_id})")
    return lines, brep_id, cur


def _write_step_file(path: Path, boxes: list[tuple[float, float, float, float, float, float, str]]) -> Path:
    try:
        from OCP.BRepPrimAPI import BRepPrimAPI_MakeBox
        from OCP.gp import gp_Pnt
        from OCP.STEPCAFControl import STEPCAFControl_Writer
        from OCP.STEPControl import STEPControl_AsIs
        from OCP.TCollection import TCollection_ExtendedString
        from OCP.TDataStd import TDataStd_Name
        from OCP.TDocStd import TDocStd_Document
        from OCP.XCAFDoc import XCAFDoc_DocumentTool

        doc = TDocStd_Document(TCollection_ExtendedString("MDTV-XCAF"))
        shape_tool = XCAFDoc_DocumentTool.ShapeTool_s(doc.Main())
        for x0, y0, z0, x1, y1, z1, name in boxes:
            solid = BRepPrimAPI_MakeBox(gp_Pnt(x0, y0, z0), gp_Pnt(x1, y1, z1)).Shape()
            lbl = shape_tool.AddShape(solid, False)
            TDataStd_Name.Set_s(lbl, TCollection_ExtendedString(name))
        writer = STEPCAFControl_Writer()
        writer.SetNameMode(True)
        assert writer.Transfer(doc, STEPControl_AsIs)
        writer.Write(str(path))
        return path
    except ImportError:
        pass

    body_lines: list[str] = []
    cur = 10
    for x0, y0, z0, x1, y1, z1, name in boxes:
        lines, _brep, cur = _step_box_entities(cur, x0, y0, z0, x1, y1, z1, solid_name=name)
        body_lines.extend(lines)
    content = "\n".join([
        "ISO-10303-21;",
        "HEADER;",
        "FILE_DESCRIPTION(('test'),'2;1');",
        "FILE_NAME('test.step','2027-01-01T00:00:00',('test'),('test'),'','','');",
        "FILE_SCHEMA(('AUTOMOTIVE_DESIGN'));",
        "ENDSEC;",
        "DATA;",
        *body_lines,
        "ENDSEC;",
        "END-ISO-10303-21;",
    ])
    path.write_text(content, encoding="utf-8")
    return path


def _write_obj_boxes(path: Path, boxes: list[tuple[float, float, float, float, float, float, str]]) -> Path:
    lines: list[str] = []
    v_off = 0
    for x0, y0, z0, x1, y1, z1, name in boxes:
        lines.append(f"o {name}")
        corners = [
            (x0, y0, z0), (x1, y0, z0), (x1, y1, z0), (x0, y1, z0),
            (x0, y0, z1), (x1, y0, z1), (x1, y1, z1), (x0, y1, z1),
        ]
        for x, y, z in corners:
            lines.append(f"v {x:.6f} {y:.6f} {z:.6f}")
        tris = [
            (1, 3, 2), (1, 4, 3),
            (5, 6, 7), (5, 7, 8),
            (1, 2, 6), (1, 6, 5),
            (2, 3, 7), (2, 7, 6),
            (3, 4, 8), (3, 8, 7),
            (4, 1, 5), (4, 5, 8),
        ]
        for a, b, c in tris:
            lines.append(f"f {a + v_off} {b + v_off} {c + v_off}")
        v_off += 8
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def _make_simple_board() -> BoardGeometry:
    return BoardGeometry(
        name="step_pipeline_board",
        outline=BoardOutline(exterior_mm=((0.0, 0.0), (20.0, 0.0), (20.0, 20.0), (0.0, 20.0))),
        stackup=[
            StackupLayer(name="TopLayer", kind="copper", thickness_m=35e-6, index=0),
            StackupLayer(name="Core", kind="dielectric", thickness_m=1.53e-3, index=1),
            StackupLayer(name="BottomLayer", kind="copper", thickness_m=35e-6, index=2),
        ],
        components=[
            Component(
                refdes="U1",
                component_id="u1",
                layer="TopLayer",
                x_mm=10.0,
                y_mm=10.0,
                angle_deg=0.0,
                footprint="QFN-16_4x4mm",
                value="REG1",
            ),
        ],
        pads=[
            Pad(
                net="VCC",
                layer="TopLayer",
                x_mm=9.0,
                y_mm=10.0,
                width_mm=1.0,
                height_mm=1.0,
                refdes="U1",
                pin="1",
            ),
            Pad(
                net="GND",
                layer="TopLayer",
                x_mm=11.0,
                y_mm=10.0,
                width_mm=1.0,
                height_mm=1.0,
                refdes="U1",
                pin="2",
            ),
        ],
    )


def _make_open_solid(name: str = "broken_shell") -> Solid3D:
    verts = np.array(
        [
            [8.0, 8.0, 1.6], [12.0, 8.0, 1.6], [12.0, 12.0, 1.6], [8.0, 12.0, 1.6],
            [8.0, 8.0, 3.0], [12.0, 8.0, 3.0], [12.0, 12.0, 3.0], [8.0, 12.0, 3.0],
        ],
        dtype=np.float64,
    )
    # Missing top face -> open / non-manifold
    faces = np.array(
        [
            (0, 2, 1), (0, 3, 2),
            (0, 1, 5), (0, 5, 4),
            (1, 2, 6), (1, 6, 5),
            (2, 3, 7), (2, 7, 6),
            (3, 0, 4), (3, 4, 7),
        ],
        dtype=np.int64,
    )
    is_mf, _, _ = check_solid_manifold(verts, faces)
    return Solid3D(
        solid_id=99,
        vertices=verts,
        faces=faces,
        aabb_min=(8.0, 8.0, 1.6),
        aabb_max=(12.0, 12.0, 3.0),
        xy_area_mm2=16.0,
        signed_volume_mm3=_signed_tetrahedral_volume(verts, faces),
        name=name,
        refdes="U1",
        is_manifold=is_mf,
    )


def test_thermal_trial_with_unmapped_heatsink_no_keyerror_and_couples_heatsink(
    tmp_path: Path,
) -> None:
    """_thermal_trial() with powered U1 and SOLID3D_UNMAPPED_1 heatsink solves cleanly."""
    _OPERATORS.clear()
    board = _make_simple_board()

    def grid_fn(dx: float) -> BoardDiscretization:
        return BoardDiscretization(board, dx, max_grid_cells=50_000)

    # Assembly 1: Board + U1 package only
    step_pkg = _write_step_file(
        tmp_path / "pkg_only.step",
        [
            (0.0, 0.0, 0.0, 20.0, 20.0, 1.6, "PCB_BOARD"),
            (8.0, 8.0, 1.6, 12.0, 12.0, 3.0, "U1_epoxy_body"),
        ],
    )
    # Assembly 2: Board + U1 package + large unmapped aluminum heatsink touching U1 side wall
    # at x=12.0 and sitting on PCB at z=1.6, with zero XY overlap with U1 so attribute_solids
    # leaves it unmapped (SOLID3D_UNMAPPED_*) while thermally coupling to U1 and the board.
    step_hs = _write_step_file(
        tmp_path / "pkg_with_heatsink.step",
        [
            (0.0, 0.0, 0.0, 20.0, 20.0, 1.6, "PCB_BOARD"),
            (8.0, 8.0, 1.6, 12.0, 12.0, 3.0, "U1_epoxy_body"),
            (12.0, 8.0, 1.6, 19.0, 16.0, 8.0, "aluminum_heatsink_fin"),
        ],
    )

    base_data = {
        "dx_mm": 2.0,
        "ambient_temp_c": 25.0,
        "devices": [{"refdes": "U1", "dissipation_w": 2.0}],
    }
    res_pkg = _thermal_trial(
        board,
        {**base_data, "step_path": str(step_pkg)},
        grid_fn,
        None,
        board,
        signature=("test", "hs_test"),
    )
    res_hs = _thermal_trial(
        board,
        {**base_data, "step_path": str(step_hs)},
        grid_fn,
        None,
        board,
        signature=("test", "hs_test"),
    )

    # Powered device list contains only U1, not SOLID3D_UNMAPPED_1
    assert [d["refdes"] for d in res_hs["devices"]] == ["U1"]
    assert res_hs["thermal_resistance_matrix"]["refdes"] == ["U1"]

    # solid_3d_results includes BOTH U1 and SOLID3D_UNMAPPED_1
    solid_refs = {s["refdes"] for s in res_hs["solid_3d_results"]}
    assert "U1" in solid_refs
    assert any(r.startswith("SOLID3D_UNMAPPED_") for r in solid_refs)

    # Coupling the unmapped heatsink lowers U1 peak temperature
    u1_pkg_temp = res_pkg["devices"][0]["junction_temp_c"]
    u1_hs_temp = res_hs["devices"][0]["junction_temp_c"]
    assert u1_hs_temp < u1_pkg_temp

    # Re-solving with updated U1 power exercises set_device_powers() on cached model
    res_hs_3w = _thermal_trial(
        board,
        {
            **base_data,
            "step_path": str(step_hs),
            "devices": [{"refdes": "U1", "dissipation_w": 3.0}],
        },
        grid_fn,
        None,
        board,
        signature=("test", "hs_test"),
    )
    assert res_hs_3w["devices"][0]["junction_temp_c"] > u1_hs_temp


def test_thermal_trial_cache_key_distinguishes_25d_and_3d_inputs(tmp_path: Path) -> None:
    """Toggling from 2.5D to OBJ/STEP builds a fresh 3D model instead of reusing 2.5D cache."""
    _OPERATORS.clear()
    board = _make_simple_board()

    def grid_fn(dx: float) -> BoardDiscretization:
        return BoardDiscretization(board, dx, max_grid_cells=50_000)

    obj_path = _write_obj_boxes(
        tmp_path / "assembly.obj",
        [
            (0.0, 0.0, 0.0, 20.0, 20.0, 1.6, "PCB_BOARD"),
            (8.0, 8.0, 1.6, 12.0, 12.0, 4.0, "U1_copper_slug"),
        ],
    )
    base_data = {
        "dx_mm": 2.0,
        "ambient_temp_c": 25.0,
        "devices": [{"refdes": "U1", "dissipation_w": 2.0}],
    }
    res_25d = _thermal_trial(
        board, base_data, grid_fn, None, board, signature=("test", "cache_toggle")
    )
    res_3d = _thermal_trial(
        board,
        {**base_data, "obj_path": str(obj_path)},
        grid_fn,
        None,
        board,
        signature=("test", "cache_toggle"),
    )

    assert res_25d["solid_3d_results"] == []
    assert len(res_3d["solid_3d_results"]) >= 1
    assert res_3d["solver_nodes"] > res_25d["solver_nodes"]

    # Modifying the OBJ file in place changes mtime/size and busts the cache
    _write_obj_boxes(
        obj_path,
        [
            (0.0, 0.0, 0.0, 20.0, 20.0, 1.6, "PCB_BOARD"),
            (6.0, 6.0, 1.6, 14.0, 14.0, 6.0, "U1_copper_slug"),
        ],
    )
    st = obj_path.stat()
    os.utime(obj_path, ns=(st.st_atime_ns, st.st_mtime_ns + 1_000_000_000))
    res_3d_updated = _thermal_trial(
        board,
        {**base_data, "obj_path": str(obj_path)},
        grid_fn,
        None,
        board,
        signature=("test", "cache_toggle"),
    )
    assert res_3d_updated["solver_nodes"] != res_3d["solver_nodes"]


def test_thermal_trial_merges_prep_and_voxel_warnings(tmp_path: Path) -> None:
    """out_payload serializes merged solid_3d_warnings from both prep and voxel assembly."""
    _OPERATORS.clear()
    board = _make_simple_board()

    def grid_fn(dx: float) -> BoardDiscretization:
        return BoardDiscretization(board, dx, max_grid_cells=50_000)

    open_spec = Solid3DThermalSpec(solids=(_make_open_solid("open_u1"),), refdes="U1")
    res = _thermal_trial(
        board,
        {
            "dx_mm": 2.0,
            "ambient_temp_c": 25.0,
            "devices": [{"refdes": "U1", "dissipation_w": 1.5}],
            "solid_3d_specs": [open_spec],
        },
        grid_fn,
        None,
        board,
        signature=("test", "warn_merge"),
    )
    assert "solid_3d_warnings" in res
    assert any("non-manifold" in w.lower() for w in res["solid_3d_warnings"])


def test_kicad_footprint_model_discovery_and_transform_end_to_end(tmp_path: Path) -> None:
    """KiCad (model ...) blocks load, transform via transform_kicad_model_vertices, and warn on missing."""
    _OPERATORS.clear()
    models_dir = tmp_path / "models"
    models_dir.mkdir()
    extra_dir = tmp_path / "kicad_lib"
    extra_dir.mkdir()

    # Footprint-local STEP boxes (centered on XY=0, sitting on Z=[0, 2])
    _write_step_file(
        models_dir / "u1_pkg.step",
        [(-2.0, -2.0, 0.0, 2.0, 2.0, 2.0, "U1_body")],
    )
    _write_step_file(
        extra_dir / "u2_pkg.step",
        [(-1.5, -1.5, 0.0, 1.5, 1.5, 1.5, "U2_body")],
    )

    kicad_pcb = tmp_path / "demo.kicad_pcb"
    kicad_pcb.write_text(
        """(kicad_pcb (version 20240108) (generator pcbnew)
  (general (thickness 1.6))
  (layers
    (0 "F.Cu" signal)
    (31 "B.Cu" signal)
    (44 "Edge.Cuts" user)
  )
  (gr_rect (start 0 0) (end 20 20) (layer "Edge.Cuts"))
  (net 0 "")
  (net 1 "VCC")
  (footprint "Package_QFN:QFN-16" (layer "F.Cu") (at 10 10 0)
    (property "Reference" "U1")
    (property "Value" "IC1")
    (pad "1" smd rect (at 0 0) (size 2 2) (layers "F.Cu") (net 1 "VCC"))
    (model "${KIPRJMOD}/models/u1_pkg.step"
      (offset (xyz 0 0 0))
      (scale (xyz 1 1 1))
      (rotate (xyz 0 0 0))
    )
  )
  (footprint "Package_SO:SOIC-8" (layer "B.Cu") (at 5 5 0)
    (property "Reference" "U2")
    (property "Value" "IC2")
    (pad "1" smd rect (at 0 0) (size 1.5 1.5) (layers "B.Cu") (net 1 "VCC"))
    (model "${KICAD8_3DMODEL_DIR}/u2_pkg.step"
      (offset (xyz 0 0 0))
      (scale (xyz 1 1 1))
      (rotate (xyz 0 0 0))
    )
  )
  (footprint "Resistor_SMD:R_0603" (layer "F.Cu") (at 15 15 0)
    (property "Reference" "R1")
    (property "Value" "10k")
    (pad "1" smd rect (at 0 0) (size 1 1) (layers "F.Cu") (net 1 "VCC"))
    (model "does_not_exist.step"
      (offset (xyz 0 0 0))
      (scale (xyz 1 1 1))
      (rotate (xyz 0 0 0))
    )
  )
)
""",
        encoding="utf-8",
    )

    board = load_kicad_board(kicad_pcb)
    assert board.source_path == str(kicad_pcb.resolve())

    specs, mapped, _bsurf, prep_warnings = prepare_thermal_3d_solids(
        board,
        discover_kicad_models=True,
        kicad_3dmodel_dirs=[extra_dir],
    )
    assert set(mapped) == {"U1", "U2"}
    assert len(specs) == 2
    assert any("R1" in w and "does_not_exist.step" in w for w in prep_warnings)

    # Verify U1 was transformed to around (10, -10) on top Z, and U2 flipped on bottom Z
    u1_solid = mapped["U1"][0]
    u2_solid = mapped["U2"][0]
    assert u1_solid.aabb_min[2] > u2_solid.aabb_max[2]

    # Full service round-trip (used by CLI and MCP)
    out = run_power_thermal_solve(
        kicad_pcb,
        {
            "dx_mm": 2.0,
            "ambient_temp_c": 25.0,
            "devices": [{"refdes": "U1", "dissipation_w": 1.5}],
            "discover_kicad_models": True,
            "kicad_3dmodel_dirs": [str(extra_dir)],
        },
        surface="mcp",
    )
    assert [d["refdes"] for d in out["devices"]] == ["U1"]
    assert {s["refdes"] for s in out["solid_3d_results"]} == {"U1", "U2"}
    assert any("R1" in w for w in out["solid_3d_warnings"])


def test_schemas_cli_and_path_boundary_validation(tmp_path: Path) -> None:
    """ThermalSolveOptions, PowerThermalSolveRequest, CLI, thermal_options, and path guards work."""
    step_file = tmp_path / "board.step"
    step_file.write_text("ISO-10303-21;\nEND-ISO-10303-21;\n", encoding="utf-8")
    model_dir = tmp_path / "3d"
    model_dir.mkdir()

    opts = ThermalSolveOptions.model_validate(
        {
            "step_path": str(step_file),
            "discover_kicad_models": True,
            "kicad_3dmodel_dirs": [str(model_dir)],
            "solid_3d_material_overrides": {
                "U1": "copper_slug",
                "HS1": {"k_w_per_mk": 210.0, "emissivity": 0.75},
            },
            "solid_3d_tim": {"thickness_mm": 0.2, "k_w_per_mk": 4.5},
        }
    )
    assert opts.step_path == str(step_file)
    assert opts.discover_kicad_models is True
    assert opts.solid_3d_tim is not None and opts.solid_3d_tim.thickness_mm == 0.2

    # Strict extra="forbid" is preserved
    with pytest.raises(ValidationError):
        ThermalSolveOptions.model_validate({"unknown_3d_knob": 123})

    # MCP request schema inherits all 3D fields
    mcp_req = PowerThermalSolveRequest.model_validate(
        {
            "board_path": str(tmp_path / "demo.kicad_pcb"),
            "step_path": str(step_file),
            "discover_kicad_models": True,
        }
    )
    assert mcp_req.step_path == str(step_file)

    # CLI flag + config validation
    cfg_path = tmp_path / "thermal_cfg.json"
    cfg_path.write_text(
        json.dumps({"solid_3d_tim": {"thickness_mm": 0.1, "k_w_per_mk": 3.5}}),
        encoding="utf-8",
    )
    ns = argparse.Namespace(
        config=cfg_path,
        ambient_c=25.0,
        dx_mm=1.0,
        convection=None,
        radiation_sink_c=None,
        airflow=None,
        mesh_check=False,
        include_fields=False,
        device_current=None,
        device_powers=["U1=1.5"],
        transient=False,
        duration_s=None,
        dt_s=None,
        n_steps=None,
        waveform=None,
        initial_state=None,
        snapshots=None,
        step_path=step_file,
        obj_path=None,
        discover_kicad_models=True,
        kicad_3dmodel_dirs=[model_dir],
    )
    cli_opts = _thermal_cli_options(ns)
    assert cli_opts["step_path"] == str(step_file)
    assert cli_opts["discover_kicad_models"] is True
    assert cli_opts["kicad_3dmodel_dirs"] == [str(model_dir)]
    assert cli_opts["solid_3d_tim"]["thickness_mm"] == 0.1

    # thermal_options forwards and normalizes 3D inputs
    norm = thermal_options(
        {
            "devices": [{"refdes": "U1", "dissipation_w": 1.0}],
            "step_path": f"  {step_file}  ",
            "discover_kicad_models": True,
            "kicad_3dmodel_dirs": [str(model_dir)],
            "solid_3d_tim": {"thickness_mm": 0.15, "k_w_per_mk": 3.0},
        },
        intent=None,
        catalog=lambda: {"components": []},
    )
    assert norm["step_path"] == str(step_file)
    assert norm["solid_3d_tim"]["thickness_mm"] == 0.15

    # Workspace boundary path guard accepts in-workspace path and blocks escape
    allowed = validate_thermal_3d_paths(
        {"step_path": "board.step", "kicad_3dmodel_dirs": ["3d"]},
        allowed_roots=[tmp_path],
        base_dir=tmp_path,
    )
    assert allowed["step_path"] == str(step_file.resolve())

    with pytest.raises(ValueError, match="outside allowed workspace boundaries"):
        validate_thermal_3d_paths(
            {"step_path": "/etc/passwd"},
            allowed_roots=[tmp_path],
            base_dir=tmp_path,
        )


def test_step_pure_python_fallback_preserved(tmp_path: Path) -> None:
    """Pure-Python ISO 10303-21 planar STEP parser fallback still loads manifold solids."""
    from eprjphys.adapters.step_mesh_loader import load_step_solids

    step_path = _write_step_file(
        tmp_path / "fallback.step",
        [(0.0, 0.0, 0.0, 10.0, 10.0, 2.0, "aluminum_block")],
    )
    res = load_step_solids(step_path, prefer_ocp=False)
    assert len(res.solids) == 1
    assert res.solids[0].is_manifold
    assert res.solids[0].volume_mm3 == pytest.approx(200.0, rel=1e-2)

