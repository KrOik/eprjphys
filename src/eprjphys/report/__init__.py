"""Compact Top-N summaries and offline interactive HTML report generation."""

from __future__ import annotations

from eprjphys.report.html_report import (
    DEFAULT_MODELING_DISCLAIMER,
    BeforeAfterComparison,
    HotspotEntry,
    HtmlReportData,
    LayerFieldMap,
    PatchStatusEntry,
    ReturnPathOverlay,
    ViaTableRow,
    render_interactive_html_report,
    write_interactive_html_report,
)
from eprjphys.report.summary import HotspotSummary, render_offline_html_summary

__all__ = [
    "BeforeAfterComparison",
    "DEFAULT_MODELING_DISCLAIMER",
    "HotspotEntry",
    "HotspotSummary",
    "HtmlReportData",
    "LayerFieldMap",
    "PatchStatusEntry",
    "ReturnPathOverlay",
    "ViaTableRow",
    "render_interactive_html_report",
    "render_offline_html_summary",
    "write_interactive_html_report",
]
