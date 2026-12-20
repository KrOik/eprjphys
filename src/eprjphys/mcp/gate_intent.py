"""Resolve inline signoff settings or snapshot a complete power-intent file."""

from pathlib import Path, PureWindowsPath
from typing import Any

import yaml
from pydantic import ValidationError

from eprjphys.mcp.schemas.gate_inputs import FullIntent, GateIntent
from eprjphys.vcs.archive import read_board_bytes


def resolve_gate_intent(
    intent: GateIntent | None, intent_path: str | None
) -> dict[str, Any] | None:
    if intent_path is None:
        return intent.model_dump(mode="json", exclude_none=True) if intent is not None else None
    if intent is not None:
        raise ValueError("Choose either intent or intent_path.")
    path = Path(intent_path)
    if (
        PureWindowsPath(intent_path).drive.startswith("\\\\")
        or "://" in intent_path
        or intent_path.lower().startswith("file:")
    ):
        raise ValueError("intent_path must be a local YAML file.")
    if path.suffix.lower() not in {".yaml", ".yml"}:
        raise ValueError("intent_path must point to a .yaml or .yml power intent.")
    try:
        raw = yaml.safe_load(read_board_bytes(path))
    except OSError as exc:
        raise ValueError(f"Cannot read power intent at {path}: {exc.strerror}") from exc
    except yaml.YAMLError as exc:
        raise ValueError("Invalid power intent YAML.") from exc
    if not isinstance(raw, dict) or not raw:
        raise ValueError("Expected a power intent mapping in intent_path.")
    try:
        validated = FullIntent.model_validate(raw)
    except ValidationError as exc:
        invalid = exc.errors(include_input=False)[0]
        key = ".".join(str(part) for part in invalid["loc"])
        raise ValueError(f"Invalid power intent field {key}: {invalid['msg']}") from exc
    return validated.model_dump(mode="json", by_alias=True, exclude_none=True)
