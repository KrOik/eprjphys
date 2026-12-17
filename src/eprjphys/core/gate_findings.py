"""Shared finding/report contract for the local structural gates.

Every ``eprjphys gate <padcheck|dfm|collision|assertions|electrical>`` solver
returns the dict produced by :meth:`GateReport.build`::

    {
      "schema": "eprjphys-gate-<name>/1",
      "gate": "<name>",
      "ok": bool,                     # runnable and no blocking error
      "runnable": bool,               # False -> inputs/export unusable (exit 2)
      "verdict": "pass" | "conditional" | "fail",
      "strict": bool,
      "findings": [GateFinding.to_dict(), ...],
      "skipped": [{"item": str, "reason": str}, ...],
      "summary": {"errors": int, "warnings": int, "infos": int, "skipped": int, ...extra},
      "scope": str,
    }

Verdict: any error -> ``fail``; otherwise any warning or skipped item ->
``conditional``; otherwise ``pass``. A not-runnable report is ``fail`` with
``runnable: False``. :func:`exit_code` maps a report onto the CLI contract
(0 pass/conditional, 1 blocking errors or score below ``min_score``, 2 not
runnable).
"""

from __future__ import annotations

from collections.abc import Collection, Iterable, Mapping
from dataclasses import dataclass, field, replace
from typing import Any, Literal

from eprjphys.core.payload import quantize_float

Severity = Literal["error", "warning", "info"]
Verdict = Literal["pass", "conditional", "fail"]

SEVERITIES: tuple[str, ...] = ("error", "warning", "info")
_SEVERITY_RANK: dict[str, int] = {"error": 0, "warning": 1, "info": 2}
_SEVERITY_ALIASES: dict[str, str] = {"warn": "warning", "err": "error", "note": "info"}

EXIT_OK = 0
EXIT_BLOCKING = 1
EXIT_NOT_RUNNABLE = 2


def normalize_severity(value: str) -> str:
    sev = _SEVERITY_ALIASES.get(str(value).strip().lower(), str(value).strip().lower())
    if sev not in _SEVERITY_RANK:
        raise ValueError(f"Unknown gate finding severity: {value!r}")
    return sev


def gate_schema(name: str) -> str:
    return f"eprjphys-gate-{name}/1"


def _clean(value: Any) -> Any:
    if isinstance(value, bool) or value is None or isinstance(value, str):
        return value
    if isinstance(value, float):
        return quantize_float(value, 4)
    if isinstance(value, int):
        return value
    if isinstance(value, Mapping):
        return {str(k): _clean(v) for k, v in sorted(value.items(), key=lambda kv: str(kv[0]))}
    if isinstance(value, (list, tuple)):
        return [_clean(v) for v in value]
    try:
        return quantize_float(float(value), 4)
    except (TypeError, ValueError):
        return str(value)


@dataclass(frozen=True, slots=True)
class GateFinding:
    """One gate finding. ``at_mm`` is board Y-up mm; ``layer`` the IR layer name."""

    code: str
    severity: str
    message: str
    fix: str = ""
    refdes: tuple[str, ...] = ()
    nets: tuple[str, ...] = ()
    layer: str | None = None
    at_mm: tuple[float, float] | None = None
    metrics: dict[str, Any] = field(default_factory=dict, hash=False, compare=False)
    strict_promoted: bool = False

    def __post_init__(self) -> None:
        object.__setattr__(self, "severity", normalize_severity(self.severity))
        object.__setattr__(self, "refdes", tuple(str(r) for r in self.refdes))
        object.__setattr__(self, "nets", tuple(str(n) for n in self.nets))
        if self.at_mm is not None:
            object.__setattr__(self, "at_mm", (float(self.at_mm[0]), float(self.at_mm[1])))

    def sort_key(self) -> tuple[Any, ...]:
        at = self.at_mm or (0.0, 0.0)
        return (
            _SEVERITY_RANK[self.severity],
            self.code,
            self.refdes,
            self.nets,
            self.layer or "",
            round(at[0], 4),
            round(at[1], 4),
            self.message,
        )

    def to_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "code": self.code,
            "severity": self.severity,
            "message": self.message,
        }
        if self.fix:
            out["fix"] = self.fix
        if self.refdes:
            out["refdes"] = list(self.refdes)
        if self.nets:
            out["nets"] = list(self.nets)
        if self.layer is not None:
            out["layer"] = self.layer
        if self.at_mm is not None:
            out["at_mm"] = [quantize_float(self.at_mm[0], 4), quantize_float(self.at_mm[1], 4)]
        if self.metrics:
            out["metrics"] = _clean(self.metrics)
        if self.strict_promoted:
            out["strict_promoted"] = True
        return out


def promote_strict(
    findings: Iterable[GateFinding],
    *,
    strict: bool,
    codes: Collection[str] | None = None,
) -> list[GateFinding]:
    """Promote warnings to errors when ``strict``; ``codes=None`` promotes every warning."""
    out: list[GateFinding] = []
    for finding in findings:
        if (
            strict
            and finding.severity == "warning"
            and (codes is None or finding.code in codes)
        ):
            finding = replace(finding, severity="error", strict_promoted=True)
        out.append(finding)
    return out


class GateReport:
    """Mutable builder for the gate report dict (see module docstring)."""

    def __init__(
        self,
        gate: str,
        *,
        scope: str = "",
        strict: bool = False,
        strict_codes: Collection[str] | None = None,
    ) -> None:
        self.gate = gate
        self.scope = scope
        self.strict = strict
        self.strict_codes = None if strict_codes is None else frozenset(strict_codes)
        self.findings: list[GateFinding] = []
        self.skipped: list[dict[str, str]] = []
        self.extra_summary: dict[str, Any] = {}
        self.extra: dict[str, Any] = {}
        self.not_runnable_reason: str | None = None

    def add(self, finding: GateFinding) -> GateFinding:
        self.findings.append(finding)
        return finding

    def extend(self, findings: Iterable[GateFinding]) -> None:
        self.findings.extend(findings)

    def finding(self, code: str, severity: str, message: str, **kwargs: Any) -> GateFinding:
        return self.add(GateFinding(code, severity, message, **kwargs))

    def error(self, code: str, message: str, **kwargs: Any) -> GateFinding:
        return self.finding(code, "error", message, **kwargs)

    def warning(self, code: str, message: str, **kwargs: Any) -> GateFinding:
        return self.finding(code, "warning", message, **kwargs)

    def info(self, code: str, message: str, **kwargs: Any) -> GateFinding:
        return self.finding(code, "info", message, **kwargs)

    def skip(self, item: str, reason: str) -> None:
        self.skipped.append({"item": str(item), "reason": str(reason)})

    def summary(self, **extra: Any) -> None:
        """Merge extra summary keys (e.g. ``score``, ``coverage_ratio``)."""
        self.extra_summary.update(extra)

    def set_extra(self, **extra: Any) -> None:
        """Attach extra top-level keys (e.g. ``bundle``); core keys cannot be overridden."""
        self.extra.update(extra)

    def not_runnable(self, reason: str) -> None:
        self.not_runnable_reason = reason

    def final_findings(self) -> list[GateFinding]:
        promoted = promote_strict(self.findings, strict=self.strict, codes=self.strict_codes)
        return sorted(promoted, key=GateFinding.sort_key)

    def build(self) -> dict[str, Any]:
        findings = self.final_findings()
        counts = {sev: sum(1 for f in findings if f.severity == sev) for sev in SEVERITIES}
        runnable = self.not_runnable_reason is None
        if not runnable or counts["error"]:
            verdict: Verdict = "fail"
        elif counts["warning"] or self.skipped:
            verdict = "conditional"
        else:
            verdict = "pass"
        summary: dict[str, Any] = {
            "errors": counts["error"],
            "warnings": counts["warning"],
            "infos": counts["info"],
            "skipped": len(self.skipped),
        }
        summary.update(_clean(self.extra_summary))
        skipped = sorted(self.skipped, key=lambda s: (s["item"], s["reason"]))
        report: dict[str, Any] = dict(self.extra)
        report.update(
            {
                "schema": gate_schema(self.gate),
                "gate": self.gate,
                "ok": runnable and counts["error"] == 0,
                "runnable": runnable,
                "verdict": verdict,
                "strict": self.strict,
                "findings": [f.to_dict() for f in findings],
                "skipped": skipped,
                "summary": summary,
                "scope": self.scope,
            }
        )
        if not runnable:
            report["error"] = self.not_runnable_reason
        return report


def not_runnable_report(gate: str, reason: str, *, scope: str = "") -> dict[str, Any]:
    report = GateReport(gate, scope=scope)
    report.not_runnable(reason)
    return report.build()


def exit_code(report: Mapping[str, Any], *, min_score: float | None = None) -> int:
    """CLI exit code: 0 pass/conditional, 1 blocking errors or low score, 2 not runnable."""
    if not report.get("runnable", True):
        return EXIT_NOT_RUNNABLE
    summary = report.get("summary") or {}
    if int(summary.get("errors", 0) or 0) > 0:
        return EXIT_BLOCKING
    if min_score is not None:
        score = summary.get("score")
        if score is None or float(score) < float(min_score):
            return EXIT_BLOCKING
    return EXIT_OK


__all__ = [
    "EXIT_BLOCKING",
    "EXIT_NOT_RUNNABLE",
    "EXIT_OK",
    "SEVERITIES",
    "GateFinding",
    "GateReport",
    "exit_code",
    "gate_schema",
    "normalize_severity",
    "not_runnable_report",
    "promote_strict",
]
