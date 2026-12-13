"""Symmetric process perturbations around a nominal routed cross-section."""

import math
from dataclasses import replace


def fab_band(
    geom,
    width_mm,
    target_ohm,
    *,
    gap_mm=None,
    tolerance_pct=10,
    h_pct=10,
    er_pct=5,
    t_pct=10,
    width_pct=10,
    nominal=None,
):
    if min(h_pct, er_pct, t_pct, width_pct) < 0 or max(h_pct, er_pct, t_pct, width_pct) >= 100:
        raise ValueError("Process tolerances must be in [0, 100)")
    if target_ohm <= 0 or tolerance_pct < 0:
        raise ValueError("Invalid impedance window")

    def evaluate(h=1, er=1, t=1, w=1):
        g = replace(
            geom,
            h_mm=geom.h_mm * h,
            er=max(1, geom.er * er),
            t_mm=geom.t_mm * t,
            b_mm=(geom.b_mm - geom.t_mm) * h + geom.t_mm * t if geom.b_mm else None,
            h1_mm=geom.h1_mm * h if geom.h1_mm else None,
            h2_mm=geom.h2_mm * h if geom.h2_mm else None,
        )
        if gap_mm is not None:
            return g.coupled(width_mm * w, max(0, gap_mm - width_mm * (w - 1)))[2]
        return g.z0(width_mm * w)[0]

    z = evaluate() if nominal is None else nominal
    delta = {}
    for key, pct in dict(h=h_pct, er=er_pct, t=t_pct, w=width_pct).items():
        delta[key] = (evaluate(**{key: 1 + pct / 100}) - evaluate(**{key: 1 - pct / 100})) / 2
    rss = math.hypot(*delta.values())
    wc = sum(map(abs, delta.values()))
    margin = target_ohm * tolerance_pct / 100 - abs(z - target_ohm)

    def state(span):
        return "nominal_outside" if margin < 0 else "band_leaves" if span > margin else "inside"

    return dict(
        nominal_ohm=z,
        target_ohm=target_ohm,
        delta_ohm=delta,
        rss_ohm=rss,
        wc_ohm=wc,
        rss_range=[z - rss, z + rss],
        wc_range=[z - wc, z + wc],
        status=state(wc),
        rss_status=state(rss),
        sensitivity_source="formula",
        etch_closes_gap=gap_mm is not None and gap_mm <= width_mm * width_pct / 100,
    )
