"""Executable discovery, snapshot I/O, JSON envelope and DRC payload parsing for `lceda-pro`."""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import sys
import tempfile
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from eprjphys.adapters.base import DrcIssue, DrcReport
from eprjphys.adapters.lceda_cli_types import (
    ISOLATED_CWD_DIRNAME,
    LCEDA_CLI_ENV_VARS,
    FileSnapshot,
    LcedaCliCrashError,
    LcedaResponse,
)
from eprjphys.core.payload import PREC_DRC_MM, drc_issue_sort_key, quantize_float
from eprjphys.core.units import MIL_TO_MM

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
_TOP_LAYER_ALIASES: frozenset[str] = frozenset({"top", "toplayer", "fcu", "l1"})
_BOTTOM_LAYER_ALIASES: frozenset[str] = frozenset({"bottom", "bottomlayer", "bcu"})
_LAYER_NORM_RE = re.compile(r"[\s_\-.]+")
_INNER_LAYER_RE = re.compile(r"inner\s*_?(\d+)")
_KICAD_INNER_RE = re.compile(r"in(\d+)\.cu")
_JSON_DECODER = json.JSONDecoder()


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

    parsed: Any = None
    # Scan from the first '{' or last '\n{' in case warnings precede the JSON payload.
    for start_idx in (text.find("{"), text.rfind("\n{")):
        if start_idx < 0:
            continue
        candidate = text[start_idx:].lstrip()
        try:
            obj, _ = _JSON_DECODER.raw_decode(candidate)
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
    return _LAYER_NORM_RE.sub("", name.strip().lower())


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
    match = _INNER_LAYER_RE.search(low) or _KICAD_INNER_RE.fullmatch(low)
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


__all__ = [
    "_is_cold_bridge_error",
    "_is_doctor_connected",
    "_layer_id_from_name",
    "_mm_to_mil",
    "_normalize_layer_label",
    "_parse_drc_result_payload",
    "_parse_json_envelope",
    "_standard_lceda_install_candidates",
    "capture_snapshot",
    "compute_sha256",
    "get_isolated_lceda_cwd",
    "resolve_lceda_cli_executable",
    "restore_snapshot",
]
