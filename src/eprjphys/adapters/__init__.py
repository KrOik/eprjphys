"""EDA adapter protocols and JLC EDA Pro (.eprj3 / .epro2 / lceda-pro) bindings."""

from __future__ import annotations

from eprjphys.adapters.base import BoardAdapter, DrcIssue, DrcReport
from eprjphys.adapters.jlc_eprj3 import (
    MIN_LCEDA_VERSION,
    LcedaCliStatus,
    inspect_lceda_cli,
    load_jlc_board,
    parse_version_tuple,
)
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

__all__ = [
    "BoardAdapter",
    "DrcIssue",
    "DrcReport",
    "FileSnapshot",
    "FormatProblem",
    "FormatValidationResult",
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
    "load_jlc_board",
    "parse_version_tuple",
    "restore_snapshot",
]
