"""Two-sided worst-case voltage budgets. Ripple sources are independent peak values."""

from math import hypot, isfinite


def limits(value, voltage_v):
    if value is None:
        return None

    def side(v):
        if str(v).endswith("%"):
            return abs(voltage_v) * float(v[:-1]) * 10
        return float(v)

    pair = list(map(side, value if isinstance(value, (tuple, list)) else [value, value]))
    if len(pair) != 2 or min(pair) < 0 or not all(map(isfinite, pair)):
        raise ValueError("Expect nonnegative lower/upper mV allowances")
    return pair


def stack(load, nominal, delta, accuracy, ripples, transient, valid=True):
    if ripples is not None and any(x < 0 or not isfinite(x) for x in ripples):
        raise ValueError("Ripple peaks must be finite nonnegative magnitudes")
    rss = hypot(*ripples) if ripples is not None else None
    low, high = delta if isinstance(delta, (tuple, list)) else (delta, delta)
    if nominal < 0 and delta is not None:
        low, high = -high, -low
    dc = [accuracy - low, accuracy + high] if accuracy is not None and delta is not None else None
    under_key, over_key = (
        ("overshoot_mv", "undershoot_mv")
        if nominal < 0
        else ("undershoot_mv", "overshoot_mv")
    )
    ac = (
        [rss + transient[k] for k in (under_key, over_key)]
        if rss is not None and transient
        else None
    )
    total = [a + b for a, b in zip(dc, ac, strict=True)] if dc and ac else None
    rows = []
    for key, actual in (("dc", dc), ("ac", ac), ("total", total)):
        budget = limits(getattr(load, key + "_tolerance"), nominal)
        margin = [b - a for b, a in zip(budget, actual, strict=True)] if actual and budget else None
        status = (
            "INCOMPLETE"
            if margin is None or not valid
            else ("PASS" if min(margin) >= 0 else "FAIL")
        )
        rows.append(
            dict(kind=key, used_mv=actual, limit_mv=budget, margin_mv=margin, status=status)
        )
    statuses = {r["status"] for r in rows}
    status = "FAIL" if "FAIL" in statuses else "INCOMPLETE" if "INCOMPLETE" in statuses else "PASS"
    return dict(
        status=status,
        rows=rows,
        ripple_rss_mv=rss,
        delta_mv=delta,
        accuracy_mv=accuracy,
        worst_margin_mv=min((min(r["margin_mv"]) for r in rows if r["margin_mv"]), default=None),
    )
