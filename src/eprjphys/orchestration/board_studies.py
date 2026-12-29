"""Shared service for parsed HTTP entries and read-only local files."""

from pathlib import Path

from eprjphys.adapters import load_board
from eprjphys.core.intent import draft_power_intent_from_board, load_power_intent
from eprjphys.core.payload import canonical_digest
from eprjphys.core.performance_mode import current_performance_budget
from eprjphys.core.watermark import build_payload, seal_structured_dict
from eprjphys.patching.generator import signal_patches
from eprjphys.pipeline import (
    compute_geometry_hash,
    layout_cache_inputs,
    run_layout_audit,
    solver_cache_inputs,
)
from eprjphys.result_cache import DEFAULT_CACHE_DIR, ResultCachePool
from eprjphys.solvers.board_studies import run_study, study_board
from eprjphys.solvers.progressive_hooks import check_solver_cancelled


def _includes_layout(action, cfg):
    # The extension's parameter checklist consumes no layout findings. Keep
    # the combined report for existing API, CLI and MCP callers by default.
    return (
        action == "readiness"
        and cfg.get("category", "all") in {"all", "power"}
        and cfg.get("include_layout") is not False
    )


class BoardStudyCache(ResultCachePool):
    """Cache complete SI/PDN studies, not request or response metadata."""

    def __init__(self):
        super().__init__("board_study", schema_version=2)

    def key(self, geometry_hash, board, intent, action, config, surface):
        budget = current_performance_budget()
        # Without a nested config the bridge passes its request envelope.
        # Tokens and refresh directives do not affect the numerical result.
        cfg = {k: v for k, v in config.items() if k not in {"board_token", "force_refresh"}}
        inputs = solver_cache_inputs(board)
        if _includes_layout(action, cfg) or action in {"exposure", "hazards", "tradeoff"}:
            inputs["layout"] = layout_cache_inputs(board)
        # compute_geometry_hash deliberately excludes the BOM, variants,
        # manufacturing rules, and assumptions that can affect readiness.
        return canonical_digest(
            {
                "schema": self.schema_version,
                "geometry_hash": geometry_hash,
                "action": action,
                "intent": intent,
                "config": cfg,
                "surface": surface,
                "perf_mode": (budget.ratio, budget.cpu_threads) if budget else None,
                "board_inputs": inputs,
                "variants": board.variants,
                "parse_warnings": board.parse_warnings,
            },
            length=64,
        )


_BOARD_STUDY_CACHE = BoardStudyCache()


def clear_board_study_cache(geometry_hash=None, *, cache_dir=DEFAULT_CACHE_DIR):
    """Invalidate this vault's study results in memory and on disk."""
    return _BOARD_STUDY_CACHE.invalidate(geometry_hash, cache_dir=cache_dir)


def study_payload(
    board,
    intent,
    action,
    config,
    surface,
    *,
    force_refresh=False,
    cache_dir=DEFAULT_CACHE_DIR,
    ttl_seconds=None,
    schedule=None,
    project=None,
    geometry_hash=None,
):
    cfg = config or {}
    if not isinstance(cfg, dict):
        raise ValueError("Supply a configuration object")
    geometry_hash = geometry_hash or compute_geometry_hash(board)
    cache_key = _BOARD_STUDY_CACHE.key(geometry_hash, board, intent, action, cfg, surface)

    def solve():
        result = run_study(board, intent, action, cfg, surface=surface)
        if _includes_layout(action, cfg):
            result["layout_audit"] = run_layout_audit(
                study_board(board, intent, cfg), intent, top_n=cfg.get("top_n", 20)
            )
        if action in {"xtalk", "fabband"}:
            result["suggested_patches"] = signal_patches(board, result)
        check_solver_cancelled()
        return result

    def resolve():
        # Recheck after queueing in case another request filled this key.
        return _BOARD_STUDY_CACHE.get_or_compute(
            cache_key,
            geometry_hash,
            solve,
            force_refresh=force_refresh,
            cache_dir=cache_dir,
            ttl_seconds=ttl_seconds,
        )

    result = None
    if schedule is not None and not force_refresh:
        result, source = _BOARD_STUDY_CACHE.peek(
            cache_key, cache_dir=cache_dir, ttl_seconds=ttl_seconds
        )
    if result is None:
        if schedule is None:
            result, source = resolve()
        else:
            result, source = schedule(resolve, None if force_refresh else cache_key)
    if project is not None:
        result = project(result)
    return seal_structured_dict(
        {
            "ok": True,
            "board": board.name,
            "study": action,
            **result,
            "cache": {"hit": source != "computed", "source": source},
        },
        build_payload(surface=surface),
    )


def file_study(
    path,
    *,
    action,
    config=None,
    intent_path=None,
    surface="mcp",
    force_refresh=False,
    cache_dir=DEFAULT_CACHE_DIR,
    ttl_seconds=None,
):
    path = Path(path)
    board = load_board(path)
    folder = path if path.is_dir() else path.parent
    source = Path(intent_path) if intent_path else folder / "power-intent.yaml"
    intent = (
        load_power_intent(source)
        if intent_path or source.is_file()
        else draft_power_intent_from_board(board)
    )
    return study_payload(
        board,
        intent,
        action,
        config or {},
        surface,
        force_refresh=force_refresh,
        cache_dir=cache_dir,
        ttl_seconds=ttl_seconds,
    )
