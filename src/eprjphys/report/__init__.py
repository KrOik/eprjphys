"""Compact Top-N summaries, offline HTML reports, and multi-revision board diffs."""

from __future__ import annotations

from eprjphys.report.board_diff import (
    BoardDiffReport,
    MetricDelta,
    RailDiffEntry,
    compute_board_diff,
    render_board_diff_markdown,
)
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
    "BoardDiffReport",
    "DEFAULT_MODELING_DISCLAIMER",
    "HotspotEntry",
    "HotspotSummary",
    "HtmlReportData",
    "LayerFieldMap",
    "MetricDelta",
    "PatchStatusEntry",
    "RailDiffEntry",
    "ReturnPathOverlay",
    "ViaTableRow",
    "compute_board_diff",
    "render_board_diff_markdown",
    "render_interactive_html_report",
    "render_offline_html_summary",
    "write_interactive_html_report",
]
