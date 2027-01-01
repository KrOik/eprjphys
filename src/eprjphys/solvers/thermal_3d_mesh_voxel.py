"""Deprecated compatibility shim for the unified 3D voxel FVM engine.

All canonical 3D voxel FVM primitives, material presets, multi-solid ingestion,
and result dataclasses now live in :mod:`eprjphys.solvers.thermal_3d_voxel`.
"""

from __future__ import annotations

import warnings
from dataclasses import dataclass

import numpy as np

from eprjphys.solvers.thermal_3d_voxel import (
    DEFAULT_CONTACT_TOL_MM,
    DEFAULT_MAX_TOTAL_VOXELS,
    DEFAULT_MAX_VOXELS_PER_SOLID,
    SOLID_MATERIAL_PRESETS,
    Solid3DThermalResult,
    Solid3DThermalSpec,
    SolidMaterialProps,
    ThermalInterfaceSpec,
    ingest_solid_3d_groups,
    resolve_solid_material,
)


@dataclass(frozen=True, slots=True)
class TimInterfaceSpec:
    """Deprecated compatibility alias for :class:`ThermalInterfaceSpec` (mm-based)."""

    thickness_mm: float = 0.0
    k_w_per_mk: float = 3.0
    contact_resistance_k_per_w: float = 0.0
    contact_resistance_m2k_per_w: float = 0.0

    def to_thermal_interface_spec(self) -> ThermalInterfaceSpec:
        return ThermalInterfaceSpec.from_mm(
            thickness_mm=self.thickness_mm,
            k_w_per_mk=self.k_w_per_mk,
            contact_resistance_k_per_w=self.contact_resistance_k_per_w,
            contact_resistance_m2k_per_w=self.contact_resistance_m2k_per_w,
        )


@dataclass(slots=True)
class _DeprecatedVoxelNetworkView:
    """Lightweight compatibility return value for deprecated ``assemble_3d_voxel_network``."""

    meshes: list
    n_voxels: int
    fallback_refdes: frozenset[str]
    warnings: tuple[str, ...]
    is_powered: bool = False
    voxel_centers_mm: np.ndarray | None = None  # (N, 3) float32
    voxel_sizes_mm: np.ndarray | None = None  # (N, 3) float32


def assemble_3d_voxel_network(
    specs,
    *,
    layer_names=(),
    layer_z_mm=(),
    board_surface_3d=None,
    contact_tol_mm: float = DEFAULT_CONTACT_TOL_MM,
    max_voxels_per_solid: int = DEFAULT_MAX_VOXELS_PER_SOLID,
    max_total_voxels: int = DEFAULT_MAX_TOTAL_VOXELS,
    **_legacy_kwargs,
) -> _DeprecatedVoxelNetworkView:
    """Deprecated entry point; use :func:`eprjphys.solvers.thermal_3d_voxel.ingest_solid_3d_groups`."""
    warnings.warn(
        "eprjphys.solvers.thermal_3d_mesh_voxel.assemble_3d_voxel_network is deprecated; "
        "use eprjphys.solvers.thermal_3d_voxel.ingest_solid_3d_groups instead.",
        DeprecationWarning,
        stacklevel=2,
    )
    meshes, fallback_refs, warn_list = ingest_solid_3d_groups(
        specs,
        layer_names=layer_names,
        layer_z_mm=layer_z_mm,
        board_surface_3d=board_surface_3d,
        contact_tol_mm=contact_tol_mm,
        max_voxels_per_solid=max_voxels_per_solid,
        max_total_voxels=max_total_voxels,
    )
    return _DeprecatedVoxelNetworkView(
        meshes=meshes,
        n_voxels=sum(m.n_cells for m in meshes),
        fallback_refdes=fallback_refs,
        warnings=tuple(warn_list),
    )


__all__ = [
    "DEFAULT_CONTACT_TOL_MM",
    "DEFAULT_MAX_TOTAL_VOXELS",
    "DEFAULT_MAX_VOXELS_PER_SOLID",
    "SOLID_MATERIAL_PRESETS",
    "Solid3DThermalResult",
    "Solid3DThermalSpec",
    "SolidMaterialProps",
    "ThermalInterfaceSpec",
    "TimInterfaceSpec",
    "assemble_3d_voxel_network",
    "ingest_solid_3d_groups",
    "resolve_solid_material",
]
