"""Solve signed branch, mixed-load and incremental limits from one response basis."""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

import numpy as np

from eprjphys.core.dc_precheck import EnvelopeSpec
from eprjphys.solvers.current_sensitivity import Response
from eprjphys.solvers.via_check import estimate_via_temp_rise_c


@dataclass(slots=True)
class _Block:
    """Rows are normalized to the corresponding limit (unitless per ampere)."""

    name: str
    matrix: np.ndarray
    leg: Response | None = None
    pins: list[str] | None = None

    def location(self, i: int) -> dict[str, Any]:
        assert self.leg is not None
        point = self.leg.vias[i] if self.name == "via" else self.leg.sections.location(i)
        return {"net": self.leg.net, **point}


def _first_peak(values: np.ndarray) -> int:
    """Prefer the first physical coordinate over a floating point tie on a long trace."""
    maximum = float(np.max(values))
    return int(np.argmax(values >= maximum * (1.0 - 1e-9)))


def _maximize_total(rows: np.ndarray) -> np.ndarray:
    """Maximize sum(x) for x >= 0 and |rows @ x| <= 1.

    The origin with slack variables is an exact feasible initial basis.
    A small dictionary simplex avoids a process-wide native solver thread
    pool inside the threaded Bridge. Only the active cuts enter this LP.
    Bland's rule resolves duplicate pad/section constraints deterministically.
    """
    n = rows.shape[1]
    m = 2 * len(rows)
    if m * n > 2_000_000:
        raise ValueError("allocation_budget")
    tab = np.ones((m + 1, n + 1))
    tab[:m, :n] = np.vstack((rows, -rows))
    tab[-1, :n] = -1.0
    tab[-1, -1] = 0.0
    basic, free = np.arange(n, n + m), np.arange(n)
    for _ in range(8 * (n + m) + 32):
        eligible = np.flatnonzero(tab[-1, :n] < -1e-10)
        if not len(eligible):
            values = np.zeros(m + n)
            values[basic] = np.maximum(0.0, tab[:m, -1])
            return values[:n]
        j = eligible[free[eligible].argmin()]
        candidates = np.flatnonzero(tab[:m, j] > 1e-12)
        if not len(candidates):
            raise ValueError("allocation_unbounded")
        ratio = tab[candidates, -1] / tab[candidates, j]
        ties = candidates[ratio <= ratio.min() + 1e-12]
        i = ties[basic[ties].argmin()]
        pivot = tab[i, j]
        col = tab[:, j].copy()
        tab[:, j] = 0.0
        tab[i, j] = 1.0
        tab[i] /= pivot
        col[i] = 0.0
        tab -= col[:, None] * tab[i]
        basic[i], free[j] = free[j], basic[i]
    raise ValueError("allocation_unresolved")


class Capacity:
    """Feasible DC loads i ≥ 0 satisfy |H i| ≤ 1 row by row.

    Assemble worst-pad drop rows rather than averaging pads. Including every
    power/ground pad pair computes max(VDD loss) + max(GND lift) exactly.
    """

    def __init__(self, spec: EnvelopeSpec, legs: list[Response]):
        self.spec = spec
        self.legs = legs
        self.invalid = {ref: (leg.net, why) for leg in legs for ref, why in leg.invalid.items()}
        self.active = [i for i, ref in enumerate(spec.loads) if ref not in self.invalid]
        self.transfer = sum(leg.transfer_mohm for leg in legs)
        self.blocks = []
        self.drop = []
        # A board with large supply and return pad arrays must not allocate
        # an unbounded Cartesian product in a worker.
        cells = sum(
            math.prod(len(leg.pin_names[spec.loads[i]]) for leg in legs) for i in self.active
        )
        if cells * len(spec.loads) > 12_000_000:
            raise ValueError("sensitivity_budget")
        for index in self.active:
            ref = spec.loads[index]
            a = legs[0]
            values = a.pin_mohm[ref]
            names = a.pin_names[ref]
            if len(legs) == 2:
                gnd = legs[1]
                values = (values[:, None, :] + gnd.pin_mohm[ref][None, :, :]).reshape(
                    -1, len(spec.loads)
                )
                names = [f"{p}/{q}" for p in names for q in gnd.pin_names[ref]]
            self.drop.append(_Block("drop", values / spec.plan.budget_mv, pins=names))
        for leg in legs:
            if len(leg.vias):
                limits = np.array([v["rating_a"] for v in leg.vias])
                self.blocks.append(_Block("via", leg.via / limits[:, None], leg))
            if len(leg.copper):
                block = leg.copper / leg.sections.rating_a[:, None]
                self.blocks.append(_Block("thermal_neck", block, leg))

    def _drop_location(self, direction: np.ndarray) -> tuple[_Block, int]:
        # Drop is distributed along the *whole* path. Highlight high-J copper,
        # not an invented single resistor with the entire voltage across it.
        ranked = []
        for block in self.blocks:
            leg = block.leg
            if block.name != "thermal_neck":
                continue
            areas = leg.sections.width_mm * leg.sections.thickness_mm
            density = np.abs(leg.copper @ direction) / areas
            idx = _first_peak(density)
            ranked.append((density[idx], block, idx))
        if ranked and max(r[0] for r in ranked) > 1e-9:
            _, block, idx = max(ranked, key=lambda row: row[0])
            return block, idx
        # A purely vertical connection may have no lateral copper cut.
        via = max(self.blocks, key=lambda b: np.max(np.abs(b.matrix @ direction)))
        return via, _first_peak(np.abs(via.matrix @ direction))

    def rating(self, direction: np.ndarray, background: np.ndarray | None = None) -> dict:
        """How far along the nonnegative ray b + x d can we go from a safe b?

        Signed sections can partially cancel. Taking abs(H) before combining
        columns would give incorrect parallel-path and return-current limits.
        """
        peaks = {}
        for block in self.drop + self.blocks:
            slope = block.matrix @ direction
            if background is None:
                utilization = np.abs(slope)
            else:
                used = block.matrix @ background
                if np.any(np.abs(used) > 1.0 + 1e-10):
                    return {"status": "background_exceeds", "i_max_a": 0.0}
                room = np.maximum(0.0, 1.0 - np.sign(slope) * used)
                if np.any((room <= 1e-12) & (np.abs(slope) > 1e-10)):
                    return {"status": "background_at_limit", "i_max_a": 0.0}
                utilization = np.abs(slope) / np.maximum(room, 1e-12)
            idx = _first_peak(utilization)
            value = float(utilization[idx])
            if value > max(1e-10, peaks.get(block.name, (0.0,))[0]):
                peaks[block.name] = (value, block, idx)
        if not peaks and background is not None:
            # Two co-located loads can have identical columns; moving a fixed
            # total between them cannot change any electrical constraint.
            return {"status": "unchanged", "i_max_a": None}
        if not peaks or not self.blocks:
            raise ValueError("unresolved_sections")
        name = max(peaks, key=lambda k: peaks[k][0])
        critical, block, idx = peaks[name]
        limit = 1.0 / critical
        if name == "drop":
            block, idx = self._drop_location(direction)
        point = block.location(idx)
        share = float(block.matrix[idx] @ direction)
        local_a = share * limit
        if background is not None:
            local_a += float(block.matrix[idx] @ background)
        point.update(
            current_a=abs(local_a) * point["rating_a"],
            sensitivity_a_per_a=abs(share) * point["rating_a"],
        )
        if point["kind"] == "copper":
            point.update(
                density_a_mm2=point["current_a"]
                * 1000
                / (point["width_mm"] * point["thickness_um"]),
                rise_c=self.spec.policy.max_trace_rise_c
                * (point["current_a"] / point["thermal_rating_a"]) ** point["current_exponent"],
            )
        else:
            point["rise_c"] = estimate_via_temp_rise_c(
                point["current_a"], point["rating_a"], self.spec.policy.max_via_rise_c
            )
        out = {
            "status": "estimated",
            "i_max_a": limit,
            "limiter": name,
            "bottleneck": point,
            **{
                f"i_{k}_a": 1.0 / peaks[k][0] if k in peaks else None
                for k in ("drop", "via", "thermal_neck")
            },
        }
        if "drop" in peaks:
            _, drop, i = peaks["drop"]
            out["drop_pin"] = drop.pins[i]
            out["drop_mv_per_a"] = abs(float(drop.matrix[i] @ direction)) * self.spec.plan.budget_mv
        return out

    def best_split(self, *, primary_only: bool = False) -> tuple[float, dict[str, float]]:
        """Maximum total over *all* feasible splits, solved by constraint generation.

        Add the most violated physical row for each block. Recheck the full
        operator to certify the proposed LP solution before publishing it.
        """
        active = [
            j for j in self.active if not primary_only or self.spec.loads[j] in self.spec.primary
        ]
        n = len(active)
        if not n:
            raise ValueError("missing_primary")
        limits = self.spec.load_limits_a if primary_only else {}
        if n == 1:
            j = active[0]
            total = self.rating(np.eye(len(self.spec.loads))[j])["i_max_a"]
            total = min(total, limits.get(self.spec.loads[j], total))
            return total, {self.spec.loads[j]: 1.0}
        rows = [b.matrix[0, active] for b in self.drop]
        for k, j in enumerate(active):
            if (limit := limits.get(self.spec.loads[j])) is not None:
                row = np.zeros(n)
                row[k] = 1 / limit
                rows.append(row)
        for _ in range(32):
            allocation = _maximize_total(np.asarray(rows))
            violated = False
            for block in self.drop + self.blocks:
                usage = np.abs(block.matrix[:, active] @ allocation)
                idx = int(usage.argmax())
                if usage[idx] > 1.0 + 1e-7:
                    rows.append(block.matrix[idx, active])
                    violated = True
            if not violated:
                total = float(allocation.sum())
                return total, {
                    self.spec.loads[j]: float(allocation[k]) / total for k, j in enumerate(active)
                }
        raise ValueError("allocation_unresolved")

    def shared(self) -> dict | None:
        """Identify the tightest common conductor, not just coincident routes."""
        if len(self.active) < 2:
            return None
        best, point = 1e-8, None
        for block in self.blocks:
            # The runner-up of *same-sign* currents measures common stress.
            m = block.matrix[:, self.active]
            for sign in (1.0, -1.0):
                ranked = np.partition(sign * m, -2, axis=1)[:, -2]
                idx = _first_peak(ranked)
                if ranked[idx] <= best:
                    continue
                best = ranked[idx]
                ids = np.argsort(-sign * m[idx])[:2]
                i, j = [self.active[k] for k in ids]
                point = {
                    **block.location(idx),
                    "refs": [self.spec.loads[i], self.spec.loads[j]],
                    "transfer_mohm": float(self.transfer[i, j]),
                    "current_shares": [
                        float(abs(m[idx, k]) * block.location(idx)["rating_a"]) for k in ids
                    ],
                }
        return point


def _ceil_mm(w: float) -> float:
    return math.ceil(w * 1000.0 - 1e-8) / 1000.0


def describe(spec: EnvelopeSpec, result: dict) -> dict:
    """Human-facing branch diagnosis and a local lower bound, not a layout guarantee."""
    point = result["bottleneck"]
    maximum = result["i_max_a"]
    kind = result["limiter"]
    target = 2.0 * maximum
    at = f"{point['net']} {point['layer']}（{point['x_mm']:.3f}, {point['y_mm']:.3f} mm）"
    fix = {"target_a": target, "requires_resolve": True}
    if point["kind"] == "via":
        n = max(1, math.ceil(2 * point["current_a"] / point["rating_a"] - 1e-8))
        if kind == "drop":
            n = max(n, 2)
        at += f"的 {point['via_id']}，孔径 {point['drill_mm']:.3f} mm"
        fix.update(min_parallel_vias=n, add_vias=n - 1)
        action = f"按均流估算，该孔处至少并联 {n} 个同规格孔（加 {n - 1} 个）"
    else:
        width = point["width_mm"]
        factor = (2 * point["current_a"] / point["thermal_rating_a"]) ** (
            point["current_exponent"] / point["width_exponent"]
        )
        if spec.policy.max_density_a_mm2:
            factor = max(factor, 2 * point["density_a_mm2"] / spec.policy.max_density_a_mm2)
        new_width = _ceil_mm(width * max(factor, 2.0 if kind == "drop" else 1.0))
        at += f"的 {width:.3f} mm 宽铜段"
        fix["min_width_mm"] = new_width
        action = f"保持铜厚，把该处铜宽加到至少 {new_width:.3f} mm"
    if kind == "drop":
        reason = (
            f"先碰到 {result['drop_pin']} 的 {spec.plan.budget_mv:g} mV 压降上限，负载可能欠压复位"
        )
        fix["max_path_mohm"] = spec.plan.budget_mv / target
        action += (
            f"，同时把整条路径电阻降至 {fix['max_path_mohm']:.3f} mΩ 以下"
            "（等厚铜全程加倍宽、过孔并联或缩短走线）"
        )
    elif kind == "via":
        reason = f"孔壁先升温 {point['rise_c']:.1f} °C，再加电流可能使孔壁过热"
    elif point["thermal_rating_a"] > point["rating_a"]:
        reason = f"先达到 {point['density_a_mm2']:.1f} A/mm² 的电流密度上限，细铜段容易局部过热"
    else:
        reason = f"细铜段先升温 {point['rise_c']:.1f} °C，再加电流容易局部过热"
    secondary = {
        k: label
        for k, label in (("drop", "压降"), ("via", "孔壁温升"), ("thermal_neck", "铜段载流"))
        if k != kind and (i := result[f"i_{k}_a"]) is not None and target > i * (1 + 1e-8)
    }
    if secondary:
        fix["other_constraints_at_2x"] = list(secondary)
        action += f"；原板的{'、'.join(secondary.values())}也会超限，需同时复核"
    path = f"{'+'.join(spec.sources)} → {result['ref']}"
    display = f"{maximum:.2f}" if maximum >= 0.1 else f"{maximum:.3g}"
    needed = f"{target:.2f}" if target >= 0.1 else f"{target:.3g}"
    return {
        "summary_zh": f"{path} 单支路铜路估算阈值 {display} A。{reason}。优先检查 {at}。",
        "fix_for_2x": {
            **fix,
            "action_zh": f"若需要 {needed} A，在嘉立创 EDA 中{action}，再复算全路径。",
        },
    }
