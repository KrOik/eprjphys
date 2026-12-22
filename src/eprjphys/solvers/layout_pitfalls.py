"""Read-only layout audit. A warning is evidence for review, not a DRC error."""

from __future__ import annotations

import re
from collections.abc import Mapping
from time import perf_counter
from typing import Any

from shapely.errors import GEOSException

from eprjphys.core.ir import BoardGeometry
from eprjphys.core.layout_limits import (
    LAYOUT_LIMITS,
    LayoutLimit,
    resolve_layout_limits,
    use_layout_limits,
)
from eprjphys.core.observability import get_active_timing_collector
from eprjphys.core.ota_registry import get_ota_compiled
from eprjphys.core.performance_mode import current_performance_budget
from eprjphys.core.telemetry import bucket_count, get_telemetry_tracker

from .layout_copper import InvalidCopperError
from .layout_huawei import (
    check_3w_crosstalk_spacing,
    check_20h_plane_pullback,
    check_acute_angle,
    check_component_edge_clearance,
    check_copper_edge_clearance,
    check_diff_intra_skew,
    check_hs_plane_split_crossing,
    check_hs_stub_length,
    check_mounting_hole_keepout,
    check_return_via_distance,
    check_tombstone_asymmetry,
    check_via_in_pad,
)
from .layout_model import LayoutAudit, LayoutContext, description
from .layout_necks import check_necks, check_spokes
from .layout_returns import check_decoupling, check_protection, prepare_decoupling
from .layout_review import LayoutCache, dispatch_review, merge_review, receive_review, review_worker
from .layout_switching import (
    check_crystal_keepout,
    check_feedback,
    check_kelvin,
    check_sensitive,
    check_thermal_pads,
)
from .progressive_hooks import check_solver_cancelled

_BAT_POS_NET_RE = re.compile(
    r"(?:^|[_\-\s/])(?:V?BATT?\+|VBAT|B\+|BAT_?POS|CELL\+|PACK\+)(?:$|[_\-\s/])",
    re.I,
)
_BAT_NEG_NET_RE = re.compile(
    r"(?:^|[_\-\s/])(?:B-|V?BATT?-|BAT_?NEG|CELL-|PACK-|B_?MINUS)(?:$|[_\-\s/])",
    re.I,
)
_BAT_PROTECT_IC_RE = re.compile(
    r"DW01|XB\d{3,4}|FS8205|BQ2\d{3}|TP405\d|IP53\d{2}|CN37\d{2}|CW2015|MAX170|BMS|PROTECT|CHARG",
    re.I,
)
_BAT_CONN_REF_RE = re.compile(r"^(?:BAT\d*|BT\d*|J\d+|P\d+|CN\d+|CON\d+|H\d+)$", re.I)
_EXT_CONN_REF_RE = re.compile(r"^(?:USB\d*|TYPEC\d*|J\d+|P\d+|CN\d+|H\d+|CON\d+)$", re.I)
_EXT_HEADER_REF_RE = re.compile(r"^(?:J\d+|P\d+|H\d+|CN\d+|CON\d+)$", re.I)
_EXT_SIGNAL_NET_RE = re.compile(
    r"(?:^|[_\-\s/])(?:"
    r"USB[_\-]?D[PM\+\-]|D[\+\-]|DP|DM|"
    r"TXD?\d*|RXD?\d*|UART\d*[_\-]?(?:TX|RX)|"
    r"CAN[HL]|RS485[_\-]?[AB]?|SWDIO|SWCLK|"
    r"SCL\d*|SDA\d*|HDMI|ETH|MDIO|MDC"
    r")(?:$|[_\-\s/])",
    re.I,
)
_EXT_POWER_NET_RE = re.compile(
    r"^(?:VBAT|BAT\+|VBUS|\+?5V0?|\+?3V3|\+?3\.3V|VDD_?3V3|VCC_?5V|VCC_?3V3)$",
    re.I,
)
_ESD_PART_RE = re.compile(
    r"ESD|TVS|USBLC|SRV05|PESD|RCLAMP|PRTR|TPD\d|SMF|SMAJ|SMBJ|SM712|"
    r"0402ESDA|0201ESDA|0603ESDA|ESD5Z|ESD9B|ESD3V3|ESD5V0|NUP2105|PSUR\d|"
    r"AZ\d{4}|SP050\d|LESD|瞬态抑制|静电",
    re.I,
)
_POWER_PROTECT_RE = re.compile(
    r"FUSE|PTC|POLY|自恢复|保险丝|SS\d{2}|B5819|1N58|MBR|SCHOTTKY|BAT54|二极管|"
    r"MOS|AO34|SI23|PMOS|NMOS|AGM6014|FDC3612|AP30P30|WNM\d{4}|WPM\d{4}|CJ23\d\d|2SK3018|"
    r"SY628|TPS255|TPS259|MT9700|LPW520\d|SGM255\d|SGM259\d|LM66200|LM74700|"
    r"限流开关|负载开关|理想二极管",
    re.I,
)
_ZERO_OHM_RE = re.compile(r"^(?:0+(?:\.0+)?\s*(?:R|OHM|Ω)?|0R0*|JMP|JUMPER|SHORT)$", re.I)


def _matches_bat_protect_ic(desc: str) -> bool:
    if _BAT_PROTECT_IC_RE.search(desc):
        return True
    extra = get_ota_compiled("protection_and_audit").get("bat_protect_ic_patterns", ())
    return any(p.search(desc) for p in extra)


def _matches_esd_part(desc: str) -> bool:
    if _ESD_PART_RE.search(desc):
        return True
    extra = get_ota_compiled("protection_and_audit").get("esd_part_patterns", ())
    return any(p.search(desc) for p in extra)


def _matches_power_protect(desc: str) -> bool:
    if _POWER_PROTECT_RE.search(desc):
        return True
    extra = get_ota_compiled("protection_and_audit").get("power_protect_patterns", ())
    return any(p.search(desc) for p in extra)


def _is_fitted(part) -> bool:
    return not (part.placement and part.placement.dnp)


def check_battery_b_minus_gnd_short(ctx: LayoutContext) -> None:
    """Flag battery B- directly merged/shorted to system GND, bypassing protection ICs."""
    all_nets = set(ctx.attached.keys()) | set(ctx.copper.nets)
    bat_pos_nets = sorted(n for n in all_nets if _BAT_POS_NET_RE.search(n))
    if not bat_pos_nets:
        return

    bat_neg_nets = sorted(n for n in all_nets if _BAT_NEG_NET_RE.search(n))
    bat_neg_set = set(bat_neg_nets)
    sys_grounds = ctx.grounds - bat_neg_set
    has_protect_ic = any(
        _is_fitted(part) and _matches_bat_protect_ic(description(part))
        for part in ctx.parts.values()
    )

    # Case (a): Battery connector ties BAT+ and system GND directly while protection/B- exists.
    if sys_grounds and (has_protect_ic or bat_neg_nets):
        for ref, part in sorted(ctx.parts.items()):
            if not _is_fitted(part) or not _BAT_CONN_REF_RE.match(ref):
                continue
            pads = ctx.pads_for(ref)
            pos_pads = [p for p in pads if p.net in bat_pos_nets]
            gnd_pads = [p for p in pads if p.net in sys_grounds]
            if pos_pads and gnd_pads:
                gpad = gnd_pads[0]
                ctx.audit.record(
                    "BATTERY_B_MINUS_DIRECT_GND_SHORT",
                    1,
                    pad=gpad,
                    net=gpad.net,
                    layer=ctx.layer(ref),
                    connector=ref,
                    bat_pos_net=pos_pads[0].net,
                    reason="battery_connector_direct_gnd",
                )

    # Case (b): Explicit B- net directly bridged to system GND via 0-ohm resistor/jumper.
    if bat_neg_nets and sys_grounds:
        for ref, part in sorted(ctx.parts.items()):
            if not _is_fitted(part):
                continue
            if not re.match(r"^(?:R|JP|NT|SJ)\d+", ref, re.I):
                continue
            val = (part.placement.value if part.placement else "").strip()
            if ref.upper().startswith("R") and not _ZERO_OHM_RE.match(val):
                continue
            pads = ctx.pads_for(ref)
            neg_pads = [p for p in pads if p.net in bat_neg_set]
            gnd_pads = [p for p in pads if p.net in sys_grounds]
            if neg_pads and gnd_pads:
                npad = neg_pads[0]
                ctx.audit.record(
                    "BATTERY_B_MINUS_DIRECT_GND_SHORT",
                    1,
                    pad=npad,
                    net=npad.net,
                    layer=ctx.layer(ref),
                    connector=ref,
                    bat_pos_net=bat_pos_nets[0],
                    reason="b_minus_zero_ohm_bridge_to_gnd",
                )


def _net_has_esd_or_series_protection(ctx: LayoutContext, net_name: str, conn_ref: str) -> bool:
    for part in ctx.attached.get(net_name, ()):
        if part.ref == conn_ref or not _is_fitted(part):
            continue
        desc = description(part)
        if _matches_esd_part(desc) or re.match(r"^(?:TVS|ESD|PESD|SRV|USBLC)\d*", part.ref, re.I):
            return True
        if re.match(r"^(?:R|RN|FB|BL|L|CM|CMC)\d+", part.ref, re.I):
            # Series protection resistor / ferrite / common-mode choke on the port line.
            return True
    return False


def check_external_port_esd(ctx: LayoutContext) -> None:
    """Flag external connectors/headers with exposed signal nets lacking ESD/TVS protection."""
    for ref, part in sorted(ctx.parts.items()):
        if not _is_fitted(part) or not _EXT_CONN_REF_RE.match(ref):
            continue
        unprotected_pads = []
        seen_nets: set[str] = set()
        for pad in ctx.pads_for(ref):
            if (
                not pad.net
                or pad.net in seen_nets
                or pad.net in ctx.grounds
                or pad.net in ctx.rails
            ):
                continue
            if not _EXT_SIGNAL_NET_RE.search(pad.net):
                continue
            seen_nets.add(pad.net)
            if not _net_has_esd_or_series_protection(ctx, pad.net, ref):
                unprotected_pads.append(pad)
        if unprotected_pads:
            first_pad = unprotected_pads[0]
            ctx.audit.record(
                "EXTERNAL_PORT_MISSING_ESD_PROTECTION",
                len(unprotected_pads),
                pad=first_pad,
                net=first_pad.net,
                layer=ctx.layer(ref),
                connector=ref,
                unprotected_nets=sorted(p.net for p in unprotected_pads),
            )


def _power_net_has_protection(ctx: LayoutContext, net_name: str, header_ref: str) -> bool:
    for part in ctx.attached.get(net_name, ()):
        if part.ref == header_ref or not _is_fitted(part):
            continue
        if re.match(r"^(?:F|FU|FH|FB|BL|PTC|D|Q|M)\d+", part.ref, re.I):
            return True
        if _matches_power_protect(description(part)):
            return True
    return False


def check_external_header_power(ctx: LayoutContext) -> None:
    """Flag external headers exposing power rails without over-current/reverse protection."""
    fitted_parts = [p for p in ctx.parts.values() if _is_fitted(p)]
    if len(fitted_parts) < 2:
        return
    for ref, part in sorted(ctx.parts.items()):
        if not _is_fitted(part) or not _EXT_HEADER_REF_RE.match(ref):
            continue
        unprotected_pads = []
        seen_nets: set[str] = set()
        for pad in ctx.pads_for(ref):
            if not pad.net or pad.net in seen_nets or pad.net in ctx.grounds:
                continue
            if not _EXT_POWER_NET_RE.match(pad.net):
                continue
            seen_nets.add(pad.net)
            if not _power_net_has_protection(ctx, pad.net, ref):
                unprotected_pads.append(pad)
        if unprotected_pads:
            first_pad = unprotected_pads[0]
            ctx.audit.record(
                "EXTERNAL_HEADER_UNPROTECTED_POWER",
                len(unprotected_pads),
                pad=first_pad,
                net=first_pad.net,
                layer=ctx.layer(ref),
                connector=ref,
                unprotected_rails=sorted(p.net for p in unprotected_pads),
            )


_CHECK_RULE_CODES: dict[Any, tuple[str, ...]] = {
    check_protection: ("LAY_PROTECTION_STUB", "LAY_PROTECTION_ORDER", "LAY_PROTECTION_RETURN"),
    check_decoupling: (
        "LAY_DECOUPLING_MISSING",
        "LAY_DECOUPLING_OPEN",
        "LAY_DECOUPLING_LENGTH",
        "LAY_DECOUPLING_AREA",
    ),
    check_feedback: ("LAY_FEEDBACK_LENGTH", "LAY_FEEDBACK_CLEARANCE"),
    check_kelvin: ("LAY_SHUNT_SHARED",),
    check_thermal_pads: ("LAY_THERMAL_VIAS",),
    check_necks: ("LAY_POUR_NECK",),
    check_spokes: ("LAY_PAD_SPOKES",),
    check_sensitive: ("LAY_SENSITIVE_CLEARANCE",),
    check_crystal_keepout: (
        "LAY_CRYSTAL_VIA",
        "LAY_CRYSTAL_NEXT_LAYER_VOID",
        "LAY_CRYSTAL_THIN_POUR",
    ),
    check_battery_b_minus_gnd_short: ("BATTERY_B_MINUS_DIRECT_GND_SHORT",),
    check_external_port_esd: ("EXTERNAL_PORT_MISSING_ESD_PROTECTION",),
    check_external_header_power: ("EXTERNAL_HEADER_UNPROTECTED_POWER",),
    check_acute_angle: ("LAY_ACUTE_ANGLE",),
    check_via_in_pad: ("LAY_VIA_IN_PAD",),
    check_copper_edge_clearance: ("LAY_COPPER_EDGE_CLEARANCE",),
    check_tombstone_asymmetry: ("LAY_TOMBSTONE_ASYMMETRY",),
    check_mounting_hole_keepout: ("LAY_MOUNTING_HOLE_KEEPOUT",),
    check_component_edge_clearance: ("LAY_COMPONENT_EDGE_CLEARANCE",),
    check_3w_crosstalk_spacing: ("LAY_3W_CROSSTALK_SPACING",),
    check_20h_plane_pullback: ("LAY_20H_PLANE_PULLBACK",),
    check_hs_plane_split_crossing: ("LAY_HS_PLANE_SPLIT_CROSSING",),
    check_return_via_distance: ("LAY_RETURN_VIA_DISTANCE",),
    check_hs_stub_length: ("LAY_HS_STUB_LENGTH",),
    check_diff_intra_skew: ("LAY_DIFF_INTRA_SKEW",),
}


def _review_pass(ctx, check, **kwargs):
    check_solver_cancelled()
    try:
        check(ctx, **kwargs)
    except GEOSException:
        # Retain independent checks. An invalid polygon must never certify a clean board.
        ctx.audit.skipped[check.__name__ + "_invalid_geometry"] += 1


def _run_checks(ctx, checks):
    budget = current_performance_budget()
    active = {codes[0] for _, codes in checks}
    overlap = (
        budget
        and budget.cpu_threads >= 8
        # One helper receives only the relevant layer geometry, no routing graphs.
        and min(budget.available_ram_mb, budget.memory_limit_mb) >= 1800
        and len(ctx.board.traces) >= 5000
        and {"LAY_PROTECTION_STUB", "LAY_DECOUPLING_MISSING", "LAY_POUR_NECK", "LAY_PAD_SPOKES"}
        <= active
    )
    dispatched = False
    with review_worker(overlap) as pipe:
        for fn, codes in checks:
            if dispatched and codes[0] in ("LAY_POUR_NECK", "LAY_PAD_SPOKES"):
                if codes[0] == "LAY_PAD_SPOKES":
                    continue
                try:
                    merge_review(ctx.audit, receive_review(pipe))
                    continue
                except (EOFError, OSError):
                    # Fall through to both independent local checks on worker exit.
                    dispatched = False
            if pipe is not None and codes[0] == "LAY_DECOUPLING_MISSING" and ctx.copper._prewarmed:
                try:
                    tasks = prepare_decoupling(ctx)
                except GEOSException:
                    ctx.audit.skipped[fn.__name__ + "_invalid_geometry"] += 1
                    continue
                try:
                    dispatch_review(pipe, ctx, min(5, budget.cpu_threads // 2))
                    dispatched = True
                except (GEOSException, OSError, TypeError, AttributeError):
                    pass
                _review_pass(ctx, fn, tasks=tasks)
            else:
                _review_pass(ctx, fn)


def audit_layout(
    board: BoardGeometry,
    intent=None,
    *,
    layout_limits: Mapping[str, LayoutLimit] | None = None,
    layout_limit_overrides: Mapping[str, Any] | None = None,
) -> LayoutAudit:
    """Screen all eligible nets once, irrespective of the selected DC rail.

    Missing evidence is never counted as a clean measurement. No source path,
    component, net, coordinate or engineering result is sent to telemetry.
    """
    start = perf_counter()
    status = "error"
    audit = LayoutAudit()
    effective_limits: dict[str, LayoutLimit] | None = None
    if layout_limits is not None:
        effective_limits = resolve_layout_limits(layout_limits)
    elif layout_limit_overrides is not None:
        effective_limits = resolve_layout_limits(layout_limit_overrides)
    try:
        check_solver_cancelled()
        with use_layout_limits(effective_limits) as active_limits:
            cache, key = LayoutCache.current(board, intent, effective_limits is not None)
            hit = cache.replay(board, key) if cache else None
            if hit is not None:
                audit = hit
            else:
                try:
                    ctx = LayoutContext(board, intent)
                except (GEOSException, InvalidCopperError):
                    audit.skipped["invalid_copper"] += 1
                    return audit
                audit = ctx.audit
                if cache:
                    audit._measurements = []
                checks = [
                    (fn, codes)
                    for fn, codes in _CHECK_RULE_CODES.items()
                    if any(
                        (
                            active_limits[c]
                            if effective_limits is not None
                            else LAYOUT_LIMITS[c]
                        ).enabled
                        for c in codes
                    )
                ]
                _run_checks(ctx, checks)
                check_solver_cancelled()
                if cache:
                    cache.publish(board, key, audit)
        audit.findings.sort(
            key=lambda f: (f.rule_code, f.net, f.refdes, f.pin, f.layer, f.x_mm, f.y_mm, f.measured)
        )
        status = "ok"
        return audit
    finally:
        ms = (perf_counter() - start) * 1000
        if recorder := get_active_timing_collector():
            recorder.record_phase("layout_audit", ms)
        get_telemetry_tracker().track(
            "solver.layout_audit",
            surface="solver",
            duration_ms=ms,
            status=status,
            properties={
                "components_bucket": bucket_count(len(board.components)),
                "findings_bucket": bucket_count(len(audit.findings)),
            },
        )
