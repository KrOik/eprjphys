"""Select a non-dominated physical candidate without spending existing hard margins."""

from __future__ import annotations

import math


def current_reserve(row):
    """Use conditional metal estimates to reject losses, never to grant a pass."""
    multi = row.get("multilayer") or {}
    value = multi.get("ideal_sum_a", multi.get("witness_limit_a", row.get("capacity_a")))
    demand = row.get("demand_a")
    return value - demand if value is not None and demand is not None else row.get("margin_a")


def _paths(d):
    return {
        (r["role"], r.get("from", r.get("source", "")), r.get("to", ""), r.get("demand_a")): r
        for r in (d.get("ampacity") or {}).get("paths", [])
    }


def safeguards(old, new):
    paths = _paths(new)
    lost = []
    for key, r in _paths(old).items():
        other = paths.get(key)
        a = current_reserve(r)
        b = current_reserve(other) if other else None
        primary = r.get("margin_a")
        new_primary = (other or {}).get("margin_a")
        if (
            other is None
            or (r.get("status") == "pass" and other.get("status") != "pass")
            or (primary is not None and primary >= 0 and (new_primary is None or new_primary < 0))
            or (a is not None and (b is None or (a >= 0 and b < 0)))
        ):
            lost.append(
                dict(
                    path=list(key),
                    before_a=a,
                    after_a=b,
                    primary_before_a=primary,
                    primary_after_a=new_primary,
                )
            )
    return lost


def _native(d):
    n = d.get("native_drc", {})
    if not all(k in n for k in ("original", "strict")):
        return None
    return max(n[k]["errors"] + n[k]["unconnected"] for k in ("original", "strict"))


def _cost(d):
    margins = [current_reserve(r) for r in _paths(d).values()]
    quality = d.get("route_quality", {})
    pairs = quality.get("pairs", [])
    space = d.get("functional_space", {})
    returns = quality.get("returns", [])
    stubs = quality.get("trunks", [])
    # Normalize by per-channel design targets. A missing target does not imply zero clearance.
    ratios = [t.get("max_stub_mm", 0) / t["stub_limit_mm"] for t in stubs if t.get("stub_limit_mm")]
    ratios.extend(t["max_gap_mm"] / t["limit_mm"] for t in returns if t.get("limit_mm"))
    ratios.extend(
        leg["longest_uncoupled_mm"] / p["limit_mm"]
        for p in pairs
        if p.get("limit_mm")
        for leg in p["legs"]
    )
    return dict(
        missing=len(d["unknown"]) + sum(m is None for m in margins),
        hard=sum(
            f.startswith(
                ("projection/", "critical_loop/", "route_limit/", "loop_limit/", "space_limit/")
            )
            for f in d["functional_findings"]
        )
        + sum(
            i.get("status") == "blocked"
            for block in ("assembly", "copper_loops")
            for i in (d.get(block) or {}).get("findings", [])
        ),
        deficits=sum(m is not None and m < 0 for m in margins),
        via_imbalance=sum(p.get("via_imbalance", 0) for p in pairs),
        corridor_intrusions=sum(len(c["intrusions"]) for c in space.get("corridors", [])),
        worst_geometry_ratio=round(max(ratios, default=0.0), 6),
        max_uncoupled_mm=max(
            (leg["longest_uncoupled_mm"] for p in pairs for leg in p.get("legs", [])), default=0.0
        ),
        worst_deficit_a=round(max([0.0, *(-m for m in margins if m is not None)]), 6),
        max_stub_mm=max(
            (t.get("max_stub_mm") or 0.0 for t in d.get("route_quality", {}).get("trunks", [])),
            default=0.0,
        ),
        max_return_gap_mm=max(
            (t.get("max_gap_mm") or 0.0 for t in d.get("route_quality", {}).get("returns", [])),
            default=0.0,
        ),
        violations=len(d["findings"]),
    )


def _dominates(a, b):
    if (
        safeguards(b, a)
        or set(a["unknown"]) - set(b["unknown"])
        or set(a["findings"]) - set(b["findings"])
    ):
        return False
    better = bool(set(b["findings"]) - set(a["findings"]) or set(b["unknown"]) - set(a["unknown"]))
    for key in a["metrics"].keys() | b["metrics"].keys():
        av, bv = a["metrics"].get(key), b["metrics"].get(key)
        if key.startswith(("crossing/", "unshielded/")):
            av, bv = av or 0, bv or 0
        if bv is None:
            continue
        if av is None:
            return False
        delta = av - bv if key.startswith(("clearance/", "margin/")) else bv - av
        if delta < -1e-6:
            return False
        better |= delta > 1e-6
    return better


def select(current, references):
    """Return a Pareto set and a provisional choice. Never modify a project."""
    reports = [current, *references]
    if len(reports) > 33:
        raise ValueError("at most 32 other candidates")
    entries = []
    for index, d in enumerate(reports):
        if d.get("schema") != current["schema"] or d.get("conditions") != current["conditions"]:
            raise ValueError("incompatible topology, schema or operating conditions")
        values = [*d["metrics"].values(), *(current_reserve(r) for r in _paths(d).values())]
        if any(v is not None and not math.isfinite(v) for v in values):
            raise ValueError("invalid candidate metric")
        entries.append(
            dict(
                index=index,
                board_sha256=d.get("board_sha256"),
                native_errors=_native(d),
                costs=_cost(d),
                lost_paths=[],
                dominated_by=[],
            )
        )
    # Unrouted boards cannot veto a physically closed one.
    pool = [
        i
        for i, e in enumerate(entries)
        if e["native_errors"] in {None, 0} and not e["costs"]["hard"]
    ]
    for i, e in enumerate(entries):
        for j in pool:
            if i == j:
                continue
            e["lost_paths"].extend(
                dict(reference=j, **q) for q in safeguards(reports[j], reports[i])
            )
    viable = [i for i in pool if not entries[i]["lost_paths"]]
    for i, e in enumerate(entries):
        for j in viable:
            if i == j or (e["native_errors"] == 0 and entries[j]["native_errors"] is None):
                continue
            if _dominates(reports[j], reports[i]):
                e["dominated_by"].append(j)
    front = [i for i in viable if not entries[i]["dominated_by"]]

    def order(i):
        e = entries[i]
        cost = e["costs"]
        return (
            cost["missing"],
            cost["deficits"],
            cost["worst_deficit_a"],
            cost["via_imbalance"],
            cost["corridor_intrusions"],
            e["native_errors"] is None,
            cost["worst_geometry_ratio"],
            cost["violations"],
            cost["max_stub_mm"],
            cost["max_uncoupled_mm"],
            cost["max_return_gap_mm"],
            i,
        )

    best = min(front, key=order) if front else None
    return dict(
        candidates=entries,
        pareto=front,
        recommended_index=best,
        recommended_sha256=entries[best]["board_sha256"] if best is not None else None,
        status="no_safe_choice"
        if best is None
        else "tradeoff"
        if len({entries[i]["board_sha256"] or i for i in front}) > 1
        else "selected",
        scope="Index 0 is current. Prioritize coverage, reserve, via balance and clear corridors. "
        "Compare worst normalized route budgets. Re-run the gate on the actual file.",
    )
