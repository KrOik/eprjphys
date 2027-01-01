"""3D solid voxelization and Finite Volume Method (FVM) conductance assembly.

Bridges attributed :class:`Solid3D` meshes (from STEP or Wavefront OBJ) into
:class:`CachedThermalModel`'s sparse CSR matrix using :class:`TriangleBVH` and
:func:`point_inside_bvh` from :mod:`eprjphys.solvers.collision_3d`.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Literal

import numpy as np

from eprjphys.solvers.collision_3d import (
    VOXEL_MAX_STEP_MM,
    VOXEL_MIN_STEP_MM,
    BoardSurface3D,
    Solid3D,
    TriangleBVH,
    check_solid_manifold,
    point_inside_bvh,
)

DEFAULT_CONTACT_TOL_MM: float = 0.15
DEFAULT_MAX_VOXELS_PER_SOLID: int = 8_000
DEFAULT_MAX_TOTAL_VOXELS: int = 40_000


@dataclass(frozen=True, slots=True)
class SolidMaterialProps:
    """Isotropic thermal material properties for a 3D solid region."""

    name: str
    k_w_per_mk: float
    rho_cp_j_per_m3k: float
    emissivity: float = 0.85
    is_die: bool = False


SOLID_MATERIAL_PRESETS: dict[str, SolidMaterialProps] = {
    "epoxy_mold": SolidMaterialProps(
        name="epoxy_mold",
        k_w_per_mk=0.8,
        rho_cp_j_per_m3k=1.90e6,
        emissivity=0.90,
    ),
    "copper_slug": SolidMaterialProps(
        name="copper_slug",
        k_w_per_mk=385.0,
        rho_cp_j_per_m3k=3.45e6,
        emissivity=0.15,
    ),
    "aluminum_heatsink": SolidMaterialProps(
        name="aluminum_heatsink",
        k_w_per_mk=205.0,
        rho_cp_j_per_m3k=2.43e6,
        emissivity=0.80,
    ),
    "elastomer_tim": SolidMaterialProps(
        name="elastomer_tim",
        k_w_per_mk=3.0,
        rho_cp_j_per_m3k=2.00e6,
        emissivity=0.85,
    ),
    "silicon_die": SolidMaterialProps(
        name="silicon_die",
        k_w_per_mk=148.0,
        rho_cp_j_per_m3k=1.63e6,
        emissivity=0.70,
        is_die=True,
    ),
    "solder": SolidMaterialProps(
        name="solder",
        k_w_per_mk=58.0,
        rho_cp_j_per_m3k=1.70e6,
        emissivity=0.30,
    ),
    "ceramic": SolidMaterialProps(
        name="ceramic",
        k_w_per_mk=25.0,
        rho_cp_j_per_m3k=3.00e6,
        emissivity=0.85,
    ),
}

_MATERIAL_KEYWORDS: tuple[tuple[tuple[str, ...], str], ...] = (
    (("silicon", "die", "chip_core", "core_die"), "silicon_die"),
    (
        ("copper", "cu_", "_cu", "slug", "leadframe", "lead_frame", "exposed_pad", "epad", "tab", "pin", "lead"),
        "copper_slug",
    ),
    (("heatsink", "heat_sink", "radiator", "fin", "alum", "al6061", "al6063", "al_"), "aluminum_heatsink"),
    (("tim", "thermal_pad", "gap_pad", "elastomer", "silicone", "grease", "interface_pad"), "elastomer_tim"),
    (("solder", "sac305", "tin"), "solder"),
    (("ceramic", "alumina", "al2o3", "aln"), "ceramic"),
    (("epoxy", "mold", "emc", "plastic", "body", "package", "resin"), "epoxy_mold"),
)


def resolve_solid_material(
    solid: Solid3D,
    overrides: Mapping[str, SolidMaterialProps] | None = None,
) -> SolidMaterialProps:
    """Resolve thermal conductivity and volumetric heat capacity for a :class:`Solid3D`.

    Precedence:
    1. Explicit user ``overrides`` keyed by ``solid.name``, ``solid.material_tag``,
       ``solid.refdes``, or ``str(solid.solid_id)`` (case-insensitive fallback).
    2. Keyword match on ``solid.material_tag`` and ``solid.name``.
    3. STEP RGB color tag heuristic (copper/orange, aluminum/silver, TIM/blue-pink,
       epoxy/dark-gray).
    4. Default ``epoxy_mold`` preset.
    """
    if overrides:
        for key in (solid.name, solid.material_tag, solid.refdes, str(solid.solid_id)):
            if key and key in overrides:
                return overrides[key]
        low_overrides = {k.lower(): v for k, v in overrides.items()}
        for key in (solid.name, solid.material_tag, solid.refdes):
            if key and key.lower() in low_overrides:
                return low_overrides[key.lower()]

    label = f"{solid.material_tag} {solid.name}".strip().lower()
    if label:
        for preset_name, preset in SOLID_MATERIAL_PRESETS.items():
            if preset_name in label:
                return preset
        for keywords, preset_name in _MATERIAL_KEYWORDS:
            if any(kw in label for kw in keywords):
                return SOLID_MATERIAL_PRESETS[preset_name]

    if solid.color_rgb is not None:
        r, g, b = (float(solid.color_rgb[0]), float(solid.color_rgb[1]), float(solid.color_rgb[2]))
        if r > 0.55 and 0.20 <= g <= 0.70 and b < 0.35 and r > g > b:
            return SOLID_MATERIAL_PRESETS["copper_slug"]
        if abs(r - g) < 0.08 and abs(g - b) < 0.08:
            avg = (r + g + b) / 3.0
            if avg >= 0.55:
                return SOLID_MATERIAL_PRESETS["aluminum_heatsink"]
            if avg <= 0.25:
                return SOLID_MATERIAL_PRESETS["epoxy_mold"]
        if b > 0.55 or (r > 0.65 and b > 0.45 and g < 0.55):
            return SOLID_MATERIAL_PRESETS["elastomer_tim"]

    return SOLID_MATERIAL_PRESETS["epoxy_mold"]


@dataclass(frozen=True, slots=True)
class TimInterfaceSpec:
    """Thermal interface material (TIM) between a 3D solid contact patch and the PCB."""

    thickness_mm: float = 0.0
    k_w_per_mk: float = 3.0
    contact_resistance_k_per_w: float = 0.0
    contact_resistance_m2k_per_w: float = 0.0


@dataclass(frozen=True, slots=True)
class Solid3DThermalSpec:
    """Specification for one 3D component or heatsink solid group coupled to the PCB."""

    solids: tuple[Solid3D, ...]
    refdes: str = ""
    power_w: float = 0.0
    tim: TimInterfaceSpec = field(default_factory=TimInterfaceSpec)
    material_overrides: Mapping[str, SolidMaterialProps] = field(default_factory=dict)
    die_solid_names: tuple[str, ...] = ()
    tj_max_c: float | None = None
    target_voxel_mm: float | None = None
    max_voxels: int | None = None
    adiabatic_exterior: bool = False
    heat_injection_mode: Literal["die_or_body", "top_layer", "uniform"] = "die_or_body"
    is_powered: bool = False


@dataclass(frozen=True, slots=True)
class Solid3DThermalResult:
    """Per-solid-group 3D thermal solution summary."""

    refdes: str
    solid_names: tuple[str, ...]
    voxel_count: int
    peak_temp_c: float
    mean_temp_c: float
    die_peak_temp_c: float | None
    pcb_contact_temp_c: float | None
    pcb_contact_area_mm2: float
    exterior_area_mm2: float
    heat_to_board_w: float
    heat_to_ambient_w: float
    warnings: tuple[str, ...] = ()
    centers_mm: np.ndarray | None = None  # (N, 3) float32
    cell_sizes_mm: np.ndarray | None = None  # (N, 3) float32
    temperatures_c: np.ndarray | None = None  # (N,) float32


@dataclass(slots=True)
class _Solid3DDeviceRecord:
    """Internal book-keeping for one 3D solid spec inside :class:`CachedThermalModel`."""

    spec_idx: int
    refdes: str
    layer: str
    power_w: float
    tj_max_c: float | None
    solid_names: tuple[str, ...]
    voxel_nodes: np.ndarray
    die_nodes: np.ndarray
    heat_nodes: np.ndarray
    heat_weights: np.ndarray
    contact_vox_nodes: np.ndarray
    contact_pcb_nodes: np.ndarray
    contact_conductances: np.ndarray
    contact_areas_m2: np.ndarray
    exterior_area_mm2: float
    warnings: tuple[str, ...]
    is_powered: bool = False
    voxel_centers_mm: np.ndarray | None = None  # (N, 3) float32
    voxel_sizes_mm: np.ndarray | None = None  # (N, 3) float32


@dataclass(slots=True)
class Assembled3DVoxelNetwork:
    """Sparse FVM graph and boundary data for all 3D solid voxels."""

    start_node_idx: int
    n_voxels: int
    edge_u: np.ndarray
    edge_v: np.ndarray
    edge_g: np.ndarray
    voxel_cap_j_per_k: np.ndarray
    # Exposed exterior voxel faces for Newton-linearized convection & radiation
    ext_nodes: np.ndarray
    ext_area_m2: np.ndarray
    ext_half_res_m2k_per_w: np.ndarray
    ext_orient: np.ndarray  # 0=horizontal_up, 1=horizontal_down, 2=vertical
    ext_emissivity: np.ndarray
    ext_spec_idx: np.ndarray
    # PCB surface area covered by 3D solid contact patches (m^2)
    top_covered_area_m2: np.ndarray
    bot_covered_area_m2: np.ndarray
    devices: tuple[_Solid3DDeviceRecord, ...]
    fallback_refdes: frozenset[str]
    warnings: list[str]


def _aabbs_touch(
    a_min: tuple[float, float, float],
    a_max: tuple[float, float, float],
    b_min: tuple[float, float, float],
    b_max: tuple[float, float, float],
    tol_mm: float,
) -> bool:
    return (
        a_min[0] <= b_max[0] + tol_mm
        and b_min[0] <= a_max[0] + tol_mm
        and a_min[1] <= b_max[1] + tol_mm
        and b_min[1] <= a_max[1] + tol_mm
        and a_min[2] <= b_max[2] + tol_mm
        and b_min[2] <= a_max[2] + tol_mm
    )


def _choose_grid_dims(
    span_x: float,
    span_y: float,
    span_z: float,
    *,
    target_step_mm: float | None,
    max_voxels: int,
    z_breaks: Sequence[float] = (),
) -> tuple[int, int, int]:
    """Choose adaptive Cartesian voxel counts ``(nx, ny, nz)`` respecting ``max_voxels``."""
    sx = max(float(span_x), 1e-4)
    sy = max(float(span_y), 1e-4)
    sz = max(float(span_z), 1e-4)
    cap = max(1, int(max_voxels))

    if target_step_mm is not None and target_step_mm > 0.0:
        step = float(target_step_mm)
    else:
        vol = sx * sy * sz
        step = (vol / float(min(cap, 4_000))) ** (1.0 / 3.0)
        step = max(VOXEL_MIN_STEP_MM, min(VOXEL_MAX_STEP_MM, step))

    nx = max(1, int(round(sx / step)))
    ny = max(1, int(round(sy / step)))
    nz = max(1, int(round(sz / step)))

    # If there are distinct Z material interfaces, ensure at least 2 voxels per thin layer when budget allows.
    if len(z_breaks) >= 3:
        min_dz = min(
            z_breaks[i + 1] - z_breaks[i]
            for i in range(len(z_breaks) - 1)
            if z_breaks[i + 1] - z_breaks[i] > 1e-4
        )
        if min_dz > 0.0:
            desired_nz = max(nz, int(round(sz / max(0.5 * min_dz, VOXEL_MIN_STEP_MM))))
            if nx * ny * desired_nz <= cap:
                nz = desired_nz

    total = nx * ny * nz
    if total > cap:
        scale = (total / float(cap)) ** (1.0 / 3.0)
        nx = max(1, int(math.floor(nx / scale)))
        ny = max(1, int(math.floor(ny / scale)))
        nz = max(1, int(math.floor(nz / scale)))
        while nx * ny * nz > cap:
            if nx >= ny and nx >= nz and nx > 1:
                nx -= 1
            elif ny >= nx and ny >= nz and ny > 1:
                ny -= 1
            elif nz > 1:
                nz -= 1
            else:
                break
    return nx, ny, nz


def _voxel_pcb_cell_overlaps(
    vx0: float,
    vx1: float,
    vy0: float,
    vy1: float,
    x_edges: np.ndarray,
    y_edges: np.ndarray,
    board_area_fraction: np.ndarray | None,
) -> list[tuple[int, int, float]]:
    """Return ``[(row, col, overlap_area_m2), ...]`` for one voxel footprint on the PCB grid."""
    nx_pcb = len(x_edges) - 1
    ny_pcb = len(y_edges) - 1
    c0 = max(0, int(np.searchsorted(x_edges, vx0, side="right")) - 1)
    c1 = min(nx_pcb, int(np.searchsorted(x_edges, vx1, side="left")))
    r0 = max(0, int(np.searchsorted(y_edges, vy0, side="right")) - 1)
    r1 = min(ny_pcb, int(np.searchsorted(y_edges, vy1, side="left")))
    if c1 <= c0 or r1 <= r0:
        return []

    out: list[tuple[int, int, float]] = []
    for r in range(r0, r1):
        oy = min(vy1, float(y_edges[r + 1])) - max(vy0, float(y_edges[r]))
        if oy <= 1e-12:
            continue
        for c in range(c0, c1):
            if board_area_fraction is not None and board_area_fraction[r, c] <= 0.0:
                continue
            ox = min(vx1, float(x_edges[c + 1])) - max(vx0, float(x_edges[c]))
            if ox <= 1e-12:
                continue
            out.append((r, c, ox * oy * 1.0e-6))
    return out


def assemble_3d_voxel_network(
    specs: Sequence[Solid3DThermalSpec],
    *,
    start_node_idx: int,
    x_coords_mm: np.ndarray,
    y_coords_mm: np.ndarray,
    dx_mm: float,
    dy_mm: float,
    layer_names: Sequence[str],
    layer_z_mm: Sequence[float],
    node_id: np.ndarray,
    board_area_fraction: np.ndarray | None = None,
    board_surface_3d: BoardSurface3D | None = None,
    contact_tol_mm: float = DEFAULT_CONTACT_TOL_MM,
    max_voxels_per_solid: int = DEFAULT_MAX_VOXELS_PER_SOLID,
    max_total_voxels: int = DEFAULT_MAX_TOTAL_VOXELS,
) -> Assembled3DVoxelNetwork:
    """Voxelize attributed 3D solids and build coupled 6-neighbor + PCB TIM FVM arrays."""
    ny_pcb = len(y_coords_mm)
    nx_pcb = len(x_coords_mm)
    n_layers = len(layer_names)
    top_covered = np.zeros((ny_pcb, nx_pcb), dtype=np.float64)
    bot_covered = np.zeros((ny_pcb, nx_pcb), dtype=np.float64)

    warnings: list[str] = []
    fallback_refs: set[str] = set()

    if not specs:
        return Assembled3DVoxelNetwork(
            start_node_idx=start_node_idx,
            n_voxels=0,
            edge_u=np.zeros(0, dtype=np.int64),
            edge_v=np.zeros(0, dtype=np.int64),
            edge_g=np.zeros(0, dtype=np.float64),
            voxel_cap_j_per_k=np.zeros(0, dtype=np.float64),
            ext_nodes=np.zeros(0, dtype=np.int64),
            ext_area_m2=np.zeros(0, dtype=np.float64),
            ext_half_res_m2k_per_w=np.zeros(0, dtype=np.float64),
            ext_orient=np.zeros(0, dtype=np.int8),
            ext_emissivity=np.zeros(0, dtype=np.float64),
            ext_spec_idx=np.zeros(0, dtype=np.int32),
            top_covered_area_m2=top_covered,
            bot_covered_area_m2=bot_covered,
            devices=(),
            fallback_refdes=frozenset(),
            warnings=[],
        )

    if board_surface_3d is not None:
        board_top_z = float(board_surface_3d.top_z_mm)
        board_bot_z = float(board_surface_3d.bottom_z_mm)
    else:
        board_top_z = float(max(layer_z_mm)) if layer_z_mm else 0.0
        board_bot_z = float(min(layer_z_mm)) if layer_z_mm else -1.6

    # Flatten valid manifold sub-solids across specs; non-manifold specs fall back cleanly.
    # Each entry: (spec_idx, solid, mat_props, is_die)
    items: list[tuple[int, Solid3D, SolidMaterialProps, bool]] = []
    spec_warnings: dict[int, list[str]] = {i: [] for i in range(len(specs))}
    valid_spec_indices: set[int] = set()

    for s_idx, spec in enumerate(specs):
        if not spec.solids:
            if spec.refdes:
                fallback_refs.add(spec.refdes)
            continue
        spec_ok = True
        spec_items: list[tuple[int, Solid3D, SolidMaterialProps, bool]] = []
        die_names_low = {n.strip().lower() for n in spec.die_solid_names if n.strip()}
        for solid in spec.solids:
            is_mf = bool(solid.is_manifold)
            b_edges = 0
            nm_edges = 0
            if is_mf:
                is_mf, b_edges, nm_edges = check_solid_manifold(solid.vertices, solid.faces)
            if not is_mf:
                msg = (
                    f"3D solid {solid.name or f'solid_{solid.solid_id}'!r} "
                    f"(refdes={spec.refdes or '<unassigned>'!r}) is non-manifold or open "
                    f"(boundary_edges={b_edges}, non_manifold_edges={nm_edges}); "
                    "falling back to 2.5D/2R thermal model."
                )
                warnings.append(msg)
                spec_warnings[s_idx].append(msg)
                spec_ok = False
                break
            mat = resolve_solid_material(solid, spec.material_overrides)
            is_die = bool(
                mat.is_die
                or (solid.name and solid.name.strip().lower() in die_names_low)
                or (solid.material_tag and solid.material_tag.strip().lower() in die_names_low)
            )
            spec_items.append((s_idx, solid, mat, is_die))
        if spec_ok and spec_items:
            items.extend(spec_items)
            valid_spec_indices.add(s_idx)
        elif spec.refdes:
            fallback_refs.add(spec.refdes)

    if not items:
        return Assembled3DVoxelNetwork(
            start_node_idx=start_node_idx,
            n_voxels=0,
            edge_u=np.zeros(0, dtype=np.int64),
            edge_v=np.zeros(0, dtype=np.int64),
            edge_g=np.zeros(0, dtype=np.float64),
            voxel_cap_j_per_k=np.zeros(0, dtype=np.float64),
            ext_nodes=np.zeros(0, dtype=np.int64),
            ext_area_m2=np.zeros(0, dtype=np.float64),
            ext_half_res_m2k_per_w=np.zeros(0, dtype=np.float64),
            ext_orient=np.zeros(0, dtype=np.int8),
            ext_emissivity=np.zeros(0, dtype=np.float64),
            ext_spec_idx=np.zeros(0, dtype=np.int32),
            top_covered_area_m2=top_covered,
            bot_covered_area_m2=bot_covered,
            devices=(),
            fallback_refdes=frozenset(fallback_refs),
            warnings=warnings,
        )

    # Union-find cluster touching/overlapping solids (so multi-material packages and
    # shared heatsinks spanning multiple packages share a unified voxel grid).
    n_items = len(items)
    parent = list(range(n_items))

    def _find(x: int) -> int:
        while parent[x] != x:
            parent[x] = parent[parent[x]]
            x = parent[x]
        return x

    def _union(a: int, b: int) -> None:
        ra, rb = _find(a), _find(b)
        if ra != rb:
            parent[rb] = ra

    for i in range(n_items):
        si, solid_i = items[i][0], items[i][1]
        for j in range(i + 1, n_items):
            sj, solid_j = items[j][0], items[j][1]
            if si == sj or _aabbs_touch(
                solid_i.aabb_min, solid_i.aabb_max, solid_j.aabb_min, solid_j.aabb_max, contact_tol_mm
            ):
                _union(i, j)

    clusters_map: dict[int, list[int]] = {}
    for i in range(n_items):
        clusters_map.setdefault(_find(i), []).append(i)
    clusters = [clusters_map[k] for k in sorted(clusters_map)]

    # Allocate voxel budget across clusters respecting both per-solid and total caps.
    per_cluster_budgets: list[int] = []
    for cl in clusters:
        spec_caps = [
            specs[items[i][0]].max_voxels
            for i in cl
            if specs[items[i][0]].max_voxels is not None
        ]
        cl_cap = min(spec_caps) if spec_caps else int(max_voxels_per_solid) * len({items[i][0] for i in cl})
        cl_cap = min(cl_cap, int(max_total_voxels))
        per_cluster_budgets.append(max(1, cl_cap))

    total_budget = sum(per_cluster_budgets)
    if total_budget > max_total_voxels and total_budget > 0:
        scale_b = float(max_total_voxels) / float(total_budget)
        per_cluster_budgets = [max(1, int(math.floor(b * scale_b))) for b in per_cluster_budgets]

    x_edges = np.empty(nx_pcb + 1, dtype=np.float64)
    x_edges[:-1] = x_coords_mm - 0.5 * dx_mm
    x_edges[-1] = x_coords_mm[-1] + 0.5 * dx_mm
    y_edges = np.empty(ny_pcb + 1, dtype=np.float64)
    y_edges[:-1] = y_coords_mm - 0.5 * dy_mm
    y_edges[-1] = y_coords_mm[-1] + 0.5 * dy_mm

    edge_u_parts: list[np.ndarray] = []
    edge_v_parts: list[np.ndarray] = []
    edge_g_parts: list[np.ndarray] = []
    cap_parts: list[np.ndarray] = []

    ext_nodes_parts: list[np.ndarray] = []
    ext_area_parts: list[np.ndarray] = []
    ext_hres_parts: list[np.ndarray] = []
    ext_orient_parts: list[np.ndarray] = []
    ext_emis_parts: list[np.ndarray] = []
    ext_spec_parts: list[np.ndarray] = []

    # Per-spec accumulators
    spec_vox_nodes: dict[int, list[np.ndarray]] = {i: [] for i in valid_spec_indices}
    spec_vox_centers: dict[int, list[np.ndarray]] = {i: [] for i in valid_spec_indices}
    spec_vox_sizes: dict[int, list[np.ndarray]] = {i: [] for i in valid_spec_indices}
    spec_die_nodes: dict[int, list[np.ndarray]] = {i: [] for i in valid_spec_indices}
    spec_top_z_nodes: dict[int, list[np.ndarray]] = {i: [] for i in valid_spec_indices}
    spec_contact_vox: dict[int, list[int]] = {i: [] for i in valid_spec_indices}
    spec_contact_pcb: dict[int, list[int]] = {i: [] for i in valid_spec_indices}
    spec_contact_g: dict[int, list[float]] = {i: [] for i in valid_spec_indices}
    spec_contact_area: dict[int, list[float]] = {i: [] for i in valid_spec_indices}
    spec_ext_area_m2: dict[int, float] = {i: 0.0 for i in valid_spec_indices}
    spec_layer: dict[int, str] = {}

    next_node = int(start_node_idx)

    for cl_idx, cl in enumerate(clusters):
        cl_items = [items[i] for i in cl]
        x0 = min(it[1].aabb_min[0] for it in cl_items)
        y0 = min(it[1].aabb_min[1] for it in cl_items)
        z0 = min(it[1].aabb_min[2] for it in cl_items)
        x1 = max(it[1].aabb_max[0] for it in cl_items)
        y1 = max(it[1].aabb_max[1] for it in cl_items)
        z1 = max(it[1].aabb_max[2] for it in cl_items)

        z_breaks = sorted({round(v, 5) for it in cl_items for v in (it[1].aabb_min[2], it[1].aabb_max[2])})
        target_steps = [
            specs[it[0]].target_voxel_mm
            for it in cl_items
            if specs[it[0]].target_voxel_mm is not None
        ]
        target_step = min(target_steps) if target_steps else None
        remaining_global = max(1, int(max_total_voxels) - (next_node - int(start_node_idx)))
        cl_cap = min(per_cluster_budgets[cl_idx], remaining_global)

        nx, ny, nz = _choose_grid_dims(
            x1 - x0,
            y1 - y0,
            z1 - z0,
            target_step_mm=target_step,
            max_voxels=cl_cap,
            z_breaks=z_breaks,
        )
        vdx_mm = (x1 - x0) / float(nx)
        vdy_mm = (y1 - y0) / float(ny)
        vdz_mm = (z1 - z0) / float(nz)
        vdx_m = vdx_mm * 1.0e-3
        vdy_m = vdy_mm * 1.0e-3
        vdz_m = vdz_mm * 1.0e-3
        vox_vol_m3 = vdx_m * vdy_m * vdz_m

        xs = x0 + (np.arange(nx, dtype=np.float64) + 0.5) * vdx_mm
        ys = y0 + (np.arange(ny, dtype=np.float64) + 0.5) * vdy_mm
        zs = z0 + (np.arange(nz, dtype=np.float64) + 0.5) * vdz_mm
        gx, gy, gz = np.meshgrid(xs, ys, zs, indexing="ij")
        centers = np.column_stack((gx.ravel(), gy.ravel(), gz.ravel()))

        # Paint voxels in priority order: largest outer volume first, smaller inner/die last.
        ordered_items = sorted(
            cl_items,
            key=lambda it: (1 if it[3] else 0, -it[1].volume_mm3, it[1].solid_id),
        )
        owner_spec = np.full(nx * ny * nz, -1, dtype=np.int32)
        vox_k = np.zeros(nx * ny * nz, dtype=np.float64)
        vox_rho_cp = np.zeros(nx * ny * nz, dtype=np.float64)
        vox_emis = np.zeros(nx * ny * nz, dtype=np.float64)
        vox_is_die = np.zeros(nx * ny * nz, dtype=bool)
        vox_adiabatic = np.zeros(nx * ny * nz, dtype=bool)

        for s_idx, solid, mat, is_die in ordered_items:
            bvh = TriangleBVH(solid.vertices, solid.faces)
            inside = point_inside_bvh(centers, bvh)
            if not np.any(inside):
                continue
            owner_spec[inside] = s_idx
            vox_k[inside] = float(mat.k_w_per_mk)
            vox_rho_cp[inside] = float(mat.rho_cp_j_per_m3k)
            vox_emis[inside] = float(mat.emissivity)
            vox_is_die[inside] = bool(is_die)
            vox_adiabatic[inside] = bool(specs[s_idx].adiabatic_exterior)

        owner_3d = owner_spec.reshape((nx, ny, nz))
        active_mask = owner_3d >= 0
        n_act = int(np.count_nonzero(active_mask))
        if n_act == 0:
            continue

        vox_id_3d = np.full((nx, ny, nz), -1, dtype=np.int64)
        vox_id_3d[active_mask] = np.arange(next_node, next_node + n_act, dtype=np.int64)
        k_3d = vox_k.reshape((nx, ny, nz))
        rcp_3d = vox_rho_cp.reshape((nx, ny, nz))
        emis_3d = vox_emis.reshape((nx, ny, nz))
        die_3d = vox_is_die.reshape((nx, ny, nz))
        adiab_3d = vox_adiabatic.reshape((nx, ny, nz))

        cap_parts.append(rcp_3d[active_mask] * vox_vol_m3)

        # Track per-spec voxel nodes, geometry, die nodes, and top-z nodes
        centers_3d = centers.reshape((nx, ny, nz, 3))
        cell_size_vec = np.array([vdx_mm, vdy_mm, vdz_mm], dtype=np.float32)
        for s_idx in {it[0] for it in cl_items}:
            smask = owner_3d == s_idx
            if not np.any(smask):
                continue
            spec_vox_nodes[s_idx].append(vox_id_3d[smask])
            s_centers = np.asarray(centers_3d[smask], dtype=np.float32)
            spec_vox_centers[s_idx].append(s_centers)
            spec_vox_sizes[s_idx].append(
                np.broadcast_to(cell_size_vec, s_centers.shape).copy()
            )
            dmask = smask & die_3d
            if np.any(dmask):
                spec_die_nodes[s_idx].append(vox_id_3d[dmask])
            z_levels = np.flatnonzero(np.any(smask, axis=(0, 1)))
            if z_levels.size:
                top_k = int(z_levels[-1])
                spec_top_z_nodes[s_idx].append(vox_id_3d[:, :, top_k][smask[:, :, top_k]])

        # 6-neighbor harmonic-mean internal conductances: G = (2*k1*k2/(k1+k2)) * (A / ds)
        if nx > 1:
            m = active_mask[:-1, :, :] & active_mask[1:, :, :]
            if np.any(m):
                k1 = k_3d[:-1, :, :][m]
                k2 = k_3d[1:, :, :][m]
                k_harm = (2.0 * k1 * k2) / np.maximum(k1 + k2, 1.0e-30)
                edge_u_parts.append(vox_id_3d[:-1, :, :][m])
                edge_v_parts.append(vox_id_3d[1:, :, :][m])
                edge_g_parts.append(k_harm * (vdy_m * vdz_m / vdx_m))
        if ny > 1:
            m = active_mask[:, :-1, :] & active_mask[:, 1:, :]
            if np.any(m):
                k1 = k_3d[:, :-1, :][m]
                k2 = k_3d[:, 1:, :][m]
                k_harm = (2.0 * k1 * k2) / np.maximum(k1 + k2, 1.0e-30)
                edge_u_parts.append(vox_id_3d[:, :-1, :][m])
                edge_v_parts.append(vox_id_3d[:, 1:, :][m])
                edge_g_parts.append(k_harm * (vdx_m * vdz_m / vdy_m))
        if nz > 1:
            m = active_mask[:, :, :-1] & active_mask[:, :, 1:]
            if np.any(m):
                k1 = k_3d[:, :, :-1][m]
                k2 = k_3d[:, :, 1:][m]
                k_harm = (2.0 * k1 * k2) / np.maximum(k1 + k2, 1.0e-30)
                edge_u_parts.append(vox_id_3d[:, :, :-1][m])
                edge_v_parts.append(vox_id_3d[:, :, 1:][m])
                edge_g_parts.append(k_harm * (vdx_m * vdy_m / vdz_m))

        # PCB contact patch detection (-z face touching top_z_mm, or +z face touching bottom_z_mm)
        contact_bot_face = np.zeros((nx, ny, nz), dtype=bool)
        contact_top_face = np.zeros((nx, ny, nz), dtype=bool)
        # First pass: collect raw contact entries per spec so total area is known for lump R_c
        raw_contacts: list[tuple[int, int, int, int, float, float, int]] = []
        # (s_idx, vox_node, pcb_node, layer_idx, area_m2, k_vox, is_top_board_side)
        for iz in range(nz):
            face_z_bot = z0 + iz * vdz_mm
            face_z_top = z0 + (iz + 1) * vdz_mm
            hits_top_board = abs(face_z_bot - board_top_z) <= contact_tol_mm
            hits_bot_board = abs(face_z_top - board_bot_z) <= contact_tol_mm
            if not (hits_top_board or hits_bot_board):
                continue
            for ix in range(nx):
                vx0 = x0 + ix * vdx_mm
                vx1 = vx0 + vdx_mm
                for iy in range(ny):
                    if not active_mask[ix, iy, iz]:
                        continue
                    s_idx = int(owner_3d[ix, iy, iz])
                    vnode = int(vox_id_3d[ix, iy, iz])
                    kv = float(k_3d[ix, iy, iz])
                    if hits_top_board and (iz == 0 or not active_mask[ix, iy, iz - 1]):
                        ov = _voxel_pcb_cell_overlaps(
                            vx0, vx1, y0 + iy * vdy_mm, y0 + (iy + 1) * vdy_mm,
                            x_edges, y_edges, board_area_fraction,
                        )
                        if ov:
                            contact_bot_face[ix, iy, iz] = True
                            spec_layer.setdefault(s_idx, layer_names[0])
                            for r, c, area_m2 in ov:
                                top_covered[r, c] += area_m2
                                raw_contacts.append((s_idx, vnode, int(node_id[0, r, c]), 0, area_m2, kv, 1))
                    if hits_bot_board and (iz == nz - 1 or not active_mask[ix, iy, iz + 1]):
                        ov = _voxel_pcb_cell_overlaps(
                            vx0, vx1, y0 + iy * vdy_mm, y0 + (iy + 1) * vdy_mm,
                            x_edges, y_edges, board_area_fraction,
                        )
                        if ov:
                            contact_top_face[ix, iy, iz] = True
                            bot_li = n_layers - 1
                            spec_layer.setdefault(s_idx, layer_names[bot_li])
                            for r, c, area_m2 in ov:
                                bot_covered[r, c] += area_m2
                                raw_contacts.append((s_idx, vnode, int(node_id[bot_li, r, c]), bot_li, area_m2, kv, 0))

        if raw_contacts:
            area_by_spec: dict[int, float] = {}
            for s_idx, _, _, _, area_m2, _, _ in raw_contacts:
                area_by_spec[s_idx] = area_by_spec.get(s_idx, 0.0) + area_m2
            cu_list: list[int] = []
            cv_list: list[int] = []
            cg_list: list[float] = []
            for s_idx, vnode, pnode, _li, area_m2, kv, _is_top in raw_contacts:
                tim = specs[s_idx].tim
                r_half = 0.5 * vdz_m / max(kv * area_m2, 1.0e-30)
                r_bulk = (
                    (tim.thickness_mm * 1.0e-3) / max(tim.k_w_per_mk * area_m2, 1.0e-30)
                    if tim.thickness_mm > 0.0
                    else 0.0
                )
                r_c = 0.0
                if tim.contact_resistance_m2k_per_w > 0.0:
                    r_c += tim.contact_resistance_m2k_per_w / max(area_m2, 1.0e-30)
                if tim.contact_resistance_k_per_w > 0.0:
                    a_tot = area_by_spec.get(s_idx, area_m2)
                    r_c += tim.contact_resistance_k_per_w * (a_tot / max(area_m2, 1.0e-30))
                g_val = 1.0 / max(r_half + r_bulk + r_c, 1.0e-30)
                cu_list.append(vnode)
                cv_list.append(pnode)
                cg_list.append(g_val)
                spec_contact_vox[s_idx].append(vnode)
                spec_contact_pcb[s_idx].append(pnode)
                spec_contact_g[s_idx].append(g_val)
                spec_contact_area[s_idx].append(area_m2)
            edge_u_parts.append(np.asarray(cu_list, dtype=np.int64))
            edge_v_parts.append(np.asarray(cv_list, dtype=np.int64))
            edge_g_parts.append(np.asarray(cg_list, dtype=np.float64))

        # Exposed exterior voxel faces (6 directions)
        def _add_exposed(
            face_mask: np.ndarray,
            area_m2: float,
            ds_m: float,
            orient_code: int,
            *,
            _adiab: np.ndarray = adiab_3d,
            _vox_id: np.ndarray = vox_id_3d,
            _k: np.ndarray = k_3d,
            _emis: np.ndarray = emis_3d,
            _owner: np.ndarray = owner_3d,
        ) -> None:
            m = face_mask & (~_adiab)
            if not np.any(m):
                return
            nodes = _vox_id[m]
            ks = _k[m]
            emis = _emis[m]
            s_ids = _owner[m]
            ext_nodes_parts.append(nodes)
            ext_area_parts.append(np.full(nodes.size, area_m2, dtype=np.float64))
            ext_hres_parts.append(0.5 * ds_m / np.maximum(ks, 1.0e-12))
            ext_orient_parts.append(np.full(nodes.size, orient_code, dtype=np.int8))
            ext_emis_parts.append(emis)
            ext_spec_parts.append(s_ids)
            for sid in np.unique(s_ids):
                spec_ext_area_m2[int(sid)] += float(np.count_nonzero(s_ids == sid)) * area_m2

        # -x, +x (vertical = 2)
        exp_mx = active_mask.copy()
        exp_mx[1:, :, :] &= ~active_mask[:-1, :, :]
        _add_exposed(exp_mx, vdy_m * vdz_m, vdx_m, 2)

        exp_px = active_mask.copy()
        exp_px[:-1, :, :] &= ~active_mask[1:, :, :]
        _add_exposed(exp_px, vdy_m * vdz_m, vdx_m, 2)

        # -y, +y (vertical = 2)
        exp_my = active_mask.copy()
        exp_my[:, 1:, :] &= ~active_mask[:, :-1, :]
        _add_exposed(exp_my, vdx_m * vdz_m, vdy_m, 2)

        exp_py = active_mask.copy()
        exp_py[:, :-1, :] &= ~active_mask[:, 1:, :]
        _add_exposed(exp_py, vdx_m * vdz_m, vdy_m, 2)

        # -z (horizontal_down = 1, excluding PCB contact faces)
        exp_mz = active_mask.copy()
        exp_mz[:, :, 1:] &= ~active_mask[:, :, :-1]
        exp_mz &= ~contact_bot_face
        _add_exposed(exp_mz, vdx_m * vdy_m, vdz_m, 1)

        # +z (horizontal_up = 0, excluding PCB contact faces)
        exp_pz = active_mask.copy()
        exp_pz[:, :, :-1] &= ~active_mask[:, :, 1:]
        exp_pz &= ~contact_top_face
        _add_exposed(exp_pz, vdx_m * vdy_m, vdz_m, 0)

        next_node += n_act

    devices: list[_Solid3DDeviceRecord] = []
    for s_idx in sorted(valid_spec_indices):
        spec = specs[s_idx]
        v_nodes = (
            np.concatenate(spec_vox_nodes[s_idx])
            if spec_vox_nodes[s_idx]
            else np.zeros(0, dtype=np.int64)
        )
        if v_nodes.size == 0:
            if spec.refdes:
                fallback_refs.add(spec.refdes)
            continue
        d_nodes = (
            np.concatenate(spec_die_nodes[s_idx])
            if spec_die_nodes[s_idx]
            else np.zeros(0, dtype=np.int64)
        )
        top_nodes = (
            np.concatenate(spec_top_z_nodes[s_idx])
            if spec_top_z_nodes[s_idx]
            else np.zeros(0, dtype=np.int64)
        )

        if spec.heat_injection_mode == "top_layer" and top_nodes.size > 0:
            h_nodes = top_nodes
        elif spec.heat_injection_mode == "die_or_body" and d_nodes.size > 0:
            h_nodes = d_nodes
        else:
            h_nodes = v_nodes
        h_weights = np.full(h_nodes.size, 1.0 / float(h_nodes.size), dtype=np.float64)

        v_centers = (
            np.concatenate(spec_vox_centers[s_idx], axis=0)
            if spec_vox_centers[s_idx]
            else np.zeros((0, 3), dtype=np.float32)
        )
        v_sizes = (
            np.concatenate(spec_vox_sizes[s_idx], axis=0)
            if spec_vox_sizes[s_idx]
            else np.zeros((0, 3), dtype=np.float32)
        )
        devices.append(
            _Solid3DDeviceRecord(
                spec_idx=s_idx,
                refdes=spec.refdes or f"SOLID3D_{s_idx + 1}",
                layer=spec_layer.get(s_idx, layer_names[0]),
                power_w=float(spec.power_w),
                tj_max_c=float(spec.tj_max_c) if spec.tj_max_c is not None else None,
                solid_names=tuple(s.name or f"solid_{s.solid_id}" for s in spec.solids),
                voxel_nodes=v_nodes,
                die_nodes=d_nodes,
                heat_nodes=h_nodes,
                heat_weights=h_weights,
                contact_vox_nodes=np.asarray(spec_contact_vox[s_idx], dtype=np.int64),
                contact_pcb_nodes=np.asarray(spec_contact_pcb[s_idx], dtype=np.int64),
                contact_conductances=np.asarray(spec_contact_g[s_idx], dtype=np.float64),
                contact_areas_m2=np.asarray(spec_contact_area[s_idx], dtype=np.float64),
                exterior_area_mm2=spec_ext_area_m2[s_idx] * 1.0e6,
                warnings=tuple(spec_warnings[s_idx]),
                is_powered=bool(spec.is_powered or spec.power_w > 0.0),
                voxel_centers_mm=v_centers,
                voxel_sizes_mm=v_sizes,
            )
        )

    n_voxels = next_node - int(start_node_idx)
    return Assembled3DVoxelNetwork(
        start_node_idx=int(start_node_idx),
        n_voxels=n_voxels,
        edge_u=np.concatenate(edge_u_parts) if edge_u_parts else np.zeros(0, dtype=np.int64),
        edge_v=np.concatenate(edge_v_parts) if edge_v_parts else np.zeros(0, dtype=np.int64),
        edge_g=np.concatenate(edge_g_parts) if edge_g_parts else np.zeros(0, dtype=np.float64),
        voxel_cap_j_per_k=np.concatenate(cap_parts) if cap_parts else np.zeros(0, dtype=np.float64),
        ext_nodes=np.concatenate(ext_nodes_parts) if ext_nodes_parts else np.zeros(0, dtype=np.int64),
        ext_area_m2=np.concatenate(ext_area_parts) if ext_area_parts else np.zeros(0, dtype=np.float64),
        ext_half_res_m2k_per_w=np.concatenate(ext_hres_parts) if ext_hres_parts else np.zeros(0, dtype=np.float64),
        ext_orient=np.concatenate(ext_orient_parts) if ext_orient_parts else np.zeros(0, dtype=np.int8),
        ext_emissivity=np.concatenate(ext_emis_parts) if ext_emis_parts else np.zeros(0, dtype=np.float64),
        ext_spec_idx=np.concatenate(ext_spec_parts) if ext_spec_parts else np.zeros(0, dtype=np.int32),
        top_covered_area_m2=top_covered,
        bot_covered_area_m2=bot_covered,
        devices=tuple(devices),
        fallback_refdes=frozenset(fallback_refs),
        warnings=warnings,
    )


__all__ = [
    "Assembled3DVoxelNetwork",
    "DEFAULT_CONTACT_TOL_MM",
    "DEFAULT_MAX_TOTAL_VOXELS",
    "DEFAULT_MAX_VOXELS_PER_SOLID",
    "SOLID_MATERIAL_PRESETS",
    "Solid3DThermalResult",
    "Solid3DThermalSpec",
    "SolidMaterialProps",
    "TimInterfaceSpec",
    "assemble_3d_voxel_network",
    "resolve_solid_material",
]
