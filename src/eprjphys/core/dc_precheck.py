"""Input provenance and fixed-temperature DC screening, shared by solve surfaces."""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass
from typing import Any

from eprjphys.core.intent import DEFAULT_MAX_IR_DROP_MV, UNIT_CURRENT_A, PowerRailIntent


def _positive(value: Any, key: str) -> float:
    value_f = float(value)
    if isinstance(value, bool) or not math.isfinite(value_f) or value_f <= 0:
        raise ValueError(key)
    return value_f


@dataclass(frozen=True, slots=True)
class DCPrecheck:
    mode: str
    operating_current_a: float | None
    current_source: str
    current_state: str
    voltage_source: str
    voltage_state: str
    role_source: str
    roles_confirmed: bool
    distribution: str
    budget_mv: float
    budget_source: str
    copper_temp_c: float

    @property
    def excitation_a(self) -> float:
        if self.mode == "normalized" or self.operating_current_a is None:
            return UNIT_CURRENT_A
        return self.operating_current_a

    def inputs(self) -> dict[str, Any]:
        return {**asdict(self), "excitation_a": self.excitation_a}

    def scaled_currents(self, currents: Mapping[str, float] | None) -> dict[str, float]:
        if not currents or self.mode != "normalized":
            return dict(currents or {})
        divisor = self.operating_current_a or sum(currents.values())
        if divisor <= 0:
            raise ValueError("sink_currents")
        return {k: v / divisor for k, v in currents.items()}

    def result(
        self, response: Mapping[str, Any] | None, *, coupled: bool = False
    ) -> dict[str, Any]:
        out = {**self.inputs(), "scope": "supply_copper_dc", "signoff": False}
        if coupled:
            out["thermal_basis"] = (
                "unit_current_trial" if self.mode == "normalized" else "operating_current"
            )
        if not response:
            return {**out, "status": "missing_reference"}
        if self.role_source == "conflict":
            return {**out, "status": "role_conflict"}
        if self.distribution == "partial":
            return {**out, "status": "incomplete_loads"}
        if response["status"] != "ok":
            return {**out, "status": response["status"]}
        if not math.isclose(response["total_current_a"], self.excitation_a, rel_tol=1e-6):
            return {**out, "status": "current_mismatch"}
        k = response["max_drop_mv_per_a"]
        if k <= 0 or not math.isfinite(self.budget_mv / k):
            return {**out, **response, "status": "unresolved_drop"}
        return {
            **out,
            **response,
            "ir_limit_a": self.budget_mv / k,
        }


def resolve_precheck(
    rail: PowerRailIntent | None,
    *,
    voltage_v: float,
    current_a: float | None,
    sink_currents: Mapping[str, float] | None,
    sink_weights: Mapping[str, float] | None,
    temp_c: float,
    source_refs: Sequence[str] = (),
    sink_refs: Sequence[str] = (),
    voltage_override: bool = False,
    sink_override: bool = False,
    source_override: bool = False,
    loads_override: bool = False,
    mode: str = "auto",
    budget_mv: float | None = None,
    warn_pct: float | None = None,
) -> DCPrecheck:
    if mode not in ("auto", "normalized"):
        raise ValueError("analysis_mode")
    if current_a is not None and mode == "normalized":
        raise ValueError("current_a")
    confirmed = bool(rail and rail.confirmed)
    if voltage_override:
        voltage_source, voltage_state = "request", "trial"
    elif rail is None or rail.nominal_voltage_v is None:
        voltage_source, voltage_state = "default", "default"
    else:
        voltage_source = "net_name" if rail.voltage_inferred else "intent"
        voltage_state = "confirmed" if confirmed else "trial"
    roles = rail.role_source if rail else "heuristic"
    if source_override or (sink_override and roles != "conflict"):
        roles = "request"
    # A saved intent may refer to a different board revision. Do not certify
    # the fallback pad selected by the legacy terminal resolver in its place.
    if rail and (
        (source_refs and not source_override and set(rail.source_refs).difference(source_refs))
        or (sink_refs and not sink_override and set(rail.load_refs).difference(sink_refs))
    ):
        roles = "conflict"
    full_map = bool(sink_currents and set(sink_refs).issubset(sink_currents))
    if current_a is not None:
        current, source = _positive(current_a, "current_a"), "request"
    elif rail and rail.max_current_a is not None and not full_map:
        current, source = _positive(rail.max_current_a, "max_current_a"), "intent"
    elif sink_currents:
        current = _positive(sum(sink_currents.values()), "sink_currents")
        source = "sink_currents"
    else:
        current, source = None, "unknown"
    state = "unknown" if current is None else "trial"
    if confirmed and current is not None and source != "request" and not loads_override:
        state = "confirmed"
    distribution = (
        "fixed_ratios" if sink_currents else ("weights" if sink_weights else "equal_per_pad")
    )
    if source == "sink_currents" and sink_currents:
        assigned_refs = {key.split(".", 1)[0] for key in sink_currents}
        if set(sink_refs).difference(assigned_refs):
            distribution = "partial"
    if budget_mv is not None:
        budget, origin = _positive(budget_mv, "max_ir_drop_mv"), "request"
    elif rail and rail.has_drop_budget:
        budget, origin = _positive(rail.max_ir_drop_mv, "max_ir_drop_mv"), "intent"
    elif warn_pct is not None and voltage_source != "default":
        budget = _positive(_positive(warn_pct, "drop_warn_pct") * abs(voltage_v) * 10, "budget_mv")
        origin = "drop_warn_pct"
    else:
        budget, origin = DEFAULT_MAX_IR_DROP_MV, "default"
    return DCPrecheck(
        "normalized" if current is None or mode == "normalized" else "operating",
        current,
        source,
        state,
        voltage_source,
        voltage_state,
        roles,
        bool(
            confirmed
            and rail
            and rail.source_refs
            and rail.load_refs
            and not sink_override
            and not source_override
            and roles != "conflict"
        ),
        distribution,
        budget,
        origin,
        temp_c,
    )


def dc_reference(ir: Any) -> dict[str, Any]:
    """Capture scalars only, before temperature feedback changes the conductance."""
    i = float(ir.total_current_a)
    out = {"total_current_a": i, "dx_mm": float(ir.dx_mm)}
    if ir.skipped_sinks:
        return {**out, "status": "incomplete_loads"}
    if ir.balance is None or not ir.balance.passed:
        return {**out, "status": "balance_failed"}
    if i <= 0 or not math.isfinite(i) or not 0 <= ir.residual_norm < 1e-6:
        return {**out, "status": "invalid_solution"}
    metrics = {
        "max_drop_mv_per_a": float(ir.max_ir_drop_v) * 1000 / i,
        "effective_resistance_mohm": float(ir.effective_resistance_ohm) * 1000,
        "peak_j_a_per_mm2_per_a": float(ir.peak_current_density_a_per_mm2) / i,
        "copper_loss_w_per_a2": float(ir.joule_power_w) / (i * i),
    }
    if any(not math.isfinite(v) or v < 0 for v in metrics.values()):
        return {**out, "status": "invalid_solution"}
    return {**out, "status": "ok", **metrics}
