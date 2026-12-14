"""Shared service for parsed HTTP entries and read-only local files."""

from pathlib import Path

from eprjphys.adapters import load_board
from eprjphys.core.intent import draft_power_intent_from_board, load_power_intent
from eprjphys.core.watermark import build_payload, seal_structured_dict
from eprjphys.patching.generator import signal_patches
from eprjphys.pipeline import run_layout_audit
from eprjphys.solvers.board_studies import run_study, study_board


def study_payload(board, intent, action, config, surface):
    result = run_study(board, intent, action, config, surface=surface)
    cfg = config or {}
    if action == "readiness" and cfg.get("category", "all") in {"all", "power"}:
        result["layout_audit"] = run_layout_audit(
            study_board(board, intent, cfg), intent, top_n=cfg.get("top_n", 20)
        )
    if action in {"xtalk", "fabband"}:
        result["suggested_patches"] = signal_patches(board, result)
    return seal_structured_dict(
        {"ok": True, "board": board.name, "study": action, **result}, build_payload(surface=surface)
    )


def file_study(path, *, action, config=None, intent_path=None, surface="mcp"):
    path = Path(path)
    board = load_board(path)
    folder = path if path.is_dir() else path.parent
    source = Path(intent_path) if intent_path else folder / "power-intent.yaml"
    intent = (
        load_power_intent(source)
        if intent_path or source.is_file()
        else draft_power_intent_from_board(board)
    )
    return study_payload(board, intent, action, config or {}, surface)
