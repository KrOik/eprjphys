"""Via current-carrying capacity assessment and Top-N overload ranking."""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Literal

from eprjphys.core.payload import via_sort_key
from eprjphys.core.units import MIL_TO_METERS, mm_to_m
from eprjphys.solvers.analytical import (
    copper_resistivity,
    ipc2152_approx_current_a,
    via_barrel_resistance_ohm,
)
from eprjphys.solvers.dc_types import ViaCurrentResult

ViaStatus = Literal["OK", "WARNING", "OVERLOAD"]

# Conservative multiplier relative to external IPC-2152 trace correlation for plated via barrels.
# A standard 0.3 mm drill / 20 um plated via yields ~1.23 A at dT = 10 C (aligns with industry
# conservative design rules of ~1.0-1.4 A per 0.3 mm via).
_DEFAULT_BARREL_DERATING: float = 0.85


@dataclass(frozen=True, slots=True)
class ViaLoadSpec:
    """Standalone via geometry and current load input when not reading from DcIr25DResult."""

    via_id: str
    current_a: float
    drill_mm: float
    plating_m: float = 20.0e-6
    barrel_length_m: float = 1.6e-3
    x_mm: float = 0.0
    y_mm: float = 0.0
    start_layer: str = "TopLayer"
    end_layer: str = "BottomLayer"
    net: str = ""
    pad_mm: float = 0.0
    # Barrel resistance (Ohm) referenced to the check's ambient temperature. When positive it
    # replaces the textbook estimate from total `barrel_length_m` (e.g. a through-via whose
    # solved connected span is shorter than the full stackup).
    resistance_ohm: float | None = None

    # Set only for an actual field solution. In a segmented barrel the resistance
    # and loss need not refer to the same effective temperature.
    ref_temp_c: float | None = None
    resistance_ref_temp_c: float | None = None
    field_loss_w: float | None = None
    field_connected: bool | None = None

    @classmethod
    def from_via_current(cls, result: ViaCurrentResult) -> ViaLoadSpec:
        """Convert a solved `ViaCurrentResult` into a load spec, keeping its solved resistance."""
        r_ohm = float(result.resistance_ohm)
        return cls(
            via_id=result.via_id,
            current_a=float(result.current_a),
            drill_mm=float(result.drill_mm),
            plating_m=float(result.plating_m),
            barrel_length_m=float(result.barrel_length_m),
            x_mm=float(result.x_mm),
            y_mm=float(result.y_mm),
            start_layer=result.start_layer,
            end_layer=result.end_layer,
            net=result.net,
            pad_mm=float(result.pad_mm),
            ref_temp_c=getattr(result, "ref_temp_c", None),
            resistance_ref_temp_c=getattr(result, "resistance_ref_temp_c", None),
            field_loss_w=result.joule_power_w,
            field_connected=result.connected,
            resistance_ohm=r_ohm if math.isfinite(r_ohm) and r_ohm > 0.0 else None,
        )


@dataclass(frozen=True, slots=True)
class ViaAssessment:
    """Per-via electrical/thermal screening result and actionable recommendation.

    Utilization is defined as `utilization = |I_via| / rated_current_a`, where
    `rated_current_a = I_allowed(target_temp_rise_c)` is the conservative IPC-2152
    plated-barrel current capacity at the requested temperature-rise budget.
    """

    rank: int
    via_id: str
    net: str
    x_mm: float
    y_mm: float
    start_layer: str
    end_layer: str
    drill_mm: float
    plating_m: float
    barrel_length_m: float
    barrel_area_mm2: float
    current_a: float
    abs_current_a: float
    resistance_ohm: float
    joule_power_w: float
    rated_current_a: float
    utilization: float
    estimated_temp_rise_c: float
    status: ViaStatus
    recommended_additional_vias: int
    recommendation: str
    field_loss_w: float | None = None
    field_connected: bool | None = None
    temp_rise_model: str = "ipc2152_barrel_screening"


@dataclass(slots=True)
class ViaCheckReport:
    """Summary and Top-N ranked overloaded via report."""

    target_temp_rise_c: float
    ambient_temp_c: float
    warning_utilization: float
    overload_utilization: float
    total_vias: int
    overloaded_count: int
    warning_count: int
    max_utilization: float
    total_via_joule_power_w: float
    assessments: list[ViaAssessment]
    top_overloaded: list[ViaAssessment]

    @property
    def passed(self) -> bool:
        return self.overloaded_count == 0


def via_barrel_area_m2(drill_diam_m: float, plating_thickness_m: float) -> float:
    """Cylindrical copper barrel cross-sectional area in m^2."""
    if drill_diam_m <= 0.0 or plating_thickness_m <= 0.0:
        raise ValueError("Via drill diameter and plating thickness must be positive.")
    outer_r = 0.5 * drill_diam_m
    inner_r = max(outer_r - plating_thickness_m, 0.0)
    return math.pi * (outer_r * outer_r - inner_r * inner_r)


def via_rated_current_a(
    drill_mm: float,
    plating_m: float = 20.0e-6,
    target_temp_rise_c: float = 10.0,
    *,
    internal_conservative: bool = False,
    derating_factor: float = _DEFAULT_BARREL_DERATING,
) -> float:
    """Conservative IPC-2152/barrel reference current capacity (A) for a plated via."""
    if target_temp_rise_c <= 0.0:
        raise ValueError("target_temp_rise_c must be positive.")
    if derating_factor <= 0.0:
        raise ValueError("derating_factor must be positive.")
    area_m2 = via_barrel_area_m2(mm_to_m(drill_mm), plating_m)
    area_mil2 = area_m2 / (MIL_TO_METERS * MIL_TO_METERS)
    base_i = ipc2152_approx_current_a(
        cross_section_mil2=area_mil2,
        delta_t_c=target_temp_rise_c,
        internal=internal_conservative,
    )
    return float(base_i * derating_factor)


def estimate_via_temp_rise_c(
    abs_current_a: float,
    rated_current_a: float,
    target_temp_rise_c: float,
) -> float:
    """Invert IPC-2152 power-law scaling (I ~ dT^0.44) to estimate steady via dT."""
    if abs_current_a <= 0.0:
        return 0.0
    if rated_current_a <= 0.0:
        raise ValueError("rated_current_a must be positive.")
    ratio = abs_current_a / rated_current_a
    return float(target_temp_rise_c * (ratio ** (1.0 / 0.44)))


def check_via_currents(
    vias: Sequence[ViaCurrentResult | ViaLoadSpec],
    *,
    target_temp_rise_c: float = 10.0,
    ambient_temp_c: float = 25.0,
    warning_utilization: float = 0.8,
    overload_utilization: float = 1.0,
    warn_utilization_ratio: float | None = None,
    error_utilization_ratio: float | None = None,
    top_n: int = 10,
    internal_conservative: bool = False,
    derating_factor: float = _DEFAULT_BARREL_DERATING,
) -> ViaCheckReport:
    """Evaluate via barrel loading, temperature rise, and rank Top-N overloaded vias."""
    if warn_utilization_ratio is not None:
        warning_utilization = float(warn_utilization_ratio)
    if error_utilization_ratio is not None:
        overload_utilization = float(error_utilization_ratio)
    if target_temp_rise_c <= 0.0:
        raise ValueError("target_temp_rise_c must be positive.")
    if warning_utilization <= 0.0 or overload_utilization <= 0.0:
        raise ValueError("Utilization thresholds must be positive.")
    if warning_utilization > overload_utilization:
        raise ValueError("warning_utilization must not exceed overload_utilization.")

    raw_items: list[tuple[float, float, dict[str, object]]] = []
    total_joule = 0.0
    overloaded_count = 0
    warning_count = 0

    for raw_item in vias:
        item = (
            ViaLoadSpec.from_via_current(raw_item)
            if isinstance(raw_item, ViaCurrentResult)
            else raw_item
        )
        drill_mm = float(item.drill_mm)
        plating_m = float(item.plating_m)
        barrel_len_m = float(item.barrel_length_m)
        signed_i = float(item.current_a)
        abs_i = abs(signed_i)

        area_m2 = via_barrel_area_m2(mm_to_m(drill_mm), plating_m)
        rated_i = via_rated_current_a(
            drill_mm=drill_mm,
            plating_m=plating_m,
            target_temp_rise_c=target_temp_rise_c,
            internal_conservative=internal_conservative,
            derating_factor=derating_factor,
        )
        util = abs_i / rated_i if rated_i > 0.0 else 0.0
        est_dt = estimate_via_temp_rise_c(abs_i, rated_i, target_temp_rise_c)

        # Evaluate barrel resistance at estimated operating temperature (capped for sanity).
        op_temp_c = min(ambient_temp_c + est_dt, 300.0)
        # A thermal solve already applied the copper temperature law. Scale from
        # its loss-weighted reference, not from the ambient of this check.
        reference = item.ref_temp_c
        scale = copper_resistivity(op_temp_c) / copper_resistivity(
            ambient_temp_c if reference is None else reference
        )
        given_r = item.resistance_ohm
        if given_r is not None and math.isfinite(given_r) and given_r > 0.0:
            # Scale the supplied (ambient-referenced) resistance to the operating temperature.
            r_scale = (
                scale
                if item.resistance_ref_temp_c is None
                else copper_resistivity(op_temp_c) / copper_resistivity(item.resistance_ref_temp_c)
            )
            r_ohm = float(given_r) * r_scale
        else:
            r_ohm = via_barrel_resistance_ohm(
                drill_diam_m=mm_to_m(drill_mm),
                plating_thickness_m=plating_m,
                barrel_length_m=barrel_len_m,
                temp_c=op_temp_c,
            )
        p_w = item.field_loss_w * scale if item.field_loss_w is not None else abs_i**2 * r_ohm
        total_joule += p_w

        if util >= overload_utilization:
            status: ViaStatus = "OVERLOAD"
            overloaded_count += 1
        elif util >= warning_utilization:
            status = "WARNING"
            warning_count += 1
        else:
            status = "OK"

        if status != "OK":
            target_safe_i = rated_i * warning_utilization
            needed_total = max(2, int(math.ceil(abs_i / max(target_safe_i, 1.0e-12))))
            add_vias = needed_total - 1
            rec = (
                f"Add at least {add_vias} parallel current via(s) "
                f"(drill >= {drill_mm:.2f} mm) near ({item.x_mm:.2f}, {item.y_mm:.2f}) mm "
                f"on net {item.net or 'power'} to bring utilization below "
                f"{warning_utilization * 100.0:.0f}%."
            )
        else:
            add_vias = 0
            rec = "Within conservative barrel current budget."

        raw_items.append(
            (
                util,
                abs_i,
                {
                    "via_id": item.via_id,
                    "net": item.net,
                    "x_mm": float(item.x_mm),
                    "y_mm": float(item.y_mm),
                    "start_layer": item.start_layer,
                    "end_layer": item.end_layer,
                    "drill_mm": drill_mm,
                    "plating_m": plating_m,
                    "barrel_length_m": barrel_len_m,
                    "barrel_area_mm2": area_m2 * 1.0e6,
                    "current_a": signed_i,
                    "abs_current_a": abs_i,
                    "resistance_ohm": r_ohm,
                    "joule_power_w": p_w,
                    "rated_current_a": rated_i,
                    "utilization": util,
                    "estimated_temp_rise_c": est_dt,
                    "status": status,
                    "recommended_additional_vias": add_vias,
                    "recommendation": rec,
                    "field_loss_w": item.field_loss_w,
                    "field_connected": item.field_connected,
                },
            )
        )

    # Sort descending by utilization, then |I_via|, with deterministic total-order tie-breakers.
    raw_items.sort(key=lambda entry: via_sort_key(entry[2]))

    assessments = [
        ViaAssessment(rank=idx + 1, **payload)  # type: ignore[arg-type]
        for idx, (_, _, payload) in enumerate(raw_items)
    ]

    # Top-N overloaded/highest-utilization vias.
    flagged = [a for a in assessments if a.status in ("OVERLOAD", "WARNING")]
    top_list = (flagged if flagged else assessments)[: max(top_n, 0)]
    max_util = assessments[0].utilization if assessments else 0.0

    return ViaCheckReport(
        target_temp_rise_c=target_temp_rise_c,
        ambient_temp_c=ambient_temp_c,
        warning_utilization=warning_utilization,
        overload_utilization=overload_utilization,
        total_vias=len(assessments),
        overloaded_count=overloaded_count,
        warning_count=warning_count,
        max_utilization=max_util,
        total_via_joule_power_w=total_joule,
        assessments=assessments,
        top_overloaded=top_list,
    )
