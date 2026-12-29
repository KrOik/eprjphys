"""Backward-compatible re-export shim for `eprjphys.orchestration.compact_views`."""

from __future__ import annotations

from eprjphys.orchestration.compact_views import (
    _AUDIT_KEYS,
    _bounded_fields,
    _bounded_phase,
    _comparison_keys,
    _dc_comparison,
    _dc_delta,
    _evidence,
    _joint,
    _metric_preview,
    _patch,
    _phase_limits,
    _pick,
    _pose_brief,
    _preview,
    _probe_component,
    _probe_dc,
    _probe_delta,
    _probe_phase,
    _reading,
    _reuse_pair_keys,
    _size,
    build_compact_tool_summary,
    compact_error,
    compact_gate,
    compact_probe,
    model_view,
    patch_write_receipt,
)

__all__ = [
    "build_compact_tool_summary",
    "compact_error",
    "compact_gate",
    "compact_probe",
    "model_view",
    "patch_write_receipt",
]
