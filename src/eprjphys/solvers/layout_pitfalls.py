"""Read-only layout audit. A warning is evidence for review, not a DRC error."""

from __future__ import annotations

from time import perf_counter

from shapely.errors import GEOSException

from eprjphys.core.ir import BoardGeometry
from eprjphys.core.observability import get_active_timing_collector
from eprjphys.core.telemetry import bucket_count, get_telemetry_tracker

from .layout_copper import InvalidCopperError
from .layout_model import LayoutAudit, LayoutContext
from .layout_necks import check_necks, check_spokes
from .layout_returns import check_decoupling, check_protection
from .layout_switching import (
    check_feedback,
    check_kelvin,
    check_sensitive,
    check_thermal_pads,
)


def audit_layout(board: BoardGeometry, intent=None) -> LayoutAudit:
    """Screen all eligible nets once, irrespective of the selected DC rail.

    Missing evidence is never counted as a clean measurement. No source path,
    component, net, coordinate or engineering result is sent to telemetry.
    """
    start = perf_counter()
    status = "error"
    audit = LayoutAudit()
    try:
        try:
            ctx = LayoutContext(board, intent)
        except (GEOSException, InvalidCopperError):
            audit.skipped["invalid_copper"] += 1
            return audit
        audit = ctx.audit
        for check in (
            check_protection,
            check_decoupling,
            check_feedback,
            check_kelvin,
            check_thermal_pads,
            check_necks,
            check_spokes,
            check_sensitive,
        ):
            try:
                check(ctx)
            except GEOSException:
                # Retain independent checks and flag the affected family. Do
                # not let an invalid polygon silently certify a clean board.
                audit.skipped[check.__name__ + "_invalid_geometry"] += 1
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
