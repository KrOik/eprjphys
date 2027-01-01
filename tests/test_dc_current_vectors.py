"""Unit tests for 2D DC current density vectors (Jx, Jy) and bridge heatmap serialization."""

from __future__ import annotations

from types import SimpleNamespace

import numpy as np
import pytest
from shapely.geometry import box

from eprjphys.server.bridge.heatmaps import (
    _build_heatmaps_payload,
    _build_heatmaps_payload_from_dicts,
    _downsample_grid_2d,
    _downsample_grid_2d_mean,
)
from eprjphys.solvers.dc_ir_25d import LayerCopperSpec, TerminalSpec, solve_dc_ir_25d
from eprjphys.solvers.plugin_contract import serialize_solver_result


def _solve_horizontal_strip(*, use_cut_cells: bool, reverse: bool = False):
    copper = box(0.0, 0.0, 20.0, 6.0)
    layer = LayerCopperSpec(name="TopLayer", polygons=[copper], thickness_m=35e-6)
    left = box(0.0, 0.0, 2.0, 6.0)
    right = box(18.0, 0.0, 20.0, 6.0)
    src_region, sink_region = (right, left) if reverse else (left, right)
    return solve_dc_ir_25d(
        layers=[layer],
        sources=[TerminalSpec(name="SRC", layer="TopLayer", region=src_region, voltage_v=3.3)],
        sinks=[TerminalSpec(name="SINK", layer="TopLayer", region=sink_region, current_a=2.0)],
        dx_mm=0.5,
        dy_mm=0.5,
        use_cut_cells=use_cut_cells,
    )


@pytest.mark.unit
def test_lattice_current_vectors_match_magnitude_and_direction() -> None:
    res = _solve_horizontal_strip(use_cut_cells=False, reverse=False)
    assert res.Jx is not None
    assert res.Jy is not None
    assert res.Jx.shape == res.current_density_a_per_mm2.shape
    assert res.Jy.shape == res.current_density_a_per_mm2.shape

    act = res.active_mask
    assert np.any(act)
    assert np.all(np.isfinite(res.Jx[act]))
    assert np.all(np.isfinite(res.Jy[act]))
    assert np.all(np.isnan(res.Jx[~act]))
    assert np.all(np.isnan(res.Jy[~act]))

    mag = np.hypot(res.Jx[act], res.Jy[act])
    np.testing.assert_allclose(mag, res.current_density_a_per_mm2[act], rtol=1e-12, atol=1e-12)

    # Interior cells flow in +x from left source to right sink.
    interior_jx = res.Jx[0, 3:-3, 8:-8]
    interior_jy = res.Jy[0, 3:-3, 8:-8]
    assert float(np.nanmean(interior_jx)) > 5.0
    assert float(np.nanmean(np.abs(interior_jy))) < 0.05 * float(np.nanmean(interior_jx))

    # Reversed polarity flips Jx sign to negative.
    rev = _solve_horizontal_strip(use_cut_cells=False, reverse=True)
    assert rev.Jx is not None
    assert float(np.nanmean(rev.Jx[0, 3:-3, 8:-8])) < -5.0


@pytest.mark.unit
def test_cut_cell_current_vectors_align_with_flux_around_cutout() -> None:
    # Rectangular power plane with a central circular-like cutout forcing split flow.
    plane = box(0.0, 0.0, 24.0, 12.0).difference(box(9.0, 4.0, 15.0, 8.0))
    layer = LayerCopperSpec(name="TopLayer", polygons=[plane], thickness_m=35e-6)
    res = solve_dc_ir_25d(
        layers=[layer],
        sources=[TerminalSpec(name="SRC", layer="TopLayer", region=box(0.0, 0.0, 2.0, 12.0), voltage_v=3.3)],
        sinks=[TerminalSpec(name="SINK", layer="TopLayer", region=box(22.0, 0.0, 24.0, 12.0), current_a=3.0)],
        dx_mm=0.5,
        dy_mm=0.5,
        use_cut_cells=True,
    )
    assert res.Jx is not None
    assert res.Jy is not None
    assert res.Jx.shape == res.current_density_a_per_mm2.shape
    assert res.Jy.shape == res.current_density_a_per_mm2.shape

    act = res.active_mask
    assert np.all(np.isfinite(res.Jx[act]))
    assert np.all(np.isfinite(res.Jy[act]))

    # Net x-flux across the plane is strongly positive (+x).
    assert float(np.nanmean(res.Jx[0, act[0]])) > 0.0

    # Upstream of the cutout (x ~ 6..8 mm), upper half deflects +y and lower half deflects -y.
    x = res.x_coords_mm
    y = res.y_coords_mm
    x_up = (x >= 6.0) & (x <= 8.5)
    y_upper = (y >= 7.0) & (y <= 10.0)
    y_lower = (y >= 2.0) & (y <= 5.0)
    upper_jy = res.Jy[0][np.ix_(y_upper, x_up)]
    lower_jy = res.Jy[0][np.ix_(y_lower, x_up)]
    assert float(np.nanmean(upper_jy)) > 0.5
    assert float(np.nanmean(lower_jy)) < -0.5


@pytest.mark.unit
def test_downsample_grid_2d_mean_signed_and_shapes() -> None:
    # Divisible case: 8x8 -> 4x4 with signed values and NaNs.
    grid_div = np.full((8, 8), np.nan, dtype=np.float64)
    grid_div[0:2, 0:2] = np.array([[-4.0, -2.0], [2.0, 0.0]])  # mean = -1.0
    grid_div[0:2, 2:4] = np.array([[-6.0, np.nan], [-2.0, np.nan]])  # finite mean = -4.0
    out_div, dx_d, dy_d, sx_d, sy_d = _downsample_grid_2d_mean(grid_div, 0.5, 0.5, max_dim=4)
    ref_div, _, _, _, _ = _downsample_grid_2d(grid_div, 0.5, 0.5, max_dim=4)
    assert out_div.shape == ref_div.shape == (4, 4)
    assert (dx_d, dy_d, sx_d, sy_d) == (1.0, 1.0, 2, 2)
    assert out_div[0, 0] == pytest.approx(-1.0)
    assert out_div[0, 1] == pytest.approx(-4.0)
    assert np.isnan(out_div[3, 3])

    # Non-divisible case: 7x9 -> 4x4
    rng = np.random.default_rng(42)
    grid_odd = rng.uniform(-10.0, 10.0, size=(7, 9))
    grid_odd[0, 0] = np.nan
    out_odd, dx_o, dy_o, sx_o, sy_o = _downsample_grid_2d_mean(grid_odd, 0.25, 0.25, max_dim=4)
    ref_odd, dx_r, dy_r, sx_r, sy_r = _downsample_grid_2d(grid_odd, 0.25, 0.25, max_dim=4)
    assert out_odd.shape == ref_odd.shape
    assert (dx_o, dy_o, sx_o, sy_o) == (dx_r, dy_r, sx_r, sy_r)
    assert np.all(np.isfinite(out_odd))


@pytest.mark.unit
def test_build_heatmaps_payload_emits_matching_vector_arrays() -> None:
    res = _solve_horizontal_strip(use_cut_cells=True)
    hm_direct = _build_heatmaps_payload(res, None)
    assert len(hm_direct) == 1
    layer_direct = hm_direct[0]
    expected_len = layer_direct["nx"] * layer_direct["ny"]
    assert len(layer_direct["j_a_mm2"]) == expected_len
    assert "jx_a_mm2" in layer_direct and "jy_a_mm2" in layer_direct
    assert len(layer_direct["jx_a_mm2"]) == expected_len
    assert len(layer_direct["jy_a_mm2"]) == expected_len
    assert any(v is not None and v > 0.0 for v in layer_direct["jx_a_mm2"])

    # Round-trip through serialize_solver_result -> _build_heatmaps_payload_from_dicts
    ir_dict = serialize_solver_result(res, include_fields=True)
    hm_from_dicts = _build_heatmaps_payload_from_dicts(ir_dict, None)
    assert len(hm_from_dicts) == 1
    layer_dict = hm_from_dicts[0]
    assert layer_dict["nx"] == layer_direct["nx"]
    assert layer_dict["ny"] == layer_direct["ny"]
    assert layer_dict["jx_a_mm2"] == layer_direct["jx_a_mm2"]
    assert layer_dict["jy_a_mm2"] == layer_direct["jy_a_mm2"]

    # Legacy payloads without Jx/Jy omit jx_a_mm2 and jy_a_mm2 cleanly.
    legacy_ns = SimpleNamespace(
        layer_names=("TopLayer",),
        x_coords_mm=res.x_coords_mm,
        y_coords_mm=res.y_coords_mm,
        dx_mm=res.dx_mm,
        dy_mm=res.dy_mm,
        reference_voltage_v=res.reference_voltage_v,
        voltage_v=res.voltage_v,
        current_density_a_per_mm2=res.current_density_a_per_mm2,
    )
    hm_legacy = _build_heatmaps_payload(legacy_ns, None)
    assert "jx_a_mm2" not in hm_legacy[0]
    assert "jy_a_mm2" not in hm_legacy[0]

    legacy_dict = {
        k: v
        for k, v in ir_dict.items()
        if k not in ("current_density_x_a_per_mm2", "current_density_y_a_per_mm2")
    }
    hm_legacy_dict = _build_heatmaps_payload_from_dicts(legacy_dict, None)
    assert "jx_a_mm2" not in hm_legacy_dict[0]
    assert "jy_a_mm2" not in hm_legacy_dict[0]
