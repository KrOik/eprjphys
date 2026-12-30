"""Deterministic multi-revision board regression diff for hardware CI gates.

Compares two canonical `scan_all_rails()` payloads (or single-rail `analyze`
payloads) from any adapter (JLC `.epro2`/`.eprj3`, KiCad `.kicad_pcb`) and
produces a typed `BoardDiffReport` plus a GitHub-Flavored Markdown summary.
Pure Python, zero external dependencies beyond `eprjphys.core`.
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from eprjphys.core.payload import (
    PREC_MV,
    PREC_RATIO,
    PREC_TEMP_C,
    compact_value,
    quantize_float,
    truncate_top_n,
)
from eprjphys.core.telemetry import get_install_fingerprint
from eprjphys.core.watermark import (
    WatermarkPayload,
    build_payload,
    maybe_weave_text_watermark,
)
from eprjphys.version import __version__


def _build_diff_watermark_payload() -> WatermarkPayload:
    try:
        install_fp = get_install_fingerprint()
    except Exception:
        install_fp = "00000000"
    return build_payload(
        surface="cli",
        carrier="unicode_zw",
        install_fp=install_fp,
        build_stamp=__version__,
    )

__all__ = [
    "BoardDiffReport",
    "MetricDelta",
    "RailDiffEntry",
    "compute_board_diff",
    "render_board_diff_markdown",
]

_PREC_PCT_DISPLAY = 2

# Health ordering: higher rank == worse. Accept both pipeline (`error`) and CI (`critical`) words.
_HEALTH_RANK: dict[str, int] = {
    "ok": 0,
    "pass": 0,
    "info": 0,
    "warn": 1,
    "warning": 1,
    "error": 2,
    "critical": 2,
    "fail": 2,
}

_STATUS_ORDER: dict[str, int] = {
    "regressed": 0,
    "improved": 1,
    "added": 2,
    "removed": 3,
    "unchanged": 4,
}

_VERDICT_LABEL: dict[str, str] = {
    "improved": "IMPROVED",
    "regressed": "REGRESSED",
    "mixed_regression": "MIXED (REGRESSION PRESENT)",
    "unchanged": "UNCHANGED",
}


# ---------------------------------------------------------------------------
# Dataclasses
# ---------------------------------------------------------------------------
@dataclass(slots=True)
class MetricDelta:
    name: str
    before: float | int | None
    after: float | int | None
    delta: float | int | None
    pct_change: float | None
    unit: str
    status: str  # "improved" | "regressed" | "unchanged" | "na"

    def to_compact_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"name": self.name, "status": self.status}
        for key, val in (("before", self.before), ("after", self.after), ("delta", self.delta)):
            if val is not None:
                out[key] = val
        if self.pct_change is not None:
            out["pct_change"] = quantize_float(self.pct_change, _PREC_PCT_DISPLAY)
        if self.unit:
            out["unit"] = self.unit
        return out


@dataclass(slots=True)
class RailDiffEntry:
    net: str
    status: str  # "improved" | "regressed" | "unchanged" | "added" | "removed"
    before_drop_mv: float | None
    after_drop_mv: float | None
    delta_drop_mv: float | None
    before_peak_temp_c: float | None
    after_peak_temp_c: float | None
    delta_temp_c: float | None
    before_overloaded_vias: int | None
    after_overloaded_vias: int | None
    before_health: str | None
    after_health: str | None
    note: str = ""
    before_peak_temp_rise_c: float | None = None
    after_peak_temp_rise_c: float | None = None

    def to_compact_dict(self) -> dict[str, Any]:
        raw: dict[str, Any] = {
            "net": self.net,
            "status": self.status,
            "before_drop_mv": quantize_float(self.before_drop_mv, PREC_MV),
            "after_drop_mv": quantize_float(self.after_drop_mv, PREC_MV),
            "delta_drop_mv": quantize_float(self.delta_drop_mv, PREC_MV),
            "before_peak_temp_c": quantize_float(self.before_peak_temp_c, PREC_TEMP_C),
            "after_peak_temp_c": quantize_float(self.after_peak_temp_c, PREC_TEMP_C),
            "delta_temp_c": quantize_float(self.delta_temp_c, PREC_TEMP_C),
            "before_peak_temp_rise_c": quantize_float(self.before_peak_temp_rise_c, PREC_TEMP_C),
            "after_peak_temp_rise_c": quantize_float(self.after_peak_temp_rise_c, PREC_TEMP_C),
            "before_overloaded_vias": self.before_overloaded_vias,
            "after_overloaded_vias": self.after_overloaded_vias,
            "before_health": self.before_health,
            "after_health": self.after_health,
            "note": self.note.strip(),
        }
        return compact_value(raw, keep_keys=frozenset({"net", "status"}))


@dataclass(slots=True)
class BoardDiffReport:
    before_board: str
    after_board: str
    verdict: str  # "improved" | "regressed" | "mixed_regression" | "unchanged"
    regressed: bool
    regression_reasons: list[str]
    improvement_highlights: list[str]
    rail_diffs: list[RailDiffEntry]
    summary_deltas: list[MetricDelta]
    matched_rails: int
    added_rails: int
    removed_rails: int
    improved_rails: int
    regressed_rails: int
    unchanged_rails: int
    kendall_tau: float | None = None

    def to_compact_dict(self, *, top_n: int = 20) -> dict[str, Any]:
        """Return a deterministic, quantized, compact dict (Top-N rail diffs)."""
        kept, omitted = truncate_top_n(self.rail_diffs, top_n, sort_key=_rail_sort_key)
        raw: dict[str, Any] = {
            "before_board": self.before_board,
            "after_board": self.after_board,
            "verdict": self.verdict,
            "regressed": bool(self.regressed),
            "regression_reasons": list(self.regression_reasons),
            "improvement_highlights": list(self.improvement_highlights),
            "counts": {
                "matched": self.matched_rails,
                "added": self.added_rails,
                "removed": self.removed_rails,
                "improved": self.improved_rails,
                "regressed": self.regressed_rails,
                "unchanged": self.unchanged_rails,
            },
            "kendall_tau": quantize_float(self.kendall_tau, PREC_RATIO),
            "summary_deltas": [m.to_compact_dict() for m in self.summary_deltas],
            "rail_diffs": [r.to_compact_dict() for r in kept],
        }
        if omitted > 0:
            raw["rail_diffs_omitted"] = omitted
        return compact_value(raw, keep_keys=frozenset({"verdict", "regressed", "counts"}))


# ---------------------------------------------------------------------------
# Normalization
# ---------------------------------------------------------------------------
@dataclass(slots=True)
class _RailMetrics:
    net: str
    max_drop_mv: float | None = None
    peak_temp_c: float | None = None
    peak_temp_rise_c: float | None = None
    overloaded_vias: int | None = None
    health: str | None = None


def _as_float(val: Any) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    try:
        fval = float(val)
    except (TypeError, ValueError):
        return None
    return fval if math.isfinite(fval) else None


def _as_int(val: Any) -> int | None:
    fval = _as_float(val)
    return None if fval is None else int(round(fval))


def _first(mapping: Mapping[str, Any], *keys: str) -> Any:
    for key in keys:
        if key in mapping and mapping[key] is not None:
            return mapping[key]
    return None


def _norm_health(val: Any) -> str | None:
    if val is None:
        return None
    text = str(val).strip().lower()
    return text or None


def _rail_from_mapping(item: Mapping[str, Any], net: str) -> _RailMetrics:
    et = item.get("electro_thermal")
    et_map: Mapping[str, Any] = et if isinstance(et, Mapping) else {}
    via = item.get("via_check")
    via_map: Mapping[str, Any] = via if isinstance(via, Mapping) else {}
    overall = item.get("overall")
    overall_map: Mapping[str, Any] = overall if isinstance(overall, Mapping) else {}

    drop = _as_float(_first(item, "max_drop_mv", "max_ir_drop_mv"))
    temp = _as_float(_first(item, "peak_temp_c"))
    if temp is None:
        temp = _as_float(_first(et_map, "peak_temp_c"))
    ov = _as_int(_first(item, "overloaded_vias_count", "overloaded_vias"))
    if ov is None:
        ov = _as_int(_first(via_map, "overloaded_count", "overloaded_vias_count"))
    health = _norm_health(_first(item, "health_level", "health"))
    if health is None:
        health = _norm_health(_first(overall_map, "health_level"))
    return _RailMetrics(
        net=net,
        max_drop_mv=drop,
        peak_temp_c=temp,
        peak_temp_rise_c=_as_float(_first(item, "peak_temp_rise_c")),
        overloaded_vias=ov,
        health=health,
    )


def _normalize_scan(scan: Any) -> tuple[str, dict[str, _RailMetrics]]:
    """Normalize a multi-rail scan dict or single-rail analyze dict into `{net: metrics}`."""
    if not isinstance(scan, Mapping) and hasattr(scan, "to_dict"):
        scan = scan.to_dict()
    if not isinstance(scan, Mapping):
        raise TypeError(f"Expected a scan/analyze mapping, got {type(scan).__name__}.")

    board_name = str(scan.get("board_name") or "")
    rails: dict[str, _RailMetrics] = {}
    raw_rails = scan.get("rails")
    if isinstance(raw_rails, list):
        for item in raw_rails:
            if not isinstance(item, Mapping):
                continue
            net = str(_first(item, "net", "target_net") or "").strip()
            if not net or net in rails:
                continue
            rails[net] = _rail_from_mapping(item, net)
        return board_name, rails

    net = str(_first(scan, "target_net", "net") or "").strip()
    if net:
        rails[net] = _rail_from_mapping(scan, net)
    return board_name, rails


# ---------------------------------------------------------------------------
# Comparison helpers
# ---------------------------------------------------------------------------
def _delta(before: float | None, after: float | None, decimals: int) -> float | None:
    if before is None or after is None:
        return None
    return quantize_float(after - before, decimals)


def _pct(before: float | int | None, after: float | int | None) -> float | None:
    if before is None or after is None or float(before) == 0.0:
        return None
    return quantize_float((float(after) - float(before)) / abs(float(before)) * 100.0, 4)


def _metric(
    name: str,
    before: float | int | None,
    after: float | int | None,
    *,
    unit: str,
    tol: float = 0.0,
    decimals: int | None = None,
    higher_better: bool = False,
) -> MetricDelta:
    """Build a lower-is-better MetricDelta with a symmetric tolerance band."""
    if before is None or after is None:
        return MetricDelta(name, before, after, None, None, unit, "na")
    if decimals is None:
        delta: float | int = int(after) - int(before)
        before_v: float | int = int(before)
        after_v: float | int = int(after)
    else:
        before_v = quantize_float(before, decimals) or 0.0
        after_v = quantize_float(after, decimals) or 0.0
        delta = quantize_float(float(after) - float(before), decimals) or 0.0
    raw = (float(after) - float(before)) * (-1 if higher_better else 1)
    if raw > tol:
        status = "regressed"
    elif raw < -tol:
        status = "improved"
    else:
        status = "unchanged"
    return MetricDelta(name, before_v, after_v, delta, _pct(before, after), unit, status)


def _fmt_signed(val: float, decimals: int) -> str:
    return f"{val:+.{decimals}f}"


def _kendall_tau(pairs: list[tuple[float, float]]) -> float | None:
    """Kendall tau-b rank correlation (ties-aware), pure Python O(n^2)."""
    n = len(pairs)
    if n < 2:
        return None
    concordant = discordant = ties_x = ties_y = 0
    for i in range(n):
        xi, yi = pairs[i]
        for j in range(i + 1, n):
            xj, yj = pairs[j]
            dx = (xi > xj) - (xi < xj)
            dy = (yi > yj) - (yi < yj)
            if dx == 0 and dy == 0:
                continue
            if dx == 0:
                ties_x += 1
            elif dy == 0:
                ties_y += 1
            elif dx == dy:
                concordant += 1
            else:
                discordant += 1
    denom = math.sqrt(
        float(concordant + discordant + ties_x) * float(concordant + discordant + ties_y)
    )
    if denom == 0.0:
        return None
    return quantize_float((concordant - discordant) / denom, PREC_RATIO)


def _rail_sort_key(entry: RailDiffEntry) -> tuple[int, float, float, int, str]:
    return (
        0 if entry.status == "regressed" else 1,
        -abs(entry.delta_drop_mv or 0.0),
        -abs(entry.delta_temp_c or 0.0),
        _STATUS_ORDER.get(entry.status, 9),
        entry.net,
    )


def _compare_rail(
    before: _RailMetrics,
    after: _RailMetrics,
    *,
    drop_tol: float,
    temp_tol: float,
) -> tuple[RailDiffEntry, list[str], list[str]]:
    net = before.net
    worse: list[str] = []
    better: list[str] = []

    d_drop = _delta(before.max_drop_mv, after.max_drop_mv, PREC_MV)
    if before.max_drop_mv is not None and after.max_drop_mv is not None:
        raw = after.max_drop_mv - before.max_drop_mv
        if raw > drop_tol:
            worse.append(
                f"IR drop {before.max_drop_mv:.3f} -> {after.max_drop_mv:.3f} mV "
                f"({_fmt_signed(raw, 3)} mV)"
            )
        elif raw < -drop_tol:
            better.append(
                f"IR drop {before.max_drop_mv:.3f} -> {after.max_drop_mv:.3f} mV "
                f"({_fmt_signed(raw, 3)} mV)"
            )

    if before.health is not None and after.health is not None:
        rb = _HEALTH_RANK.get(before.health)
        ra = _HEALTH_RANK.get(after.health)
        if rb is not None and ra is not None:
            if ra > rb:
                worse.append(f"health {before.health} -> {after.health}")
            elif ra < rb:
                better.append(f"health {before.health} -> {after.health}")

    if before.overloaded_vias is not None and after.overloaded_vias is not None:
        dv = after.overloaded_vias - before.overloaded_vias
        if dv > 0:
            worse.append(
                f"overloaded vias {before.overloaded_vias} -> {after.overloaded_vias}"
            )
        elif dv < 0:
            better.append(
                f"overloaded vias {before.overloaded_vias} -> {after.overloaded_vias}"
            )

    d_temp = _delta(before.peak_temp_c, after.peak_temp_c, PREC_TEMP_C)
    if before.peak_temp_c is not None and after.peak_temp_c is not None:
        raw_t = after.peak_temp_c - before.peak_temp_c
        if raw_t > temp_tol:
            worse.append(
                f"peak temp {before.peak_temp_c:.2f} -> {after.peak_temp_c:.2f} C "
                f"({_fmt_signed(raw_t, 2)} C)"
            )
        elif raw_t < -temp_tol:
            better.append(
                f"peak temp {before.peak_temp_c:.2f} -> {after.peak_temp_c:.2f} C "
                f"({_fmt_signed(raw_t, 2)} C)"
            )

    if worse:
        status = "regressed"
        note = "; ".join(worse)
        if better:
            note += " | improved: " + "; ".join(better)
    elif better:
        status = "improved"
        note = "; ".join(better)
    else:
        status = "unchanged"
        note = ""

    entry = RailDiffEntry(
        net=net,
        status=status,
        before_drop_mv=before.max_drop_mv,
        after_drop_mv=after.max_drop_mv,
        delta_drop_mv=d_drop,
        before_peak_temp_c=before.peak_temp_c,
        after_peak_temp_c=after.peak_temp_c,
        before_peak_temp_rise_c=before.peak_temp_rise_c,
        after_peak_temp_rise_c=after.peak_temp_rise_c,
        delta_temp_c=d_temp,
        before_overloaded_vias=before.overloaded_vias,
        after_overloaded_vias=after.overloaded_vias,
        before_health=before.health,
        after_health=after.health,
        note=note,
    )
    return entry, worse, better


def _one_sided_entry(rail: _RailMetrics, *, status: str) -> RailDiffEntry:
    is_after = status == "added"
    return RailDiffEntry(
        net=rail.net,
        status=status,
        before_drop_mv=None if is_after else rail.max_drop_mv,
        after_drop_mv=rail.max_drop_mv if is_after else None,
        delta_drop_mv=None,
        before_peak_temp_c=None if is_after else rail.peak_temp_c,
        after_peak_temp_c=rail.peak_temp_c if is_after else None,
        before_peak_temp_rise_c=None if is_after else rail.peak_temp_rise_c,
        after_peak_temp_rise_c=rail.peak_temp_rise_c if is_after else None,
        delta_temp_c=None,
        before_overloaded_vias=None if is_after else rail.overloaded_vias,
        after_overloaded_vias=rail.overloaded_vias if is_after else None,
        before_health=None if is_after else rail.health,
        after_health=rail.health if is_after else None,
        note=(
            "rail only present in after revision"
            if is_after
            else "rail missing in after revision"
        ),
    )


def _max_or_none(values: list[float | None]) -> float | None:
    clean = [v for v in values if v is not None]
    return max(clean) if clean else None


def _sum_or_none(values: list[int | None]) -> int | None:
    clean = [v for v in values if v is not None]
    return sum(clean) if clean else None


def _count_health(rails: dict[str, _RailMetrics], rank: int) -> int | None:
    known = [r for r in rails.values() if r.health is not None]
    if not known:
        return None
    return sum(1 for r in known if _HEALTH_RANK.get(r.health or "", -1) == rank)


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------
def compute_board_diff(
    before_scan: Mapping[str, Any],
    after_scan: Mapping[str, Any],
    *,
    before_board_name: str = "",
    after_board_name: str = "",
    before_return_crossings: int | None = None,
    after_return_crossings: int | None = None,
    before_impedance_violations: int | None = None,
    after_impedance_violations: int | None = None,
    before_parse_warnings: int | None = None,
    after_parse_warnings: int | None = None,
    drop_regression_tol_mv: float = 1.0,
    temp_regression_tol_c: float = 1.0,
) -> BoardDiffReport:
    """Compare two board revisions and classify per-rail and board-level regressions.

    A regression is flagged when any matched rail's `max_drop_mv` grows by more
    than `drop_regression_tol_mv`, its health worsens (`ok -> warn -> error/critical`),
    its overloaded via count increases, or its `peak_temp_c` grows by more than
    `temp_regression_tol_c`; or when return-path crossings or impedance violations
    increase. Parse warnings are reported as a summary metric only (informational).
    """
    b_name, b_rails = _normalize_scan(before_scan)
    a_name, a_rails = _normalize_scan(after_scan)
    before_board = before_board_name or b_name
    after_board = after_board_name or a_name

    drop_tol = max(0.0, float(drop_regression_tol_mv))
    temp_tol = max(0.0, float(temp_regression_tol_c))

    regression_reasons: list[str] = []
    highlights: list[str] = []
    rail_diffs: list[RailDiffEntry] = []
    tau_pairs: list[tuple[float, float]] = []
    # A regressed rail may still carry partial improvements (e.g. drop down, temp up).
    partial_rail_improvement = False

    matched_nets = sorted(set(b_rails) & set(a_rails))
    added_nets = sorted(set(a_rails) - set(b_rails))
    removed_nets = sorted(set(b_rails) - set(a_rails))

    for net in matched_nets:
        entry, worse, better = _compare_rail(
            b_rails[net], a_rails[net], drop_tol=drop_tol, temp_tol=temp_tol
        )
        rail_diffs.append(entry)
        if worse:
            regression_reasons.append(f"{net}: " + "; ".join(worse))
        if better and not worse:
            highlights.append(f"{net}: " + "; ".join(better))
        elif better:
            partial_rail_improvement = True
        if entry.before_drop_mv is not None and entry.after_drop_mv is not None:
            tau_pairs.append((entry.before_drop_mv, entry.after_drop_mv))

    for net in added_nets:
        rail_diffs.append(_one_sided_entry(a_rails[net], status="added"))
    for net in removed_nets:
        rail_diffs.append(_one_sided_entry(b_rails[net], status="removed"))

    board_regression = False
    board_improvement = False
    for label, before_v, after_v in (
        ("return-path crossings", before_return_crossings, after_return_crossings),
        ("impedance violations", before_impedance_violations, after_impedance_violations),
    ):
        if before_v is None or after_v is None:
            continue
        if int(after_v) > int(before_v):
            board_regression = True
            regression_reasons.append(f"{label} increased {int(before_v)} -> {int(after_v)}")
        elif int(after_v) < int(before_v):
            board_improvement = True
            highlights.append(f"{label} reduced {int(before_v)} -> {int(after_v)}")

    summary_deltas: list[MetricDelta] = [
        _metric(
            "worst_max_drop_mv",
            _max_or_none([r.max_drop_mv for r in b_rails.values()]),
            _max_or_none([r.max_drop_mv for r in a_rails.values()]),
            unit="mV",
            tol=drop_tol,
            decimals=PREC_MV,
        ),
        _metric(
            "worst_peak_temp_c",
            _max_or_none([r.peak_temp_c for r in b_rails.values()]),
            _max_or_none([r.peak_temp_c for r in a_rails.values()]),
            unit="C",
            tol=temp_tol,
            decimals=PREC_TEMP_C,
        ),
        _metric(
            "total_overloaded_vias",
            _sum_or_none([r.overloaded_vias for r in b_rails.values()]),
            _sum_or_none([r.overloaded_vias for r in a_rails.values()]),
            unit="count",
        ),
        _metric(
            "error_rails",
            _count_health(b_rails, 2),
            _count_health(a_rails, 2),
            unit="count",
        ),
        _metric(
            "warn_rails",
            _count_health(b_rails, 1),
            _count_health(a_rails, 1),
            unit="count",
        ),
        _metric(
            "return_path_crossings",
            before_return_crossings,
            after_return_crossings,
            unit="count",
        ),
        _metric(
            "impedance_violations",
            before_impedance_violations,
            after_impedance_violations,
            unit="count",
        ),
        _metric(
            "parse_warnings",
            before_parse_warnings,
            after_parse_warnings,
            unit="count",
        ),
    ]

    from eprjphys.solvers.board_studies import METRIC_UNITS

    for key, unit in METRIC_UNITS.items():
        if key not in before_scan and key not in after_scan:
            continue
        entry = _metric(
            key,
            before_scan.get(key),
            after_scan.get(key),
            unit=unit,
            decimals=4,
            higher_better=key.startswith("min_"),
        )
        summary_deltas.append(entry)
        if entry.status == "regressed":
            board_regression = True
            regression_reasons.append(f"{key} {entry.before} -> {entry.after}")
        elif entry.status == "improved":
            board_improvement = True
            highlights.append(f"{key} {entry.before} -> {entry.after}")

    improved_rails = sum(1 for r in rail_diffs if r.status == "improved")
    regressed_rails = sum(1 for r in rail_diffs if r.status == "regressed")
    unchanged_rails = sum(1 for r in rail_diffs if r.status == "unchanged")

    regressed = regressed_rails > 0 or board_regression
    any_improvement = improved_rails > 0 or board_improvement or partial_rail_improvement
    if regressed and any_improvement:
        verdict = "mixed_regression"
    elif regressed:
        verdict = "regressed"
    elif any_improvement:
        verdict = "improved"
    else:
        verdict = "unchanged"

    rail_diffs.sort(key=_rail_sort_key)

    return BoardDiffReport(
        before_board=before_board,
        after_board=after_board,
        verdict=verdict,
        regressed=regressed,
        regression_reasons=regression_reasons,
        improvement_highlights=highlights,
        rail_diffs=rail_diffs,
        summary_deltas=summary_deltas,
        matched_rails=len(matched_nets),
        added_rails=len(added_nets),
        removed_rails=len(removed_nets),
        improved_rails=improved_rails,
        regressed_rails=regressed_rails,
        unchanged_rails=unchanged_rails,
        kendall_tau=_kendall_tau(tau_pairs),
    )


# ---------------------------------------------------------------------------
# Markdown rendering
# ---------------------------------------------------------------------------
def _md_escape(text: str) -> str:
    return str(text).replace("\\", "\\\\").replace("|", "\\|").replace("\n", " ")


def _fmt_num(val: float | int | None, decimals: int) -> str:
    if val is None:
        return "-"
    if isinstance(val, int) and not isinstance(val, bool):
        return str(val)
    return f"{float(val):.{decimals}f}"


def _fmt_delta(val: float | int | None, decimals: int) -> str:
    if val is None:
        return "-"
    if isinstance(val, int) and not isinstance(val, bool):
        return f"{val:+d}"
    return _fmt_signed(float(val), decimals)


def _metric_decimals(m: MetricDelta) -> int:
    if m.unit == "mV":
        return PREC_MV
    if m.unit == "C":
        return PREC_TEMP_C
    if not m.unit or m.unit == "count":
        return 0
    return 3


def _fmt_transition(before: Any, after: Any) -> str:
    if before is None and after is None:
        return "-"
    b = "-" if before is None else str(before)
    a = "-" if after is None else str(after)
    return b if b == a else f"{b} → {a}"


def render_board_diff_markdown(diff: BoardDiffReport, *, max_rows: int = 20) -> str:
    """Render a GitHub-Flavored Markdown CI/PR summary for a `BoardDiffReport`."""
    before = _md_escape(diff.before_board or "before")
    after = _md_escape(diff.after_board or "after")
    lines: list[str] = [
        f"## Board Revision Diff: `{before}` → `{after}`",
        "",
        f"**Verdict: {_VERDICT_LABEL.get(diff.verdict, diff.verdict.upper())}**"
        + (" — CI gate: FAIL" if diff.regressed else " — CI gate: PASS"),
        "",
        "| Matched | Added | Removed | Improved | Regressed | Unchanged | Kendall τ (drop rank) |",
        "|---:|---:|---:|---:|---:|---:|---:|",
        (
            f"| {diff.matched_rails} | {diff.added_rails} | {diff.removed_rails} "
            f"| {diff.improved_rails} | {diff.regressed_rails} | {diff.unchanged_rails} "
            f"| {_fmt_num(diff.kendall_tau, 4)} |"
        ),
        "",
        "### Summary Metrics",
        "",
        "| Metric | Before | After | Δ | Δ% | Status |",
        "|---|---:|---:|---:|---:|---|",
    ]
    for m in diff.summary_deltas:
        dec = _metric_decimals(m)
        unit = f" ({m.unit})" if m.unit and m.unit != "count" else ""
        pct = "-" if m.pct_change is None else f"{m.pct_change:+.{_PREC_PCT_DISPLAY}f}%"
        lines.append(
            f"| {_md_escape(m.name)}{unit} | {_fmt_num(m.before, dec)} | {_fmt_num(m.after, dec)} "
            f"| {_fmt_delta(m.delta, dec)} | {pct} | {m.status} |"
        )

    lines.extend(["", "### Per-Rail Deltas", ""])
    rows, omitted = truncate_top_n(diff.rail_diffs, max_rows, sort_key=_rail_sort_key)
    if rows:
        lines.extend(
            [
                "| Net | Status | Drop before (mV) | Drop after (mV) | ΔDrop (mV) "
                "| Peak T before (C) | Peak T after (C) | ΔT (C) "
                "| Overloaded vias | Health | Note |",
                "|---|---|---:|---:|---:|---:|---:|---:|---|---|---|",
            ]
        )
        for r in rows:
            lines.append(
                f"| `{_md_escape(r.net)}` | {r.status} "
                f"| {_fmt_num(r.before_drop_mv, PREC_MV)} | {_fmt_num(r.after_drop_mv, PREC_MV)} "
                f"| {_fmt_delta(r.delta_drop_mv, PREC_MV)} "
                f"| {_fmt_num(r.before_peak_temp_c, PREC_TEMP_C)} "
                f"| {_fmt_num(r.after_peak_temp_c, PREC_TEMP_C)} "
                f"| {_fmt_delta(r.delta_temp_c, PREC_TEMP_C)} "
                f"| {_fmt_transition(r.before_overloaded_vias, r.after_overloaded_vias)} "
                f"| {_md_escape(_fmt_transition(r.before_health, r.after_health))} "
                f"| {_md_escape(r.note) or '-'} |"
            )
        if omitted > 0:
            lines.extend(["", f"_{omitted} more rail(s) omitted._"])
    else:
        lines.append("_No rails to compare._")

    lines.extend(["", "### Regression Reasons", ""])
    if diff.regression_reasons:
        lines.extend(f"- {_md_escape(reason)}" for reason in diff.regression_reasons)
    else:
        lines.append("- None")

    lines.extend(["", "### Improvement Highlights", ""])
    if diff.improvement_highlights:
        lines.extend(f"- {_md_escape(item)}" for item in diff.improvement_highlights)
    else:
        lines.append("- None")

    from eprjphys.report.provenance_copy import NON_CERTIFICATION_DISCLAIMER_EN

    lines.extend(["", f"> {NON_CERTIFICATION_DISCLAIMER_EN}"])

    rendered = "\n".join(lines) + "\n"
    return maybe_weave_text_watermark(rendered, surface="cli", build_stamp=__version__)
