"""2D magnetoquasistatic (MQS) eddy-current FEM solver for cross-section AC copper loss.

Solves the out-of-plane magnetic vector potential Helmholtz equation

    -div((1 / mu_0) * grad(A_z)) + j * omega * sigma * A_z = sigma * E_z

over conductor interiors and surrounding dielectric/air space using conforming
triangular finite elements (scikit-fem ``ElementTriP1`` or ``ElementTriP2``)
with ``+j * omega * t`` phasor convention. Per-conductor net current constraints

    integral_{Omega_k} J_z dOmega = integral_{Omega_k} sigma_k (E_{z,k} - j*omega*A_z) dOmega = I_k

are enforced via exact Schur-complement Lagrange multipliers ``E_{z,k}`` to
extract the full complex symmetric impedance matrix ``Z(f) = R(f) + j*omega*L(f)``
with exact discrete Poynting/Joule power conservation.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Literal

import numpy as np
from scipy.sparse.linalg import splu

from eprjphys.core.accuracy_catalog import tags
from eprjphys.solvers.analytical import copper_resistivity
from eprjphys.solvers.gnd_field_assembly import skin_depth_m
from eprjphys.solvers.si_line_rlgc import (
    ROUGHNESS,
    ROUGHNESS_MODELS,
    _rms_correction,
    roughness_parameters,
)
from eprjphys.solvers.xs_field_2d import CrossSection2D

MU_0: float = 4.0e-7 * math.pi
_MM_TO_M: float = 1.0e-3
_DC_RATIO_THRESHOLD: float = 1.0e-3
_SKFEM_INSTALL_HINT: str = (
    "2D MQS AC copper loss FEM solver requires 'scikit-fem'. "
    "Install the optional FEM extra with: pip install 'eprjphys[fem]' "
    "(or uv sync --extra fem)."
)


def _import_skfem() -> tuple[Any, Any, Any, Any, Any, Any, Any, Any]:
    """Lazy-import scikit-fem primitives with an actionable install hint."""
    try:
        from skfem import (
            Basis,
            BilinearForm,
            ElementTriP1,
            ElementTriP2,
            LinearForm,
            MeshTri,
            asm,
        )
        from skfem.helpers import dot, grad
    except ImportError as exc:
        raise ImportError(_SKFEM_INSTALL_HINT) from exc
    return Basis, BilinearForm, ElementTriP1, ElementTriP2, LinearForm, MeshTri, asm, (dot, grad)


def dowell_resistance_ratio(delta_ratio: float, layers: int = 1) -> float:
    """Closed-form Dowell AC-to-DC resistance ratio ``F_R = R_ac / R_dc``.

    Parameters
    ----------
    delta_ratio:
        Dimensionless conductor thickness ``Delta = t / delta(f)`` (>= 0).
    layers:
        Number of identical full-width winding layers ``m >= 1`` carrying the
        same current direction with ``H = 0`` on one side and ``H = m*I/W`` on
        the opposite side.
    """
    if not math.isfinite(delta_ratio) or delta_ratio < 0.0:
        raise ValueError(f"delta_ratio must be finite and >= 0, got {delta_ratio!r}.")
    if isinstance(layers, bool) or not isinstance(layers, int) or layers < 1:
        raise ValueError(f"layers must be an integer >= 1, got {layers!r}.")
    if delta_ratio < 1.0e-4:
        # Series expansion: M'(d) = 1 + 4/45 * d^4, D'(d) = 1/3 * d^4
        d4 = delta_ratio**4
        return float(1.0 + (4.0 / 45.0) * d4 + ((layers * layers - 1) / 3.0) * (d4 / 3.0))
    if delta_ratio > 50.0:
        # High-frequency asymptote: M'(d) -> d, D'(d) -> 2*d
        return float(delta_ratio * (1.0 + 2.0 * (layers * layers - 1) / 3.0))
    d = float(delta_ratio)
    d2 = 2.0 * d
    m_prime = d * (math.sinh(d2) + math.sin(d2)) / (math.cosh(d2) - math.cos(d2))
    d_prime = 2.0 * d * (math.sinh(d) - math.sin(d)) / (math.cosh(d) + math.cos(d))
    return float(m_prime + ((layers * layers - 1) / 3.0) * d_prime)


@dataclass(frozen=True, slots=True)
class ConductorRect2D:
    """Single 2D cross-section conductor (rectangle or etched trapezoid) in mm."""

    x_min_mm: float
    x_max_mm: float
    z_min_mm: float
    z_max_mm: float
    name: str = ""
    undercut_mm: float = 0.0
    sigma_s_per_m: float | None = None
    current_a: complex = 0.0

    def __post_init__(self) -> None:
        for attr in ("x_min_mm", "x_max_mm", "z_min_mm", "z_max_mm", "undercut_mm"):
            val = getattr(self, attr)
            if isinstance(val, bool) or not math.isfinite(float(val)):
                raise ValueError(f"ConductorRect2D.{attr} must be finite, got {val!r}.")
        if self.x_max_mm <= self.x_min_mm:
            raise ValueError("ConductorRect2D requires x_max_mm > x_min_mm.")
        if self.z_max_mm <= self.z_min_mm:
            raise ValueError("ConductorRect2D requires z_max_mm > z_min_mm.")
        width = self.x_max_mm - self.x_min_mm
        if self.undercut_mm < 0.0 or self.undercut_mm >= 0.95 * width:
            raise ValueError(
                f"ConductorRect2D.undercut_mm must satisfy 0 <= undercut_mm < 0.95 * width "
                f"(width={width:.6g} mm, got undercut_mm={self.undercut_mm!r})."
            )
        if self.sigma_s_per_m is not None and (
            isinstance(self.sigma_s_per_m, bool)
            or not math.isfinite(self.sigma_s_per_m)
            or self.sigma_s_per_m <= 0.0
        ):
            raise ValueError("ConductorRect2D.sigma_s_per_m must be finite and > 0.")
        c_val = complex(self.current_a)
        if not (math.isfinite(c_val.real) and math.isfinite(c_val.imag)):
            raise ValueError(f"ConductorRect2D.current_a must be finite, got {self.current_a!r}.")

    @property
    def width_mm(self) -> float:
        return self.x_max_mm - self.x_min_mm

    @property
    def thickness_mm(self) -> float:
        return self.z_max_mm - self.z_min_mm

    @property
    def area_m2(self) -> float:
        """Exact geometric cross-section area in m^2 (trapezoid when undercut_mm > 0)."""
        mean_w_mm = self.width_mm - 0.5 * self.undercut_mm
        return mean_w_mm * self.thickness_mm * (_MM_TO_M * _MM_TO_M)


@dataclass(frozen=True, slots=True)
class CrossSectionACStack:
    """Multi-conductor 2D cross-section specification for MQS AC copper loss."""

    conductors: tuple[ConductorRect2D, ...]
    temp_c: float = 25.0
    roughness: str = "smooth"
    roughness_model: str = "huray"
    rq_um: float | None = None
    boundary_mode: Literal["open", "dowell_1d"] = "open"
    air_margin_factor: float = 10.0
    min_skin_layers: int = 3
    element_order: Literal[1, 2] = 2
    max_dofs: int = 60_000

    def __post_init__(self) -> None:
        if not self.conductors:
            raise ValueError("CrossSectionACStack requires at least one conductor.")
        if isinstance(self.temp_c, bool) or not math.isfinite(self.temp_c):
            raise ValueError(f"temp_c must be finite, got {self.temp_c!r}.")
        roughness_parameters(self.roughness, self.roughness_model, self.rq_um)
        if self.boundary_mode not in ("open", "dowell_1d"):
            raise ValueError(f"Unsupported boundary_mode: {self.boundary_mode!r}.")
        if not math.isfinite(self.air_margin_factor) or self.air_margin_factor < 1.0:
            raise ValueError("air_margin_factor must be finite and >= 1.0.")
        if isinstance(self.min_skin_layers, bool) or self.min_skin_layers < 1:
            raise ValueError("min_skin_layers must be an integer >= 1.")
        if self.element_order not in (1, 2):
            raise ValueError("element_order must be 1 (P1) or 2 (P2).")
        if isinstance(self.max_dofs, bool) or self.max_dofs < 100:
            raise ValueError("max_dofs must be an integer >= 100.")
        _validate_non_overlapping(self.conductors)

    def resolved_sigma(self, index: int) -> float:
        cond = self.conductors[index]
        if cond.sigma_s_per_m is not None:
            return float(cond.sigma_s_per_m)
        return 1.0 / copper_resistivity(self.temp_c)

    def resolved_names(self) -> tuple[str, ...]:
        return tuple(
            c.name if c.name else f"C{idx + 1}" for idx, c in enumerate(self.conductors)
        )


def _validate_non_overlapping(conductors: Sequence[ConductorRect2D]) -> None:
    tol = 1.0e-9
    n = len(conductors)
    for i in range(n):
        a = conductors[i]
        for j in range(i + 1, n):
            b = conductors[j]
            x_overlap = min(a.x_max_mm, b.x_max_mm) - max(a.x_min_mm, b.x_min_mm)
            z_overlap = min(a.z_max_mm, b.z_max_mm) - max(a.z_min_mm, b.z_min_mm)
            if x_overlap > tol and z_overlap > tol:
                raise ValueError(
                    f"Overlapping conductors at indices {i} and {j} in CrossSectionACStack."
                )


def _merge_intervals(
    intervals: Sequence[tuple[float, float]],
    tol: float = 1.0e-9,
) -> list[tuple[float, float]]:
    """Normalize and merge overlapping or touching 1D intervals."""
    cleaned: list[tuple[float, float]] = []
    for a, b in intervals:
        lo, hi = (float(a), float(b)) if a <= b else (float(b), float(a))
        if hi - lo > tol:
            cleaned.append((lo, hi))
    if not cleaned:
        return []
    cleaned.sort()
    merged: list[tuple[float, float]] = [cleaned[0]]
    for lo, hi in cleaned[1:]:
        prev_lo, prev_hi = merged[-1]
        if lo <= prev_hi + tol:
            merged[-1] = (prev_lo, max(prev_hi, hi))
        else:
            merged.append((lo, hi))
    return merged


def _subtract_intervals(
    base_intervals: Sequence[tuple[float, float]],
    cutouts: Sequence[tuple[float, float]],
    tol: float = 1.0e-9,
) -> list[tuple[float, float]]:
    """Subtract 1D cutout intervals from base intervals, returning disjoint positive segments."""
    segments = _merge_intervals(base_intervals, tol=tol)
    cuts = _merge_intervals(cutouts, tol=tol)
    if not segments or not cuts:
        return segments
    out: list[tuple[float, float]] = []
    for seg_lo, seg_hi in segments:
        cur_lo = seg_lo
        for cut_lo, cut_hi in cuts:
            if cut_hi <= cur_lo + tol:
                continue
            if cut_lo >= seg_hi - tol:
                break
            if cut_lo > cur_lo + tol:
                out.append((cur_lo, cut_lo))
            cur_lo = max(cur_lo, cut_hi)
            if cur_lo >= seg_hi - tol:
                break
        if seg_hi > cur_lo + tol:
            out.append((cur_lo, seg_hi))
    return out


def stack_from_cross_section_2d(
    xs: CrossSection2D,
    *,
    currents_a: Sequence[complex] | None = None,
    include_reference_planes: bool = True,
    plane_thickness_mm: float | None = None,
    plane_width_mm: float | None = None,
    temp_c: float = 25.0,
    roughness: str = "smooth",
    roughness_model: str = "huray",
    rq_um: float | None = None,
    boundary_mode: Literal["open", "dowell_1d"] = "open",
    air_margin_factor: float = 10.0,
    min_skin_layers: int = 3,
    element_order: Literal[1, 2] = 2,
    max_dofs: int = 60_000,
) -> CrossSectionACStack:
    """Convert an electrostatic ``CrossSection2D`` into a ``CrossSectionACStack``.

    When ``include_reference_planes`` is True (default), finite-thickness lower and
    upper reference planes (segmented around ``slots_mm`` / ``upper_slots_mm``) and
    coplanar ground pours (``coplanar_mm``) are emitted as return conductors with
    balanced default return currents.
    """
    raw = xs.conductors()
    n_sig = len(raw)

    if plane_thickness_mm is not None and (
        isinstance(plane_thickness_mm, bool)
        or not math.isfinite(float(plane_thickness_mm))
        or float(plane_thickness_mm) <= 0.0
    ):
        raise ValueError(
            f"plane_thickness_mm must be finite and > 0, got {plane_thickness_mm!r}."
        )
    if plane_width_mm is not None and (
        isinstance(plane_width_mm, bool)
        or not math.isfinite(float(plane_width_mm))
        or float(plane_width_mm) <= 0.0
    ):
        raise ValueError(f"plane_width_mm must be finite and > 0, got {plane_width_mm!r}.")

    sig_specs: list[tuple[float, float, float, float, str, float]] = []
    for idx, (x_lo, x_hi, z_lo) in enumerate(raw):
        t_mm = float(xs.thickness(idx))
        if t_mm <= 0.0:
            raise ValueError(f"Conductor {idx} thickness must be > 0 mm for AC loss solve.")
        sig_specs.append(
            (
                float(x_lo),
                float(x_hi),
                float(z_lo),
                float(z_lo) + t_mm,
                f"trace_{idx + 1}",
                float(xs.undercut_mm),
            )
        )

    ref_specs: list[tuple[float, float, float, float, str]] = []
    if include_reference_planes:
        t_plane = float(xs.t_mm) if plane_thickness_mm is None else float(plane_thickness_mm)
        if t_plane <= 0.0:
            raise ValueError("Reference plane thickness must be > 0 mm for AC loss solve.")

        sig_x_min = min(s[0] for s in sig_specs)
        sig_x_max = max(s[1] for s in sig_specs)
        sig_center = 0.5 * (sig_x_min + sig_x_max)
        sig_span = sig_x_max - sig_x_min
        h_ref = max(float(xs.h_mm), float(xs.upper_h_mm or 0.0), 0.05)

        if plane_width_mm is not None:
            plane_x_lo = sig_center - 0.5 * float(plane_width_mm)
            plane_x_hi = sig_center + 0.5 * float(plane_width_mm)
        else:
            margin = max(20.0 * h_ref, 6.0 * sig_span, 3.0)
            plane_x_lo = sig_x_min - margin
            plane_x_hi = sig_x_max + margin
            for slot_list in (xs.slots_mm, xs.upper_slots_mm):
                for a, b in slot_list:
                    plane_x_lo = min(plane_x_lo, min(float(a), float(b)) - h_ref)
                    plane_x_hi = max(plane_x_hi, max(float(a), float(b)) + h_ref)

        def _overlapping_signal_x(z_lo_mm: float, z_hi_mm: float) -> list[tuple[float, float]]:
            return [
                (sx0, sx1)
                for sx0, sx1, sz0, sz1, _, _ in sig_specs
                if min(z_hi_mm, sz1) - max(z_lo_mm, sz0) > 1.0e-9
            ]

        # Lower reference plane: top surface at z = -xs.h_mm
        if not xs.absent_lower_reference and float(xs.h_mm) > 0.0:
            z_hi = -float(xs.h_mm)
            z_lo = z_hi - t_plane
            cutouts = list(xs.slots_mm) + _overlapping_signal_x(z_lo, z_hi)
            segs = _subtract_intervals([(plane_x_lo, plane_x_hi)], cutouts)
            for idx, (s_lo, s_hi) in enumerate(segs):
                name = "gnd_lower" if len(segs) == 1 else f"gnd_lower_{idx + 1}"
                ref_specs.append((s_lo, s_hi, z_lo, z_hi, name))

        # Upper reference plane: bottom surface at z = xs.t_mm + xs.upper_h_mm
        if (
            xs.upper_h_mm is not None
            and float(xs.upper_h_mm) > 0.0
            and not xs.absent_upper_reference
        ):
            z_lo = float(xs.t_mm) + float(xs.upper_h_mm)
            z_hi = z_lo + t_plane
            cutouts = list(xs.upper_slots_mm) + _overlapping_signal_x(z_lo, z_hi)
            segs = _subtract_intervals([(plane_x_lo, plane_x_hi)], cutouts)
            for idx, (s_lo, s_hi) in enumerate(segs):
                name = "gnd_upper" if len(segs) == 1 else f"gnd_upper_{idx + 1}"
                ref_specs.append((s_lo, s_hi, z_lo, z_hi, name))

        # Coplanar ground pours: z in [0.0, xs.t_mm]
        if xs.coplanar_mm and float(xs.t_mm) > 0.0:
            z_lo = 0.0
            z_hi = float(xs.t_mm)
            segs = _subtract_intervals(xs.coplanar_mm, _overlapping_signal_x(z_lo, z_hi))
            for idx, (s_lo, s_hi) in enumerate(segs):
                name = f"gnd_coplanar_{idx + 1}"
                ref_specs.append((s_lo, s_hi, z_lo, z_hi, name))

    n_ref = len(ref_specs)
    n_total = n_sig + n_ref

    def _balanced_ref_currents(sig_currents: Sequence[complex]) -> tuple[complex, ...]:
        if n_ref == 0:
            return ()
        net_sig = sum(sig_currents, 0.0 + 0.0j)
        if abs(net_sig) <= 1.0e-15:
            return tuple(0.0 + 0.0j for _ in range(n_ref))
        areas = [(x1 - x0) * (z1 - z0) for x0, x1, z0, z1, _ in ref_specs]
        total_area = sum(areas)
        if total_area <= 0.0:
            return tuple(-net_sig / n_ref for _ in range(n_ref))
        return tuple(-net_sig * (a / total_area) for a in areas)

    if currents_a is None:
        if n_sig == 1:
            sig_exc: tuple[complex, ...] = (1.0 + 0.0j,)
        elif n_sig == 2:
            sig_exc = (1.0 + 0.0j, -1.0 + 0.0j)
        else:
            sig_exc = tuple(1.0 + 0.0j for _ in range(n_sig))
        exc = sig_exc + _balanced_ref_currents(sig_exc)
    else:
        if len(currents_a) == n_total:
            exc = tuple(complex(v) for v in currents_a)
        elif len(currents_a) == n_sig and n_ref > 0:
            sig_exc = tuple(complex(v) for v in currents_a)
            exc = sig_exc + _balanced_ref_currents(sig_exc)
        else:
            expected_msg = (
                f"{n_total} (or {n_sig} signal-only)" if n_ref > 0 else f"{n_sig}"
            )
            raise ValueError(
                f"Expected {expected_msg} excitation currents, got {len(currents_a)}."
            )

    conductors: list[ConductorRect2D] = []
    for idx, (x_lo, x_hi, z_lo, z_hi, name, undercut) in enumerate(sig_specs):
        conductors.append(
            ConductorRect2D(
                x_min_mm=x_lo,
                x_max_mm=x_hi,
                z_min_mm=z_lo,
                z_max_mm=z_hi,
                name=name,
                undercut_mm=undercut,
                current_a=exc[idx],
            )
        )
    for r_idx, (x_lo, x_hi, z_lo, z_hi, name) in enumerate(ref_specs):
        conductors.append(
            ConductorRect2D(
                x_min_mm=x_lo,
                x_max_mm=x_hi,
                z_min_mm=z_lo,
                z_max_mm=z_hi,
                name=name,
                undercut_mm=0.0,
                current_a=exc[n_sig + r_idx],
            )
        )
    return CrossSectionACStack(
        conductors=tuple(conductors),
        temp_c=temp_c,
        roughness=roughness,
        roughness_model=roughness_model,
        rq_um=rq_um,
        boundary_mode=boundary_mode,
        air_margin_factor=air_margin_factor,
        min_skin_layers=min_skin_layers,
        element_order=element_order,
        max_dofs=max_dofs,
    )


@dataclass(frozen=True, slots=True)
class ACLossConductorMetrics:
    """Per-conductor AC copper loss metrics at one frequency."""

    name: str
    current_a: complex
    r_dc_ohm_per_m: float
    r_ac_ohm_per_m: float
    l_eff_h_per_m: float
    f_r: float
    power_loss_w_per_m: float
    roughness_k_r: float = 0.0
    roughness_k_x: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "current_a_re": float(self.current_a.real),
            "current_a_im": float(self.current_a.imag),
            "r_dc_ohm_per_m": float(self.r_dc_ohm_per_m),
            "r_ac_ohm_per_m": float(self.r_ac_ohm_per_m),
            "l_eff_h_per_m": float(self.l_eff_h_per_m),
            "f_r": float(self.f_r),
            "power_loss_w_per_m": float(self.power_loss_w_per_m),
            "roughness_k_r": float(self.roughness_k_r),
            "roughness_k_x": float(self.roughness_k_x),
        }


@dataclass(frozen=True, slots=True)
class ACLossFieldMap:
    """2D current-density map ``J_z(x, z)`` evaluated at conductor element centroids."""

    x_mm: tuple[float, ...]
    z_mm: tuple[float, ...]
    conductor_index: tuple[int, ...]
    jz_re_a_per_m2: tuple[float, ...]
    jz_im_a_per_m2: tuple[float, ...]
    jz_mag_a_per_m2: tuple[float, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            "x_mm": list(self.x_mm),
            "z_mm": list(self.z_mm),
            "conductor_index": list(self.conductor_index),
            "jz_re_a_per_m2": list(self.jz_re_a_per_m2),
            "jz_im_a_per_m2": list(self.jz_im_a_per_m2),
            "jz_mag_a_per_m2": list(self.jz_mag_a_per_m2),
        }


@dataclass(frozen=True, slots=True)
class ACLossFrequencyResult:
    """Full MQS eddy-current solution at one frequency point."""

    frequency_hz: float
    skin_depth_m: float
    z_matrix_ohm_per_m: np.ndarray
    r_matrix_ohm_per_m: np.ndarray
    l_matrix_h_per_m: np.ndarray
    e_z_v_per_m: np.ndarray
    per_conductor: tuple[ACLossConductorMetrics, ...]
    total_r_dc_ohm_per_m: float
    total_r_ac_ohm_per_m: float
    total_f_r: float
    total_power_loss_w_per_m: float
    poynting_joule_residual: float
    reciprocity_error: float
    is_passive: bool
    min_r_eigenvalue: float
    mesh_dofs: int
    mesh_triangles: int
    roughness_k_r: float
    roughness_k_x: float
    field_jz: ACLossFieldMap | None = None
    min_dx_over_delta: float = 0.0
    skin_resolved: bool = True
    mesh_clamped: bool = False

    def to_dict(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "frequency_hz": float(self.frequency_hz),
            "skin_depth_mm": (
                None if not math.isfinite(self.skin_depth_m) else float(self.skin_depth_m * 1.0e3)
            ),
            "r_matrix_ohm_per_m": self.r_matrix_ohm_per_m.tolist(),
            "l_matrix_h_per_m": self.l_matrix_h_per_m.tolist(),
            "per_conductor": [c.to_dict() for c in self.per_conductor],
            "total_r_dc_ohm_per_m": float(self.total_r_dc_ohm_per_m),
            "total_r_ac_ohm_per_m": float(self.total_r_ac_ohm_per_m),
            "total_f_r": float(self.total_f_r),
            "total_power_loss_w_per_m": float(self.total_power_loss_w_per_m),
            "poynting_joule_residual": float(self.poynting_joule_residual),
            "reciprocity_error": float(self.reciprocity_error),
            "is_passive": bool(self.is_passive),
            "min_r_eigenvalue": float(self.min_r_eigenvalue),
            "mesh_dofs": int(self.mesh_dofs),
            "mesh_triangles": int(self.mesh_triangles),
            "roughness_k_r": float(self.roughness_k_r),
            "roughness_k_x": float(self.roughness_k_x),
            "min_dx_over_delta": float(self.min_dx_over_delta),
            "skin_resolved": bool(self.skin_resolved),
            "mesh_clamped": bool(self.mesh_clamped),
        }
        if self.field_jz is not None:
            payload["field_jz"] = self.field_jz.to_dict()
        return payload


@dataclass(frozen=True, slots=True)
class ACLossResult:
    """Multi-frequency 2D MQS AC copper loss sweep result."""

    stack: CrossSectionACStack
    frequencies: tuple[ACLossFrequencyResult, ...]
    accuracy_tags: dict[str, Any]

    def to_dict(self) -> dict[str, Any]:
        names = self.stack.resolved_names()
        cond_list = []
        for idx, c in enumerate(self.stack.conductors):
            sigma = self.stack.resolved_sigma(idx)
            r_dc = 1.0 / (sigma * c.area_m2)
            cond_list.append(
                {
                    "name": names[idx],
                    "x_min_mm": float(c.x_min_mm),
                    "x_max_mm": float(c.x_max_mm),
                    "z_min_mm": float(c.z_min_mm),
                    "z_max_mm": float(c.z_max_mm),
                    "width_mm": float(c.width_mm),
                    "thickness_mm": float(c.thickness_mm),
                    "undercut_mm": float(c.undercut_mm),
                    "area_mm2": float(c.area_m2 * 1.0e6),
                    "sigma_s_per_m": float(sigma),
                    "r_dc_ohm_per_m": float(r_dc),
                    "current_a_re": float(complex(c.current_a).real),
                    "current_a_im": float(complex(c.current_a).imag),
                }
            )
        return {
            "solver": "xs_ac_loss_mqs_fem",
            "temp_c": float(self.stack.temp_c),
            "boundary_mode": self.stack.boundary_mode,
            "element_order": int(self.stack.element_order),
            "min_skin_layers": int(self.stack.min_skin_layers),
            "roughness": {
                "preset": self.stack.roughness,
                "model": self.stack.roughness_model,
                "rq_um": self.stack.rq_um,
            },
            "conductors": cond_list,
            "frequencies": [f.to_dict() for f in self.frequencies],
            **self.accuracy_tags,
        }


# ---------------------------------------------------------------------------
# Frequency-aware graded 1D axis and conforming 2D triangular mesh generator
# ---------------------------------------------------------------------------


def _adaptive_growth_factor(
    h_start: float,
    half_span: float,
    max_half_steps: int,
    base_growth: float,
) -> float:
    """Compute minimum geometric growth >= base_growth so max_half_steps cover half_span."""
    g_min = max(float(base_growth), 1.01)
    if max_half_steps <= 1 or h_start <= 0.0:
        return g_min
    ratio = half_span / h_start
    if ratio <= max_half_steps:
        return g_min

    def _geom_sum(g: float) -> float:
        return (g**max_half_steps - 1.0) / (g - 1.0)

    if _geom_sum(g_min) >= ratio:
        return g_min

    g_lo = g_min
    g_hi = max(2.5, g_min * 1.5)
    while g_hi < 10.0 and _geom_sum(g_hi) < ratio:
        g_hi = min(g_hi * 1.5, 10.0)
    for _ in range(24):
        g_mid = 0.5 * (g_lo + g_hi)
        if _geom_sum(g_mid) >= ratio:
            g_hi = g_mid
        else:
            g_lo = g_mid
    return g_hi


def _graded_interval(
    lo: float,
    hi: float,
    h_lo: float,
    h_hi: float,
    *,
    growth: float = 1.32,
    min_cells: int = 1,
    max_cells: int = 64,
) -> np.ndarray:
    """Generate deterministic 1D nodes on ``[lo, hi]`` with endpoint step targets.

    Prioritizes boundary cells at or below ``h_lo`` / ``h_hi`` using adaptive
    geometric growth in the interior rather than clamping endpoints to
    ``span / max_cells``.
    """
    span = hi - lo
    if span <= 1.0e-12:
        return np.array([lo, hi], dtype=float)

    max_cells = max(int(max_cells), 2)
    h_lo = min(max(float(h_lo), 1.0e-12 * span), span / max(min_cells, 1))
    h_hi = min(max(float(h_hi), 1.0e-12 * span), span / max(min_cells, 1))

    max_half_steps = max(1, (max_cells - 2) // 2)
    g_eff = _adaptive_growth_factor(min(h_lo, h_hi), 0.5 * span, max_half_steps, growth)

    # Build inward from both ends until they meet near the middle.
    left_pts = [lo]
    right_pts = [hi]
    sl = h_lo
    sr = h_hi
    x_l = lo
    x_r = hi
    while len(left_pts) + len(right_pts) < max_cells:
        rem = x_r - x_l
        if rem <= 1.25 * (sl + sr):
            break
        if sl <= sr:
            x_l = x_l + sl
            left_pts.append(x_l)
            sl = min(sl * g_eff, rem * 0.5)
        else:
            x_r = x_r - sr
            right_pts.append(x_r)
            sr = min(sr * g_eff, rem * 0.5)

    if x_r - x_l > 0.75 * max(sl, sr) and len(left_pts) + len(right_pts) < max_cells:
        left_pts.append(0.5 * (x_l + x_r))

    pts = np.array(left_pts + right_pts[::-1], dtype=float)
    if pts.size - 1 < min_cells:
        pts = np.linspace(lo, hi, min_cells + 1)
    pts[0] = lo
    pts[-1] = hi
    return pts


def _expand_outward(
    start: float,
    end: float,
    h_start: float,
    *,
    growth: float = 1.38,
    max_cells: int = 24,
) -> np.ndarray:
    """Expand geometrically from ``start`` to ``end`` (either direction)."""
    sign = 1.0 if end >= start else -1.0
    dist = abs(end - start)
    if dist <= 1.0e-12:
        return np.array([start, end], dtype=float)
    h = min(max(h_start, dist / 200.0), dist)
    offsets = [0.0]
    pos = 0.0
    step = h
    while len(offsets) < max_cells and pos + step < dist:
        pos += step
        offsets.append(pos)
        step *= growth
    # Rescale smoothly so the last point lands exactly on dist without a tiny sliver.
    if len(offsets) > 1 and (dist - offsets[-1]) < 0.35 * step:
        offsets[-1] = dist
    else:
        offsets.append(dist)
    arr = start + sign * np.asarray(offsets, dtype=float)
    if sign < 0:
        arr = arr[::-1]
    arr[0] = min(start, end)
    arr[-1] = max(start, end)
    return arr


def _dedup_sorted(values: Sequence[float], tol: float = 1.0e-9) -> list[float]:
    ordered = sorted(float(v) for v in values)
    out = [ordered[0]]
    for v in ordered[1:]:
        if v - out[-1] > tol:
            out.append(v)
    return out


def _build_axis_nodes(
    conductors: Sequence[ConductorRect2D],
    axis: Literal["x", "z"],
    delta_mm: float,
    *,
    min_skin_layers: int,
    boundary_mode: Literal["open", "dowell_1d"],
    air_margin_factor: float,
    refinement_scale: float = 1.0,
) -> np.ndarray:
    """Build deterministic frequency-aware graded 1D coordinate array (in mm)."""
    if axis == "x":
        spans = [(c.x_min_mm, c.x_max_mm) for c in conductors]
    else:
        spans = [(c.z_min_mm, c.z_max_mm) for c in conductors]

    knots = _dedup_sorted([v for lo, hi in spans for v in (lo, hi)])
    c_min, c_max = knots[0], knots[-1]
    c_span = max(c_max - c_min, 1.0e-3)

    # Target element size at copper boundaries: at least min_skin_layers inside delta.
    h_skin = (
        delta_mm / (min_skin_layers * refinement_scale)
        if math.isfinite(delta_mm) and delta_mm > 0.0
        else math.inf
    )

    def _is_metal_interval(a: float, b: float) -> bool:
        mid = 0.5 * (a + b)
        return any(lo - 1.0e-12 <= mid <= hi + 1.0e-12 for lo, hi in spans)

    pieces: list[np.ndarray] = []

    if boundary_mode == "dowell_1d" and axis == "x":
        # 1D slab: field is uniform in x; keep a compact uniform x discretization.
        n_x = max(2, int(round(3 * refinement_scale)))
        return np.linspace(c_min, c_max, n_x + 1)

    air_max_cells = max(4, int(round(18 * min(refinement_scale, 1.0))))

    # Left/bottom air region
    if boundary_mode == "dowell_1d" and axis == "z":
        # Zero-H symmetry plane directly below the lowest conductor with small buffer.
        min_t = min(hi - lo for lo, hi in spans)
        pad_lo = max(0.5 * min_t, 0.02)
        pad_hi = max(1.0 * min_t, 0.05)
        h_lo_edge = min(h_skin, min_t / max(min_skin_layers, 2))
        pieces.append(_expand_outward(c_min, c_min - pad_lo, h_lo_edge, growth=1.35, max_cells=6))
    else:
        all_dims = [max(c.width_mm, c.thickness_mm) for c in conductors]
        pad = air_margin_factor * max(c_span, max(all_dims))
        first_span = knots[1] - knots[0] if len(knots) > 1 else c_span
        h_edge_lo = min(h_skin, first_span / max(min_skin_layers, 2))
        pieces.append(
            _expand_outward(c_min, c_min - pad, h_edge_lo, growth=1.42, max_cells=air_max_cells)
        )

    # Interior intervals between conductor edges
    eff_skin_layers = max(1, int(round(min_skin_layers * min(refinement_scale, 1.0))))
    metal_max_cells = max(12, int(round(96 * refinement_scale)))
    gap_max_cells = max(6, int(round(28 * refinement_scale)))
    for a, b in zip(knots[:-1], knots[1:], strict=True):
        seg = b - a
        in_metal = _is_metal_interval(a, b)
        if in_metal:
            h_target = min(h_skin, seg / max(eff_skin_layers, 2))
            min_cells = max(eff_skin_layers, int(math.ceil(2 * refinement_scale)))
            if math.isfinite(delta_mm) and seg > 2.0 * delta_mm:
                # Ensure at least eff_skin_layers within each boundary's skin depth
                min_cells = max(min_cells, 2 * eff_skin_layers)
            pts = _graded_interval(
                a,
                b,
                h_target,
                h_target,
                growth=1.28,
                min_cells=min_cells,
                max_cells=metal_max_cells,
            )
        else:
            # Air/dielectric gap between conductors
            h_gap = min(h_skin * 1.25, seg / max(2, int(round(3 * refinement_scale))))
            pts = _graded_interval(
                a,
                b,
                h_gap,
                h_gap,
                growth=1.32,
                min_cells=max(2, int(round(2 * refinement_scale))),
                max_cells=gap_max_cells,
            )
        pieces.append(pts)

    # Right/top air region
    if boundary_mode == "dowell_1d" and axis == "z":
        min_t = min(hi - lo for lo, hi in spans)
        pad_hi = max(1.0 * min_t, 0.05)
        h_hi_edge = min(h_skin, min_t / max(min_skin_layers, 2))
        pieces.append(_expand_outward(c_max, c_max + pad_hi, h_hi_edge, growth=1.35, max_cells=8))
    else:
        all_dims = [max(c.width_mm, c.thickness_mm) for c in conductors]
        pad = air_margin_factor * max(c_span, max(all_dims))
        last_span = knots[-1] - knots[-2] if len(knots) > 1 else c_span
        h_edge_hi = min(h_skin, last_span / max(min_skin_layers, 2))
        pieces.append(
            _expand_outward(c_max, c_max + pad, h_edge_hi, growth=1.42, max_cells=air_max_cells)
        )

    merged = np.concatenate([pieces[0], *[p[1:] for p in pieces[1:]]])
    return merged


def _warp_trapezoids_mm(
    p_mm: np.ndarray,
    conductors: Sequence[ConductorRect2D],
) -> np.ndarray:
    """Apply a smooth invertible piecewise-linear x-warp for etched trapezoidal conductors.

    Preserves exact trapezoid boundary conformance (``W_top = W_bot - undercut_mm``)
    with strictly positive element Jacobians across the entire domain.
    """
    if not any(c.undercut_mm > 0.0 for c in conductors):
        return p_mm

    pts = p_mm.copy()
    x = pts[0]
    z = pts[1]
    x_dom_min = float(x.min())
    x_dom_max = float(x.max())
    z_dom_max = float(z.max())
    dx_total = np.zeros_like(x)

    for idx, c in enumerate(conductors):
        if c.undercut_mm <= 0.0:
            continue
        half_u = 0.5 * c.undercut_mm
        t = c.z_max_mm - c.z_min_mm

        # Find vertical decay distance above z_max without reaching another conductor.
        z_above = z_dom_max
        for j, other in enumerate(conductors):
            if j != idx and other.z_min_mm >= c.z_max_mm - 1.0e-9:
                z_above = min(z_above, other.z_min_mm)
        z_decay = min(t, 0.5 * max(z_above - c.z_max_mm, 0.0))

        alpha_z = np.zeros_like(z)
        in_z = (z >= c.z_min_mm - 1.0e-12) & (z <= c.z_max_mm + 1.0e-12)
        alpha_z[in_z] = np.clip((z[in_z] - c.z_min_mm) / t, 0.0, 1.0)
        if z_decay > 1.0e-12:
            above_z = (z > c.z_max_mm + 1.0e-12) & (z < c.z_max_mm + z_decay)
            alpha_z[above_z] = np.clip(1.0 - (z[above_z] - c.z_max_mm) / z_decay, 0.0, 1.0)

        # Find horizontal buffer to left/right neighbors overlapping this z-band.
        x_left_lim = x_dom_min
        x_right_lim = x_dom_max
        for j, other in enumerate(conductors):
            if j == idx:
                continue
            z_ov = min(c.z_max_mm + z_decay, other.z_max_mm) - max(c.z_min_mm, other.z_min_mm)
            if z_ov > -1.0e-9:
                if other.x_max_mm <= c.x_min_mm + 1.0e-9:
                    x_left_lim = max(x_left_lim, 0.5 * (other.x_max_mm + c.x_min_mm))
                if other.x_min_mm >= c.x_max_mm - 1.0e-9:
                    x_right_lim = min(x_right_lim, 0.5 * (c.x_max_mm + other.x_min_mm))

        # Piecewise linear x-displacement:
        #   at x_min -> +half_u, at x_max -> -half_u, decaying linearly to 0 at left/right limits.
        disp_x = np.zeros_like(x)
        in_x = (x >= c.x_min_mm - 1.0e-12) & (x <= c.x_max_mm + 1.0e-12)
        frac = (x[in_x] - c.x_min_mm) / (c.x_max_mm - c.x_min_mm)
        disp_x[in_x] = half_u * (1.0 - 2.0 * frac)

        if c.x_min_mm - x_left_lim > 1.0e-12:
            left_zone = (x > x_left_lim) & (x < c.x_min_mm - 1.0e-12)
            disp_x[left_zone] = half_u * (x[left_zone] - x_left_lim) / (c.x_min_mm - x_left_lim)

        if x_right_lim - c.x_max_mm > 1.0e-12:
            right_zone = (x > c.x_max_mm + 1.0e-12) & (x < x_right_lim)
            disp_x[right_zone] = -half_u * (x_right_lim - x[right_zone]) / (
                x_right_lim - c.x_max_mm
            )

        dx_total += alpha_z * disp_x

    pts[0] = x + dx_total
    return pts


def _boundary_dx_over_delta(
    x_mm: np.ndarray,
    z_mm: np.ndarray,
    conductors: Sequence[ConductorRect2D],
    delta_per_cond_mm: Sequence[float],
    boundary_mode: Literal["open", "dowell_1d"],
) -> float:
    """Compute worst-case conductor boundary cell size relative to local skin depth."""
    worst_ratio = 0.0
    for cond, delta_k in zip(conductors, delta_per_cond_mm, strict=True):
        if not math.isfinite(delta_k) or delta_k <= 0.0:
            continue
        face_steps: list[float] = []
        if boundary_mode != "dowell_1d":
            ix_lo = int(np.argmin(np.abs(x_mm - cond.x_min_mm)))
            ix_hi = int(np.argmin(np.abs(x_mm - cond.x_max_mm)))
            if ix_hi > ix_lo:
                face_steps.append(float(x_mm[ix_lo + 1] - x_mm[ix_lo]))
                face_steps.append(float(x_mm[ix_hi] - x_mm[ix_hi - 1]))
        iz_lo = int(np.argmin(np.abs(z_mm - cond.z_min_mm)))
        iz_hi = int(np.argmin(np.abs(z_mm - cond.z_max_mm)))
        if iz_hi > iz_lo:
            face_steps.append(float(z_mm[iz_lo + 1] - z_mm[iz_lo]))
            face_steps.append(float(z_mm[iz_hi] - z_mm[iz_hi - 1]))
        for step in face_steps:
            worst_ratio = max(worst_ratio, step / delta_k)
    return float(worst_ratio)


def _build_conforming_mesh(
    stack: CrossSectionACStack,
    delta_mm: float,
    *,
    refinement_scale: float = 1.0,
    delta_per_cond_mm: Sequence[float] | None = None,
) -> tuple[Any, np.ndarray, float, bool, bool]:
    """Construct a conforming scikit-fem ``MeshTri`` (in metres) and mesh diagnostics."""
    _, _, _, _, _, mesh_tri_cls, _, _ = _import_skfem()

    # Enforce bounded DOF guardrail by reducing refinement_scale if needed.
    scale = float(refinement_scale)
    mesh_clamped = False
    for _ in range(10):
        x_mm = _build_axis_nodes(
            stack.conductors,
            "x",
            delta_mm,
            min_skin_layers=stack.min_skin_layers,
            boundary_mode=stack.boundary_mode,
            air_margin_factor=stack.air_margin_factor,
            refinement_scale=scale,
        )
        z_mm = _build_axis_nodes(
            stack.conductors,
            "z",
            delta_mm,
            min_skin_layers=stack.min_skin_layers,
            boundary_mode=stack.boundary_mode,
            air_margin_factor=stack.air_margin_factor,
            refinement_scale=scale,
        )
        n_v = x_mm.size * z_mm.size
        est_dofs = n_v if stack.element_order == 1 else (2 * x_mm.size - 1) * (2 * z_mm.size - 1)
        if est_dofs <= stack.max_dofs:
            break
        mesh_clamped = True
        if scale <= 0.05:
            break
        scale = max(0.05, scale * math.sqrt(stack.max_dofs / est_dofs) * 0.92)

    deltas_k = (
        tuple(float(d) for d in delta_per_cond_mm)
        if delta_per_cond_mm is not None
        else tuple(float(delta_mm) for _ in stack.conductors)
    )
    min_dx_over_delta = _boundary_dx_over_delta(
        x_mm, z_mm, stack.conductors, deltas_k, stack.boundary_mode
    )
    if not math.isfinite(delta_mm) or delta_mm <= 0.0:
        min_dx_over_delta = 0.0
        skin_resolved = True
    else:
        target_ratio = 1.05 / float(stack.min_skin_layers)
        skin_resolved = min_dx_over_delta <= target_ratio

    mesh_ref = mesh_tri_cls.init_tensor(x_mm, z_mm)
    # Classify triangles on the unwarped reference grid (exact because edges are knots).
    centroids_ref = mesh_ref.p[:, mesh_ref.t].mean(axis=1)
    cx = centroids_ref[0]
    cz = centroids_ref[1]
    tri_cond = np.full(mesh_ref.t.shape[1], -1, dtype=np.int32)
    for idx, c in enumerate(stack.conductors):
        inside = (cx > c.x_min_mm) & (cx < c.x_max_mm) & (cz > c.z_min_mm) & (cz < c.z_max_mm)
        tri_cond[inside] = idx

    p_mm = _warp_trapezoids_mm(mesh_ref.p, stack.conductors)
    mesh_m = mesh_tri_cls(p_mm * _MM_TO_M, mesh_ref.t)
    return mesh_m, tri_cond, min_dx_over_delta, skin_resolved, mesh_clamped


# ---------------------------------------------------------------------------
# Surface roughness scaling (reusing si_line_rlgc.py)
# ---------------------------------------------------------------------------


def _roughness_excess_factors(
    freq_hz: float,
    rho_ohm_m: float,
    roughness: str,
    roughness_model: str,
    rq_um: float | None,
) -> tuple[float, float]:
    """Return causal ``(k_R, k_X)`` excess impedance multipliers from ``si_line_rlgc.py``."""
    radius, area = roughness_parameters(roughness, roughness_model, rq_um)
    if freq_hz <= 0.0 or radius <= 0.0:
        return 0.0, 0.0
    if roughness_model == "huray":
        assert area is not None
        s = 2.0j * math.pi * freq_hz
        u = radius * np.sqrt(s * MU_0 / rho_ohm_m)
        # In si_line_rlgc.py: delta_Z = skin * 1.5 * area * u / (1 + u), skin = (1+j)*R_s.
        factor = (1.0 + 1.0j) * 1.5 * area * u / (1.0 + u)
        return max(0.0, float(np.real(factor))), max(0.0, float(np.imag(factor)))
    ratio = radius * math.sqrt(math.pi * freq_hz * MU_0 / rho_ohm_m)
    corr = _rms_correction(ratio, roughness_model)
    return max(0.0, float(np.real(corr))), max(0.0, float(np.imag(corr)))


# ---------------------------------------------------------------------------
# Core 2D MQS FEM solver
# ---------------------------------------------------------------------------


def _dirichlet_dofs(basis: Any, boundary_mode: Literal["open", "dowell_1d"]) -> np.ndarray:
    """Return boundary DOF indices where homogeneous Dirichlet ``A_z = 0`` applies."""
    if boundary_mode == "open":
        return basis.get_dofs().all()
    # In dowell_1d mode: Neumann (dA/dn = 0) on left, right, and bottom (H = 0 wall),
    # Dirichlet (A_z = 0) on the top boundary (return wall carrying H = sum(I)/W).
    z_coords = basis.doflocs[1]
    z_top = float(z_coords.max())
    tol = max(1.0e-12, 1.0e-9 * float(z_top - z_coords.min()))
    return np.flatnonzero(np.abs(z_coords - z_top) <= tol)


def _solve_single_frequency(
    stack: CrossSectionACStack,
    freq_hz: float,
    currents: np.ndarray,
    *,
    include_fields: bool = False,
    refinement_scale: float = 1.0,
) -> ACLossFrequencyResult:
    basis_cls, bilinear_form, elem_p1, elem_p2, linear_form, _, asm, (dot, grad) = _import_skfem()

    n_cond = len(stack.conductors)
    sigmas = np.array([stack.resolved_sigma(i) for i in range(n_cond)], dtype=float)
    rhos = 1.0 / sigmas
    ref_rho = float(np.min(rhos))

    if freq_hz <= 0.0:
        delta_m = math.inf
        delta_per_cond_mm = tuple(math.inf for _ in range(n_cond))
    else:
        # Use minimum resistivity (highest conductivity) for conservative skin depth.
        delta_m = math.sqrt(ref_rho / (math.pi * freq_hz * MU_0))
        if all(c.sigma_s_per_m is None for c in stack.conductors):
            delta_m = skin_depth_m(freq_hz, stack.temp_c)
            delta_per_cond_mm = tuple(delta_m * 1.0e3 for _ in range(n_cond))
        else:
            delta_per_cond_mm = tuple(
                math.sqrt(float(rhos[k]) / (math.pi * freq_hz * MU_0)) * 1.0e3
                for k in range(n_cond)
            )

    delta_mm = delta_m * 1.0e3 if math.isfinite(delta_m) else math.inf
    max_t_m = max(c.thickness_mm * _MM_TO_M for c in stack.conductors)
    is_dc_limit = (freq_hz <= 0.0) or (max_t_m / max(delta_m, 1.0e-18) < _DC_RATIO_THRESHOLD)

    mesh, tri_cond, min_dx_over_delta, skin_resolved, mesh_clamped = _build_conforming_mesh(
        stack,
        delta_mm,
        refinement_scale=refinement_scale,
        delta_per_cond_mm=delta_per_cond_mm,
    )
    element = elem_p1() if stack.element_order == 1 else elem_p2()
    basis = basis_cls(mesh, element)
    n_dofs = int(basis.N)
    n_tris = int(mesh.t.shape[1])

    # Per-element conductivity array (0 in dielectric/air, sigma_k inside conductor k).
    tri_sigma = np.zeros(n_tris, dtype=float)
    for k in range(n_cond):
        tri_sigma[tri_cond == k] = sigmas[k]

    @bilinear_form
    def stiffness_form(u, v, w):
        return (1.0 / MU_0) * dot(grad(u), grad(v))

    @bilinear_form
    def mass_form(u, v, w):
        return w.sigma * u * v

    @linear_form
    def rhs_form(v, w):
        return w.sigma_k * v

    k_full = asm(stiffness_form, basis).tocsc()
    sigma_field = tri_sigma[:, None]
    m_full = asm(mass_form, basis, sigma=sigma_field).tocsc()

    c_full = np.zeros((n_dofs, n_cond), dtype=float)
    d_diag = np.zeros(n_cond, dtype=float)
    # Exact mesh-integrated area for each conductor (matches geometric trapezoid area).
    ones_vec = np.ones(n_dofs, dtype=float)
    for k in range(n_cond):
        mask_k = (tri_cond == k).astype(float) * sigmas[k]
        c_k = asm(rhs_form, basis, sigma_k=mask_k[:, None])
        c_full[:, k] = c_k
        d_diag[k] = float(ones_vec @ c_k)

    dirichlet = _dirichlet_dofs(basis, stack.boundary_mode)
    free_mask = np.ones(n_dofs, dtype=bool)
    free_mask[dirichlet] = False
    free = np.flatnonzero(free_mask)

    k_ff = k_full[free][:, free].tocsc()
    m_ff = m_full[free][:, free].tocsc()
    c_f = c_full[free, :]
    d_mat = np.diag(d_diag)

    omega = 2.0 * math.pi * max(float(freq_hz), 0.0)
    r_dc_vec = 1.0 / d_diag

    if is_dc_limit:
        # Smooth, non-singular DC limit via real SPD solve K_ff X_0 = C_f.
        lu_dc = splu(k_ff)
        x_dc = np.column_stack([lu_dc.solve(c_f[:, k]) for k in range(n_cond)])
        r_smooth = np.diag(r_dc_vec)
        l_smooth = np.diag(r_dc_vec) @ (c_f.T @ x_dc) @ np.diag(r_dc_vec)
        # Enforce exact numerical symmetry on L_dc.
        l_smooth = 0.5 * (l_smooth + l_smooth.T)
        z_smooth = r_smooth + 1.0j * omega * l_smooth
        e_smooth = z_smooth @ currents
        # At DC, J_z = I_k / Area_k uniformly; A_z = X_0 @ (D^-1 I) = X_0 @ (R_dc * I).
        a_free = x_dc @ (r_dc_vec * currents)
        p_joule_smooth = float(np.sum(np.abs(currents) ** 2 * r_dc_vec))
        p_poynting_smooth = float(np.real(np.vdot(e_smooth, currents)))
    else:
        a_sys = (k_ff.astype(np.complex128) + (1.0j * omega) * m_ff.astype(np.complex128)).tocsc()
        lu_ac = splu(a_sys)
        x_ac = np.column_stack(
            [lu_ac.solve(c_f[:, k].astype(np.complex128)) for k in range(n_cond)]
        )
        y_mat = d_mat.astype(np.complex128) - (1.0j * omega) * (c_f.T @ x_ac)
        z_smooth = np.linalg.inv(y_mat)
        r_smooth = np.real(z_smooth)
        l_smooth = np.imag(z_smooth) / omega
        e_smooth = z_smooth @ currents
        a_free = x_ac @ e_smooth

        # Exact discrete Joule dissipation:
        #   P_joule = integral(sigma * |E_z - j*omega*A_z|^2 dOmega)
        #           = E^H D E - j*omega E^H C^T a + j*omega a^H C E + omega^2 a^H M a
        p_joule_smooth = float(
            np.real(
                np.vdot(e_smooth, d_diag * e_smooth)
                - 1.0j * omega * np.vdot(e_smooth, c_f.T @ a_free)
                + 1.0j * omega * np.vdot(a_free, c_f @ e_smooth)
                + (omega * omega) * np.vdot(a_free, m_ff @ a_free)
            )
        )
        p_poynting_smooth = float(np.real(np.vdot(e_smooth, currents)))

    if abs(p_joule_smooth) > 1.0e-30:
        poynting_residual = abs(p_poynting_smooth - p_joule_smooth) / abs(p_joule_smooth)
    else:
        poynting_residual = 0.0

    # Per-conductor surface roughness excess scaling (causal, passive, reciprocal, zero at DC).
    # Applied only to the AC skin-effect excess R_excess = R_smooth - diag(R_dc) so low-frequency
    # resistance and inductance converge smoothly to the exact DC limit.
    k_r_vec = np.zeros(n_cond, dtype=float)
    k_x_vec = np.zeros(n_cond, dtype=float)
    for k in range(n_cond):
        kr_k, kx_k = _roughness_excess_factors(
            freq_hz, float(rhos[k]), stack.roughness, stack.roughness_model, stack.rq_um
        )
        k_r_vec[k] = kr_k
        k_x_vec[k] = kx_k

    r_excess_raw = r_smooth - np.diag(r_dc_vec)
    r_excess_sym = 0.5 * (r_excess_raw + r_excess_raw.T)

    if np.any(k_r_vec > 0.0) or np.any(k_x_vec > 0.0):
        # Project any tiny negative numerical roundoff eigenvalues to 0 so congruence is strictly PSD.
        eigvals, eigvecs = np.linalg.eigh(r_excess_sym)
        r_excess_psd = (eigvecs * np.maximum(eigvals, 0.0)) @ eigvecs.T
        r_excess_psd = 0.5 * (r_excess_psd + r_excess_psd.T)

        d_r = np.sqrt(np.maximum(k_r_vec, 0.0))
        d_x = np.sqrt(np.maximum(k_x_vec, 0.0))
        delta_r = (d_r[:, None] * r_excess_psd) * d_r[None, :]
        r_mat = r_smooth + delta_r
        if omega > 0.0:
            delta_l = ((d_x[:, None] * r_excess_psd) * d_x[None, :]) / omega
            l_mat = l_smooth + delta_l
        else:
            l_mat = l_smooth
        z_mat = r_mat + 1.0j * omega * l_mat
    else:
        r_mat = r_smooth
        l_mat = l_smooth
        z_mat = z_smooth

    # Scalar summary roughness factors (excess-power weighted average, fallback to mean).
    i_sq = np.abs(currents) ** 2
    if np.any(i_sq > 1.0e-30):
        weights = np.maximum(np.diag(r_excess_sym), 0.0) * i_sq
    else:
        weights = np.maximum(np.diag(r_excess_sym), 0.0)
    w_sum = float(np.sum(weights))
    if w_sum > 1.0e-30:
        k_r = float(np.dot(weights, k_r_vec) / w_sum)
        k_x = float(np.dot(weights, k_x_vec) / w_sum)
    else:
        k_r = float(np.mean(k_r_vec))
        k_x = float(np.mean(k_x_vec))

    e_z = z_mat @ currents

    # Reciprocity: ||Z - Z^T||_F / ||Z||_F
    z_norm = float(np.linalg.norm(z_mat, ord="fro"))
    reciprocity_error = (
        float(np.linalg.norm(z_mat - z_mat.T, ord="fro") / z_norm) if z_norm > 0.0 else 0.0
    )

    # Passivity: R(f) symmetric positive semidefinite
    r_sym = 0.5 * (r_mat + r_mat.T)
    min_r_eig = float(np.min(np.linalg.eigvalsh(r_sym)))
    r_scale = max(float(np.max(np.abs(np.diag(r_sym)))), 1.0e-30)
    is_passive = min_r_eig >= -1.0e-12 * r_scale

    # Per-conductor loss and effective resistance/inductance under the given excitation I.
    names = stack.resolved_names()
    per_cond: list[ACLossConductorMetrics] = []
    total_p_ac = 0.0
    total_p_dc = 0.0
    for k in range(n_cond):
        ik = complex(currents[k])
        i2 = abs(ik) ** 2
        ek = complex(e_z[k])
        p_k = float(np.real(np.conj(ek) * ik))
        p_dc_k = float(i2 * r_dc_vec[k])
        total_p_ac += p_k
        total_p_dc += p_dc_k
        if i2 > 1.0e-30:
            r_ac_k = p_k / i2
            l_eff_k = float(np.imag(np.conj(ik) * ek) / (omega * i2)) if omega > 0.0 else float(
                np.real(np.conj(ik) * (l_mat @ currents)[k]) / i2
            )
            f_r_k = r_ac_k / r_dc_vec[k]
        else:
            r_ac_k = float(r_mat[k, k])
            l_eff_k = float(l_mat[k, k])
            f_r_k = r_ac_k / r_dc_vec[k]
        per_cond.append(
            ACLossConductorMetrics(
                name=names[k],
                current_a=ik,
                r_dc_ohm_per_m=float(r_dc_vec[k]),
                r_ac_ohm_per_m=float(r_ac_k),
                l_eff_h_per_m=float(l_eff_k),
                f_r=float(f_r_k),
                power_loss_w_per_m=float(p_k),
                roughness_k_r=float(k_r_vec[k]),
                roughness_k_x=float(k_x_vec[k]),
            )
        )

    # Loop/winding total effective resistance normalized by max |I_k|^2 (or sum |I_k|^2 if uniform).
    i_ref_sq = float(np.max(np.abs(currents) ** 2)) if n_cond > 0 else 0.0
    if i_ref_sq > 1.0e-30:
        total_r_dc = total_p_dc / i_ref_sq
        total_r_ac = total_p_ac / i_ref_sq
        total_f_r = total_p_ac / total_p_dc if total_p_dc > 1.0e-30 else 1.0
    else:
        total_r_dc = float(np.sum(r_dc_vec))
        total_r_ac = float(np.trace(r_mat))
        total_f_r = total_r_ac / total_r_dc if total_r_dc > 0.0 else 1.0

    field_map: ACLossFieldMap | None = None
    if include_fields:
        a_full = np.zeros(n_dofs, dtype=np.complex128)
        a_full[free] = a_free
        # Evaluate A_z at conductor triangle centroids (vertex average for P1/P2).
        metal_tris = np.flatnonzero(tri_cond >= 0)
        tri_verts = mesh.t[:, metal_tris]
        cx_mm = mesh.p[0, tri_verts].mean(axis=0) * 1.0e3
        cz_mm = mesh.p[1, tri_verts].mean(axis=0) * 1.0e3
        a_tri = a_full[tri_verts].mean(axis=0)
        cond_ids = tri_cond[metal_tris]
        if is_dc_limit:
            areas = np.array([c.area_m2 for c in stack.conductors], dtype=float)
            jz = currents[cond_ids] / areas[cond_ids]
        else:
            jz = sigmas[cond_ids] * (e_smooth[cond_ids] - 1.0j * omega * a_tri)
        field_map = ACLossFieldMap(
            x_mm=tuple(float(v) for v in cx_mm),
            z_mm=tuple(float(v) for v in cz_mm),
            conductor_index=tuple(int(v) for v in cond_ids),
            jz_re_a_per_m2=tuple(float(v) for v in np.real(jz)),
            jz_im_a_per_m2=tuple(float(v) for v in np.imag(jz)),
            jz_mag_a_per_m2=tuple(float(v) for v in np.abs(jz)),
        )

    return ACLossFrequencyResult(
        frequency_hz=float(freq_hz),
        skin_depth_m=float(delta_m),
        z_matrix_ohm_per_m=z_mat,
        r_matrix_ohm_per_m=r_mat,
        l_matrix_h_per_m=l_mat,
        e_z_v_per_m=e_z,
        per_conductor=tuple(per_cond),
        total_r_dc_ohm_per_m=float(total_r_dc),
        total_r_ac_ohm_per_m=float(total_r_ac),
        total_f_r=float(total_f_r),
        total_power_loss_w_per_m=float(total_p_ac),
        poynting_joule_residual=float(poynting_residual),
        reciprocity_error=float(reciprocity_error),
        is_passive=bool(is_passive),
        min_r_eigenvalue=float(min_r_eig),
        mesh_dofs=n_dofs,
        mesh_triangles=n_tris,
        roughness_k_r=float(k_r),
        roughness_k_x=float(k_x),
        field_jz=field_map,
        min_dx_over_delta=float(min_dx_over_delta),
        skin_resolved=bool(skin_resolved),
        mesh_clamped=bool(mesh_clamped),
    )


def solve_cross_section_ac_loss(
    section: CrossSection2D | CrossSectionACStack,
    frequencies_hz: Sequence[float] | float,
    *,
    currents_a: Sequence[complex] | None = None,
    temp_c: float | None = None,
    roughness: str | None = None,
    roughness_model: str | None = None,
    rq_um: float | None = None,
    include_fields: bool = False,
    refinement_scale: float = 1.0,
) -> ACLossResult:
    """Solve 2D MQS eddy-current AC copper loss over one or more frequencies.

    Parameters
    ----------
    section:
        Either an existing ``CrossSection2D`` or a multi-conductor ``CrossSectionACStack``.
    frequencies_hz:
        Single frequency or sequence of nonnegative frequencies in Hz.
    currents_a:
        Optional excitation current vector ``I_k`` (A). Overrides per-conductor
        ``current_a`` when supplied.
    include_fields:
        If True, also return 2D current-density maps ``J_z(x, z)`` on conductor triangles.
    refinement_scale:
        Mesh refinement multiplier (> 0). Use > 1.0 (e.g. 1.5) for mesh-convergence checks.
    """
    if isinstance(section, CrossSection2D):
        stack = stack_from_cross_section_2d(
            section,
            currents_a=currents_a,
            temp_c=25.0 if temp_c is None else temp_c,
            roughness="smooth" if roughness is None else roughness,
            roughness_model="huray" if roughness_model is None else roughness_model,
            rq_um=rq_um,
        )
    elif isinstance(section, CrossSectionACStack):
        if any(v is not None for v in (temp_c, roughness, roughness_model, rq_um)):
            stack = CrossSectionACStack(
                conductors=section.conductors,
                temp_c=section.temp_c if temp_c is None else temp_c,
                roughness=section.roughness if roughness is None else roughness,
                roughness_model=(
                    section.roughness_model if roughness_model is None else roughness_model
                ),
                rq_um=section.rq_um if rq_um is None else rq_um,
                boundary_mode=section.boundary_mode,
                air_margin_factor=section.air_margin_factor,
                min_skin_layers=section.min_skin_layers,
                element_order=section.element_order,
                max_dofs=section.max_dofs,
            )
        else:
            stack = section
    else:
        raise TypeError("section must be a CrossSection2D or CrossSectionACStack.")

    freqs = (
        [float(frequencies_hz)]
        if isinstance(frequencies_hz, (int, float))
        else [float(f) for f in frequencies_hz]
    )
    if not freqs:
        raise ValueError("frequencies_hz must contain at least one frequency.")
    for f in freqs:
        if not math.isfinite(f) or f < 0.0:
            raise ValueError(f"All frequencies must be finite and >= 0 Hz, got {f!r}.")
    if not math.isfinite(refinement_scale) or refinement_scale <= 0.0:
        raise ValueError(f"refinement_scale must be finite and > 0, got {refinement_scale!r}.")

    n_cond = len(stack.conductors)
    if currents_a is not None and isinstance(section, CrossSectionACStack):
        if len(currents_a) != n_cond:
            raise ValueError(f"Expected {n_cond} excitation currents, got {len(currents_a)}.")
        exc = np.array([complex(v) for v in currents_a], dtype=np.complex128)
    else:
        exc = np.array([complex(c.current_a) for c in stack.conductors], dtype=np.complex128)
        if np.all(np.abs(exc) == 0.0):
            if n_cond == 1:
                exc = np.array([1.0 + 0.0j], dtype=np.complex128)
            elif n_cond == 2:
                exc = np.array([1.0 + 0.0j, -1.0 + 0.0j], dtype=np.complex128)
            else:
                exc = np.ones(n_cond, dtype=np.complex128)

    results = tuple(
        _solve_single_frequency(
            stack,
            f,
            exc,
            include_fields=include_fields,
            refinement_scale=refinement_scale,
        )
        for f in freqs
    )
    acc = tags(
        "field_2d_mqs_fem",
        kind="board",
        document="2D cross-section geometry",
        note=f"MQS P{stack.element_order} FEM ({stack.boundary_mode}, roughness={stack.roughness})",
    )
    return ACLossResult(stack=stack, frequencies=results, accuracy_tags=acc)


__all__ = [
    "ROUGHNESS",
    "ROUGHNESS_MODELS",
    "ACLossConductorMetrics",
    "ACLossFieldMap",
    "ACLossFrequencyResult",
    "ACLossResult",
    "ConductorRect2D",
    "CrossSectionACStack",
    "dowell_resistance_ratio",
    "solve_cross_section_ac_loss",
    "stack_from_cross_section_2d",
]
