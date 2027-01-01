"""Junction capacitance priors, power waveform evaluation, breakpoints, and transient time grids."""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal

import numpy as np


@dataclass(frozen=True, slots=True)
class _BoardBranchCoupling:
    """One interconnect branch connecting an internal package node to PCB grid/foil nodes."""

    branch_kind: Literal["epad", "leads", "bga_inner", "bga_outer"]
    src_node_idx: int
    cell_ids: np.ndarray
    contact_nodes: np.ndarray
    cell_weights: np.ndarray
    g_cells: np.ndarray


@dataclass(frozen=True, slots=True)
class _JunctionNodeSpec:
    """Internal precomputed 2R or compact multi-node package coupling to the 2.5D board grid."""

    refdes: str
    layer: str
    layer_idx: int
    node_idx: int
    power_w: float
    theta_jb_c_per_w: float
    theta_jc_c_per_w: float | None
    heatsink_rth_c_per_w: float | None
    tj_max_c: float | None
    body_area_m2: float
    cell_ids: np.ndarray
    cell_weights: np.ndarray
    g_jb: float
    g_cells: np.ndarray
    case_char_length_m: float = 4.0e-3
    contact_nodes: np.ndarray | None = None
    case_emissivity: float | None = None
    package_capacitance_j_per_k: float | None = None
    solid_attached: bool = False
    network_topology: Literal["legacy_2r", "epad_leads", "bga", "leaded"] = "legacy_2r"
    top_node_idx: int | None = None
    internal_node_indices: tuple[int, ...] = ()
    internal_edges: tuple[tuple[int, int, float], ...] = ()
    board_branches: tuple[_BoardBranchCoupling, ...] = ()
    psi_jt_spec_c_per_w: float | None = None
    psi_jb_spec_c_per_w: float | None = None
    package_family: str | None = None


_PACKAGE_JUNCTION_CAPACITANCE_PRIORS_J_PER_K: tuple[tuple[str, float], ...] = (
    ("TO-247", 1.20),
    ("TO-220", 0.60),
    ("D2PAK", 0.45),
    ("TO-263", 0.45),
    ("DPAK", 0.25),
    ("TO-252", 0.25),
    ("SOT-223", 0.15),
    ("SOT-89", 0.08),
    ("POWERFLAT", 0.08),
    ("LFPAK", 0.12),
    ("DFN", 0.03),
    ("QFN", 0.05),
    ("BGA", 0.12),
    ("LQFP", 0.09),
    ("TQFP", 0.08),
    ("QFP", 0.09),
    ("SOIC", 0.06),
    ("SOP", 0.06),
    ("TSSOP", 0.04),
    ("MSOP", 0.025),
    ("SOT-23", 0.015),
    ("SC-70", 0.008),
    ("WLCSP", 0.008),
)


def estimate_junction_capacitance_j_per_k(
    package_family: str | None,
    body_area_m2: float,
) -> float:
    """Estimate lumped junction/package thermal capacitance (J/K) from family and footprint area.

    Uses physically grounded package-family priors blended with footprint area scaling
    (molded epoxy + silicon die + copper leadframe effective areal heat capacity ~630 J/(m^2*K)).
    """
    area_m2 = max(float(body_area_m2) if math.isfinite(body_area_m2) else 0.0, 1.0e-6)
    # Effective areal heat capacity for ~1 mm molded package with die + leadframe.
    area_est = 630.0 * area_m2
    fam_norm = (package_family or "").strip().upper().replace("_", "-")
    family_prior: float | None = None
    if fam_norm:
        for prefix, cap_val in _PACKAGE_JUNCTION_CAPACITANCE_PRIORS_J_PER_K:
            if prefix in fam_norm:
                family_prior = cap_val
                break
    if family_prior is not None:
        # Blend family baseline with footprint area so large QFN/BGA scale upward naturally.
        est = max(0.5 * family_prior, min(4.0 * family_prior, 0.5 * family_prior + 0.5 * area_est))
    else:
        est = area_est
    return float(min(5.0, max(0.005, est)))


def evaluate_power_waveform(
    waveform: Mapping[str, Any] | None,
    t_s: float,
) -> float:
    """Evaluate a non-negative dimensionless power scale factor at time ``t_s`` (seconds).

    Piecewise-constant waveforms follow Backward-Euler interval semantics on ``(t_{k-1}, t_k]``:
    a pulse spanning ``[t_start, t_end]`` is ON for ``t_start < t <= t_end`` (and at ``t == 0``
    if ``t_start == 0``), while a step at ``t_on > 0`` turns ON for ``t > t_on``.
    """
    if waveform is None:
        return 1.0
    wf_type = str(waveform.get("type", "constant")).strip().lower()
    t = float(t_s)
    if not math.isfinite(t) or t < 0.0:
        raise ValueError(f"Waveform evaluation time must be non-negative finite, got {t_s!r}.")

    def _nonneg(val: Any, default: float) -> float:
        out = default if val is None else float(val)
        if not math.isfinite(out) or out < 0.0:
            raise ValueError(f"Waveform scale must be non-negative finite, got {val!r}.")
        return out

    if wf_type == "constant":
        return _nonneg(waveform.get("scale"), 1.0)

    if wf_type == "step":
        t_on = _nonneg(waveform.get("t_on_s"), 0.0)
        on_s = _nonneg(waveform.get("on_scale", waveform.get("scale")), 1.0)
        off_s = _nonneg(waveform.get("off_scale"), 0.0)
        if t_on == 0.0:
            return on_s
        return on_s if t > t_on + 1.0e-15 else off_s

    if wf_type == "pulse":
        t_start = _nonneg(waveform.get("t_start_s"), 0.0)
        if waveform.get("t_end_s") is not None:
            t_end = _nonneg(waveform.get("t_end_s"), t_start)
        elif waveform.get("pulse_width_s") is not None:
            t_end = t_start + _nonneg(waveform.get("pulse_width_s"), 0.0)
        else:
            t_end = t_start
        on_s = _nonneg(waveform.get("on_scale", waveform.get("scale")), 1.0)
        off_s = _nonneg(waveform.get("off_scale"), 0.0)
        if t_end <= t_start:
            return off_s
        if t == 0.0:
            return on_s if t_start == 0.0 else off_s
        return on_s if (t > t_start + 1.0e-15 and t <= t_end + 1.0e-15) else off_s

    if wf_type == "duty_cycle":
        period = float(waveform.get("period_s") or 0.0)
        if not math.isfinite(period) or period <= 0.0:
            raise ValueError("duty_cycle waveform requires positive period_s.")
        duty = float(waveform.get("duty") if waveform.get("duty") is not None else 0.5)
        if not math.isfinite(duty) or duty < 0.0 or duty > 1.0:
            raise ValueError("duty_cycle waveform requires duty in [0, 1].")
        phase = _nonneg(waveform.get("phase_s"), 0.0)
        on_s = _nonneg(waveform.get("on_scale", waveform.get("scale")), 1.0)
        off_s = _nonneg(waveform.get("off_scale"), 0.0)
        if duty <= 0.0:
            return off_s
        if duty >= 1.0:
            return on_s
        on_dur = duty * period
        if t == 0.0:
            tau0 = (-phase) % period
            return on_s if tau0 < on_dur - 1.0e-15 else off_s
        rel = t - phase
        tau = rel % period
        if tau <= 1.0e-15:
            tau = period
        return on_s if tau <= on_dur + 1.0e-15 else off_s

    if wf_type == "cooldown":
        t_off = _nonneg(waveform.get("t_off_s"), 0.0)
        on_s = _nonneg(waveform.get("on_scale", waveform.get("scale")), 1.0)
        off_s = _nonneg(waveform.get("off_scale"), 0.0)
        if t == 0.0:
            return on_s if t_off >= 0.0 else off_s
        return off_s if t > t_off + 1.0e-15 else on_s

    if wf_type == "piecewise_linear":
        pts = waveform.get("points")
        if not isinstance(pts, Sequence) or len(pts) < 2:
            raise ValueError("piecewise_linear waveform requires at least 2 [time_s, scale] points.")
        ts = np.array([float(p[0]) for p in pts], dtype=np.float64)
        ys = np.array([float(p[1]) for p in pts], dtype=np.float64)
        if not (np.all(np.isfinite(ts)) and np.all(np.isfinite(ys))):
            raise ValueError("piecewise_linear points must be finite.")
        if np.any(ts < 0.0) or np.any(ys < 0.0) or np.any(np.diff(ts) <= 0.0):
            raise ValueError(
                "piecewise_linear points must have strictly increasing non-negative times "
                "and non-negative scales."
            )
        return float(np.interp(t, ts, ys))

    raise ValueError(f"Unknown waveform type: {wf_type!r}.")


def extract_waveform_breakpoints(
    waveform: Mapping[str, Any] | None,
    duration_s: float,
    *,
    max_breakpoints: int = 64,
) -> list[float]:
    """Return transition times strictly inside ``(0, duration_s)`` for a waveform."""
    if waveform is None or duration_s <= 0.0:
        return []
    wf_type = str(waveform.get("type", "constant")).strip().lower()
    pts: list[float] = []
    if wf_type == "step":
        t_on = float(waveform.get("t_on_s") or 0.0)
        if 0.0 < t_on < duration_s:
            pts.append(t_on)
    elif wf_type == "pulse":
        t_start = float(waveform.get("t_start_s") or 0.0)
        if waveform.get("t_end_s") is not None:
            t_end = float(waveform["t_end_s"])
        elif waveform.get("pulse_width_s") is not None:
            t_end = t_start + float(waveform["pulse_width_s"])
        else:
            t_end = t_start
        for val in (t_start, t_end):
            if 0.0 < val < duration_s:
                pts.append(val)
    elif wf_type == "cooldown":
        t_off = float(waveform.get("t_off_s") or 0.0)
        if 0.0 < t_off < duration_s:
            pts.append(t_off)
    elif wf_type == "duty_cycle":
        period = float(waveform.get("period_s") or 0.0)
        duty = float(waveform.get("duty") if waveform.get("duty") is not None else 0.5)
        phase = float(waveform.get("phase_s") or 0.0)
        if period > 0.0 and 0.0 < duty < 1.0:
            k_start = max(0, int(math.floor(-phase / period)))
            for k in range(k_start, k_start + max_breakpoints):
                t_rise = phase + k * period
                t_fall = t_rise + duty * period
                if t_rise >= duration_s:
                    break
                if 0.0 < t_rise < duration_s:
                    pts.append(t_rise)
                if 0.0 < t_fall < duration_s:
                    pts.append(t_fall)
                if len(pts) >= max_breakpoints:
                    break
    elif wf_type == "piecewise_linear":
        raw_pts = waveform.get("points") or ()
        for p in raw_pts:
            t_val = float(p[0])
            if 0.0 < t_val < duration_s:
                pts.append(t_val)
    return pts[:max_breakpoints]


def build_piecewise_uniform_time_grid(
    duration_s: float,
    *,
    dt_s: float | None = None,
    n_steps: int | None = None,
    time_grid_mode: str = "piecewise_uniform",
    breakpoints_s: Sequence[float] = (),
    steps_per_decade: int = 10,
    max_steps: int = 500,
) -> np.ndarray:
    """Build a strictly increasing time grid on ``[0, duration_s]``.

    In ``piecewise_uniform`` mode, multi-decade durations are partitioned into segments
    (at decade boundaries and exact waveform transition breakpoints), each subdivided with a
    uniform ``dt`` so Backward-Euler LU/AMG preconditioners are reused across every step in a
    segment.
    """
    dur = float(duration_s)
    if not math.isfinite(dur) or dur <= 0.0:
        raise ValueError("duration_s must be positive and finite.")
    cap_steps = max(1, int(max_steps))
    tol = 1.0e-12 * max(1.0, dur)

    clean_bps = sorted(
        {
            float(b)
            for b in breakpoints_s
            if math.isfinite(float(b)) and tol < float(b) < dur - tol
        }
    )

    if dt_s is not None:
        dt = float(dt_s)
        if not math.isfinite(dt) or dt <= 0.0:
            raise ValueError("dt_s must be positive and finite.")
        steps = max(1, int(math.ceil(dur / dt - 1.0e-12)))
        if steps > cap_steps:
            steps = cap_steps
            grid = np.linspace(0.0, dur, steps + 1, dtype=np.float64)
        else:
            grid_t = np.arange(1, steps, dtype=np.float64) * dt
            grid = np.r_[0.0, grid_t[grid_t < dur - tol], dur]
        if clean_bps:
            merged = np.sort(np.r_[grid, np.asarray(clean_bps, dtype=np.float64)])
            keep = [float(merged[0])]
            for v in merged[1:]:
                if float(v) - keep[-1] > tol:
                    keep.append(float(v))
            if dur - keep[-1] > tol:
                keep.append(dur)
            else:
                keep[-1] = dur
            grid = np.asarray(keep, dtype=np.float64)
        return grid

    if time_grid_mode == "uniform":
        steps = 20 if n_steps is None else int(n_steps)
        if steps < 1:
            raise ValueError("n_steps must be at least 1.")
        steps = min(steps, cap_steps)
        if not clean_bps:
            return np.linspace(0.0, dur, steps + 1, dtype=np.float64)
        # Partition [0, dur] at breakpoints, allocating steps proportionally while keeping
        # uniform dt inside every segment.
        edges = [0.0, *clean_bps, dur]
        n_segs = len(edges) - 1
        eff_steps = max(steps, n_segs)
        seg_steps = [1] * n_segs
        rem = max(0, min(eff_steps, cap_steps) - n_segs)
        if rem > 0:
            lengths = [edges[i + 1] - edges[i] for i in range(n_segs)]
            alloc = [int(math.floor(rem * (L / dur))) for L in lengths]
            for i in range(n_segs):
                seg_steps[i] += alloc[i]
            leftover = rem - sum(alloc)
            order = sorted(range(n_segs), key=lambda i: lengths[i], reverse=True)
            for idx in range(leftover):
                seg_steps[order[idx % n_segs]] += 1
        pts_out = [0.0]
        for i, cnt in enumerate(seg_steps):
            seg = np.linspace(edges[i], edges[i + 1], cnt + 1, dtype=np.float64)
            pts_out.extend(seg[1:].tolist())
        return np.asarray(pts_out, dtype=np.float64)

    # Piecewise-uniform multi-decade partitioning with exact waveform breakpoints.
    target_steps = (
        min(int(n_steps), cap_steps) if n_steps is not None else min(60, cap_steps)
    )
    if target_steps < 1:
        raise ValueError("n_steps must be at least 1.")

    # Choose initial segment edge: smallest non-zero breakpoint or multi-decade anchor.
    decade_edges: list[float] = []
    t_anchor = (
        min(clean_bps[0], dur)
        if clean_bps
        else (dur / 1000.0 if dur >= 1.0 else dur / 100.0)
    )
    t_cur = t_anchor
    while t_cur < dur * (1.0 - 1.0e-9):
        if t_cur > tol:
            decade_edges.append(t_cur)
        t_cur *= 10.0

    # Merge decade edges and waveform breakpoints, collapsing nearly-duplicate edges.
    raw_edges = sorted({*decade_edges, *clean_bps})
    edges = [0.0]
    for e in raw_edges:
        if e - edges[-1] > tol and dur - e > tol:
            edges.append(e)
    edges.append(dur)

    n_segs = len(edges) - 1
    # If too many segments for target_steps, keep breakpoints first and drop decade edges.
    if n_segs > target_steps:
        edges = [0.0]
        for e in clean_bps[: max(0, target_steps - 1)]:
            if e - edges[-1] > tol and dur - e > tol:
                edges.append(e)
        edges.append(dur)
        n_segs = len(edges) - 1

    # Distribute steps uniformly per segment (aiming for steps_per_decade when n_steps is None).
    if n_steps is None:
        per_seg = max(2, min(int(steps_per_decade), max(2, cap_steps // max(n_segs, 1))))
        seg_counts = [per_seg] * n_segs
        while sum(seg_counts) > cap_steps:
            idx = int(np.argmax(seg_counts))
            if seg_counts[idx] <= 1:
                break
            seg_counts[idx] -= 1
    else:
        base = max(1, target_steps // n_segs)
        seg_counts = [base] * n_segs
        rem = target_steps - sum(seg_counts)
        for i in range(max(0, rem)):
            seg_counts[i % n_segs] += 1

    pts_out = [0.0]
    for i, cnt in enumerate(seg_counts):
        seg = np.linspace(edges[i], edges[i + 1], cnt + 1, dtype=np.float64)
        pts_out.extend(seg[1:].tolist())
    return np.asarray(pts_out, dtype=np.float64)


def _first_crossing_time_s(
    times_s: np.ndarray,
    temps_c: np.ndarray,
    limit_c: float | None,
) -> float | None:
    """Return linearly interpolated first time ``temps_c`` reaches ``limit_c``, or None."""
    if limit_c is None or not math.isfinite(limit_c) or len(times_s) == 0:
        return None
    if float(temps_c[0]) >= limit_c:
        return float(times_s[0])
    for i in range(1, len(times_s)):
        t_hi = float(temps_c[i])
        if t_hi >= limit_c:
            t_lo = float(temps_c[i - 1])
            dt = float(times_s[i] - times_s[i - 1])
            if t_hi > t_lo and dt > 0.0:
                frac = (limit_c - t_lo) / (t_hi - t_lo)
                return float(times_s[i - 1] + frac * dt)
            return float(times_s[i])
    return None
