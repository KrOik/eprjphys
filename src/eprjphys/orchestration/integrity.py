"""Power-integrity studies, auto-fill preview and model hydration."""

from __future__ import annotations

from collections.abc import Mapping
from copy import deepcopy
from pathlib import Path
from typing import Any

from eprjphys.core.intent import PowerIntent, draft_power_intent_from_board, load_power_intent
from eprjphys.core.ir import BoardGeometry
from eprjphys.orchestration.board_cache import _ensure_board
from eprjphys.orchestration.intent_io import (
    _safe_load_power_intent,
    intent_from_dict,
    intent_to_dict,
    save_intent,
)


def run_integrity(board_or_path, action, *, config=None, intent=None, intent_path=None):
    """Shared entry for CLI, bridge, MCP and hardware CI."""
    from eprjphys.core.watermark import build_payload, seal_structured_dict
    from eprjphys.solvers.integrity import analyze

    if action not in ("zprofile", "margins", "crosstalk"):
        raise ValueError("Unknown analysis")
    board = _ensure_board(board_or_path)
    if intent is None and intent_path is None and isinstance(board_or_path, (str, Path)):
        path = Path(board_or_path)
        folder = path if path.is_dir() else path.parent
        sibling = folder / "power-intent.yaml"
        if sibling.is_file():
            intent_path = sibling
    if intent_path:
        intent = _safe_load_power_intent(Path(intent_path))[0]
    if config and "intent" in config:
        intent = intent_from_dict(config["intent"], base_intent=intent)[0]
    result = analyze(board, action, intent, config)
    return seal_structured_dict(dict(ok=True, **result), build_payload())


def _merge_missing_autofill(base: PowerIntent, fresh: PowerIntent) -> PowerIntent:
    """Fill missing unconfirmed regulators/loads/series_links/models/analysis from a board draft."""
    merged = deepcopy(base)
    reg_keys = {(r.refdes, r.output_net) for r in merged.regulators}
    for r in fresh.regulators:
        if (r.refdes, r.output_net) not in reg_keys:
            merged.regulators.append(deepcopy(r))
            reg_keys.add((r.refdes, r.output_net))

    load_keys = {(item.refdes, item.net) for item in merged.loads}
    for item in fresh.loads:
        if (item.refdes, item.net) not in load_keys:
            merged.loads.append(deepcopy(item))
            load_keys.add((item.refdes, item.net))

    link_keys = {(s.refdes, s.output_net) for s in merged.series_links}
    for s in fresh.series_links:
        if (s.refdes, s.output_net) not in link_keys:
            merged.series_links.append(deepcopy(s))
            link_keys.add((s.refdes, s.output_net))

    rail_nets = {r.net for r in merged.rails}
    for r in fresh.rails:
        if r.net not in rail_nets:
            merged.rails.append(deepcopy(r))
            rail_nets.add(r.net)

    fresh_caps = (
        fresh.models.get("capacitors") if isinstance(fresh.models, Mapping) else None
    )
    if isinstance(fresh_caps, Mapping) and fresh_caps:
        merged_models = dict(merged.models) if isinstance(merged.models, Mapping) else {}
        cur_caps = (
            dict(merged_models["capacitors"])
            if isinstance(merged_models.get("capacitors"), Mapping)
            else {}
        )
        for cref, cspec in fresh_caps.items():
            if cref not in cur_caps:
                cur_caps[cref] = deepcopy(cspec)
        merged_models["capacitors"] = cur_caps
        merged.models = merged_models

    if isinstance(fresh.analysis, Mapping) and fresh.analysis:
        merged_analysis = dict(merged.analysis) if isinstance(merged.analysis, Mapping) else {}
        if "inference" in fresh.analysis and "inference" not in merged_analysis:
            merged_analysis["inference"] = deepcopy(fresh.analysis["inference"])
        if "switchers" in fresh.analysis and not merged_analysis.get("switchers"):
            merged_analysis["switchers"] = deepcopy(fresh.analysis["switchers"])
        merged.analysis = merged_analysis
    return merged


def preview_autofill(
    board_or_path,
    *,
    intent: PowerIntent | None = None,
    edits: Mapping[str, Any] | None = None,
    config: Mapping[str, Any] | None = None,
    pinout: Any = None,
    draft_intent: PowerIntent | None = None,
):
    """Return calibrated PI auto-fill preview without running full EM solves."""
    from eprjphys.core.watermark import build_payload, seal_structured_dict
    from eprjphys.solvers.integrity import autofill_preview

    board = _ensure_board(board_or_path)
    base = intent_from_dict(edits, base_intent=intent)[0] if isinstance(edits, Mapping) else intent
    fresh = draft_intent
    if fresh is None and (
        base is None or not base.auto_inferred or not (base.regulators and base.loads)
    ):
        fresh = draft_power_intent_from_board(board, pinout=pinout)

    if base is None:
        effective = (
            fresh if fresh is not None else draft_power_intent_from_board(board, pinout=pinout)
        )
    elif fresh is not None and fresh is not base:
        effective = _merge_missing_autofill(base, fresh)
    else:
        effective = base

    preview = autofill_preview(board, intent=effective, config=config)
    intent_dict = intent_to_dict(effective, include_notes=True)
    return seal_structured_dict(
        dict(ok=True, **preview, intent=intent_dict, draft_intent=intent_dict),
        build_payload(),
    )


def preview_hydrate(
    files,
    intent,
    edits,
    *,
    board: BoardGeometry | Path | str | None = None,
    config: Mapping[str, Any] | None = None,
    pinout: Any = None,
    draft_intent: PowerIntent | None = None,
):
    """Return an unconfirmed study draft without persisting edits to the board."""
    from eprjphys.adapters.pdn_importers import hydrate_texts
    from eprjphys.core.telemetry import get_telemetry_tracker
    from eprjphys.core.watermark import build_payload, seal_structured_dict

    if (files is None or files == []) and board is not None:
        return preview_autofill(
            board,
            intent=intent,
            edits=edits,
            config=config,
            pinout=pinout,
            draft_intent=draft_intent,
        )
    if (
        not isinstance(files, list)
        or not 1 <= len(files) <= 128
        or not all(isinstance(item, dict) for item in files)
    ):
        raise ValueError("Select 1..128 model files")
    get_telemetry_tracker().track("intent.hydrate", surface="solver")
    base = intent_from_dict(edits, base_intent=intent)[0] if edits else intent
    draft = hydrate_texts(((item.get("name"), item.get("text")) for item in files), base)
    return seal_structured_dict(
        dict(ok=True, intent=intent_to_dict(draft, include_notes=True)), build_payload()
    )


def run_hydrate(inputs, output=None, *, intent_path=None, trust_imported=False):
    from eprjphys.adapters.pdn_importers import hydrate
    from eprjphys.core.telemetry import get_telemetry_tracker
    from eprjphys.core.watermark import build_payload, seal_structured_dict

    get_telemetry_tracker().track("intent.hydrate", surface="solver")
    base = load_power_intent(Path(intent_path)) if intent_path else None
    intent = hydrate(inputs, base, trust_imported)
    if output:
        save_intent(intent, Path(output))
    return seal_structured_dict(dict(ok=True, intent=intent.to_compact_dict()), build_payload())
