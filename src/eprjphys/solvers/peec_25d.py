"""Quasistatic copper partial inductance, shielding and Maxwell capacitance."""

from functools import lru_cache

import numpy as np
from scipy.sparse import coo_matrix
from scipy.sparse.linalg import splu

from eprjphys.core.units import CU_SIGMA_20C
from eprjphys.core.units import EPS0 as EPS
from eprjphys.core.units import MU0 as MU


def parallel_mutual_h(length_m, distance_m, other_length_m=None, offset_m=0.0):
    """Analytic Neumann integral in the direction of two parallel filaments."""
    d = np.maximum(distance_m, 1e-18)

    def primitive(x):
        return x * np.arcsinh(x / d) - np.hypot(x, d)

    end = offset_m + (other_length_m or length_m)
    return 1e-7 * (
        primitive(end)
        - primitive(end - length_m)
        - primitive(offset_m)
        + primitive(offset_m - length_m)
    )


def _box_primitive(x, y, z):
    """Even sixth primitive of 1/r, zero on each coordinate plane.

    Integrate (x-u)(y-v)(z-w)/r over the positive octant box. By
    homogeneity each monomial reduces to three face integrals divided
    by its degree plus two. Combining the two powers normal to each
    face leaves the coefficients 1/6, -1/12, 1/20.
    """
    x, y, z = np.abs(x), np.abs(y), np.abs(z)
    r = np.sqrt(x * x + y * y + z * z)

    def asinh_ratio(a, b):
        return np.arcsinh(a / np.maximum(b, 1e-150))

    def arc(t, d):
        return (t * np.hypot(t, d) + d * d * asinh_ratio(t, d)) / 2

    def face(a, b, c):
        ab, ac = np.hypot(a, b), np.hypot(a, c)
        i00 = b * asinh_ratio(c, ab) + c * asinh_ratio(b, ac) - a * np.arctan2(b * c, a * r)
        i10 = arc(c, ab) - arc(c, a)
        i01 = arc(b, ac) - arc(b, a)
        i11 = (r**3 - ab**3 - ac**3 + a**3) / 3
        return a * a * (b * c * i00 / 6 - (c * i10 + b * i01) / 12 + i11 / 20)

    return np.where(
        (x == 0) | (y == 0) | (z == 0), 0, face(x, y, z) + face(y, z, x) + face(z, x, y)
    )


@lru_cache(maxsize=1024)
def rectangular_self_h(length_m, width_m, thickness_m, *, plane_distance_m=None):
    """Uniform bar including internal L. Optional distance is centre to PEC surface."""
    if min(length_m, width_m, thickness_m) <= 0:
        raise ValueError("Positive conductor dimensions required")
    # Self overlap is triangular in each coordinate and symmetric in all octants.
    value = float(
        8e-7 * _box_primitive(length_m, width_m, thickness_m) / (width_m * thickness_m) ** 2
    )
    if plane_distance_m is not None:
        if not np.isfinite(plane_distance_m) or plane_distance_m <= thickness_m / 2:
            raise ValueError("Reference plane must lie outside the bar")
        dims = length_m, width_m, thickness_m
        value -= rectangular_mutual_h(*dims, *dims, 0.0, 0.0, 2 * plane_distance_m)
    return value


@lru_cache(maxsize=2048)
def rectangular_mutual_h(
    length_m,
    width_m,
    thickness_m,
    other_length_m,
    other_width_m,
    other_thickness_m,
    offset_m,
    side_m,
    depth_m,
    *,
    image_depth_m=None,
):
    """Parallel bars. Offset is start-to-start, side/depth centre-to-centre.

    For two bars parallel to a common PEC, image_depth_m is the *sum* of
    their centre heights above it. The direct depth is their difference.
    """
    dims = (length_m, width_m, thickness_m, other_length_m, other_width_m, other_thickness_m)
    if min(dims) <= 0:
        raise ValueError("Positive conductor dimensions required")
    if image_depth_m is not None:
        if not np.isfinite(image_depth_m) or image_depth_m <= abs(depth_m):
            raise ValueError("Both bars must lie on the same side of the reference plane")
        direct = rectangular_mutual_h(*dims, offset_m, side_m, depth_m)
        image = rectangular_mutual_h(*dims, offset_m, side_m, image_depth_m)
        return direct - image
    transverse = np.hypot(side_m, depth_m)
    # Avoid subtracting nearly equal fifth powers when the widths are negligible.
    axial_gap = max(0, offset_m - length_m, -offset_m - other_length_m)
    if np.hypot(transverse, axial_gap) > 8 * max(
        width_m, thickness_m, other_width_m, other_thickness_m
    ):
        return float(parallel_mutual_h(length_m, transverse, other_length_m, offset_m))

    def bounds(a, b, centre):
        return centre + np.array([a - b, -a + b, a + b, -a - b], dtype=np.longdouble) * 0.5

    x = bounds(length_m, other_length_m, offset_m + (other_length_m - length_m) * 0.5)
    y = bounds(width_m, other_width_m, side_m)
    z = bounds(thickness_m, other_thickness_m, depth_m)
    primitive = _box_primitive(x[:, None, None], y[None, :, None], z[None, None, :])
    sign = np.array([-1, -1, 1, 1])
    total = sign @ (sign @ (primitive @ sign))
    return float(1e-7 * total / (width_m * thickness_m * other_width_m * other_thickness_m))


def mirror_z(points, plane_z):
    """Reflect positions across a horizontal plane, retaining the caller's units."""
    result = np.array(points, dtype=float, copy=True)
    result[..., 2] = 2 * plane_z - result[..., 2]
    return result


def mutual_h(a, b, c, d, radius_m=0, *, plane_z_m=None):
    """Oriented filament coupling in one half-space, optionally above a PEC."""
    if plane_z_m is not None:
        z = np.array([a[2], b[2], c[2], d[2]]) - plane_z_m
        if not np.isfinite(z).all() or z.min() < 0 < z.max():
            raise ValueError("Split filaments into half-spaces at the reference plane")
        # Negating the reflected current reverses tangential components and
        # preserves its normal component, including for oblique segments.
        ci, di = mirror_z([c, d], plane_z_m)
        return mutual_h(a, b, c, d, radius_m) - mutual_h(a, b, ci, di, radius_m)
    u, v = b - a, d - c
    dot = u @ v
    if abs(dot) < 1e-27:
        return 0.0
    length = np.linalg.norm(u)
    axis = u / length
    if np.linalg.norm(np.cross(axis, v)) < 1e-12:
        offset = min((c - a) @ axis, (d - a) @ axis)
        dist = max(np.linalg.norm(np.cross(c - a, axis)), radius_m)
        if dist < 100 * length:
            return np.sign(dot) * parallel_mutual_h(length, dist, np.linalg.norm(v), offset)
    if np.linalg.norm(a - c) > 100 * max(length, np.linalg.norm(v)):
        return 2e-7 * dot / np.linalg.norm(a + b - c - d)
    t, w = _gauss()
    diff = a - c + t[:, None, None] * u - t[None, :, None] * v
    return (
        1e-7 * dot * (w @ (1 / np.maximum(np.linalg.norm(diff, axis=2), max(radius_m, 1e-15))) @ w)
    )


@lru_cache
def _gauss():
    a, w = np.polynomial.legendre.leggauss(12)
    return (a + 1) / 2, w / 2


def shielding(f_hz, thickness_m, scale_m):
    omega = 2 * np.pi * np.asarray(f_hz)
    sigma = CU_SIGMA_20C
    alpha = 0.5 * omega * MU * sigma * thickness_m * scale_m
    gamma = 1j * alpha / (1 + 1j * alpha)
    u = thickness_m * np.sqrt(omega * MU * sigma / 2)
    return gamma, (1 - gamma) / np.cosh((1 + 1j) * np.minimum(u, 350))


def _axis(edges, step):
    pieces = []
    for a, b in zip(edges[:-1], edges[1:], strict=True):
        n = min(68, max(4, int(np.ceil((b - a) / step))))
        t = (1 - np.cos(np.linspace(0, np.pi, n + 1))) * 0.5
        pieces.append(a + (b - a) * t)
    return np.unique(np.round(np.concatenate(pieces), 10))


@lru_cache(maxsize=256)
def cross_section(
    width_mm,
    height_mm,
    er,
    gap_mm=None,
    other_width_mm=None,
    mask_mm=0.0,
    upper_mm=None,
    mask_er=3.3,
):
    """Finite-volume Laplace flux per metre for a microstrip or embedded strip."""
    if min(width_mm, height_mm, er) <= 0 or (gap_mm is not None and gap_mm <= 0):
        raise ValueError("Nonpositive section dimension")
    w = width_mm / height_mm
    span = max(20, 4 * w)
    right = w
    if gap_mm is not None:
        left = w + gap_mm / height_mm
        right = left + (other_width_mm or width_mm) / height_mm
    xs = _axis(
        [-span, 0.0, w] + ([left, right] if gap_mm is not None else []) + [right + span], 0.05
    )
    ys = _axis(
        [-1.0, 0.0]
        + ([mask_mm / height_mm] if mask_mm else [])
        + [upper_mm / height_mm if upper_mm else span],
        0.05,
    )
    x, y = np.meshgrid(xs, ys)
    idx = np.arange(x.size).reshape(x.shape)
    pos = (abs(y) < 1e-9) & (x >= -1e-9) & (x <= w + 1e-9)
    neg = (
        (abs(y) < 1e-9) & (x >= left - 1e-9) & (x <= right + 1e-9)
        if gap_mm is not None
        else np.zeros_like(pos)
    )
    free = ~(pos | neg)
    free[[0, -1], :] = False
    free[:, [0, -1]] = False
    a, b = np.r_[idx[:, :-1].ravel(), idx[:-1].ravel()], np.r_[idx[:, 1:].ravel(), idx[1:].ravel()]
    dx, dy = np.diff(xs), np.diff(ys)

    def avg(value):
        return (np.r_[0, value] + np.r_[value, 0]) / 2

    def solve(permittivity):
        g = (
            np.r_[
                (avg(permittivity * dy)[:, None] / dx).ravel(),
                (avg(dx) * permittivity[:, None] / dy[:, None]).ravel(),
            ]
            * EPS
        )
        mat = coo_matrix(
            (np.r_[g, g, -g, -g], (np.r_[a, b, a, b], np.r_[a, b, b, a])), shape=(x.size, x.size)
        ).tocsr()
        v = pos.ravel().astype(float)
        k = free.ravel()
        v[k] = splu(mat[k][:, k].tocsc()).solve(-(mat @ v)[k])
        charge = mat @ v
        return charge[pos.ravel()].sum(), -charge[neg.ravel()].sum()

    c0, _ = solve(np.ones_like(dy))
    c, cm = solve(
        np.where(
            ys[1:] <= 0,
            er,
            np.where(ys[1:] <= mask_mm / height_mm + 1e-9, mask_er, er if upper_mm else 1),
        )
    )
    inductance = MU * EPS / c0
    return dict(c_f_per_m=c, cm_f_per_m=cm, l_h_per_m=inductance, z0_ohm=np.sqrt(inductance / c))
