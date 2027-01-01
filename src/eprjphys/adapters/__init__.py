"""EDA adapter protocols, JLC EDA Pro (.eprj3 / .epro2 / lceda-pro) and KiCad bindings."""

from __future__ import annotations

from pathlib import Path

from eprjphys.adapters.base import BoardAdapter, DrcIssue, DrcReport
from eprjphys.adapters.ipc2581 import Ipc2581BoardAdapter, load_ipc2581_board
from eprjphys.adapters.jlc_eprj3 import (
    MIN_LCEDA_VERSION,
    LcedaCliStatus,
    _is_jlc_zip_file,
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
from eprjphys.adapters.odbpp import OdbppBoardAdapter, load_odbpp_board
from eprjphys.core.ir import BoardGeometry
from eprjphys.formats.ipc2581 import IPC2581_SUFFIXES, is_ipc2581_file
from eprjphys.formats.odbpp import is_odbpp_directory, is_odbpp_tar, is_odbpp_zip

_KICAD_SUFFIXES: frozenset[str] = frozenset({".kicad_pcb", ".kicad_pro"})


def load_board(path: Path | str, *, pcb_index: int | None = None) -> BoardGeometry:
    """Load any supported board file into canonical `BoardGeometry`.

    Routes IPC-2581 (`.xml`, `.cvg`), ODB++ (`.tgz`, `.tar.gz`, ODB++ `.zip`,
    or directory), and KiCad (`.kicad_pcb`, `.kicad_pro`) files/directories to
    their dedicated read-only adapters before falling back to the JLC EDA
    parser (`.eprj3`, `.epcb2`, `.epru`, `.epro2`, JLC `.zip`).
    When `pcb_index` (1-based) is provided, selects that specific PCB document
    and raises `ValueError` if out of range.
    """
    target = Path(path)
    if pcb_index is not None:
        if not target.exists():
            raise FileNotFoundError(f"Board path does not exist: {target}")
        if target.is_file() and target.suffix.lower() == ".eprj3" and not _is_jlc_zip_file(target):
            target = target.parent
        from .pcb_documents import load_document, pcb_documents

        docs = pcb_documents(target)
        if type(pcb_index) is not int or not 1 <= pcb_index <= len(docs):
            raise ValueError("Invalid pcb_index. Use board neighborhood with view=boards.")
        source = docs[pcb_index - 1]
        board = load_document(target, source)
        if (
            not source.kicad
            and not source.format_kind
            and board.components
            and (target.is_dir() or target.suffix.lower() in {".epro2", ".eprj3", ".zip", ".epru"})
        ):
            from .jlc_schematic import enrich_component_fields

            enrich_component_fields(board, target)
        return board

    if target.suffix.lower() in IPC2581_SUFFIXES:
        if not target.exists():
            raise FileNotFoundError(f"Board path does not exist: {target}")
        return load_ipc2581_board(target)
    if is_ipc2581_file(target):
        return load_ipc2581_board(target)
    if is_odbpp_tar(target) or is_odbpp_zip(target) or is_odbpp_directory(target):
        return load_odbpp_board(target)
    if target.suffix.lower() in _KICAD_SUFFIXES:
        return load_kicad_board(target)
    if target.is_dir() and any(target.glob("*.kicad_pcb")):
        has_jlc = any(target.rglob("*.epcb2")) or any(target.rglob("*.epru"))
        if not has_jlc:
            return load_kicad_board(target)
    board = load_jlc_board(target)
    if target.is_file() and target.suffix.lower() == ".eprj3" and not _is_jlc_zip_file(target):
        target = target.parent
    if board.components and (
        target.is_dir() or target.suffix.lower() in {".epro2", ".eprj3", ".zip", ".epru"}
    ):
        from .jlc_schematic import enrich_component_fields

        enrich_component_fields(board, target)
    return board


__all__ = [
    "BoardAdapter",
    "DrcIssue",
    "DrcReport",
    "FileSnapshot",
    "FormatProblem",
    "FormatValidationResult",
    "Ipc2581BoardAdapter",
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
    "OdbppBoardAdapter",
    "SessionInfo",
    "TransactionalPatchResult",
    "capture_snapshot",
    "compute_sha256",
    "diff_drc_reports",
    "drc_issue_identity",
    "inspect_lceda_cli",
    "load_board",
    "load_ipc2581_board",
    "load_jlc_board",
    "load_kicad_board",
    "load_odbpp_board",
    "parse_version_tuple",
    "restore_snapshot",
]
