"""2D magnetoquasistatic (MQS) eddy-current FEM solver for AC copper loss & proximity effect.

Governing equation (+j*omega*t RMS phasor convention, out-of-plane Az):

    -div( (1 / mu0) grad Az ) + j * omega * sigma_eff(x, z) * Az
        = sigma_eff(x, z) * sum_k chi_k(x, z) * E_app,k

where E_app,k = -V'_k is the forward longitudinal voltage gradient along conductor k,
coupled with the integral current constraint on each logical port p:

    int_{Omega_p} sigma_eff(x, z) * (-j * omega * Az + E_app,p) dOmega = I_p

Discretization uses graded tensor-product Q1 bilinear finite elements resolving the
skin depth delta(f) near every conductor boundary, with exact algebraic Poynting
power balance between port real power Re(sum E_app,p I_p^*) and volume Joule
dissipation sum int rho_eff |J_z|^2 dOmega.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass, replace
from typing import Any, Literal

import numpy as np
from scipy import sparse
from scipy.sparse.linalg import splu

from eprjphys.solvers.multiphysics_core.contracts import (
    ConservationAudit,
    PhysicsProvenance,
)
from eprjphys.solvers.multiphysics_core.convergence import evaluate_refinement_series
from eprjphys.solvers.multiphysics_core.materials import (
    CU_MAX_TEMP_C,
    CU_MIN_TEMP_C,
    CU_RHO_20C,
    FR4_K_XY,
    FR4_K_Z,
    copper_resistivity,
    copper_thermal_conductivity,
    validate_positive_finite,
)
from eprjphys.solvers.si_line_rlgc import (
    MU0,
    ROUGHNESS,
    ROUGHNESS_MODELS,
    roughness_parameters,
)

ConductorRole = Literal["signal", "return", "aggressor", "victim", "floating"]
RoughnessModel = Literal["smooth", "huray", "groisse", "hammerstad"]

# Reference Q1 bilinear element matrices on [0, 1] x [0, 1],
# node order: (0,0), (1,0), (0,1), (1,1).
_Q1_KX_REF = (
    np.array(
        [
            [2.0, -2.0, 1.0, -1.0],
            [-2.0, 2.0, -1.0, 1.0],
            [1.0, -1.0, 2.0, -2.0],
            [-1.0, 1.0, -2.0, 2.0],
        ],
        dtype=float,
    )
    / 6.0
)
_Q1_KZ_REF = (
    np.array(
        [
            [2.0, 1.0, -2.0, -1.0],
            [1.0, 2.0, -1.0, -2.0],
            [-2.0, -1.0, 2.0, 1.0],
            [-1.0, -2.0, 1.0, 2.0],
        ],
        dtype=float,
    )
    / 6.0
)
_Q1_M_REF = (
    np.array(
        [
            [4.0, 2.0, 2.0, 1.0],
            [2.0, 4.0, 1.0, 2.0],
            [2.0, 1.0, 4.0, 2.0],
            [1.0, 2.0, 2.0, 4.0],
        ],
        dtype=float,
    )
    / 36.0
)


def _validate_real_nonneg(value: float, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be a real number, got {type(value).__name__}")
    val = float(value)
    if not math.isfinite(val) or val < 0.0:
        raise ValueError(f"{name} must be finite and >= 0, got {value}")
    return val


def _validate_real_finite(value: float, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"{name} must be a real number, got {type(value).__name__}")
    val = float(value)
    if not math.isfinite(val):
        raise ValueError(f"{name} must be finite, got {value}")
    return val


@dataclass(frozen=True, slots=True)
class Conductor2D:
    """Rectangular 2D conductor cross-section in mm coordinates."""

    name: str
    x_min_mm: float
    x_max_mm: float
    z_min_mm: float
    z_max_mm: float
    role: ConductorRole = "signal"
    current_rms_a: complex | float = 0.0
    net: str = ""
    layer: str = ""
    rho_ohm_m: float | None = None
    port_group: str | None = None

    def __post_init__(self) -> None:
        if not self.name or not self.name.strip():
            raise ValueError("Conductor2D.name must be non-empty")
        x0 = _validate_real_finite(self.x_min_mm, "x_min_mm")
        x1 = _validate_real_finite(self.x_max_mm, "x_max_mm")
        z0 = _validate_real_finite(self.z_min_mm, "z_min_mm")
        z1 = _validate_real_finite(self.z_max_mm, "z_max_mm")
        if x1 <= x0:
            raise ValueError(
                f"Conductor {self.name!r}: x_max_mm ({x1}) must exceed x_min_mm ({x0})"
            )
        if z1 <= z0:
            raise ValueError(
                f"Conductor {self.name!r}: z_max_mm ({z1}) must exceed z_min_mm ({z0})"
            )
        if isinstance(self.current_rms_a, bool) or not isinstance(
            self.current_rms_a, (int, float, complex)
        ):
            raise ValueError(f"Conductor {self.name!r}: invalid current_rms_a")
        cur = complex(self.current_rms_a)
        if not (math.isfinite(cur.real) and math.isfinite(cur.imag)):
            raise ValueError(f"Conductor {self.name!r}: current_rms_a must be finite")
        if self.rho_ohm_m is not None:
            validate_positive_finite(self.rho_ohm_m, "rho_ohm_m")

    @property
    def width_mm(self) -> float:
        return float(self.x_max_mm - self.x_min_mm)

    @property
    def thickness_mm(self) -> float:
        return float(self.z_max_mm - self.z_min_mm)

    @property
    def area_mm2(self) -> float:
        return self.width_mm * self.thickness_mm

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "x_min_mm": float(self.x_min_mm),
            "x_max_mm": float(self.x_max_mm),
            "z_min_mm": float(self.z_min_mm),
            "z_max_mm": float(self.z_max_mm),
            "role": self.role,
            "net": self.net,
            "layer": self.layer,
            "port_group": self.port_group,
        }


def compute_roughness_factor(
    frequency_hz: float,
    rho_ohm_m: float,
    *,
    roughness_model: str = "huray",
    roughness: str = "hvlp",
    rq_um: float | None = None,
    huray_radius_um: float | None = None,
    huray_area_ratio: float | None = None,
) -> tuple[float, dict[str, Any]]:
    """Compute causal/power roughness loss multiplier K_rough(f) >= 1.0."""
    f = _validate_real_nonneg(frequency_hz, "frequency_hz")
    rho = validate_positive_finite(rho_ohm_m, "rho_ohm_m")
    model = roughness_model.strip().lower()
    preset = roughness.strip().lower()

    if model not in ("smooth", *ROUGHNESS_MODELS):
        raise ValueError(f"Unknown roughness_model {roughness_model!r}")
    if preset not in ROUGHNESS:
        raise ValueError(f"Unknown roughness preset {roughness!r}")

    if (
        f == 0.0
        or model == "smooth"
        or (
            preset == "smooth"
            and rq_um is None
            and huray_radius_um is None
            and huray_area_ratio is None
        )
    ):
        return 1.0, {
            "model": "smooth" if model == "smooth" or preset == "smooth" else model,
            "preset": preset,
            "k_rough": 1.0,
            "rq_um": 0.0,
            "huray_radius_um": 0.0,
            "huray_area_ratio": 0.0,
        }

    delta_m = math.sqrt(rho / (math.pi * f * MU0))
    if model == "huray":
        if huray_radius_um is not None or huray_area_ratio is not None:
            r_m = (
                validate_positive_finite(huray_radius_um, "huray_radius_um") * 1.0e-6
                if huray_radius_um is not None
                else ROUGHNESS[preset][0]
            )
            area_ratio = (
                _validate_real_nonneg(huray_area_ratio, "huray_area_ratio")
                if huray_area_ratio is not None
                else ROUGHNESS[preset][1]
            )
        else:
            r_m, area_val = roughness_parameters(preset, "huray", None)
            area_ratio = float(area_val or 0.0)
        if r_m <= 0.0 or area_ratio <= 0.0:
            k_rough = 1.0
        else:
            ratio = delta_m / r_m
            k_rough = 1.0 + 1.5 * area_ratio / (1.0 + ratio + 0.5 * ratio * ratio)
        return float(k_rough), {
            "model": "huray",
            "preset": preset,
            "k_rough": float(k_rough),
            "huray_radius_um": float(r_m * 1.0e6),
            "huray_area_ratio": float(area_ratio),
        }

    radius_m, _ = roughness_parameters(preset, model, rq_um)
    if radius_m <= 0.0:
        k_rough = 1.0
    else:
        ratio = radius_m / delta_m
        if model == "groisse":
            k_rough = 1.0 + math.exp(-((0.5 / max(ratio, 1.0e-100)) ** 1.6))
        else:  # hammerstad
            k_rough = 1.0 + (2.0 / math.pi) * math.atan(1.4 * ratio * ratio)
    return float(k_rough), {
        "model": model,
        "preset": preset,
        "k_rough": float(k_rough),
        "rq_um": float(radius_m * 1.0e6),
    }


def _grade_interval(
    a: float,
    b: float,
    h_a: float | None,
    h_b: float | None,
    *,
    ratio: float = 1.35,
) -> np.ndarray:
    """Create 1D graded points on [a, b] honoring boundary step sizes h_a and h_b."""
    span = b - a
    if span <= 0.0:
        raise ValueError("Interval span must be positive")
    if h_a is None and h_b is None:
        raise ValueError("At least one end step size must be provided")
    if h_a is None:
        pts = [b]
        step = min(float(h_b), span)
        while pts[-1] - a > 1.5 * step:
            pts.append(pts[-1] - step)
            step *= ratio
        pts.append(a)
        return np.array(pts[::-1], dtype=float)
    if h_b is None:
        pts = [a]
        step = min(float(h_a), span)
        while b - pts[-1] > 1.5 * step:
            pts.append(pts[-1] + step)
            step *= ratio
        pts.append(b)
        return np.array(pts, dtype=float)

    h_min = min(h_a, h_b)
    if span <= 2.0 * max(h_a, h_b):
        n = max(2, int(math.ceil(span / h_min)))
        return np.linspace(a, b, n + 1)

    left = [a]
    right = [b]
    sl, sr = float(h_a), float(h_b)
    while right[-1] - left[-1] > 2.2 * max(sl, sr):
        if sl <= sr:
            left.append(left[-1] + sl)
            sl *= ratio
        else:
            right.append(right[-1] - sr)
            sr *= ratio
    rem = right[-1] - left[-1]
    if rem > 1.5 * max(sl, sr):
        n_mid = max(2, int(math.ceil(rem / max(sl, sr))))
        mid = np.linspace(left[-1], right[-1], n_mid + 1)[1:-1].tolist()
    else:
        mid = []
    return np.array(left + mid + right[::-1], dtype=float)


def _snap_knots(raw_knots: Sequence[float], tol: float = 1.0e-11) -> list[float]:
    sorted_vals = sorted(raw_knots)
    out: list[float] = []
    for v in sorted_vals:
        if not out or abs(v - out[-1]) > tol:
            out.append(v)
    return out


def _build_graded_axis(
    lo: float,
    hi: float,
    intervals: Sequence[tuple[float, float]],
    *,
    delta_m: float,
    cells_per_skin: float,
    min_dim_m: float,
    is_x_axis: bool = False,
) -> np.ndarray:
    knots = _snap_knots([lo, hi, *(v for a, b in intervals for v in (a, b))])
    pts = [knots[0]]
    skin_step = delta_m / cells_per_skin
    cond_ratio = 1.62 if is_x_axis else 1.32
    gap_ratio = 1.75 if is_x_axis else 1.48
    x_scale = 1.5 if is_x_axis else 1.0
    for k0, k1 in zip(knots[:-1], knots[1:], strict=False):
        span = k1 - k0
        mid = 0.5 * (k0 + k1)
        in_cond = any(a - 1.0e-12 <= mid <= b + 1.0e-12 for a, b in intervals)
        if in_cond:
            h_edge = min(skin_step * x_scale, span / 4.0)
            seg = _grade_interval(k0, k1, h_edge, h_edge, ratio=cond_ratio)
        elif abs(k0 - lo) <= 1.0e-12:
            h_near = min(skin_step * 2.0 * x_scale, 0.5 * min_dim_m, span / 4.0)
            seg = _grade_interval(k0, k1, None, h_near, ratio=1.7)
        elif abs(k1 - hi) <= 1.0e-12:
            h_near = min(skin_step * 2.0 * x_scale, 0.5 * min_dim_m, span / 4.0)
            seg = _grade_interval(k0, k1, h_near, None, ratio=1.7)
        else:
            h_gap = min(skin_step * 2.5 * x_scale, span / 3.0)
            seg = _grade_interval(k0, k1, h_gap, h_gap, ratio=gap_ratio)
        pts.extend(seg[1:].tolist())
    return np.array(pts, dtype=float)


def _factor_symmetric(mat: sparse.csc_matrix) -> Any:
    """Fast symmetric-mode SuperLU factorization for complex symmetric MQS systems."""
    try:
        return splu(
            mat,
            permc_spec="MMD_AT_PLUS_A",
            diag_pivot_thresh=0.0,
            options={"SymmetricMode": True},
        )
    except RuntimeError:
        return splu(mat, permc_spec="MMD_AT_PLUS_A")


def _bisect_axis(axis: np.ndarray) -> np.ndarray:
    """Insert exact midpoints into every interval of *axis* (strict 2x nested refinement)."""
    out = np.empty(2 * axis.size - 1, dtype=float)
    out[0::2] = axis
    out[1::2] = 0.5 * (axis[:-1] + axis[1:])
    return out


def _build_mesh_for_conductors(
    conductors: Sequence[Conductor2D],
    *,
    frequency_hz: float,
    rho_default: float,
    cells_per_skin: float,
    box_scale: float,
) -> tuple[np.ndarray, np.ndarray]:
    cond_boxes_m = [
        (c.x_min_mm * 1.0e-3, c.x_max_mm * 1.0e-3, c.z_min_mm * 1.0e-3, c.z_max_mm * 1.0e-3)
        for c in conductors
    ]
    cond_rhos = [c.rho_ohm_m if c.rho_ohm_m is not None else rho_default for c in conductors]
    delta_mesh = (
        math.sqrt(min(cond_rhos) / (math.pi * frequency_hz * MU0)) if frequency_hz > 0.0 else 1.0
    )
    x_all = [v for x0, x1, _, _ in cond_boxes_m for v in (x0, x1)]
    z_all = [v for _, _, z0, z1 in cond_boxes_m for v in (z0, z1)]
    cx = 0.5 * (min(x_all) + max(x_all))
    cz = 0.5 * (min(z_all) + max(z_all))
    span = max(max(x_all) - min(x_all), max(z_all) - min(z_all), 1.0e-4)
    min_w = min(x1 - x0 for x0, x1, _, _ in cond_boxes_m)
    min_t = min(z1 - z0 for _, _, z0, z1 in cond_boxes_m)
    box_half = max(0.6 * box_scale * span, 0.01)
    x_grid = _build_graded_axis(
        cx - box_half,
        cx + box_half,
        [(x0, x1) for x0, x1, _, _ in cond_boxes_m],
        delta_m=delta_mesh,
        cells_per_skin=cells_per_skin,
        min_dim_m=min_w,
        is_x_axis=True,
    )
    z_grid = _build_graded_axis(
        cz - box_half,
        cz + box_half,
        [(z0, z1) for _, _, z0, z1 in cond_boxes_m],
        delta_m=delta_mesh,
        cells_per_skin=cells_per_skin,
        min_dim_m=min_t,
        is_x_axis=False,
    )
    return x_grid, z_grid


def _check_non_overlapping(conductors: Sequence[Conductor2D]) -> None:
    tol = 1.0e-9
    for i in range(len(conductors)):
        ci = conductors[i]
        for j in range(i + 1, len(conductors)):
            cj = conductors[j]
            ox = min(ci.x_max_mm, cj.x_max_mm) - max(ci.x_min_mm, cj.x_min_mm)
            oz = min(ci.z_max_mm, cj.z_max_mm) - max(ci.z_min_mm, cj.z_min_mm)
            if ox > tol and oz > tol:
                raise ValueError(
                    f"Conductors {ci.name!r} and {cj.name!r} overlap in cross-section"
                )


def _solve_q1_core(
    conductors: Sequence[Conductor2D],
    *,
    frequency_hz: float,
    currents_rms_a: Sequence[complex | float],
    temp_c: float,
    rho_default: float,
    roughness_model: str,
    roughness: str,
    rq_um: float | None,
    huray_radius_um: float | None,
    huray_area_ratio: float | None,
    cells_per_skin: float,
    box_scale: float,
    include_z_matrix: bool,
    include_fields: bool,
    include_elem_loss: bool = False,
    grid_override: tuple[np.ndarray, np.ndarray] | None = None,
) -> dict[str, Any]:
    """Assemble and solve the 2D Q1 MQS eddy-current system."""
    n_cond = len(conductors)
    cond_boxes_m = [
        (
            c.x_min_mm * 1.0e-3,
            c.x_max_mm * 1.0e-3,
            c.z_min_mm * 1.0e-3,
            c.z_max_mm * 1.0e-3,
        )
        for c in conductors
    ]
    cond_rhos = [c.rho_ohm_m if c.rho_ohm_m is not None else rho_default for c in conductors]
    min_rho = min(cond_rhos)
    delta_mesh = (
        math.sqrt(min_rho / (math.pi * frequency_hz * MU0)) if frequency_hz > 0.0 else 1.0
    )

    x_all = [v for x0, x1, _, _ in cond_boxes_m for v in (x0, x1)]
    z_all = [v for _, _, z0, z1 in cond_boxes_m for v in (z0, z1)]
    cx = 0.5 * (min(x_all) + max(x_all))
    cz = 0.5 * (min(z_all) + max(z_all))
    span_x = max(x_all) - min(x_all)
    span_z = max(z_all) - min(z_all)
    span = max(span_x, span_z, 1.0e-4)
    min_w = min(x1 - x0 for x0, x1, _, _ in cond_boxes_m)
    min_t = min(z1 - z0 for _, _, z0, z1 in cond_boxes_m)
    box_half = max(0.6 * box_scale * span, 0.01)

    if grid_override is not None:
        x_grid, z_grid = grid_override
    else:
        x_grid = _build_graded_axis(
            cx - box_half,
            cx + box_half,
            [(x0, x1) for x0, x1, _, _ in cond_boxes_m],
            delta_m=delta_mesh,
            cells_per_skin=cells_per_skin,
            min_dim_m=min_w,
            is_x_axis=True,
        )
        z_grid = _build_graded_axis(
            cz - box_half,
            cz + box_half,
            [(z0, z1) for _, _, z0, z1 in cond_boxes_m],
            delta_m=delta_mesh,
            cells_per_skin=cells_per_skin,
            min_dim_m=min_t,
            is_x_axis=False,
        )

    nx, nz = x_grid.size, z_grid.size
    dx = np.diff(x_grid)[:, None]
    dz = np.diff(z_grid)[None, :]
    xm = 0.5 * (x_grid[:-1] + x_grid[1:])[:, None]
    zm = 0.5 * (z_grid[:-1] + z_grid[1:])[None, :]
    area = (dx * dz).ravel()

    ii, jj = np.meshgrid(np.arange(nx - 1), np.arange(nz - 1), indexing="ij")
    elnodes = np.stack(
        [
            (ii * nz + jj).ravel(),
            ((ii + 1) * nz + jj).ravel(),
            (ii * nz + (jj + 1)).ravel(),
            ((ii + 1) * nz + (jj + 1)).ravel(),
        ],
        axis=1,
    )

    wx = (dz / dx / MU0).ravel()
    wz = (dx / dz / MU0).ravel()
    ke = wx[:, None, None] * _Q1_KX_REF[None, :, :] + wz[:, None, None] * _Q1_KZ_REF[None, :, :]
    rr = np.repeat(elnodes, 4, axis=1).ravel()
    cc = np.tile(elnodes, (1, 4)).ravel()
    n_nodes = nx * nz
    k_all = sparse.coo_matrix((ke.ravel(), (rr, cc)), shape=(n_nodes, n_nodes)).tocsc()

    ix_g, iz_g = np.meshgrid(np.arange(nx), np.arange(nz), indexing="ij")
    free_mask = ((ix_g > 0) & (ix_g < nx - 1) & (iz_g > 0) & (iz_g < nz - 1)).ravel()
    free_idx = np.where(free_mask)[0]
    k_ff = k_all[free_idx][:, free_idx].tocsc()

    # Map physical conductors to logical ports (supporting port_group sharing).
    port_names: list[str] = []
    port_of_cond: list[int] = []
    group_to_port: dict[str, int] = {}
    for c in conductors:
        if c.port_group is not None:
            if c.port_group not in group_to_port:
                group_to_port[c.port_group] = len(port_names)
                port_names.append(c.port_group)
            port_of_cond.append(group_to_port[c.port_group])
        else:
            port_of_cond.append(len(port_names))
            port_names.append(c.name)
    n_ports = len(port_names)

    i_port = np.zeros(n_ports, dtype=complex)
    for k, cur in enumerate(currents_rms_a):
        i_port[port_of_cond[k]] += complex(cur)

    # Assemble per-conductor and per-port sigma_eff matrices.
    c_mat = np.zeros((free_idx.size, n_ports), dtype=float)
    g_port = np.zeros(n_ports, dtype=float)
    m_sigma_all = sparse.csc_matrix((n_nodes, n_nodes), dtype=float)

    cond_masks: list[np.ndarray] = []
    cond_sigma_elems: list[np.ndarray] = []
    roughness_info: list[dict[str, Any]] = []
    owner = np.full(area.size, -1, dtype=int)
    xm_flat = xm.repeat(nz - 1, axis=1).ravel()
    zm_flat = np.broadcast_to(zm, (nx - 1, nz - 1)).ravel()

    for k, (x0, x1, z0, z1) in enumerate(cond_boxes_m):
        in_c = (xm_flat >= x0) & (xm_flat <= x1) & (zm_flat >= z0) & (zm_flat <= z1)
        if not np.any(in_c):
            raise RuntimeError(f"Conductor {conductors[k].name!r} has zero mesh elements")
        if np.any(owner[in_c] >= 0):
            raise ValueError(f"Mesh overlap detected for conductor {conductors[k].name!r}")
        owner[in_c] = k
        cond_masks.append(in_c)

        rho_k = cond_rhos[k]
        k_rough, r_meta = compute_roughness_factor(
            frequency_hz,
            rho_k,
            roughness_model=roughness_model,
            roughness=roughness,
            rq_um=rq_um,
            huray_radius_um=huray_radius_um,
            huray_area_ratio=huray_area_ratio,
        )
        roughness_info.append(r_meta)

        rho_e = np.full(int(in_c.sum()), rho_k, dtype=float)
        if frequency_hz > 0.0 and k_rough > 1.0:
            delta_k = math.sqrt(rho_k / (math.pi * frequency_hz * MU0))
            d_wall = np.minimum(
                np.minimum(xm_flat[in_c] - x0, x1 - xm_flat[in_c]),
                np.minimum(zm_flat[in_c] - z0, z1 - zm_flat[in_c]),
            )
            # Smooth transition across [2.5, 3.5] * k_rough * delta_k avoids discontinuous
            # centroid jumps during nested mesh refinement.
            d_lo = 2.5 * k_rough * delta_k
            d_hi = 3.5 * k_rough * delta_k
            weight = np.clip((d_hi - d_wall) / max(d_hi - d_lo, 1.0e-18), 0.0, 1.0)
            rho_e = rho_k * (1.0 + (k_rough * k_rough - 1.0) * weight)

        sig_e = 1.0 / rho_e
        cond_sigma_elems.append(sig_e)

        p_idx = port_of_cond[k]
        g_port[p_idx] += float(np.sum(sig_e * area[in_c]))
        nodes_k = elnodes[in_c]
        me_k = (sig_e * area[in_c])[:, None, None] * _Q1_M_REF[None, :, :]
        rr_k = np.repeat(nodes_k, 4, axis=1).ravel()
        cc_k = np.tile(nodes_k, (1, 4)).ravel()
        m_k = sparse.coo_matrix((me_k.ravel(), (rr_k, cc_k)), shape=(n_nodes, n_nodes)).tocsc()
        m_sigma_all = m_sigma_all + m_k
        c_mat[:, p_idx] += np.asarray(m_k.sum(axis=1)).ravel()[free_idx]

    omega = 2.0 * math.pi * frequency_hz
    m_ff = m_sigma_all[free_idx][:, free_idx].tocsc()

    if omega == 0.0:
        lu_k = _factor_symmetric(k_ff)
        z_port = np.diag(1.0 / g_port).astype(complex)
        e_port = z_port @ i_port
        x_dc = lu_k.solve(c_mat)
        a_free = x_dc @ e_port.real
        l_mat = np.diag(1.0 / g_port) @ (c_mat.T @ x_dc) @ np.diag(1.0 / g_port)
        l_mat = 0.5 * (l_mat + l_mat.T)
    else:
        a_sys = (k_ff + 1j * omega * m_ff).tocsc()
        lu = _factor_symmetric(a_sys)
        x_sol = lu.solve(c_mat)
        y_e = np.diag(g_port) - 1j * omega * (c_mat.T @ x_sol)
        z_port = np.linalg.inv(y_e)
        e_port = z_port @ i_port
        a_free = x_sol @ e_port
        l_mat = (0.5 * (z_port + z_port.T)).imag / omega

    a_full = np.zeros(n_nodes, dtype=complex)
    a_full[free_idx] = a_free

    # Compute exact FEM Joule dissipation, midpoint quadrature, KCL check, and |J_z|.
    cond_losses = np.zeros(n_cond, dtype=float)
    cond_losses_mid = np.zeros(n_cond, dtype=float)
    cond_currents_calc = np.zeros(n_cond, dtype=complex)
    j_max_a_mm2 = np.zeros(n_cond, dtype=float)
    j_mean_a_mm2 = np.zeros(n_cond, dtype=float)
    j_elem_mag_all = np.zeros(area.size, dtype=float) if include_fields else None
    elem_loss_records: list[dict[str, np.ndarray]] | None = [] if include_elem_loss else None
    x_mm_grid = x_grid * 1.0e3
    z_mm_grid = z_grid * 1.0e3

    for k in range(n_cond):
        in_c = cond_masks[k]
        sig_e = cond_sigma_elems[k]
        p_idx = port_of_cond[k]
        nodes_k = elnodes[in_c]
        area_k = area[in_c]
        u_e = -1j * omega * a_full[nodes_k] + e_port[p_idx]
        mu = np.einsum("ij,ej->ei", _Q1_M_REF, u_e)
        p_elem = sig_e * area_k * np.sum(np.conj(u_e) * mu, axis=1).real
        p_exact = float(np.sum(p_elem))
        cond_losses[k] = p_exact

        if elem_loss_records is not None:
            idx_k = np.flatnonzero(in_c)
            ix_k = idx_k // (nz - 1)
            iz_k = idx_k % (nz - 1)
            p_elem_clean = np.maximum(p_elem, 0.0)
            p_sum = float(np.sum(p_elem_clean))
            if p_sum > 0.0 and p_exact > 0.0:
                p_elem_clean = p_elem_clean * (p_exact / p_sum)
            elem_loss_records.append(
                {
                    "x0_mm": x_mm_grid[ix_k],
                    "x1_mm": x_mm_grid[ix_k + 1],
                    "z0_mm": z_mm_grid[iz_k],
                    "z1_mm": z_mm_grid[iz_k + 1],
                    "q_w_m": p_elem_clean,
                }
            )

        u_mid = np.mean(u_e, axis=1)
        j_mid = sig_e * u_mid
        cond_losses_mid[k] = float(np.sum((np.abs(j_mid) ** 2 / sig_e) * area_k))
        cond_currents_calc[k] = complex(np.sum(j_mid * area_k))

        j_mag_mm2 = np.abs(j_mid) * 1.0e-6
        j_max_a_mm2[k] = float(np.max(j_mag_mm2))
        j_mean_a_mm2[k] = float(np.sum(j_mag_mm2 * area_k) / np.sum(area_k))
        if j_elem_mag_all is not None:
            j_elem_mag_all[in_c] = j_mag_mm2

    port_currents_calc = np.zeros(n_ports, dtype=complex)
    for k in range(n_cond):
        port_currents_calc[port_of_cond[k]] += cond_currents_calc[k]

    port_real_power = float(np.sum(e_port * np.conj(i_port)).real)
    port_reactive_power = float(np.sum(e_port * np.conj(i_port)).imag)
    joule_power = float(np.sum(cond_losses))
    joule_power_mid = float(np.sum(cond_losses_mid))

    i_ref = float(np.max(np.abs(i_port))) if n_ports else 0.0
    if i_ref <= 0.0:
        i_ref = 1.0

    mag_energy_2 = float(np.vdot(a_free, k_ff @ a_free).real)
    l_loop_h_m = mag_energy_2 / (i_ref * i_ref)

    rdc_cond = [
        rho_k / ((x1 - x0) * (z1 - z0))
        for rho_k, (x0, x1, z0, z1) in zip(cond_rhos, cond_boxes_m, strict=False)
    ]
    g_dc_port = np.zeros(n_ports, dtype=float)
    for k, rdc_k in enumerate(rdc_cond):
        g_dc_port[port_of_cond[k]] += 1.0 / rdc_k

    rdc_loop = float(
        sum(
            (abs(i_port[p]) ** 2) / g_dc_port[p]
            for p in range(n_ports)
            if abs(i_port[p]) > 0.0
        )
    ) / (i_ref * i_ref)
    if rdc_loop == 0.0:
        rdc_loop = float(1.0 / g_dc_port[0])

    rac_loop = port_real_power / (i_ref * i_ref)
    energy_rel_err = abs(joule_power - port_real_power) / max(abs(port_real_power), 1.0e-30)
    kcl_rel_err = float(np.max(np.abs(port_currents_calc - i_port)) / max(i_ref, 1.0e-30))

    z_reciprocity_err: float | None = None
    if n_ports >= 2:
        z_max = float(np.max(np.abs(z_port)))
        z_reciprocity_err = float(np.max(np.abs(z_port - z_port.T)) / max(z_max, 1.0e-30))

    fields_payload: dict[str, Any] | None = None
    if j_elem_mag_all is not None:
        pad_x = max(0.2 * span_x, 0.25 * min_w)
        pad_z = max(0.2 * span_z, 0.25 * min_t)
        roi_x0 = (min(x_all) - pad_x) * 1.0e3
        roi_x1 = (max(x_all) + pad_x) * 1.0e3
        roi_z0 = (min(z_all) - pad_z) * 1.0e3
        roi_z1 = (max(z_all) + pad_z) * 1.0e3
        x_mm = x_grid * 1.0e3
        z_mm = z_grid * 1.0e3
        ix_lo = max(0, int(np.searchsorted(x_mm, roi_x0, side="left")) - 1)
        ix_hi = min(nx - 1, int(np.searchsorted(x_mm, roi_x1, side="right")))
        iz_lo = max(0, int(np.searchsorted(z_mm, roi_z0, side="left")) - 1)
        iz_hi = min(nz - 1, int(np.searchsorted(z_mm, roi_z1, side="right")))
        j_2d = j_elem_mag_all.reshape(nx - 1, nz - 1)[ix_lo:ix_hi, iz_lo:iz_hi]
        fields_payload = {
            "x_edges_mm": [round(float(v), 6) for v in x_mm[ix_lo : ix_hi + 1]],
            "z_edges_mm": [round(float(v), 6) for v in z_mm[iz_lo : iz_hi + 1]],
            "j_mag_a_per_mm2": np.round(j_2d, 6).tolist(),
            "j_max_a_per_mm2": float(np.max(j_2d)) if j_2d.size else 0.0,
        }

    out: dict[str, Any] = {
        "mesh_nodes": [int(nx), int(nz)],
        "mesh_elements": int(area.size),
        "box_half_mm": float(box_half * 1.0e3),
        "box_scale_actual": float((2.0 * box_half) / span),
        "skin_depth_um": (1.0e6 * delta_mesh) if frequency_hz > 0.0 else None,
        "port_names": port_names,
        "rdc_ohm_m": rdc_loop,
        "rac_ohm_m": rac_loop,
        "ac_to_dc_ratio": rac_loop / max(rdc_loop, 1.0e-30),
        "inductance_h_m": l_loop_h_m,
        "port_real_power_w_m": port_real_power,
        "port_reactive_power_var_m": port_reactive_power,
        "joule_power_w_m": joule_power,
        "joule_power_midpoint_w_m": joule_power_mid,
        "energy_rel_error": energy_rel_err,
        "kcl_rel_error": kcl_rel_err,
        "z_reciprocity_rel_error": z_reciprocity_err,
        "roughness": roughness_info,
        "conductors": [
            {
                **c.to_dict(),
                "rdc_ohm_m": float(rdc_cond[k]),
                "loss_w_m": float(cond_losses[k]),
                "rac_ohm_m": (
                    float(cond_losses[k] / (abs(currents_rms_a[k]) ** 2))
                    if abs(currents_rms_a[k]) > 0.0
                    else None
                ),
                "j_max_a_per_mm2": float(j_max_a_mm2[k]),
                "j_mean_a_per_mm2": float(j_mean_a_mm2[k]),
                "peak_to_mean_j": (
                    float(j_max_a_mm2[k] / j_mean_a_mm2[k])
                    if j_mean_a_mm2[k] > 0.0
                    else 1.0
                ),
            }
            for k, c in enumerate(conductors)
        ],
    }
    if include_z_matrix:
        out["z_real_ohm_m"] = z_port.real.tolist()
        out["z_imag_ohm_m"] = z_port.imag.tolist()
        out["r_matrix_ohm_m"] = z_port.real.tolist()
        out["l_matrix_h_m"] = l_mat.tolist()
    if fields_payload is not None:
        out["fields"] = fields_payload
    if elem_loss_records is not None:
        out["_elem_loss"] = elem_loss_records
    return out


def solve_2d_eddy_cross_section(
    conductors: Sequence[Conductor2D],
    *,
    frequency_hz: float,
    currents_rms_a: Sequence[complex | float] | None = None,
    temp_c: float = 25.0,
    roughness_model: str = "huray",
    roughness: str = "hvlp",
    rq_um: float | None = None,
    huray_radius_um: float | None = None,
    huray_area_ratio: float | None = None,
    cells_per_skin: float = 5.0,
    box_scale: float = 12.0,
    include_z_matrix: bool = True,
    include_fields: bool = False,
    include_elem_loss: bool = False,
    include_proximity_breakdown: bool = True,
    convergence_levels: int = 1,
    material_basis: str | None = None,
) -> dict[str, Any]:
    """Solve 2D MQS eddy-current problem for a multi-conductor cross-section."""
    if not conductors:
        raise ValueError("At least one Conductor2D is required")
    _check_non_overlapping(conductors)

    f_hz = _validate_real_nonneg(frequency_hz, "frequency_hz")
    cps = validate_positive_finite(cells_per_skin, "cells_per_skin")
    if cps < 2.0:
        raise ValueError(f"cells_per_skin must be >= 2.0, got {cps}")
    b_scale = validate_positive_finite(box_scale, "box_scale")
    if b_scale < 10.0:
        raise ValueError(f"box_scale must be >= 10.0 to avoid boundary artifacts, got {b_scale}")
    if isinstance(convergence_levels, bool) or not isinstance(convergence_levels, int):
        raise ValueError("convergence_levels must be an integer")
    if convergence_levels < 1:
        raise ValueError("convergence_levels must be >= 1")

    rho_cu = copper_resistivity(temp_c)

    if currents_rms_a is None:
        raw_currents = [complex(c.current_rms_a) for c in conductors]
        if all(abs(v) == 0.0 for v in raw_currents):
            if len(conductors) == 1:
                raw_currents = [1.0 + 0.0j]
            elif len(conductors) == 2:
                raw_currents = [1.0 + 0.0j, -1.0 + 0.0j]
            else:
                raise ValueError("Non-zero currents_rms_a must be provided for >2 conductors")
    else:
        if len(currents_rms_a) != len(conductors):
            raise ValueError(
                f"currents_rms_a length ({len(currents_rms_a)}) != conductors ({len(conductors)})"
            )
        raw_currents = []
        for idx, cur in enumerate(currents_rms_a):
            if isinstance(cur, bool) or not isinstance(cur, (int, float, complex)):
                raise ValueError(f"currents_rms_a[{idx}] must be numeric")
            cval = complex(cur)
            if not (math.isfinite(cval.real) and math.isfinite(cval.imag)):
                raise ValueError(f"currents_rms_a[{idx}] must be finite")
            raw_currents.append(cval)

    total_abs_i = sum(abs(v) for v in raw_currents)
    if total_abs_i <= 0.0:
        raise ValueError("At least one conductor must carry non-zero current")
    net_i = sum(raw_currents)
    closed_loop = abs(net_i) <= 1.0e-9 * total_abs_i
    return_closure_mode = "closed_loop" if closed_loop else "asymptotic_return_box"

    core = _solve_q1_core(
        conductors,
        frequency_hz=f_hz,
        currents_rms_a=raw_currents,
        temp_c=temp_c,
        rho_default=rho_cu,
        roughness_model=roughness_model,
        roughness=roughness,
        rq_um=rq_um,
        huray_radius_um=huray_radius_um,
        huray_area_ratio=huray_area_ratio,
        cells_per_skin=cps,
        box_scale=b_scale,
        include_z_matrix=include_z_matrix,
        include_fields=include_fields,
        include_elem_loss=include_elem_loss,
    )

    # Proximity-effect breakdown: compare coupled loss vs isolated logical-port losses.
    proximity_payload: dict[str, Any] | None = None
    if include_proximity_breakdown and len(conductors) >= 2:
        # Group conductors by logical port so multi-island return copper is kept together.
        port_order: list[str] = []
        port_conds: dict[str, list[Conductor2D]] = {}
        port_currents: dict[str, list[complex]] = {}
        for idx, cond in enumerate(conductors):
            pkey = cond.port_group if cond.port_group is not None else f"__cond_{idx}"
            if pkey not in port_conds:
                port_order.append(pkey)
                port_conds[pkey] = []
                port_currents[pkey] = []
            port_conds[pkey].append(cond)
            port_currents[pkey].append(raw_currents[idx])

        port_iso_loss: dict[str, float] = {}
        port_iso_rac: dict[str, float | None] = {}
        for pkey in port_order:
            p_cur = port_currents[pkey]
            total_p_cur = sum(p_cur)
            if abs(total_p_cur) <= 0.0 and all(abs(v) == 0.0 for v in p_cur):
                port_iso_loss[pkey] = 0.0
                port_iso_rac[pkey] = None
                continue
            iso_res = _solve_q1_core(
                port_conds[pkey],
                frequency_hz=f_hz,
                currents_rms_a=p_cur,
                temp_c=temp_c,
                rho_default=rho_cu,
                roughness_model=roughness_model,
                roughness=roughness,
                rq_um=rq_um,
                huray_radius_um=huray_radius_um,
                huray_area_ratio=huray_area_ratio,
                cells_per_skin=cps,
                box_scale=b_scale,
                include_z_matrix=False,
                include_fields=False,
            )
            port_iso_loss[pkey] = float(iso_res["joule_power_w_m"])
            port_iso_rac[pkey] = float(iso_res["rac_ohm_m"])

        iso_total = float(sum(port_iso_loss.values()))
        coupled_total = float(core["joule_power_w_m"])
        prox_excess = coupled_total - iso_total
        per_cond_prox: list[dict[str, Any]] = []
        for idx, cond in enumerate(conductors):
            pkey = cond.port_group if cond.port_group is not None else f"__cond_{idx}"
            iso_val = port_iso_loss[pkey] if cond.port_group is None else None
            c_loss = float(core["conductors"][idx]["loss_w_m"])
            per_cond_prox.append(
                {
                    "name": cond.name,
                    "role": cond.role,
                    "isolated_loss_w_m": iso_val,
                    "coupled_loss_w_m": c_loss,
                    "proximity_delta_w_m": None if iso_val is None else c_loss - iso_val,
                    "isolated_rac_ohm_m": port_iso_rac[pkey] if cond.port_group is None else None,
                }
            )
        proximity_payload = {
            "isolated_total_loss_w_m": iso_total,
            "coupled_total_loss_w_m": coupled_total,
            "proximity_excess_loss_w_m": prox_excess,
            "proximity_loss_share": prox_excess / max(coupled_total, 1.0e-30),
            "per_conductor": per_cond_prox,
        }

    # Optional multi-level nested edge-mesh convergence evaluation.
    convergence_payload: dict[str, Any] | None = None
    if convergence_levels >= 3:
        coarse_cps = max(2.0, 0.5 * cps)
        x_lvl, z_lvl = _build_mesh_for_conductors(
            conductors,
            frequency_hz=f_hz,
            rho_default=rho_cu,
            cells_per_skin=coarse_cps,
            box_scale=b_scale,
        )
        spacings = [1.0 / (coarse_cps * (2.0**lvl)) for lvl in range(convergence_levels)]
        rac_vals: list[float] = []
        l_vals: list[float] = []
        for lvl in range(convergence_levels):
            if lvl > 0:
                x_lvl = _bisect_axis(x_lvl)
                z_lvl = _bisect_axis(z_lvl)
            lvl_res = _solve_q1_core(
                conductors,
                frequency_hz=f_hz,
                currents_rms_a=raw_currents,
                temp_c=temp_c,
                rho_default=rho_cu,
                roughness_model=roughness_model,
                roughness=roughness,
                rq_um=rq_um,
                huray_radius_um=huray_radius_um,
                huray_area_ratio=huray_area_ratio,
                cells_per_skin=coarse_cps * (2.0**lvl),
                box_scale=b_scale,
                include_z_matrix=False,
                include_fields=False,
                grid_override=(x_lvl, z_lvl),
            )
            rac_vals.append(float(lvl_res["rac_ohm_m"]))
            l_vals.append(float(lvl_res["inductance_h_m"]))
        rac_conv = evaluate_refinement_series(spacings, rac_vals, expected_order=2.0)
        l_conv = evaluate_refinement_series(spacings, l_vals, expected_order=2.0)
        convergence_payload = {
            "levels": convergence_levels,
            "cells_per_skin_series": [coarse_cps * (2.0**lvl) for lvl in range(convergence_levels)],
            "rac_ohm_m": rac_conv.to_dict(),
            "inductance_h_m": l_conv.to_dict(),
        }

    # Conservation audit & provenance.
    energy_err = float(core["energy_rel_error"])
    kcl_err = float(core["kcl_rel_error"])
    audit_passed = energy_err <= 1.0e-6 and kcl_err <= 1.0e-6
    audit_notes: list[str] = []
    if not closed_loop:
        audit_notes.append(
            "Open excitation (sum I_k != 0): distant symmetric outer box (Az = 0) acts as "
            "reference return sheath; R_ac is locally valid while absolute external L "
            "depends on box size."
        )

    audit = ConservationAudit(
        checked=True,
        passed=audit_passed,
        kcl_rel_error=kcl_err,
        energy_rel_error=energy_err,
        tolerance=1.0e-6,
        notes=tuple(audit_notes),
    )

    has_custom_rho = any(c.rho_ohm_m is not None for c in conductors)
    mat_basis = material_basis or ("user_override" if has_custom_rho else "nominal_assumed")
    validity_bounds = [
        "2D magnetoquasistatic (MQS) transverse cross-section (+j*omega*t RMS phasors)",
        f"IEC 60028 copper resistivity model at T = {float(temp_c):g} C (rho = {rho_cu:.6e} Ohm*m)",
        f"Outer truncation box >= {core['box_scale_actual']:.1f}x conductor span with Az = 0",
    ]
    if closed_loop:
        validity_bounds.append("Closed current loop (sum I_k = 0); dipole far-field decay")
    else:
        validity_bounds.append(
            "Unbalanced/isolated excitation (sum I_k != 0): R_ac is locally valid; "
            "absolute external L depends on symmetric outer return box distance"
        )

    failure_conditions = [
        "Longitudinal 3D discontinuities (vias, bends, stubs, pad transitions)",
        "Displacement current / radiation when cross-section approaches wavelength "
        "(lambda <= 10 * span)",
        "Non-linear magnetic materials (mu_r != 1) or temperatures outside [-55, 250] C",
    ]
    if not closed_loop:
        failure_conditions.append(
            "Absolute external inductance L for single-conductor excitation depends "
            "logarithmically on outer return boundary"
        )

    confidence: Literal["verified", "screen_only", "unverified"]
    if not audit_passed:
        confidence = "unverified"
    elif closed_loop:
        confidence = "verified"
    else:
        confidence = "screen_only"

    provenance = PhysicsProvenance(
        model_basis="numerical",
        governing_equation="2D_MQS_Az_Eddy_Current_FEM",
        material_basis=mat_basis,
        validity_bounds=tuple(validity_bounds),
        failure_conditions=tuple(failure_conditions),
        confidence_level=confidence,
        conservation=audit,
    )

    return {
        "scope": "2d_mqs_eddy_fem",
        "frequency_hz": f_hz,
        "temp_c": float(temp_c),
        "rho_ohm_m": float(rho_cu),
        "rho_20c_ohm_m": float(CU_RHO_20C),
        "return_closure_mode": return_closure_mode,
        "closed_loop": closed_loop,
        **core,
        "proximity_breakdown": proximity_payload,
        "convergence": convergence_payload,
        "conservation": audit.to_dict(),
        "provenance": provenance.to_dict(),
    }


def _intervals_complement(
    lo: float, hi: float, holes: Sequence[tuple[float, float]], min_width: float = 1.0e-4
) -> list[tuple[float, float]]:
    """Return sorted disjoint copper intervals inside [lo, hi] outside *holes*."""
    spans: list[tuple[float, float]] = [(lo, hi)]
    for h_lo, h_hi in sorted(holes):
        next_spans: list[tuple[float, float]] = []
        for s_lo, s_hi in spans:
            if h_hi <= s_lo or h_lo >= s_hi:
                next_spans.append((s_lo, s_hi))
            else:
                if h_lo - s_lo > min_width:
                    next_spans.append((s_lo, h_lo))
                if s_hi - h_hi > min_width:
                    next_spans.append((h_hi, s_hi))
        spans = next_spans
    return [(a, b) for a, b in spans if b - a > min_width]


def board_trace_ac_study(
    board: Any,
    net: str,
    *,
    frequency_hz: float,
    current_rms_a: float = 1.0,
    temp_c: float = 25.0,
    roughness_model: str = "huray",
    roughness: str = "hvlp",
    rq_um: float | None = None,
    cells_per_skin: float = 5.0,
    include_nearby_conductors: bool = True,
    include_fields: bool = True,
    include_convergence: bool = False,
    max_nearby_victims: int = 4,
) -> dict[str, Any]:
    """Extract a PCB trace cross-section and run 2D MQS AC copper loss & proximity study."""
    from shapely.geometry import LineString

    from eprjphys.core.net_classification import is_ground_like_net, is_power_or_supply_net
    from eprjphys.solvers.impedance import _resolve_layer_transmission_geometry
    from eprjphys.solvers.xs_field_2d import extract_cross_section

    if not net or not net.strip():
        raise ValueError("net must be non-empty")
    i_rms = _validate_real_nonneg(current_rms_a, "current_rms_a")
    if i_rms <= 0.0:
        raise ValueError("current_rms_a must be > 0 for board_trace_ac_study")
    f_hz = _validate_real_nonneg(frequency_hz, "frequency_hz")
    copper_resistivity(temp_c)

    segs = board.traces_on_net(net)
    if not segs:
        raise ValueError(f"Net {net!r} has no routed trace segments")

    rep_seg = max(segs, key=lambda s: s.path_length_mm)
    total_length_mm = float(sum(s.path_length_mm for s in segs))
    geom = _resolve_layer_transmission_geometry(board, rep_seg.layer)
    xs = extract_cross_section(board, rep_seg, geom)

    extent_mm = 3.0 * geom.h_mm + rep_seg.width_mm
    t_mm = float(geom.t_mm)
    w_mm = float(rep_seg.width_mm)
    target_interval = (-0.5 * w_mm, 0.5 * w_mm)

    # Check if copper foil record exists on the signal layer.
    sig_layer_obj = next(
        (layer for layer in board.copper_layers() if layer.name == rep_seg.layer), None
    )
    has_foil_record = bool(
        sig_layer_obj is not None
        and sig_layer_obj.foil_record is not None
        and sig_layer_obj.foil_record[0] is not None
        and sig_layer_obj.foil_record[1] is not None
    )
    mat_basis = "design_verified" if (has_foil_record and not geom.inferred) else "nominal_assumed"

    conductors: list[Conductor2D] = [
        Conductor2D(
            name=f"trace:{net}",
            x_min_mm=target_interval[0],
            x_max_mm=target_interval[1],
            z_min_mm=0.0,
            z_max_mm=t_mm,
            role="signal",
            current_rms_a=i_rms,
            net=net,
            layer=rep_seg.layer,
        )
    ]
    same_layer_intervals: list[tuple[float, float]] = [target_interval]

    def _overlaps_same_layer(a: float, b: float, pad: float = 1.0e-4) -> bool:
        return any(min(b, x1) - max(a, x0) > -pad for x0, x1 in same_layer_intervals)

    # Coplanar ground/power pours from extract_cross_section.
    for idx, (a, b) in enumerate(xs.coplanar_mm):
        if b - a <= 1.0e-4 or _overlaps_same_layer(a, b):
            continue
        same_layer_intervals.append((a, b))
        conductors.append(
            Conductor2D(
                name=f"coplanar_ret:{idx}",
                x_min_mm=a,
                x_max_mm=b,
                z_min_mm=0.0,
                z_max_mm=t_mm,
                role="return",
                current_rms_a=0.0,
                net="RETURN",
                layer=rep_seg.layer,
                port_group="return",
            )
        )

    # Nearby coplanar traces intersecting the segment midpoint normal.
    if include_nearby_conductors:
        start = np.asarray(rep_seg.start_mm, dtype=float)
        end = np.asarray(rep_seg.end_mm, dtype=float)
        mid = 0.5 * (start + end)
        dx, dy = end - start
        normal = np.array([-dy, dx], dtype=float) / max(math.hypot(float(dx), float(dy)), 1.0e-12)
        cut_line = LineString([mid - normal * extent_mm, mid + normal * extent_mm])

        candidates: list[tuple[float, float, float, str, bool]] = []
        for tr in board.traces:
            if tr.layer != rep_seg.layer or tr.net == net:
                continue
            tr_line = LineString([tr.start_mm, tr.end_mm])
            if not tr_line.intersects(cut_line):
                continue
            hit = tr_line.intersection(cut_line)
            if hit.geom_type != "Point":
                continue
            off = float((np.array([hit.x, hit.y], dtype=float) - mid) @ normal)
            half_w = 0.5 * float(tr.width_mm)
            a, b = off - half_w, off + half_w
            is_ref = (
                is_ground_like_net(tr.net)
                or is_power_or_supply_net(tr.net)
                or (
                    tr.net in board.nets
                    and (board.nets[tr.net].is_ground or board.nets[tr.net].is_power)
                )
            )
            candidates.append((abs(off), a, b, tr.net, is_ref))

        candidates.sort(key=lambda item: item[0])
        victims_added = 0
        for _, a, b, nb_net, is_ref in candidates:
            if b - a <= 1.0e-4 or _overlaps_same_layer(a, b):
                continue
            if not is_ref and victims_added >= max_nearby_victims:
                continue
            same_layer_intervals.append((a, b))
            if is_ref:
                conductors.append(
                    Conductor2D(
                        name=f"coplanar_trace_ret:{nb_net}:{len(conductors)}",
                        x_min_mm=a,
                        x_max_mm=b,
                        z_min_mm=0.0,
                        z_max_mm=t_mm,
                        role="return",
                        current_rms_a=0.0,
                        net=nb_net,
                        layer=rep_seg.layer,
                        port_group="return",
                    )
                )
            else:
                victims_added += 1
                conductors.append(
                    Conductor2D(
                        name=f"neighbor:{nb_net}:{victims_added}",
                        x_min_mm=a,
                        x_max_mm=b,
                        z_min_mm=0.0,
                        z_max_mm=t_mm,
                        role="victim",
                        current_rms_a=0.0,
                        net=nb_net,
                        layer=rep_seg.layer,
                    )
                )

    # Lower & upper reference plane copper islands.
    copper_by_name = {layer.name: layer for layer in board.copper_layers()}
    refs = geom.reference_layers
    if refs and not xs.absent_lower_reference:
        ref_layer = copper_by_name.get(refs[0])
        ref_t_mm = (
            ref_layer.thickness_m * 1.0e3
            if (ref_layer and ref_layer.thickness_m > 0)
            else t_mm
        )
        plane_islands = _intervals_complement(-extent_mm, extent_mm, xs.slots_mm)
        for idx, (a, b) in enumerate(plane_islands):
            conductors.append(
                Conductor2D(
                    name=f"ref_lower:{refs[0]}:{idx}",
                    x_min_mm=a,
                    x_max_mm=b,
                    z_min_mm=-xs.h_mm - ref_t_mm,
                    z_max_mm=-xs.h_mm,
                    role="return",
                    current_rms_a=0.0,
                    net="RETURN",
                    layer=refs[0],
                    port_group="return",
                )
            )
    if len(refs) > 1 and xs.upper_h_mm and not xs.absent_upper_reference:
        ref_layer = copper_by_name.get(refs[1])
        ref_t_mm = (
            ref_layer.thickness_m * 1.0e3
            if (ref_layer and ref_layer.thickness_m > 0)
            else t_mm
        )
        upper_islands = _intervals_complement(-extent_mm, extent_mm, xs.upper_slots_mm)
        for idx, (a, b) in enumerate(upper_islands):
            conductors.append(
                Conductor2D(
                    name=f"ref_upper:{refs[1]}:{idx}",
                    x_min_mm=a,
                    x_max_mm=b,
                    z_min_mm=t_mm + xs.upper_h_mm,
                    z_max_mm=t_mm + xs.upper_h_mm + ref_t_mm,
                    role="return",
                    current_rms_a=0.0,
                    net="RETURN",
                    layer=refs[1],
                    port_group="return",
                )
            )

    has_return = any(c.role == "return" for c in conductors)
    currents = [i_rms if i == 0 else 0.0 for i in range(len(conductors))]
    if has_return:
        first_ret = next(i for i, c in enumerate(conductors) if c.role == "return")
        currents[first_ret] = -i_rms

    # Group into logical ports: signal (0), optional return (1), optional individual victims.
    res = solve_2d_eddy_cross_section(
        conductors,
        frequency_hz=f_hz,
        currents_rms_a=currents,
        temp_c=temp_c,
        roughness_model=roughness_model,
        roughness=roughness,
        rq_um=rq_um,
        cells_per_skin=cells_per_skin,
        include_z_matrix=True,
        include_fields=include_fields,
        include_proximity_breakdown=True,
        convergence_levels=3 if include_convergence else 1,
        material_basis=mat_basis,
    )

    # Also compute 20 C baseline comparison at the same frequency for thermal sensitivity.
    temp_baseline = None
    if abs(float(temp_c) - 20.0) > 1.0e-6:
        base_res = solve_2d_eddy_cross_section(
            conductors,
            frequency_hz=f_hz,
            currents_rms_a=currents,
            temp_c=20.0,
            roughness_model=roughness_model,
            roughness=roughness,
            rq_um=rq_um,
            cells_per_skin=cells_per_skin,
            include_z_matrix=False,
            include_fields=False,
            include_proximity_breakdown=False,
            convergence_levels=1,
            material_basis=mat_basis,
        )
        temp_baseline = {
            "baseline_temp_c": 20.0,
            "baseline_rac_ohm_m": float(base_res["rac_ohm_m"]),
            "temp_rac_delta_pct": (
                (float(res["rac_ohm_m"]) - float(base_res["rac_ohm_m"]))
                / max(float(base_res["rac_ohm_m"]), 1.0e-30)
                * 100.0
            ),
        }

    length_m = total_length_mm * 1.0e-3
    sig_cond = res["conductors"][0]
    return_loss_w_m = float(
        sum(c["loss_w_m"] for c in res["conductors"] if c["role"] == "return")
    )
    victim_loss_w_m = float(
        sum(c["loss_w_m"] for c in res["conductors"] if c["role"] == "victim")
    )

    return {
        **res,
        "net": net,
        "layer": rep_seg.layer,
        "trace_width_mm": w_mm,
        "copper_thickness_mm": t_mm,
        "dielectric_h_mm": float(xs.h_mm),
        "total_length_mm": total_length_mm,
        "segment_count": len(segs),
        "has_explicit_return": has_return,
        "nearby_victim_count": sum(1 for c in conductors if c.role == "victim"),
        "return_copper_count": sum(1 for c in conductors if c.role == "return"),
        "trace_rdc_ohm_m": float(sig_cond["rdc_ohm_m"]),
        "trace_rac_ohm_m": float(sig_cond["loss_w_m"] / (i_rms * i_rms)),
        "trace_loss_w_m": float(sig_cond["loss_w_m"]),
        "return_loss_w_m": return_loss_w_m,
        "victim_eddy_loss_w_m": victim_loss_w_m,
        "net_rdc_total_ohm": float(sig_cond["rdc_ohm_m"] * length_m),
        "net_loop_rac_total_ohm": float(res["rac_ohm_m"] * length_m),
        "net_loop_loss_total_w": float(res["joule_power_w_m"] * length_m),
        "temperature_comparison": temp_baseline,
        "stackup_inferred": bool(geom.inferred),
    }


# ---------------------------------------------------------------------------
# 2D AC Electro-Thermal Coupled Loss Solver
# ---------------------------------------------------------------------------


def _build_thermal_axis(
    breaks_mm: Sequence[float],
    lo_mm: float,
    hi_mm: float,
    *,
    max_step_mm: float = 0.5,
    min_subdiv: int = 1,
) -> np.ndarray:
    """Build a strictly ascending 1D thermal mesh aligned to conductor boundaries."""
    pts = sorted({float(lo_mm), float(hi_mm), *[float(b) for b in breaks_mm]})
    out: list[float] = [pts[0]]
    for a, b in zip(pts[:-1], pts[1:], strict=True):
        span = b - a
        if span <= 1.0e-9:
            continue
        n_sub = max(min_subdiv, int(math.ceil(span / max_step_mm)))
        n_sub = min(n_sub, 24)
        for s in range(1, n_sub + 1):
            out.append(a + span * (s / n_sub))
    return np.asarray(out, dtype=float)


def _overlap_weights_1d(
    src_lo: np.ndarray,
    src_hi: np.ndarray,
    dst_edges: np.ndarray,
) -> np.ndarray:
    """Return exact interval overlap matrix of shape (n_src, n_dst) normalized per source."""
    dst_lo = dst_edges[:-1][None, :]
    dst_hi = dst_edges[1:][None, :]
    ov = np.maximum(
        0.0,
        np.minimum(src_hi[:, None], dst_hi) - np.maximum(src_lo[:, None], dst_lo),
    )
    row_sum = ov.sum(axis=1, keepdims=True)
    return np.divide(ov, row_sum, out=np.zeros_like(ov), where=row_sum > 0.0)


def _solve_thermal_2d_cross_section(
    conductors: Sequence[Conductor2D],
    cond_losses_w_m: Sequence[float],
    cond_temps_c: Sequence[float],
    *,
    ambient_c: float,
    h_top_w_m2k: float,
    h_bot_w_m2k: float,
    k_diel_xy: float,
    k_diel_z: float,
    z_bot_mm: float,
    z_top_mm: float,
    lateral_margin_mm: float,
    emissivity: float,
    include_radiation: bool,
    rad_guess_top_c: np.ndarray | None = None,
    rad_guess_bot_c: np.ndarray | None = None,
    cond_elem_losses: Sequence[dict[str, np.ndarray] | None] | None = None,
    dielectric_loss_w_m: float = 0.0,
    dielectric_loss_box_mm: tuple[float, float, float, float] | None = None,
) -> tuple[
    np.ndarray,
    list[float],
    float,
    float,
    float,
    np.ndarray,
    np.ndarray,
    np.ndarray,
    np.ndarray,
    np.ndarray,
    str,
]:
    """Solve 2D Q1 orthotropic thermal FEM on PCB cross-section (units: W/m, K, m)."""
    from eprjphys.solvers.thermal_25d import linearized_radiation_h

    x_lo = min(c.x_min_mm for c in conductors) - lateral_margin_mm
    x_hi = max(c.x_max_mm for c in conductors) + lateral_margin_mm
    x_breaks = [v for c in conductors for v in (c.x_min_mm, c.x_max_mm)]
    z_breaks = [v for c in conductors for v in (c.z_min_mm, c.z_max_mm)]

    x_mm = _build_thermal_axis(x_breaks, x_lo, x_hi, max_step_mm=0.5, min_subdiv=1)
    z_mm = _build_thermal_axis(z_breaks, z_bot_mm, z_top_mm, max_step_mm=0.25, min_subdiv=1)
    nx_e = len(x_mm) - 1
    nz_e = len(z_mm) - 1
    nx_n = len(x_mm)
    nz_n = len(z_mm)
    n_nodes = nx_n * nz_n

    x_m = x_mm * 1.0e-3
    z_m = z_mm * 1.0e-3
    dx = np.diff(x_m)
    dz = np.diff(z_m)
    xc_mm = 0.5 * (x_mm[:-1] + x_mm[1:])
    zc_mm = 0.5 * (z_mm[:-1] + z_mm[1:])

    # Assign element material tags (-1 = dielectric, k >= 0 = conductor index).
    elem_cond = np.full((nz_e, nx_e), -1, dtype=int)
    for k, c in enumerate(conductors):
        mx = (xc_mm >= c.x_min_mm - 1.0e-9) & (xc_mm <= c.x_max_mm + 1.0e-9)
        mz = (zc_mm >= c.z_min_mm - 1.0e-9) & (zc_mm <= c.z_max_mm + 1.0e-9)
        elem_cond[np.ix_(mz, mx)] = k

    # Element connectivities: (0,0), (1,0), (0,1), (1,1) matching _Q1_KX_REF/_Q1_KZ_REF.
    ix = np.arange(nx_e, dtype=int)
    iz = np.arange(nz_e, dtype=int)
    ig, kg = np.meshgrid(ix, iz)
    n00 = (kg * nx_n + ig).ravel()
    n10 = n00 + 1
    n01 = n00 + nx_n
    n11 = n01 + 1
    conn = np.column_stack((n00, n10, n01, n11))

    dx_e = np.broadcast_to(dx[None, :], (nz_e, nx_e)).ravel()
    dz_e = np.broadcast_to(dz[:, None], (nz_e, nx_e)).ravel()
    area_e = dx_e * dz_e
    ec_flat = elem_cond.ravel()

    k_xy = np.full(nx_e * nz_e, float(k_diel_xy), dtype=float)
    k_z = np.full(nx_e * nz_e, float(k_diel_z), dtype=float)
    rhs = np.zeros(n_nodes, dtype=float)
    used_nonuniform = False
    for k, loss_w_m in enumerate(cond_losses_w_m):
        mask = ec_flat == k
        if not np.any(mask):
            continue
        k_cu = copper_thermal_conductivity(float(cond_temps_c[k]), strict_domain=False)
        k_xy[mask] = k_cu
        k_z[mask] = k_cu
        rec = (
            cond_elem_losses[k]
            if (cond_elem_losses is not None and k < len(cond_elem_losses))
            else None
        )
        if rec is not None and loss_w_m != 0.0 and rec["q_w_m"].size > 0:
            # Conservative overlap projection from MQS elements to thermal elements of conductor k.
            ix_k = np.flatnonzero(
                (xc_mm >= conductors[k].x_min_mm - 1.0e-9)
                & (xc_mm <= conductors[k].x_max_mm + 1.0e-9)
            )
            iz_k = np.flatnonzero(
                (zc_mm >= conductors[k].z_min_mm - 1.0e-9)
                & (zc_mm <= conductors[k].z_max_mm + 1.0e-9)
            )
            if ix_k.size > 0 and iz_k.size > 0:
                x_edges_k = np.concatenate(([x_mm[ix_k[0]]], x_mm[ix_k + 1]))
                z_edges_k = np.concatenate(([z_mm[iz_k[0]]], z_mm[iz_k + 1]))
                wx = _overlap_weights_1d(rec["x0_mm"], rec["x1_mm"], x_edges_k)
                wz = _overlap_weights_1d(rec["z0_mm"], rec["z1_mm"], z_edges_k)
                q_src = np.asarray(rec["q_w_m"], dtype=float)
                # Tensor product accumulated per source onto (iz_local, ix_local)
                q_dst = wz.T @ (q_src[:, None] * wx)
                q_tot = float(np.sum(q_dst))
                if q_tot > 0.0:
                    q_dst = q_dst * (float(loss_w_m) / q_tot)
                    iz_grid, ix_grid = np.meshgrid(iz_k, ix_k, indexing="ij")
                    dst_flat = (iz_grid * nx_e + ix_grid).ravel()
                    np.add.at(rhs, conn[dst_flat], (q_dst.ravel() / 4.0)[:, None])
                    used_nonuniform = True
                    continue
        a_tot = float(np.sum(area_e[mask]))
        if a_tot > 0.0 and loss_w_m != 0.0:
            q_elem = float(loss_w_m) * (area_e[mask] / a_tot)
            np.add.at(rhs, conn[mask], (q_elem / 4.0)[:, None])

    if dielectric_loss_w_m > 0.0:
        diel_mask = ec_flat == -1
        if dielectric_loss_box_mm is not None and np.any(diel_mask):
            bx0, bx1, bz0, bz1 = dielectric_loss_box_mm
            xc_e = np.broadcast_to(xc_mm[None, :], (nz_e, nx_e)).ravel()
            zc_e = np.broadcast_to(zc_mm[:, None], (nz_e, nx_e)).ravel()
            boxed = (
                diel_mask
                & (xc_e >= bx0 - 1.0e-9)
                & (xc_e <= bx1 + 1.0e-9)
                & (zc_e >= bz0 - 1.0e-9)
                & (zc_e <= bz1 + 1.0e-9)
            )
            if np.any(boxed):
                diel_mask = boxed
        a_diel = float(np.sum(area_e[diel_mask]))
        if a_diel > 0.0:
            q_diel = float(dielectric_loss_w_m) * (area_e[diel_mask] / a_diel)
            np.add.at(rhs, conn[diel_mask], (q_diel / 4.0)[:, None])

    ke = (
        (k_xy * dz_e / dx_e)[:, None, None] * _Q1_KX_REF[None, :, :]
        + (k_z * dx_e / dz_e)[:, None, None] * _Q1_KZ_REF[None, :, :]
    )
    k_mat = sparse.coo_matrix(
        (ke.ravel(), (np.repeat(conn, 4), np.tile(conn, (1, 4)).ravel())),
        shape=(n_nodes, n_nodes),
    ).tocsr()

    # Boundary segment lengths along top (z=z_top) and bottom (z=z_bot).
    seg_len = np.zeros(nx_n, dtype=float)
    seg_len[:-1] += 0.5 * dx
    seg_len[1:] += 0.5 * dx
    bot_nodes = np.arange(nx_n, dtype=int)
    top_nodes = (nz_n - 1) * nx_n + np.arange(nx_n, dtype=int)

    t_top_s = (
        rad_guess_top_c.copy()
        if (rad_guess_top_c is not None and rad_guess_top_c.shape == (nx_n,))
        else np.full(nx_n, float(ambient_c), dtype=float)
    )
    t_bot_s = (
        rad_guess_bot_c.copy()
        if (rad_guess_bot_c is not None and rad_guess_bot_c.shape == (nx_n,))
        else np.full(nx_n, float(ambient_c), dtype=float)
    )

    n_rad = 10 if (include_radiation and emissivity > 0.0) else 1
    rise_vec = np.zeros(n_nodes, dtype=float)
    g_amb = np.zeros(n_nodes, dtype=float)
    for _r in range(n_rad):
        h_rt = (
            linearized_radiation_h(t_top_s, ambient_c, emissivity)
            if (include_radiation and emissivity > 0.0)
            else 0.0
        )
        h_rb = (
            linearized_radiation_h(t_bot_s, ambient_c, emissivity)
            if (include_radiation and emissivity > 0.0)
            else 0.0
        )
        g_amb.fill(0.0)
        g_amb[top_nodes] = (h_top_w_m2k + h_rt) * seg_len
        g_amb[bot_nodes] = (h_bot_w_m2k + h_rb) * seg_len
        a_mat = k_mat.copy()
        a_mat.setdiag(a_mat.diagonal() + g_amb)
        rise_vec = splu(a_mat.tocsc()).solve(rhs)
        new_top = float(ambient_c) + rise_vec[top_nodes]
        new_bot = float(ambient_c) + rise_vec[bot_nodes]
        max_surf_dt = max(
            float(np.max(np.abs(new_top - t_top_s))),
            float(np.max(np.abs(new_bot - t_bot_s))),
        )
        if max_surf_dt <= 1.0e-3:
            t_top_s, t_bot_s = new_top, new_bot
            break
        t_top_s, t_bot_s = new_top, new_bot

    t_nodes = float(ambient_c) + rise_vec
    t_elem = t_nodes[conn].mean(axis=1)
    cond_means: list[float] = []
    for k in range(len(conductors)):
        mask = ec_flat == k
        if np.any(mask):
            w = area_e[mask]
            cond_means.append(float(np.sum(t_elem[mask] * w) / np.sum(w)))
        else:
            cond_means.append(float(ambient_c))

    p_in = float(np.sum(rhs))
    q_out = float(np.sum(g_amb * rise_vec))
    bal_rel = abs(q_out - p_in) / max(p_in, 1.0e-18)
    peak_c = float(np.max(t_nodes))
    proj_mode = "nonuniform_overlap" if used_nonuniform else "uniform_area"
    return (
        t_nodes,
        cond_means,
        peak_c,
        bal_rel,
        p_in,
        t_top_s,
        t_bot_s,
        x_mm,
        z_mm,
        t_elem.reshape(nz_e, nx_e).T,
        proj_mode,
    )


def _estimate_dielectric_loss(
    conductors: Sequence[Conductor2D],
    *,
    frequency_hz: float,
    v_rms_v: float,
    er: float,
    tan_delta: float,
    dielectric_cap_f_m: float | None = None,
) -> tuple[float, tuple[float, float, float, float] | None]:
    """Estimate per-unit-length dielectric loss P_d = 2*pi*f*C'*tan_delta*V_rms^2."""
    if frequency_hz <= 0.0 or v_rms_v <= 0.0 or tan_delta <= 0.0:
        return 0.0, None
    eps0 = 8.8541878128e-12
    sig = next((c for c in conductors if c.role == "signal"), conductors[0])
    rets = [c for c in conductors if c.role == "return"]
    box: tuple[float, float, float, float] | None = None
    c_f_m = (
        float(dielectric_cap_f_m)
        if (dielectric_cap_f_m is not None and dielectric_cap_f_m > 0.0)
        else 0.0
    )
    if rets:
        def _vgap(r: Conductor2D) -> float:
            return max(sig.z_min_mm - r.z_max_mm, r.z_min_mm - sig.z_max_mm, 0.0)
        nearest = min(rets, key=_vgap)
        gap_mm = _vgap(nearest)
        if gap_mm > 1.0e-6:
            z0 = min(sig.z_max_mm, nearest.z_max_mm)
            z1 = max(sig.z_min_mm, nearest.z_min_mm)
            x0 = max(nearest.x_min_mm, sig.x_min_mm - 2.0 * gap_mm)
            x1 = min(nearest.x_max_mm, sig.x_max_mm + 2.0 * gap_mm)
            if x1 > x0 and z1 > z0:
                box = (x0, x1, z0, z1)
            if c_f_m <= 0.0:
                ratio = max(sig.width_mm / gap_mm, 1.0e-3)
                c_f_m = eps0 * float(er) * (ratio + 1.393 + 0.667 * math.log(ratio + 1.444))
    if c_f_m <= 0.0:
        return 0.0, box
    p_diel = 2.0 * math.pi * float(frequency_hz) * c_f_m * float(tan_delta) * (float(v_rms_v) ** 2)
    return float(p_diel), box


def solve_ac_electrothermal_2d(
    conductors: Sequence[Conductor2D],
    *,
    frequency_hz: float,
    currents_rms_a: Sequence[float] | None = None,
    ambient_c: float = 25.0,
    h_top_w_m2k: float = 10.0,
    h_bot_w_m2k: float = 10.0,
    k_diel_xy: float = FR4_K_XY,
    k_diel_z: float = FR4_K_Z,
    board_thickness_mm: float | None = None,
    lateral_margin_mm: float = 6.0,
    emissivity: float = 0.85,
    include_radiation: bool = True,
    roughness_model: str = "huray",
    roughness: str = "hvlp",
    rq_um: float | None = None,
    cells_per_skin: float = 5.0,
    max_iter: int = 15,
    tol_c: float = 0.05,
    max_delta_t_limit_k: float = 30.0,
    nonuniform_loss_projection: bool = True,
    include_dielectric_loss: bool = False,
    v_rms_v: float | None = None,
    er: float = 4.2,
    tan_delta: float = 0.0,
    dielectric_cap_f_m: float | None = None,
    include_thermal_field: bool = False,
) -> dict[str, Any]:
    """Self-consistently couple 2D MQS eddy-current loss with 2D orthotropic PCB thermal FEM."""
    if not conductors:
        raise ValueError("conductors must be non-empty")
    validate_positive_finite(h_top_w_m2k, "h_top_w_m2k")
    validate_positive_finite(h_bot_w_m2k, "h_bot_w_m2k")
    validate_positive_finite(k_diel_xy, "k_diel_xy")
    validate_positive_finite(k_diel_z, "k_diel_z")
    if not math.isfinite(float(lateral_margin_mm)) or float(lateral_margin_mm) < 0.0:
        raise ValueError(f"lateral_margin_mm must be finite and >= 0, got {lateral_margin_mm}")
    validate_positive_finite(max_delta_t_limit_k, "max_delta_t_limit_k")
    validate_positive_finite(er, "er")
    if not math.isfinite(float(tan_delta)) or float(tan_delta) < 0.0:
        raise ValueError(f"tan_delta must be finite and >= 0, got {tan_delta}")
    if v_rms_v is not None and (not math.isfinite(float(v_rms_v)) or float(v_rms_v) < 0.0):
        raise ValueError(f"v_rms_v must be finite and >= 0, got {v_rms_v}")
    if not (CU_MIN_TEMP_C <= float(ambient_c) < CU_MAX_TEMP_C):
        raise ValueError(f"ambient_c must be in [{CU_MIN_TEMP_C}, {CU_MAX_TEMP_C}) C")

    z_min_c = min(c.z_min_mm for c in conductors)
    z_max_c = max(c.z_max_mm for c in conductors)
    z_top_mm = z_max_c
    if board_thickness_mm is not None and board_thickness_mm > (z_max_c - z_min_c):
        z_bot_mm = z_top_mm - float(board_thickness_mm)
    else:
        z_bot_mm = z_min_c

    diel_loss_w_m = 0.0
    diel_box_mm: tuple[float, float, float, float] | None = None
    if include_dielectric_loss and v_rms_v is not None:
        diel_loss_w_m, diel_box_mm = _estimate_dielectric_loss(
            conductors,
            frequency_hz=float(frequency_hz),
            v_rms_v=float(v_rms_v),
            er=float(er),
            tan_delta=float(tan_delta),
            dielectric_cap_f_m=dielectric_cap_f_m,
        )

    n_cond = len(conductors)
    cond_temps = [float(ambient_c)] * n_cond

    def _run_mqs(temps: Sequence[float]) -> dict[str, Any]:
        updated = [
            replace(
                c,
                rho_ohm_m=(
                    c.rho_ohm_m
                    if c.rho_ohm_m is not None
                    else copper_resistivity(float(temps[k]))
                ),
            )
            for k, c in enumerate(conductors)
        ]
        return solve_2d_eddy_cross_section(
            updated,
            frequency_hz=frequency_hz,
            currents_rms_a=currents_rms_a,
            temp_c=float(ambient_c),
            roughness_model=roughness_model,
            roughness=roughness,
            rq_um=rq_um,
            cells_per_skin=cells_per_skin,
            include_z_matrix=False,
            include_fields=False,
            include_elem_loss=bool(nonuniform_loss_projection),
            include_proximity_breakdown=False,
            convergence_levels=1,
        )

    cold_res = _run_mqs(cond_temps)
    cold_rac = float(cold_res["rac_ohm_m"])
    cold_loss = float(cold_res["joule_power_w_m"])

    cur_mqs = cold_res
    converged = False
    iters = 0
    peak_c = float(ambient_c)
    bal_rel = 0.0
    t_top_s: np.ndarray | None = None
    t_bot_s: np.ndarray | None = None
    last_x_mm: np.ndarray | None = None
    last_z_mm: np.ndarray | None = None
    last_t_grid: np.ndarray | None = None
    proj_mode = "uniform_area"
    trace: list[dict[str, float | int]] = []

    for it in range(1, max_iter + 1):
        iters = it
        losses = [float(c["loss_w_m"]) for c in cur_mqs["conductors"]]
        elem_losses = cur_mqs.get("_elem_loss") if nonuniform_loss_projection else None
        (
            _t_nodes,
            new_temps,
            peak_c,
            bal_rel,
            _p_in,
            t_top_s,
            t_bot_s,
            last_x_mm,
            last_z_mm,
            last_t_grid,
            proj_mode,
        ) = _solve_thermal_2d_cross_section(
            conductors,
            losses,
            cond_temps,
            ambient_c=float(ambient_c),
            h_top_w_m2k=float(h_top_w_m2k),
            h_bot_w_m2k=float(h_bot_w_m2k),
            k_diel_xy=float(k_diel_xy),
            k_diel_z=float(k_diel_z),
            z_bot_mm=z_bot_mm,
            z_top_mm=z_top_mm,
            lateral_margin_mm=float(lateral_margin_mm),
            emissivity=float(emissivity),
            include_radiation=bool(include_radiation),
            rad_guess_top_c=t_top_s,
            rad_guess_bot_c=t_bot_s,
            cond_elem_losses=elem_losses,
            dielectric_loss_w_m=diel_loss_w_m,
            dielectric_loss_box_mm=diel_box_mm,
        )
        if peak_c > CU_MAX_TEMP_C or min(new_temps) < CU_MIN_TEMP_C:
            raise ValueError(
                f"2D AC self-heating temperature {peak_c:.2f} C outside IEC 60028 domain "
                f"[{CU_MIN_TEMP_C}, {CU_MAX_TEMP_C}] C"
            )
        max_dt = max(abs(a - b) for a, b in zip(new_temps, cond_temps, strict=True))
        cond_temps = new_temps
        trace.append(
            {
                "iter": it,
                "peak_temp_c": float(peak_c),
                "max_dt_k": float(max_dt),
                "rac_ohm_m": float(cur_mqs["rac_ohm_m"]),
                "loss_w_m": float(cur_mqs["joule_power_w_m"]),
            }
        )
        if max_dt <= tol_c:
            converged = True
            break
        cur_mqs = _run_mqs(cond_temps)

    if converged and iters > 1:
        cur_mqs = _run_mqs(cond_temps)

    hot_rac = float(cur_mqs["rac_ohm_m"])
    hot_loss = float(cur_mqs["joule_power_w_m"])
    delta_t_k = peak_c - float(ambient_c)
    sig_cur = max(
        abs(float(c.current_rms_a if currents_rms_a is None else currents_rms_a[i]))
        for i, c in enumerate(conductors)
    )
    rec_max_i = (
        float(sig_cur * math.sqrt(max_delta_t_limit_k / delta_t_k))
        if delta_t_k > 1.0e-6 and sig_cur > 0.0
        else None
    )

    thermal_field_payload: dict[str, Any] | None = None
    if (
        include_thermal_field
        and last_x_mm is not None
        and last_z_mm is not None
        and last_t_grid is not None
    ):
        thermal_field_payload = {
            "x_edges_mm": [round(float(v), 6) for v in last_x_mm],
            "z_edges_mm": [round(float(v), 6) for v in last_z_mm],
            "temp_c_grid": np.round(last_t_grid, 4).tolist(),
            "peak_temp_c": float(peak_c),
            "min_temp_c": float(np.min(last_t_grid)),
        }

    loss_proj_note = (
        "Conservative MQS-to-thermal element overlap projection"
        if proj_mode == "nonuniform_overlap"
        else "Uniform loss density across each conductor cross-section in thermal FEM"
    )
    audit = ConservationAudit(
        checked=True,
        passed=bool(converged and bal_rel < 1.0e-6 and cur_mqs["energy_rel_error"] < 1.0e-6),
        kcl_rel_error=float(cur_mqs["kcl_rel_error"]),
        energy_rel_error=max(float(cur_mqs["energy_rel_error"]), float(bal_rel)),
        tolerance=1.0e-6,
        notes=(
            f"iterations={iters}",
            f"thermal_balance_rel={bal_rel:.3e}",
            f"loss_projection={proj_mode}",
        ),
    )
    provenance = PhysicsProvenance(
        model_basis="numerical",
        governing_equation="2D_MQS_Az_Eddy_Coupled_2D_Orthotropic_Thermal_FEM",
        material_basis=cur_mqs["provenance"]["material_basis"],
        validity_bounds=(
            f"IEC 60028 copper domain [{CU_MIN_TEMP_C}, {CU_MAX_TEMP_C}] C",
            f"2D cross-section convection top={h_top_w_m2k}, bot={h_bot_w_m2k} W/(m^2*K)",
            loss_proj_note,
        ),
        failure_conditions=(
            "3D longitudinal heat spreading toward vias/pads excluded",
            "Thermal runaway beyond 250 C exceeds linear copper TCR",
        ),
        confidence_level="verified" if audit.passed and cur_mqs["closed_loop"] else "screen_only",
        conservation=audit,
    ).to_dict()

    out_et: dict[str, Any] = {
        "frequency_hz": float(frequency_hz),
        "ambient_c": float(ambient_c),
        "cold_rac_ohm_m": cold_rac,
        "hot_rac_ohm_m": hot_rac,
        "rac_increase_pct": (hot_rac - cold_rac) / max(cold_rac, 1.0e-30) * 100.0,
        "cold_loss_w_m": cold_loss,
        "hot_loss_w_m": hot_loss,
        "dielectric_loss_w_m": float(diel_loss_w_m),
        "total_loss_w_m": float(hot_loss + diel_loss_w_m),
        "loss_projection": proj_mode,
        "peak_temp_c": float(peak_c),
        "delta_t_k": float(delta_t_k),
        "max_delta_t_limit_k": float(max_delta_t_limit_k),
        "exceeds_limit": bool(delta_t_k > max_delta_t_limit_k),
        "recommended_max_current_rms_a": rec_max_i,
        "per_conductor_temps_c": [
            {"name": c.name, "role": c.role, "temp_c": float(t)}
            for c, t in zip(conductors, cond_temps, strict=True)
        ],
        "iterations": iters,
        "converged": converged,
        "iteration_trace": trace,
        "thermal_balance_rel": float(bal_rel),
        "mqs_energy_rel_error": float(cur_mqs["energy_rel_error"]),
        "closed_loop": bool(cur_mqs["closed_loop"]),
        "provenance": provenance,
    }
    if thermal_field_payload is not None:
        out_et["thermal_field"] = thermal_field_payload
    return out_et


def board_trace_ac_thermal_study(
    board: Any,
    net: str,
    *,
    frequency_hz: float,
    current_rms_a: float = 1.0,
    ambient_c: float = 25.0,
    h_top_w_m2k: float = 10.0,
    h_bot_w_m2k: float = 10.0,
    emissivity: float = 0.85,
    include_radiation: bool = True,
    roughness_model: str = "huray",
    roughness: str = "hvlp",
    rq_um: float | None = None,
    cells_per_skin: float = 5.0,
    max_delta_t_limit_k: float = 30.0,
    nonuniform_loss_projection: bool = True,
    include_dielectric_loss: bool = False,
    v_rms_v: float | None = None,
    tan_delta: float = 0.0,
    include_thermal_field: bool = False,
) -> dict[str, Any]:
    """Extract a PCB trace cross-section and run coupled 2D AC electro-thermal study."""
    from eprjphys.solvers.impedance import _resolve_layer_transmission_geometry
    from eprjphys.solvers.xs_field_2d import extract_cross_section

    base = board_trace_ac_study(
        board,
        net,
        frequency_hz=frequency_hz,
        current_rms_a=current_rms_a,
        temp_c=ambient_c,
        roughness_model=roughness_model,
        roughness=roughness,
        rq_um=rq_um,
        cells_per_skin=cells_per_skin,
        include_fields=False,
        include_convergence=False,
    )
    segs = board.traces_on_net(net)
    rep_seg = max(segs, key=lambda s: s.path_length_mm)
    geom = _resolve_layer_transmission_geometry(board, rep_seg.layer)
    xs = extract_cross_section(board, rep_seg, geom)

    conductors: list[Conductor2D] = []
    currents: list[float] = []
    for c_row in base["conductors"]:
        conductors.append(
            Conductor2D(
                name=str(c_row["name"]),
                x_min_mm=float(c_row["x_min_mm"]),
                x_max_mm=float(c_row["x_max_mm"]),
                z_min_mm=float(c_row["z_min_mm"]),
                z_max_mm=float(c_row["z_max_mm"]),
                role=c_row["role"],
                current_rms_a=float(c_row.get("target_current_rms_a", 0.0)),
                port_group="return" if c_row["role"] == "return" else None,
            )
        )
        currents.append(float(c_row.get("target_current_rms_a", 0.0)))
    # Ensure exact signal/return currents match base study.
    if not any(abs(v) > 0.0 for v in currents):
        currents[0] = float(current_rms_a)
        first_ret = next((i for i, c in enumerate(conductors) if c.role == "return"), None)
        if first_ret is not None:
            currents[first_ret] = -float(current_rms_a)

    # Read total stackup thickness if available.
    stack_t_mm = sum(layer.thickness_m for layer in board.stackup) * 1.0e3
    board_t_mm = max(stack_t_mm, float(xs.h_mm + geom.t_mm)) if stack_t_mm > 0.0 else None

    res = solve_ac_electrothermal_2d(
        conductors,
        frequency_hz=frequency_hz,
        currents_rms_a=currents,
        ambient_c=ambient_c,
        h_top_w_m2k=h_top_w_m2k,
        h_bot_w_m2k=h_bot_w_m2k,
        board_thickness_mm=board_t_mm,
        emissivity=emissivity,
        include_radiation=include_radiation,
        roughness_model=roughness_model,
        roughness=roughness,
        rq_um=rq_um,
        cells_per_skin=cells_per_skin,
        max_delta_t_limit_k=max_delta_t_limit_k,
        nonuniform_loss_projection=nonuniform_loss_projection,
        include_dielectric_loss=include_dielectric_loss,
        v_rms_v=v_rms_v,
        er=float(xs.er),
        tan_delta=tan_delta,
        include_thermal_field=include_thermal_field,
    )
    return {
        **res,
        "net": net,
        "layer": rep_seg.layer,
        "trace_width_mm": float(rep_seg.width_mm),
        "copper_thickness_mm": float(geom.t_mm),
        "total_length_mm": float(base["total_length_mm"]),
    }
