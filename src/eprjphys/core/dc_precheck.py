"""Input provenance and fixed-temperature DC screening, shared by solve surfaces."""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass, field
from typing import Any

from eprjphys.core.intent import DEFAULT_MAX_IR_DROP_MV, UNIT_CURRENT_A, PowerRailIntent
from eprjphys.core.ir import BoardGeometry
from eprjphys.core.pinout import ProjectPinNetlist
from eprjphys.core.topology_parts import fuse_parts

# Identical pitch requests must coarsen at the same threshold on every surface.
DEFAULT_POWER_GRID_CELLS = 500_000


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
    stress_current_a: float | None = None

    @property
    def excitation_a(self) -> float:
        if self.mode == "normalized":
            return UNIT_CURRENT_A
        return self.stress_current_a or self.operating_current_a or UNIT_CURRENT_A

    @property
    def current_purpose(self) -> str:
        """Keep the physical meaning of an identical numerical excitation across surfaces."""
        if self.mode == "normalized":
            return "unit_current_trial"
        return "copper_stress" if self.stress_current_a is not None else "operating"

    def inputs(self) -> dict[str, Any]:
        return {
            **asdict(self),
            "excitation_a": self.excitation_a,
            "current_purpose": self.current_purpose,
        }

    def scaled_currents(self, currents: Mapping[str, float] | None) -> dict[str, float]:
        if not currents or self.mode != "normalized":
            return dict(currents or {})
        divisor = self.stress_current_a or self.operating_current_a or sum(currents.values())
        if divisor <= 0:
            raise ValueError("sink_currents")
        return {k: v / divisor for k, v in currents.items()}

    def result(
        self, response: Mapping[str, Any] | None, *, coupled: bool = False
    ) -> dict[str, Any]:
        out = {**self.inputs(), "scope": "supply_copper_dc", "signoff": False}
        out["is_copper_stress"] = self.stress_current_a is not None
        if self.current_purpose != "operating":
            out["trial_label_zh"] = (
                "1 A 归一化铜路试算"
                if self.mode == "normalized"
                else f"{self.excitation_a:g} A 铜路压力试算"
            )
        if coupled:
            out["thermal_basis"] = (
                "operating_current" if self.current_purpose == "operating" else self.current_purpose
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
    current_purpose: str | None = None,
    budget_mv: float | None = None,
    warn_pct: float | None = None,
) -> DCPrecheck:
    if mode not in ("auto", "normalized"):
        raise ValueError("analysis_mode")
    if current_a is not None and mode == "normalized":
        raise ValueError("current_a")
    if current_purpose is not None and (
        current_a is None or current_purpose not in ("copper_stress", "operating")
    ):
        raise ValueError("current_purpose")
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
    # An explicit operating-current request may have exactly the same magnitude
    # as a saved stress test. Never infer its purpose by numeric equality.
    stress = current if current_purpose == "copper_stress" else None
    # A saved copper test can include a complete split across its sinks.
    # Only an inherited split belongs to the saved test. Independent user
    # load declarations still take precedence over the stress total.
    if (
        rail
        and rail.stress_current_a is not None
        and (
            source == "intent"
            or (
                source == "sink_currents"
                and not loads_override
                and current is not None
                and math.isclose(current, rail.stress_current_a, rel_tol=1e-6, abs_tol=1e-7)
            )
        )
    ):
        stress = current
    if stress is not None:
        source = "copper_stress"
    state = "unknown" if current is None else "trial"
    if (
        confirmed
        and current is not None
        and source not in {"request", "copper_stress"}
        and not loads_override
    ):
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
        current if stress is None else None,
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
        stress,
    )


def dc_grid(ir: Any) -> dict[str, Any]:
    """Record physical sampling positions without retaining a voltage map."""
    dx = float(ir.dx_mm)
    dy = float(getattr(ir, "dy_mm", dx))
    out: dict[str, Any] = {"dx_mm": dx, "dy_mm": dy}
    x = getattr(ir, "x_coords_mm", None)
    y = getattr(ir, "y_coords_mm", None)
    if x is not None and y is not None and len(x) and len(y):
        out["grid_lower_mm"] = [float(x[0]) - dx / 2, float(y[0]) - dy / 2]
    return out


def dc_reference(ir: Any) -> dict[str, Any]:
    """Capture scalars only, before temperature feedback changes the conductance."""
    i = float(ir.total_current_a)
    out = {"total_current_a": i, **dc_grid(ir)}
    if getattr(ir, "active_cell_count", None) is not None:
        out["active_cells"] = int(ir.active_cell_count)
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


@dataclass(frozen=True, slots=True)
class EnvelopePolicy:
    """Physical screening limits; these are not operating-current assumptions."""

    max_trace_rise_c: float = 20.0
    max_via_rise_c: float = 10.0
    max_density_a_mm2: float | None = None

    def __post_init__(self) -> None:
        for name, value in asdict(self).items():
            if name == "max_density_a_mm2" and value is None:
                continue
            object.__setattr__(self, name, _positive(value, name))

    @classmethod
    def from_options(cls, *options: Mapping[str, Any]) -> EnvelopePolicy:
        if not all(isinstance(source, Mapping) for source in options):
            raise ValueError("safe_current_envelope")
        return cls(
            **{
                key: value
                for source in options
                for key, value in source.items()
                if key in cls.__dataclass_fields__ and value is not None
            }
        )


@dataclass(frozen=True, slots=True)
class EnvelopeSpec:
    """Serializable request shared by pipeline and isolated solver workers."""

    net: str
    sources: tuple[str, ...]
    loads: tuple[str, ...]
    external: tuple[str, ...]
    primary: tuple[str, ...]
    plan: DCPrecheck
    policy: EnvelopePolicy
    currents: dict[str, float]
    weights: dict[str, float]
    dx_mm: float
    max_grid_cells: int
    include_loop_gnd: bool
    gnd_net: str | None
    role_conflict_ref: str | None
    nominal_currents: dict[str, float]
    supply_limit_a: float | None = None
    load_limits_a: dict[str, float] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, raw: Mapping[str, Any]) -> EnvelopeSpec:
        data = dict(raw)
        for key in ("sources", "loads", "external", "primary"):
            data[key] = tuple(data[key])
        data["plan"] = DCPrecheck(**data["plan"])
        data["policy"] = EnvelopePolicy(**data["policy"])
        return cls(**data)


def envelope_spec(
    board: BoardGeometry,
    rail: PowerRailIntent | None,
    plan: DCPrecheck,
    *,
    net: str,
    source_refs: Sequence[str],
    sink_refs: Sequence[str],
    sink_currents: Mapping[str, float] | None = None,
    sink_weights: Mapping[str, float] | None = None,
    policy: EnvelopePolicy | None = None,
    nominal_currents: Mapping[str, float] | None = None,
    dx_mm: float = 0.5,
    max_grid_cells: int = 500_000,
    include_loop_gnd: bool = False,
    gnd_net: str | None = None,
) -> EnvelopeSpec:
    """Add *possible* downstream ports without changing the original load vector."""
    excluded = {c.refdes for c in board.components if c.dnp}
    optional = set(rail.optional_load_refs if rail else ()) - excluded
    sources = tuple(dict.fromkeys(source_refs))
    assigned = {
        k.split(".", 1)[0] for k in (*tuple(sink_currents or ()), *tuple(sink_weights or ()))
    }
    primary = tuple(dict.fromkeys([*sink_refs, *sorted(assigned)]))
    parts = fuse_parts(ProjectPinNetlist("", "pcb"), board)
    present = {p.refdes for p in board.pads_on_net(net)} - excluded
    ports = {ref for ref in present if ref in parts and parts[ref].kind == "connector"}
    if rail and plan.role_source in {"heuristic", "auto_power", "pcb_topology", "schematic"}:
        # The old forward solver can fall back to a capacitor/test pad when no IC is
        # present. It is not a continuous DC load. Never change its legacy excitation.
        passive = {"capacitor", "test_point", "mechanical"}
        primary = tuple(
            r
            for r in primary
            if r in assigned
            or (
                r not in excluded
                and r not in rail.decoupling_cap_refs
                and (r not in parts or parts[r].kind not in passive)
            )
        )
    if rail and not rail.confirmed and plan.role_source not in {"request", "conflict"}:
        # Legacy sidecars often specify an onboard load but predate the
        # optional-port list. Keep those loads intact while screening spare
        # connectors; an explicitly confirmed set of terminals stays closed.
        optional.update(ports - set(sources) - set(primary))
    loads = tuple(dict.fromkeys([*primary, *sorted(optional - set(sources))]))
    external = tuple(ref for ref in loads if ref in optional or ref in ports)
    # Stale sidecars or conflicting converter outputs alone are not evidence
    # that a connector changed direction.
    candidates = set(sources).intersection(primary) & ports
    if rail:
        declared = set(rail.source_refs) | set(rail.load_refs)
        if declared <= present and plan.role_source == "conflict":
            candidates |= set(rail.source_refs) & ports
        if plan.role_source == "heuristic" and len(set(sources) & ports) > 1:
            candidates |= set(sources) & ports
    role_conflict = min(candidates, default=None)
    # These values only define ratios for the named onboard scenario. Never
    # promote power-tree priors to confirmed currents or use them to ask questions.
    nominal = {
        r: float(i)
        for r, i in (nominal_currents or {}).items()
        if r in loads and math.isfinite(float(i)) and float(i) > 0.0
    }
    supply_limit = rail.supply_limit_a if rail else None
    if rail is not None and plan.operating_current_a is None and not rail.load_limits_a:
        supply_limit = rail.declared_supply_limit_a
    return EnvelopeSpec(
        net,
        sources,
        loads,
        external,
        primary,
        plan,
        policy or EnvelopePolicy(),
        dict(sink_currents or {}),
        dict(sink_weights or {}),
        _positive(dx_mm, "dx_mm"),
        int(_positive(max_grid_cells, "max_grid_cells")),
        include_loop_gnd,
        gnd_net or (rail.return_gnd_net if rail else None),
        role_conflict,
        nominal,
        supply_limit,
        dict(rail.load_limits_a) if rail else {},
    )


def most_valuable_question(reports: Sequence[dict[str, Any]]) -> dict[str, Any] | None:
    """Prefer a polarity conflict, otherwise the tightest *verified* external margin."""
    candidates = [r["question"] for r in reports if r.get("question")]
    return min(
        candidates,
        key=lambda q: (
            q["kind"] != "connector_role",
            q.get("threshold_a", 0.0),
            q["net"],
            q["ref"],
        ),
        default=None,
    )


def screening_options(options: Mapping[str, Any]) -> dict[str, float]:
    """Only accept the shared physical limits, independent of the transport."""
    keys = ("max_ir_drop_mv", "drop_pct", *EnvelopePolicy.__dataclass_fields__)
    out = {key: _positive(options[key], key) for key in keys if options.get(key) is not None}
    if out.get("drop_pct", 0) > 100:
        raise ValueError("drop_pct")
    return out


def nominal_loads(analysis: Mapping[str, Any], net: str) -> dict[str, float]:
    """Read only this rail's draft priors and only from the recognized local draft format."""
    inference = analysis.get("inference")
    if not isinstance(inference, dict) or inference.get("method") != "auto_power_v1":
        return {}
    flow = inference.get("load_flow_a")
    values = flow.get(net) if isinstance(flow, dict) else None
    if not isinstance(values, dict):
        return {}
    return {
        ref: float(i)
        for ref, i in values.items()
        if isinstance(i, (int, float)) and not isinstance(i, bool) and 0 < i < math.inf
    }
