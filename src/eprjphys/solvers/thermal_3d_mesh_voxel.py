"""Compatibility facade for 3D CAD/mesh voxel thermal assembly.

All canonical 3D voxel FVM assembly, material presets, TIM adaptation, and
multi-solid clustering now live in :mod:`eprjphys.solvers.thermal_3d_voxel`.
This module re-exports the historical public symbols so existing callers and
imports continue to work without modification.
"""

from __future__ import annotations

from eprjphys.solvers.thermal_3d_voxel import (
    DEFAULT_CONTACT_TOL_MM as DEFAULT_CONTACT_TOL_MM,
)
from eprjphys.solvers.thermal_3d_voxel import (
    DEFAULT_MAX_TOTAL_VOXELS as DEFAULT_MAX_TOTAL_VOXELS,
)
from eprjphys.solvers.thermal_3d_voxel import (
    DEFAULT_MAX_VOXELS_PER_SOLID as DEFAULT_MAX_VOXELS_PER_SOLID,
)
from eprjphys.solvers.thermal_3d_voxel import (
    SOLID_MATERIAL_PRESETS as SOLID_MATERIAL_PRESETS,
)
from eprjphys.solvers.thermal_3d_voxel import (
    Assembled3DVoxelNetwork as Assembled3DVoxelNetwork,
)
from eprjphys.solvers.thermal_3d_voxel import (
    MeshSolid3DThermalResult as Solid3DThermalResult,
)
from eprjphys.solvers.thermal_3d_voxel import (
    Solid3DThermalSpec as Solid3DThermalSpec,
)
from eprjphys.solvers.thermal_3d_voxel import (
    SolidMaterialProps as SolidMaterialProps,
)
from eprjphys.solvers.thermal_3d_voxel import (
    TimInterfaceSpec as TimInterfaceSpec,
)
from eprjphys.solvers.thermal_3d_voxel import (
    assemble_3d_voxel_network as assemble_3d_voxel_network,
)
from eprjphys.solvers.thermal_3d_voxel import (
    resolve_solid_material as resolve_solid_material,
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
