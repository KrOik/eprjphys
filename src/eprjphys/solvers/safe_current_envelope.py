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
                summary_zh=f"{net} 到 {ref} {label}，不报承载电流，也不把电流摊给其他支路。",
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


def _solve(board: BoardGeometry, spec: EnvelopeSpec) -> dict:
    result = {
        "version": 1,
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
            "电阻按指定铜温计算，温升按经验公式初筛，不是 IPC-2152 实板认证；"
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
        return Capacity(spec, [unit_response(board, spec, net, pitch) for net in nets])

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
                    f"{spec.net} 到 {row['ref']} 的网格复算还不稳定，暂不报承载上限；"
                    "请提高网格上限或缩小网格间距后再算。"
                )
    if "allocation" in report:
        try:
            total, split = cap.best_split()
            report["allocation"]["best_case"] = {"i_max_a": total, "fractions": split}
        except ValueError:
            report["allocation"]["best_case"] = {"status": "unresolved"}
    return {**result, **report}


def _summarize(report: dict) -> dict:
    """Keep a normalized legacy 1 A result distinct from a decision on a real load."""
    net = report["net"]
    if report["status"] == "role_conflict":
        return {"decision": "unknown", "summary_zh": f"{net} 供电方向有冲突，暂不报承载电流。"}
    if report["status"] == "mesh_unresolved":
        return {"decision": "unknown", "summary_zh": f"{net} 细网格复核未收敛，暂不判断是否超限。"}
    if "allocation" not in report:
        why = {
            "missing_terminals": "供电端或负载端不完整",
            "missing_return": "没有匹配的地回路",
            "missing_source": "缺少与供电端对应的焊盘",
            "sensitivity_budget": "网格或支路规模超出求解上限",
            "resolution_cap": "网格上限不足以分辨局部窄口",
        }.get(report.get("reason"), "没有可核实的完整供电路径")
        return {"decision": "unknown", "summary_zh": f"{net} {why}，不报承载电流。"}
    alloc = report["allocation"]
    worst = alloc["worst_case"]
    best = alloc["best_case"].get("i_max_a")
    requested = alloc.get("requested_split", {})
    current = requested.get("requested_a")
    decision = "unknown"
    basis = "连通支路中，" if report["status"] == "partial" else ""
    text = f"{net} {basis}{worst['ref']} 单独取电最先受限，约 {worst['i_max_a']:.3g} A。"
    if len(report["transfer_mohm"]["refs"]) > 1:
        nominal = alloc["nominal"]
        if nominal["basis"] == "onboard_only":
            text += f"只带板载负载约 {nominal['i_max_a']:.3g} A。"
        if best is not None:
            text += f"优化分流后合计最多约 {best:.3g} A，各支路上限不能相加。"
    if report["operating_current_a"] is None:
        text += "实际电流未知，1 A 仅用于计算，不判定合格或超限。"
    elif current is not None:
        decision = requested["decision"]
        # Per-pad shares are only a scenario. Do not let that scenario
        # decide the verdict when another feasible allocation reverses it.
        if (
            requested.get("split_basis") == "equal_per_pad"
            and len(requested["fractions"]) > 1
            and current > worst["i_max_a"]
            and (best is None or current <= best)
        ):
            decision = "allocation_sensitive"
        text += {
            "within": "给定工况在估算范围内。",
            "exceeds": "给定工况超出估算范围。",
            "allocation_sensitive": "是否超限取决于实际分流，不能按均摊判定。",
        }[decision]
    return {"summary_zh": text, "decision": decision}


def solve_safe_current_envelope(board: BoardGeometry, spec: EnvelopeSpec) -> dict[str, Any]:
    """Report local capacity, never a substituted operating point or a sign-off."""
    start = perf_counter()
    status = "error"
    try:
        report = _solve(board, spec)
        report.update(_summarize(report))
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
