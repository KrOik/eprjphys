"""Radiation, natural/forced convection correlations, heat balance, via geometry, and hotspot extraction."""

from __future__ import annotations

import math
from bisect import bisect_left, bisect_right

import numpy as np
import shapely
from shapely.geometry import Polygon

from eprjphys.core.ir import Via
from eprjphys.core.units import mm_to_m
from eprjphys.solvers.dc_ir_25d import ViaSpec
from eprjphys.solvers.thermal_specs import (
    _AIR_K_300K,
    _AIR_K_EXP,
    _AIR_NU_300K,
    _AIR_NU_EXP,
    _AIR_PR,
    _CONVECTION_ORIENTATIONS,
    _MIN_CONVECTION_RISE_C,
    CELSIUS_TO_KELVIN,
    GRAVITY_M_PER_S2,
    STEFAN_BOLTZMANN,
    ConvectionOrientation,
    Thermal25DResult,
    ThermalHotspot,
    ThermalMaterialProps,
    ThermalViaSpec,
)


def linearized_radiation_h(
    surface_temp_c: np.ndarray | float,
    ambient_temp_c: float,
    emissivity: float,
) -> np.ndarray:
    """Exact secant linearized radiation coefficient h_rad (W/(m^2*K)) in Kelvin.

    Satisfies `h_rad * (T_s - T_amb) == emissivity * sigma * (T_s_K^4 - T_amb_K^4)`
    and reduces identically to `4 * emissivity * sigma * T_amb_K^3` as `T_s -> T_amb`.
    """
    t_a_k = float(ambient_temp_c) + CELSIUS_TO_KELVIN
    if not math.isfinite(t_a_k) or t_a_k <= 0.0:
        raise ValueError("ambient_temp_c must be finite and above absolute zero.")
    t_s_k = np.asarray(surface_temp_c, dtype=np.float64) + CELSIUS_TO_KELVIN
    return emissivity * STEFAN_BOLTZMANN * (t_s_k + t_a_k) * (t_s_k * t_s_k + t_a_k * t_a_k)


def ipc2152_natural_convection_h(
    temp_rise_c: np.ndarray | float,
    char_length_m: float,
    orientation: ConvectionOrientation | str = "horizontal_up",
    *,
    ambient_temp_c: float = 25.0,
) -> np.ndarray:
    """Temperature-dependent free-air natural convection coefficient h (W/(m^2*K)).

    Uses classic laminar/turbulent external free-convection correlations (Incropera &
    DeWitt, 7th ed., Sec. 9.6) with dry-air properties evaluated at the film temperature
    `T_f = T_amb + dT / 2`, matching the still-air conditions of IPC-2152 test boards:

    * ``"horizontal_up"`` (hot surface facing up): ``Nu = max(0.54 Ra^1/4, 0.15 Ra^1/3)``
    * ``"horizontal_down"`` (hot surface facing down): ``Nu = 0.52 Ra^1/5``
    * ``"vertical"``: Churchill-Chu full-range ``Nu = (0.825 + 0.387 Ra^1/6 / psi)^2``

    with ``Ra = g * beta * dT * L^3 / (nu * alpha)`` and ``beta = 1 / T_f``. For horizontal
    plates ``L`` should be ``area / perimeter``; for vertical plates the plate height.
    The rise is floored at a small positive value so ``h`` stays finite as ``dT -> 0``.
    """
    if char_length_m <= 0.0 or not math.isfinite(char_length_m):
        raise ValueError("char_length_m must be a positive finite length in meters.")
    if orientation not in _CONVECTION_ORIENTATIONS:
        raise ValueError(
            f"Unsupported convection orientation {orientation!r}; expected one of "
            f"{sorted(_CONVECTION_ORIENTATIONS)}."
        )

    if not math.isfinite(ambient_temp_c) or float(ambient_temp_c) <= -CELSIUS_TO_KELVIN:
        raise ValueError("ambient_temp_c must be finite and above absolute zero.")
    d_t = np.maximum(np.abs(np.asarray(temp_rise_c, dtype=np.float64)), _MIN_CONVECTION_RISE_C)
    t_film_k = float(ambient_temp_c) + CELSIUS_TO_KELVIN + 0.5 * d_t
    t_ratio = t_film_k / 300.0
    nu = _AIR_NU_300K * t_ratio**_AIR_NU_EXP
    k_air = _AIR_K_300K * t_ratio**_AIR_K_EXP
    alpha = nu / _AIR_PR
    rayleigh = GRAVITY_M_PER_S2 * (1.0 / t_film_k) * d_t * char_length_m**3 / (nu * alpha)

    if orientation == "horizontal_up":
        nusselt = np.maximum(0.54 * rayleigh**0.25, 0.15 * rayleigh ** (1.0 / 3.0))
    elif orientation == "horizontal_down":
        nusselt = 0.52 * rayleigh**0.2
    else:
        psi = (1.0 + (0.492 / _AIR_PR) ** (9.0 / 16.0)) ** (8.0 / 27.0)
        nusselt = (0.825 + 0.387 * rayleigh ** (1.0 / 6.0) / psi) ** 2
    return np.asarray(nusselt * k_air / char_length_m, dtype=np.float64)


def plate_rayleigh(rise_c: float, length_m: float, ambient_c: float) -> float:
    """Diagnostic Rayleigh number at the mean film temperature of a plate."""
    film_k = ambient_c + CELSIUS_TO_KELVIN + 0.5 * rise_c
    nu = _AIR_NU_300K * (film_k / 300.0) ** _AIR_NU_EXP
    return GRAVITY_M_PER_S2 * abs(rise_c) * length_m**3 * _AIR_PR / (film_k * nu**2)


def pcb_natural_convection_h(
    temp_rise_c: np.ndarray | float,
    char_length_m: float,
    orientation: ConvectionOrientation | str = "horizontal_up",
    *,
    ambient_temp_c: float = 25.0,
    half_short_side_m: float | None = None,
) -> np.ndarray:
    """Mean free-air h (W/m²/K) for unobstructed isothermal plates.

    A. Jaffer (2023), https://www.mdpi.com/2673-7264/3/1/148, horizontal
    formulas in the summary and Churchill-Chu Eq. (2) for vertical plates.
    Reported Ra ranges are 1–1e12 upward and vertical, 1e6–1e12 downward.
    Smaller plates can require extrapolation, especially on the underside.
    Applying these averages cell by cell to a nonisothermal PCB is approximate.

    Supply height for vertical plates and area/perimeter for horizontal ones.
    For the stable face supply half the rectangle's short side (Jaffer §16).
    When only A/P is available, assume a square with half-side 2A/P.
    """
    if char_length_m <= 0.0 or not math.isfinite(char_length_m):
        raise ValueError("char_length_m must be a positive finite length in meters.")
    if orientation not in _CONVECTION_ORIENTATIONS:
        raise ValueError(f"Unsupported convection orientation {orientation!r}.")
    rise = np.asarray(temp_rise_c, dtype=np.float64)
    film_k = float(ambient_temp_c) + CELSIUS_TO_KELVIN + 0.5 * rise
    if not np.all(np.isfinite(film_k) & (film_k > 0.0)):
        raise ValueError("Film temperature must be positive and finite in kelvin.")
    nu = _AIR_NU_300K * (film_k / 300.0) ** _AIR_NU_EXP
    k_air = _AIR_K_300K * (film_k / 300.0) ** _AIR_K_EXP
    ra = GRAVITY_M_PER_S2 * np.abs(rise) * char_length_m**3 * _AIR_PR / (film_k * nu**2)
    if orientation == "vertical":
        psi = (1.0 + (0.492 / _AIR_PR) ** (9.0 / 16.0)) ** (8.0 / 27.0)
        nusselt = (0.825 + 0.387 * ra ** (1.0 / 6.0) / psi) ** 2
    else:
        nu0_up = 2.0 / math.pi
        nu_up = nu0_up * (
            math.sqrt(1.0 - 1.0 / math.sqrt(8.0)) + 0.5 * (nu0_up * ra) ** (1.0 / 6.0)
        ) ** 2
        nu0_vertical = 8.0**1.25 / math.pi**2
        p = math.sqrt(1.0 / 3.0)
        xi = (1.0 + (0.5 / _AIR_PR) ** p) ** (1.0 / p)
        if half_short_side_m is None:
            half_short_side_m = 2.0 * char_length_m
        if not math.isfinite(half_short_side_m) or half_short_side_m <= 0.0:
            raise ValueError("half_short_side_m must be positive and finite.")
        ratio = half_short_side_m / char_length_m
        ra_down = ra * ratio**3
        nu_down = nu0_vertical / 4.0 + nu0_vertical**1.2 / 2.0**1.4 * (ra_down / xi) ** 0.2
        unstable = rise >= 0.0 if orientation == "horizontal_up" else rise < 0.0
        nusselt = np.where(unstable, nu_up, nu_down / ratio)
    return np.asarray(nusselt * k_air / char_length_m, dtype=np.float64)


def _blend_mixed_convection_h(
    h_forced: float | np.ndarray,
    h_natural: float | np.ndarray,
) -> float | np.ndarray:
    """Churchill-Usagi cubic blend for assisting/transverse mixed convection."""
    blended = (
        np.asarray(h_forced, dtype=np.float64) ** 3 + np.asarray(h_natural, dtype=np.float64) ** 3
    ) ** (1.0 / 3.0)
    if np.ndim(h_forced) == 0 and np.ndim(h_natural) == 0:
        return float(blended)
    return np.asarray(blended, dtype=np.float64)


def heat_balance_ok(th_res: Thermal25DResult) -> bool:
    """Check whether thermal global heat balance error is within tolerance."""
    err = float(th_res.heat_balance_error_w)
    if not math.isfinite(err):
        return False
    tol_w = max(1.0e-7, 1.0e-4 * abs(float(th_res.total_power_w)))
    return abs(err) <= tol_w


def pcb_forced_convection_h(
    airflow_m_per_s: float,
    char_length_m: float,
    *,
    ambient_temp_c: float = 25.0,
    temp_rise_c: float | np.ndarray = 0.0,
) -> float | np.ndarray:
    """Mean forced-only h (W/m²/K) over a smooth isothermal flat plate.

    Çengel, Introduction to Thermodynamics and Heat Transfer, 2nd ed.,
    p. 567, external parallel flow. L is the actual streamwise distance.
    Laminar Pr >= 0.6, transition at Re_L = 5e5, combined laminar/turbulent
    correlation through Re_L = 1e7 for 0.6 <= Pr <= 60. Air properties are
    evaluated at film temperature T_f = ambient_temp_c + 0.5 * temp_rise_c.
    Assumes forced flow dominates buoyancy (Gr/Re² << 1), no impinging jets.
    """
    u = float(airflow_m_per_s)
    if not math.isfinite(u) or u < 0.0:
        raise ValueError("airflow_m_per_s must be finite and nonnegative.")
    flow_len_m = float(char_length_m)
    if not math.isfinite(flow_len_m) or flow_len_m <= 0.0:
        raise ValueError("char_length_m must be a positive finite streamwise length.")
    is_scalar = np.ndim(temp_rise_c) == 0
    rise = np.asarray(temp_rise_c, dtype=np.float64)
    film_k = float(ambient_temp_c) + CELSIUS_TO_KELVIN + 0.5 * rise
    if not np.all(np.isfinite(film_k) & (film_k > 0.0)):
        raise ValueError("Film temperature must be positive and finite in kelvin.")
    t_ratio = film_k / 300.0
    nu = _AIR_NU_300K * t_ratio**_AIR_NU_EXP
    k_air = _AIR_K_300K * t_ratio**_AIR_K_EXP
    re_l = u * flow_len_m / nu
    if np.any(re_l > 1.0e7):
        raise ValueError("Flat-plate forced convection requires Re_L <= 1e7.")
    pr_13 = _AIR_PR ** (1.0 / 3.0)
    nu_lam = 0.664 * np.sqrt(re_l) * pr_13
    nu_turb = (0.037 * (re_l**0.8) - 871.0) * pr_13
    nu_forced = np.where(re_l <= 5.0e5, nu_lam, nu_turb)
    h_forced = nu_forced * k_air / flow_len_m
    if is_scalar:
        return float(h_forced)
    return np.asarray(h_forced, dtype=np.float64)


# IPC-2152 calibration preset: single external 1 oz trace on a 1.78 mm (0.070 in) bare
# polyimide-class test board (k ~ 0.15 W/(m*K), no copper planes) in still air, both faces
# convecting as a vertical plate with an effective boundary-layer length of 2 mm. With
# `use_temp_dependent_convection=True` this reproduces the external IPC-2152 trace chart
# (`ipc2152_approx_current_a`, internal=False) within +/-15% for 0.5-4 mm widths at
# dT = 10-30 C (see tests/test_solver_v02.py).
IPC2152_TEST_BOARD_THICKNESS_MM: float = 1.78
IPC2152_TEST_BOARD_PROPS: ThermalMaterialProps = ThermalMaterialProps(
    k_fr4_xy_w_per_mk=0.15,
    k_fr4_z_w_per_mk=0.15,
    emissivity=0.9,
    include_radiation=True,
    use_temp_dependent_convection=True,
    convection_char_length_m=2.0e-3,
    convection_orientation="vertical",
)


def _default_convection_char_length_m(
    x_coords_mm: np.ndarray,
    y_coords_mm: np.ndarray,
    dx_mm: float,
    dy_mm: float,
    orientation: str,
) -> float:
    """Characteristic length from the solver grid extent (A/P horizontal, height vertical)."""
    width_m = mm_to_m(len(x_coords_mm) * dx_mm)
    height_m = mm_to_m(len(y_coords_mm) * dy_mm)
    if orientation == "vertical":
        return max(height_m, 1.0e-4)
    return max((width_m * height_m) / (2.0 * (width_m + height_m)), 1.0e-4)


def _coerce_thermal_via(item: ThermalViaSpec | ViaSpec | Via) -> ThermalViaSpec:
    if isinstance(item, ThermalViaSpec):
        return item
    if isinstance(item, (ViaSpec, Via)):
        return ThermalViaSpec(
            x_mm=float(item.x_mm),
            y_mm=float(item.y_mm),
            drill_mm=float(item.drill_mm),
            start_layer=item.start_layer,
            end_layer=item.end_layer,
            plating_m=float(item.plating_m),
            fill_k_w_per_mk=item.fill_k_w_per_mk,
            count=1,
        )
    raise TypeError(f"Unsupported thermal via type: {type(item)!r}")


def _via_wall_samples(via: ThermalViaSpec, xe: np.ndarray, ye: np.ndarray):
    """Split the outside of the plated barrel at grid lines, in board millimetres.

    The specified drill diameter is the plating OD. A smooth circle uses exact
    arcs. A routed slot uses the actual straight/faceted drill outline. Return
    one contact point per interval plus its length, without a board-sized mask.
    """
    x, y, radius = via.x_mm, via.y_mm, via.drill_mm / 2

    def crossings(edges, lo, hi):
        return edges[edges.searchsorted(lo, "right") : edges.searchsorted(hi)]

    outline = np.asarray(via.drill_outline_mm, dtype=float)
    if len(outline) >= 3 and not np.allclose(
        np.linalg.norm(outline - (x, y), axis=1), radius, atol=1e-10, rtol=1e-9
    ):
        poly = Polygon(outline)
        ring = poly.exterior
        # Orient counter-clockwise so the right normal points into the land.
        vertices = np.asarray(ring.coords)
        if not ring.is_ccw:
            vertices = vertices[::-1]
        samples, lengths = [], []
        for p, q in zip(vertices[:-1], vertices[1:], strict=True):
            d = q - p
            length = math.hypot(*d)
            if length == 0:
                continue
            cuts = [0.0, 1.0]
            for axis, edges in enumerate((xe, ye)):
                if d[axis] != 0:
                    lo, hi = sorted((p[axis], q[axis]))
                    cuts.extend((crossings(edges, lo, hi) - p[axis]) / d[axis])
            t = np.unique(cuts)
            mid = p + (0.5 * (t[1:] + t[:-1]))[:, None] * d
            # When the wall lies on a grid line, choose the cell outside the hole.
            samples.append(np.nextafter(mid, mid + (d[1], -d[0])))
            lengths.append(length * np.diff(t))
        if not samples:
            raise ValueError("Empty thermal drill outline.")
        points = np.concatenate(samples)
        weight = np.concatenate(lengths)
    else:
        a = np.arccos(np.clip((crossings(xe, x - radius, x + radius) - x) / radius, -1, 1))
        b = np.arcsin(np.clip((crossings(ye, y - radius, y + radius) - y) / radius, -1, 1))
        # Split at extrema too, so tangency to a grid line cannot move a whole arc.
        quadrants = np.linspace(0, math.tau, 5)
        t = np.unique(np.r_[quadrants, a, math.tau - a, b % math.tau, math.pi - b])
        mid = (t[1:] + t[:-1]) * 0.5
        points = (x, y) + radius * np.column_stack((np.cos(mid), np.sin(mid)))
        weight = radius * np.diff(t)

    col = np.searchsorted(xe, points[:, 0], side="right") - 1
    row = np.searchsorted(ye, points[:, 1], side="right") - 1
    inside = (col >= 0) & (col < len(xe) - 1) & (row >= 0) & (row < len(ye) - 1)
    return row[inside], col[inside], points[inside], weight[inside]


def _via_contact_nodes(node_ids, graph, start, row, col, points):
    """Pick the copper touching each arc, including a secondary land in a split cell."""
    nodes = node_ids[row, col]
    if graph is None or not graph.secondary_cells.size:
        return nodes
    cells = row * node_ids.shape[1] + col
    lo = np.searchsorted(graph.secondary_cells, cells)
    hi = np.searchsorted(graph.secondary_cells, cells, side="right")
    split = np.flatnonzero(hi > lo)
    if not split.size:
        return nodes
    # Only compare an arc to fragments in its own cut cell. Vectorizing the
    # nearest-piece search keeps a board with thousands of plated holes from
    # doing an independent GEOS call per arc and copper layer.
    count = hi[split] - lo[split]
    idx = np.repeat(np.arange(len(split)), count)
    offset = np.cumsum(count) - count
    parts = lo[split][idx] + np.arange(len(idx)) - offset[idx]
    probes = shapely.points(points[split])
    distances = shapely.distance(graph.secondary_parts[parts], probes[idx])
    primary = shapely.distance(graph.primary_parts[lo[split]], probes)
    shortest = np.minimum.reduceat(distances, offset)
    # Stable ties retain the primary, then the first secondary fragment.
    contenders = np.where(distances == shortest[idx], parts, len(graph.secondary_cells))
    nearest = np.minimum.reduceat(contenders, offset)
    hit = shortest < primary
    nodes[split[hit]] = start + nearest[hit]
    return nodes


def _contact_intersection_areas(parts, contact):
    """Area of each split fragment in contact with a possibly large pad array."""
    if contact.geom_type != "MultiPolygon" or len(contact.geoms) < 16:
        return shapely.area(shapely.intersection(parts, contact))
    # A MultiPolygon has disjoint interiors. Intersect each candidate pair
    # independently instead of overlaying the entire BGA for every fragment.
    lands = shapely.get_parts(contact)
    owner, land = shapely.STRtree(lands).query(parts)
    areas = shapely.area(shapely.intersection(parts[owner], lands[land]))
    return np.bincount(owner, weights=areas, minlength=len(parts))


def _extract_thermal_hotspots(
    layer_names: tuple[str, ...],
    x_coords_mm: np.ndarray,
    y_coords_mm: np.ndarray,
    dx_mm: float,
    dy_mm: float,
    temperature_c: np.ndarray,
    ambient_temp_c: float,
    power_map_w: np.ndarray,
    top_n: int,
    min_separation_mm: float,
    board_area_fraction: np.ndarray | None = None,
) -> list[ThermalHotspot]:
    if top_n <= 0:
        return []
    n_layers, ny, nx = temperature_c.shape
    t_flat = temperature_c.ravel()
    valid_mask = np.isfinite(temperature_c)
    if board_area_fraction is not None:
        valid_mask = valid_mask & (board_area_fraction > 0.0)[None, :, :]
    valid_flat = valid_mask.ravel()
    t_key = np.where(valid_flat, -np.round(t_flat, 6), np.inf)
    sep_sq = min_separation_mm * min_separation_mm
    cell_area_mm2 = dx_mm * dy_mm
    min_pitch = max(min(dx_mm, dy_mm), 1e-6)
    max_suppressed = int(math.ceil(math.pi * (min_separation_mm / min_pitch + 2.0) ** 2))
    k_cand = min(t_flat.size, max(2048, top_n * max_suppressed * 2))

    def _scan_order(indices_iter) -> list[ThermalHotspot]:
        found: list[ThermalHotspot] = []
        suppressed = np.zeros((n_layers, ny, nx), dtype=bool)
        sup_flat = suppressed.ravel()
        x_list = x_coords_mm.tolist()
        y_list = y_coords_mm.tolist()
        for flat_idx_raw in indices_iter:
            flat_idx = int(flat_idx_raw)
            if not valid_flat[flat_idx] or sup_flat[flat_idx]:
                continue
            l_idx, rem = divmod(flat_idx, ny * nx)
            r, c = divmod(rem, nx)
            x_val = float(x_list[c])
            y_val = float(y_list[r])

            t_val = float(temperature_c[l_idx, r, c])
            found.append(
                ThermalHotspot(
                    rank=len(found) + 1,
                    layer=layer_names[l_idx],
                    x_mm=x_val,
                    y_mm=y_val,
                    temperature_c=t_val,
                    temp_rise_c=t_val - ambient_temp_c,
                    local_power_w_per_mm2=float(power_map_w[l_idx, r, c] / cell_area_mm2),
                )
            )
            if len(found) >= top_n:
                break
            if sep_sq > 0.0:
                c_lo = bisect_left(x_list, x_val - min_separation_mm)
                c_hi = bisect_right(x_list, x_val + min_separation_mm)
                r_lo = bisect_left(y_list, y_val - min_separation_mm)
                r_hi = bisect_right(y_list, y_val + min_separation_mm)
                dx2 = (x_coords_mm[c_lo:c_hi] - x_val) ** 2
                dy2 = (y_coords_mm[r_lo:r_hi] - y_val) ** 2
                suppressed[l_idx, r_lo:r_hi, c_lo:c_hi] |= (dy2[:, None] + dx2[None, :]) < sep_sq
        return found

    if t_flat.size > k_cand * 2:
        part = np.argpartition(t_key, k_cand - 1)[:k_cand]
        cutoff = float(np.max(t_key[part]))
        strict_ids = np.flatnonzero(t_key < cutoff)
        strict_sorted = strict_ids[np.argsort(t_key[strict_ids], kind="stable")] if len(strict_ids) else strict_ids
        need_ties = max(0, k_cand - len(strict_sorted))
        tie_ids = np.flatnonzero(t_key == cutoff)[: max(need_ties, top_n * max_suppressed)]
        hotspots = _scan_order(np.concatenate([strict_sorted, tie_ids]))
        if len(hotspots) >= top_n:
            return hotspots

    flat_order = np.lexsort((np.arange(t_flat.size), t_key))
    return _scan_order(flat_order)
