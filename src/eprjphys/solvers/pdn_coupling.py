"""Safeguarded Anderson mixing and local, matrix-free PDN feedback diagnostics."""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np

from eprjphys.solvers.pdn_network import NetworkSolution, PdnNetwork
from eprjphys.solvers.thermal_25d import (
    CachedThermalModel,
    ElectroThermalIteration,
    Thermal25DResult,
)


@dataclass(slots=True)
class CouplingStatus:
    converged: bool = False
    thermal_runaway_risk: bool = False
    stop_reason: str = "max_iter"
    trace: list[ElectroThermalIteration] = field(default_factory=list)
    jacobian_spectral_radius: float | None = None
    eigen_residual: float | None = None
    spectral_probes: int = 0


def _anderson(
    history: list[tuple[np.ndarray, np.ndarray]],
    ambient: float,
    limit: float,
) -> np.ndarray:
    """Type-II mixing on raw residuals, discarding ill-conditioned/unsafe extrapolations."""
    mapped, residual = history[-1]
    if len(history) == 1:
        return mapped
    if np.max(np.abs(residual)) > 1.2 * np.max(np.abs(history[-2][1])):
        history[:] = history[-1:]
        return mapped
    differences = np.column_stack([(r - residual).ravel() for _, r in history[:-1]])
    alpha = np.linalg.lstsq(differences, -residual.ravel(), rcond=1e-8)[0]
    if np.linalg.norm(alpha) > 5:
        return mapped
    candidate = mapped.copy()
    for a, (old, _) in zip(alpha, history[:-1], strict=True):
        candidate += a * (old - mapped)
    if (
        not np.all(np.isfinite(candidate))
        or candidate.min() < ambient - 1e-6
        or candidate.max() > limit
    ):
        return mapped
    return candidate


def _probe_feedback(
    network: PdnNetwork,
    dc: NetworkSolution,
    thermal: CachedThermalModel,
    temp: np.ndarray,
    result: Thermal25DResult,
    steps: int,
    status: CouplingStatus,
) -> None:
    """Arnoldi estimate of the *unaccelerated* map, including nonlinear heat rejection."""
    q = np.ones(temp.size) / np.sqrt(temp.size)
    basis = [q]
    h = np.zeros((steps + 1, steps))
    for j in range(steps):
        step = 0.05 / np.max(np.abs(q))
        # Differentiate the linear electrical equations exactly. Only the nonlinear
        # thermal response needs a directional finite difference.
        power = dc.heat_w + step * network.heat_derivative(dc, temp, q.reshape(temp.shape))
        perturbed = thermal.solve_with_joule(
            power,
            initial_temp_c=result.temperature_c,
            rad_tol_c=1e-7,
            rad_max_iter=40,
        )
        status.spectral_probes += 1
        if not perturbed.boundary_converged:
            break
        v = ((perturbed.temperature_c - result.temperature_c) / step).ravel()
        for i, old in enumerate(basis):
            h[i, j] = old @ v
            v -= h[i, j] * old
        h[j + 1, j] = np.linalg.norm(v)
        values, vectors = np.linalg.eig(h[: j + 1, : j + 1])
        i = int(np.argmax(np.abs(values)))
        radius = float(abs(values[i]))
        error = float(abs(h[j + 1, j] * vectors[-1, i]))
        status.jacobian_spectral_radius = radius
        status.eigen_residual = error
        if error <= max(1e-6, 1e-3 * radius):
            break
        q = v / h[j + 1, j]
        basis.append(q)


def solve_feedback(
    network: PdnNetwork,
    thermal: CachedThermalModel,
    temp: np.ndarray,
    electrical: NetworkSolution,
    *,
    tol_c: float,
    max_iter: int,
    max_safe_temp_c: float,
    anderson_depth: int,
    spectral_steps: int,
) -> tuple[NetworkSolution, Thermal25DResult, CouplingStatus]:
    """Return the same evaluated (electrical heat, thermal response) pair on every exit."""
    status = CouplingStatus()
    history = []
    for step in range(1, max_iter + 1):
        if step > 1:
            electrical = network.solve(temp)
        th = thermal.solve_with_joule(
            electrical.heat_w,
            initial_temp_c=temp,
            rad_tol_c=min(1e-7, tol_c * 0.01),
            rad_max_iter=40,
        )
        residual = th.temperature_c - temp
        error = float(np.max(np.abs(residual)))
        status.trace.append(
            ElectroThermalIteration(
                step,
                th.peak_temp_c,
                th.mean_temp_c,
                error,
                electrical.joule_power_w,
                max((r.max_ir_drop_v for r in electrical.fields.values()), default=0.0),
            )
        )
        if not np.isfinite(error) or th.peak_temp_c > max_safe_temp_c:
            status.stop_reason = "temperature_limit"
            status.thermal_runaway_risk = True
            break
        if (
            not th.boundary_converged
            or not np.isfinite(th.residual_norm)
            or th.residual_norm > 1e-8
        ):
            status.stop_reason = "thermal_boundary"
            break
        if error <= tol_c:
            status.converged = True
            status.stop_reason = "converged"
            break
        if step == max_iter:
            break
        history.append((th.temperature_c, residual))
        history = history[-(anderson_depth + 1) :]
        temp = _anderson(history, thermal.ambient_temp_c, max_safe_temp_c)
    if th.boundary_converged and np.isfinite(error) and spectral_steps:
        _probe_feedback(network, electrical, thermal, temp, th, spectral_steps, status)
        if status.jacobian_spectral_radius is not None and status.jacobian_spectral_radius >= 1:
            status.thermal_runaway_risk = True
    return electrical, th, status
