"""Circular arc tessellation in board coordinates."""

import math

from eprjphys.core.ir import Point2D


def tessellate_arc_mm(
    p1: Point2D,
    p2: Point2D,
    angle_deg: float,
    max_chord_error_mm: float = 0.05,
) -> list[Point2D]:
    """Tessellate a circular arc from p1 to p2 with signed CCW sweep `angle_deg`.

    Returns intermediate points plus the exact endpoint `p2` (excluding `p1`).
    """
    dx = p2[0] - p1[0]
    dy = p2[1] - p1[1]
    chord = math.hypot(dx, dy)
    if not math.isfinite(angle_deg) or chord < 1.0e-9 or abs(angle_deg) < 1.0e-6:
        return [p2]

    # Clamp pathological full-circle sweeps slightly away from 360 deg.
    sweep_deg = max(-359.999, min(359.999, float(angle_deg)))
    theta = math.radians(sweep_deg)
    half_abs = abs(theta) * 0.5
    sin_half = math.sin(half_abs)
    if sin_half < 1.0e-9:
        return [p2]

    radius = chord / (2.0 * sin_half)
    tan_half_signed = math.tan(theta * 0.5)
    h = 0.0 if abs(tan_half_signed) > 1.0e12 else (chord * 0.5) / tan_half_signed

    mx = 0.5 * (p1[0] + p2[0])
    my = 0.5 * (p1[1] + p2[1])
    nx = -dy / chord
    ny = dx / chord
    cx = mx + h * nx
    cy = my + h * ny

    if radius <= max_chord_error_mm:
        n_segs = max(2, int(math.ceil(abs(theta) / (math.pi / 4.0))))
    else:
        cos_arg = max(-1.0, min(1.0, 1.0 - max_chord_error_mm / radius))
        dtheta = 2.0 * math.acos(cos_arg)
        n_segs = max(2, int(math.ceil(abs(theta) / max(dtheta, 1.0e-3))))
    n_segs = min(n_segs, 64)

    a1 = math.atan2(p1[1] - cy, p1[0] - cx)
    if n_segs >= 32:
        import numpy as np
        angles = a1 + theta * (np.arange(1, n_segs) / n_segs)
        xs = cx + radius * np.cos(angles)
        ys = cy + radius * np.sin(angles)
        return [*zip(xs.tolist(), ys.tolist(), strict=True), p2]
    pts: list[Point2D] = []
    for k in range(1, n_segs):
        ak = a1 + theta * (k / n_segs)
        pts.append((cx + radius * math.cos(ak), cy + radius * math.sin(ak)))
    pts.append(p2)
    return pts


_tessellate_arc_mm = tessellate_arc_mm

__all__ = ["tessellate_arc_mm"]
