from dataclasses import replace

from .fab_tolerance import fab_band


def compare_stackups(board, report, tolerance_pct=10, **process):
    from eprjphys.core.stackup_presets import apply_stackup_preset, list_stackup_presets

    from .impedance import _resolve_layer_transmission_geometry

    rows = []
    for preset in list_stackup_presets(layer_count=len(board.copper_layers())):
        candidate = apply_stackup_preset(board, preset.id)
        checks = {}
        for c in (*report.single_ended_checks, *report.diff_pair_checks):
            geom = replace(
                _resolve_layer_transmission_geometry(candidate, c.layer),
                include_soldermask=report.include_soldermask,
                soldermask_er=preset.soldermask_er,
                soldermask_c1_mm=preset.soldermask_over_substrate_mm,
                soldermask_c2_mm=preset.soldermask_over_trace_mm,
                soldermask_c3_mm=preset.soldermask_between_traces_mm,
                etch_factor=4 if report.include_soldermask else None,
            )
            diff = hasattr(c, "pair_name")
            if diff and c.gap_mm is None:
                continue
            band = fab_band(
                geom,
                c.width_mm,
                c.target_z_diff_ohm if diff else c.target_z0_ohm,
                gap_mm=c.gap_mm if diff else None,
                tolerance_pct=tolerance_pct,
                **process,
            )
            checks[c.pair_name if diff else c.net] = {
                k: band[k] for k in ("nominal_ohm", "status", "rss_status", "wc_ohm", "rss_ohm")
            }
        rows.append(dict(preset=preset.id, source="preset", checks=checks))
    return rows
