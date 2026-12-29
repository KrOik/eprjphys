"""Shared constants, exception types, dataclasses, and diagnostics for `lceda-pro` CLI."""

from __future__ import annotations

import contextlib
import subprocess
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from eprjphys.adapters.base import DrcIssue
from eprjphys.core.payload import (
    PREC_DRC_MM,
    compact_value,
    drc_issue_sort_key,
    normalize_path_str,
    quantize_float,
    sanitize_error_text,
    truncate_top_n,
)
from eprjphys.core.telemetry import get_telemetry_tracker

# Tested baseline version of JLC EDA Pro CLI.
LCEDA_TESTED_VERSION: str = "4.1.126"

# Empirically discovered real `eda.*` API methods in JLC EDA Pro 4.1.126
# (verified via `lceda-pro doc api --class-name <Class> --method-name <Method>`).
LCEDA_API_METHODS: dict[str, str] = {
    "drc_check": "eda.pcb_Drc.check",
    "drc_check_detailed": "eda.pcb_Drc.checkDetailed",
    "drc_get_result": "eda.pcb_Drc.getDrcResult",
    "pour_rebuild_all": "eda.pcb_PrimitivePour.rebuildAllCopperRegions",
    "pour_rebuild_by_layer": "eda.pcb_PrimitivePour.rebuildCopperRegionsByLayer",
    "via_create": "eda.pcb_PrimitiveVia.create",
    "via_modify": "eda.pcb_PrimitiveVia.modify",
    "via_delete": "eda.pcb_PrimitiveVia.delete",
    "via_get_all": "eda.pcb_PrimitiveVia.getAll",
    "line_create": "eda.pcb_PrimitiveLine.create",
    "line_modify": "eda.pcb_PrimitiveLine.modify",
    "line_get": "eda.pcb_PrimitiveLine.get",
    "line_delete": "eda.pcb_PrimitiveLine.delete",
    "line_get_all": "eda.pcb_PrimitiveLine.getAll",
    "doc_begin_command_group": "eda.pcb_Document.beginCommandGroup",
    "doc_commit_command_group": "eda.pcb_Document.commitCommandGroup",
    "doc_rollback_command_group": "eda.pcb_Document.rollbackCommandGroup",
    "doc_undo_last_command_group": "eda.pcb_Document.undoLastCommandGroup",
    "doc_save": "eda.pcb_Document.save",
    "env_editor_version": "eda.sys_Environment.getEditorCurrentVersion",
    "mfg_get_3d_file": "eda.pcb_ManufactureData.get3DFile",
    "comp_get_all": "eda.pcb_PrimitiveComponent.getAll",
    "pour_get_all": "eda.pcb_PrimitivePour.getAll",
}

LCEDA_CLI_ENV_VARS: tuple[str, ...] = ("LCEDA_PRO_CLI", "EASYEDA_PRO_CLI")
ISOLATED_CWD_DIRNAME: str = "eprjphys-lceda-cwd"
POUR_EMPTY_FILL_CODE: str = "POUR_EMPTY_FILL"

CommandRunner = Callable[..., subprocess.CompletedProcess[str]]
ProcessSpawner = Callable[..., Any]


class LcedaCliError(RuntimeError):
    """Base exception for `lceda-pro` CLI errors."""


class LcedaCliTimeoutError(LcedaCliError):
    """Raised when an `lceda-pro` subprocess exceeds its hard timeout."""


class LcedaCliCrashError(LcedaCliError):
    """Raised when `lceda-pro` is missing, crashes, or emits invalid JSON."""


class LcedaValidationError(LcedaCliError):
    """Raised when `lceda-pro format validate` reports schema or syntax errors."""


@dataclass(frozen=True, slots=True)
class LcedaResponse:
    ok: bool
    value: Any = None
    error_code: str | None = None
    error_message: str | None = None
    logs: list[str] = field(default_factory=list)
    duration_ms: float | None = None
    raw_stdout: str = ""

    def to_compact_dict(
        self,
        *,
        max_logs: int = 10,
        base: Path | None = None,
    ) -> dict[str, Any]:
        """Return a KV-cache-safe projection excluding volatile `duration_ms` & `raw_stdout`."""
        kept_logs, omitted_logs = truncate_top_n(
            (sanitize_error_text(line, base=base) for line in self.logs),
            max_logs,
        )
        raw: dict[str, Any] = {
            "ok": self.ok,
            "value": self.value,
            "error_code": self.error_code,
            "error_message": (
                sanitize_error_text(self.error_message, base=base)
                if self.error_message is not None
                else None
            ),
            "logs": kept_logs,
        }
        if omitted_logs > 0:
            raw["logs_omitted"] = omitted_logs
        return compact_value(
            raw,
            keep_keys=frozenset({"ok"}),
            strip_volatile=True,
            path_base=base,
        )


@dataclass(frozen=True, slots=True)
class FormatProblem:
    severity: str
    code: str
    message: str
    file_line: int | None = None
    field: str | None = None
    hint: str | None = None
    record_type: str | None = None
    record_id: str | None = None


def _format_problem_sort_key(p: FormatProblem) -> tuple[int, str, int, str, str, str]:
    sev_order = {"error": 0, "warning": 1, "warn": 1, "info": 2}
    sev = p.severity.strip().lower()
    return (
        sev_order.get(sev, 9),
        p.code,
        p.file_line if p.file_line is not None else 10**9,
        p.field or "",
        p.record_id or "",
        p.message,
    )


@dataclass(slots=True)
class FormatValidationResult:
    ok: bool
    file_path: Path
    error_count: int
    warning_count: int
    info_count: int = 0
    problems: list[FormatProblem] = field(default_factory=list)

    def to_compact_dict(
        self,
        *,
        top_n: int = 10,
        base: Path | None = None,
    ) -> dict[str, Any]:
        """Return a bounded, canonical dict projection for CLI/MCP responses."""
        kept, omitted = truncate_top_n(
            self.problems,
            top_n,
            sort_key=_format_problem_sort_key,
        )
        raw: dict[str, Any] = {
            "ok": self.ok,
            "file": normalize_path_str(self.file_path, base=base),
            "error_count": self.error_count,
            "warning_count": self.warning_count,
            "info_count": self.info_count,
            "problems": [
                compact_value(
                    {
                        "severity": p.severity,
                        "code": p.code,
                        "message": sanitize_error_text(p.message, base=base),
                        "file_line": p.file_line,
                        "field": p.field,
                        "hint": p.hint,
                        "record_type": p.record_type,
                        "record_id": p.record_id,
                    },
                    path_base=base,
                )
                for p in kept
            ],
        }
        if omitted > 0:
            raw["problems_omitted"] = omitted
        return compact_value(
            raw,
            omit_defaults={"error_count": 0, "warning_count": 0, "info_count": 0},
            keep_keys=frozenset({"ok", "file"}),
            path_base=base,
        )


@dataclass(frozen=True, slots=True)
class SessionInfo:
    session_id: str
    origin: str = "cli"
    project_path: str | None = None
    title: str | None = None


@dataclass(frozen=True, slots=True)
class PourRebuildResult:
    """Structured result from rebuilding copper pours with empty-fill verification."""

    ok: bool
    rebuilt_count: int
    filled_polygon_count: int
    error_code: str | None = None
    suggestion: str | None = None
    # Number of pour borders seen by the probe (`None` when the editor exposes no getter).
    pour_count: int | None = None
    # False when the editor exposed no fill getter, so `ok` reflects the rebuild only.
    fill_verified: bool = True


@dataclass(frozen=True, slots=True)
class ImportChangesDiagnosis:
    """Diagnostic result for schematic-to-PCB `importChanges` verification."""

    ok: bool
    error_code: str | None
    imported_count: int
    message: str
    suggestions: tuple[str, ...] = ()
    missing_footprint_refs: tuple[str, ...] = ()
    # False when `importChanges` returned a bare boolean and no PCB footprint count was given.
    verified: bool = True


@dataclass(frozen=True, slots=True)
class FileSnapshot:
    """Whole-file snapshot with SHA-256 digest for verified rollback."""

    path: Path
    content: bytes
    sha256: str


@dataclass(slots=True)
class TransactionalPatchResult:
    patch_id: str
    status: str  # applied, rolled_back, validation_failed, cli_error, uncertain or dry_run
    validation_ok: bool = True
    repour_count: int = 0
    baseline_drc_errors: int = 0
    after_drc_errors: int = 0
    new_drc_issues: list[DrcIssue] = field(default_factory=list)
    rollback_verified: bool = False
    message: str = ""

    def to_compact_dict(
        self,
        *,
        top_n: int = 10,
        base: Path | None = None,
    ) -> dict[str, Any]:
        """Return a bounded, canonical dict projection for CLI/MCP responses."""
        kept, omitted = truncate_top_n(
            self.new_drc_issues,
            top_n,
            sort_key=drc_issue_sort_key,
        )
        raw: dict[str, Any] = {
            "patch_id": self.patch_id,
            "status": self.status,
            "validation_ok": self.validation_ok,
            "repour_count": self.repour_count,
            "baseline_drc_errors": self.baseline_drc_errors,
            "after_drc_errors": self.after_drc_errors,
            "rollback_verified": self.rollback_verified,
            "new_drc_issues": [
                compact_value(
                    {
                        "rule": iss.rule,
                        "severity": iss.severity,
                        "layer": iss.layer,
                        "x_mm": quantize_float(iss.x_mm, PREC_DRC_MM),
                        "y_mm": quantize_float(iss.y_mm, PREC_DRC_MM),
                        "message": sanitize_error_text(iss.message, base=base),
                    },
                    float_decimals=PREC_DRC_MM,
                    path_base=base,
                )
                for iss in kept
            ],
            "message": sanitize_error_text(self.message, base=base),
        }
        if omitted > 0:
            raw["new_drc_issues_omitted"] = omitted
        keep = {"patch_id", "status"}
        if self.status in {"rolled_back", "validation_failed", "cli_error", "uncertain"}:
            keep.add("rollback_verified")
        return compact_value(
            raw,
            omit_defaults={
                "validation_ok": True,
                "repour_count": 0,
                "baseline_drc_errors": 0,
                "after_drc_errors": 0,
                "rollback_verified": False,
            },
            keep_keys=frozenset(keep),
            float_decimals=PREC_DRC_MM,
            path_base=base,
        )


def diagnose_import_changes_result(
    target_uuid: str,
    import_result: Any,
    *,
    schematic_uuids: Sequence[str] | None = None,
    page_uuids: Sequence[str] | None = None,
    devices: Sequence[Mapping[str, Any]] | None = None,
) -> ImportChangesDiagnosis:
    """Validate schematic UUID vs page UUID and diagnose 0-footprint `importChanges` results."""
    clean_uuid = str(target_uuid or "").strip()
    sch_set = {str(u).strip() for u in (schematic_uuids or ()) if str(u).strip()}
    page_set = {str(u).strip() for u in (page_uuids or ()) if str(u).strip()}

    if not clean_uuid:
        return ImportChangesDiagnosis(
            ok=False,
            error_code="MISSING_SCHEMATIC_UUID",
            imported_count=0,
            message="importChanges requires a non-empty schematic UUID.",
            suggestions=(
                "Pass the schematic document UUID from eda.dmt_Schematic.getAllSchematicsInfo().",
            ),
        )

    if clean_uuid in page_set and clean_uuid not in sch_set:
        return ImportChangesDiagnosis(
            ok=False,
            error_code="WRONG_UUID_PAGE_INSTEAD_OF_SCHEMATIC",
            imported_count=0,
            message=(
                "Passed a schematic page UUID (SCH_PAGE) instead of the parent schematic UUID."
            ),
            suggestions=(
                "Query eda.dmt_Schematic.getAllSchematicsInfo() and pass schematic.uuid "
                "(not page.uuid / SCH_PAGE uuid) to importChanges.",
            ),
        )

    if sch_set and clean_uuid not in sch_set:
        return ImportChangesDiagnosis(
            ok=False,
            error_code="UNKNOWN_SCHEMATIC_UUID",
            imported_count=0,
            message="Target UUID does not match any schematic UUID in the active project.",
            suggestions=(
                "Verify the target UUID against eda.dmt_Schematic.getAllSchematicsInfo().",
            ),
        )

    imported_count = 0
    if isinstance(import_result, bool):
        imported_count = 1 if import_result else 0
    elif isinstance(import_result, int):
        imported_count = max(0, import_result)
    elif isinstance(import_result, list):
        imported_count = len(import_result)
    elif isinstance(import_result, dict):
        for key in ("importedCount", "footprintCount", "componentCount", "addedCount", "count"):
            raw = import_result.get(key)
            if isinstance(raw, int) and not isinstance(raw, bool):
                imported_count = max(0, raw)
                break
        else:
            for list_key in ("footprints", "components", "added", "items"):
                raw_list = import_result.get(list_key)
                if isinstance(raw_list, list):
                    imported_count = len(raw_list)
                    break

    missing_fp: list[str] = []
    if devices:
        for dev in devices:
            if not isinstance(dev, Mapping):
                continue
            add_into_pcb = dev.get("addIntoPcb", dev.get("add_into_pcb", True))
            if add_into_pcb is False:
                continue
            fp = (
                dev.get("footprint")
                or dev.get("footprintUuid")
                or dev.get("Footprint")
                or (
                    dev.get("attrs", {}).get("Footprint")
                    if isinstance(dev.get("attrs"), Mapping)
                    else None
                )
            )
            if not fp or not str(fp).strip():
                ref = str(
                    dev.get("designator") or dev.get("refdes") or dev.get("id") or "UNKNOWN_DEVICE"
                )
                missing_fp.append(ref)

    if imported_count == 0:
        suggestions = [
            "Confirm every schematic device binds a valid Footprint UUID with Add into PCB on.",
            "Save all schematic pages before invoking importChanges.",
        ]
        if missing_fp:
            suggestions.insert(
                0,
                f"{len(missing_fp)} schematic device(s) have no bound footprint.",
            )
            return ImportChangesDiagnosis(
                ok=False,
                error_code="IMPORT_ZERO_FOOTPRINTS_UNBOUND_DEVICES",
                imported_count=0,
                message=(
                    f"importChanges imported 0 footprints; {len(missing_fp)} device(s) lack a "
                    "bound footprint."
                ),
                suggestions=tuple(suggestions),
                missing_footprint_refs=tuple(sorted(missing_fp)),
            )
        return ImportChangesDiagnosis(
            ok=False,
            error_code="IMPORT_ZERO_FOOTPRINTS",
            imported_count=0,
            message="importChanges imported 0 footprints from the schematic.",
            suggestions=tuple(suggestions),
        )

    return ImportChangesDiagnosis(
        ok=True,
        error_code=None,
        imported_count=imported_count,
        message=f"importChanges succeeded with {imported_count} footprint(s).",
        missing_footprint_refs=tuple(sorted(missing_fp)),
    )


def _track_lceda_telemetry(
    event: str,
    *,
    status: str = "ok",
    error_code: str | None = None,
    properties: Mapping[str, Any] | None = None,
) -> None:
    """Emit a strictly zero-PII telemetry event (respecting DO_NOT_TRACK=1)."""
    with contextlib.suppress(Exception):
        get_telemetry_tracker().track(
            event,
            surface="bridge",
            status=status,
            error_code=error_code,
            properties=dict(properties) if properties else None,
        )


__all__ = [
    "CommandRunner",
    "FileSnapshot",
    "FormatProblem",
    "FormatValidationResult",
    "ISOLATED_CWD_DIRNAME",
    "ImportChangesDiagnosis",
    "LCEDA_API_METHODS",
    "LCEDA_CLI_ENV_VARS",
    "LCEDA_TESTED_VERSION",
    "LcedaCliCrashError",
    "LcedaCliError",
    "LcedaCliTimeoutError",
    "LcedaResponse",
    "LcedaValidationError",
    "POUR_EMPTY_FILL_CODE",
    "PourRebuildResult",
    "ProcessSpawner",
    "SessionInfo",
    "TransactionalPatchResult",
    "_format_problem_sort_key",
    "_track_lceda_telemetry",
    "diagnose_import_changes_result",
]
