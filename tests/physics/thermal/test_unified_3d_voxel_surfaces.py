"""Tests for unified 3D voxel FVM engine, orthotropic k, air-gap masking, and 3D schemas."""

from __future__ import annotations

import warnings

import numpy as np
import pytest
from pydantic import ValidationError

from eprjphys.core.ir import BoardGeometry, BoardOutline, Component, Pad, StackupLayer
from eprjphys.mcp.schemas.power import PowerThermalSolveRequest
from eprjphys.orchestration.thermal_inputs import thermal_options
from eprjphys.orchestration.thermal_schemas import ThermalSolveOptions
from eprjphys.orchestration.thermal_study import cached_thermal_trial
from eprjphys.solvers.collision_3d import Solid3D
from eprjphys.solvers.mesh_25d import BoardDiscretization
from eprjphys.solvers.thermal_3d_mesh_voxel import assemble_3d_voxel_network
from eprjphys.solvers.thermal_3d_voxel import (
    AirGapSpec,
    Solid3DThermalSpec,
    SolidHeatPatch,
    SolidMaterialProps,
    ThermalInterfaceSpec,
    ThermalSolid3DSpec,
)
from eprjphys.solvers.thermal_25d import (
    CachedThermalModel,
    HeatSourceSpec,
    ThermalLayerSpec,
    ThermalMaterialProps,
)


def _make_box_solid(
    name: str,
    x0: float,
    y0: float,
    z0: float,
    x1: float,
    y1: float,
    z1: float,
    *,
    solid_id: int = 1,
    material_tag: str = "aluminum",
) -> Solid3D:
    verts = np.array(
        [
            [x0, y0, z0],
            [x1, y0, z0],
            [x1, y1, z0],
            [x0, y1, z0],
            [x0, y0, z1],
            [x1, y0, z1],
            [x1, y1, z1],
            [x0, y1, z1],
        ],
        dtype=np.float64,
    )
    faces = np.array(
        [
            [0, 2, 1],
            [0, 3, 2],
            [4, 5, 6],
            [4, 6, 7],
            [0, 1, 5],
            [0, 5, 4],
            [2, 3, 7],
            [2, 7, 6],
            [0, 4, 7],
            [0, 7, 3],
            [1, 2, 6],
            [1, 6, 5],
        ],
        dtype=np.int32,
    )
    return Solid3D(
        solid_id=solid_id,
        name=name,
        vertices=verts,
        faces=faces,
        aabb_min=(x0, y0, z0),
        aabb_max=(x1, y1, z1),
        xy_area_mm2=(x1 - x0) * (y1 - y0),
        signed_volume_mm3=(x1 - x0) * (y1 - y0) * (z1 - z0),
        material_tag=material_tag,
        is_manifold=True,
    )


def _simple_layers(nx: int = 20, ny: int = 20) -> tuple[list[ThermalLayerSpec], np.ndarray, np.ndarray]:
    dx = 1.0
    xs = (np.arange(nx, dtype=np.float64) + 0.5) * dx
    ys = (np.arange(ny, dtype=np.float64) + 0.5) * dx
    layers = [
        ThermalLayerSpec(name="TopLayer", copper_thickness_m=35e-6, copper_fill=0.5, z_mm=1.6),
        ThermalLayerSpec(name="BottomLayer", copper_thickness_m=35e-6, copper_fill=0.5, z_mm=0.0),
    ]
    return layers, xs, ys


def _simple_board_ir() -> BoardGeometry:
    return BoardGeometry(
        name="test_board_3d",
        outline=BoardOutline(exterior_mm=((0.0, 0.0), (20.0, 0.0), (20.0, 20.0), (0.0, 20.0))),
        stackup=(
            StackupLayer(name="TopLayer", kind="copper", thickness_m=35e-6, index=0),
            StackupLayer(name="Core", kind="dielectric", thickness_m=1.53e-3, index=1),
            StackupLayer(name="BottomLayer", kind="copper", thickness_m=35e-6, index=2),
        ),
        components=(
            Component(
                refdes="U1",
                component_id="c1",
                layer="TopLayer",
                x_mm=10.0,
                y_mm=10.0,
                footprint="QFN-16",
                footprint_name="QFN-16",
            ),
        ),
        pads=(
            Pad(
                refdes="U1",
                pin="1",
                net="VIN",
                layer="TopLayer",
                x_mm=10.0,
                y_mm=10.0,
                width_mm=4.0,
                height_mm=4.0,
            ),
        ),
    )


@pytest.mark.unit
def test_orthotropic_spreader_distinct_xy_and_z_conduction() -> None:
    """Orthotropic graphite spreader (k_xy >> k_z) spreads laterally much better than k=5
    while maintaining higher through-plane ΔT than isotropic k=400, with exact energy balance."""
    layers, xs, ys = _simple_layers()
    mats = ThermalMaterialProps(
        h_conv_top_w_per_m2k=15.0,
        h_conv_bottom_w_per_m2k=15.0,
        include_radiation=False,
    )

    def _solve_spreader(k_xy: float, k_z: float) -> tuple[float, float, float]:
        solid = ThermalSolid3DSpec(
            name="spreader",
            box_mm=(2.0, 2.0, 1.6, 18.0, 18.0, 3.6),
            k_w_per_mk=k_xy,
            k_xy_w_per_mk=k_xy,
            k_z_w_per_mk=k_z,
            voxel_size_mm=(2.0, 2.0, 0.5),
            attach_layer="TopLayer",
            heat_patches=(
                SolidHeatPatch(
                    name="die_patch",
                    box_mm=(9.0, 9.0, 3.1, 11.0, 11.0, 3.6),
                    power_w=2.0,
                ),
            ),
        )
        model = CachedThermalModel.from_specs(
            layers=layers,
            x_coords_mm=xs,
            y_coords_mm=ys,
            dx_mm=1.0,
            dy_mm=1.0,
            ambient_temp_c=25.0,
            materials=mats,
            solids_3d=(solid,),
        )
        res = model.solve_with_joule()
        assert res.heat_balance_error_w < 1.0e-8
        sr = res.solid_results["spreader"]
        z = sr.centers_mm[:, 2]
        x = sr.centers_mm[:, 0]
        top_mask = z > 3.1
        bot_mask = z < 2.1
        center_top = float(np.max(sr.temperatures_c[top_mask]))
        edge_top = float(np.min(sr.temperatures_c[top_mask & (x < 4.0)]))
        center_bot = float(np.max(sr.temperatures_c[bot_mask]))
        return center_top - edge_top, center_top - center_bot, sr.peak_temp_c

    lat_iso_low, thru_iso_low, _ = _solve_spreader(5.0, 5.0)
    lat_ortho, thru_ortho, _ = _solve_spreader(400.0, 5.0)
    lat_iso_high, thru_iso_high, _ = _solve_spreader(400.0, 400.0)

    # High k_xy drastically reduces lateral gradient compared to isotropic k=5.
    assert lat_ortho < 0.25 * lat_iso_low
    # Low k_z produces a significantly larger through-plane ΔT than isotropic k=400.
    assert thru_ortho > 2.0 * thru_iso_high


@pytest.mark.unit
def test_air_gap_board_top_and_bottom_couples_and_masks_ambient_faces() -> None:
    """AirGapSpec with 'board_top' and 'board_bottom' couples suspended 3D shields to the PCB,
    masks gap-facing solid & board surfaces to avoid ambient double-counting, and conserves energy."""
    layers, xs, ys = _simple_layers()
    mats = ThermalMaterialProps(
        h_conv_top_w_per_m2k=12.0,
        h_conv_bottom_w_per_m2k=12.0,
        include_radiation=False,
    )
    src = HeatSourceSpec(name="U1", layer="TopLayer", power_w=3.0, region=(10.0, 10.0, 4.0, 4.0))
    top_shield = ThermalSolid3DSpec(
        name="top_shield",
        box_mm=(4.0, 4.0, 2.6, 16.0, 16.0, 4.6),
        k_w_per_mk=150.0,
        voxel_size_mm=(2.0, 2.0, 1.0),
    )
    bot_plate = ThermalSolid3DSpec(
        name="bot_plate",
        box_mm=(4.0, 4.0, -3.0, 16.0, 16.0, -1.0),
        k_w_per_mk=150.0,
        voxel_size_mm=(2.0, 2.0, 1.0),
    )

    model_no_gap = CachedThermalModel.from_specs(
        layers=layers,
        x_coords_mm=xs,
        y_coords_mm=ys,
        dx_mm=1.0,
        dy_mm=1.0,
        ambient_temp_c=25.0,
        materials=mats,
        heat_sources=(src,),
        solids_3d=(top_shield, bot_plate),
    )
    model_with_gap = CachedThermalModel.from_specs(
        layers=layers,
        x_coords_mm=xs,
        y_coords_mm=ys,
        dx_mm=1.0,
        dy_mm=1.0,
        ambient_temp_c=25.0,
        materials=mats,
        heat_sources=(src,),
        solids_3d=(top_shield, bot_plate),
        air_gaps=(
            AirGapSpec(solid_a="top_shield", solid_b="board_top", max_gap_mm=3.0),
            AirGapSpec(solid_a="bot_plate", solid_b="board_bottom", max_gap_mm=3.0),
        ),
    )

    # Gap-facing solid exterior faces and covered board areas must be masked out.
    assert model_with_gap.solid_ext_nodes.size < model_no_gap.solid_ext_nodes.size
    assert float(np.sum(model_with_gap.top_prim_area_m2)) < float(np.sum(model_no_gap.top_prim_area_m2))
    assert float(np.sum(model_with_gap.bot_prim_area_m2)) < float(np.sum(model_no_gap.bot_prim_area_m2))

    res_no_gap = model_no_gap.solve_with_joule()
    res_gap = model_with_gap.solve_with_joule()

    assert res_gap.heat_balance_error_w < 1.0e-8
    # Without air gap, suspended shields remain at ambient (25 C); with air gaps, both heat up.
    assert res_no_gap.solid_results["top_shield"].peak_temp_c == pytest.approx(25.0, abs=1e-6)
    assert res_no_gap.solid_results["bot_plate"].peak_temp_c == pytest.approx(25.0, abs=1e-6)
    assert res_gap.solid_results["top_shield"].peak_temp_c > 28.0
    assert res_gap.solid_results["bot_plate"].peak_temp_c > 28.0


@pytest.mark.unit
def test_unified_engine_coexistence_and_deprecated_shim() -> None:
    """Both ThermalSolid3DSpec and Solid3DThermalSpec run through one canonical assembly
    and populate solid_results (with solid_3d_results compatibility view)."""
    layers, xs, ys = _simple_layers()
    mats = ThermalMaterialProps(
        h_conv_top_w_per_m2k=12.0,
        h_conv_bottom_w_per_m2k=12.0,
        include_radiation=False,
    )
    pkg_solid = _make_box_solid("U1_body", 8.0, 8.0, 1.6, 12.0, 12.0, 3.6, solid_id=1)
    spec_3d = Solid3DThermalSpec(
        solids=(pkg_solid,),
        refdes="U1",
        power_w=1.5,
        material_overrides={"U1_body": SolidMaterialProps("epoxy", k_w_per_mk=1.0)},
        tim=ThermalInterfaceSpec.from_mm(thickness_mm=0.1, k_w_per_mk=3.0),
    )
    explicit_hs = ThermalSolid3DSpec(
        name="aux_spreader",
        box_mm=(14.0, 8.0, 1.6, 18.0, 12.0, 3.6),
        k_w_per_mk=200.0,
        voxel_size_mm=1.0,
        attach_layer="TopLayer",
    )

    model = CachedThermalModel.from_specs(
        layers=layers,
        x_coords_mm=xs,
        y_coords_mm=ys,
        dx_mm=1.0,
        dy_mm=1.0,
        ambient_temp_c=25.0,
        materials=mats,
        solids_3d=(explicit_hs,),
        solid_3d_specs=(spec_3d,),
    )
    res = model.solve_with_joule()
    assert res.heat_balance_error_w < 1.0e-8
    assert "U1" in res.solid_results
    assert "aux_spreader" in res.solid_results
    assert len(res.solid_3d_results) == 1
    assert res.solid_3d_results[0].refdes == "U1"

    # Legacy shim emits DeprecationWarning.
    node_id = np.arange(len(layers) * len(ys) * len(xs), dtype=np.int32).reshape(
        (len(layers), len(ys), len(xs))
    )
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        net = assemble_3d_voxel_network(
            (spec_3d,),
            start_node_idx=int(node_id.size),
            x_coords_mm=xs,
            y_coords_mm=ys,
            dx_mm=1.0,
            dy_mm=1.0,
            layer_names=tuple(layer.name for layer in layers),
            layer_z_mm=tuple(layer.z_mm for layer in layers),
            node_id=node_id,
        )
    assert any(issubclass(w.category, DeprecationWarning) for w in caught)
    assert net.n_voxels > 0


@pytest.mark.unit
def test_strict_3d_thermal_schemas_and_path_anchoring() -> None:
    """ThermalSolveOptions validates 3D/orthotropic/fin inputs strictly and anchors path fields."""
    valid = ThermalSolveOptions.model_validate(
        {
            "devices": [
                {
                    "refdes": "U1",
                    "dissipation_w": 2.0,
                    "use_package_model": True,
                    "theta_jb_c_per_w": 10.0,
                    "theta_jc_c_per_w": 5.0,
                    "heatsink_fin_height_mm": 12.0,
                    "heatsink_fin_density_per_cm": 3.5,
                    "heatsink_conductivity_w_per_mk": 205.0,
                }
            ],
            "solids_3d": [
                {
                    "name": "graphite_pad",
                    "box_mm": [2.0, 2.0, 1.6, 18.0, 18.0, 2.6],
                    "k_w_per_mk": 400.0,
                    "k_xy_w_per_mk": 400.0,
                    "k_z_w_per_mk": 5.0,
                    "attach_layer": "TopLayer",
                    "interface": {"thickness_mm": 0.1, "k_w_per_mk": 3.0},
                }
            ],
            "air_gaps": [
                {"solid_a": "graphite_pad", "solid_b": "board_top", "max_gap_mm": 3.0}
            ],
            "step_path": "/tmp/assembly.step",
            "solid_3d_material_overrides": {
                "spreader": {"k_w_per_mk": 400.0, "k_xy_w_per_mk": 400.0, "k_z_w_per_mk": 5.0}
            },
            "solid_3d_tim": {"thickness_mm": 0.15, "k_w_per_mk": 4.0},
            "max_solid_voxels": 15000,
        }
    )
    assert valid.solids_3d is not None and valid.solids_3d[0].k_z_w_per_mk == 5.0
    assert valid.air_gaps is not None and valid.air_gaps[0].solid_b == "board_top"

    # Path anchoring metadata on PowerThermalSolveRequest.
    schema = PowerThermalSolveRequest.model_json_schema()
    assert schema["properties"]["step_path"].get("x-eprjphys-path") == "path"
    assert schema["properties"]["obj_path"].get("x-eprjphys-path") == "path"

    # Reject unknown fields, inverted box, and self-gap.
    with pytest.raises(ValidationError):
        ThermalSolveOptions.model_validate({"unknown_3d_flag": True})
    with pytest.raises(ValidationError):
        ThermalSolveOptions.model_validate(
            {"solids_3d": [{"name": "bad", "box_mm": [5.0, 0.0, 0.0, 2.0, 5.0, 1.0]}]}
        )
    with pytest.raises(ValidationError):
        ThermalSolveOptions.model_validate(
            {"air_gaps": [{"solid_a": "board_top", "solid_b": "board_top"}]}
        )


@pytest.mark.unit
def test_orchestration_trial_exposes_3d_solid_results_and_parametric_heatsink() -> None:
    """End-to-end thermal_options -> cached_thermal_trial wires solids_3d, air_gaps,
    and parametric heatsink fin fields and returns solid_results + heat balance."""
    board = _simple_board_ir()
    raw = {
        "dx_mm": 1.0,
        "ambient_temp_c": 25.0,
        "convection": "constant",
        "h_conv_top_w_per_m2k": 15.0,
        "h_conv_bottom_w_per_m2k": 15.0,
        "radiation": False,
        "edge_cooling": False,
        "devices": [
            {
                "refdes": "U1",
                "dissipation_w": 2.0,
                "use_package_model": True,
                "theta_jb_c_per_w": 12.0,
                "theta_jc_c_per_w": 4.0,
                "heatsink_fin_height_mm": 10.0,
                "heatsink_fin_density_per_cm": 3.0,
                "heatsink_conductivity_w_per_mk": 205.0,
            }
        ],
        "solids_3d": [
            {
                "name": "enclosure_lid",
                "box_mm": [2.0, 2.0, 15.0, 18.0, 18.0, 16.5],
                "k_w_per_mk": 120.0,
                "voxel_size_mm": [4.0, 4.0, 1.5],
            }
        ],
        "air_gaps": [
            {"solid_a": "enclosure_lid", "solid_b": "heatsink_U1", "max_gap_mm": 5.0}
        ],
    }
    opts = thermal_options(raw, None, lambda: {"components": []})
    out = cached_thermal_trial(
        board,
        opts,
        lambda pitch: BoardDiscretization(board, pitch, max_grid_cells=50_000),
        geometry_hash="test_geom_3d_orchestration",
    )
    assert out["heat_balance_ok"] is True
    assert "heatsink_U1" in out["solid_results"]
    assert "enclosure_lid" in out["solid_results"]
    assert out["solid_convection_heat_w"] > 0.0
    assert isinstance(out["solid_3d_warnings"], list)
    assert out["solid_results"]["heatsink_U1"]["peak_temp_c"] > 25.0
