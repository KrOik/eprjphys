"""EDA adapter protocols, JLC EDA Pro (.eprj3 / .epro2 / lceda-pro) and KiCad bindings."""

from __future__ import annotations

from pathlib import Path

from eprjphys.adapters.base import BoardAdapter, DrcIssue, DrcReport
from eprjphys.adapters.jlc_eprj3 import (
    MIN_LCEDA_VERSION,
    LcedaCliStatus,
    inspect_lceda_cli,
    load_jlc_board,
    parse_version_tuple,
)
from eprjphys.adapters.kicad_pcb import KicadBoardAdapter, load_kicad_board
from eprjphys.adapters.lceda_cli import (
    LCEDA_API_METHODS,
    LCEDA_TESTED_VERSION,
    FileSnapshot,
    FormatProblem,
    FormatValidationResult,
    LcedaCliAdapter,
    LcedaCliClient,
    LcedaCliCrashError,
    LcedaCliError,
    LcedaCliTimeoutError,
    LcedaResponse,
    LcedaValidationError,
    SessionInfo,
    TransactionalPatchResult,
    capture_snapshot,
    compute_sha256,
    diff_drc_reports,
    drc_issue_identity,
    restore_snapshot,
)
from eprjphys.core.ir import BoardGeometry

_KICAD_SUFFIXES: frozenset[str] = frozenset({".kicad_pcb", ".kicad_pro"})


def load_board(path: Path | str) -> BoardGeometry:
    """Load any supported board file into canonical `BoardGeometry`.

    Routes `.kicad_pcb` / `.kicad_pro` files (and directories that contain a
    `.kicad_pcb` but no JLC board) to the KiCad adapter, everything else
    (`.eprj3` dirs, `.epcb2`, `.epru`, `.epro2`, `.zip`) to the JLC EDA parser.
    """
    target = Path(path)
    if target.suffix.lower() in _KICAD_SUFFIXES:
        return load_kicad_board(target)
    if target.is_dir() and any(target.glob("*.kicad_pcb")):
        has_jlc = any(target.rglob("*.epcb2")) or any(target.rglob("*.epru"))
        if not has_jlc:
            return load_kicad_board(target)
    return load_jlc_board(target)


__all__ = [
    "BoardAdapter",
    "DrcIssue",
    "DrcReport",
    "FileSnapshot",
    "FormatProblem",
    "FormatValidationResult",
    "KicadBoardAdapter",
    "LCEDA_API_METHODS",
    "LCEDA_TESTED_VERSION",
    "LcedaCliAdapter",
    "LcedaCliClient",
    "LcedaCliCrashError",
    "LcedaCliError",
    "LcedaCliStatus",
    "LcedaCliTimeoutError",
    "LcedaResponse",
    "LcedaValidationError",
    "MIN_LCEDA_VERSION",
    "SessionInfo",
    "TransactionalPatchResult",
    "capture_snapshot",
    "compute_sha256",
    "diff_drc_reports",
    "drc_issue_identity",
    "inspect_lceda_cli",
    "load_board",
    "load_jlc_board",
    "load_kicad_board",
    "parse_version_tuple",
    "restore_snapshot",
]
