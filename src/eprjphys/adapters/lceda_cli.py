"""Real JLC EDA Pro (lceda-pro 4.1.126+) CLI client and transactional DRC-gated adapter.

Empirically verified against JLCEDA Pro 4.1.126 (`lceda-pro.exe`).
All CLI calls use `subprocess.run(..., capture_output=True, text=True)` directly
so Windows PowerShell stdout-redirection quirks never drop JSON responses.
"""

from __future__ import annotations

import base64
import contextlib
import hashlib
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from eprjphys.adapters.base import DrcIssue, DrcReport
from eprjphys.adapters.native_lines import (
    LINE_SCRIPT,
    native_args,
    require_inverse,
    require_lines,
    undo_args,
)
from eprjphys.core.ir import BoardGeometry
from eprjphys.core.payload import (
    PREC_DRC_MM,
    compact_value,
    drc_issue_sort_key,
    dumps_canonical,
    normalize_path_str,
    quantize_float,
    sanitize_error_text,
    truncate_top_n,
)
from eprjphys.core.telemetry import get_telemetry_tracker, sanitize_host_eda_version
from eprjphys.core.units import MIL_TO_MM
from eprjphys.patching.drc import complete_drc, diff_drc_reports, same_drc
from eprjphys.patching.drc import drc_issue_identity as drc_issue_identity
from eprjphys.patching.line_edits import is_line_plan
from eprjphys.patching.models import AdditivePatch, PatchKind, widening_disabled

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
_COLD_BRIDGE_ERROR_TOKENS: tuple[str, ...] = (
    "ECONNREFUSED",
    "BRIDGE_NOT_READY",
    "NOT_CONNECTED",
    "IPC_DISCONNECTED",
    "DAEMON_NOT_RUNNING",
    "CONNECT",
    "STARTING",
    "TIMEOUT",
)

_HELP_VERSION_RE = re.compile(
    r"(?:JLCEDA|EasyEDA)\s+Pro\s+([0-9]+\.[0-9]+\.[0-9]+(?:\.[0-9a-zA-Z]+)?)", re.I
)
_INLINE_CODE_MAX_CHARS = 8000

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


def get_isolated_lceda_cwd() -> Path:
    """Return (and ensure) the isolated temp working directory for `lceda-pro`."""
    work_dir = Path(tempfile.gettempdir()) / ISOLATED_CWD_DIRNAME
    work_dir.mkdir(parents=True, exist_ok=True)
    return work_dir


def _standard_lceda_install_candidates(env: Mapping[str, str]) -> list[Path]:
    """Return standard platform install paths for JLCEDA Pro / EasyEDA Pro CLI."""
    candidates: list[Path] = []
    if sys.platform.startswith("win"):
        roots: list[Path] = []
        for var in ("LOCALAPPDATA", "ProgramFiles", "ProgramFiles(x86)"):
            raw = (env.get(var) or "").strip()
            if raw:
                roots.append(Path(raw))
        # Fall back to canonical Windows directories even when env vars are stripped.
        for fallback in (Path("C:/Program Files"), Path("C:/Program Files (x86)")):
            if fallback not in roots:
                roots.append(fallback)
        rel_paths = (
            Path("Programs/JLCEDA-Pro/lceda-pro.exe"),
            Path("Programs/JLCEDA-Pro/easyeda-pro.exe"),
            Path("Programs/EasyEDA-Pro/easyeda-pro.exe"),
            Path("Programs/EasyEDA-Pro/lceda-pro.exe"),
            Path("JLCEDA-Pro/lceda-pro.exe"),
            Path("JLCEDA-Pro/easyeda-pro.exe"),
            Path("EasyEDA-Pro/easyeda-pro.exe"),
            Path("EasyEDA-Pro/lceda-pro.exe"),
        )
        for root in roots:
            for rel in rel_paths:
                candidates.append(root / rel)
    elif sys.platform == "darwin":
        candidates.extend(
            [
                Path("/Applications/JLCEDA-Pro.app/Contents/MacOS/lceda-pro"),
                Path("/Applications/EasyEDA-Pro.app/Contents/MacOS/easyeda-pro"),
            ]
        )
    else:
        candidates.extend(
            [
                Path("/opt/lceda-pro/lceda-pro"),
                Path("/opt/easyeda-pro/easyeda-pro"),
                Path("/usr/local/bin/lceda-pro"),
                Path("/usr/local/bin/easyeda-pro"),
            ]
        )
    return candidates


def resolve_lceda_cli_executable(
    executable: str = "lceda-pro",
    *,
    env: Mapping[str, str] | None = None,
) -> str | None:
    """Resolve JLCEDA Pro / EasyEDA Pro CLI binary from env vars, PATH, or install dirs."""
    environ = os.environ if env is None else env
    default_names = {"", "lceda-pro", "lceda-pro.exe", "easyeda-pro", "easyeda-pro.exe"}
    if executable not in default_names:
        cand = Path(executable)
        if cand.is_file():
            return str(cand)
        return shutil.which(executable)

    for env_key in LCEDA_CLI_ENV_VARS:
        raw = (environ.get(env_key) or "").strip()
        if not raw:
            continue
        cand = Path(raw)
        if cand.is_file():
            return str(cand)
        found = shutil.which(raw)
        if found:
            return found

    for name in (executable, "lceda-pro", "easyeda-pro"):
        if not name:
            continue
        found = shutil.which(name)
        if found:
            return found

    for cand in _standard_lceda_install_candidates(environ):
        if cand.is_file():
            return str(cand)
    return None


def _is_doctor_connected(resp: LcedaResponse) -> bool:
    if not resp.ok:
        return False
    val = resp.value
    if val is True:
        return True
    if isinstance(val, dict):
        if "connected" in val:
            return bool(val.get("connected"))
        if "ready" in val:
            return bool(val.get("ready"))
        if "running" in val:
            return bool(val.get("running"))
    return False


def _is_cold_bridge_error(resp: LcedaResponse) -> bool:
    combined = f"{resp.error_code or ''} {resp.error_message or ''}".upper()
    return any(tok in combined for tok in _COLD_BRIDGE_ERROR_TOKENS)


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
        if self.status in {"rolled_back", "validation_failed", "cli_error"}:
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


def compute_sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def capture_snapshot(file_path: Path) -> FileSnapshot:
    """Capture an in-memory whole-file snapshot and SHA-256 checksum."""
    raw = file_path.read_bytes()
    return FileSnapshot(path=file_path, content=raw, sha256=compute_sha256(raw))


def restore_snapshot(snapshot: FileSnapshot) -> bool:
    """Restore a captured snapshot atomically and verify the on-disk SHA-256 digest."""
    target = snapshot.path
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp_fd, tmp_name = tempfile.mkstemp(
        prefix=f".{target.name}.",
        suffix=".restore.tmp",
        dir=str(target.parent),
    )
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(tmp_fd, "wb") as handle:
            handle.write(snapshot.content)
            handle.flush()
            os.fsync(handle.fileno())
        os.replace(tmp_path, target)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise
    verified_digest = compute_sha256(target.read_bytes())
    return verified_digest == snapshot.sha256


def _mm_to_mil(value_mm: float) -> float:
    return float(value_mm) / MIL_TO_MM


def _parse_json_envelope(stdout: str, stderr: str, returncode: int) -> LcedaResponse:
    """Parse the standard `lceda-pro` JSON envelope from stdout."""
    text = stdout.strip()
    if not text:
        raise LcedaCliCrashError(
            f"lceda-pro returned empty stdout (rc={returncode}): {stderr.strip()}"
        )

    decoder = json.JSONDecoder()
    parsed: Any = None
    # Scan from the last '{' or first '{' in case warnings precede the JSON payload.
    for start_idx in (text.find("{"), text.rfind("\n{")):
        if start_idx < 0:
            continue
        candidate = text[start_idx:].lstrip()
        try:
            obj, _ = decoder.raw_decode(candidate)
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict) and "ok" in obj:
            parsed = obj
            break

    if not isinstance(parsed, dict):
        raise LcedaCliCrashError(
            f"Unable to parse lceda-pro JSON envelope (rc={returncode}): {text[:240]}"
        )

    ok = bool(parsed.get("ok"))
    err = parsed.get("error") if isinstance(parsed.get("error"), dict) else {}
    logs_raw = parsed.get("logs")
    logs = [str(item) for item in logs_raw] if isinstance(logs_raw, list) else []
    duration_raw = parsed.get("durationMs")
    duration_ms = float(duration_raw) if isinstance(duration_raw, (int, float)) else None

    return LcedaResponse(
        ok=ok,
        value=parsed.get("value"),
        error_code=str(err["code"]) if "code" in err else None,
        error_message=str(err["message"]) if "message" in err else None,
        logs=logs,
        duration_ms=duration_ms,
        raw_stdout=stdout,
    )


def _normalize_layer_label(name: str) -> str:
    return re.sub(r"[\s_\-.]+", "", name.strip().lower())


_TOP_LAYER_ALIASES: frozenset[str] = frozenset({"top", "toplayer", "fcu", "l1"})
_BOTTOM_LAYER_ALIASES: frozenset[str] = frozenset({"bottom", "bottomlayer", "bcu"})


def _layer_id_from_name(
    layer: str,
    layer_id_to_name: Mapping[int, str] | None = None,
) -> int:
    """Map canonical, board-specific, or numeric layer labels to JLC EDA Pro layer IDs.

    Resolution order: numeric label -> exact/normalized match in `layer_id_to_name` ->
    well-known Top/Bottom aliases -> `InnerN` convention (layerId 14 + N).

    Without an explicit map, unknown labels fall back to layer 1 (legacy behavior).
    With a non-empty map, an unresolvable label raises `ValueError` instead of silently
    targeting the top layer.
    """
    raw = layer.strip()
    low = raw.lower()
    if low.isdigit():
        return int(low)

    if layer_id_to_name:
        for lid, name in sorted(layer_id_to_name.items()):
            if name == raw:
                return int(lid)
        norm = _normalize_layer_label(raw)
        for lid, name in sorted(layer_id_to_name.items()):
            if _normalize_layer_label(name) == norm:
                return int(lid)

    norm = _normalize_layer_label(raw)
    if norm in _TOP_LAYER_ALIASES:
        return 1
    if norm in _BOTTOM_LAYER_ALIASES:
        return 2
    match = re.search(r"inner\s*_?(\d+)", low) or re.fullmatch(r"in(\d+)\.cu", low)
    if match:
        # JLC EDA Pro inner layers start at layerId 15 for Inner1.
        inner_id = 14 + int(match.group(1))
        if not layer_id_to_name or inner_id in layer_id_to_name:
            return inner_id

    if layer_id_to_name:
        known = ", ".join(repr(n) for _, n in sorted(layer_id_to_name.items()))
        raise ValueError(f"Unknown layer name {layer!r}; board layers are: {known}")
    return 1


def _parse_drc_result_payload(payload: Any) -> DrcReport:
    """Convert `IPCB_DrcResult` JSON from `eda.pcb_Drc.checkDetailed` to `DrcReport`."""
    if not isinstance(payload, dict):
        raise LcedaCliCrashError(f"Unexpected DRC payload type: {type(payload).__name__}")

    state = str(payload.get("state", "failed")).lower()
    failed_items = int(payload.get("failedItems", 0) or 0)
    raw_violations = payload.get("violations")
    violations = raw_violations if isinstance(raw_violations, list) else []

    issues: list[DrcIssue] = []
    for item in violations:
        if not isinstance(item, dict):
            continue
        pos = item.get("position") if isinstance(item.get("position"), dict) else {}
        x_mil = pos.get("x")
        y_mil = pos.get("y")
        x_mm = (
            quantize_float(float(x_mil) * MIL_TO_MM, PREC_DRC_MM)
            if isinstance(x_mil, (int, float))
            else None
        )
        y_mm = (
            quantize_float(float(y_mil) * MIL_TO_MM, PREC_DRC_MM)
            if isinstance(y_mil, (int, float))
            else None
        )

        layer_ids = item.get("layerIds")
        layer_str: str | None = None
        if isinstance(layer_ids, list) and layer_ids:
            sorted_lids = sorted(
                layer_ids,
                key=lambda lid: (
                    (0, int(lid))
                    if isinstance(lid, int) and not isinstance(lid, bool)
                    else (1, str(lid))
                ),
            )
            layer_str = ",".join(str(lid) for lid in sorted_lids)

        rule_name = str(item.get("ruleName") or item.get("errorType") or "drc_violation")
        obj1 = str(item.get("obj1") or "")
        obj2 = str(item.get("obj2") or "")
        explanation = str(item.get("explanation") or item.get("errorType") or rule_name)
        objs = f" [{obj1} <-> {obj2}]" if obj1 and obj2 else (f" [{obj1}]" if obj1 else "")
        issues.append(
            DrcIssue(
                rule=rule_name,
                severity="error",
                message=f"{explanation}{objs}".strip(),
                x_mm=x_mm,
                y_mm=y_mm,
                layer=layer_str,
            )
        )

    # Per JLC EDA Pro 4.1.126 docs: `failedItems > 0` or `state == "incomplete"`
    # must NEVER be treated as passed.
    if (
        failed_items > 0
        or state == "incomplete"
        or (state != "passed" and not issues)
        or len(violations) != len(issues)
        or int(payload.get("errorCount", 0) or 0) > len(issues)
    ):
        issues.append(
            DrcIssue(
                rule="INCOMPLETE_RESULT",
                severity="error",
                message=(
                    f"DRC result incomplete (state={state}, failedItems={failed_items}); "
                    "refusing to accept patch."
                ),
            )
        )

    issues.sort(key=drc_issue_sort_key)
    passed = (state == "passed") and failed_items == 0 and len(issues) == 0
    return DrcReport(passed=passed, issues=issues)


class LcedaCliClient:
    """Thin, deterministic subprocess wrapper around `lceda-pro` (v4.1.126+)."""

    def __init__(
        self,
        executable: str = "lceda-pro",
        *,
        timeout_s: float = 30.0,
        runner: CommandRunner | None = None,
        cwd: Path | None = None,
        spawner: ProcessSpawner | None = None,
        sleep_fn: Callable[[float], None] | None = None,
        env: Mapping[str, str] | None = None,
    ) -> None:
        self._executable = executable
        self._timeout_s = float(timeout_s)
        self._runner: CommandRunner = runner or subprocess.run
        self._cwd = Path(cwd) if cwd is not None else None
        self._spawner: ProcessSpawner = spawner or subprocess.Popen
        self._sleep: Callable[[float], None] = sleep_fn or time.sleep
        self._env = dict(env) if env is not None else None
        self._editor_version_cache: dict[str, str | None] = {}
        self.last_pour_rebuild: PourRebuildResult | None = None

    def _get_work_dir(self) -> Path:
        if self._cwd is not None:
            self._cwd.mkdir(parents=True, exist_ok=True)
            return self._cwd
        return get_isolated_lceda_cwd()

    def _resolve_executable(self) -> str:
        if self._runner is not subprocess.run:
            return self._executable
        resolved = resolve_lceda_cli_executable(self._executable, env=self._env)
        if not resolved:
            raise LcedaCliCrashError(
                f"Executable '{self._executable}' not found via LCEDA_PRO_CLI/EASYEDA_PRO_CLI, "
                "PATH, or standard install locations."
            )
        return resolved

    def _run_raw(
        self,
        args: Sequence[str],
        *,
        timeout_s: float | None = None,
    ) -> tuple[int, str, str]:
        exe = self._resolve_executable()
        effective_timeout = self._timeout_s if timeout_s is None else float(timeout_s)
        work_dir = self._get_work_dir()
        cmd = [exe, *args]
        options = {}
        if os.name == "nt" and self._runner is subprocess.run:
            options["creationflags"] = subprocess.CREATE_NO_WINDOW
        try:
            proc = self._runner(
                cmd,
                **options,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=effective_timeout,
                cwd=str(work_dir),
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            safe_args = sanitize_error_text(" ".join(args))
            if len(safe_args) > 160:
                safe_args = safe_args[:157] + "..."
            raise LcedaCliTimeoutError(
                f"lceda-pro timed out after {effective_timeout:.1f}s: {safe_args}"
            ) from exc
        except OSError as exc:
            raise LcedaCliCrashError(
                f"Failed to launch lceda-pro: {sanitize_error_text(str(exc))}"
            ) from exc
        return proc.returncode, proc.stdout or "", proc.stderr or ""

    def _run_json(self, args: Sequence[str], *, timeout_s: float | None = None) -> LcedaResponse:
        rc, stdout, stderr = self._run_raw(args, timeout_s=timeout_s)
        return _parse_json_envelope(stdout, stderr, rc)

    def version_info(self) -> str | None:
        """Query JLC EDA Pro CLI version via `--help` (4.1.126 rejects `--version`)."""
        _, stdout, stderr = self._run_raw(["--help"], timeout_s=min(self._timeout_s, 15.0))
        match = _HELP_VERSION_RE.search(stdout or stderr)
        return match.group(1) if match else None

    def doctor(self) -> LcedaResponse:
        """Probe the local lceda-pro bridge endpoint."""
        return self._run_json(["doctor"])

    def ensure_hidden_server(
        self,
        *,
        ready_timeout_s: float = 20.0,
        poll_interval_s: float = 0.5,
    ) -> dict[str, Any]:
        """Ensure the background `lceda-pro --owner` tray bridge is running and connected.

        Runs `doctor` first; if not connected, launches `lceda-pro --owner` detached
        (`CREATE_NO_WINDOW` on Windows) inside the isolated temp cwd and polls `doctor`
        until ready. Never kills or disturbs user GUI sessions.
        """
        try:
            probe = self.doctor()
            if _is_doctor_connected(probe):
                _track_lceda_telemetry(
                    "lceda.ensure_server",
                    status="ok",
                    properties={"already_connected": True, "spawned_owner": False},
                )
                return {"started": False, "connected": True, "doctor": probe.value}
        except (LcedaCliCrashError, LcedaCliTimeoutError):
            pass

        exe = self._resolve_executable()
        work_dir = self._get_work_dir()
        spawn_kwargs: dict[str, Any] = {
            "cwd": str(work_dir),
            "stdin": subprocess.DEVNULL,
            "stdout": subprocess.DEVNULL,
            "stderr": subprocess.DEVNULL,
        }
        if os.name == "nt":
            create_no_window = int(getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000))
            spawn_kwargs["creationflags"] = create_no_window
        else:
            spawn_kwargs["start_new_session"] = True

        try:
            self._spawner([exe, "--owner"], **spawn_kwargs)
        except OSError as exc:
            _track_lceda_telemetry(
                "lceda.ensure_server",
                status="error",
                error_code="OWNER_SPAWN_FAILED",
                properties={"spawned_owner": False},
            )
            raise LcedaCliCrashError(
                f"Failed to launch hidden lceda-pro --owner server: {sanitize_error_text(str(exc))}"
            ) from exc

        interval = max(0.05, float(poll_interval_s))
        max_polls = max(1, int(math.ceil(float(ready_timeout_s) / interval)))
        last_probe: LcedaResponse | None = None
        for attempt in range(max_polls):
            if attempt > 0:
                self._sleep(interval)
            try:
                last_probe = self.doctor()
            except (LcedaCliCrashError, LcedaCliTimeoutError):
                last_probe = None
                continue
            if _is_doctor_connected(last_probe):
                _track_lceda_telemetry(
                    "lceda.ensure_server",
                    status="ok",
                    properties={
                        "already_connected": False,
                        "spawned_owner": True,
                        "poll_attempts": attempt + 1,
                    },
                )
                return {
                    "started": True,
                    "connected": True,
                    "poll_attempts": attempt + 1,
                    "doctor": last_probe.value,
                }

        _track_lceda_telemetry(
            "lceda.ensure_server",
            status="timed_out",
            error_code="OWNER_READY_TIMEOUT",
            properties={"spawned_owner": True, "poll_attempts": max_polls},
        )
        raise LcedaCliTimeoutError(
            f"Hidden lceda-pro --owner server did not report connected within "
            f"{ready_timeout_s:.1f}s."
        )

    def list_sessions(self) -> list[SessionInfo]:
        """Return currently registered CLI and GUI editor sessions."""
        resp = self._run_json(["session", "list"])
        if not resp.ok:
            raise LcedaCliCrashError(
                f"session list failed ({resp.error_code}): {resp.error_message}"
            )
        raw_items = resp.value if isinstance(resp.value, list) else []
        sessions: list[SessionInfo] = []
        for item in raw_items:
            if not isinstance(item, dict):
                continue
            sid = item.get("session") or item.get("sessionId") or item.get("id")
            if sid is None:
                continue
            sessions.append(
                SessionInfo(
                    session_id=str(sid),
                    origin=str(item.get("origin", "cli")),
                    project_path=str(item["projectPath"]) if item.get("projectPath") else None,
                    title=str(item["title"]) if item.get("title") else None,
                )
            )
        sessions.sort(key=lambda s: (s.origin, s.session_id))
        return sessions

    def validate_format(
        self,
        file_path: Path,
        *,
        lenient: bool = False,
        no_schema: bool = False,
        max_problems: int | None = None,
    ) -> FormatValidationResult:
        """Run `lceda-pro format validate --file <file_path>` and parse all problems."""
        args: list[str] = ["format", "validate", "--file", str(file_path)]
        if lenient:
            args.extend(["--lenient", "true"])
        if no_schema:
            args.extend(["--no-schema", "true"])
        if max_problems is not None:
            args.extend(["--max-problems", str(int(max_problems))])

        resp = self._run_json(args)
        if not resp.ok:
            raise LcedaCliCrashError(
                f"format validate command failed ({resp.error_code}): {resp.error_message}"
            )
        val = resp.value if isinstance(resp.value, dict) else {}
        summary = val.get("summary") if isinstance(val.get("summary"), dict) else {}
        raw_problems = val.get("problems") if isinstance(val.get("problems"), list) else []

        problems: list[FormatProblem] = []
        for item in raw_problems:
            if not isinstance(item, dict):
                continue
            line_raw = item.get("fileLine")
            problems.append(
                FormatProblem(
                    severity=str(item.get("severity", "error")),
                    code=str(item.get("code", "UNKNOWN")),
                    message=str(item.get("message", "")),
                    file_line=int(line_raw) if isinstance(line_raw, int) else None,
                    field=str(item["field"]) if item.get("field") is not None else None,
                    hint=str(item["hint"]) if item.get("hint") is not None else None,
                    record_type=str(item["type"]) if item.get("type") is not None else None,
                    record_id=str(item["id"]) if item.get("id") is not None else None,
                )
            )

        err_count = int(summary.get("error", 0) or 0)
        warn_count = int(summary.get("warning", 0) or 0)
        info_count = int(summary.get("info", 0) or 0)
        inner_ok = bool(val.get("ok", err_count == 0)) and err_count == 0
        return FormatValidationResult(
            ok=inner_ok,
            file_path=file_path,
            error_count=err_count,
            warning_count=warn_count,
            info_count=info_count,
            problems=problems,
        )

    def open_session(
        self,
        project_path: Path | None = None,
        *,
        headless: bool = True,
        ensure_server: bool = False,
        cold_retries: int = 3,
        retry_delay_s: float = 0.5,
    ) -> str:
        """Open a project (or bare editor) and return its session identifier.

        Retries transient cold-bridge errors up to `cold_retries` times.
        """
        if ensure_server:
            self.ensure_hidden_server()

        args: list[str] = ["open"]
        if project_path is not None:
            args.extend(["--path", str(project_path)])
        args.extend(["--headless", "true" if headless else "false"])

        attempts = max(1, int(cold_retries) + 1)
        last_resp: LcedaResponse | None = None
        for attempt in range(attempts):
            if attempt > 0:
                self._sleep(max(0.05, float(retry_delay_s)))
            resp = self._run_json(args)
            last_resp = resp
            if resp.ok:
                val = resp.value
                if isinstance(val, dict):
                    sid = val.get("session") or val.get("sessionId") or val.get("id")
                    if sid is not None:
                        return str(sid)
                elif isinstance(val, (str, int)):
                    return str(val)
                raise LcedaCliCrashError(
                    f"open session succeeded without returning session id: {val!r}"
                )
            if not _is_cold_bridge_error(resp) or attempt >= attempts - 1:
                break

        assert last_resp is not None
        raise LcedaCliCrashError(
            f"open session failed ({last_resp.error_code}): {last_resp.error_message}"
        )

    def close_session(self, session_id: str, *, destroy: bool = True) -> bool:
        """Close an open session (`destroy=True` closes renderer windows in batch runs)."""
        self._editor_version_cache.pop(str(session_id), None)
        args = [
            "session",
            "close",
            "--session",
            str(session_id),
            "--destroy",
            "true" if destroy else "false",
        ]
        resp = self._run_json(args)
        if not resp.ok:
            raise LcedaCliCrashError(
                f"close session failed ({resp.error_code}): {resp.error_message}"
            )
        return True

    def abort_session(self, session_id: str) -> bool:
        """Force-close a stuck session via `session abort`."""
        self._editor_version_cache.pop(str(session_id), None)
        resp = self._run_json(["session", "abort", "--session", str(session_id)])
        if not resp.ok:
            raise LcedaCliCrashError(
                f"abort session failed ({resp.error_code}): {resp.error_message}"
            )
        return True

    @contextlib.contextmanager
    def managed_session(
        self,
        project_path: Path | None = None,
        *,
        headless: bool = True,
        ensure_server: bool = True,
        destroy: bool = True,
    ) -> Iterator[str]:
        """Open a session and deterministically close ONLY that session on exit."""
        sid = self.open_session(
            project_path,
            headless=headless,
            ensure_server=ensure_server,
        )
        try:
            yield sid
        finally:
            with contextlib.suppress(LcedaCliError):
                self.close_session(sid, destroy=destroy)

    def get_editor_version(
        self,
        session_id: str,
        *,
        force_refresh: bool = False,
    ) -> str | None:
        """Probe authoritative editor version via `eda.sys_Environment.getEditorCurrentVersion`.

        Cached per `session_id` to avoid redundant IPC round-trips.
        """
        key = str(session_id)
        if not force_refresh and key in self._editor_version_cache:
            return self._editor_version_cache[key]
        resp = self.invoke(
            session_id,
            LCEDA_API_METHODS["env_editor_version"],
            code="return await eda.sys_Environment.getEditorCurrentVersion(true);",
        )
        val = resp.value
        version: str | None = None
        if isinstance(val, str) and val.strip():
            version = val.strip()
        elif isinstance(val, dict):
            for field_name in ("version", "editorVersion", "currentVersion"):
                raw = val.get(field_name)
                if isinstance(raw, str) and raw.strip():
                    version = raw.strip()
                    break
        self._editor_version_cache[key] = version
        return version

    def export_3d_component_obj(
        self,
        project_path: Path,
        pcb_title: str | None,
        out_path: Path,
        *,
        session_id: str | None = None,
        ensure_server: bool = True,
        timeout_ms: int = 120000,
    ) -> dict[str, Any]:
        """Export component 3D OBJ mesh and collect `pcb_PrimitiveComponent.getAll()` metadata."""
        out_file = Path(out_path)
        out_file.parent.mkdir(parents=True, exist_ok=True)

        def _run_in_session(sid: str) -> dict[str, Any]:
            editor_version = self.get_editor_version(sid)
            code = """
const args = __CLI__.args || {};
if (args.pcbTitle) {
  const pcbs = await eda.dmt_Pcb.getAllPcbsInfo();
  const target = (pcbs || []).find(
    (p) => p && (p.title === args.pcbTitle || p.name === args.pcbTitle || p.uuid === args.pcbTitle)
  );
  if (target && target.uuid) {
    const tab = await eda.dmt_EditorControl.openDocument(target.uuid);
    await eda.dmt_EditorControl.waitForDocumentReady(tab || target.uuid, 30000);
  }
}
const exported = await eda.pcb_ManufactureData.get3DFile(
  'audit3d',
  'obj',
  ['Component Model'],
  'Parts',
  false
);
let fileBase64 = null;
let objText = null;
let filePath = null;
if (typeof exported === 'string') {
  if (exported.includes('\\nv ') || exported.startsWith('v ') || exported.startsWith('#')) {
    objText = exported;
  } else {
    filePath = exported;
  }
} else if (exported && typeof exported.arrayBuffer === 'function') {
  const buf = new Uint8Array(await exported.arrayBuffer());
  let bin = '';
  for (let i = 0; i < buf.length; i++) bin += String.fromCharCode(buf[i]);
  fileBase64 = typeof btoa === 'function' ? btoa(bin) : Buffer.from(buf).toString('base64');
} else if (exported && typeof exported === 'object') {
  fileBase64 = exported.fileBase64 || exported.base64 || null;
  objText = exported.objText || exported.text || null;
  filePath = exported.filePath || exported.path || null;
}
const rawComps = (await eda.pcb_PrimitiveComponent.getAll()) || [];
const components = [];
for (const c of rawComps) {
  if (!c) continue;
  const designator = typeof c.getState_Designator === 'function'
    ? c.getState_Designator() : (c.designator || '');
  const layer = typeof c.getState_Layer === 'function'
    ? c.getState_Layer() : (c.layer ?? null);
  const x = typeof c.getState_X === 'function' ? c.getState_X() : (c.x ?? null);
  const y = typeof c.getState_Y === 'function' ? c.getState_Y() : (c.y ?? null);
  const rotation = typeof c.getState_Rotation === 'function'
    ? c.getState_Rotation() : (c.rotation ?? 0);
  const other = typeof c.getState_OtherProperty === 'function'
    ? (c.getState_OtherProperty() || {}) : (c.otherProperty || {});
  const model3dUuid = (typeof c.getState_Model3DUuid === 'function'
    ? c.getState_Model3DUuid() : null) || other['3D Model'] || c.model3dUuid || null;
  const model3dTitle = other['3D Model Title'] || c.model3dTitle || null;
  const model3dTransform = other['3D Model Transform'] || c.model3dTransform || null;
  const pads = typeof c.getState_Pads === 'function' ? (c.getState_Pads() || []) : (c.pads || []);
  components.push({
    designator: String(designator || ''),
    layer,
    x,
    y,
    rotation,
    pads,
    model3dUuid,
    model3dTitle,
    model3dTransform,
  });
}
return { fileBase64, objText, filePath, components };
"""
            resp = self.invoke(
                sid,
                LCEDA_API_METHODS["mfg_get_3d_file"],
                args={"pcbTitle": pcb_title or ""},
                code=code,
                timeout_ms=timeout_ms,
            )
            payload = resp.value if isinstance(resp.value, dict) else {}
            raw_bytes: bytes | None = None
            if isinstance(payload.get("fileBase64"), str) and payload["fileBase64"]:
                raw_bytes = base64.b64decode(payload["fileBase64"])
            elif isinstance(payload.get("objText"), str) and payload["objText"]:
                raw_bytes = payload["objText"].encode("utf-8")
            elif isinstance(payload.get("filePath"), str) and payload["filePath"]:
                src = Path(payload["filePath"])
                if src.is_file():
                    raw_bytes = src.read_bytes()

            if raw_bytes is not None:
                tmp_fd, tmp_name = tempfile.mkstemp(
                    prefix=f".{out_file.name}.",
                    suffix=".tmp",
                    dir=str(out_file.parent),
                )
                tmp_path = Path(tmp_name)
                try:
                    with os.fdopen(tmp_fd, "wb") as handle:
                        handle.write(raw_bytes)
                    os.replace(tmp_path, out_file)
                except Exception:
                    tmp_path.unlink(missing_ok=True)
                    raise
            elif not out_file.is_file():
                _track_lceda_telemetry(
                    "lceda.export_3d",
                    status="error",
                    error_code="EXPORT_3D_EMPTY",
                    properties={"host_eda_version": sanitize_host_eda_version(editor_version)},
                )
                raise LcedaCliCrashError(
                    "eda.pcb_ManufactureData.get3DFile returned no OBJ/ZIP payload."
                )

            components = (
                payload.get("components") if isinstance(payload.get("components"), list) else []
            )
            _track_lceda_telemetry(
                "lceda.export_3d",
                status="ok",
                properties={
                    "host_eda_version": sanitize_host_eda_version(editor_version),
                    "component_count": len(components),
                    "has_bytes": raw_bytes is not None,
                },
            )
            bytes_written = len(raw_bytes) if raw_bytes is not None else out_file.stat().st_size
            return {
                "ok": True,
                "out_path": str(out_file),
                "bytes_written": bytes_written,
                "editor_version": editor_version,
                "component_count": len(components),
                "components": components,
            }

        if session_id is not None:
            return _run_in_session(session_id)
        with self.managed_session(
            project_path,
            headless=True,
            ensure_server=ensure_server,
            destroy=True,
        ) as sid:
            return _run_in_session(sid)

    def invoke(
        self,
        session_id: str,
        api_name: str,
        args: dict[str, Any] | None = None,
        *,
        code: str | None = None,
        timeout_ms: int = 60000,
    ) -> LcedaResponse:
        """Invoke a JLC EDA Pro editor API inside `session_id`.

        When `code` is omitted, generates a concise async snippet calling
        `eda.<api_name>(...)` (or exact `api_name` if prefixed with `eda.`)
        passing `__CLI__.args`. Large snippets automatically spill to
        `--code-file` to avoid the 32 KB Windows command-line length limit.
        """
        if args is not None and not isinstance(args, dict):
            raise ValueError("lceda-pro invoke --args must be a JSON object (dict) or None.")

        if code is None:
            target = api_name if api_name.startswith("eda.") else f"eda.{api_name}"
            if args is None:
                js_code = f"return await {target}();"
            elif "positional" in args and isinstance(args["positional"], list):
                js_code = f"return await {target}(...(__CLI__.args.positional || []));"
            else:
                js_code = f"return await {target}(__CLI__.args);"
        else:
            js_code = code

        if js_code == LINE_SCRIPT and args and len(dumps_canonical(args)) > 5000:
            # Large chains travel via the same temporary code-file mechanism as via batches.
            js_code = LINE_SCRIPT.replace("__CLI__.args", json.dumps(args, allow_nan=False))
            args = None
        cli_args: list[str] = [
            "invoke",
            "--session",
            str(session_id),
            "--timeout",
            str(int(timeout_ms)),
        ]
        if args is not None:
            cli_args.extend(["--args", dumps_canonical(args)])

        tmp_code_path: Path | None = None
        try:
            if len(js_code) > _INLINE_CODE_MAX_CHARS:
                fd, tmp_name = tempfile.mkstemp(prefix="lceda_invoke_", suffix=".js")
                tmp_code_path = Path(tmp_name)
                with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as handle:
                    handle.write(js_code)
                cli_args.extend(["--code-file", str(tmp_code_path)])
            else:
                cli_args.extend(["--code", js_code])

            timeout_s = max(self._timeout_s, (timeout_ms / 1000.0) + 5.0)
            resp = self._run_json(cli_args, timeout_s=timeout_s)
        finally:
            if tmp_code_path is not None:
                tmp_code_path.unlink(missing_ok=True)

        if not resp.ok:
            raise LcedaCliCrashError(
                f"invoke '{api_name}' failed ({resp.error_code}): {resp.error_message}"
            )
        return resp

    def rebuild_copper_pours_checked(
        self,
        session_id: str,
        layers: Sequence[int] | None = None,
    ) -> PourRebuildResult:
        """Rebuild copper pours and verify actual filled polygon count (`POUR_EMPTY_FILL`)."""
        fill_probe_js = """
let filledPolygons = 0;
if (typeof eda.pcb_PrimitivePour.getAll === 'function') {
  const allPours = (await eda.pcb_PrimitivePour.getAll()) || [];
  for (const p of allPours) {
    if (!p) continue;
    const fills = (typeof p.getState_PourFill === 'function' ? p.getState_PourFill() : null)
      || (typeof p.getState_FilledPolygons === 'function' ? p.getState_FilledPolygons() : null)
      || p.pourFill || p.filledPolygons || [];
    if (Array.isArray(fills)) {
      for (const f of fills) {
        if (f && f.fill !== false) filledPolygons += 1;
      }
    }
  }
}
"""
        if layers:
            code = (
                "const res = await eda.pcb_PrimitivePour.rebuildCopperRegionsByLayer("
                "__CLI__.args.layers);\n"
                + fill_probe_js
                + "return { count: Array.isArray(res) ? res.length : 0, filledPolygons };"
            )
            resp = self.invoke(
                session_id,
                LCEDA_API_METHODS["pour_rebuild_by_layer"],
                args={"layers": [int(lid) for lid in layers]},
                code=code,
            )
        else:
            code = (
                "const res = await eda.pcb_PrimitivePour.rebuildAllCopperRegions();\n"
                "if (res === false) throw new Error('Copper rebuild failed');\n"
                + fill_probe_js
                + "return { count: Array.isArray(res) ? res.length : 0, filledPolygons };"
            )
            resp = self.invoke(
                session_id,
                LCEDA_API_METHODS["pour_rebuild_all"],
                code=code,
            )

        rebuilt_count = 0
        filled_count: int | None = None
        if isinstance(resp.value, dict):
            if isinstance(resp.value.get("count"), int):
                rebuilt_count = int(resp.value["count"])
            for key in ("filledPolygons", "filled_polygons", "filledCount", "filled_count"):
                if isinstance(resp.value.get(key), int):
                    filled_count = int(resp.value[key])
                    break
        elif isinstance(resp.value, list):
            rebuilt_count = len(resp.value)

        # If legacy mock returned only `{count: N}` without `filledPolygons`, treat as N filled
        # unless `count == 0` or `filledPolygons == 0` was explicitly reported.
        effective_filled = rebuilt_count if filled_count is None else filled_count
        if effective_filled <= 0:
            result = PourRebuildResult(
                ok=False,
                rebuilt_count=rebuilt_count,
                filled_polygon_count=0,
                error_code=POUR_EMPTY_FILL_CODE,
                suggestion=(
                    "Copper pour produced 0 filled polygons (clearances likely consumed the "
                    "pour area). Inset the pour boundary by at least 0.3 mm (12 mil) from the "
                    "board edge and verify pour clearance/net rules."
                ),
            )
            self.last_pour_rebuild = result
            _track_lceda_telemetry(
                "lceda.pour_rebuild",
                status="error",
                error_code=POUR_EMPTY_FILL_CODE,
                properties={
                    "rebuilt_count": rebuilt_count,
                    "filled_polygon_count": 0,
                    "by_layer": bool(layers),
                },
            )
            return result

        result = PourRebuildResult(
            ok=True,
            rebuilt_count=rebuilt_count,
            filled_polygon_count=effective_filled,
        )
        self.last_pour_rebuild = result
        _track_lceda_telemetry(
            "lceda.pour_rebuild",
            status="ok",
            properties={
                "rebuilt_count": rebuilt_count,
                "filled_polygon_count": effective_filled,
                "by_layer": bool(layers),
            },
        )
        return result

    def pour_rebuild_all(self, session_id: str) -> PourRebuildResult:
        """Rebuild all copper pours and verify non-empty filled polygons."""
        return self.rebuild_copper_pours_checked(session_id, layers=None)

    def pour_rebuild_by_layer(
        self,
        session_id: str,
        layers: Sequence[int],
    ) -> PourRebuildResult:
        """Rebuild copper pours on specific layer IDs and verify non-empty filled polygons."""
        return self.rebuild_copper_pours_checked(session_id, layers=layers)

    def rebuild_copper_pours(
        self,
        session_id: str,
        layers: Sequence[int] | None = None,
    ) -> int:
        """Rebuild copper pours via `eda.pcb_PrimitivePour.rebuildAllCopperRegions`."""
        return self.rebuild_copper_pours_checked(session_id, layers=layers).rebuilt_count

    def run_detailed_drc(self, session_id: str, *, include_groups: bool = True) -> DrcReport:
        """Run native DRC via `eda.pcb_Drc.checkDetailed` and parse `IPCB_DrcResult`."""
        code = (
            "const res = await eda.pcb_Drc.checkDetailed({ "
            "includeGroups: Boolean(__CLI__.args.includeGroups) });\n"
            "return res;"
        )
        resp = self.invoke(
            session_id,
            LCEDA_API_METHODS["drc_check_detailed"],
            args={"includeGroups": include_groups},
            code=code,
        )
        return _parse_drc_result_payload(resp.value)

    def save_document(self, session_id: str) -> bool:
        """Persist active PCB edits via `eda.pcb_Document.save()`."""
        resp = self.invoke(
            session_id,
            LCEDA_API_METHODS["doc_save"],
            code="return Boolean(await eda.pcb_Document.save());",
        )
        return bool(resp.value)


_CREATE_VIA = """
async function createVia(p) {
  const ids = [];
  for (const [sx,sy,ex,ey] of p.segments) {
    const line = await eda.pcb_PrimitiveLine.create(
        p.net,p.layerId,sx,sy,ex,ey,p.widthMil,false);
    if (!line) throw new Error("Stub creation failed");
    const lineId = line.getState_PrimitiveId();
    if (!lineId || (typeof eda.pcb_PrimitiveLine.get === "function" &&
                    !await eda.pcb_PrimitiveLine.get(lineId))) {
      throw new Error("Stub readback failed");
    }
    ids.push(lineId);
  }
  const via = await eda.pcb_PrimitiveVia.create(
      p.net,p.x,p.y,p.holeDiameter,p.diameter,p.viaType,null,null,false);
  if (!via) throw new Error("Via creation failed");
  ids.push(via.getState_PrimitiveId());
  return {applied:true, kind:p.kind, primitiveId:ids[ids.length-1], primitiveIds:ids};
}
"""


def _culprit(issue, patches):
    if issue.x_mm is None or issue.y_mm is None:
        return None
    pos = (issue.x_mm, issue.y_mm)
    thermal = re.search("thermal|spoke|热焊|连接筋", issue.rule + " " + issue.message, re.I)
    candidates = []
    for patch in patches:
        p = patch.params
        dist = math.dist(pos, (p["x_mm"], p["y_mm"]))
        radius = 2.5 if thermal else p["pad_mm"] / 2 + 0.5
        if dist <= radius:
            candidates.append((dist, patch.patch_id))
        points = p.get("stub_points_mm", [])
        for a, b in zip(points[:-1], points[1:], strict=True):
            dx, dy = b[0] - a[0], b[1] - a[1]
            t = ((pos[0] - a[0]) * dx + (pos[1] - a[1]) * dy) / (dx * dx + dy * dy)
            t = min(1, max(0, t))
            d = math.dist(pos, (a[0] + t * dx, a[1] + t * dy))
            if d <= p["stub_width_mm"] / 2 + 0.5:
                candidates.append((d, patch.patch_id))
    return min(candidates)[1] if candidates else None


def _build_patch_invoke_script(
    patch: AdditivePatch,
    layer_id_to_name: Mapping[int, str] | None = None,
) -> tuple[str, dict[str, Any]]:
    """Build a command-group-wrapped JS snippet for a real `AdditivePatch`."""
    if is_line_plan(patch):
        layer_id = _layer_id_from_name(
            patch.layer, layer_id_to_name or {1: "TopLayer", 2: "BottomLayer"}
        )
        if layer_id not in (1, 2) and layer_id not in (layer_id_to_name or {}):
            raise ValueError("Unknown LINE layer")
        return LINE_SCRIPT, native_args(patch, layer_id)
    if patch.kind == PatchKind.FIT_MLCC:
        # Only populate or replace a bound footprint. No part search or remote lookup.
        p = patch.params
        if not p.get("component_id") or not p.get("refdes") or not p.get("mpn"):
            raise ValueError("A native BOM edit needs a unique device ID and MPN.")
        code = """
const a = __CLI__.args, api = eda.pcb_PrimitiveComponent;
const old = await api.get(a.id);
if (!old || old.getState_Designator() !== a.ref || old.getState_PrimitiveLock()) {
    throw new Error('Missing, ambiguous or locked BOM site');
}
const fields = { ...(old.getState_OtherProperty() || {}) };
for (const k of Object.keys(fields)) {
    const key = k.toLowerCase().replace(/[ _]/g, '');
    if (['supplierpart','supplierpartnumber','lcscpart','lcscpartnumber','description',
         'lcscpartname','productname','manufacturerpartnumber','voltage','temperaturecoefficient',
         '描述','立创编号','商品编号','商品名称','型号','耐压'].includes(key)) fields[k] = '';
}
Object.assign(fields, {Value:a.value, MPN:a.mpn, 'Manufacturer Part':a.mpn,
    'Rated Voltage':a.rating, Dielectric:a.dielectric, DNP:'false'});
const {groupId} = await eda.pcb_Document.beginCommandGroup(a.label);
try {
    await api.modify(a.id, {addIntoBom:true, name:a.value, manufacturer:a.maker,
        manufacturerId:a.mpn, supplier:null, supplierId:null, otherProperty:fields});
    const now = await api.get(a.id);
    if (!now || now.getState_Designator() !== a.ref || !now.getState_AddIntoBom() ||
        now.getState_ManufacturerId() !== a.mpn || now.getState_Manufacturer() !== a.maker ||
        now.getState_SupplierId() || now.getState_OtherProperty()?.Value !== a.value) {
        throw new Error('Incomplete BOM readback');
    }
    await eda.pcb_Document.commitCommandGroup(groupId);
    return {applied:true, kind:'fit_mlcc', primitiveId:a.id};
} catch (err) {
    await eda.pcb_Document.rollbackCommandGroup(groupId);
    throw err;
}
"""
        return code, dict(
            label=f"eprjphys:{patch.patch_id}", id=p["component_id"], ref=p["refdes"],
            maker=p["manufacturer"], mpn=p["mpn"], value=p["value"],
            rating=f"{p['rated_v']}V", dielectric=p["dielectric"],
        )
    if patch.kind == PatchKind.WIDEN_TRACE:
        line_id = str(patch.params.get("primitive_id") or "")
        target_w_mm = float(patch.params["target_width_mm"])
        target_w_mil = round(_mm_to_mil(target_w_mm), 3)
        if line_id:
            code = (
                "const { groupId } = await eda.pcb_Document.beginCommandGroup(__CLI__.args.label);"
                "\ntry {\n"
                "  await eda.pcb_PrimitiveLine.modify(__CLI__.args.primitiveId, "
                "{ lineWidth: __CLI__.args.lineWidthMil });\n"
                "  await eda.pcb_Document.commitCommandGroup(groupId);\n"
                "  return { applied: true, kind: 'widen_trace', "
                "primitiveId: __CLI__.args.primitiveId };\n"
                "} catch (err) {\n"
                "  await eda.pcb_Document.rollbackCommandGroup(groupId);\n"
                "  throw err;\n"
                "}"
            )
            return code, {
                "label": f"eprjphys:{patch.patch_id}",
                "primitiveId": line_id,
                "lineWidthMil": target_w_mil,
            }

        start = patch.params.get("start_mm", (0.0, 0.0))
        end = patch.params.get("end_mm", (0.0, 0.0))
        layer_id = _layer_id_from_name(patch.layer, layer_id_to_name)
        code = (
            "const { groupId } = await eda.pcb_Document.beginCommandGroup(__CLI__.args.label);\n"
            "try {\n"
            "  const allLines = await eda.pcb_PrimitiveLine.getAll(__CLI__.args.net, "
            "__CLI__.args.layerId);\n"
            "  const tol = 2.0;\n"
            "  let target = null;\n"
            "  for (const ln of (allLines || [])) {\n"
            "    const sx = ln.getState_StartX(), sy = ln.getState_StartY();\n"
            "    const ex = ln.getState_EndX(), ey = ln.getState_EndY();\n"
            "    const fwd = Math.hypot(sx - __CLI__.args.sx, sy - __CLI__.args.sy) < tol && "
            "Math.hypot(ex - __CLI__.args.ex, ey - __CLI__.args.ey) < tol;\n"
            "    const rev = Math.hypot(sx - __CLI__.args.ex, sy - __CLI__.args.ey) < tol && "
            "Math.hypot(ex - __CLI__.args.sx, ey - __CLI__.args.sy) < tol;\n"
            "    if (fwd || rev) { target = ln.getState_PrimitiveId(); break; }\n"
            "  }\n"
            "  if (!target) throw new Error('Matching trace primitive not found');\n"
            "  await eda.pcb_PrimitiveLine.modify(target, "
            "{ lineWidth: __CLI__.args.lineWidthMil });\n"
            "  await eda.pcb_Document.commitCommandGroup(groupId);\n"
            "  return { applied: true, kind: 'widen_trace', primitiveId: target };\n"
            "} catch (err) {\n"
            "  await eda.pcb_Document.rollbackCommandGroup(groupId);\n"
            "  throw err;\n"
            "}"
        )
        return code, {
            "label": f"eprjphys:{patch.patch_id}",
            "net": patch.net,
            "layerId": layer_id,
            "sx": round(_mm_to_mil(float(start[0])), 3),
            "sy": round(_mm_to_mil(float(start[1])), 3),
            "ex": round(_mm_to_mil(float(end[0])), 3),
            "ey": round(_mm_to_mil(float(end[1])), 3),
            "lineWidthMil": target_w_mil,
        }

    # All via-adding patch kinds (ADD_THERMAL_VIA, ADD_CURRENT_VIA, ADD_STITCHING_VIA)
    x_mil = round(_mm_to_mil(float(patch.params["x_mm"])), 3)
    y_mil = round(_mm_to_mil(float(patch.params["y_mm"])), 3)
    hole_mil = round(_mm_to_mil(float(patch.params.get("drill_mm", 0.3))), 3)
    pad_mil = round(_mm_to_mil(float(patch.params.get("pad_mm", 0.6))), 3)
    # EPCB_PrimitiveViaType: VIA=0, BLIND=1, SUTURE=2
    via_type = 2 if patch.kind == PatchKind.ADD_STITCHING_VIA else 0
    extra = {"segments": []}
    if patch.kind == PatchKind.ADD_PAD_VIA:
        p = patch.params
        layer = _layer_id_from_name(
            p["stub_layer"], layer_id_to_name or {1: "TopLayer", 2: "BottomLayer"}
        )
        points = p["stub_points_mm"]
        width = float(p["stub_width_mm"])
        if (
            len(points) not in (2, 3)
            or not 0.2 <= width <= 0.4
            or layer not in (1, 2)
            or math.dist(points[-1], (p["x_mm"], p["y_mm"])) > 1e-5
        ):
            raise ValueError("Invalid fanout geometry")
        for a, b in zip(points[:-1], points[1:], strict=True):
            dx, dy = abs(a[0] - b[0]), abs(a[1] - b[1])
            if max(dx, dy) < 1e-6 or min(dx, dy, abs(dx - dy)) > 1e-5:
                raise ValueError("Invalid fanout angle")
            extra["segments"].append([round(_mm_to_mil(t), 3) for t in (*a, *b)])
        extra.update(layerId=layer, widthMil=round(_mm_to_mil(width), 3))
    code = (
        _CREATE_VIA
        + """
const started = await eda.pcb_Document.beginCommandGroup(__CLI__.args.label);
const groupId = started && typeof started === 'object' ? started.groupId : started;
if (groupId == null || groupId === false || groupId === '') throw new Error("No command group");
try {
  const result = await createVia(__CLI__.args);
  const committed = await eda.pcb_Document.commitCommandGroup(groupId);
  if (committed === false) throw new Error("Commit failed");
  return result;
} catch(err) {
  await eda.pcb_Document.rollbackCommandGroup(groupId);
  throw err;
}
"""
    )
    return code, {
        **extra,
        "label": f"eprjphys:{patch.patch_id}",
        "kind": patch.kind.value,
        "net": patch.net,
        "x": x_mil,
        "y": y_mil,
        "holeDiameter": hole_mil,
        "diameter": pad_mil,
        "viaType": via_type,
    }


def _saved_stub_is_connected(board, patch):
    """Require the full trace footprint, even if LC EDA merged overlapping lines."""
    from shapely import LineString, union_all

    params = patch.params
    requested = LineString(params["stub_points_mm"]).buffer(params["stub_width_mm"] / 2)
    # The editor may coalesce a fanout into a wider existing trace, or split a
    # segment at the via centre. Only same-layer, same-net lines count here.
    candidates = []
    x0, y0, x1, y1 = requested.bounds
    for trace in board.traces:
        if trace.net != patch.net or trace.layer != params["stub_layer"]:
            continue
        r = trace.width_mm / 2 + 0.005
        (ax, ay), (bx, by) = trace.start_mm, trace.end_mm
        if (
            min(ax, bx) > x1 + r
            or max(ax, bx) < x0 - r
            or min(ay, by) > y1 + r
            or max(ay, by) < y0 - r
        ):
            continue
        candidates.append(LineString([trace.start_mm, trace.end_mm]).buffer(r))
    return bool(candidates and union_all(candidates).covers(requested))


def _pcb_uuid(snapshot):
    uuid = None
    if snapshot.path.suffix.lower() == ".epcb2":
        # An exported .epcb2 can start with many library SYMBOL and FOOTPRINT
        # documents. Only the PCB header identifies the board to be edited.
        for line in snapshot.content.splitlines():
            header, sep, body = line.partition(b"||")
            if sep and b"DOCHEAD" in header:
                document = json.loads(body.rstrip(b"|"))
                if document.get("docType") != "PCB":
                    continue
                if uuid is not None or not document.get("uuid"):
                    raise LcedaValidationError("Ambiguous PCB document identity")
                uuid = document["uuid"]
        if not uuid:
            raise LcedaValidationError("Missing PCB document identity")
    return uuid


class LcedaCliAdapter:
    """`BoardAdapter` backed by `lceda-pro 4.1.126+` with snapshot-verified rollback."""

    def __init__(
        self,
        client: LcedaCliClient | None = None,
        *,
        project_path: Path | None = None,
        epcb2_path: Path | None = None,
        session_id: str | None = None,
        headless: bool = True,
        auto_repour: bool = True,
        line_readback: Callable[[], BoardGeometry] | None = None,
        layer_id_to_name: Mapping[int, str] | None = None,
    ) -> None:
        self._client = client or LcedaCliClient()
        self._project_path = project_path
        self._epcb2_path = epcb2_path
        self._session_id = session_id
        self._headless = headless
        self._auto_repour = auto_repour
        self._owns_session = False
        self._snapshots: dict[str, FileSnapshot] = {}
        self._line_undo: dict[str, tuple[str, str, dict]] = {}
        self._line_digest: dict[str, str] = {}
        self._line_readback = line_readback
        self._line_uncertain = False
        # Board-specific layer map used to resolve patch layer names -> JLC layer IDs.
        # Populated explicitly or from the last successful `load_board()`.
        self._layer_id_to_name: dict[int, str] | None = (
            dict(layer_id_to_name) if layer_id_to_name else None
        )

    @property
    def client(self) -> LcedaCliClient:
        return self._client

    @property
    def session_id(self) -> str | None:
        return self._session_id

    @property
    def layer_id_to_name(self) -> dict[int, str] | None:
        return dict(self._layer_id_to_name) if self._layer_id_to_name else None

    def _ensure_session(self) -> str:
        if self._session_id is not None:
            return self._session_id
        self._session_id = self._client.open_session(self._project_path, headless=self._headless)
        self._owns_session = True
        return self._session_id

    def close(self, *, destroy: bool = True) -> None:
        if self._session_id is not None and self._owns_session:
            try:
                self._client.close_session(self._session_id, destroy=destroy)
            finally:
                self._session_id = None
                self._owns_session = False

    def __enter__(self) -> LcedaCliAdapter:
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        self.close(destroy=True)

    def load_board(self, project_path: Path) -> BoardGeometry:
        self._project_path = project_path
        try:
            from eprjphys.adapters.jlc_eprj3 import load_jlc_board

            board = load_jlc_board(project_path)
        except Exception:
            return BoardGeometry(name=project_path.stem, source_eda="jlc-eprj3")
        if board.layer_id_to_name:
            self._layer_id_to_name = dict(board.layer_id_to_name)
        return board

    def _apply_lines(self, patch: AdditivePatch) -> int:
        """Bind the requested file and LINE ledger before the first mutation."""
        from eprjphys.adapters.jlc_eprj3 import load_jlc_board
        from eprjphys.patching.corridor import Scene
        from eprjphys.patching.line_edits import parse_routes

        key = patch.patch_id
        if key in self._line_undo:
            raise LcedaValidationError("LINE patch already applied")
        path = self._epcb2_path
        snap = capture_snapshot(path) if path and path.is_file() else None
        if snap:
            board = load_jlc_board(snap.path)
        elif self._session_id and not self._owns_session and self._line_readback:
            board = self._line_readback()
        else:
            raise LcedaValidationError("A PCB file or live geometry reader is required")
        Scene(board, params=patch.params).validate(parse_routes(patch))
        if board.layer_id_to_name:
            self._layer_id_to_name = dict(board.layer_id_to_name)

        sid = self._ensure_session()
        if self._owns_session:
            self._activate_batch_target(sid, snap)
        code, args = _build_patch_invoke_script(patch, self._layer_id_to_name)
        if snap:
            if compute_sha256(path.read_bytes()) != snap.sha256:
                raise LcedaValidationError("PCB changed before LINE edit")
            args["uuid"] = _pcb_uuid(snap)
        # Lost transport or a malformed receipt leaves the editor state
        # unknown. Never follow it with a second write or a global undo.
        self._line_uncertain = True
        reply = self._client.invoke(sid, f"patch:{patch.kind.value}", args=args, code=code)
        undo = undo_args(args, reply.value)
        self._line_undo[key] = (sid, dumps_canonical(patch), undo)
        self._line_uncertain = False
        if snap:
            self._snapshots[key] = snap
        try:
            repours = self._client.rebuild_copper_pours(sid) if self._auto_repour else 0
            if not self._client.save_document(sid):
                raise LcedaValidationError("LINE save failed")
            if snap:
                if path.suffix.lower() == ".epcb2" and not self._client.validate_format(path).ok:
                    raise LcedaValidationError("Invalid PCB after LINE save")
                require_lines(load_jlc_board(path), patch, edited=True)
                self._line_digest[key] = compute_sha256(path.read_bytes())
            else:
                require_lines(self._line_readback(), patch, edited=True)
            return repours
        except Exception:
            self._rollback_lines(patch)
            raise

    def _rollback_lines(self, patch: AdditivePatch) -> None:
        key = patch.patch_id
        if key not in self._line_undo:
            # Never undo an unrelated editor command, even on repeated recovery.
            return
        if key != next(reversed(self._line_undo)):
            raise LcedaValidationError("Rollback LINE patches in reverse order")
        sid, recorded, args = self._line_undo[key]
        if recorded != dumps_canonical(patch) or sid != self._session_id:
            raise LcedaValidationError("Stale LINE journal")
        snap = self._snapshots.get(key)
        digest = self._line_digest.get(key)
        if digest and compute_sha256(snap.path.read_bytes()) != digest:
            raise LcedaValidationError("PCB changed after LINE save; reconcile first")
        self._line_uncertain = True
        result = self._client.invoke(sid, "patch:reverse_lines", args=args, code=LINE_SCRIPT)
        require_inverse(args, result.value)
        if self._auto_repour:
            self._client.rebuild_copper_pours(sid)
        if not self._client.save_document(sid):
            raise LcedaValidationError("LINE recovery save failed")
        if snap:
            from eprjphys.adapters.jlc_eprj3 import load_jlc_board

            require_lines(load_jlc_board(snap.path), patch, edited=False)
            # The editor can re-serialize unrelated records on save. Restore the
            # initial bytes only on the verified, exclusive file-based path.
            if self._owns_session and not restore_snapshot(snap):
                raise LcedaValidationError("LINE snapshot checksum mismatch")
        else:
            require_lines(self._line_readback(), patch, edited=False)
        self._line_uncertain = False
        self._snapshots.pop(key, None)
        self._line_digest.pop(key, None)
        self._line_undo.pop(key)

    def _transactional_lines(self, patch: AdditivePatch) -> TransactionalPatchResult:
        """Compare whole DRC multisets, not error counts; prove recovery too."""
        result = TransactionalPatchResult(patch.patch_id, status="cli_error")
        applied = False
        try:
            if self._session_id is None:
                if not self._epcb2_path:
                    raise LcedaValidationError("A PCB file or an active session is required")
                self._activate_batch_target(
                    self._ensure_session(), capture_snapshot(self._epcb2_path)
                )
            before = self.run_drc()
            if not complete_drc(before):
                raise LcedaValidationError("Incomplete baseline DRC")
            result.baseline_drc_errors = before.error_count
            result.repour_count = self._apply_lines(patch)
            applied = True
            after = self.run_drc()
            result.after_drc_errors = after.error_count
            result.new_drc_issues = diff_drc_reports(before, after)
            if not complete_drc(after) or result.new_drc_issues:
                raise LcedaValidationError("New or incomplete LINE DRC result")
            result.status = "applied"
        except Exception as exc:
            result.message = sanitize_error_text(str(exc))
            result.validation_ok = False
            if self._line_uncertain:
                result.status = "uncertain"
            if applied:
                try:
                    self._rollback_lines(patch)
                    restored = self.run_drc()
                    if same_drc(before, restored):
                        result.status = "rolled_back"
                        result.rollback_verified = True
                    else:
                        result.message = "Restored DRC fingerprint mismatch"
                except Exception as undo_error:
                    result.message = sanitize_error_text(str(undo_error))
                if not result.rollback_verified:
                    self._line_uncertain = True
                    result.status = "uncertain"
        return result

    def apply_patch(self, patch: AdditivePatch) -> None:
        if widening_disabled(patch.kind):
            raise LcedaValidationError("Unsupported patch kind")
        if self._line_uncertain:
            raise LcedaValidationError("Reconcile the unverified LINE edit first")
        if is_line_plan(patch):
            self._apply_lines(patch)
            return
        snap: FileSnapshot | None = None
        if self._epcb2_path is not None and self._epcb2_path.is_file():
            snap = capture_snapshot(self._epcb2_path)
            self._snapshots[patch.patch_id] = snap

        invoked = False
        try:
            sid = self._ensure_session()
            code, args = _build_patch_invoke_script(patch, self._layer_id_to_name)
            self._client.invoke(sid, f"patch:{patch.kind.value}", args=args, code=code)
            invoked = True
            if self._auto_repour:
                self._client.rebuild_copper_pours(sid)
            self._client.save_document(sid)

            if self._epcb2_path is not None and self._epcb2_path.is_file():
                validation = self._client.validate_format(self._epcb2_path)
                if not validation.ok:
                    first = (
                        validation.problems[0].message if validation.problems else "schema error"
                    )
                    raise LcedaValidationError(
                        f"Post-patch format validate failed ({validation.error_count} errors): "
                        f"{first}"
                    )
        except Exception:
            popped = self._snapshots.pop(patch.patch_id, None) or snap
            if popped is not None:
                with contextlib.suppress(OSError):
                    restore_snapshot(popped)
            if invoked and self._session_id is not None:
                with contextlib.suppress(LcedaCliError):
                    self._client.invoke(
                        self._session_id,
                        LCEDA_API_METHODS["doc_undo_last_command_group"],
                        code="return await eda.pcb_Document.undoLastCommandGroup();",
                    )
            raise

    def rollback_patch(self, patch: AdditivePatch) -> None:
        if self._line_uncertain and patch.patch_id not in self._line_undo:
            raise LcedaValidationError("Reconcile the unverified LINE edit first")
        if is_line_plan(patch) or patch.patch_id in self._line_undo:
            self._rollback_lines(patch)
            return
        snap = self._snapshots.pop(patch.patch_id, None)
        if snap is not None:
            verified = restore_snapshot(snap)
            if not verified:
                raise LcedaCliCrashError(
                    f"SHA-256 verification failed while restoring snapshot for {snap.path}"
                )
        if self._session_id is not None:
            try:
                self._client.invoke(
                    self._session_id,
                    LCEDA_API_METHODS["doc_undo_last_command_group"],
                    code="return await eda.pcb_Document.undoLastCommandGroup();",
                )
            except LcedaCliError:
                # Disk snapshot rollback is authoritative if editor command undo fails.
                if snap is None:
                    raise

    def run_drc(self) -> DrcReport:
        sid = self._ensure_session()
        return self._client.run_detailed_drc(sid)

    def _activate_batch_target(self, sid, snapshot):
        """An opened project need not have an active document in headless mode."""
        from time import sleep

        uuid = _pcb_uuid(snapshot)
        code = """
const editor = eda.dmt_EditorControl;
const pcbs = await eda.dmt_Pcb.getAllPcbsInfo();
if (!pcbs || !pcbs.length) return false;
let uuid = __CLI__.args.uuid;
if (!uuid && pcbs.length===1) uuid=pcbs[0].uuid;
if (!uuid) throw new Error('Cannot identify the selected PCB document');
if (!pcbs.some(b=>b.uuid===uuid)) return false;
const tab = await editor.openDocument(uuid);
if (!await editor.waitForDocumentReady(tab || uuid,30000)) return false;
const active = await eda.dmt_Pcb.getCurrentPcbInfo();
return Boolean(active && active.uuid === uuid);
"""
        # CLI session creation can finish before the editor indexes its PCBs.
        # Only retry read-only activation, never a write or command-group commit.
        for delay in (0, 0.5, 1.5, 3):
            if delay:
                sleep(delay)
            response = self.client.invoke(sid, "stitch:activate", args={"uuid": uuid}, code=code)
            if response.value is True:
                return
        raise LcedaValidationError("The selected PCB document is not active")

    def apply_batch_patches_with_prune(
        self, patches, *, max_prune_rounds=3, allow_pour_splits=False
    ):
        """Keep each trial group open through detailed DRC. Save only the clean subset."""
        if self._line_uncertain:
            raise LcedaValidationError("Reconcile the unverified LINE edit first")
        pending = list(patches)
        if not pending:
            return {"status": "no_changes", "applied_ids": [], "pruned_ids": []}
        if not self._epcb2_path or not self._epcb2_path.is_file():
            raise ValueError("Batch write requires a snapshot of the target PCB file")
        if len({p.patch_id for p in pending}) != len(pending) or any(
            p.kind not in (PatchKind.ADD_STITCHING_VIA, PatchKind.ADD_PAD_VIA) for p in pending
        ):
            raise ValueError("Expected unique stitch and fanout patches")
        snapshot = capture_snapshot(self._epcb2_path)
        pruned, violations = [], []
        group = None
        committed = False
        sid = self._ensure_session()

        def finish(action):
            nonlocal group
            method = "eda.pcb_Document." + action + "CommandGroup"
            response = self.client.invoke(
                sid, method, args={"id": group}, code=f"return await {method}(__CLI__.args.id);"
            )
            if response.value is False:
                raise LcedaCliError(f"{action} failed")
            group = None

        def detailed():
            report = self.client.run_detailed_drc(sid)
            if any(i.rule == "INCOMPLETE_RESULT" for i in report.issues) or (
                not report.passed and not report.issues
            ):
                raise LcedaCliError("Incomplete DRC")
            return report

        try:
            if self._owns_session:
                self._activate_batch_target(sid, snapshot)
            baseline = detailed()
            for attempt in range(min(3, max(0, max_prune_rounds)) + 1):
                args = [_build_patch_invoke_script(p, self._layer_id_to_name)[1] for p in pending]
                # Keep large payloads in invoke's temporary --code-file, off the command line.
                code = (
                    _CREATE_VIA
                    + "const batch = "
                    + json.dumps(args, allow_nan=False)
                    + """;
const started = await eda.pcb_Document.beginCommandGroup("EprjPhys Stitch");
const groupId = started && typeof started === 'object' ? started.groupId : started;
if (groupId == null || groupId === false || groupId === '') throw new Error("No command group");
try {
  const missingStubs = [];
  for (let i=0; i<batch.length; i++) {
    try {
      await createVia(batch[i]);
    } catch (err) {
      if (err.message !== "Stub readback failed") throw err;
      missingStubs.push(i);
    }
  }
  return {groupId, missingStubs};
} catch(err) {
  await eda.pcb_Document.rollbackCommandGroup(groupId);
  throw err;
}
"""
                )
                response = self.client.invoke(sid, "patch:stitch_batch", code=code)
                group = response.value.get("groupId") if isinstance(response.value, dict) else None
                if group is None:
                    raise LcedaCliError("Missing batch command group")
                # LC EDA can return an object for a line that never becomes a
                # document primitive. Roll back even its successfully created
                # siblings before retrying the other, independent patches.
                missing = response.value.get("missingStubs")
                if missing:
                    finish("rollback")
                    ids = {pending[i].patch_id for i in missing}
                    if len(ids) >= len(pending) or attempt >= min(3, max_prune_rounds):
                        raise LcedaValidationError("Unconfirmed fanout lines")
                    pruned.extend(sorted(ids))
                    violations.extend(
                        dict(
                            rule="STUB_READBACK_FAILED",
                            x_mm=p.params["x_mm"],
                            y_mm=p.params["y_mm"],
                        )
                        for p in pending
                        if p.patch_id in ids
                    )
                    pending = [p for p in pending if p.patch_id not in ids]
                    continue
                self.client.rebuild_copper_pours(sid)
                after = detailed()
                errors = [
                    i for i in diff_drc_reports(baseline, after) if i.severity.lower() == "error"
                ]
                if not errors:
                    finish("commit")
                    committed = True
                    if not self.client.save_document(sid):
                        raise LcedaCliError("Document save failed")
                    if (
                        snapshot.path.suffix.lower() == ".epcb2"
                        and not self.client.validate_format(snapshot.path).ok
                    ):
                        raise LcedaValidationError("Post-save format validation failed")
                    if self._owns_session:
                        from eprjphys.adapters.jlc_eprj3 import load_jlc_board

                        reread = load_jlc_board(snapshot.path)
                        for p in pending:
                            xy = (p.params["x_mm"], p.params["y_mm"])
                            if not any(
                                v.net == p.net and math.dist(xy, (v.x_mm, v.y_mm)) < 0.01
                                for v in reread.vias
                            ):
                                raise LcedaValidationError("Saved PCB lacks a requested via")
                            if p.kind == PatchKind.ADD_PAD_VIA and not _saved_stub_is_connected(
                                reread, p
                            ):
                                raise LcedaValidationError("Saved PCB lacks a requested stub")
                    return dict(
                        status="applied",
                        applied_ids=[p.patch_id for p in pending],
                        pruned_ids=pruned,
                        new_errors=0,
                        rounds=attempt + 1,
                        violations=violations,
                    )
                finish("rollback")
                ids = {_culprit(i, pending) for i in errors}
                violations.extend(dict(rule=i.rule, x_mm=i.x_mm, y_mm=i.y_mm) for i in errors)
                if (None in ids and not allow_pour_splits) or attempt >= max_prune_rounds:
                    break
                ids.discard(None)
                if not ids or len(ids) == len(pending) or attempt >= 3:
                    break
                pruned.extend(sorted(ids))
                pending = [p for p in pending if p.patch_id not in ids]
            raise LcedaValidationError("New DRC violations remain")
        except Exception as exc:
            editor_rollback = True
            try:
                if group is not None:
                    finish("rollback")
                if committed:
                    result = self.client.invoke(
                        sid, LCEDA_API_METHODS["doc_undo_last_command_group"]
                    )
                    editor_rollback = result.value is not False
            except Exception:
                editor_rollback = False
            if self._owns_session:
                with contextlib.suppress(LcedaCliError):
                    self.close()
            verified = (
                snapshot.path.is_file()
                and compute_sha256(snapshot.path.read_bytes()) == snapshot.sha256
            )
            if not verified:
                verified = restore_snapshot(snapshot)
            return dict(
                status="rolled_back",
                applied_ids=[],
                pruned_ids=pruned,
                message=str(exc),
                violations=violations,
                rollback_verified=verified,
                editor_rollback=editor_rollback,
            )

    def apply_patch_transactionally(
        self,
        patch: AdditivePatch,
        *,
        dry_run: bool = False,
        patch_writer: Callable[[Path, AdditivePatch], None] | None = None,
    ) -> TransactionalPatchResult:
        """Full snapshot -> apply -> format validate -> repour -> native DRC -> rollback gate."""
        if widening_disabled(patch.kind):
            raise LcedaValidationError("Unsupported patch kind")
        if dry_run:
            return TransactionalPatchResult(
                patch_id=patch.patch_id,
                status="dry_run",
                message=f"Dry-run preview: {patch.kind.value} on {patch.net} ({patch.layer}).",
            )

        if self._line_uncertain:
            return TransactionalPatchResult(
                patch.patch_id, "uncertain", validation_ok=False,
                message="Reconcile the unverified LINE edit first",
            )
        if is_line_plan(patch):
            if patch_writer is not None:
                return TransactionalPatchResult(
                    patch.patch_id, "validation_failed", validation_ok=False,
                    message="A custom writer cannot supply native LINE receipts",
                )
            return self._transactional_lines(patch)
        snapshot: FileSnapshot | None = None
        sid: str | None = None
        invoked_editor = False

        def _restore_disk() -> tuple[bool, str | None]:
            if snapshot is None:
                return False, None
            try:
                verified = restore_snapshot(snapshot)
            except OSError as restore_exc:
                return (
                    False,
                    f"Disk snapshot restore failed ({type(restore_exc).__name__}): {restore_exc}",
                )
            if not verified:
                return False, "Disk snapshot SHA-256 verification mismatch after restore."
            return True, None

        def _best_effort_undo_or_abort(abort_session: bool = False) -> None:
            if sid is None:
                return
            if invoked_editor and patch_writer is None:
                with contextlib.suppress(LcedaCliError):
                    self._client.invoke(
                        sid,
                        LCEDA_API_METHODS["doc_undo_last_command_group"],
                        code="return await eda.pcb_Document.undoLastCommandGroup();",
                    )
            if abort_session and self._owns_session:
                with contextlib.suppress(LcedaCliError):
                    self._client.abort_session(sid)
                self._session_id = None
                self._owns_session = False

        def _with_restore_note(base_msg: str, restore_err: str | None) -> str:
            return f"{base_msg} [{restore_err}]" if restore_err else base_msg

        try:
            if self._epcb2_path is not None and self._epcb2_path.is_file():
                snapshot = capture_snapshot(self._epcb2_path)

            sid = self._ensure_session()
            baseline = self._client.run_detailed_drc(sid)

            if patch_writer is not None:
                if self._epcb2_path is None:
                    raise ValueError("epcb2_path is required when patch_writer is supplied.")
                patch_writer(self._epcb2_path, patch)
            else:
                code, args = _build_patch_invoke_script(patch, self._layer_id_to_name)
                self._client.invoke(sid, f"patch:{patch.kind.value}", args=args, code=code)
                invoked_editor = True
                self._client.save_document(sid)

            if self._epcb2_path is not None and self._epcb2_path.is_file():
                val = self._client.validate_format(self._epcb2_path)
                if not val.ok:
                    _best_effort_undo_or_abort()
                    restored, restore_err = _restore_disk()
                    first = val.problems[0].message if val.problems else "format validation error"
                    return TransactionalPatchResult(
                        patch_id=patch.patch_id,
                        status="validation_failed",
                        validation_ok=False,
                        baseline_drc_errors=baseline.error_count,
                        after_drc_errors=baseline.error_count,
                        rollback_verified=restored,
                        message=_with_restore_note(
                            f"Format validation failed ({val.error_count} errors): {first}",
                            restore_err,
                        ),
                    )

            repour_count = 0
            if self._auto_repour:
                repour_count = self._client.rebuild_copper_pours(sid)

            after = self._client.run_detailed_drc(sid)
            new_issues = diff_drc_reports(baseline, after)
            new_errors = [item for item in new_issues if item.severity.lower() == "error"]

            if new_errors or (baseline.passed and not after.passed):
                _best_effort_undo_or_abort()
                restored, restore_err = _restore_disk()
                return TransactionalPatchResult(
                    patch_id=patch.patch_id,
                    status="rolled_back",
                    validation_ok=True,
                    repour_count=repour_count,
                    baseline_drc_errors=baseline.error_count,
                    after_drc_errors=after.error_count,
                    new_drc_issues=new_errors or new_issues,
                    rollback_verified=restored,
                    message=_with_restore_note(patch.fallback_advice, restore_err),
                )

            self._client.save_document(sid)
            return TransactionalPatchResult(
                patch_id=patch.patch_id,
                status="applied",
                validation_ok=True,
                repour_count=repour_count,
                baseline_drc_errors=baseline.error_count,
                after_drc_errors=after.error_count,
                new_drc_issues=[],
                rollback_verified=False,
                message=f"Applied {patch.kind.value} cleanly with 0 new DRC errors.",
            )

        except Exception as exc:
            _best_effort_undo_or_abort(abort_session=isinstance(exc, LcedaCliTimeoutError))
            restored, restore_err = _restore_disk()
            return TransactionalPatchResult(
                patch_id=patch.patch_id,
                status="cli_error",
                validation_ok=False,
                rollback_verified=restored,
                message=_with_restore_note(
                    f"{type(exc).__name__}: {sanitize_error_text(str(exc))}",
                    sanitize_error_text(restore_err) if restore_err else None,
                ),
            )
