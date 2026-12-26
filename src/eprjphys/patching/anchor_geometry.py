"""Geometry helpers shared by anchor planning and candidate validation."""

from __future__ import annotations

import math
from typing import Any

from eprjphys.core.ir import BoardGeometry
from eprjphys.core.net_classification import is_ground_like_net
from eprjphys.solvers.impedance import solve_width_for_impedance, suggest_diff_width_mm


def _grid_dimension(value: float, minimum: float) -> float:
    """Snap on the writer's 0.0001 mm grid without rounding a legal minimum down."""
    nearest = round(value, 4)
    if nearest < minimum <= value:
        return math.ceil(minimum * 10000) / 10000
    return nearest


def _compute_diff_impedance(
    geom: Any, width_mm: float, gap_mm: float, coplanar_gap_mm: float | None = None
) -> float | None:
    try:
        # coupled() returns even, odd, differential, effective permittivity.
        zdiff = geom.coupled(width_mm, gap_mm, coplanar_gap_mm=coplanar_gap_mm)[2]
        return float(zdiff) if math.isfinite(zdiff) else None
    except ValueError:
        return None


def _solve_diff_width(geom: Any, target: float, gap: float, coplanar: float | None) -> float | None:
    if coplanar is None:
        return suggest_diff_width_mm(geom, target, gap)
    return solve_width_for_impedance(
        lambda w: geom.coupled(w, gap, coplanar_gap_mm=coplanar)[2], target
    )


def _is_repourable_gnd_polygon(board: BoardGeometry, net: str) -> bool:
    if not net:
        return False
    ni = board.nets.get(net)
    return bool((ni is not None and ni.is_ground) or is_ground_like_net(net))
