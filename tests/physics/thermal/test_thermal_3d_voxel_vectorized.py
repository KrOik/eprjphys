"""Numerical equivalence, overflow-safety, cProfile, and scaling tests for vectorized AMR and air-gap indexing."""

from __future__ import annotations

import cProfile
import math
import pstats
import time

import numpy as np
import pytest

from eprjphys.core.units import mm_to_m
from eprjphys.solvers.collision_3d import Solid3D, TriangleBVH, point_inside_bvh
from eprjphys.solvers.thermal_3d_voxel import (
    _FACE_AXIS,
    _FACE_DELTAS,
    _FACE_NAMES,
    _FACE_ORIENT,
    AirGapSpec,
    SolidHeatPatch,
    ThermalSolid3DSpec,
    VoxelSolidMesh,
    _AMRCellKeyIndex,
    _build_amr_grid_mesh,
    _find_overlapping_rect_pairs,
    _harmonic_face_conductance,
    build_air_gap_couplings,
    voxelize_solid_spec,
)

pytestmark = pytest.mark.numerical


def _reference_amr_mesh_python(
    spec: ThermalSolid3DSpec,
    base_mask: np.ndarray,
    aabb_min: tuple[float, float, float],
    aabb_max: tuple[float, float, float],
    k_scalar_or_grid: float | np.ndarray,
    rcp_scalar_or_grid: float | np.ndarray,
    *,
    bvh: TriangleBVH | None = None,
    mesh_surface_area_mm2: float | None = None,
    max_voxels: int = 100_000,
) -> dict[str, object]:
    """Pure-Python reference implementation matching the original scalar AMR assembly."""
    nx0, ny0, nz0 = base_mask.shape
    dx0 = (aabb_max[0] - aabb_min[0]) / float(nx0)
    dy0 = (aabb_max[1] - aabb_min[1]) / float(ny0)
    dz0 = (aabb_max[2] - aabb_min[2]) / float(nz0)
    max_lvl = int(spec.amr_levels)

    refine_boxes = list(spec.amr_refine_boxes_mm) + [hp.box_mm for hp in spec.heat_patches]
    ix0, iy0, iz0 = np.nonzero(base_mask)
    cells: set[tuple[int, int, int, int]] = {
        (0, int(i), int(j), int(k)) for i, j, k in zip(ix0, iy0, iz0, strict=True)
    }

    def _split(c: tuple[int, int, int, int]) -> list[tuple[int, int, int, int]]:
        lvl, ix, iy, iz = c
        return [
            (lvl + 1, 2 * ix + ox, 2 * iy + oy, 2 * iz + oz)
            for ox in (0, 1)
            for oy in (0, 1)
            for oz in (0, 1)
        ]

    for lvl in range(max_lvl):
        to_split: list[tuple[int, int, int, int]] = []
        level_cells = [c for c in cells if c[0] == lvl]
        if not level_cells:
            break
        scale = 0.5**lvl
        sx, sy, sz = dx0 * scale, dy0 * scale, dz0 * scale
        if refine_boxes:
            for c in level_cells:
                x0 = aabb_min[0] + c[1] * sx
                y0 = aabb_min[1] + c[2] * sy
                z0 = aabb_min[2] + c[3] * sz
                for rb in refine_boxes:
                    if (
                        x0 + sx >= rb[0] - 1.0e-9
                        and x0 <= rb[3] + 1.0e-9
                        and y0 + sy >= rb[1] - 1.0e-9
                        and y0 <= rb[4] + 1.0e-9
                        and z0 + sz >= rb[2] - 1.0e-9
                        and z0 <= rb[5] + 1.0e-9
                    ):
                        to_split.append(c)
                        break
        elif bvh is not None:
            for c in level_cells:
                _, ix, iy, iz = c
                for dx_s, dy_s, dz_s in _FACE_DELTAS:
                    if (lvl, ix + dx_s, iy + dy_s, iz + dz_s) not in cells:
                        to_split.append(c)
                        break
        if not to_split:
            break
        budget = max(0, (max_voxels - len(cells)) // 7)
        to_split = to_split[:budget]
        if not to_split:
            break
        children_all: list[tuple[int, int, int, int]] = []
        for c in to_split:
            cells.remove(c)
            children_all.extend(_split(c))
        if bvh is not None and children_all:
            sc = 0.5 ** (lvl + 1)
            pts = np.array(
                [
                    (
                        aabb_min[0] + (cx + 0.5) * dx0 * sc,
                        aabb_min[1] + (cy + 0.5) * dy0 * sc,
                        aabb_min[2] + (cz + 0.5) * dz0 * sc,
                    )
                    for _, cx, cy, cz in children_all
                ],
                dtype=np.float64,
            )
            inside = point_inside_bvh(pts, bvh)
            for idx_c, ch in enumerate(children_all):
                if inside[idx_c]:
                    cells.add(ch)
        else:
            cells.update(children_all)

    for lvl in range(max_lvl, 1, -1):
        changed = True
        while changed:
            changed = False
            to_balance: set[tuple[int, int, int, int]] = set()
            for c in cells:
                if c[0] != lvl:
                    continue
                _, ix, iy, iz = c
                for dx_s, dy_s, dz_s in _FACE_DELTAS:
                    nx_i, ny_i, nz_i = ix + dx_s, iy + dy_s, iz + dz_s
                    if nx_i < 0 or ny_i < 0 or nz_i < 0:
                        continue
                    for c_lvl in range(lvl - 2, -1, -1):
                        shift = lvl - c_lvl
                        cand = (c_lvl, nx_i >> shift, ny_i >> shift, nz_i >> shift)
                        if cand in cells:
                            to_balance.add(cand)
                            break
            if to_balance:
                for c in to_balance:
                    if len(cells) + 7 > max_voxels:
                        break
                    cells.remove(c)
                    cells.update(_split(c))
                    changed = True

    cell_list = sorted(cells)
    n_cells = len(cell_list)
    cell_map = {c: i for i, c in enumerate(cell_list)}

    centers_mm = np.empty((n_cells, 3), dtype=np.float64)
    sizes_mm = np.empty((n_cells, 3), dtype=np.float64)
    levels = np.empty(n_cells, dtype=np.int32)
    k_vals = np.empty(n_cells, dtype=np.float64)
    rcp_vals = np.empty(n_cells, dtype=np.float64)
    k_is_arr = isinstance(k_scalar_or_grid, np.ndarray)
    rcp_is_arr = isinstance(rcp_scalar_or_grid, np.ndarray)

    for idx_c, (lvl, ix, iy, iz) in enumerate(cell_list):
        scale = 0.5**lvl
        sx, sy, sz = dx0 * scale, dy0 * scale, dz0 * scale
        centers_mm[idx_c] = (
            aabb_min[0] + (ix + 0.5) * sx,
            aabb_min[1] + (iy + 0.5) * sy,
            aabb_min[2] + (iz + 0.5) * sz,
        )
        sizes_mm[idx_c] = (sx, sy, sz)
        levels[idx_c] = lvl
        b_ix, b_iy, b_iz = ix >> lvl, iy >> lvl, iz >> lvl
        k_vals[idx_c] = float(k_scalar_or_grid[b_ix, b_iy, b_iz]) if k_is_arr else float(k_scalar_or_grid)
        rcp_vals[idx_c] = float(rcp_scalar_or_grid[b_ix, b_iy, b_iz]) if rcp_is_arr else float(rcp_scalar_or_grid)

    edges: dict[tuple[int, int], float] = {}
    ext_faces: dict[tuple[int, int], tuple[float, int, float, tuple[float, float, float]]] = {}
    fixed_faces: dict[int, list[tuple[float, float]]] = {}
    total_raw_ext_area = 0.0

    for cid, (lvl, ix, iy, iz) in enumerate(cell_list):
        sx_m, sy_m, sz_m = mm_to_m(sizes_mm[cid, 0]), mm_to_m(sizes_mm[cid, 1]), mm_to_m(sizes_mm[cid, 2])
        dims_m = (sx_m, sy_m, sz_m)
        k_i = k_vals[cid]
        for f_code, fname in enumerate(_FACE_NAMES):
            dx_s, dy_s, dz_s = _FACE_DELTAS[f_code]
            axis = _FACE_AXIS[f_code]
            f_area = (sy_m * sz_m) if axis == 0 else (sx_m * sz_m if axis == 1 else sx_m * sy_m)
            d_i = dims_m[axis]
            nx_i, ny_i, nz_i = ix + dx_s, iy + dy_s, iz + dz_s

            nb_same = cell_map.get((lvl, nx_i, ny_i, nz_i))
            if nb_same is not None:
                if f_code in (1, 3, 5):
                    g = float(_harmonic_face_conductance(k_i, k_vals[nb_same], d_i, d_i, f_area))
                    key = (min(cid, nb_same), max(cid, nb_same))
                    edges[key] = edges.get(key, 0.0) + g
                continue

            if lvl > 0 and nx_i >= 0 and ny_i >= 0 and nz_i >= 0:
                nb_coarse = cell_map.get((lvl - 1, nx_i >> 1, ny_i >> 1, nz_i >> 1))
                if nb_coarse is not None:
                    d_c = mm_to_m(sizes_mm[nb_coarse, axis])
                    g = float(_harmonic_face_conductance(k_i, k_vals[nb_coarse], d_i, d_c, f_area))
                    key = (min(nb_coarse, cid), max(nb_coarse, cid))
                    edges[key] = edges.get(key, 0.0) + g
                    continue

            if lvl < max_lvl:
                has_fine = False
                for o1 in (0, 1):
                    for o2 in (0, 1):
                        if axis == 0:
                            q = (lvl + 1, 2 * ix + (2 if dx_s > 0 else -1), 2 * iy + o1, 2 * iz + o2)
                        elif axis == 1:
                            q = (lvl + 1, 2 * ix + o1, 2 * iy + (2 if dy_s > 0 else -1), 2 * iz + o2)
                        else:
                            q = (lvl + 1, 2 * ix + o1, 2 * iy + o2, 2 * iz + (2 if dz_s > 0 else -1))
                        if q in cell_map:
                            has_fine = True
                            break
                    if has_fine:
                        break
                if has_fine:
                    continue

            total_raw_ext_area += f_area
            r_half = 0.5 * d_i / max(k_i, 1.0e-30)
            fc = [float(centers_mm[cid, 0]), float(centers_mm[cid, 1]), float(centers_mm[cid, 2])]
            sign = -1.0 if f_code in (0, 2, 4) else 1.0
            fc[axis] += 0.5 * sign * float(sizes_mm[cid, axis])
            target_coord = aabb_min[axis] if sign < 0 else aabb_max[axis]
            at_outer = abs(fc[axis] - target_coord) <= 1.0e-6

            if fname in spec.fixed_temp_faces and at_outer:
                fixed_faces.setdefault(cid, []).append(
                    (f_area / max(r_half, 1.0e-30), float(spec.fixed_temp_faces[fname]))
                )
            elif fname in spec.adiabatic_faces and at_outer:
                continue
            else:
                ext_faces[(cid, f_code)] = (f_area, _FACE_ORIENT[f_code], r_half, (fc[0], fc[1], fc[2]))

    area_scale = 1.0
    if (
        spec.surface_area_correction
        and mesh_surface_area_mm2 is not None
        and mesh_surface_area_mm2 > 0.0
        and total_raw_ext_area > 0.0
    ):
        area_scale = float(np.clip((mesh_surface_area_mm2 * 1.0e-6) / total_raw_ext_area, 0.5, 1.2))

    ext_faces = {
        k: (a * area_scale, orient, rh, fc) for k, (a, orient, rh, fc) in ext_faces.items()
    }
    return {
        "n_cells": n_cells,
        "centers_mm": centers_mm,
        "sizes_mm": sizes_mm,
        "levels": levels,
        "k_w_per_mk": k_vals,
        "rho_cp_j_per_m3k": rcp_vals,
        "edges": edges,
        "ext_faces": ext_faces,
        "fixed_faces": fixed_faces,
        "surface_area_scale": area_scale,
    }


def _assert_mesh_matches_reference(mesh: VoxelSolidMesh, ref: dict[str, object]) -> None:
    assert mesh.n_cells == ref["n_cells"]
    np.testing.assert_allclose(mesh.centers_mm, ref["centers_mm"], rtol=1.0e-12, atol=1.0e-12)
    np.testing.assert_allclose(mesh.sizes_mm, ref["sizes_mm"], rtol=1.0e-12, atol=1.0e-12)
    np.testing.assert_array_equal(mesh.levels, ref["levels"])
    np.testing.assert_allclose(mesh.k_w_per_mk, ref["k_w_per_mk"], rtol=1.0e-12, atol=0.0)
    np.testing.assert_allclose(mesh.rho_cp_j_per_m3k, ref["rho_cp_j_per_m3k"], rtol=1.0e-12, atol=0.0)
    assert mesh.surface_area_scale == pytest.approx(ref["surface_area_scale"], rel=1.0e-12)

    # Compare internal conductance graph (order-independent)
    got_edges: dict[tuple[int, int], float] = {}
    for u, v, g in zip(mesh.edge_u, mesh.edge_v, mesh.edge_g, strict=True):
        key = (min(int(u), int(v)), max(int(u), int(v)))
        got_edges[key] = got_edges.get(key, 0.0) + float(g)
    ref_edges = ref["edges"]
    assert isinstance(ref_edges, dict)
    assert set(got_edges.keys()) == set(ref_edges.keys())
    for k, g_ref in ref_edges.items():
        assert got_edges[k] == pytest.approx(g_ref, rel=1.0e-12, abs=1.0e-15)

    # Compare exterior faces
    got_ext: dict[tuple[int, int], tuple[float, int, float, tuple[float, float, float]]] = {}
    for cid, fcode, area, orient, rh, fc in zip(
        mesh.ext_cell_ids,
        mesh.ext_face_codes,
        mesh.ext_area_m2,
        mesh.ext_orient,
        mesh.ext_r_half_m2k_per_w,
        mesh.ext_face_centers_mm,
        strict=True,
    ):
        got_ext[(int(cid), int(fcode))] = (
            float(area),
            int(orient),
            float(rh),
            (float(fc[0]), float(fc[1]), float(fc[2])),
        )
    ref_ext = ref["ext_faces"]
    assert isinstance(ref_ext, dict)
    assert set(got_ext.keys()) == set(ref_ext.keys())
    for k, (a_r, o_r, rh_r, fc_r) in ref_ext.items():
        a_g, o_g, rh_g, fc_g = got_ext[k]
        assert o_g == o_r
        assert a_g == pytest.approx(a_r, rel=1.0e-12, abs=1.0e-15)
        assert rh_g == pytest.approx(rh_r, rel=1.0e-12, abs=1.0e-15)
        np.testing.assert_allclose(fc_g, fc_r, rtol=1.0e-12, atol=1.0e-12)

    # Compare fixed-temperature faces
    got_fix: dict[int, list[tuple[float, float]]] = {}
    for cid, g_f, t_f in zip(mesh.fixed_cell_ids, mesh.fixed_g_w_per_k, mesh.fixed_temp_c, strict=True):
        got_fix.setdefault(int(cid), []).append((float(g_f), float(t_f)))
    ref_fix = ref["fixed_faces"]
    assert isinstance(ref_fix, dict)
    assert set(got_fix.keys()) == set(ref_fix.keys())
    for cid, entries_r in ref_fix.items():
        entries_g = sorted(got_fix[cid])
        entries_r_s = sorted(entries_r)
        assert len(entries_g) == len(entries_r_s)
        for (gg, tg), (gr, tr) in zip(entries_g, entries_r_s, strict=True):
            assert gg == pytest.approx(gr, rel=1.0e-12, abs=1.0e-15)
            assert tg == pytest.approx(tr, rel=1.0e-12, abs=1.0e-15)


def _reference_air_gap_couplings_quadratic(
    air_gaps: list[AirGapSpec],
    meshes_by_name: dict[str, tuple[VoxelSolidMesh, int]],
    *,
    ambient_temp_c: float,
) -> dict[tuple[int, int], float]:
    """O(F1 * F2) reference air-gap conductance table."""
    ta_k = float(ambient_temp_c) + 273.15
    sigma = 5.670374419e-8
    out: dict[tuple[int, int], float] = {}
    for gap in air_gaps:
        if gap.solid_a not in meshes_by_name or gap.solid_b not in meshes_by_name:
            continue
        mesh_a, off_a = meshes_by_name[gap.solid_a]
        mesh_b, off_b = meshes_by_name[gap.solid_b]
        h_rad = 0.0
        if gap.include_radiation and gap.emissivity_a > 0.0 and gap.emissivity_b > 0.0:
            denom = (1.0 / gap.emissivity_a) + (1.0 / gap.emissivity_b) - 1.0
            if denom > 0.0:
                h_rad = (4.0 * sigma * (ta_k**3)) / denom
        for (m1, o1, m2, o2) in ((mesh_a, off_a, mesh_b, off_b), (mesh_b, off_b, mesh_a, off_a)):
            f1_idx = np.flatnonzero(m1.ext_face_codes == 5)
            f2_idx = np.flatnonzero(m2.ext_face_codes == 4)
            if not f1_idx.size or not f2_idx.size:
                continue
            z1_max = float(np.max(m1.ext_face_centers_mm[f1_idx, 2]))
            z2_min = float(np.min(m2.ext_face_centers_mm[f2_idx, 2]))
            d_gap_mm = z2_min - z1_max
            if not (1.0e-5 < d_gap_mm <= gap.max_gap_mm):
                continue
            sel1 = f1_idx[np.abs(m1.ext_face_centers_mm[f1_idx, 2] - z1_max) <= 1.0e-4]
            sel2 = f2_idx[np.abs(m2.ext_face_centers_mm[f2_idx, 2] - z2_min) <= 1.0e-4]
            h_gap = gap.k_air_w_per_mk / mm_to_m(d_gap_mm) + h_rad
            c1 = m1.ext_cell_ids[sel1]
            c2 = m2.ext_cell_ids[sel2]
            x1_0 = m1.centers_mm[c1, 0] - 0.5 * m1.sizes_mm[c1, 0]
            x1_1 = m1.centers_mm[c1, 0] + 0.5 * m1.sizes_mm[c1, 0]
            y1_0 = m1.centers_mm[c1, 1] - 0.5 * m1.sizes_mm[c1, 1]
            y1_1 = m1.centers_mm[c1, 1] + 0.5 * m1.sizes_mm[c1, 1]
            x2_0 = m2.centers_mm[c2, 0] - 0.5 * m2.sizes_mm[c2, 0]
            x2_1 = m2.centers_mm[c2, 0] + 0.5 * m2.sizes_mm[c2, 0]
            y2_0 = m2.centers_mm[c2, 1] - 0.5 * m2.sizes_mm[c2, 1]
            y2_1 = m2.centers_mm[c2, 1] + 0.5 * m2.sizes_mm[c2, 1]
            for i1 in range(len(sel1)):
                ox = np.minimum(x1_1[i1], x2_1) - np.maximum(x1_0[i1], x2_0)
                oy = np.minimum(y1_1[i1], y2_1) - np.maximum(y1_0[i1], y2_0)
                for i2 in np.flatnonzero((ox > 1.0e-9) & (oy > 1.0e-9)):
                    a_ov = mm_to_m(float(ox[i2])) * mm_to_m(float(oy[i2]))
                    r_tot = (
                        (1.0 / h_gap)
                        + float(m1.ext_r_half_m2k_per_w[sel1[i1]])
                        + float(m2.ext_r_half_m2k_per_w[sel2[i2]])
                    )
                    key = (o1 + int(c1[i1]), o2 + int(c2[i2]))
                    out[key] = out.get(key, 0.0) + (a_ov / r_tot)
    return out


def _make_prism_solid3d(radius_mm: float = 5.0, n_sides: int = 12) -> Solid3D:
    angles = np.linspace(0.0, 2.0 * math.pi, n_sides, endpoint=False)
    xs = 10.0 + radius_mm * np.cos(angles)
    ys = 10.0 + radius_mm * np.sin(angles)
    verts = np.zeros((2 * n_sides + 2, 3), dtype=np.float64)
    verts[:n_sides, 0], verts[:n_sides, 1], verts[:n_sides, 2] = xs, ys, 0.0
    verts[n_sides : 2 * n_sides, 0], verts[n_sides : 2 * n_sides, 1], verts[n_sides : 2 * n_sides, 2] = xs, ys, 4.0
    verts[2 * n_sides] = [10.0, 10.0, 0.0]
    verts[2 * n_sides + 1] = [10.0, 10.0, 4.0]
    faces: list[tuple[int, int, int]] = []
    bc, tc = 2 * n_sides, 2 * n_sides + 1
    for i in range(n_sides):
        j = (i + 1) % n_sides
        faces.append((bc, j, i))
        faces.append((tc, n_sides + i, n_sides + j))
        faces.append((i, j, n_sides + j))
        faces.append((i, n_sides + j, n_sides + i))
    vmin, vmax = verts.min(axis=0), verts.max(axis=0)
    area_xy = 0.5 * n_sides * radius_mm * radius_mm * math.sin(2.0 * math.pi / n_sides)
    return Solid3D(
        solid_id=1,
        vertices=verts,
        faces=np.asarray(faces, dtype=np.int64),
        aabb_min=(float(vmin[0]), float(vmin[1]), float(vmin[2])),
        aabb_max=(float(vmax[0]), float(vmax[1]), float(vmax[2])),
        xy_area_mm2=area_xy,
        signed_volume_mm3=area_xy * 4.0,
    )


def test_vectorized_amr_numerical_equivalence_multilevel_and_multimaterial() -> None:
    """Vectorized _build_amr_grid_mesh matches reference within 1e-12 on 2-level multi-material AMR."""
    nx, ny, nz = 8, 8, 4
    mask = np.ones((nx, ny, nz), dtype=bool)
    mask[0, 0, :] = False  # non-convex cutout to exercise internal exposed faces
    k_grid = np.full((nx, ny, nz), 180.0, dtype=np.float64)
    k_grid[2:6, 2:6, 0:2] = 390.0
    rcp_grid = np.full((nx, ny, nz), 2.4e6, dtype=np.float64)
    rcp_grid[2:6, 2:6, 0:2] = 3.4e6

    spec = ThermalSolid3DSpec(
        name="amr_equiv",
        voxel_mask=mask,
        x_edges_mm=np.linspace(0.0, 16.0, nx + 1),
        y_edges_mm=np.linspace(0.0, 16.0, ny + 1),
        z_edges_mm=np.linspace(0.0, 8.0, nz + 1),
        k_w_per_mk=k_grid,
        rho_cp_j_per_m3k=rcp_grid,
        amr_levels=2,
        amr_refine_boxes_mm=((5.0, 5.0, 0.0, 11.0, 11.0, 3.0),),
        fixed_temp_faces={"z_max": 25.0, "x_min": 30.0},
        adiabatic_faces=frozenset({"z_min", "y_max"}),
        heat_patches=(SolidHeatPatch(name="p1", power_w=2.5, box_mm=(6.0, 6.0, 0.0, 10.0, 10.0, 1.0), face="z_min"),),
    )
    aabb_min = (0.0, 0.0, 0.0)
    aabb_max = (16.0, 16.0, 8.0)

    mesh = _build_amr_grid_mesh(spec, mask, aabb_min, aabb_max, k_grid, rcp_grid)
    ref = _reference_amr_mesh_python(spec, mask, aabb_min, aabb_max, k_grid, rcp_grid)
    _assert_mesh_matches_reference(mesh, ref)
    assert int(np.max(mesh.levels)) == 2
    assert int(np.min(mesh.levels)) == 0


def test_vectorized_amr_numerical_equivalence_bvh_curved_solid() -> None:
    """Vectorized _build_amr_grid_mesh matches reference within 1e-12 on BVH-refined curved solid."""
    prism = _make_prism_solid3d(radius_mm=5.0, n_sides=12)
    bvh = TriangleBVH(prism.vertices, prism.faces)
    tri_areas = 0.5 * np.linalg.norm(np.cross(bvh.e1, bvh.e2), axis=1)
    mesh_area_mm2 = float(np.sum(tri_areas))

    spec = ThermalSolid3DSpec(
        name="bvh_amr",
        solid_3d=prism,
        voxel_size_mm=1.25,
        amr_levels=1,
        surface_area_correction=True,
    )
    aabb_min, aabb_max = prism.aabb_min, prism.aabb_max
    nx, ny, nz = 8, 8, 4
    xc = 0.5 * (np.linspace(aabb_min[0], aabb_max[0], nx + 1)[:-1] + np.linspace(aabb_min[0], aabb_max[0], nx + 1)[1:])
    yc = 0.5 * (np.linspace(aabb_min[1], aabb_max[1], ny + 1)[:-1] + np.linspace(aabb_min[1], aabb_max[1], ny + 1)[1:])
    zc = 0.5 * (np.linspace(aabb_min[2], aabb_max[2], nz + 1)[:-1] + np.linspace(aabb_min[2], aabb_max[2], nz + 1)[1:])
    gx, gy, gz = np.meshgrid(xc, yc, zc, indexing="ij")
    mask = point_inside_bvh(np.column_stack((gx.ravel(), gy.ravel(), gz.ravel())), bvh).reshape((nx, ny, nz))

    mesh = _build_amr_grid_mesh(
        spec, mask, aabb_min, aabb_max, 50.0, 3.8e6, bvh=bvh, mesh_surface_area_mm2=mesh_area_mm2
    )
    ref = _reference_amr_mesh_python(
        spec, mask, aabb_min, aabb_max, 50.0, 3.8e6, bvh=bvh, mesh_surface_area_mm2=mesh_area_mm2
    )
    _assert_mesh_matches_reference(mesh, ref)


def test_amr_cell_key_index_uint64_and_structured_fallback_equivalence() -> None:
    """Bit-packed uint64 index and >64-bit structured fallback produce identical ordering and lookups."""
    raw = np.array(
        [
            [2, 5, 3, 1],
            [0, 1, 0, 2],
            [1, 2, 1, 0],
            [0, 0, 1, 0],
            [2, 5, 3, 0],
            [1, 0, 0, 0],
        ],
        dtype=np.int64,
    )
    idx_u64 = _AMRCellKeyIndex(raw, max_lvl=2, nx0=4, ny0=4, nz0=4)
    idx_struct = _AMRCellKeyIndex(raw, max_lvl=2, nx0=4, ny0=4, nz0=4, _force_structured=True)
    assert idx_u64.use_uint64 is True
    assert idx_struct.use_uint64 is False

    ord_u64 = idx_u64.sort_order()
    ord_struct = idx_struct.sort_order()
    np.testing.assert_array_equal(ord_u64, ord_struct)

    # Queries include present, absent, negative, and out-of-bounds entries
    q_l = np.array([0, 2, 1, 2, -1, 3, 0], dtype=np.int64)
    q_x = np.array([1, 5, 2, 99, 0, 0, -1], dtype=np.int64)
    q_y = np.array([0, 3, 1, 3, 0, 0, 0], dtype=np.int64)
    q_z = np.array([2, 0, 0, 1, 0, 0, 0], dtype=np.int64)
    np.testing.assert_array_equal(
        idx_u64.lookup(q_l, q_x, q_y, q_z),
        idx_struct.lookup(q_l, q_x, q_y, q_z),
    )

    # Automatic fallback when total coordinate + level bits exceed 64
    idx_auto_fallback = _AMRCellKeyIndex(raw, max_lvl=4, nx0=1 << 20, ny0=1 << 20, nz0=1 << 20)
    assert idx_auto_fallback.use_uint64 is False
    np.testing.assert_array_equal(idx_auto_fallback.sort_order(), ord_u64)


def test_air_gap_sweepline_equivalence_mismatched_amr_and_jittered() -> None:
    """Indexed build_air_gap_couplings matches O(F1*F2) reference within 1e-12 on mismatched and AMR planes."""
    # Case 1: Mismatched tensor grids (13x17 vs 19x11)
    s_a = ThermalSolid3DSpec(name="a", box_mm=(0.0, 0.0, 0.0, 26.0, 34.0, 2.0), voxel_size_mm=(2.0, 2.0, 1.0))
    s_b = ThermalSolid3DSpec(
        name="b",
        box_mm=(1.5, 2.5, 3.2, 24.5, 31.5, 5.2),
        voxel_size_mm=(23.0 / 19.0, 29.0 / 11.0, 1.0),
    )
    m_a = voxelize_solid_spec(s_a)
    m_b = voxelize_solid_spec(s_b)
    gap = AirGapSpec(solid_a="a", solid_b="b", max_gap_mm=3.0)
    meshes = {"a": (m_a, 0), "b": (m_b, m_a.n_cells)}

    u, v, g = build_air_gap_couplings([gap], meshes, ambient_temp_c=25.0)
    ref = _reference_air_gap_couplings_quadratic([gap], meshes, ambient_temp_c=25.0)
    got = {(int(ui), int(vi)): float(gi) for ui, vi, gi in zip(u, v, g, strict=True)}
    assert set(got.keys()) == set(ref.keys())
    for k, g_ref in ref.items():
        assert got[k] == pytest.approx(g_ref, rel=1.0e-12, abs=1.0e-15)

    # Case 2: Multi-level AMR opposing planes with mixed face sizes
    s_amr_a = ThermalSolid3DSpec(
        name="amr_a",
        box_mm=(0.0, 0.0, 0.0, 12.0, 12.0, 2.0),
        voxel_size_mm=(2.0, 2.0, 1.0),
        amr_levels=2,
        amr_refine_boxes_mm=((3.0, 3.0, 1.0, 9.0, 9.0, 2.0),),
    )
    s_amr_b = ThermalSolid3DSpec(
        name="amr_b",
        box_mm=(0.0, 0.0, 3.0, 12.0, 12.0, 5.0),
        voxel_size_mm=(1.5, 1.5, 1.0),
        amr_levels=1,
        amr_refine_boxes_mm=((0.0, 0.0, 3.0, 6.0, 6.0, 4.0),),
    )
    m_amr_a = voxelize_solid_spec(s_amr_a)
    m_amr_b = voxelize_solid_spec(s_amr_b)
    gap_amr = AirGapSpec(solid_a="amr_a", solid_b="amr_b", max_gap_mm=2.0)
    meshes_amr = {"amr_a": (m_amr_a, 0), "amr_b": (m_amr_b, m_amr_a.n_cells)}

    u2, v2, g2 = build_air_gap_couplings([gap_amr], meshes_amr, ambient_temp_c=30.0)
    ref2 = _reference_air_gap_couplings_quadratic([gap_amr], meshes_amr, ambient_temp_c=30.0)
    got2 = {(int(ui), int(vi)): float(gi) for ui, vi, gi in zip(u2, v2, g2, strict=True)}
    assert set(got2.keys()) == set(ref2.keys())
    for k, g_ref in ref2.items():
        assert got2[k] == pytest.approx(g_ref, rel=1.0e-12, abs=1.0e-15)

    # Case 3: Random jittered rectangles exercising arbitrary non-grid X/Y overlap & tolerance boundary
    rng = np.random.default_rng(42)
    n1, n2 = 120, 140
    x1_0 = rng.uniform(0.0, 20.0, size=n1)
    x1_1 = x1_0 + rng.uniform(0.5, 3.0, size=n1)
    y1_0 = rng.uniform(0.0, 20.0, size=n1)
    y1_1 = y1_0 + rng.uniform(0.5, 3.0, size=n1)
    x2_0 = rng.uniform(0.0, 20.0, size=n2)
    x2_1 = x2_0 + rng.uniform(0.5, 3.0, size=n2)
    y2_0 = rng.uniform(0.0, 20.0, size=n2)
    y2_1 = y2_0 + rng.uniform(0.5, 3.0, size=n2)

    i1, i2, ox, oy = _find_overlapping_rect_pairs(x1_0, x1_1, y1_0, y1_1, x2_0, x2_1, y2_0, y2_1, tol=1.0e-9)
    got_pairs = {(int(a), int(b)): (float(dx), float(dy)) for a, b, dx, dy in zip(i1, i2, ox, oy, strict=True)}
    # Brute-force reference
    ref_pairs: dict[tuple[int, int], tuple[float, float]] = {}
    for a in range(n1):
        ox_a = np.minimum(x1_1[a], x2_1) - np.maximum(x1_0[a], x2_0)
        oy_a = np.minimum(y1_1[a], y2_1) - np.maximum(y1_0[a], y2_0)
        for b in np.flatnonzero((ox_a > 1.0e-9) & (oy_a > 1.0e-9)):
            ref_pairs[(a, int(b))] = (float(ox_a[b]), float(oy_a[b]))
    assert set(got_pairs.keys()) == set(ref_pairs.keys())
    for k, (dx_r, dy_r) in ref_pairs.items():
        assert got_pairs[k][0] == pytest.approx(dx_r, rel=1.0e-12, abs=1.0e-15)
        assert got_pairs[k][1] == pytest.approx(dy_r, rel=1.0e-12, abs=1.0e-15)


def test_amr_cprofile_removes_scalar_conductance_and_dict_lookups() -> None:
    """cProfile confirms scalar _harmonic_face_conductance and dict.get are gone from AMR hot path."""
    spec = ThermalSolid3DSpec(
        name="amr_prof",
        box_mm=(0.0, 0.0, 0.0, 12.0, 12.0, 6.0),
        voxel_size_mm=1.0,
        amr_levels=2,
        amr_refine_boxes_mm=((4.0, 4.0, 0.0, 8.0, 8.0, 3.0),),
        fixed_temp_faces={"z_max": 25.0},
    )
    pr = cProfile.Profile()
    pr.enable()
    mesh = voxelize_solid_spec(spec)
    pr.disable()
    assert mesh.n_cells > 4000

    stats = pstats.Stats(pr).stats
    harmonic_calls = 0
    dict_get_calls = 0
    for (_, _, func_name), (_, ncalls, _, _, _) in stats.items():
        if func_name == "_harmonic_face_conductance":
            harmonic_calls += ncalls
        elif func_name == "{method 'get' of 'dict' objects}":
            dict_get_calls += ncalls

    assert 1 <= harmonic_calls <= 9
    assert dict_get_calls == 0


def test_performance_amr_and_air_gap_subquadratic_scaling() -> None:
    """Verify fast 41k-cell AMR setup and sub-quadratic scaling on 40x40 vs 100x100 air-gap planes."""
    spec_41k = ThermalSolid3DSpec(
        name="amr_41k",
        box_mm=(0.0, 0.0, 0.0, 24.0, 24.0, 12.0),
        voxel_size_mm=1.0,
        amr_levels=2,
        amr_refine_boxes_mm=((8.0, 8.0, 0.0, 16.0, 16.0, 6.0),),
        fixed_temp_faces={"z_max": 25.0},
        adiabatic_faces=frozenset({"z_min"}),
    )
    t0 = time.perf_counter()
    mesh = voxelize_solid_spec(spec_41k)
    amr_ms = (time.perf_counter() - t0) * 1000.0
    assert mesh.n_cells > 40_000
    assert amr_ms < 500.0  # Baseline was 1,483.98 ms; vectorized runs in ~50-80 ms

    def _bench_air_gap(n: int) -> tuple[int, float]:
        s1 = ThermalSolid3DSpec(
            name="a", box_mm=(0.0, 0.0, 0.0, float(n), float(n), 1.0), voxel_size_mm=(1.0, 1.0, 1.0)
        )
        s2 = ThermalSolid3DSpec(
            name="b", box_mm=(0.0, 0.0, 2.0, float(n), float(n), 3.0), voxel_size_mm=(1.0, 1.0, 1.0)
        )
        m1 = voxelize_solid_spec(s1)
        m2 = voxelize_solid_spec(s2)
        gap = AirGapSpec(solid_a="a", solid_b="b", max_gap_mm=3.0)
        meshes = {"a": (m1, 0), "b": (m2, m1.n_cells)}
        # Warmup + measure best of 3
        build_air_gap_couplings([gap], meshes, ambient_temp_c=25.0)
        best_ms = float("inf")
        n_pairs = 0
        for _ in range(3):
            ts = time.perf_counter()
            u, _, _ = build_air_gap_couplings([gap], meshes, ambient_temp_c=25.0)
            best_ms = min(best_ms, (time.perf_counter() - ts) * 1000.0)
            n_pairs = int(u.size)
        return n_pairs, best_ms

    pairs_40, ms_40 = _bench_air_gap(40)
    pairs_100, ms_100 = _bench_air_gap(100)
    assert pairs_40 == 1600
    assert pairs_100 == 10000
    assert ms_100 < 150.0  # Baseline was 712.27 ms; sweep-line runs in ~10 ms
    # 100x100 has 6.25x as many faces per side as 40x40 (quadratic would be 39.06x)
    assert ms_100 / max(ms_40, 0.1) < 15.0
