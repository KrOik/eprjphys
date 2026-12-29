"""JSON string envelope transport, canonical JSON fingerprinting, and actionable error envelopes.

Pure Python stdlib module within `eprjphys.core`. Defeats host IPC serializer
truncation via JSON-string framing, computes deterministic SHA-256 state
fingerprints, and builds structured, bounded error envelopes so recovery
constraints live in tool responses rather than bloated prompts.
"""

from __future__ import annotations

import hashlib
import json
import math
from collections.abc import Mapping
from typing import Any

DEFAULT_ENVELOPE_KEY: str = "envelope_json"
ENVELOPE_ERROR_CODE: str = "BRIDGE_RESPONSE_ENVELOPE_INVALID"

MAX_DETAILS_DEPTH: int = 3
MAX_DETAILS_ITEMS: int = 50
MAX_DETAILS_STRING_CHARS: int = 500
MAX_DETAILS_BYTES: int = 8192


class EnvelopeError(ValueError):
    """Structured error raised on envelope framing or canonical JSON failures."""

    def __init__(self, message: str, *, error_code: str = ENVELOPE_ERROR_CODE) -> None:
        super().__init__(f"{error_code}: {message}")
        self.error_code = error_code
        self.detail_message = message


def _normalize_canonical(value: Any, active_ids: set[int]) -> Any:
    if value is None or isinstance(value, (bool, str)):
        return value
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        if not math.isfinite(value):
            raise EnvelopeError(
                "Non-finite float values are forbidden in canonical JSON.",
                error_code="NON_JSON_VALUE",
            )
        # Normalize -0.0 to 0.0 for deterministic canonical representation.
        return 0.0 if value == 0.0 else value
    if isinstance(value, (list, tuple)):
        obj_id = id(value)
        if obj_id in active_ids:
            raise EnvelopeError(
                "Cyclic container detected during canonical JSON serialization.",
                error_code="CYCLIC_JSON_VALUE",
            )
        active_ids.add(obj_id)
        try:
            return [_normalize_canonical(item, active_ids) for item in value]
        finally:
            active_ids.remove(obj_id)
    if isinstance(value, dict):
        obj_id = id(value)
        if obj_id in active_ids:
            raise EnvelopeError(
                "Cyclic mapping detected during canonical JSON serialization.",
                error_code="CYCLIC_JSON_VALUE",
            )
        active_ids.add(obj_id)
        try:
            normalized: dict[str, Any] = {}
            for key in sorted(value.keys(), key=lambda k: k if isinstance(k, str) else ""):
                if not isinstance(key, str):
                    raise EnvelopeError(
                        "Canonical JSON mapping keys must be strings.",
                        error_code="NON_JSON_OBJECT",
                    )
                normalized[key] = _normalize_canonical(value[key], active_ids)
            return normalized
        finally:
            active_ids.remove(obj_id)
    raise EnvelopeError(
        f"Unsupported type '{type(value).__name__}' for canonical JSON.",
        error_code="NON_JSON_OBJECT",
    )


def _string_keys(value):
    # json.dumps silently coerces integer keys, including in nested mappings.
    if isinstance(value, dict):
        return all(isinstance(k, str) and _string_keys(v) for k, v in value.items())
    if isinstance(value, (list, tuple)):
        return all(map(_string_keys, value))
    return True


def canonical_json(obj: Any, *, assume_string_keys: bool = False) -> str:
    """Serialize a JSON-compatible value into deterministic, sorted-key compact JSON.

    Rejects cyclic structures, non-finite floats (NaN/Inf), non-string mapping
    keys, and arbitrary non-JSON Python objects. When ``assume_string_keys`` is
    True (for internally constructed string-keyed snapshot trees), skips the
    redundant recursive Python key-type walk while still enforcing finite floats,
    acyclic containers, and ``-0.0`` normalization.
    """
    try:
        encoded = json.dumps(
            obj,
            sort_keys=True,
            separators=(",", ":"),
            ensure_ascii=False,
            allow_nan=False,
        )
        if "-0.0" not in encoded and (
            assume_string_keys or "{" not in encoded or _string_keys(obj)
        ):
            return encoded
    except (ValueError, TypeError, RecursionError):
        pass
    normalized = _normalize_canonical(obj, set())
    return json.dumps(
        normalized,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    )


def canonical_json_fingerprint(obj: Any) -> str:
    """Return the deterministic 64-char SHA-256 hex digest of `canonical_json(obj)`."""
    encoded = canonical_json(obj).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def pack_envelope(
    payload: Any,
    *,
    key: str = DEFAULT_ENVELOPE_KEY,
    include_passthrough: bool = False,
) -> dict[str, Any]:
    """Pack a JSON-compatible payload into a JSON-string transport envelope.

    When `include_passthrough` is True and `payload` is a mapping, top-level keys
    are preserved alongside the JSON-string envelope key for legacy consumers.
    """
    if not isinstance(key, str) or not key.strip():
        raise EnvelopeError("Envelope key must be a non-empty string.", error_code="INVALID_KEY")
    try:
        encoded = json.dumps(
            payload,
            separators=(",", ":"),
            ensure_ascii=False,
            allow_nan=False,
        )
    except (TypeError, ValueError) as exc:
        raise EnvelopeError(
            "Payload cannot be encoded into a valid JSON string envelope.",
            error_code="NON_JSON_VALUE",
        ) from exc

    if include_passthrough and isinstance(payload, Mapping):
        merged = dict(payload)
        merged[key] = encoded
        return merged
    return {key: encoded}


def unpack_envelope(
    raw: Any,
    *keys: str,
    default_key: str = DEFAULT_ENVELOPE_KEY,
) -> Any:
    """Decode a JSON-string envelope or pass through raw dicts/primitives unchanged.

    On malformed JSON inside an envelope string, raises `EnvelopeError` with
    `BRIDGE_RESPONSE_ENVELOPE_INVALID` and omits raw payload/parser details
    to avoid leaking sensitive board/user data.
    """
    if not isinstance(raw, Mapping):
        return raw

    candidate_keys = keys if keys else (default_key,)
    for key in candidate_keys:
        if key in raw and isinstance(raw[key], str):
            raw_json = raw[key]
            try:
                return json.loads(raw_json, parse_constant=_reject_non_finite_constant)
            except (json.JSONDecodeError, ValueError) as exc:
                raise EnvelopeError(
                    "Malformed JSON string inside response envelope.",
                    error_code=ENVELOPE_ERROR_CODE,
                ) from exc

    return raw


def _reject_non_finite_constant(token: str) -> Any:
    raise ValueError(f"Non-finite JSON constant not allowed: {token}")


def _truncate_detail_str(text: str, max_chars: int) -> str:
    if len(text) <= max_chars:
        return text
    return text[:max_chars] + "…"


def _bound_detail_value(
    value: Any,
    *,
    depth: int,
    max_depth: int,
    max_items: int,
    max_string_chars: int,
    active_ids: set[int],
) -> Any:
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return value if math.isfinite(value) else str(value)
    if isinstance(value, str):
        return _truncate_detail_str(value, max_string_chars)

    if depth >= max_depth:
        if isinstance(value, Mapping):
            return f"{{{len(value)}}}"
        if isinstance(value, (list, tuple, set, frozenset)):
            return f"[{len(value)}]"
        return type(value).__name__

    if isinstance(value, (list, tuple)):
        obj_id = id(value)
        if obj_id in active_ids:
            return "<cycle>"
        active_ids.add(obj_id)
        try:
            bounded = [
                _bound_detail_value(
                    item,
                    depth=depth + 1,
                    max_depth=max_depth,
                    max_items=max_items,
                    max_string_chars=max_string_chars,
                    active_ids=active_ids,
                )
                for item in value[:max_items]
            ]
            if len(value) > max_items:
                bounded.append(f"…(+{len(value) - max_items} more)")
            return bounded
        finally:
            active_ids.remove(obj_id)

    if isinstance(value, Mapping):
        obj_id = id(value)
        if obj_id in active_ids:
            return "<cycle>"
        active_ids.add(obj_id)
        try:
            out: dict[str, Any] = {}
            for idx, (k, v) in enumerate(value.items()):
                if idx >= max_items:
                    out["_truncated_keys"] = len(value) - max_items
                    break
                out[str(k)] = _bound_detail_value(
                    v,
                    depth=depth + 1,
                    max_depth=max_depth,
                    max_items=max_items,
                    max_string_chars=max_string_chars,
                    active_ids=active_ids,
                )
            return out
        finally:
            active_ids.remove(obj_id)

    return _truncate_detail_str(str(value), max_string_chars)


def sanitize_error_details(
    details: Mapping[str, Any],
    *,
    max_depth: int = MAX_DETAILS_DEPTH,
    max_items: int = MAX_DETAILS_ITEMS,
    max_string_chars: int = MAX_DETAILS_STRING_CHARS,
    max_bytes: int = MAX_DETAILS_BYTES,
) -> dict[str, Any]:
    """Bound error detail nesting, item count, string lengths, and total UTF-8 size."""
    bounded = _bound_detail_value(
        details,
        depth=0,
        max_depth=max_depth,
        max_items=max_items,
        max_string_chars=max_string_chars,
        active_ids=set(),
    )
    if not isinstance(bounded, dict):
        return {"value": bounded}
    encoded = json.dumps(bounded, separators=(",", ":"), ensure_ascii=False).encode("utf-8")
    if len(encoded) <= max_bytes:
        return bounded
    return {
        "truncated": True,
        "original_keys": sorted(bounded.keys())[:max_items],
        "max_bytes": max_bytes,
    }


def make_error_envelope(
    error_code: str,
    message: str,
    *,
    retry_safe: bool,
    phase: str,
    next_action: str,
    details: Mapping[str, Any] | None = None,
    executed: bool | None = None,
) -> dict[str, Any]:
    """Build an actionable structured error envelope for tools, guards, and bridges."""
    code = error_code.strip()
    if not code:
        raise ValueError("error_code must be non-empty.")
    phase_clean = phase.strip()
    if not phase_clean:
        raise ValueError("phase must be non-empty.")
    action_clean = next_action.strip()
    if not action_clean:
        raise ValueError("next_action must be non-empty.")

    envelope: dict[str, Any] = {
        "ok": False,
        "error_code": code,
        "message": message,
        "error": f"{code}: {message}",
        "retry_safe": bool(retry_safe),
        "phase": phase_clean,
        "next_action": action_clean,
    }
    if executed is not None:
        envelope["executed"] = bool(executed)
    if details is not None:
        envelope["details"] = sanitize_error_details(details)
    return envelope


__all__ = [
    "DEFAULT_ENVELOPE_KEY",
    "ENVELOPE_ERROR_CODE",
    "MAX_DETAILS_BYTES",
    "MAX_DETAILS_DEPTH",
    "MAX_DETAILS_ITEMS",
    "MAX_DETAILS_STRING_CHARS",
    "EnvelopeError",
    "canonical_json",
    "canonical_json_fingerprint",
    "make_error_envelope",
    "pack_envelope",
    "sanitize_error_details",
    "unpack_envelope",
]
