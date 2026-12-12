"""Instantaneous bounds on affine responses of on/off DC loads."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from itertools import combinations, product

import numpy as np
from scipy.optimize import linprog

from eprjphys.solvers.pdn_network import RailSolveSpec


@dataclass(frozen=True, slots=True)
class LoopEnvelope:
    """Loop statistics in mV. Worst case is conditional on this load being active."""

    mean_mv: float
    std_mv: float
    worst_mv: float | None
    worst_active_nets: tuple[str, ...]


class RailActivity:
    """Joint support allowed by Bernoulli moments. No enumeration for independent rails."""

    def __init__(self, rails: Sequence[RailSolveSpec], correlation: np.ndarray | None):
        self.names = tuple(r.net for r in rails)
        self.duty = d = np.array([r.duty_cycle for r in rails], dtype=float)
        self.states = None
        self.cov = np.diag(d * (1 - d))
        if correlation is None:
            return
        rho = np.asarray(correlation, dtype=float)
        if (
            rho.shape != self.cov.shape
            or not np.isfinite(rho).all()
            or not np.allclose(rho, rho.T, rtol=0, atol=1e-10)
            or not np.allclose(np.diag(rho), 1, rtol=0, atol=1e-10)
            or np.any(np.abs(rho) > 1)
        ):
            raise ValueError("activity_correlation must be a symmetric correlation matrix.")
        scale = np.sqrt(d * (1 - d))
        variable = np.flatnonzero(scale > 0)
        if np.any((rho - np.eye(len(d)))[scale == 0]):
            raise ValueError("A constant rail cannot have nonzero cross-correlation.")
        if np.array_equal(rho, np.eye(len(d))):
            return
        if len(variable) > 10:
            raise ValueError("Exact correlated support is limited to 10 switching rails.")
        self.cov = rho * np.outer(scale, scale)
        choices = np.array(list(product((0.0, 1.0), repeat=len(variable))))
        states = np.tile(d, (len(choices), 1))
        states[:, variable] = choices
        rows = [np.ones(len(states)), *choices.T]
        targets = [1.0, *d[variable]]
        for i, j in combinations(variable, 2):
            rows.append(states[:, i] * states[:, j])
            targets.append(d[i] * d[j] + self.cov[i, j])
        # Some moment sets admit many distributions. A state is possible if *any*
        # feasible distribution gives it positive mass. Repeatedly maximize unseen mass.
        possible = np.zeros(len(states), dtype=bool)
        while not possible.all():
            result = linprog(
                -(~possible).astype(float),
                A_eq=np.array(rows),
                b_eq=targets,
                method="highs",
                options={
                    "primal_feasibility_tolerance": 1e-10,
                    "dual_feasibility_tolerance": 1e-10,
                },
            )
            if not result.success:
                raise ValueError("Infeasible duty_cycle / activity_correlation moments.")
            new = (result.x > 1e-10) & ~possible
            if not new.any():
                break
            possible |= new
        self.states = states[possible]

    def maximum(self, row: np.ndarray, victim: int | None = None) -> tuple[float, np.ndarray]:
        bias, coeff = row[0], row[1:]
        if self.states is None:
            state = (self.duty == 1) | ((self.duty > 0) & (coeff > 0))
            if victim is not None:
                state[victim] = True
        else:
            states = self.states
            if victim is not None:
                states = states[states[:, victim] == 1]
            if not len(states):
                raise ValueError("No feasible active state at the requested duty precision.")
            state = states[np.argmax(states @ coeff)]
        return float(bias + coeff @ state), state

    def loop(self, row_mv: np.ndarray, victim: int) -> LoopEnvelope:
        c = row_mv[1:]
        mean = float(row_mv[0] + c @ self.duty)
        std = float(np.sqrt(max(c @ self.cov @ c, 0.0)))
        if not self.duty[victim]:
            return LoopEnvelope(mean, std, None, ())
        value, state = self.maximum(row_mv, victim)
        return LoopEnvelope(mean, std, value, tuple(self.names[i] for i in np.flatnonzero(state)))
