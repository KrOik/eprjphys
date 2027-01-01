"""3D Cartesian and 2-to-1 AMR finite-volume (FVM) solid thermal solver primitives.

Builds pure-NumPy/SciPy 3D voxel solid conductance graphs, exposed exterior faces,
Dirichlet boundary faces, parametric finned heatsinks, BVH-voxelized arbitrary
meshes, solid-to-PCB / solid-to-junction TIM couplings, and stagnant-air gap
couplings for direct assembly into ``CachedThermalModel``'s global SPD CSR matrix.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Any, Literal

import numpy as np

from eprjphys.core.units import (
    CELSIUS_TO_KELVIN as CELSIUS_TO_KELVIN,
)
from eprjphys.core.units import (
    CU_VOLUMETRIC_HEAT_CAPACITY_J_PER_M3K,
    MM_TO_METERS,
    mm_to_m,
)
from eprjphys.core.units import (
    STEFAN_BOLTZMANN as STEFAN_BOLTZMANN,
)
from eprjphys.solvers.collision_3d import (
    VOXEL_MAX_STEP_MM,
    VOXEL_MIN_STEP_MM,
    BoardSurface3D,
    Solid3D,
    TriangleBVH,
    check_solid_manifold,
    point_inside_bvh,
)

# Reconciled volumetric thermal properties: (k [W/(m*K)], rho*cp [J/(m^3*K)], emissivity)
RHO_CP_ALUMINUM_J_PER_M3K: float = 2.43e6  # ~2700 kg/m^3 * 900 J/(kg*K)
RHO_CP_COPPER_J_PER_M3K: float = CU_VOLUMETRIC_HEAT_CAPACITY_J_PER_M3K  # 3.45e6 J/(m^3*K)
RHO_CP_STEEL_J_PER_M3K: float = 3.80e6  # 7850 kg/m^3 * 484 J/(kg*K)
RHO_CP_PACKAGE_J_PER_M3K: float = 1.90e6  # epoxy mold compound volumetric heat capacity
K_ALUMINUM_W_PER_MK: float = 205.0  # extruded 6061/6063 heatsink aluminum
K_COPPER_W_PER_MK: float = 385.0  # electronic-grade copper slug / leadframe
K_AIR_300K_W_PER_MK: float = 0.0263

DEFAULT_MAX_SOLID_VOXELS: int = 100_000
DEFAULT_CONTACT_TOL_MM: float = 0.15
DEFAULT_MAX_VOXELS_PER_SOLID: int = 8_000
DEFAULT_MAX_TOTAL_VOXELS: int = 40_000

# Face normal codes used by exterior-face convection/radiation coupling:
# 0: +Z (horizontal_up), 1: -Z (horizontal_down), 2: +/-X or +/-Y (vertical)
FACE_ORIENT_UP: int = 0
FACE_ORIENT_DOWN: int = 1
FACE_ORIENT_VERTICAL: int = 2

_FACE_NAMES: tuple[str, ...] = ("x_min", "x_max", "y_min", "y_max", "z_min", "z_max")
_FACE_DELTAS: tuple[tuple[int, int, int], ...] = (
    (-1, 0, 0),
    (1, 0, 0),
    (0, -1, 0),
    (0, 1, 0),
    (0, 0, -1),
    (0, 0, 1),
)
_FACE_AXIS: tuple[int, ...] = (0, 0, 1, 1, 2, 2)
_FACE_ORIENT: tuple[int, ...] = (
    FACE_ORIENT_VERTICAL,
    FACE_ORIENT_VERTICAL,
    FACE_ORIENT_VERTICAL,
    FACE_ORIENT_VERTICAL,
    FACE_ORIENT_DOWN,
    FACE_ORIENT_UP,
)


@dataclass(frozen=True, slots=True)
class SolidMaterialProps:
    """Isotropic thermal material properties for a 3D solid domain."""

    name: str = "aluminum"
    k_w_per_mk: float = K_ALUMINUM_W_PER_MK
    rho_cp_j_per_m3k: float = RHO_CP_ALUMINUM_J_PER_M3K
    emissivity: float = 0.85
    is_die: bool = False

    def __post_init__(self) -> None:
        if not math.isfinite(self.k_w_per_mk) or self.k_w_per_mk <= 0.0:
            raise ValueError("SolidMaterialProps.k_w_per_mk must be positive and finite.")
        if not math.isfinite(self.rho_cp_j_per_m3k) or self.rho_cp_j_per_m3k <= 0.0:
            raise ValueError("SolidMaterialProps.rho_cp_j_per_m3k must be positive and finite.")
        if not math.isfinite(self.emissivity) or not (0.0 <= self.emissivity <= 1.0):
            raise ValueError("SolidMaterialProps.emissivity must be in [0.0, 1.0].")


SOLID_MATERIAL_PRESETS: dict[str, SolidMaterialProps] = {
    "epoxy_mold": SolidMaterialProps(
        name="epoxy_mold",
        k_w_per_mk=0.8,
        rho_cp_j_per_m3k=RHO_CP_PACKAGE_J_PER_M3K,
        emissivity=0.90,
    ),
    "copper_slug": SolidMaterialProps(
        name="copper_slug",
        k_w_per_mk=K_COPPER_W_PER_MK,
        rho_cp_j_per_m3k=RHO_CP_COPPER_J_PER_M3K,
        emissivity=0.15,
    ),
    "aluminum_heatsink": SolidMaterialProps(
        name="aluminum_heatsink",
        k_w_per_mk=K_ALUMINUM_W_PER_MK,
        rho_cp_j_per_m3k=RHO_CP_ALUMINUM_J_PER_M3K,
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
        (
            "copper",
            "cu_",
            "_cu",
            "slug",
            "leadframe",
            "lead_frame",
            "exposed_pad",
            "epad",
            "tab",
            "pin",
            "lead",
        ),
        "copper_slug",
    ),
    (
        ("heatsink", "heat_sink", "radiator", "fin", "alum", "al6061", "al6063", "al_"),
        "aluminum_heatsink",
    ),
    (
        ("tim", "thermal_pad", "gap_pad", "elastomer", "silicone", "grease", "interface_pad"),
        "elastomer_tim",
    ),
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
        r, g, b = (
            float(solid.color_rgb[0]),
            float(solid.color_rgb[1]),
            float(solid.color_rgb[2]),
        )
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
class ThermalInterfaceSpec:
    """Thermal interface material (TIM) and contact resistance specification in SI meters.

    Total area-specific interface resistance is
    ``R''_iface = t_tim_m / k_tim_w_per_mk + r_c1_m2k_per_w + r_c2_m2k_per_w`` [m^2*K/W],
    plus an optional lumped contact resistance ``contact_resistance_k_per_w`` [K/W]
    distributed uniformly across the total contact patch area ``A_tot`` as
    ``R''_lumped = contact_resistance_k_per_w * A_tot``.
    """

    t_tim_m: float = 0.0
    k_tim_w_per_mk: float = 3.0
    r_c1_m2k_per_w: float = 0.0
    r_c2_m2k_per_w: float = 0.0
    contact_resistance_k_per_w: float = 0.0

    def __post_init__(self) -> None:
        if not math.isfinite(self.t_tim_m) or self.t_tim_m < 0.0:
            raise ValueError("t_tim_m must be non-negative and finite.")
        if not math.isfinite(self.k_tim_w_per_mk) or self.k_tim_w_per_mk <= 0.0:
            raise ValueError("k_tim_w_per_mk must be positive and finite.")
        if not math.isfinite(self.r_c1_m2k_per_w) or self.r_c1_m2k_per_w < 0.0:
            raise ValueError("r_c1_m2k_per_w must be non-negative and finite.")
        if not math.isfinite(self.r_c2_m2k_per_w) or self.r_c2_m2k_per_w < 0.0:
            raise ValueError("r_c2_m2k_per_w must be non-negative and finite.")
        if (
            not math.isfinite(self.contact_resistance_k_per_w)
            or self.contact_resistance_k_per_w < 0.0
        ):
            raise ValueError("contact_resistance_k_per_w must be non-negative and finite.")

    @property
    def area_resistance_m2k_per_w(self) -> float:
        return (
            (self.t_tim_m / self.k_tim_w_per_mk if self.t_tim_m > 0.0 else 0.0)
            + self.r_c1_m2k_per_w
            + self.r_c2_m2k_per_w
        )


def interface_conductance_w_per_k(
    area_m2: float | np.ndarray,
    interface: ThermalInterfaceSpec,
    *,
    half_cell_resistance_m2k_per_w: float | np.ndarray = 0.0,
    total_contact_area_m2: float | None = None,
) -> float | np.ndarray:
    """Compute thermal interface conductance ``G = A / (t_TIM/k_TIM + R_c1 + R_c2 + R_c*A_tot + R_half)``."""
    r_area: float | np.ndarray = interface.area_resistance_m2k_per_w
    if interface.contact_resistance_k_per_w > 0.0:
        a_tot = area_m2 if total_contact_area_m2 is None else float(total_contact_area_m2)
        r_area = r_area + interface.contact_resistance_k_per_w * a_tot
    r_tot = r_area + half_cell_resistance_m2k_per_w
    if isinstance(area_m2, np.ndarray) or isinstance(r_tot, np.ndarray):
        a_arr = np.asarray(area_m2, dtype=np.float64)
        r_arr = np.asarray(r_tot, dtype=np.float64)
        return np.where(r_arr > 0.0, a_arr / np.maximum(r_arr, 1.0e-30), 0.0)
    if r_tot <= 0.0:
        return 0.0
    return float(area_m2) / float(r_tot)


@dataclass(frozen=True, slots=True)
class SolidHeatPatch:
    """Localized heat power injected directly into a 3D solid face or sub-volume."""

    name: str
    power_w: float
    box_mm: tuple[float, float, float, float, float, float]
    face: str | None = None  # optional face filter: "z_min", "z_max", etc.

    def __post_init__(self) -> None:
        if not math.isfinite(self.power_w) or self.power_w < 0.0:
            raise ValueError(f"SolidHeatPatch {self.name!r} power_w must be non-negative finite.")
        if self.face is not None and self.face not in _FACE_NAMES:
            raise ValueError(f"Unsupported SolidHeatPatch face {self.face!r}; expected one of {_FACE_NAMES}.")


@dataclass(frozen=True, slots=True)
class AirGapSpec:
    """Stagnant-air conduction and linearized radiation across a narrow parallel gap."""

    solid_a: str
    solid_b: str  # solid name, or "board_top" / "board_bottom"
    max_gap_mm: float = 5.0
    k_air_w_per_mk: float = K_AIR_300K_W_PER_MK
    emissivity_a: float = 0.85
    emissivity_b: float = 0.85
    include_radiation: bool = True

    def __post_init__(self) -> None:
        if not math.isfinite(self.max_gap_mm) or self.max_gap_mm <= 0.0:
            raise ValueError("AirGapSpec.max_gap_mm must be positive and finite.")
        if not math.isfinite(self.k_air_w_per_mk) or self.k_air_w_per_mk <= 0.0:
            raise ValueError("AirGapSpec.k_air_w_per_mk must be positive and finite.")


@dataclass(slots=True)
class ThermalSolid3DSpec:
    """Specification for a 3D voxel/AMR FVM solid coupled into ``CachedThermalModel``."""

    name: str
    # Geometry: supply one of box_mm, solid_3d, (mesh_vertices_mm + mesh_faces), or voxel_mask.
    box_mm: tuple[float, float, float, float, float, float] | None = None
    solid_3d: Solid3D | None = None
    mesh_vertices_mm: np.ndarray | None = None
    mesh_faces: np.ndarray | None = None
    voxel_mask: np.ndarray | None = None
    x_edges_mm: np.ndarray | None = None
    y_edges_mm: np.ndarray | None = None
    z_edges_mm: np.ndarray | None = None

    # Thermal material (scalar or 3D array matching voxel_mask for multi-material solids)
    k_w_per_mk: float | np.ndarray = K_ALUMINUM_W_PER_MK
    rho_cp_j_per_m3k: float | np.ndarray = RHO_CP_ALUMINUM_J_PER_M3K
    emissivity: float = 0.85
    h_conv_w_per_m2k: float | None = None

    # Boundary conditions on outer AABB faces ("x_min", "x_max", "y_min", "y_max", "z_min", "z_max")
    adiabatic_faces: frozenset[str] = field(default_factory=frozenset)
    fixed_temp_faces: Mapping[str, float] = field(default_factory=dict)
    heat_patches: Sequence[SolidHeatPatch] = ()

    # Coupling to 2.5D PCB or 2R junction nodes
    attach_layer: str | None = None
    attach_junctions: tuple[str, ...] = ()
    interface: ThermalInterfaceSpec = field(default_factory=ThermalInterfaceSpec)
    contact_z_tolerance_mm: float = 0.25

    # Discretization and AMR controls
    voxel_size_mm: float | tuple[float, float, float] | None = None
    amr_levels: int = 0
    amr_refine_boxes_mm: Sequence[tuple[float, float, float, float, float, float]] = ()
    surface_area_correction: bool = True
    max_voxels: int | None = None

    def __post_init__(self) -> None:
        if not self.name:
            raise ValueError("ThermalSolid3DSpec.name must be non-empty.")
        if self.amr_levels < 0 or self.amr_levels > 4:
            raise ValueError("ThermalSolid3DSpec.amr_levels must be in [0, 4].")
        for f in self.adiabatic_faces:
            if f not in _FACE_NAMES:
                raise ValueError(f"Unknown adiabatic face {f!r}; expected one of {_FACE_NAMES}.")
        for f, t_val in self.fixed_temp_faces.items():
            if f not in _FACE_NAMES:
                raise ValueError(f"Unknown fixed_temp face {f!r}; expected one of {_FACE_NAMES}.")
            if not math.isfinite(float(t_val)):
                raise ValueError(f"fixed_temp_faces[{f!r}] must be finite.")


@dataclass(slots=True)
class Solid3DThermalResult:
    """Solved 3D temperature field and heat-flow diagnostics for one coupled 3D solid."""

    name: str
    node_ids: np.ndarray
    centers_mm: np.ndarray  # (N, 3)
    cell_sizes_mm: np.ndarray  # (N, 3)
    temperatures_c: np.ndarray  # (N,)
    peak_temp_c: float
    mean_temp_c: float
    min_temp_c: float
    total_volume_m3: float
    heat_capacity_j_per_k: float
    power_in_w: float = 0.0
    convection_heat_w: float = 0.0
    radiation_heat_w: float = 0.0
    fixed_bc_heat_w: float = 0.0
    surface_area_scale: float = 1.0


@dataclass(slots=True)
class VoxelSolidMesh:
    """Discretized 3D Cartesian / 2-to-1 AMR FVM solid ready for global CSR assembly."""

    name: str
    spec: ThermalSolid3DSpec
    n_cells: int
    centers_mm: np.ndarray  # (N, 3)
    sizes_mm: np.ndarray  # (N, 3)
    levels: np.ndarray  # (N,) int32
    k_w_per_mk: np.ndarray  # (N,)
    rho_cp_j_per_m3k: np.ndarray  # (N,)
    volumes_m3: np.ndarray  # (N,)
    aabb_min_mm: tuple[float, float, float]
    aabb_max_mm: tuple[float, float, float]

    # Internal conductance edges (local cell indices 0..n_cells-1)
    edge_u: np.ndarray
    edge_v: np.ndarray
    edge_g: np.ndarray

    # Exterior faces (local cell indices 0..n_cells-1)
    ext_cell_ids: np.ndarray
    ext_face_codes: np.ndarray  # 0..5 matching _FACE_NAMES
    ext_area_m2: np.ndarray
    ext_orient: np.ndarray  # 0=up, 1=down, 2=vertical
    ext_r_half_m2k_per_w: np.ndarray
    ext_emissivity: np.ndarray
    ext_h_override: np.ndarray  # NaN -> use model convection; else explicit h [W/(m^2*K)]
    ext_face_centers_mm: np.ndarray  # (M, 3)

    # Fixed-temperature (Dirichlet) exterior faces (local cell indices)
    fixed_cell_ids: np.ndarray
    fixed_g_w_per_k: np.ndarray
    fixed_temp_c: np.ndarray

    # Heat patch loads (local cell indices, watts)
    patch_rhs_w: np.ndarray  # (N,)
    surface_area_scale: float = 1.0


def _harmonic_face_conductance(
    k1: float | np.ndarray,
    k2: float | np.ndarray,
    d1_m: float | np.ndarray,
    d2_m: float | np.ndarray,
    area_m2: float | np.ndarray,
) -> float | np.ndarray:
    """Conservative two-point face conductance with harmonic conductivity.

    For equal cell widths ``d1 == d2 == d``, this reduces identically to
    ``(2 * k1 * k2 / (k1 + k2)) * (area_m2 / d)``.
    """
    r_series = 0.5 * d1_m / np.maximum(k1, 1.0e-30) + 0.5 * d2_m / np.maximum(k2, 1.0e-30)
    return area_m2 / np.maximum(r_series, 1.0e-30)


def _box_intersects_box(
    a_min: np.ndarray,
    a_max: np.ndarray,
    b_box: tuple[float, float, float, float, float, float],
) -> np.ndarray:
    """Vectorized AABB intersection test between ``(N, 3)`` boxes and one 6-tuple box."""
    return (
        (a_max[:, 0] >= b_box[0] - 1.0e-9)
        & (a_min[:, 0] <= b_box[3] + 1.0e-9)
        & (a_max[:, 1] >= b_box[1] - 1.0e-9)
        & (a_min[:, 1] <= b_box[4] + 1.0e-9)
        & (a_max[:, 2] >= b_box[2] - 1.0e-9)
        & (a_min[:, 2] <= b_box[5] + 1.0e-9)
    )


def _resolve_voxel_step(
    extents_mm: tuple[float, float, float],
    requested: float | tuple[float, float, float] | None,
    max_voxels: int,
    amr_levels: int,
) -> tuple[int, int, int]:
    """Choose base Cartesian grid counts ``(nx, ny, nz)`` respecting ``max_voxels``."""
    lx, ly, lz = extents_mm
    if requested is None:
        # Aim for ~2000-8000 base cells (or fewer when AMR will refine locally).
        target = max(64, min(max_voxels // (8 ** min(amr_levels, 2)), 4096))
        vol = max(lx * ly * lz, 1.0e-9)
        step = (vol / float(target)) ** (1.0 / 3.0)
        sx = sy = sz = max(step, 0.05)
    elif isinstance(requested, (tuple, list)):
        sx, sy, sz = float(requested[0]), float(requested[1]), float(requested[2])
    else:
        sx = sy = sz = float(requested)

    if sx <= 0.0 or sy <= 0.0 or sz <= 0.0:
        raise ValueError("voxel_size_mm must be positive.")

    nx = max(1, int(round(lx / sx)))
    ny = max(1, int(round(ly / sy)))
    nz = max(1, int(round(lz / sz)))

    # Enforce explicit DOF cap on the base grid.
    base_cap = max(1, max_voxels)
    if nx * ny * nz > base_cap:
        scale = (float(nx * ny * nz) / float(base_cap)) ** (1.0 / 3.0)
        nx = max(1, int(math.floor(nx / scale)))
        ny = max(1, int(math.floor(ny / scale)))
        nz = max(1, int(math.floor(nz / scale)))
        while nx * ny * nz > base_cap:
            if nx >= ny and nx >= nz and nx > 1:
                nx -= 1
            elif ny >= nx and ny >= nz and ny > 1:
                ny -= 1
            elif nz > 1:
                nz -= 1
            else:
                break
    return nx, ny, nz


def _build_tensor_grid_mesh(
    spec: ThermalSolid3DSpec,
    mask: np.ndarray,
    x_edges_mm: np.ndarray,
    y_edges_mm: np.ndarray,
    z_edges_mm: np.ndarray,
    k_grid: np.ndarray,
    rho_cp_grid: np.ndarray,
    *,
    mesh_surface_area_mm2: float | None = None,
) -> VoxelSolidMesh:
    """Build a uniform or non-uniform tensor-product Cartesian FVM mesh (amr_levels == 0)."""
    nx, ny, nz = mask.shape
    dx_arr = np.diff(x_edges_mm)
    dy_arr = np.diff(y_edges_mm)
    dz_arr = np.diff(z_edges_mm)
    xc = 0.5 * (x_edges_mm[:-1] + x_edges_mm[1:])
    yc = 0.5 * (y_edges_mm[:-1] + y_edges_mm[1:])
    zc = 0.5 * (z_edges_mm[:-1] + z_edges_mm[1:])

    ix, iy, iz = np.nonzero(mask)
    n_cells = int(ix.size)
    if n_cells == 0:
        raise ValueError(f"3D solid {spec.name!r} voxelized to 0 active cells.")

    cell_idx = np.full((nx, ny, nz), -1, dtype=np.int32)
    cell_idx[ix, iy, iz] = np.arange(n_cells, dtype=np.int32)

    centers_mm = np.column_stack((xc[ix], yc[iy], zc[iz]))
    sizes_mm = np.column_stack((dx_arr[ix], dy_arr[iy], dz_arr[iz]))
    levels = np.zeros(n_cells, dtype=np.int32)
    k_vals = k_grid[ix, iy, iz].astype(np.float64, copy=False)
    rcp_vals = rho_cp_grid[ix, iy, iz].astype(np.float64, copy=False)

    dx_m = sizes_mm[:, 0] * MM_TO_METERS
    dy_m = sizes_mm[:, 1] * MM_TO_METERS
    dz_m = sizes_mm[:, 2] * MM_TO_METERS
    volumes_m3 = dx_m * dy_m * dz_m

    # Internal 6-neighbor face conductances along +X, +Y, +Z.
    u_parts: list[np.ndarray] = []
    v_parts: list[np.ndarray] = []
    g_parts: list[np.ndarray] = []

    if nx > 1:
        pair_x = mask[:-1, :, :] & mask[1:, :, :]
        px, py, pz = np.nonzero(pair_x)
        if px.size:
            u = cell_idx[px, py, pz]
            v = cell_idx[px + 1, py, pz]
            area = (dy_arr[py] * MM_TO_METERS) * (dz_arr[pz] * MM_TO_METERS)
            g = _harmonic_face_conductance(
                k_grid[px, py, pz],
                k_grid[px + 1, py, pz],
                dx_arr[px] * MM_TO_METERS,
                dx_arr[px + 1] * MM_TO_METERS,
                area,
            )
            u_parts.append(u)
            v_parts.append(v)
            g_parts.append(g)

    if ny > 1:
        pair_y = mask[:, :-1, :] & mask[:, 1:, :]
        px, py, pz = np.nonzero(pair_y)
        if px.size:
            u = cell_idx[px, py, pz]
            v = cell_idx[px, py + 1, pz]
            area = (dx_arr[px] * MM_TO_METERS) * (dz_arr[pz] * MM_TO_METERS)
            g = _harmonic_face_conductance(
                k_grid[px, py, pz],
                k_grid[px, py + 1, pz],
                dy_arr[py] * MM_TO_METERS,
                dy_arr[py + 1] * MM_TO_METERS,
                area,
            )
            u_parts.append(u)
            v_parts.append(v)
            g_parts.append(g)

    if nz > 1:
        pair_z = mask[:, :, :-1] & mask[:, :, 1:]
        px, py, pz = np.nonzero(pair_z)
        if px.size:
            u = cell_idx[px, py, pz]
            v = cell_idx[px, py, pz + 1]
            area = (dx_arr[px] * MM_TO_METERS) * (dy_arr[py] * MM_TO_METERS)
            g = _harmonic_face_conductance(
                k_grid[px, py, pz],
                k_grid[px, py, pz + 1],
                dz_arr[pz] * MM_TO_METERS,
                dz_arr[pz + 1] * MM_TO_METERS,
                area,
            )
            u_parts.append(u)
            v_parts.append(v)
            g_parts.append(g)

    edge_u = np.concatenate(u_parts) if u_parts else np.zeros(0, dtype=np.int32)
    edge_v = np.concatenate(v_parts) if v_parts else np.zeros(0, dtype=np.int32)
    edge_g = np.concatenate(g_parts) if g_parts else np.zeros(0, dtype=np.float64)

    aabb_min = (float(x_edges_mm[0]), float(y_edges_mm[0]), float(z_edges_mm[0]))
    aabb_max = (float(x_edges_mm[-1]), float(y_edges_mm[-1]), float(z_edges_mm[-1]))

    # Extract exposed exterior faces across all 6 directions.
    ext_cell_list: list[np.ndarray] = []
    ext_code_list: list[np.ndarray] = []
    ext_area_list: list[np.ndarray] = []
    ext_orient_list: list[np.ndarray] = []
    ext_rhalf_list: list[np.ndarray] = []
    ext_fc_list: list[np.ndarray] = []

    fixed_cell_list: list[np.ndarray] = []
    fixed_g_list: list[np.ndarray] = []
    fixed_t_list: list[np.ndarray] = []

    total_raw_ext_area_m2 = 0.0

    for f_code, fname in enumerate(_FACE_NAMES):
        dx_step, dy_step, dz_step = _FACE_DELTAS[f_code]
        axis = _FACE_AXIS[f_code]

        # Identify active cells whose neighbor in direction f_code is outside/empty.
        exposed = mask.copy()
        if dx_step == -1:
            exposed[1:, :, :] &= ~mask[:-1, :, :]
        elif dx_step == 1:
            exposed[:-1, :, :] &= ~mask[1:, :, :]
        elif dy_step == -1:
            exposed[:, 1:, :] &= ~mask[:, :-1, :]
        elif dy_step == 1:
            exposed[:, :-1, :] &= ~mask[:, 1:, :]
        elif dz_step == -1:
            exposed[:, :, 1:] &= ~mask[:, :, :-1]
        else:
            exposed[:, :, :-1] &= ~mask[:, :, 1:]

        ex, ey, ez = np.nonzero(exposed)
        if not ex.size:
            continue

        cids = cell_idx[ex, ey, ez]
        if axis == 0:
            f_area = (dy_arr[ey] * MM_TO_METERS) * (dz_arr[ez] * MM_TO_METERS)
            d_n_m = dx_arr[ex] * MM_TO_METERS
            fx = x_edges_mm[ex] if dx_step < 0 else x_edges_mm[ex + 1]
            fy = yc[ey]
            fz = zc[ez]
            at_outer = np.abs(fx - (aabb_min[0] if dx_step < 0 else aabb_max[0])) <= 1.0e-6
        elif axis == 1:
            f_area = (dx_arr[ex] * MM_TO_METERS) * (dz_arr[ez] * MM_TO_METERS)
            d_n_m = dy_arr[ey] * MM_TO_METERS
            fx = xc[ex]
            fy = y_edges_mm[ey] if dy_step < 0 else y_edges_mm[ey + 1]
            fz = zc[ez]
            at_outer = np.abs(fy - (aabb_min[1] if dy_step < 0 else aabb_max[1])) <= 1.0e-6
        else:
            f_area = (dx_arr[ex] * MM_TO_METERS) * (dy_arr[ey] * MM_TO_METERS)
            d_n_m = dz_arr[ez] * MM_TO_METERS
            fx = xc[ex]
            fy = yc[ey]
            fz = z_edges_mm[ez] if dz_step < 0 else z_edges_mm[ez + 1]
            at_outer = np.abs(fz - (aabb_min[2] if dz_step < 0 else aabb_max[2])) <= 1.0e-6

        total_raw_ext_area_m2 += float(np.sum(f_area))
        k_loc = k_grid[ex, ey, ez]
        r_half = 0.5 * d_n_m / np.maximum(k_loc, 1.0e-30)

        # Split into fixed-temperature outer faces, adiabatic outer faces, and active convective faces.
        if fname in spec.fixed_temp_faces:
            t_fix = float(spec.fixed_temp_faces[fname])
            is_fix = at_outer
            if np.any(is_fix):
                fixed_cell_list.append(cids[is_fix])
                fixed_g_list.append(f_area[is_fix] / np.maximum(r_half[is_fix], 1.0e-30))
                fixed_t_list.append(np.full(int(np.count_nonzero(is_fix)), t_fix, dtype=np.float64))
            keep = ~is_fix
        elif fname in spec.adiabatic_faces:
            keep = ~at_outer
        else:
            keep = np.ones(cids.size, dtype=bool)

        if np.any(keep):
            ext_cell_list.append(cids[keep])
            ext_code_list.append(np.full(int(np.count_nonzero(keep)), f_code, dtype=np.int8))
            ext_area_list.append(f_area[keep])
            ext_orient_list.append(
                np.full(int(np.count_nonzero(keep)), _FACE_ORIENT[f_code], dtype=np.int8)
            )
            ext_rhalf_list.append(r_half[keep])
            ext_fc_list.append(np.column_stack((fx[keep], fy[keep], fz[keep])))

    area_scale = 1.0
    if (
        spec.surface_area_correction
        and mesh_surface_area_mm2 is not None
        and mesh_surface_area_mm2 > 0.0
        and total_raw_ext_area_m2 > 0.0
    ):
        mesh_area_m2 = mesh_surface_area_mm2 * 1.0e-6
        area_scale = float(np.clip(mesh_area_m2 / total_raw_ext_area_m2, 0.5, 1.2))

    ext_cell_ids = np.concatenate(ext_cell_list) if ext_cell_list else np.zeros(0, dtype=np.int32)
    ext_face_codes = np.concatenate(ext_code_list) if ext_code_list else np.zeros(0, dtype=np.int8)
    ext_area_m2 = (
        np.concatenate(ext_area_list) * area_scale if ext_area_list else np.zeros(0, dtype=np.float64)
    )
    ext_orient = np.concatenate(ext_orient_list) if ext_orient_list else np.zeros(0, dtype=np.int8)
    ext_r_half = np.concatenate(ext_rhalf_list) if ext_rhalf_list else np.zeros(0, dtype=np.float64)
    ext_face_centers = (
        np.vstack(ext_fc_list) if ext_fc_list else np.zeros((0, 3), dtype=np.float64)
    )
    ext_emissivity = np.full(ext_cell_ids.size, float(spec.emissivity), dtype=np.float64)
    h_ov = math.nan if spec.h_conv_w_per_m2k is None else float(spec.h_conv_w_per_m2k)
    ext_h_override = np.full(ext_cell_ids.size, h_ov, dtype=np.float64)

    fixed_cell_ids = (
        np.concatenate(fixed_cell_list) if fixed_cell_list else np.zeros(0, dtype=np.int32)
    )
    fixed_g_w_per_k = (
        np.concatenate(fixed_g_list) if fixed_g_list else np.zeros(0, dtype=np.float64)
    )
    fixed_temp_c = np.concatenate(fixed_t_list) if fixed_t_list else np.zeros(0, dtype=np.float64)

    patch_rhs_w = _compute_heat_patch_rhs(
        spec, centers_mm, sizes_mm, aabb_min, aabb_max
    )

    return VoxelSolidMesh(
        name=spec.name,
        spec=spec,
        n_cells=n_cells,
        centers_mm=centers_mm,
        sizes_mm=sizes_mm,
        levels=levels,
        k_w_per_mk=k_vals,
        rho_cp_j_per_m3k=rcp_vals,
        volumes_m3=volumes_m3,
        aabb_min_mm=aabb_min,
        aabb_max_mm=aabb_max,
        edge_u=edge_u,
        edge_v=edge_v,
        edge_g=edge_g,
        ext_cell_ids=ext_cell_ids,
        ext_face_codes=ext_face_codes,
        ext_area_m2=ext_area_m2,
        ext_orient=ext_orient,
        ext_r_half_m2k_per_w=ext_r_half,
        ext_emissivity=ext_emissivity,
        ext_h_override=ext_h_override,
        ext_face_centers_mm=ext_face_centers,
        fixed_cell_ids=fixed_cell_ids,
        fixed_g_w_per_k=fixed_g_w_per_k,
        fixed_temp_c=fixed_temp_c,
        patch_rhs_w=patch_rhs_w,
        surface_area_scale=area_scale,
    )


_AMR_STRUCT_KEY_DTYPE = np.dtype(
    [("l", np.int64), ("x", np.int64), ("y", np.int64), ("z", np.int64)]
)


class _AMRCellKeyIndex:
    """Sorted cell key index supporting vectorized ``np.searchsorted`` neighbor queries.

    Packs ``(level, ix, iy, iz)`` into 64-bit unsigned integer keys whenever the dynamic
    bit widths fit within 64 bits, and falls back to a structured ``int64`` key array
    otherwise so coordinate encoding never overflows.
    """

    __slots__ = (
        "max_lvl",
        "max_ix",
        "max_iy",
        "max_iz",
        "use_uint64",
        "shift_l",
        "shift_x",
        "shift_y",
        "sorted_keys",
        "n_cells",
    )

    def __init__(
        self,
        raw_cells: np.ndarray,
        max_lvl: int,
        nx0: int,
        ny0: int,
        nz0: int,
        *,
        _force_structured: bool = False,
    ) -> None:
        self.max_lvl = max_lvl
        self.max_ix = nx0 << max_lvl
        self.max_iy = ny0 << max_lvl
        self.max_iz = nz0 << max_lvl
        self.n_cells = int(raw_cells.shape[0])

        bits_l = max(1, max_lvl.bit_length()) if max_lvl > 0 else 1
        bits_x = max(1, (self.max_ix - 1).bit_length()) if self.max_ix > 1 else 1
        bits_y = max(1, (self.max_iy - 1).bit_length()) if self.max_iy > 1 else 1
        bits_z = max(1, (self.max_iz - 1).bit_length()) if self.max_iz > 1 else 1

        self.use_uint64 = (not _force_structured) and (bits_l + bits_x + bits_y + bits_z <= 64)
        self.shift_y = bits_z
        self.shift_x = bits_y + bits_z
        self.shift_l = bits_x + bits_y + bits_z

        keys = self._encode(
            raw_cells[:, 0], raw_cells[:, 1], raw_cells[:, 2], raw_cells[:, 3]
        )
        self.sorted_keys = keys

    def _encode(
        self,
        lvl: np.ndarray,
        ix: np.ndarray,
        iy: np.ndarray,
        iz: np.ndarray,
    ) -> np.ndarray:
        if self.use_uint64:
            return (
                (lvl.astype(np.uint64) << np.uint64(self.shift_l))
                | (ix.astype(np.uint64) << np.uint64(self.shift_x))
                | (iy.astype(np.uint64) << np.uint64(self.shift_y))
                | iz.astype(np.uint64)
            )
        out = np.empty(lvl.shape[0], dtype=_AMR_STRUCT_KEY_DTYPE)
        out["l"] = lvl
        out["x"] = ix
        out["y"] = iy
        out["z"] = iz
        return out

    def sort_order(self) -> np.ndarray:
        order = np.argsort(self.sorted_keys, kind="quicksort")
        self.sorted_keys = self.sorted_keys[order]
        return order

    def lookup(
        self,
        q_lvl: np.ndarray,
        q_ix: np.ndarray,
        q_iy: np.ndarray,
        q_iz: np.ndarray,
    ) -> np.ndarray:
        """Return cell index in ``0..n_cells-1`` for each query, or ``-1`` if absent."""
        n_q = int(q_lvl.shape[0])
        out = np.full(n_q, -1, dtype=np.int32)
        if n_q == 0 or self.n_cells == 0:
            return out

        in_bounds = (
            (q_lvl >= 0)
            & (q_lvl <= self.max_lvl)
            & (q_ix >= 0)
            & (q_ix < self.max_ix)
            & (q_iy >= 0)
            & (q_iy < self.max_iy)
            & (q_iz >= 0)
            & (q_iz < self.max_iz)
        )
        valid_idx = np.flatnonzero(in_bounds)
        if not valid_idx.size:
            return out

        q_keys = self._encode(
            q_lvl[valid_idx], q_ix[valid_idx], q_iy[valid_idx], q_iz[valid_idx]
        )
        pos = np.searchsorted(self.sorted_keys, q_keys)
        in_range = pos < self.n_cells
        if not np.any(in_range):
            return out

        safe_pos = np.minimum(pos, self.n_cells - 1)
        matched = in_range & (self.sorted_keys[safe_pos] == q_keys)
        if np.any(matched):
            out[valid_idx[matched]] = pos[matched].astype(np.int32, copy=False)
        return out


_OCTREE_CHILD_OFFSETS = np.array(
    [[ox, oy, oz] for ox in (0, 1) for oy in (0, 1) for oz in (0, 1)],
    dtype=np.int64,
)


def _split_amr_cells_vec(parents: np.ndarray) -> np.ndarray:
    """Split ``(M, 4)`` ``(lvl, ix, iy, iz)`` parent cells into ``(8*M, 4)`` children."""
    n_p = int(parents.shape[0])
    children = np.empty((n_p, 8, 4), dtype=np.int64)
    children[:, :, 0] = parents[:, 0:1] + 1
    children[:, :, 1:] = (parents[:, None, 1:] << 1) + _OCTREE_CHILD_OFFSETS[None, :, :]
    return children.reshape(n_p * 8, 4)


def _build_amr_grid_mesh(
    spec: ThermalSolid3DSpec,
    base_mask: np.ndarray,
    aabb_min: tuple[float, float, float],
    aabb_max: tuple[float, float, float],
    k_scalar_or_grid: float | np.ndarray,
    rcp_scalar_or_grid: float | np.ndarray,
    *,
    bvh: TriangleBVH | None = None,
    mesh_surface_area_mm2: float | None = None,
    max_voxels: int = DEFAULT_MAX_SOLID_VOXELS,
) -> VoxelSolidMesh:
    """Build a 2-to-1 balanced Cartesian AMR FVM mesh with conservative hanging-node faces."""
    nx0, ny0, nz0 = base_mask.shape
    dx0 = (aabb_max[0] - aabb_min[0]) / float(nx0)
    dy0 = (aabb_max[1] - aabb_min[1]) / float(ny0)
    dz0 = (aabb_max[2] - aabb_min[2]) / float(nz0)
    max_lvl = int(spec.amr_levels)

    # Collect refinement boxes: explicit boxes + heat patch boxes.
    refine_boxes: list[tuple[float, float, float, float, float, float]] = list(
        spec.amr_refine_boxes_mm
    )
    for hp in spec.heat_patches:
        refine_boxes.append(hp.box_mm)

    # Start with active level-0 cells as an (N, 4) int64 table of (level, ix, iy, iz).
    ix0, iy0, iz0 = np.nonzero(base_mask)
    if not ix0.size:
        raise ValueError(f"3D solid {spec.name!r} voxelized to 0 active cells.")
    cell_arr = np.column_stack(
        (
            np.zeros(ix0.size, dtype=np.int64),
            ix0.astype(np.int64, copy=False),
            iy0.astype(np.int64, copy=False),
            iz0.astype(np.int64, copy=False),
        )
    )
    aabb_min_arr = np.array(aabb_min, dtype=np.float64)

    # Step 1: Refine cells intersecting refinement boxes (or BVH boundary cells if no boxes given).
    for lvl in range(max_lvl):
        at_lvl_idx = np.flatnonzero(cell_arr[:, 0] == lvl)
        if not at_lvl_idx.size:
            break

        if refine_boxes:
            scale = 0.5 ** lvl
            sx, sy, sz = dx0 * scale, dy0 * scale, dz0 * scale
            c_min = np.column_stack(
                (
                    aabb_min[0] + cell_arr[at_lvl_idx, 1] * sx,
                    aabb_min[1] + cell_arr[at_lvl_idx, 2] * sy,
                    aabb_min[2] + cell_arr[at_lvl_idx, 3] * sz,
                )
            )
            c_max = c_min + np.array((sx, sy, sz), dtype=np.float64)
            hit = np.zeros(at_lvl_idx.size, dtype=bool)
            for rb in refine_boxes:
                hit |= _box_intersects_box(c_min, c_max, rb)
            split_pos = at_lvl_idx[hit]
        elif bvh is not None:
            # Refine boundary cells (cells with at least one empty same-level neighbor).
            lvl_key_index = _AMRCellKeyIndex(cell_arr, max_lvl, nx0, ny0, nz0)
            lvl_key_index.sort_order()
            lvl_l = cell_arr[at_lvl_idx, 0]
            lvl_x = cell_arr[at_lvl_idx, 1]
            lvl_y = cell_arr[at_lvl_idx, 2]
            lvl_z = cell_arr[at_lvl_idx, 3]
            is_boundary = np.zeros(at_lvl_idx.size, dtype=bool)
            for dx_s, dy_s, dz_s in _FACE_DELTAS:
                rem_b = np.flatnonzero(~is_boundary)
                if not rem_b.size:
                    break
                nb = lvl_key_index.lookup(
                    lvl_l[rem_b],
                    lvl_x[rem_b] + dx_s,
                    lvl_y[rem_b] + dy_s,
                    lvl_z[rem_b] + dz_s,
                )
                is_boundary[rem_b[nb < 0]] = True
            split_pos = at_lvl_idx[is_boundary]
        else:
            break

        if not split_pos.size:
            break

        # Respect max_voxels budget (+7 net cells per split).
        budget = max(0, (max_voxels - int(cell_arr.shape[0])) // 7)
        if split_pos.size > budget:
            split_pos = split_pos[:budget]
        if not split_pos.size:
            break

        children = _split_amr_cells_vec(cell_arr[split_pos])
        if bvh is not None and children.shape[0]:
            # Filter newly refined children against the exact BVH so curved boundaries sharpen.
            scale_c = 0.5 ** (lvl + 1)
            step_c = np.array((dx0 * scale_c, dy0 * scale_c, dz0 * scale_c), dtype=np.float64)
            pts = aabb_min_arr + (children[:, 1:] + 0.5) * step_c
            inside = point_inside_bvh(pts, bvh)
            children = children[inside]

        keep_mask = np.ones(cell_arr.shape[0], dtype=bool)
        keep_mask[split_pos] = False
        cell_arr = (
            np.vstack((cell_arr[keep_mask], children))
            if children.shape[0]
            else cell_arr[keep_mask]
        )

    # Step 2: Enforce 2-to-1 balance across all face neighbors (bottom-up from max_lvl down to 2).
    for lvl in range(max_lvl, 1, -1):
        while True:
            bal_index = _AMRCellKeyIndex(cell_arr, max_lvl, nx0, ny0, nz0)
            bal_order = bal_index.sort_order()
            cell_arr = cell_arr[bal_order]

            at_lvl = cell_arr[cell_arr[:, 0] == lvl]
            if not at_lvl.shape[0]:
                break

            to_balance_mask = np.zeros(cell_arr.shape[0], dtype=bool)
            for dx_s, dy_s, dz_s in _FACE_DELTAS:
                nx_a = at_lvl[:, 1] + dx_s
                ny_a = at_lvl[:, 2] + dy_s
                nz_a = at_lvl[:, 3] + dz_s
                valid = (nx_a >= 0) & (ny_a >= 0) & (nz_a >= 0)
                if not np.any(valid):
                    continue
                vx = nx_a[valid]
                vy = ny_a[valid]
                vz = nz_a[valid]
                for c_lvl in range(lvl - 2, -1, -1):
                    if not vx.size:
                        break
                    shift = lvl - c_lvl
                    nb = bal_index.lookup(
                        np.full(vx.size, c_lvl, dtype=np.int64),
                        vx >> shift,
                        vy >> shift,
                        vz >> shift,
                    )
                    found = nb >= 0
                    if np.any(found):
                        to_balance_mask[nb[found]] = True
                        vx = vx[~found]
                        vy = vy[~found]
                        vz = vz[~found]

            bal_pos = np.flatnonzero(to_balance_mask)
            if not bal_pos.size:
                break

            budget = max(0, (max_voxels - int(cell_arr.shape[0])) // 7)
            if budget == 0:
                break
            if bal_pos.size > budget:
                bal_pos = bal_pos[:budget]

            children = _split_amr_cells_vec(cell_arr[bal_pos])
            keep_mask = np.ones(cell_arr.shape[0], dtype=bool)
            keep_mask[bal_pos] = False
            cell_arr = np.vstack((cell_arr[keep_mask], children))

    # Sort deterministically by (level, ix, iy, iz) for reproducible node ordering.
    n_cells = int(cell_arr.shape[0])
    if n_cells == 0:
        raise ValueError(f"3D solid {spec.name!r} AMR mesh has 0 active cells.")

    key_index = _AMRCellKeyIndex(cell_arr, max_lvl, nx0, ny0, nz0)
    order = key_index.sort_order()

    lvl_arr = cell_arr[order, 0]
    ix_arr = cell_arr[order, 1]
    iy_arr = cell_arr[order, 2]
    iz_arr = cell_arr[order, 3]

    scales = np.ldexp(np.ones(n_cells, dtype=np.float64), -lvl_arr)
    sx_arr = dx0 * scales
    sy_arr = dy0 * scales
    sz_arr = dz0 * scales

    sizes_mm = np.column_stack((sx_arr, sy_arr, sz_arr))
    centers_mm = np.column_stack(
        (
            aabb_min[0] + (ix_arr + 0.5) * sx_arr,
            aabb_min[1] + (iy_arr + 0.5) * sy_arr,
            aabb_min[2] + (iz_arr + 0.5) * sz_arr,
        )
    )
    levels = lvl_arr.astype(np.int32)

    b_ix = ix_arr >> lvl_arr
    b_iy = iy_arr >> lvl_arr
    b_iz = iz_arr >> lvl_arr
    if isinstance(k_scalar_or_grid, np.ndarray):
        k_vals = k_scalar_or_grid[b_ix, b_iy, b_iz].astype(np.float64, copy=False)
    else:
        k_vals = np.full(n_cells, float(k_scalar_or_grid), dtype=np.float64)
    if isinstance(rcp_scalar_or_grid, np.ndarray):
        rcp_vals = rcp_scalar_or_grid[b_ix, b_iy, b_iz].astype(np.float64, copy=False)
    else:
        rcp_vals = np.full(n_cells, float(rcp_scalar_or_grid), dtype=np.float64)

    sx_m = sx_arr * MM_TO_METERS
    sy_m = sy_arr * MM_TO_METERS
    sz_m = sz_arr * MM_TO_METERS
    volumes_m3 = sx_m * sy_m * sz_m
    dims_m = (sx_m, sy_m, sz_m)
    areas_m2 = (sy_m * sz_m, sx_m * sz_m, sx_m * sy_m)
    all_cids = np.arange(n_cells, dtype=np.int32)

    # Step 3: Build conservative internal + hanging-node conductances and exterior faces.
    u_parts: list[np.ndarray] = []
    v_parts: list[np.ndarray] = []
    g_parts: list[np.ndarray] = []

    ext_cell_list: list[np.ndarray] = []
    ext_code_list: list[np.ndarray] = []
    ext_area_list: list[np.ndarray] = []
    ext_orient_list: list[np.ndarray] = []
    ext_rhalf_list: list[np.ndarray] = []
    ext_fc_list: list[np.ndarray] = []

    fixed_cell_list: list[np.ndarray] = []
    fixed_g_list: list[np.ndarray] = []
    fixed_t_list: list[np.ndarray] = []

    total_raw_ext_area_m2 = 0.0

    for f_code, fname in enumerate(_FACE_NAMES):
        dx_s, dy_s, dz_s = _FACE_DELTAS[f_code]
        axis = _FACE_AXIS[f_code]
        f_area = areas_m2[axis]
        d_i = dims_m[axis]

        nx_arr = ix_arr + dx_s
        ny_arr = iy_arr + dy_s
        nz_arr = iz_arr + dz_s

        # 1. Check same-level neighbor across all active cells.
        nb_same = key_index.lookup(lvl_arr, nx_arr, ny_arr, nz_arr)
        has_same = nb_same >= 0
        if f_code in (1, 3, 5) and np.any(has_same):
            u_same = all_cids[has_same]
            v_same = nb_same[has_same]
            g_same = _harmonic_face_conductance(
                k_vals[u_same],
                k_vals[v_same],
                d_i[u_same],
                d_i[u_same],
                f_area[u_same],
            )
            u_parts.append(u_same)
            v_parts.append(v_same)
            g_parts.append(g_same)

        unmatched = ~has_same

        # 2. Check coarser neighbor (level - 1) -> hanging-node sub-face (stamped from fine side).
        coarse_cand = np.flatnonzero(
            unmatched & (lvl_arr > 0) & (nx_arr >= 0) & (ny_arr >= 0) & (nz_arr >= 0)
        )
        if coarse_cand.size:
            nb_coarse = key_index.lookup(
                lvl_arr[coarse_cand] - 1,
                nx_arr[coarse_cand] >> 1,
                ny_arr[coarse_cand] >> 1,
                nz_arr[coarse_cand] >> 1,
            )
            hit_coarse = nb_coarse >= 0
            if np.any(hit_coarse):
                c_fine = coarse_cand[hit_coarse]
                c_coarse = nb_coarse[hit_coarse]
                g_hang = _harmonic_face_conductance(
                    k_vals[c_fine],
                    k_vals[c_coarse],
                    d_i[c_fine],
                    d_i[c_coarse],
                    f_area[c_fine],
                )
                u_parts.append(c_coarse)
                v_parts.append(c_fine.astype(np.int32, copy=False))
                g_parts.append(g_hang)
                unmatched[c_fine] = False

        # 3. Check finer neighbors (level + 1): if any exist, they stamp the sub-faces in (2).
        fine_cand = np.flatnonzero(unmatched & (lvl_arr < max_lvl))
        if fine_cand.size:
            rem_fine = fine_cand
            for o1 in (0, 1):
                for o2 in (0, 1):
                    if not rem_fine.size:
                        break
                    q_l = lvl_arr[rem_fine] + 1
                    if axis == 0:
                        q_x = (ix_arr[rem_fine] << 1) + (2 if dx_s > 0 else -1)
                        q_y = (iy_arr[rem_fine] << 1) + o1
                        q_z = (iz_arr[rem_fine] << 1) + o2
                    elif axis == 1:
                        q_x = (ix_arr[rem_fine] << 1) + o1
                        q_y = (iy_arr[rem_fine] << 1) + (2 if dy_s > 0 else -1)
                        q_z = (iz_arr[rem_fine] << 1) + o2
                    else:
                        q_x = (ix_arr[rem_fine] << 1) + o1
                        q_y = (iy_arr[rem_fine] << 1) + o2
                        q_z = (iz_arr[rem_fine] << 1) + (2 if dz_s > 0 else -1)
                    nb_fine = key_index.lookup(q_l, q_x, q_y, q_z)
                    hit_fine = nb_fine >= 0
                    if np.any(hit_fine):
                        unmatched[rem_fine[hit_fine]] = False
                        rem_fine = rem_fine[~hit_fine]

        # 4. Otherwise, remaining unmatched faces are exposed exterior faces.
        rem = np.flatnonzero(unmatched)
        if not rem.size:
            continue

        rem_cids = rem.astype(np.int32, copy=False)
        f_area_rem = f_area[rem]
        d_i_rem = d_i[rem]
        total_raw_ext_area_m2 += float(np.sum(f_area_rem))
        r_half = 0.5 * d_i_rem / np.maximum(k_vals[rem], 1.0e-30)

        fc = centers_mm[rem].copy()
        sign = -1.0 if f_code in (0, 2, 4) else 1.0
        fc[:, axis] += 0.5 * sign * sizes_mm[rem, axis]
        target_coord = aabb_min[axis] if sign < 0 else aabb_max[axis]
        at_outer = np.abs(fc[:, axis] - target_coord) <= 1.0e-6

        if fname in spec.fixed_temp_faces:
            t_fix = float(spec.fixed_temp_faces[fname])
            is_fix = at_outer
            if np.any(is_fix):
                fixed_cell_list.append(rem_cids[is_fix])
                fixed_g_list.append(f_area_rem[is_fix] / np.maximum(r_half[is_fix], 1.0e-30))
                fixed_t_list.append(
                    np.full(int(np.count_nonzero(is_fix)), t_fix, dtype=np.float64)
                )
            keep = ~is_fix
        elif fname in spec.adiabatic_faces:
            keep = ~at_outer
        else:
            keep = np.ones(rem.size, dtype=bool)

        if np.any(keep):
            n_keep = int(np.count_nonzero(keep))
            ext_cell_list.append(rem_cids[keep])
            ext_code_list.append(np.full(n_keep, f_code, dtype=np.int8))
            ext_area_list.append(f_area_rem[keep])
            ext_orient_list.append(np.full(n_keep, _FACE_ORIENT[f_code], dtype=np.int8))
            ext_rhalf_list.append(r_half[keep])
            ext_fc_list.append(fc[keep])

    area_scale = 1.0
    if (
        spec.surface_area_correction
        and mesh_surface_area_mm2 is not None
        and mesh_surface_area_mm2 > 0.0
        and total_raw_ext_area_m2 > 0.0
    ):
        mesh_area_m2 = mesh_surface_area_mm2 * 1.0e-6
        area_scale = float(np.clip(mesh_area_m2 / total_raw_ext_area_m2, 0.5, 1.2))

    edge_u = np.concatenate(u_parts) if u_parts else np.zeros(0, dtype=np.int32)
    edge_v = np.concatenate(v_parts) if v_parts else np.zeros(0, dtype=np.int32)
    edge_g = np.concatenate(g_parts) if g_parts else np.zeros(0, dtype=np.float64)

    ext_cell_ids = np.concatenate(ext_cell_list) if ext_cell_list else np.zeros(0, dtype=np.int32)
    ext_face_codes = np.concatenate(ext_code_list) if ext_code_list else np.zeros(0, dtype=np.int8)
    ext_area_m2 = (
        np.concatenate(ext_area_list) * area_scale
        if ext_area_list
        else np.zeros(0, dtype=np.float64)
    )
    ext_orient = np.concatenate(ext_orient_list) if ext_orient_list else np.zeros(0, dtype=np.int8)
    ext_r_half = (
        np.concatenate(ext_rhalf_list) if ext_rhalf_list else np.zeros(0, dtype=np.float64)
    )
    ext_face_centers = (
        np.vstack(ext_fc_list) if ext_fc_list else np.zeros((0, 3), dtype=np.float64)
    )
    ext_emissivity = np.full(ext_cell_ids.size, float(spec.emissivity), dtype=np.float64)
    h_ov = math.nan if spec.h_conv_w_per_m2k is None else float(spec.h_conv_w_per_m2k)
    ext_h_override = np.full(ext_cell_ids.size, h_ov, dtype=np.float64)

    fixed_cell_ids = (
        np.concatenate(fixed_cell_list) if fixed_cell_list else np.zeros(0, dtype=np.int32)
    )
    fixed_g_w_per_k = (
        np.concatenate(fixed_g_list) if fixed_g_list else np.zeros(0, dtype=np.float64)
    )
    fixed_temp_c = np.concatenate(fixed_t_list) if fixed_t_list else np.zeros(0, dtype=np.float64)

    patch_rhs_w = _compute_heat_patch_rhs(spec, centers_mm, sizes_mm, aabb_min, aabb_max)

    return VoxelSolidMesh(
        name=spec.name,
        spec=spec,
        n_cells=n_cells,
        centers_mm=centers_mm,
        sizes_mm=sizes_mm,
        levels=levels,
        k_w_per_mk=k_vals,
        rho_cp_j_per_m3k=rcp_vals,
        volumes_m3=volumes_m3,
        aabb_min_mm=aabb_min,
        aabb_max_mm=aabb_max,
        edge_u=edge_u,
        edge_v=edge_v,
        edge_g=edge_g,
        ext_cell_ids=ext_cell_ids,
        ext_face_codes=ext_face_codes,
        ext_area_m2=ext_area_m2,
        ext_orient=ext_orient,
        ext_r_half_m2k_per_w=ext_r_half,
        ext_emissivity=ext_emissivity,
        ext_h_override=ext_h_override,
        ext_face_centers_mm=ext_face_centers,
        fixed_cell_ids=fixed_cell_ids,
        fixed_g_w_per_k=fixed_g_w_per_k,
        fixed_temp_c=fixed_temp_c,
        patch_rhs_w=patch_rhs_w,
        surface_area_scale=area_scale,
    )


def _compute_heat_patch_rhs(
    spec: ThermalSolid3DSpec,
    centers_mm: np.ndarray,
    sizes_mm: np.ndarray,
    aabb_min: tuple[float, float, float],
    aabb_max: tuple[float, float, float],
) -> np.ndarray:
    """Distribute ``SolidHeatPatch`` power across overlapping voxels weighted by overlap area/volume."""
    rhs = np.zeros(centers_mm.shape[0], dtype=np.float64)
    if not spec.heat_patches:
        return rhs

    c_min = centers_mm - 0.5 * sizes_mm
    c_max = centers_mm + 0.5 * sizes_mm

    for patch in spec.heat_patches:
        if patch.power_w <= 0.0:
            continue
        bx0, by0, bz0, bx1, by1, bz1 = patch.box_mm
        ox = np.maximum(0.0, np.minimum(c_max[:, 0], bx1) - np.maximum(c_min[:, 0], bx0))
        oy = np.maximum(0.0, np.minimum(c_max[:, 1], by1) - np.maximum(c_min[:, 1], by0))
        oz = np.maximum(0.0, np.minimum(c_max[:, 2], bz1) - np.maximum(c_min[:, 2], bz0))

        if patch.face is not None:
            f_code = _FACE_NAMES.index(patch.face)
            axis = _FACE_AXIS[f_code]
            is_min = f_code in (0, 2, 4)
            target = aabb_min[axis] if is_min else aabb_max[axis]
            on_face = (
                np.abs((c_min[:, axis] if is_min else c_max[:, axis]) - target) <= 1.0e-5
            )
            if axis == 0:
                weights = np.where(on_face, oy * oz, 0.0)
            elif axis == 1:
                weights = np.where(on_face, ox * oz, 0.0)
            else:
                weights = np.where(on_face, ox * oy, 0.0)
        else:
            weights = ox * oy * oz

        w_sum = float(np.sum(weights))
        if w_sum <= 0.0:
            raise ValueError(
                f"SolidHeatPatch {patch.name!r} does not overlap any active voxels in solid {spec.name!r}."
            )
        rhs += patch.power_w * (weights / w_sum)
    return rhs


def voxelize_solid_spec(
    spec: ThermalSolid3DSpec,
    *,
    max_voxels: int = DEFAULT_MAX_SOLID_VOXELS,
) -> VoxelSolidMesh:
    """Discretize a ``ThermalSolid3DSpec`` into a ``VoxelSolidMesh``."""
    budget = int(spec.max_voxels if spec.max_voxels is not None else max_voxels)
    if budget < 1:
        raise ValueError("max_voxels must be positive.")

    bvh: TriangleBVH | None = None
    mesh_surface_area_mm2: float | None = None

    if spec.voxel_mask is not None:
        mask = np.asarray(spec.voxel_mask, dtype=bool)
        if mask.ndim != 3:
            raise ValueError("voxel_mask must be a 3D boolean array (nx, ny, nz).")
        if spec.x_edges_mm is None or spec.y_edges_mm is None or spec.z_edges_mm is None:
            raise ValueError("voxel_mask requires x_edges_mm, y_edges_mm, and z_edges_mm.")
        x_edges = np.asarray(spec.x_edges_mm, dtype=np.float64)
        y_edges = np.asarray(spec.y_edges_mm, dtype=np.float64)
        z_edges = np.asarray(spec.z_edges_mm, dtype=np.float64)
        if (
            x_edges.size != mask.shape[0] + 1
            or y_edges.size != mask.shape[1] + 1
            or z_edges.size != mask.shape[2] + 1
        ):
            raise ValueError("Edge arrays must have length shape[axis] + 1.")
        if int(np.count_nonzero(mask)) > budget:
            raise ValueError(
                f"Solid {spec.name!r} active voxels {int(np.count_nonzero(mask))} exceed budget {budget}."
            )
        k_grid = (
            np.asarray(spec.k_w_per_mk, dtype=np.float64)
            if isinstance(spec.k_w_per_mk, np.ndarray)
            else np.full(mask.shape, float(spec.k_w_per_mk), dtype=np.float64)
        )
        rcp_grid = (
            np.asarray(spec.rho_cp_j_per_m3k, dtype=np.float64)
            if isinstance(spec.rho_cp_j_per_m3k, np.ndarray)
            else np.full(mask.shape, float(spec.rho_cp_j_per_m3k), dtype=np.float64)
        )
        if spec.amr_levels == 0:
            return _build_tensor_grid_mesh(spec, mask, x_edges, y_edges, z_edges, k_grid, rcp_grid)
        aabb_min = (float(x_edges[0]), float(y_edges[0]), float(z_edges[0]))
        aabb_max = (float(x_edges[-1]), float(y_edges[-1]), float(z_edges[-1]))
        return _build_amr_grid_mesh(
            spec, mask, aabb_min, aabb_max, k_grid, rcp_grid, max_voxels=budget
        )

    if spec.solid_3d is not None or (
        spec.mesh_vertices_mm is not None and spec.mesh_faces is not None
    ):
        if spec.solid_3d is not None:
            verts = np.asarray(spec.solid_3d.vertices, dtype=np.float64)
            faces = np.asarray(spec.solid_3d.faces, dtype=np.int64)
            aabb_min = spec.solid_3d.aabb_min
            aabb_max = spec.solid_3d.aabb_max
        else:
            verts = np.asarray(spec.mesh_vertices_mm, dtype=np.float64)
            faces = np.asarray(spec.mesh_faces, dtype=np.int64)
            vmin = verts.min(axis=0)
            vmax = verts.max(axis=0)
            aabb_min = (float(vmin[0]), float(vmin[1]), float(vmin[2]))
            aabb_max = (float(vmax[0]), float(vmax[1]), float(vmax[2]))
        bvh = TriangleBVH(verts, faces)
        if not bvh.empty:
            tri_areas = 0.5 * np.linalg.norm(np.cross(bvh.e1, bvh.e2), axis=1)
            mesh_surface_area_mm2 = float(np.sum(tri_areas))
        extents = (
            aabb_max[0] - aabb_min[0],
            aabb_max[1] - aabb_min[1],
            aabb_max[2] - aabb_min[2],
        )
        nx, ny, nz = _resolve_voxel_step(extents, spec.voxel_size_mm, budget, spec.amr_levels)
        x_edges = np.linspace(aabb_min[0], aabb_max[0], nx + 1, dtype=np.float64)
        y_edges = np.linspace(aabb_min[1], aabb_max[1], ny + 1, dtype=np.float64)
        z_edges = np.linspace(aabb_min[2], aabb_max[2], nz + 1, dtype=np.float64)
        xc = 0.5 * (x_edges[:-1] + x_edges[1:])
        yc = 0.5 * (y_edges[:-1] + y_edges[1:])
        zc = 0.5 * (z_edges[:-1] + z_edges[1:])
        gx, gy, gz = np.meshgrid(xc, yc, zc, indexing="ij")
        pts = np.column_stack((gx.ravel(), gy.ravel(), gz.ravel()))
        mask = point_inside_bvh(pts, bvh).reshape((nx, ny, nz))
        k_grid = np.full(mask.shape, float(spec.k_w_per_mk), dtype=np.float64)
        rcp_grid = np.full(mask.shape, float(spec.rho_cp_j_per_m3k), dtype=np.float64)
        if spec.amr_levels == 0:
            return _build_tensor_grid_mesh(
                spec,
                mask,
                x_edges,
                y_edges,
                z_edges,
                k_grid,
                rcp_grid,
                mesh_surface_area_mm2=mesh_surface_area_mm2,
            )
        return _build_amr_grid_mesh(
            spec,
            mask,
            aabb_min,
            aabb_max,
            k_grid,
            rcp_grid,
            bvh=bvh,
            mesh_surface_area_mm2=mesh_surface_area_mm2,
            max_voxels=budget,
        )

    if spec.box_mm is not None:
        x0, y0, z0, x1, y1, z1 = (float(v) for v in spec.box_mm)
        if x1 <= x0 or y1 <= y0 or z1 <= z0:
            raise ValueError(f"Solid {spec.name!r} box_mm must have positive extents.")
        aabb_min = (x0, y0, z0)
        aabb_max = (x1, y1, z1)
        nx, ny, nz = _resolve_voxel_step(
            (x1 - x0, y1 - y0, z1 - z0), spec.voxel_size_mm, budget, spec.amr_levels
        )
        x_edges = np.linspace(x0, x1, nx + 1, dtype=np.float64)
        y_edges = np.linspace(y0, y1, ny + 1, dtype=np.float64)
        z_edges = np.linspace(z0, z1, nz + 1, dtype=np.float64)
        mask = np.ones((nx, ny, nz), dtype=bool)
        k_grid = (
            np.asarray(spec.k_w_per_mk, dtype=np.float64)
            if isinstance(spec.k_w_per_mk, np.ndarray)
            else np.full(mask.shape, float(spec.k_w_per_mk), dtype=np.float64)
        )
        rcp_grid = (
            np.asarray(spec.rho_cp_j_per_m3k, dtype=np.float64)
            if isinstance(spec.rho_cp_j_per_m3k, np.ndarray)
            else np.full(mask.shape, float(spec.rho_cp_j_per_m3k), dtype=np.float64)
        )
        if spec.amr_levels == 0:
            return _build_tensor_grid_mesh(spec, mask, x_edges, y_edges, z_edges, k_grid, rcp_grid)
        return _build_amr_grid_mesh(
            spec, mask, aabb_min, aabb_max, k_grid, rcp_grid, max_voxels=budget
        )

    raise ValueError(
        f"ThermalSolid3DSpec {spec.name!r} must specify box_mm, solid_3d, mesh_vertices_mm/mesh_faces, or voxel_mask."
    )


def build_parametric_heatsink_solid(
    *,
    name: str,
    center_xy_mm: tuple[float, float],
    footprint_mm: tuple[float, float],
    base_z_mm: float,
    fin_density_per_cm: float,
    conductivity_w_per_mk: float,
    fin_height_mm: float,
    base_thickness_mm: float = 2.0,
    fin_thickness_mm: float | None = None,
    rho_cp_j_per_m3k: float = RHO_CP_ALUMINUM_J_PER_M3K,
    emissivity: float = 0.85,
    h_conv_w_per_m2k: float | None = None,
    attach_layer: str | None = None,
    attach_junctions: tuple[str, ...] = (),
    interface: ThermalInterfaceSpec | None = None,
    direction_z: float = 1.0,
    n_z_base: int = 2,
    n_z_fin: int = 12,
    n_y: int = 6,
    n_x_per_fin: int = 1,
    adiabatic_faces: frozenset[str] = frozenset(),
    fixed_temp_faces: Mapping[str, float] | None = None,
) -> ThermalSolid3DSpec:
    """Generate a parametric 3D base-and-fin heatsink voxel solid from DevicePowerIntent fields.

    Constructs an exact-aligned tensor-product Cartesian grid so each rectangular fin
    has exact thickness, pitch, and height with zero staircasing error.
    """
    lx, ly = float(footprint_mm[0]), float(footprint_mm[1])
    if lx <= 0.0 or ly <= 0.0:
        raise ValueError("Heatsink footprint_mm dimensions must be positive.")
    if fin_height_mm < 0.0 or not math.isfinite(fin_height_mm):
        raise ValueError("fin_height_mm must be non-negative and finite.")
    if conductivity_w_per_mk <= 0.0 or not math.isfinite(conductivity_w_per_mk):
        raise ValueError("conductivity_w_per_mk must be positive and finite.")
    if base_thickness_mm < 0.0 or not math.isfinite(base_thickness_mm):
        raise ValueError("base_thickness_mm must be non-negative and finite.")

    cx, cy = float(center_xy_mm[0]), float(center_xy_mm[1])
    x0, x1 = cx - 0.5 * lx, cx + 0.5 * lx
    y0, y1 = cy - 0.5 * ly, cy + 0.5 * ly

    # Number of parallel fins spaced along X, extruded along Y.
    n_fins = max(1, int(round(max(float(fin_density_per_cm), 0.0) * (lx / 10.0))))
    if fin_height_mm <= 0.0:
        n_fins = 0

    if n_fins == 0:
        # Flat plate spreader (no fins)
        nx_base = max(4, n_y)
        x_edges = np.linspace(x0, x1, nx_base + 1, dtype=np.float64)
        y_edges = np.linspace(y0, y1, max(2, n_y) + 1, dtype=np.float64)
        t_b = max(base_thickness_mm, 0.5)
        z_edges = (
            np.linspace(base_z_mm, base_z_mm + t_b, max(2, n_z_base) + 1, dtype=np.float64)
            if direction_z >= 0.0
            else np.linspace(base_z_mm - t_b, base_z_mm, max(2, n_z_base) + 1, dtype=np.float64)
        )
        mask = np.ones((len(x_edges) - 1, len(y_edges) - 1, len(z_edges) - 1), dtype=bool)
    else:
        pitch = lx / float(n_fins)
        if fin_thickness_mm is not None and fin_thickness_mm > 0.0:
            t_fin = min(float(fin_thickness_mm), 0.85 * pitch if n_fins > 1 else lx)
        else:
            t_fin = min(max(0.35 * pitch, 0.4), 0.75 * pitch)
            if n_fins == 1:
                t_fin = min(t_fin, lx)

        # Build exact X intervals: [fin, gap, fin, gap, ..., fin]
        x_pts: list[float] = [x0]
        is_fin_col: list[bool] = []
        if n_fins == 1:
            rem = lx - t_fin
            if rem > 1.0e-6:
                x_pts.append(x0 + 0.5 * rem)
                is_fin_col.append(False)
            for s in range(1, max(1, n_x_per_fin) + 1):
                x_pts.append(x0 + 0.5 * rem + t_fin * (s / max(1, n_x_per_fin)))
                is_fin_col.append(True)
            if rem > 1.0e-6:
                x_pts.append(x1)
                is_fin_col.append(False)
        else:
            gap = (lx - n_fins * t_fin) / float(n_fins - 1)
            cur = x0
            for fi in range(n_fins):
                for s in range(1, max(1, n_x_per_fin) + 1):
                    x_pts.append(cur + t_fin * (s / max(1, n_x_per_fin)))
                    is_fin_col.append(True)
                cur += t_fin
                if fi < n_fins - 1:
                    if gap > 1.0e-6:
                        x_pts.append(cur + gap)
                        is_fin_col.append(False)
                    cur += gap
            x_pts[-1] = x1

        x_edges = np.asarray(x_pts, dtype=np.float64)
        y_edges = np.linspace(y0, y1, max(1, n_y) + 1, dtype=np.float64)

        has_base = base_thickness_mm > 1.0e-6
        if direction_z >= 0.0:
            z_parts: list[np.ndarray] = []
            if has_base:
                z_base = np.linspace(
                    base_z_mm, base_z_mm + base_thickness_mm, max(1, n_z_base) + 1, dtype=np.float64
                )
                z_parts.append(z_base[:-1])
                z_fin_start = base_z_mm + base_thickness_mm
            else:
                z_fin_start = base_z_mm
            z_fin = np.linspace(
                z_fin_start, z_fin_start + fin_height_mm, max(2, n_z_fin) + 1, dtype=np.float64
            )
            z_parts.append(z_fin)
            z_edges = np.concatenate(z_parts)
            n_zb = max(1, n_z_base) if has_base else 0
            mask = np.zeros((len(x_edges) - 1, len(y_edges) - 1, len(z_edges) - 1), dtype=bool)
            if has_base:
                mask[:, :, :n_zb] = True
            fin_col_arr = np.asarray(is_fin_col, dtype=bool)
            mask[fin_col_arr, :, n_zb:] = True
        else:
            z_parts = []
            z_fin_bot = base_z_mm - (base_thickness_mm if has_base else 0.0) - fin_height_mm
            z_fin = np.linspace(
                z_fin_bot, z_fin_bot + fin_height_mm, max(2, n_z_fin) + 1, dtype=np.float64
            )
            z_parts.append(z_fin[:-1])
            if has_base:
                z_base = np.linspace(
                    base_z_mm - base_thickness_mm, base_z_mm, max(1, n_z_base) + 1, dtype=np.float64
                )
                z_parts.append(z_base)
            else:
                z_parts.append(np.array([base_z_mm], dtype=np.float64))
            z_edges = np.concatenate(z_parts)
            n_zf = max(2, n_z_fin)
            mask = np.zeros((len(x_edges) - 1, len(y_edges) - 1, len(z_edges) - 1), dtype=bool)
            fin_col_arr = np.asarray(is_fin_col, dtype=bool)
            mask[fin_col_arr, :, :n_zf] = True
            if has_base:
                mask[:, :, n_zf:] = True

    return ThermalSolid3DSpec(
        name=name,
        voxel_mask=mask,
        x_edges_mm=x_edges,
        y_edges_mm=y_edges,
        z_edges_mm=z_edges,
        k_w_per_mk=float(conductivity_w_per_mk),
        rho_cp_j_per_m3k=float(rho_cp_j_per_m3k),
        emissivity=float(emissivity),
        h_conv_w_per_m2k=h_conv_w_per_m2k,
        adiabatic_faces=adiabatic_faces,
        fixed_temp_faces=dict(fixed_temp_faces) if fixed_temp_faces else {},
        attach_layer=attach_layer,
        attach_junctions=attach_junctions,
        interface=interface or ThermalInterfaceSpec(),
    )


def build_solid_pcb_couplings(
    mesh: VoxelSolidMesh,
    solid_node_offset: int,
    *,
    layer_names: tuple[str, ...],
    layer_z_mm: tuple[float, ...],
    x_coords_mm: np.ndarray,
    y_coords_mm: np.ndarray,
    dx_mm: float,
    dy_mm: float,
    node_id_grid: np.ndarray,
    board_area_fraction: np.ndarray | None,
    foil: Mapping[int, Any],
    fragment_start: Mapping[int, int],
    board_surface_3d: BoardSurface3D | None = None,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, int | None, np.ndarray]:
    """Couple a 3D solid's contact faces to 2.5D PCB cells (and cut-cell foil islands).

    Returns ``(u, v, g, covered_area_m2_2d, target_layer_idx, contact_ext_mask)`` where
    ``contact_ext_mask`` marks exterior faces of ``mesh`` that are in PCB contact
    (and should therefore be excluded from ambient convection/radiation).
    """
    n_ext = mesh.ext_cell_ids.size
    contact_ext_mask = np.zeros(n_ext, dtype=bool)
    ny, nx = len(y_coords_mm), len(x_coords_mm)
    covered_area_m2 = np.zeros((ny, nx), dtype=np.float64)

    spec = mesh.spec
    # If explicitly attached to junction nodes only (and no attach_layer), skip direct PCB coupling.
    if spec.attach_junctions and spec.attach_layer is None:
        return (
            np.zeros(0, dtype=np.int32),
            np.zeros(0, dtype=np.int32),
            np.zeros(0, dtype=np.float64),
            covered_area_m2,
            None,
            contact_ext_mask,
        )

    # Determine target PCB layer and z coordinate.
    target_layer_idx: int | None = None
    target_z_mm: float | None = None
    contact_face_code: int | None = None  # 4 = z_min (solid above top), 5 = z_max (solid below bot)

    top_z = (
        float(board_surface_3d.top_z_mm)
        if board_surface_3d is not None
        else float(layer_z_mm[0])
    )
    bot_z = (
        float(board_surface_3d.bottom_z_mm)
        if board_surface_3d is not None
        else float(layer_z_mm[-1])
    )
    tol = max(float(spec.contact_z_tolerance_mm), 1.0e-6)

    if spec.attach_layer is not None:
        if spec.attach_layer not in layer_names:
            raise ValueError(
                f"Solid {mesh.name!r} attach_layer {spec.attach_layer!r} not in {layer_names}."
            )
        target_layer_idx = layer_names.index(spec.attach_layer)
        target_z_mm = float(layer_z_mm[target_layer_idx])
        if target_layer_idx == 0:
            contact_face_code = 4 if mesh.aabb_min_mm[2] >= target_z_mm - tol else 5
        elif target_layer_idx == len(layer_names) - 1:
            contact_face_code = 5 if mesh.aabb_max_mm[2] <= target_z_mm + tol else 4
        else:
            contact_face_code = 4
    elif board_surface_3d is not None:
        if abs(mesh.aabb_min_mm[2] - top_z) <= tol:
            target_layer_idx = 0
            target_z_mm = top_z
            contact_face_code = 4
        elif abs(mesh.aabb_max_mm[2] - bot_z) <= tol:
            target_layer_idx = len(layer_names) - 1
            target_z_mm = bot_z
            contact_face_code = 5

    if target_layer_idx is None or target_z_mm is None or contact_face_code is None:
        return (
            np.zeros(0, dtype=np.int32),
            np.zeros(0, dtype=np.int32),
            np.zeros(0, dtype=np.float64),
            covered_area_m2,
            None,
            contact_ext_mask,
        )

    # Select exterior faces facing the board within contact_z_tolerance_mm.
    fc_z = mesh.ext_face_centers_mm[:, 2]
    is_contact = (mesh.ext_face_codes == contact_face_code) & (np.abs(fc_z - target_z_mm) <= tol)
    if not np.any(is_contact) and spec.attach_layer is not None:
        # Fallback: take the solid's extreme Z face on the requested attach_layer side.
        z_extreme = mesh.aabb_min_mm[2] if contact_face_code == 4 else mesh.aabb_max_mm[2]
        is_contact = (mesh.ext_face_codes == contact_face_code) & (np.abs(fc_z - z_extreme) <= 1.0e-5)

    contact_indices = np.flatnonzero(is_contact)
    if not contact_indices.size:
        return (
            np.zeros(0, dtype=np.int32),
            np.zeros(0, dtype=np.int32),
            np.zeros(0, dtype=np.float64),
            covered_area_m2,
            target_layer_idx,
            contact_ext_mask,
        )

    x_edges = x_coords_mm[0] + (np.arange(nx + 1, dtype=np.float64) - 0.5) * dx_mm
    y_edges = y_coords_mm[0] + (np.arange(ny + 1, dtype=np.float64) - 0.5) * dy_mm

    u_list: list[int] = []
    v_list: list[int] = []
    g_list: list[float] = []

    foil_graph = foil.get(target_layer_idx)
    foil_start = fragment_start.get(target_layer_idx, 0)
    sec_by_cell: dict[int, list[tuple[int, float]]] = {}
    if foil_graph is not None and len(foil_graph.secondary_cells):
        import shapely

        cell_area_mm2 = dx_mm * dy_mm
        sec_areas = np.clip(shapely.area(foil_graph.secondary_parts) / cell_area_mm2, 0.0, 0.95)
        for idx_s, sc in enumerate(foil_graph.secondary_cells):
            sec_by_cell.setdefault(int(sc), []).append((foil_start + idx_s, float(sec_areas[idx_s])))

    for ext_i in contact_indices:
        cid = int(mesh.ext_cell_ids[ext_i])
        cx, cy = float(mesh.centers_mm[cid, 0]), float(mesh.centers_mm[cid, 1])
        sx, sy = float(mesh.sizes_mm[cid, 0]), float(mesh.sizes_mm[cid, 1])
        vx0, vx1 = cx - 0.5 * sx, cx + 0.5 * sx
        vy0, vy1 = cy - 0.5 * sy, cy + 0.5 * sy

        c0 = max(0, int(np.searchsorted(x_edges, vx0, side="right")) - 1)
        c1 = min(nx, int(np.searchsorted(x_edges, vx1, side="left")))
        r0 = max(0, int(np.searchsorted(y_edges, vy0, side="right")) - 1)
        r1 = min(ny, int(np.searchsorted(y_edges, vy1, side="left")))
        if c0 >= c1 or r0 >= r1:
            continue

        r_half = float(mesh.ext_r_half_m2k_per_w[ext_i])
        g_node = solid_node_offset + cid
        hit_any = False
        for r in range(r0, r1):
            oy = min(vy1, float(y_edges[r + 1])) - max(vy0, float(y_edges[r]))
            if oy <= 0.0:
                continue
            for c in range(c0, c1):
                ox = min(vx1, float(x_edges[c + 1])) - max(vx0, float(x_edges[c]))
                if ox <= 0.0:
                    continue
                b_frac = 1.0 if board_area_fraction is None else float(board_area_fraction[r, c])
                if b_frac <= 0.0:
                    continue
                a_ov_m2 = mm_to_m(ox) * mm_to_m(oy) * b_frac
                if a_ov_m2 <= 0.0:
                    continue
                hit_any = True
                covered_area_m2[r, c] += a_ov_m2
                g_tot = float(
                    interface_conductance_w_per_k(
                        a_ov_m2, spec.interface, half_cell_resistance_m2k_per_w=r_half
                    )
                )
                if g_tot <= 0.0:
                    continue
                cell_flat = r * nx + c
                sec_entries = sec_by_cell.get(cell_flat)
                if sec_entries:
                    sec_frac_sum = min(0.95, sum(f for _, f in sec_entries))
                    prim_frac = max(0.05, 1.0 - sec_frac_sum)
                    u_list.append(g_node)
                    v_list.append(int(node_id_grid[target_layer_idx, r, c]))
                    g_list.append(g_tot * prim_frac)
                    scale_s = (1.0 - prim_frac) / max(sum(f for _, f in sec_entries), 1.0e-30)
                    for s_node, s_frac in sec_entries:
                        u_list.append(g_node)
                        v_list.append(s_node)
                        g_list.append(g_tot * s_frac * scale_s)
                else:
                    u_list.append(g_node)
                    v_list.append(int(node_id_grid[target_layer_idx, r, c]))
                    g_list.append(g_tot)
        if hit_any:
            contact_ext_mask[ext_i] = True

    return (
        np.asarray(u_list, dtype=np.int32),
        np.asarray(v_list, dtype=np.int32),
        np.asarray(g_list, dtype=np.float64),
        covered_area_m2,
        target_layer_idx,
        contact_ext_mask,
    )


def build_solid_junction_couplings(
    mesh: VoxelSolidMesh,
    solid_node_offset: int,
    *,
    junction_specs: Sequence[Any],
    junction_footprints_mm: Mapping[str, tuple[float, float, float, float]],
) -> tuple[
    np.ndarray,
    np.ndarray,
    np.ndarray,
    dict[int, tuple[np.ndarray, np.ndarray]],
    np.ndarray,
]:
    """Couple 2R package junction nodes to an attached 3D heatsink/spreader solid.

    Returns ``(u, v, g, junction_solid_branches, contact_ext_mask)`` where
    ``junction_solid_branches[junc_node_idx] = (solid_nodes, conductances)``
    allows ``DeviceThermalResult.heat_to_top_w`` to report exact heat flow into the solid.
    """
    n_ext = mesh.ext_cell_ids.size
    contact_ext_mask = np.zeros(n_ext, dtype=bool)
    junc_branches: dict[int, tuple[np.ndarray, np.ndarray]] = {}

    attach_set = set(mesh.spec.attach_junctions)
    if not attach_set:
        return (
            np.zeros(0, dtype=np.int32),
            np.zeros(0, dtype=np.int32),
            np.zeros(0, dtype=np.float64),
            junc_branches,
            contact_ext_mask,
        )

    u_list: list[int] = []
    v_list: list[int] = []
    g_list: list[float] = []

    # Contact face on the solid is the bottom face (z_min, code 4) by default.
    z_bot = mesh.aabb_min_mm[2]
    bot_ext = np.flatnonzero(
        (mesh.ext_face_codes == 4) & (np.abs(mesh.ext_face_centers_mm[:, 2] - z_bot) <= 1.0e-5)
    )
    if not bot_ext.size:
        z_top = mesh.aabb_max_mm[2]
        bot_ext = np.flatnonzero(
            (mesh.ext_face_codes == 5) & (np.abs(mesh.ext_face_centers_mm[:, 2] - z_top) <= 1.0e-5)
        )

    for junc in junction_specs:
        if junc.refdes not in attach_set:
            continue
        fp = junction_footprints_mm.get(junc.refdes)
        if fp is None or not bot_ext.size:
            continue
        cx, cy, fw, fh = fp
        px0, px1 = cx - 0.5 * fw, cx + 0.5 * fw
        py0, py1 = cy - 0.5 * fh, cy + 0.5 * fh

        ov_ext: list[int] = []
        ov_areas_m2: list[float] = []
        for ext_i in bot_ext:
            cid = int(mesh.ext_cell_ids[ext_i])
            vx, vy = float(mesh.centers_mm[cid, 0]), float(mesh.centers_mm[cid, 1])
            sx, sy = float(mesh.sizes_mm[cid, 0]), float(mesh.sizes_mm[cid, 1])
            ox = min(vx + 0.5 * sx, px1) - max(vx - 0.5 * sx, px0)
            oy = min(vy + 0.5 * sy, py1) - max(vy - 0.5 * sy, py0)
            if ox > 0.0 and oy > 0.0:
                ov_ext.append(int(ext_i))
                ov_areas_m2.append(mm_to_m(ox) * mm_to_m(oy))

        if not ov_ext:
            # Fallback to nearest bottom voxel so coupling never silently drops.
            cids_bot = mesh.ext_cell_ids[bot_ext]
            d2 = (mesh.centers_mm[cids_bot, 0] - cx) ** 2 + (mesh.centers_mm[cids_bot, 1] - cy) ** 2
            best = int(bot_ext[int(np.argmin(d2))])
            ov_ext = [best]
            ov_areas_m2 = [float(mesh.ext_area_m2[best])]

        a_arr = np.asarray(ov_areas_m2, dtype=np.float64)
        a_total = float(np.sum(a_arr))
        theta_jc = float(junc.theta_jc_c_per_w) if junc.theta_jc_c_per_w is not None else 0.0
        r_tim_area = mesh.spec.interface.area_resistance_m2k_per_w

        s_nodes: list[int] = []
        s_conds: list[float] = []
        for ext_i, a_ov in zip(ov_ext, ov_areas_m2, strict=True):
            cid = int(mesh.ext_cell_ids[ext_i])
            r_half = float(mesh.ext_r_half_m2k_per_w[ext_i])
            # Area-weighted series resistance: theta_jc * (A_tot / A_ov) + (R''_tim + R''_half) / A_ov
            r_branch = (theta_jc * a_total + r_tim_area + r_half) / max(a_ov, 1.0e-30)
            g_branch = 1.0 / max(r_branch, 1.0e-30)
            g_node = solid_node_offset + cid
            u_list.append(int(junc.node_idx))
            v_list.append(g_node)
            g_list.append(g_branch)
            s_nodes.append(g_node)
            s_conds.append(g_branch)
            contact_ext_mask[ext_i] = True

        junc_branches[int(junc.node_idx)] = (
            np.asarray(s_nodes, dtype=np.int32),
            np.asarray(s_conds, dtype=np.float64),
        )

    return (
        np.asarray(u_list, dtype=np.int32),
        np.asarray(v_list, dtype=np.int32),
        np.asarray(g_list, dtype=np.float64),
        junc_branches,
        contact_ext_mask,
    )


def _find_overlapping_rect_pairs(
    x1_0: np.ndarray,
    x1_1: np.ndarray,
    y1_0: np.ndarray,
    y1_1: np.ndarray,
    x2_0: np.ndarray,
    x2_1: np.ndarray,
    y2_0: np.ndarray,
    y2_1: np.ndarray,
    *,
    tol: float = 1.0e-9,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Find all overlapping 2D axis-aligned rectangle pairs via 2D X-slab sweep-line indexing.

    Partitions both rectangle sets along sorted X into ``O(sqrt(F))`` X-slabs, sorts each
    Set-2 slab by ``y_min`` with a prefix-max ``y_max`` envelope, and resolves both X-slab
    and Y-interval overlaps with vectorized ``np.searchsorted`` in ``O((F1 + F2) log F + K)``
    time. Returns ``(idx1, idx2, ox, oy)`` for all pairs with ``ox > tol`` and ``oy > tol``.
    """
    n1 = int(x1_0.size)
    n2 = int(x2_0.size)
    if n1 == 0 or n2 == 0:
        empty_i = np.zeros(0, dtype=np.int64)
        empty_f = np.zeros(0, dtype=np.float64)
        return empty_i, empty_i, empty_f, empty_f

    # Sort both sets by x_min (breaking ties by y_min for cache locality).
    ord1 = np.lexsort((y1_0, x1_0))
    ord2 = np.lexsort((y2_0, x2_0))

    b1 = max(1, math.isqrt(n1))
    b2 = max(1, math.isqrt(n2))

    # Build Set-2 X-slabs, each internally sorted by y2_0 with prefix-max y2_1.
    s2_starts = range(0, n2, b2)
    n_s2 = len(s2_starts)
    slab2_x0 = np.empty(n_s2, dtype=np.float64)
    slab2_x1 = np.empty(n_s2, dtype=np.float64)
    slab2_orig: list[np.ndarray] = []
    slab2_y0: list[np.ndarray] = []
    slab2_ypmax: list[np.ndarray] = []

    for s_idx, start in enumerate(s2_starts):
        end = min(start + b2, n2)
        seg = ord2[start:end]
        slab2_x0[s_idx] = float(x2_0[seg[0]])
        slab2_x1[s_idx] = float(np.max(x2_1[seg]))
        y_ord = np.argsort(y2_0[seg], kind="quicksort")
        seg_y = seg[y_ord]
        slab2_orig.append(seg_y)
        slab2_y0.append(y2_0[seg_y])
        slab2_ypmax.append(np.maximum.accumulate(y2_1[seg_y]))

    slab2_pmax_x1 = np.maximum.accumulate(slab2_x1)

    i1_parts: list[np.ndarray] = []
    i2_parts: list[np.ndarray] = []

    # Sweep Set-1 X-slabs against overlapping Set-2 X-slabs.
    for start1 in range(0, n1, b1):
        end1 = min(start1 + b1, n1)
        seg1 = ord1[start1:end1]
        gx0 = float(x1_0[seg1[0]])
        gx1 = float(np.max(x1_1[seg1]))

        # Loose 0.0 boundary avoids any floating-point ULP miss; exact > tol is checked below.
        s_lo = int(np.searchsorted(slab2_pmax_x1, gx0, side="right"))
        s_hi = int(np.searchsorted(slab2_x0, gx1, side="left"))
        if s_lo >= s_hi:
            continue

        y1_0_seg = y1_0[seg1]
        y1_1_seg = y1_1[seg1]

        for s_idx in range(s_lo, s_hi):
            if slab2_x1[s_idx] <= gx0:
                continue
            j_lo = np.searchsorted(slab2_ypmax[s_idx], y1_0_seg, side="right")
            j_hi = np.searchsorted(slab2_y0[s_idx], y1_1_seg, side="left")
            counts = j_hi - j_lo
            active = counts > 0
            if not np.any(active):
                continue

            c_act = counts[active]
            total = int(np.sum(c_act))
            if total == 0:
                continue

            cum = np.cumsum(c_act)
            offsets = np.repeat(j_lo[active] - (cum - c_act), c_act) + np.arange(
                total, dtype=np.int64
            )
            i1_parts.append(np.repeat(seg1[active], c_act))
            i2_parts.append(slab2_orig[s_idx][offsets])

    if not i1_parts:
        empty_i = np.zeros(0, dtype=np.int64)
        empty_f = np.zeros(0, dtype=np.float64)
        return empty_i, empty_i, empty_f, empty_f

    cand1 = np.concatenate(i1_parts)
    cand2 = np.concatenate(i2_parts)
    ox = np.minimum(x1_1[cand1], x2_1[cand2]) - np.maximum(x1_0[cand1], x2_0[cand2])
    oy = np.minimum(y1_1[cand1], y2_1[cand2]) - np.maximum(y1_0[cand1], y2_0[cand2])
    hits = (ox > tol) & (oy > tol)
    if not np.any(hits):
        empty_i = np.zeros(0, dtype=np.int64)
        empty_f = np.zeros(0, dtype=np.float64)
        return empty_i, empty_i, empty_f, empty_f

    return cand1[hits], cand2[hits], ox[hits], oy[hits]


def build_air_gap_couplings(
    air_gaps: Sequence[AirGapSpec],
    meshes_by_name: Mapping[str, tuple[VoxelSolidMesh, int]],
    *,
    ambient_temp_c: float,
) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    """Couple opposing parallel exposed voxel faces across stagnant air gaps.

    Uses ``G_gap = (k_air / d_gap + h_rad_gap) * A_overlap``, where
    ``h_rad_gap = 4 * sigma * T_amb_K^3 / (1/eps_a + 1/eps_b - 1)`` keeps the
    global matrix strictly symmetric positive-definite and energy-conserving.
    """
    if not air_gaps:
        return (
            np.zeros(0, dtype=np.int32),
            np.zeros(0, dtype=np.int32),
            np.zeros(0, dtype=np.float64),
        )

    ta_k = float(ambient_temp_c) + CELSIUS_TO_KELVIN
    u_parts: list[np.ndarray] = []
    v_parts: list[np.ndarray] = []
    g_parts: list[np.ndarray] = []

    for gap in air_gaps:
        if gap.solid_a not in meshes_by_name or gap.solid_b not in meshes_by_name:
            continue
        mesh_a, off_a = meshes_by_name[gap.solid_a]
        mesh_b, off_b = meshes_by_name[gap.solid_b]

        h_rad = 0.0
        if gap.include_radiation and gap.emissivity_a > 0.0 and gap.emissivity_b > 0.0:
            denom = (1.0 / gap.emissivity_a) + (1.0 / gap.emissivity_b) - 1.0
            if denom > 0.0:
                h_rad = (4.0 * STEFAN_BOLTZMANN * (ta_k ** 3)) / denom

        # Check opposing Z-parallel faces (+Z of A facing -Z of B, or +Z of B facing -Z of A).
        for (m1, o1, m2, o2) in ((mesh_a, off_a, mesh_b, off_b), (mesh_b, off_b, mesh_a, off_a)):
            f1_idx = np.flatnonzero(m1.ext_face_codes == 5)  # +Z
            f2_idx = np.flatnonzero(m2.ext_face_codes == 4)  # -Z
            if not f1_idx.size or not f2_idx.size:
                continue
            z1_max = float(np.max(m1.ext_face_centers_mm[f1_idx, 2]))
            z2_min = float(np.min(m2.ext_face_centers_mm[f2_idx, 2]))
            d_gap_mm = z2_min - z1_max
            if not (1.0e-5 < d_gap_mm <= gap.max_gap_mm):
                continue

            # Filter to faces on those opposing planes.
            sel1 = f1_idx[np.abs(m1.ext_face_centers_mm[f1_idx, 2] - z1_max) <= 1.0e-4]
            sel2 = f2_idx[np.abs(m2.ext_face_centers_mm[f2_idx, 2] - z2_min) <= 1.0e-4]
            if not sel1.size or not sel2.size:
                continue
            d_gap_m = mm_to_m(d_gap_mm)
            h_gap = gap.k_air_w_per_mk / d_gap_m + h_rad

            c1_ids = m1.ext_cell_ids[sel1]
            c2_ids = m2.ext_cell_ids[sel2]
            x1_0 = m1.centers_mm[c1_ids, 0] - 0.5 * m1.sizes_mm[c1_ids, 0]
            x1_1 = m1.centers_mm[c1_ids, 0] + 0.5 * m1.sizes_mm[c1_ids, 0]
            y1_0 = m1.centers_mm[c1_ids, 1] - 0.5 * m1.sizes_mm[c1_ids, 1]
            y1_1 = m1.centers_mm[c1_ids, 1] + 0.5 * m1.sizes_mm[c1_ids, 1]

            x2_0 = m2.centers_mm[c2_ids, 0] - 0.5 * m2.sizes_mm[c2_ids, 0]
            x2_1 = m2.centers_mm[c2_ids, 0] + 0.5 * m2.sizes_mm[c2_ids, 0]
            y2_0 = m2.centers_mm[c2_ids, 1] - 0.5 * m2.sizes_mm[c2_ids, 1]
            y2_1 = m2.centers_mm[c2_ids, 1] + 0.5 * m2.sizes_mm[c2_ids, 1]

            idx1, idx2, ox, oy = _find_overlapping_rect_pairs(
                x1_0, x1_1, y1_0, y1_1, x2_0, x2_1, y2_0, y2_1, tol=1.0e-9
            )
            if not idx1.size:
                continue

            a_ov = (ox * MM_TO_METERS) * (oy * MM_TO_METERS)
            r_h1 = m1.ext_r_half_m2k_per_w[sel1[idx1]]
            r_h2 = m2.ext_r_half_m2k_per_w[sel2[idx2]]
            r_tot = (1.0 / h_gap) + r_h1 + r_h2

            u_parts.append((o1 + c1_ids[idx1]).astype(np.int32, copy=False))
            v_parts.append((o2 + c2_ids[idx2]).astype(np.int32, copy=False))
            g_parts.append(a_ov / r_tot)

    return (
        np.concatenate(u_parts) if u_parts else np.zeros(0, dtype=np.int32),
        np.concatenate(v_parts) if v_parts else np.zeros(0, dtype=np.int32),
        np.concatenate(g_parts) if g_parts else np.zeros(0, dtype=np.float64),
    )


@dataclass(frozen=True, slots=True)
class TimInterfaceSpec:
    """Compatibility TIM specification in millimeters between a 3D solid contact patch and the PCB."""

    thickness_mm: float = 0.0
    k_w_per_mk: float = 3.0
    contact_resistance_k_per_w: float = 0.0
    contact_resistance_m2k_per_w: float = 0.0

    def to_thermal_interface(self) -> ThermalInterfaceSpec:
        """Adapt millimeter-based TIM fields to the canonical SI-meter :class:`ThermalInterfaceSpec`."""
        return ThermalInterfaceSpec(
            t_tim_m=mm_to_m(self.thickness_mm),
            k_tim_w_per_mk=self.k_w_per_mk,
            r_c1_m2k_per_w=self.contact_resistance_m2k_per_w,
            r_c2_m2k_per_w=0.0,
            contact_resistance_k_per_w=self.contact_resistance_k_per_w,
        )


def coerce_thermal_interface(
    tim: ThermalInterfaceSpec | TimInterfaceSpec,
) -> ThermalInterfaceSpec:
    """Normalize either :class:`ThermalInterfaceSpec` or :class:`TimInterfaceSpec` to SI meters."""
    if isinstance(tim, ThermalInterfaceSpec):
        return tim
    return tim.to_thermal_interface()


@dataclass(frozen=True, slots=True)
class Solid3DThermalSpec:
    """Specification for one 3D component or heatsink solid group coupled to the PCB."""

    solids: tuple[Solid3D, ...]
    refdes: str = ""
    power_w: float = 0.0
    tim: TimInterfaceSpec | ThermalInterfaceSpec = field(default_factory=TimInterfaceSpec)
    material_overrides: Mapping[str, SolidMaterialProps] = field(default_factory=dict)
    die_solid_names: tuple[str, ...] = ()
    tj_max_c: float | None = None
    target_voxel_mm: float | None = None
    max_voxels: int | None = None
    adiabatic_exterior: bool = False
    heat_injection_mode: Literal["die_or_body", "top_layer", "uniform"] = "die_or_body"


@dataclass(frozen=True, slots=True)
class MeshSolid3DThermalResult:
    """Per-solid-group 3D thermal solution summary (compatibility projection for ``solid_3d_results``)."""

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
class Solid3DDeviceRecord:
    """Internal book-keeping for one clustered 3D solid spec inside :class:`CachedThermalModel`."""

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
    centers_mm: np.ndarray = field(default_factory=lambda: np.zeros((0, 3), dtype=np.float64))
    sizes_mm: np.ndarray = field(default_factory=lambda: np.zeros((0, 3), dtype=np.float64))
    volumes_m3: np.ndarray = field(default_factory=lambda: np.zeros(0, dtype=np.float64))
    heat_capacity_j_per_k: float = 0.0


@dataclass(slots=True)
class Assembled3DVoxelNetwork:
    """Sparse FVM graph and boundary data for clustered multi-solid 3D voxels."""

    start_node_idx: int
    n_voxels: int
    edge_u: np.ndarray
    edge_v: np.ndarray
    edge_g: np.ndarray
    voxel_cap_j_per_k: np.ndarray
    ext_nodes: np.ndarray
    ext_area_m2: np.ndarray
    ext_half_res_m2k_per_w: np.ndarray
    ext_orient: np.ndarray  # 0=horizontal_up, 1=horizontal_down, 2=vertical
    ext_emissivity: np.ndarray
    ext_spec_idx: np.ndarray
    top_covered_area_m2: np.ndarray
    bot_covered_area_m2: np.ndarray
    devices: tuple[Solid3DDeviceRecord, ...]
    fallback_refdes: frozenset[str]
    warnings: list[str]


@dataclass(slots=True)
class Unified3DSolidAssembly:
    """Unified 3D voxel CSR graph, exterior faces, BCs, and metadata for all 3D solids."""

    start_node_idx: int
    n_voxels: int
    solid_meshes: tuple[VoxelSolidMesh, ...]
    solid_node_offsets: tuple[int, ...]
    solid_devices: tuple[Solid3DDeviceRecord, ...]
    edge_u: np.ndarray
    edge_v: np.ndarray
    edge_g: np.ndarray
    ext_nodes: np.ndarray
    ext_area_m2: np.ndarray
    ext_orient: np.ndarray
    ext_r_half: np.ndarray
    ext_emissivity: np.ndarray
    ext_h_override: np.ndarray
    ext_solid_idx: np.ndarray
    fixed_nodes: np.ndarray
    fixed_g: np.ndarray
    fixed_temp_c: np.ndarray
    fixed_solid_idx: np.ndarray
    patch_rhs_w: np.ndarray | None
    heat_cap_j_per_k: np.ndarray | None
    junction_solid_branches: dict[int, tuple[np.ndarray, np.ndarray]]
    top_covered_area_m2: np.ndarray
    bot_covered_area_m2: np.ndarray
    warnings: tuple[str, ...]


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
    """Voxelize attributed multi-solid CAD specs with union-find clustering and SI-meter TIM coupling."""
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

    # Union-find cluster touching/overlapping solids so multi-material packages and
    # shared heatsinks spanning multiple packages share a unified voxel grid.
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

    per_cluster_budgets: list[int] = []
    for cl in clusters:
        spec_caps = [
            specs[items[i][0]].max_voxels
            for i in cl
            if specs[items[i][0]].max_voxels is not None
        ]
        cl_cap = (
            min(spec_caps)
            if spec_caps
            else int(max_voxels_per_solid) * len({items[i][0] for i in cl})
        )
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

    spec_vox_nodes: dict[int, list[np.ndarray]] = {i: [] for i in valid_spec_indices}
    spec_vox_centers: dict[int, list[np.ndarray]] = {i: [] for i in valid_spec_indices}
    spec_vox_sizes: dict[int, list[np.ndarray]] = {i: [] for i in valid_spec_indices}
    spec_vox_vols: dict[int, list[np.ndarray]] = {i: [] for i in valid_spec_indices}
    spec_vox_caps: dict[int, float] = {i: 0.0 for i in valid_spec_indices}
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

        z_breaks = sorted(
            {round(v, 5) for it in cl_items for v in (it[1].aabb_min[2], it[1].aabb_max[2])}
        )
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
        vdx_m = mm_to_m(vdx_mm)
        vdy_m = mm_to_m(vdy_mm)
        vdz_m = mm_to_m(vdz_mm)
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
        centers_3d = centers.reshape((nx, ny, nz, 3))

        cap_parts.append(rcp_3d[active_mask] * vox_vol_m3)

        for s_idx in {it[0] for it in cl_items}:
            smask = owner_3d == s_idx
            if not np.any(smask):
                continue
            n_s = int(np.count_nonzero(smask))
            spec_vox_nodes[s_idx].append(vox_id_3d[smask])
            spec_vox_centers[s_idx].append(centers_3d[smask])
            spec_vox_sizes[s_idx].append(
                np.broadcast_to(np.array([vdx_mm, vdy_mm, vdz_mm], dtype=np.float64), (n_s, 3)).copy()
            )
            spec_vox_vols[s_idx].append(np.full(n_s, vox_vol_m3, dtype=np.float64))
            spec_vox_caps[s_idx] += float(np.sum(rcp_3d[smask]) * vox_vol_m3)
            dmask = smask & die_3d
            if np.any(dmask):
                spec_die_nodes[s_idx].append(vox_id_3d[dmask])
            z_levels = np.flatnonzero(np.any(smask, axis=(0, 1)))
            if z_levels.size:
                top_k = int(z_levels[-1])
                spec_top_z_nodes[s_idx].append(vox_id_3d[:, :, top_k][smask[:, :, top_k]])

        # 6-neighbor harmonic-mean internal conductances via canonical helper.
        if nx > 1:
            m = active_mask[:-1, :, :] & active_mask[1:, :, :]
            if np.any(m):
                edge_u_parts.append(vox_id_3d[:-1, :, :][m])
                edge_v_parts.append(vox_id_3d[1:, :, :][m])
                edge_g_parts.append(
                    _harmonic_face_conductance(
                        k_3d[:-1, :, :][m], k_3d[1:, :, :][m], vdx_m, vdx_m, vdy_m * vdz_m
                    )
                )
        if ny > 1:
            m = active_mask[:, :-1, :] & active_mask[:, 1:, :]
            if np.any(m):
                edge_u_parts.append(vox_id_3d[:, :-1, :][m])
                edge_v_parts.append(vox_id_3d[:, 1:, :][m])
                edge_g_parts.append(
                    _harmonic_face_conductance(
                        k_3d[:, :-1, :][m], k_3d[:, 1:, :][m], vdy_m, vdy_m, vdx_m * vdz_m
                    )
                )
        if nz > 1:
            m = active_mask[:, :, :-1] & active_mask[:, :, 1:]
            if np.any(m):
                edge_u_parts.append(vox_id_3d[:, :, :-1][m])
                edge_v_parts.append(vox_id_3d[:, :, 1:][m])
                edge_g_parts.append(
                    _harmonic_face_conductance(
                        k_3d[:, :, :-1][m], k_3d[:, :, 1:][m], vdz_m, vdz_m, vdx_m * vdy_m
                    )
                )

        # PCB contact patch detection (-z face touching top_z_mm, or +z face touching bottom_z_mm).
        contact_bot_face = np.zeros((nx, ny, nz), dtype=bool)
        contact_top_face = np.zeros((nx, ny, nz), dtype=bool)
        raw_contacts: list[tuple[int, int, int, int, float, float, int]] = []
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
                            vx0,
                            vx1,
                            y0 + iy * vdy_mm,
                            y0 + (iy + 1) * vdy_mm,
                            x_edges,
                            y_edges,
                            board_area_fraction,
                        )
                        if ov:
                            contact_bot_face[ix, iy, iz] = True
                            spec_layer.setdefault(s_idx, layer_names[0])
                            for r, c, area_m2 in ov:
                                top_covered[r, c] += area_m2
                                raw_contacts.append(
                                    (s_idx, vnode, int(node_id[0, r, c]), 0, area_m2, kv, 1)
                                )
                    if hits_bot_board and (iz == nz - 1 or not active_mask[ix, iy, iz + 1]):
                        ov = _voxel_pcb_cell_overlaps(
                            vx0,
                            vx1,
                            y0 + iy * vdy_mm,
                            y0 + (iy + 1) * vdy_mm,
                            x_edges,
                            y_edges,
                            board_area_fraction,
                        )
                        if ov:
                            contact_top_face[ix, iy, iz] = True
                            bot_li = n_layers - 1
                            spec_layer.setdefault(s_idx, layer_names[bot_li])
                            for r, c, area_m2 in ov:
                                bot_covered[r, c] += area_m2
                                raw_contacts.append(
                                    (s_idx, vnode, int(node_id[bot_li, r, c]), bot_li, area_m2, kv, 0)
                                )

        if raw_contacts:
            area_by_spec: dict[int, float] = {}
            for s_idx, _, _, _, area_m2, _, _ in raw_contacts:
                area_by_spec[s_idx] = area_by_spec.get(s_idx, 0.0) + area_m2
            cu_list: list[int] = []
            cv_list: list[int] = []
            cg_list: list[float] = []
            for s_idx, vnode, pnode, _li, area_m2, kv, _is_top in raw_contacts:
                iface = coerce_thermal_interface(specs[s_idx].tim)
                r_half_area = 0.5 * vdz_m / max(kv, 1.0e-30)
                a_tot = area_by_spec.get(s_idx, area_m2)
                g_val = float(
                    interface_conductance_w_per_k(
                        area_m2,
                        iface,
                        half_cell_resistance_m2k_per_w=r_half_area,
                        total_contact_area_m2=a_tot,
                    )
                )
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

        exp_mx = active_mask.copy()
        exp_mx[1:, :, :] &= ~active_mask[:-1, :, :]
        _add_exposed(exp_mx, vdy_m * vdz_m, vdx_m, FACE_ORIENT_VERTICAL)

        exp_px = active_mask.copy()
        exp_px[:-1, :, :] &= ~active_mask[1:, :, :]
        _add_exposed(exp_px, vdy_m * vdz_m, vdx_m, FACE_ORIENT_VERTICAL)

        exp_my = active_mask.copy()
        exp_my[:, 1:, :] &= ~active_mask[:, :-1, :]
        _add_exposed(exp_my, vdx_m * vdz_m, vdy_m, FACE_ORIENT_VERTICAL)

        exp_py = active_mask.copy()
        exp_py[:, :-1, :] &= ~active_mask[:, 1:, :]
        _add_exposed(exp_py, vdx_m * vdz_m, vdy_m, FACE_ORIENT_VERTICAL)

        exp_mz = active_mask.copy()
        exp_mz[:, :, 1:] &= ~active_mask[:, :, :-1]
        exp_mz &= ~contact_bot_face
        _add_exposed(exp_mz, vdx_m * vdy_m, vdz_m, FACE_ORIENT_DOWN)

        exp_pz = active_mask.copy()
        exp_pz[:, :, :-1] &= ~active_mask[:, :, 1:]
        exp_pz &= ~contact_top_face
        _add_exposed(exp_pz, vdx_m * vdy_m, vdz_m, FACE_ORIENT_UP)

        next_node += n_act

    devices: list[Solid3DDeviceRecord] = []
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

        devices.append(
            Solid3DDeviceRecord(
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
                centers_mm=np.vstack(spec_vox_centers[s_idx]),
                sizes_mm=np.vstack(spec_vox_sizes[s_idx]),
                volumes_m3=np.concatenate(spec_vox_vols[s_idx]),
                heat_capacity_j_per_k=spec_vox_caps[s_idx],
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


def assemble_unified_3d_solids(
    solids_3d: Sequence[ThermalSolid3DSpec],
    clustered_specs: Sequence[Solid3DThermalSpec],
    *,
    start_node_idx: int,
    x_coords_mm: np.ndarray,
    y_coords_mm: np.ndarray,
    dx_mm: float,
    dy_mm: float,
    layer_names: tuple[str, ...],
    layer_z_mm: tuple[float, ...],
    node_id_grid: np.ndarray,
    board_area_fraction: np.ndarray | None,
    foil: Mapping[int, Any],
    fragment_start: Mapping[int, int],
    junction_specs: Sequence[Any],
    junction_footprints_mm: Mapping[str, tuple[float, float, float, float]],
    air_gaps: Sequence[AirGapSpec] = (),
    ambient_temp_c: float = 25.0,
    board_surface_3d: BoardSurface3D | None = None,
    max_solid_voxels: int = DEFAULT_MAX_SOLID_VOXELS,
    contact_tol_mm: float = DEFAULT_CONTACT_TOL_MM,
    max_voxels_per_solid: int = DEFAULT_MAX_VOXELS_PER_SOLID,
    max_total_voxels: int = DEFAULT_MAX_TOTAL_VOXELS,
) -> Unified3DSolidAssembly:
    """Assemble all parametric, AMR, and clustered CAD 3D solids into one unified CSR system."""
    ny, nx = len(y_coords_mm), len(x_coords_mm)
    n_layers = len(layer_names)
    top_covered_m2 = np.zeros((ny, nx), dtype=np.float64)
    bot_covered_m2 = np.zeros((ny, nx), dtype=np.float64)

    solid_meshes_list: list[VoxelSolidMesh] = []
    solid_node_offsets_list: list[int] = []
    cur_node = int(start_node_idx)

    if solids_3d:
        remaining_budget = int(max_solid_voxels)
        if remaining_budget < 1:
            raise ValueError("max_solid_voxels must be positive.")
        seen_solid_names: set[str] = set()
        for idx_s, s_spec in enumerate(solids_3d):
            if s_spec.name in seen_solid_names:
                raise ValueError(f"Duplicate 3D solid name {s_spec.name!r}.")
            seen_solid_names.add(s_spec.name)
            n_left = len(solids_3d) - idx_s
            per_solid_budget = (
                min(int(s_spec.max_voxels), remaining_budget)
                if s_spec.max_voxels is not None
                else max(1, remaining_budget // n_left)
            )
            mesh_s = voxelize_solid_spec(s_spec, max_voxels=per_solid_budget)
            if mesh_s.n_cells > remaining_budget:
                raise ValueError(
                    f"Total 3D solid voxels exceed max_solid_voxels={max_solid_voxels}."
                )
            remaining_budget -= mesh_s.n_cells
            solid_meshes_list.append(mesh_s)
            solid_node_offsets_list.append(cur_node)
            cur_node += mesh_s.n_cells

    clustered_net: Assembled3DVoxelNetwork | None = None
    if clustered_specs:
        clustered_net = assemble_3d_voxel_network(
            clustered_specs,
            start_node_idx=cur_node,
            x_coords_mm=x_coords_mm,
            y_coords_mm=y_coords_mm,
            dx_mm=dx_mm,
            dy_mm=dy_mm,
            layer_names=layer_names,
            layer_z_mm=layer_z_mm,
            node_id=node_id_grid,
            board_area_fraction=board_area_fraction,
            board_surface_3d=board_surface_3d,
            contact_tol_mm=contact_tol_mm,
            max_voxels_per_solid=max_voxels_per_solid,
            max_total_voxels=max_total_voxels,
        )
        cur_node += clustered_net.n_voxels

    n_voxels = cur_node - int(start_node_idx)
    n_total_after = cur_node

    edge_u_parts: list[np.ndarray] = []
    edge_v_parts: list[np.ndarray] = []
    edge_g_parts: list[np.ndarray] = []

    ext_nodes_parts: list[np.ndarray] = []
    ext_area_parts: list[np.ndarray] = []
    ext_orient_parts: list[np.ndarray] = []
    ext_rhalf_parts: list[np.ndarray] = []
    ext_eps_parts: list[np.ndarray] = []
    ext_hov_parts: list[np.ndarray] = []
    ext_sidx_parts: list[np.ndarray] = []

    fix_nodes_parts: list[np.ndarray] = []
    fix_g_parts: list[np.ndarray] = []
    fix_t_parts: list[np.ndarray] = []
    fix_sidx_parts: list[np.ndarray] = []

    patch_rhs_w: np.ndarray | None = None
    heat_cap_j_per_k: np.ndarray | None = (
        np.zeros(n_total_after, dtype=np.float64) if n_voxels > 0 else None
    )
    junction_solid_branches: dict[int, tuple[np.ndarray, np.ndarray]] = {}

    if solid_meshes_list:
        patch_rhs_w = np.zeros(n_total_after, dtype=np.float64)
        meshes_by_name: dict[str, tuple[VoxelSolidMesh, int]] = {}
        for s_idx, (mesh_s, s_off) in enumerate(
            zip(solid_meshes_list, solid_node_offsets_list, strict=True)
        ):
            meshes_by_name[mesh_s.name] = (mesh_s, s_off)
            if mesh_s.edge_u.size:
                edge_u_parts.append(mesh_s.edge_u.astype(np.int64) + s_off)
                edge_v_parts.append(mesh_s.edge_v.astype(np.int64) + s_off)
                edge_g_parts.append(mesh_s.edge_g)
            patch_rhs_w[s_off : s_off + mesh_s.n_cells] = mesh_s.patch_rhs_w
            assert heat_cap_j_per_k is not None
            heat_cap_j_per_k[s_off : s_off + mesh_s.n_cells] = (
                mesh_s.rho_cp_j_per_m3k * mesh_s.volumes_m3
            )

            cu_pcb, cv_pcb, cg_pcb, cov_m2, tgt_li, pcb_contact_mask = (
                build_solid_pcb_couplings(
                    mesh_s,
                    s_off,
                    layer_names=layer_names,
                    layer_z_mm=layer_z_mm,
                    x_coords_mm=x_coords_mm,
                    y_coords_mm=y_coords_mm,
                    dx_mm=dx_mm,
                    dy_mm=dy_mm,
                    node_id_grid=node_id_grid,
                    board_area_fraction=board_area_fraction,
                    foil=foil,
                    fragment_start=fragment_start,
                    board_surface_3d=board_surface_3d,
                )
            )
            if cu_pcb.size:
                edge_u_parts.append(cu_pcb.astype(np.int64))
                edge_v_parts.append(cv_pcb.astype(np.int64))
                edge_g_parts.append(cg_pcb)
                if tgt_li == 0:
                    top_covered_m2 += cov_m2
                elif tgt_li == n_layers - 1:
                    bot_covered_m2 += cov_m2

            cu_j, cv_j, cg_j, j_branches, j_contact_mask = build_solid_junction_couplings(
                mesh_s,
                s_off,
                junction_specs=junction_specs,
                junction_footprints_mm=junction_footprints_mm,
            )
            if cu_j.size:
                edge_u_parts.append(cu_j.astype(np.int64))
                edge_v_parts.append(cv_j.astype(np.int64))
                edge_g_parts.append(cg_j)
                for j_nid, (sn_arr, sg_arr) in j_branches.items():
                    if j_nid in junction_solid_branches:
                        prev_n, prev_g = junction_solid_branches[j_nid]
                        junction_solid_branches[j_nid] = (
                            np.concatenate((prev_n, sn_arr)),
                            np.concatenate((prev_g, sg_arr)),
                        )
                    else:
                        junction_solid_branches[j_nid] = (sn_arr, sg_arr)

            keep_ext = ~(pcb_contact_mask | j_contact_mask)
            if np.any(keep_ext):
                ext_nodes_parts.append(mesh_s.ext_cell_ids[keep_ext].astype(np.int32) + s_off)
                ext_area_parts.append(mesh_s.ext_area_m2[keep_ext])
                ext_orient_parts.append(mesh_s.ext_orient[keep_ext])
                ext_rhalf_parts.append(mesh_s.ext_r_half_m2k_per_w[keep_ext])
                ext_eps_parts.append(mesh_s.ext_emissivity[keep_ext])
                ext_hov_parts.append(mesh_s.ext_h_override[keep_ext])
                ext_sidx_parts.append(
                    np.full(int(np.count_nonzero(keep_ext)), s_idx, dtype=np.int32)
                )

            if mesh_s.fixed_cell_ids.size:
                fix_nodes_parts.append(mesh_s.fixed_cell_ids.astype(np.int32) + s_off)
                fix_g_parts.append(mesh_s.fixed_g_w_per_k)
                fix_t_parts.append(mesh_s.fixed_temp_c)
                fix_sidx_parts.append(
                    np.full(mesh_s.fixed_cell_ids.size, s_idx, dtype=np.int32)
                )

        if air_gaps:
            gu_ag, gv_ag, gg_ag = build_air_gap_couplings(
                air_gaps, meshes_by_name, ambient_temp_c=float(ambient_temp_c)
            )
            if gu_ag.size:
                edge_u_parts.append(gu_ag.astype(np.int64))
                edge_v_parts.append(gv_ag.astype(np.int64))
                edge_g_parts.append(gg_ag)

    solid_devices: tuple[Solid3DDeviceRecord, ...] = ()
    warnings_out: tuple[str, ...] = ()
    if clustered_net is not None:
        solid_devices = clustered_net.devices
        warnings_out = tuple(clustered_net.warnings)
        if clustered_net.n_voxels > 0:
            if clustered_net.edge_u.size > 0:
                edge_u_parts.append(clustered_net.edge_u)
                edge_v_parts.append(clustered_net.edge_v)
                edge_g_parts.append(clustered_net.edge_g)
            assert heat_cap_j_per_k is not None
            c0 = clustered_net.start_node_idx
            c1 = c0 + clustered_net.n_voxels
            heat_cap_j_per_k[c0:c1] = clustered_net.voxel_cap_j_per_k
            top_covered_m2 += clustered_net.top_covered_area_m2
            bot_covered_m2 += clustered_net.bot_covered_area_m2

            if clustered_net.ext_nodes.size > 0:
                n_meshes = len(solid_meshes_list)
                spec_to_unified = {
                    dev.spec_idx: n_meshes + d_idx
                    for d_idx, dev in enumerate(solid_devices)
                }
                mapped_sidx = np.array(
                    [spec_to_unified[int(sid)] for sid in clustered_net.ext_spec_idx],
                    dtype=np.int32,
                )
                ext_nodes_parts.append(clustered_net.ext_nodes.astype(np.int32))
                ext_area_parts.append(clustered_net.ext_area_m2)
                ext_orient_parts.append(clustered_net.ext_orient)
                ext_rhalf_parts.append(clustered_net.ext_half_res_m2k_per_w)
                ext_eps_parts.append(clustered_net.ext_emissivity)
                ext_hov_parts.append(
                    np.full(clustered_net.ext_nodes.size, math.nan, dtype=np.float64)
                )
                ext_sidx_parts.append(mapped_sidx)

    return Unified3DSolidAssembly(
        start_node_idx=int(start_node_idx),
        n_voxels=n_voxels,
        solid_meshes=tuple(solid_meshes_list),
        solid_node_offsets=tuple(solid_node_offsets_list),
        solid_devices=solid_devices,
        edge_u=np.concatenate(edge_u_parts) if edge_u_parts else np.zeros(0, dtype=np.int64),
        edge_v=np.concatenate(edge_v_parts) if edge_v_parts else np.zeros(0, dtype=np.int64),
        edge_g=np.concatenate(edge_g_parts) if edge_g_parts else np.zeros(0, dtype=np.float64),
        ext_nodes=np.concatenate(ext_nodes_parts) if ext_nodes_parts else np.zeros(0, dtype=np.int32),
        ext_area_m2=np.concatenate(ext_area_parts) if ext_area_parts else np.zeros(0, dtype=np.float64),
        ext_orient=np.concatenate(ext_orient_parts) if ext_orient_parts else np.zeros(0, dtype=np.int8),
        ext_r_half=np.concatenate(ext_rhalf_parts) if ext_rhalf_parts else np.zeros(0, dtype=np.float64),
        ext_emissivity=np.concatenate(ext_eps_parts) if ext_eps_parts else np.zeros(0, dtype=np.float64),
        ext_h_override=np.concatenate(ext_hov_parts) if ext_hov_parts else np.zeros(0, dtype=np.float64),
        ext_solid_idx=np.concatenate(ext_sidx_parts) if ext_sidx_parts else np.zeros(0, dtype=np.int32),
        fixed_nodes=np.concatenate(fix_nodes_parts) if fix_nodes_parts else np.zeros(0, dtype=np.int32),
        fixed_g=np.concatenate(fix_g_parts) if fix_g_parts else np.zeros(0, dtype=np.float64),
        fixed_temp_c=np.concatenate(fix_t_parts) if fix_t_parts else np.zeros(0, dtype=np.float64),
        fixed_solid_idx=np.concatenate(fix_sidx_parts) if fix_sidx_parts else np.zeros(0, dtype=np.int32),
        patch_rhs_w=patch_rhs_w,
        heat_cap_j_per_k=heat_cap_j_per_k,
        junction_solid_branches=junction_solid_branches,
        top_covered_area_m2=top_covered_m2,
        bot_covered_area_m2=bot_covered_m2,
        warnings=warnings_out,
    )


__all__ = [
    "AirGapSpec",
    "Assembled3DVoxelNetwork",
    "DEFAULT_CONTACT_TOL_MM",
    "DEFAULT_MAX_SOLID_VOXELS",
    "DEFAULT_MAX_TOTAL_VOXELS",
    "DEFAULT_MAX_VOXELS_PER_SOLID",
    "FACE_ORIENT_DOWN",
    "FACE_ORIENT_UP",
    "FACE_ORIENT_VERTICAL",
    "K_AIR_300K_W_PER_MK",
    "K_ALUMINUM_W_PER_MK",
    "K_COPPER_W_PER_MK",
    "MeshSolid3DThermalResult",
    "RHO_CP_ALUMINUM_J_PER_M3K",
    "RHO_CP_COPPER_J_PER_M3K",
    "RHO_CP_PACKAGE_J_PER_M3K",
    "RHO_CP_STEEL_J_PER_M3K",
    "SOLID_MATERIAL_PRESETS",
    "Solid3DDeviceRecord",
    "Solid3DThermalResult",
    "Solid3DThermalSpec",
    "SolidHeatPatch",
    "SolidMaterialProps",
    "ThermalInterfaceSpec",
    "ThermalSolid3DSpec",
    "TimInterfaceSpec",
    "Unified3DSolidAssembly",
    "VoxelSolidMesh",
    "assemble_3d_voxel_network",
    "assemble_unified_3d_solids",
    "build_air_gap_couplings",
    "build_parametric_heatsink_solid",
    "build_solid_junction_couplings",
    "build_solid_pcb_couplings",
    "coerce_thermal_interface",
    "interface_conductance_w_per_k",
    "resolve_solid_material",
    "voxelize_solid_spec",
]
