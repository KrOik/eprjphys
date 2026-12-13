"""Quasi-TEM sections. mm coordinates, SI per-metre matrices, +1 V first conductor."""

from __future__ import annotations

import contextlib
import hashlib
import json
import math
import os
import tempfile
from dataclasses import asdict, dataclass
from importlib.util import find_spec
from pathlib import Path

import numpy as np
from scipy import sparse
from scipy.sparse.linalg import spsolve
from shapely.geometry import LineString, Polygon
from shapely.ops import unary_union

from eprjphys.core.accuracy_catalog import tags
from eprjphys.core.net_classification import is_ground_like_net, is_power_or_supply_net

EPS0 = 8.8541878128e-12
C = 299792458.0


@dataclass(frozen=True)
class CrossSection2D:
    width_mm: float
    h_mm: float
    t_mm: float = 0.035
    er: float = 4.2
    gap_mm: float | None = None
    partner_width_mm: float | None = None
    upper_h_mm: float | None = None
    coplanar_mm: tuple[tuple[float, float], ...] = ()
    slots_mm: tuple[tuple[float, float], ...] = ()
    upper_slots_mm: tuple[tuple[float, float], ...] = ()
    undercut_mm: float = 0
    mask_mm: float = 0
    mask_er: float = 3.5
    mask_base_mm: float = 0
    # Bottom and top z coordinates of individual dielectric sheets
    sheets: tuple[tuple[float, float, float], ...] = ()
    partner_z_mm: float = 0
    ignored_overlapping_pour: bool = False

    def conductors(self):
        w = self.width_mm
        result = [(-w / 2, w / 2, 0.0)]
        if self.gap_mm is not None:
            left = w / 2 + self.gap_mm
            result.append((left, left + (self.partner_width_mm or w), self.partner_z_mm))
        return result


def extract_cross_section(board, seg, geom, gap_mm=None, partner_width_mm=None):
    """Intersect actual copper with the normal at the segment midpoint."""
    start, end = map(np.asarray, (seg.start_mm, seg.end_mm))
    mid = (start + end) * 0.5
    dx, dy = end - start
    normal = np.array([-dy, dx]) / max(math.hypot(dx, dy), 1.0e-12)
    extent = 3 * geom.h_mm + seg.width_mm + (gap_mm or 0) + (partner_width_mm or 0)
    line = LineString([mid - normal * extent, mid + normal * extent])

    def intervals(layer, slots=False):
        polys = [
            Polygon(p.exterior_mm, p.holes_mm).buffer(0)
            for p in board.polygons_on_layer(layer)
            if is_ground_like_net(p.net)
            or is_power_or_supply_net(p.net)
            or (p.net in board.nets and (board.nets[p.net].is_ground or board.nets[p.net].is_power))
        ]
        if not polys:
            return ()
        copper = unary_union(polys)
        hit = line.difference(copper) if slots else line.intersection(copper)
        result = []
        for part in getattr(hit, "geoms", [hit]):
            if part.length > 1e-6:
                xs = [round(float((np.array(p) - mid) @ normal), 6) for p in part.coords]
                result.append((min(xs), max(xs)))
        return tuple(sorted(result))

    refs = geom.reference_layers
    h1 = geom.h_mm
    h2 = geom.h2_mm
    layers = board.ordered_stackup()
    sheets = []
    for i, ref in enumerate(refs):
        ids = [j for j, sheet in enumerate(layers) if sheet.name in (ref, seg.layer)]
        if len(ids) != 2:
            continue
        materials = [
            sheet for sheet in layers[min(ids) + 1 : max(ids)] if sheet.kind == "dielectric"
        ]
        if layers[ids[0]].name == ref:
            materials.reverse()
        thick = sum(sheet.thickness_m * 1000 for sheet in materials)
        if thick > 0:
            if i == 0:
                h1 = thick
            else:
                h2 = thick
        z = geom.t_mm if i else 0
        for sheet in materials:
            new = z + sheet.thickness_m * 1000 * (1 if i else -1)
            sheets.append((min(z, new), max(z, new), sheet.permittivity or geom.er))
            z = new
    # Some ECAD fixtures supply a zone outline without its clearance voids.
    # A single pixel cannot be both an excited conductor and ground. Exclude
    # only the conflicting copper interval and report the lost reference.
    pours = intervals(seg.layer)
    edges = [(-seg.width_mm / 2, seg.width_mm / 2)]
    if gap_mm is not None:
        left = seg.width_mm / 2 + gap_mm
        edges.append((left, left + (partner_width_mm or seg.width_mm)))
    clear = tuple(
        (a, b) for a, b in pours if all(b < lo - 1e-7 or a > hi + 1e-7 for lo, hi in edges)
    )
    return CrossSection2D(
        seg.width_mm,
        h1,
        geom.t_mm,
        geom.er,
        gap_mm,
        partner_width_mm,
        h2,
        clear,
        intervals(refs[0], True) if refs else (),
        intervals(refs[1], True) if len(refs) > 1 else (),
        min(0.75 * seg.width_mm, 2 * geom.t_mm / geom.etch_factor) if geom.etch_factor else 0,
        geom.soldermask_c2_mm if geom.include_soldermask and not h2 else 0,
        geom.soldermask_er,
        geom.soldermask_c1_mm if geom.include_soldermask and not h2 else 0,
        tuple(sheets),
        ignored_overlapping_pour=clear != pours,
    )


def _axis(points, h, resolution):
    # Geometric grading at every material interface and metal edge.
    knots = sorted(set(round(x, 9) for x in points))
    values = [knots[0]]
    for lo, hi in zip(knots, knots[1:], strict=False):
        ratio = 1 + 2 / resolution
        n = max(
            1, math.ceil(math.log1p((hi - lo) * resolution * 6 * (ratio - 1) / h) / math.log(ratio))
        )
        offsets = (
            np.expm1(np.arange(1, n + 1) * math.log(ratio))
            * (hi - lo)
            / 2
            / math.expm1(n * math.log(ratio))
        )
        values.extend(lo + offsets)
        values.extend(hi - offsets[:-1][::-1])
        values.append(hi)
    return np.array(values)


def _mesh(xs, res):
    h, t = xs.h_mm, xs.t_mm
    traces = xs.conductors()
    edges = [v for a, b, _ in traces for v in (a, b)]
    edges.extend(v for ab in xs.coplanar_mm + xs.slots_mm + xs.upper_slots_mm for v in ab)
    if xs.undercut_mm:
        for a, b, _ in traces:
            edges.extend([a + xs.undercut_mm / 2, b - xs.undercut_mm / 2])
    pad = 10 * max(h, min(xs.width_mm, 3 * h))
    x = _axis([min(edges) - pad, *edges, max(edges) + pad], h, res)
    top = t + (xs.upper_h_mm or pad)
    z = _axis(
        [
            -h,
            0,
            t,
            top,
            t + xs.mask_mm,
            xs.mask_base_mm,
            *[v for a, b, _ in xs.sheets for v in (a, b)],
            *[v for _, _, y in traces for v in (y, y + t)],
        ],
        h,
        res,
    )
    return x, z


def _labels(xs, x, z):
    labels = np.full(x.shape, -1, dtype=int)
    tol = 1e-9

    def between(x, a, b):
        return (x >= a - tol) & (x <= b + tol)

    for level, slots in (
        (-xs.h_mm, xs.slots_mm),
        (xs.t_mm + xs.upper_h_mm if xs.upper_h_mm else None, xs.upper_slots_mm),
    ):
        if level is not None:
            ground = abs(z - level) < tol
            for a, b in slots:
                ground &= ~between(x, a, b)
            labels[ground] = 0
    for a, b in xs.coplanar_mm:
        labels[between(x, a, b) & between(z, 0, xs.t_mm)] = 0
    for i, (a, b, y) in enumerate(xs.conductors(), 1):
        cut = (z - y) * xs.undercut_mm / (2 * max(xs.t_mm, tol))
        metal = between(x, a + cut, b - cut) & between(z, y, y + xs.t_mm)
        if np.any(labels[metal] >= 0):
            raise ValueError("Overlapping conductors in section")
        labels[metal] = i
    return labels


def _dielectric(xs, x, z):
    er = np.where((z < 0) | bool(xs.upper_h_mm), xs.er, 1.0)
    for a, b, value in xs.sheets:
        er = np.where((z > a) & (z < b), value, er)
    if xs.mask_mm:
        coat = z < xs.mask_base_mm
        for a, b, _ in xs.conductors():
            coat |= (x > a - xs.mask_mm) & (x < b + xs.mask_mm) & (z < xs.t_mm + xs.mask_mm)
        er = np.where((z >= 0) & coat, xs.mask_er, er)
    return er


def _volume(x, z, eps):
    idx = np.arange(x.size * z.size).reshape(z.size, x.size)
    dx, dz = np.diff(x)[None, :], np.diff(z)[:, None]
    # Split each rectangular cell between its four edges.
    u, v = idx[:-1, :-1].ravel(), idx[:-1, 1:].ravel()
    w, r = idx[1:, :-1].ravel(), idx[1:, 1:].ravel()
    gx, gz = (eps * dz / dx / 2).ravel(), (eps * dx / dz / 2).ravel()
    i, j, g = np.r_[u, w, u, v], np.r_[v, r, w, r], np.r_[gx, gx, gz, gz]
    return sparse.coo_matrix(
        (np.r_[g, g, -g, -g], (np.r_[i, j, i, j], np.r_[i, j, j, i])), shape=(idx.size, idx.size)
    ).tocsr()


def _solve(xs, x, z, backend):
    xx, zz = np.meshgrid(x, z)
    if backend == "fem":
        from skfem import Basis, ElementTriP2, MeshTri, asm
        from skfem.models.poisson import laplace

        basis = Basis(MeshTri.init_tensor(x, z), ElementTriP2())
        labels = _labels(xs, *basis.doflocs)

        def stiffness(air):
            if air:
                return asm(laplace, basis)
            from skfem import BilinearForm
            from skfem.helpers import dot, grad

            @BilinearForm
            def form(u, v, w):
                return _dielectric(xs, *w.x) * dot(grad(u), grad(v))

            return asm(form, basis)

        indices = basis.nodal_dofs[0].reshape(x.size, z.size).T
    else:
        labels = _labels(xs, xx.ravel(), zz.ravel())
        indices = np.arange(labels.size).reshape(xx.shape)
        eps = _dielectric(xs, *np.meshgrid((x[1:] + x[:-1]) / 2, (z[1:] + z[:-1]) / 2))

        def stiffness(air):
            return _volume(x, z, 1 if air else eps)

    n = len(xs.conductors())
    free = labels < 0
    matrices = []
    fields = []
    for air in (True, False):
        k = stiffness(air)
        phi = (labels[:, None] == np.arange(1, n + 1)).astype(float)
        rhs = -(k @ phi)[free]
        phi[free] = spsolve(k[free][:, free].tocsc(), rhs).reshape(-1, n)
        cap = EPS0 * (phi.T @ (k @ phi))
        matrices.append((cap + cap.T) / 2)
        fields.append(phi[indices, 0])
    return matrices, fields


def _compute(xs, backend, res, fields):
    x, z = _mesh(xs, res)
    (air, cap), (vacuum, phi) = _solve(xs, x, z, backend)
    inductance = np.linalg.inv(air) / C**2

    def mode(v):
        q = np.array(v) / np.linalg.norm(v)
        return math.sqrt((q @ inductance @ q) / (q @ cap @ q))

    result = {
        **tags("field_2d_" + backend),
        "backend": backend,
        "warnings": ["overlapping_coplanar_pour_omitted"] if xs.ignored_overlapping_pour else [],
        "c0_f_m": air.tolist(),
        "c_f_m": cap.tolist(),
        "l_h_m": inductance.tolist(),
        "z0_ohm": math.sqrt(inductance[0, 0] / cap[0, 0]),
        "eps_eff": float(cap[0, 0] / air[0, 0]),
    }
    if len(cap) == 2:
        result.update(
            z_odd_ohm=mode([1, -1]), z_even_ohm=mode([1, 1]), z_diff_ohm=2 * mode([1, -1])
        )
    if fields:

        def magnitude(v):
            return np.hypot(*np.gradient(v, z * 0.001, x * 0.001))

        e = magnitude(phi)
        h = magnitude(vacuum) * EPS0 * C * math.sqrt(result["eps_eff"])
        metal = _labels(xs, *np.meshgrid(x, z)) >= 0
        result["fields"] = dict(
            x_mm=x.tolist(),
            z_mm=z.tolist(),
            phi_v=phi.tolist(),
            e_v_m=e.tolist(),
            h_a_m=h.tolist(),
            sheet_j_a_m=np.where(metal, 2 * h, 0).tolist(),
            poynting_w_m2=(e * h * 0.5).tolist(),
        )
    return result


def solve_cross_section(
    xs: CrossSection2D,
    *,
    backend="auto",
    resolution=10,
    fields=False,
    cache_dir=None,
    cache_size=128,
):
    if backend == "auto":
        backend = "fem" if find_spec("skfem") else "fvm"
    if backend not in ("fvm", "fem") or not 3 <= resolution <= 60:
        raise ValueError("Invalid mesh resolution or field backend")
    if min(xs.width_mm, xs.h_mm, xs.er) <= 0 or xs.t_mm < 0:
        raise ValueError("Invalid section dimensions")

    def quant(v):
        if isinstance(v, float):
            return round(v, 7)
        if isinstance(v, (tuple, list)):
            return [quant(i) for i in v]
        return v

    key = json.dumps(
        ["v2", backend, resolution, fields, *map(quant, asdict(xs).values())], allow_nan=False
    )
    home = Path(os.getenv("EPRJPHYS_HOME", Path.home() / ".eprjphys"))
    folder = Path(cache_dir or home / "xs_cache")
    path = folder / (hashlib.sha256(key.encode()).hexdigest() + ".json")
    if cache_size:
        with contextlib.suppress(OSError, ValueError):
            data = json.loads(path.read_bytes())
            path.touch()
            return data
    result = _compute(xs, backend, resolution, fields)
    if cache_size:
        with contextlib.suppress(OSError):
            folder.mkdir(parents=True, exist_ok=True)
            with tempfile.NamedTemporaryFile(dir=folder, delete=False) as stream:
                stream.write(json.dumps(result, allow_nan=False).encode())
            os.replace(stream.name, path)
            for old in sorted(
                folder.glob("[0-9a-f]" * 64 + ".json"), key=lambda p: p.stat().st_mtime_ns
            )[:-cache_size]:
                old.unlink()
    return result


def axisymmetric_capacitance(
    inner_mm, outer_mm, er, *, backend="fvm", resolution=28, pad_thickness_mm=None
):
    """Axisymmetric Laplace benchmark (F/m) or coplanar annular pad (F).

    Integrate 2*pi*r*epsilon*|grad phi|² on the meridional half section.
    The pad model includes the mirror half and truncates the fringe at six gaps.
    """
    if not 0 < inner_mm < outer_mm or er < 1 or backend not in ("fvm", "fem"):
        raise ValueError("Check axisymmetric section and backend")
    if pad_thickness_mm is None:
        x = np.geomspace(inner_mm, outer_mm, resolution + 1)
        z = np.linspace(0, 1, 5)

        def fixed(r, y):
            return np.isclose(r, inner_mm), np.isclose(r, outer_mm)

        length_scale = 1.0
    else:
        gap = outer_mm - inner_mm
        top = pad_thickness_mm / 2
        x = _axis([0, inner_mm, outer_mm, outer_mm + 6 * gap], gap, resolution)
        z = _axis([0, top, top + 6 * gap], gap, resolution)

        def fixed(r, y):
            return (r <= inner_mm + 1e-9) & (y <= top + 1e-9), (r >= outer_mm - 1e-9) & (
                y <= top + 1e-9
            )

        length_scale = 0.002
    if backend == "fem":
        from skfem import Basis, BilinearForm, ElementTriP2, MeshTri, asm
        from skfem.helpers import dot, grad

        basis = Basis(MeshTri.init_tensor(x, z), ElementTriP2())

        @BilinearForm
        def energy(u, v, w):
            return w.x[0] * dot(grad(u), grad(v))

        matrix = asm(energy, basis)
        pos, neg = fixed(*basis.doflocs)
    else:
        matrix = _volume(x, z, (x[1:] + x[:-1])[None, :] / 2)
        pos, neg = fixed(*[a.ravel() for a in np.meshgrid(x, z)])
    free = ~(pos | neg)
    phi = pos.astype(float)
    phi[free] = spsolve(matrix[free][:, free], -(matrix @ phi)[free])
    return float(phi @ (matrix @ phi) * length_scale * 2 * np.pi * EPS0 * er)
