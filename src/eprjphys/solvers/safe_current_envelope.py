"""Reverse DC screening: no guessed operating load, no question about mesh error."""

from __future__ import annotations

from dataclasses import asdict
from time import perf_counter
from typing import Any

import numpy as np

from eprjphys.core.dc_precheck import EnvelopeSpec, most_valuable_question
from eprjphys.core.ir import BoardGeometry
from eprjphys.core.observability import get_active_timing_collector
from eprjphys.core.telemetry import bucket_count, get_telemetry_tracker
from eprjphys.solvers.current_sensitivity import neck_pitch_mm, unit_response
from eprjphys.solvers.envelope_limits import Capacity, describe
from eprjphys.solvers.loop_ir import _detect_return_gnd_net

_CRITICAL_BAND = 0.10
_TOLERANCE = 0.05
_REFINEMENTS = 2


def _units(n: int, index: int) -> np.ndarray:
    vector = np.zeros(n)
    vector[index] = 1.0
    return vector


def _mix(cap: Capacity, indices: list[int], *, nominal: bool = False) -> np.ndarray:
    """A named scenario, never a guessed operating load."""
    vec = np.zeros(len(cap.spec.loads))
    leg = cap.legs[0]
    if nominal and all(cap.spec.loads[k] in cap.spec.nominal_currents for k in indices):
        vec[indices] = [cap.spec.nominal_currents[cap.spec.loads[k]] for k in indices]
    else:
        vec[indices] = leg.declared[indices]
    if vec.sum() <= 0.0:
        vec[indices] = leg.pad_counts[indices]
    return vec / vec.sum()


def _scenario(cap: Capacity, direction: np.ndarray) -> dict:
    result = cap.rating(direction)
    return {
        "fractions": {r: float(w) for r, w in zip(cap.spec.loads, direction, strict=True) if w},
        "i_max_a": result["i_max_a"],
        "limiter": result["limiter"],
        "drop_mv_per_a": result.get("drop_mv_per_a"),
    }


def _headroom(cap: Capacity, j: int) -> dict | None:
    """An unknown port can be an additional load or a share of a specified total.

    When only the rail total is known, move current from onboard loads to
    the connector rather than adding it twice. A declared split is not unknown.
    """
    spec = cap.spec
    ref = spec.loads[j]
    fixed = {key.split(".", 1)[0] for key in spec.currents}
    total = spec.plan.operating_current_a
    if ref in fixed or any(r in cap.invalid for r in spec.primary):
        return None
    direction = _units(len(spec.loads), j)
    background = np.zeros_like(direction)
    mode = "port_only"
    other = [k for k in cap.active if k != j and spec.loads[k] in spec.primary]
    if total is None and ref in spec.primary and spec.weights:
        mix = _mix(cap, [*other, j])
        if mix[j] <= 0:
            return None
        direction = mix / mix[j]
        mode = "fixed_ratio"
    elif total is not None and ref in spec.primary and spec.plan.distribution != "partial":
        if not other or spec.currents or spec.weights:
            return None
        mode = "fixed_total"
        shift = _mix(cap, other)
        background = total * shift
        direction -= shift
    elif total is not None:
        mode = "held_fixed"
        background[other] = cap.legs[0].declared[other]
        if not np.isclose(background.sum(), total, rtol=1e-6, atol=1e-12):
            return None
    result = cap.rating(direction, background)
    # A port question must respect the remaining supply and device budgets.
    if result["status"] == "estimated":
        constraints = [(spec.supply_limit_a, background.sum(), direction.sum())]
        constraints.extend(
            (spec.load_limits_a.get(r), background[k], direction[k])
            for k, r in enumerate(spec.loads)
        )
        for limit, base, slope in constraints:
            if limit is None:
                continue
            if base > limit and slope >= 0:
                return None
            if slope > 0 and (limit - base) / slope < result["i_max_a"]:
                result = dict(
                    result, i_max_a=float((limit - base) / slope), limiter="current_budget"
                )
        if result["i_max_a"] <= 0:
            return None
    if mode == "fixed_total" and (result["status"] != "estimated" or result["i_max_a"] >= total):
        return None  # No decision change anywhere in the possible range.
    context = {r: float(v) for r, v in zip(spec.loads, background, strict=True) if v > 0}
    return {
        "status": result["status"],
        "threshold_a": result["i_max_a"],
        "background_a": context,
        "other_loads": mode,
        "unassigned_ports_idle": True,
        "limiter": result.get("limiter"),
    }


def _evaluate(cap: Capacity) -> dict:
    spec = cap.spec
    branches = []
    for j, ref in enumerate(spec.loads):
        row = {"ref": ref, "external": ref in spec.external}
        branches.append(row)
        if ref in cap.invalid:
            net, reason = cap.invalid[ref]
            label = {
                "terminal_overlap": "网格还分不开电源和负载焊盘",
                "missing_pad": "找不到匹配焊盘",
                "disconnected": "没有找到完整的连通铜路",
            }[reason]
            row.update(
                status=reason,
                blocked_net=net,
                i_max_a=None,
                summary_zh=f"{net} 到 {ref} {label}。",
            )
            continue
        row.update(cap.rating(_units(len(spec.loads), j)))
        row.update(describe(spec, row))
        if row["external"] and (margin := _headroom(cap, j)) is not None:
            row["external_headroom"] = margin
    out = {
        "status": "partial" if cap.invalid else "estimated",
        "branches": branches,
        "mesh_check": {"levels": [[leg.diagnostics for leg in cap.legs]], "status": "not_required"},
    }
    if not cap.active:
        out["status"] = "unrated"
        return out
    active = cap.active
    refs = [spec.loads[k] for k in active]
    out["transfer_mohm"] = {
        "refs": refs,
        "matrix": cap.transfer[np.ix_(active, active)].tolist(),
    }
    worst = min((branches[k] for k in active), key=lambda b: b["i_max_a"])
    # The maximum of a norm over a simplex occurs at a vertex. This lower
    # bound holds for *any* nonnegative split, not just a few sample cases.
    onboard = [k for k in active if spec.loads[k] not in spec.external]
    primary = [k for k in active if spec.loads[k] in spec.primary]
    nominal = onboard or primary or active
    use_prior = not (spec.currents or spec.weights) and all(
        spec.loads[k] in spec.nominal_currents for k in nominal
    )
    allocation = {
        "scope": "connected_branches",
        "worst_case": {
            "ref": worst["ref"],
            "i_max_a": worst["i_max_a"],
            "limiter": worst["limiter"],
        },
        "nominal": {
            **_scenario(cap, _mix(cap, nominal, nominal=use_prior)),
            "split_basis": "draft_ratios" if use_prior else spec.plan.distribution,
            "basis": "onboard_only" if onboard else "primary_only",
            "is_operating_assumption": False,
        },
        "external_full": [
            {
                "ref": branches[k]["ref"],
                "i_max_a": branches[k]["i_max_a"],
                "limiter": branches[k]["limiter"],
            }
            for k in active
            if branches[k]["external"]
        ],
        "shared_bottleneck": cap.shared(),
    }
    if primary and len(primary) == len(spec.primary) and spec.plan.distribution != "partial":
        declared = _scenario(cap, _mix(cap, primary))
        declared["split_basis"] = spec.plan.distribution
        if (current := spec.plan.operating_current_a) is not None:
            actual = float(cap.legs[0].declared[primary].sum())
            if not np.isclose(current, actual, rtol=1e-6, atol=1e-12):
                allocation["requested_split"] = {"status": "current_mismatch"}
                out["allocation"] = allocation
                return out
            utilization = current / declared["i_max_a"]
            declared.update(
                requested_a=current,
                utilization=utilization,
                decision="exceeds" if utilization > 1.0 else "within",
            )
        allocation["requested_split"] = declared
    out["allocation"] = allocation
    return out


def _critical(report: dict) -> bool:
    operating = report.get("allocation", {}).get("requested_split", {})
    if abs(operating.get("utilization", 0.0) - 1.0) <= _CRITICAL_BAND:
        return True
    return any(
        row["status"] == "terminal_overlap" or "external_headroom" in row
        for row in report["branches"]
    )


def _metrics(report: dict) -> dict:
    metrics = {}
    for row in report["branches"]:
        if row.get("i_max_a") is None:
            continue
        metrics[(row["ref"], row["limiter"])] = row["i_max_a"]
        if "external_headroom" in row:
            metrics[(row["ref"], "headroom")] = row["external_headroom"]["threshold_a"]
    alloc = report.get("allocation", {})
    for key in ("requested_split", "nominal"):
        if key in alloc and "i_max_a" in alloc[key]:
            metrics[(key, alloc[key].get("decision"))] = alloc[key]["i_max_a"]
    return metrics


def _stable(previous: dict, refined: dict) -> bool:
    mesh = refined["mesh_check"]
    before = previous["mesh_check"]["levels"]
    after = mesh["levels"][-1]
    mesh["levels"] = [*before, after]
    finer = all(
        b["pitch_mm"] < 0.95 * a["pitch_mm"] for a, b in zip(before[-1], after, strict=True)
    )
    a, b = _metrics(previous), _metrics(refined)
    if not finer or not b or a.keys() != b.keys():
        mesh["reason"] = "resolution_cap" if not finer else "topology_or_decision_changed"
        return False
    error = max(abs(a[k] - v) / max(v, 1e-12) for k, v in b.items())
    mesh["max_relative_change"] = error
    operating = refined.get("allocation", {}).get("requested_split", {})
    if "decision" in operating:
        current = operating["requested_a"]
        limit = operating["i_max_a"]
        last = previous["allocation"]["requested_split"]["i_max_a"]
        # Agreement on the sign alone does not settle a current closer to
        # the boundary than the last change in that boundary.
        if abs(current - limit) < abs(limit - last) and abs(limit - last) > 1e-8 * limit:
            mesh["reason"] = "decision_within_discretization_error"
            return False
    if error > _TOLERANCE:
        mesh["reason"] = "limits_not_stable"
        return False
    return True


def _question(spec: EnvelopeSpec, report: dict) -> dict | None:
    choices = []
    for row in report["branches"]:
        margin = row.get("external_headroom", {})
        if margin.get("status") != "estimated" or margin["threshold_a"] <= 0:
            continue
        threshold = margin["threshold_a"]
        value = f"{threshold:.3g}"
        if margin["other_loads"] == "fixed_ratio":
            condition = "各负载保持给定比例"
        elif margin["other_loads"] == "fixed_total":
            condition = f"总电流保持 {spec.plan.operating_current_a:g} A、其余负载按比例减流"
        elif len(margin["background_a"]) == 1:
            component, current = next(iter(margin["background_a"].items()))
            condition = f"{component} 保持 {current:.3g} A 负载"
        else:
            condition = "其他负载保持给定值" if margin["background_a"] else "只给这个接口供电"
        ref = row["ref"]
        choices.append(
            {
                "question": {
                    "kind": "external_current",
                    "ref": ref,
                    "net": spec.net,
                    "threshold_a": threshold,
                    "text_zh": (
                        f"{spec.net} {condition}时，外接接口 {ref} 持续取电会超过 {value} A 吗？"
                    ),
                }
            }
        )
    return most_valuable_question(choices)


def _solve(board: BoardGeometry, spec: EnvelopeSpec, *, discretization=None) -> dict:
    result = {
        "version": 3,
        "scope": "pcb_conductors",
        "supply_limit_a": spec.supply_limit_a,
        "load_limits_a": spec.load_limits_a,
        "net": spec.net,
        "source_refs": list(spec.sources),
        "signoff": False,
        "status": "unrated",
        "branches": [],
        "question": None,
        "limits": {
            **asdict(spec.policy),
            "budget_mv": spec.plan.budget_mv,
            "budget_source": spec.plan.budget_source,
            "copper_temp_c": spec.plan.copper_temp_c,
            "thermal_model": "ipc2152_brooks_adam_table_3_1",
            "via_model": "derated_barrel_area_power_law",
            "via_derating": 0.85,
        },
        "scope_zh": (
            "只估算板上铜路的持续承载力，不代表稳压器、接口或整板额定值。"
            "电阻按指定铜温计算，温升按经验公式初筛，不替代实板温升测试；"
            "未计散热环境、邻近热源与接触电阻。"
            "各支路单独取电上限不能相加。"
        ),
        "path": "loop" if spec.include_loop_gnd else "supply_only",
        "operating_current_a": spec.plan.operating_current_a,
        "operating_current_state": spec.plan.current_state,
        "role_source": spec.plan.role_source,
    }
    if (
        spec.plan.role_source == "conflict"
        or spec.role_conflict_ref
        or set(spec.sources).intersection(spec.loads)
    ):
        result["status"] = "role_conflict"
        if ref := spec.role_conflict_ref:
            result["question"] = {
                "kind": "connector_role",
                "ref": ref,
                "net": spec.net,
                "text_zh": f"{spec.net} 上的接口 {ref} 是向板子供电，还是从板子取电？",
            }
        return result
    if not spec.loads or not spec.sources:
        result["reason"] = "missing_terminals"
        return result
    nets = [spec.net]
    if spec.include_loop_gnd:
        try:
            gnd = spec.gnd_net or _detect_return_gnd_net(
                board, spec.net, set(spec.sources) | set(spec.loads)
            )
        except ValueError:
            gnd = None
        if not gnd or gnd == spec.net:
            result["reason"] = "missing_return"
            return result
        nets.append(gnd)
        result["gnd_net"] = gnd

    def solve(pitch):
        kwargs = {}
        if (
            discretization is not None
            and pitch == spec.dx_mm == discretization.requested_dx_mm
            and spec.max_grid_cells == discretization.max_grid_cells
            and len(board.copper_layers()) < 6
        ):
            discretization.check_board(board)
            kwargs["discretization"] = discretization
        return Capacity(spec, [unit_response(board, spec, net, pitch, **kwargs) for net in nets])

    base_pitch = neck_pitch_mm(board, nets, spec.dx_mm)
    try:
        cap = solve(base_pitch)
        if base_pitch < spec.dx_mm and any(
            leg.diagnostics["pitch_mm"] > base_pitch * 1.01 for leg in cap.legs
        ):
            result["reason"] = "resolution_cap"
            result["mesh_check"] = {
                "levels": [[leg.diagnostics for leg in cap.legs]],
                "status": "unresolved",
                "reason": "resolution_cap",
                "required_pitch_mm": base_pitch,
            }
            return result
        report = _evaluate(cap)
    except (ValueError, RuntimeError) as exc:
        # Never expose raw solver exception strings, or invent a safe numerical rating.
        reason = str(exc)
        result["reason"] = (
            reason
            if reason
            in {
                "missing_source",
                "sensitivity_budget",
                "invalid_transfer",
                "numerical_residual",
                "unresolved_sections",
            }
            else "mesh_unavailable"
        )
        return result

    if _critical(report):
        for step in range(1, _REFINEMENTS + 1):
            try:
                finer = solve(base_pitch / 2**step)
                updated = _evaluate(finer)
            except (ValueError, RuntimeError):
                report["mesh_check"].update(status="unresolved", reason="refinement_failed")
                break
            stable = _stable(report, updated)
            report, cap = updated, finer
            mesh = report["mesh_check"]
            mesh["status"] = "converged" if stable else "unresolved"
            if stable or mesh.get("reason") == "resolution_cap":
                break
        if report["mesh_check"]["status"] == "converged":
            report["question"] = _question(spec, report)
        else:
            report["status"] = "mesh_unresolved"
            # Preserve the last trial for diagnosis but never present it as an
            # actionable maximum, stable threshold or a recommendation.
            report["provisional_allocation"] = report.pop("allocation", {})
            trial = report["provisional_allocation"].get("requested_split", {})
            if "decision" in trial:
                trial["decision"] = "mesh_unresolved"
            for row in report["branches"]:
                if row.get("i_max_a") is None:
                    continue
                row["status"] = "mesh_unresolved"
                row["provisional_a"] = row["i_max_a"]
                row["i_max_a"] = None
                row.pop("external_headroom", None)
                row.pop("fix_for_2x", None)
                row["summary_zh"] = (
                    f"{spec.net} 到 {row['ref']} 的网格复算还不稳定，"
                    "请提高网格上限或缩小网格间距后再算。"
                )
    if "allocation" in report:
        try:
            total, split = cap.best_split()
            report["allocation"]["best_case"] = {
                "i_max_a": total,
                "fractions": split,
                "scope": "copper_only_free_split",
                "is_operating_assumption": False,
            }
        except ValueError:
            report["allocation"]["best_case"] = {"status": "unresolved"}
        alloc = report["allocation"]
        requested = alloc.get("requested_split", {})
        if requested.get("split_basis") == "equal_per_pad" and len(requested["fractions"]) > 1:
            # Optional connectors cannot absorb current from the declared load.
            primary = [r for r in report["branches"] if r["ref"] in spec.primary]
            low = min(min(r["i_max_a"], spec.load_limits_a.get(r["ref"], np.inf)) for r in primary)
            requested["any_split_limit_a"] = low
            if requested.get("requested_a", 0) > low:
                try:
                    high = cap.best_split(primary_only=True)[0]
                    requested["all_splits_exceed"] = requested["requested_a"] > high * (1 + 1e-7)
                except ValueError:
                    requested["all_splits_exceed"] = None
    return {**result, **report}


def _summarize(report: dict) -> dict:
    """Keep a normalized legacy 1 A result distinct from a decision on a real load."""
    net = report["net"]
    if report["status"] == "role_conflict":
        return {"decision": "unknown", "summary_zh": f"{net} 供电方向有冲突。"}
    if report["status"] == "mesh_unresolved":
        return {"decision": "unknown", "summary_zh": f"{net} 细网格复核未收敛。"}
    if "allocation" not in report:
        why = {
            "missing_terminals": "供电端或负载端不完整",
            "missing_return": "没有匹配的地回路",
            "missing_source": "缺少与供电端对应的焊盘",
            "sensitivity_budget": "网格或支路规模超出求解上限",
            "resolution_cap": "网格上限不足以分辨局部窄口",
        }.get(report.get("reason"), "没有可核实的完整供电路径")
        return {"decision": "unknown", "summary_zh": f"{net} {why}。"}
    split = report["allocation"].get("requested_split", {})
    decision = split.get("decision", "unknown")
    if "all_splits_exceed" in split:
        decision = "exceeds" if split["all_splits_exceed"] else "allocation_sensitive"
    return {"decision": decision}


def _amps(value: float) -> str:
    return f"{value * 1000:.4g} mA" if abs(value) < 1 else f"{value:.4g} A"


def _power_summary(report: dict, spec: EnvelopeSpec, split: dict) -> None:
    """Only scale a verified load pattern, never a free or equal-pad split."""
    current = spec.plan.operating_current_a
    supply = spec.supply_limit_a
    net = spec.net
    missing = sorted(set(spec.primary).difference(spec.load_limits_a))
    complete = report["status"] == "estimated" and bool(split.get("fractions"))
    fixed = complete and "any_split_limit_a" not in split
    labels = {"drop": "压降", "via": "过孔载流", "thermal_neck": "走线温升"}
    copper = labels.get(split.get("limiter"), "铜路载流")
    capacity = margin = limiting = None
    if fixed and supply is not None and not missing:
        limits = [(supply, "供电预算"), (split["i_max_a"], copper)]
        limits.extend(
            (spec.load_limits_a[ref] / fraction, f"{ref} 支路限值")
            for ref, fraction in split["fractions"].items()
            if fraction > 0
        )
        capacity, limiting = min(limits, key=lambda item: item[0])
        if current is not None:
            margin = capacity - current
            if abs(margin) < 1e-12:
                margin = 0.0

    # A complete onboard draft is informative but cannot establish a verdict.
    onboard = set(spec.primary) - set(spec.external)
    draft = None
    if (
        current is None
        and complete
        and onboard
        and not spec.currents
        and onboard.issubset(spec.nominal_currents)
    ):
        draft = sum(spec.nominal_currents[ref] for ref in sorted(onboard))
    report["power_budget"] = {
        "estimated_onboard_a": draft,
        "capacity_a": capacity,
        "margin_a": margin,
        "limiting_factor_zh": limiting,
        "missing_limit_refs": missing,
        "fixed_split": fixed,
    }
    violations = report["limit_violations"]
    if violations:
        text = violations[0]
        if margin is not None and margin < 0:
            text += f"，按当前比例缺口 {_amps(-margin)}，受{limiting}限制"
        elif supply is not None and current is not None and current > supply + 1e-12:
            text += f"，供电预算缺口 {_amps(current - supply)}"
    elif "summary_zh" in report:
        return  # Preserve specific mesh, connectivity and role diagnostics.
    elif report["decision"] == "exceeds":
        if split.get("all_splits_exceed"):
            text = f"负载 {_amps(current)}，任何支路分配均超限"
        else:
            text = f"负载 {_amps(current)} 超过{copper}约束下的上限 {_amps(split['i_max_a'])}"
    elif report["decision"] == "allocation_sensitive":
        text = f"负载 {_amps(current)}，请补充各支路电流以判断是否超限"
    elif margin is not None:
        text = (
            f"负载 {_amps(current)}，按当前比例可用约 {_amps(capacity)}，"
            f"余量 {_amps(margin)}，受{limiting}限制"
        )
    elif report["decision"] == "within":
        text = f"负载 {_amps(current)}，任意分流均未超限，需明确支路电流才能估算余量"
    else:
        needs = []
        if supply is None:
            needs.append("供电预算")
        if current is None:
            needs.append("负载电流")
        elif not split.get("requested_a"):
            needs.append("总电流与支路分配")
        if missing and supply is not None and current is not None:
            needs.append("器件限值")
        if report["status"] == "partial":
            needs.append("未连通支路")
        known = ""
        if current is not None and split.get("requested_a"):
            known = f"负载 {_amps(current)}，"
        elif draft is not None:
            known = f"板载负载估计 {_amps(draft)}，"
        if capacity is not None:
            known += f"按当前比例可用约 {_amps(capacity)}，"
        pending = "供电能力待确认" if capacity is None else "余量待确认"
        text = known + pending + "，请核对" + "和".join(needs)
    report["summary_zh"] = f"{net} {text}。"


def _check_limits(report: dict, spec: EnvelopeSpec) -> None:
    current = spec.plan.operating_current_a
    supply = spec.supply_limit_a
    split = report.get("allocation", {}).get("requested_split", {})
    violations = []
    if supply is not None and current is not None and current > supply + 1e-12:
        violations.append(f"负载 {current:.4g} A 超过供电预算 {supply:.4g} A")
    # Explicit amperes remain checkable even if the mesh or role inference fails.
    loads = {}
    if current is not None and "requested_a" in split and "any_split_limit_a" not in split:
        loads = {ref: current * ratio for ref, ratio in split["fractions"].items()}
    elif current is not None and len(spec.primary) == 1:
        loads[spec.primary[0]] = current
    elif current is not None and np.isclose(sum(spec.currents.values()), current, atol=1e-12):
        for key, amps in spec.currents.items():
            ref = key.split(".", 1)[0]
            loads[ref] = loads.get(ref, 0.0) + amps
    for ref, amps in loads.items():
        limit = spec.load_limits_a.get(ref)
        if limit is not None and amps > limit + 1e-12:
            violations.append(f"{ref} 负载 {amps:.4g} A 超过支路限值 {limit:.4g} A")
    if violations:
        report["decision"] = "exceeds"
        report["question"] = None
    report["limit_violations"] = violations
    if report["decision"] == "within" and (
        supply is None
        or not set(spec.primary).issubset(spec.load_limits_a)
        or report["status"] != "estimated"
    ):
        report["decision"] = "unknown"
    _power_summary(report, spec, split)


def envelope_health(health: str, report: dict) -> str:
    if report.get("decision") == "exceeds":
        return "error"
    if health == "ok" and report.get("decision") == "allocation_sensitive":
        return "warn"
    return health


def solve_safe_current_envelope(
    board: BoardGeometry, spec: EnvelopeSpec, *, discretization=None
) -> dict[str, Any]:
    """Report local capacity, never a substituted operating point or a sign-off."""
    start = perf_counter()
    status = "error"
    try:
        report = _solve(board, spec, discretization=discretization)
        report.update(_summarize(report))
        _check_limits(report, spec)
        status = "ok" if report["status"] in {"estimated", "partial"} else "error"
        return report
    finally:
        elapsed = (perf_counter() - start) * 1000.0
        if collector := get_active_timing_collector():
            collector.record_phase("safe_current_envelope", elapsed)
        get_telemetry_tracker().track(
            "solver.safe_current_envelope",
            surface="solver",
            duration_ms=elapsed,
            properties={"components_bucket": bucket_count(len(spec.loads))},
            status=status,
        )
