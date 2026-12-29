"""Canonical payload compaction, float quantization, and deterministic serialization.

Shared by reports, HTTP bridge, patching, power-intent, CLI, MCP, and adapters so
all agent-facing and machine-readable outputs are byte-identical across runs
(KV-cache / prompt-cache stable) and free of low-signal boilerplate.
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
import math
import os
import re
import tempfile
from collections.abc import Callable, Collection, Iterable, Mapping, Sequence
from enum import Enum
from pathlib import Path
from typing import Any, TypeVar

import numpy as np
import yaml

T = TypeVar("T")

# ---------------------------------------------------------------------------
# Domain-specific quantization precisions (suppresses BLAS/FVM/CG micro-jitter)
# ---------------------------------------------------------------------------
PREC_MM: int = 3
PREC_DRC_MM: int = 6
PREC_MIL: int = 2
PREC_MV: int = 3
PREC_V: int = 4
PREC_A: int = 4
PREC_MOHM: int = 3
PREC_W: int = 4
PREC_J: int = 3
PREC_TEMP_C: int = 2
PREC_RATIO: int = 4
PREC_PCT: int = 6
PREC_GRID: int = 2

# Volatile keys stripped when `strip_volatile=True` in `compact_value`.
VOLATILE_KEYS: frozenset[str] = frozenset(
    {
        "elapsed_ms",
        "duration_ms",
        "durationMs",
        "timestamp",
        "created_at",
        "residual_norm",
    }
)

_TMP_INVOKE_JS_RE = re.compile(r"lceda_invoke_[A-Za-z0-9_.-]+\.js")
_SEVERITY_RANK: dict[str, int] = {"error": 0, "warning": 1, "warn": 1, "info": 2}


def quantize_float(
    val: float | int | np.floating[Any] | np.integer[Any] | None,
    decimals: int = 4,
    *,
    zero_tol: float | None = None,
) -> float | None:
    """Quantize a scalar float deterministically, eliminating NaN/Inf and `-0.0`."""
    if val is None:
        return None
    fval = float(val)
    if not math.isfinite(fval):
        return None
    tol = (0.5 * (10.0 ** (-decimals))) if zero_tol is None else float(zero_tol)
    if abs(fval) < tol:
        return 0.0
    rounded = round(fval, decimals)
    if rounded == 0.0:
        return 0.0
    return rounded


def round_array(values, decimals):
    """Match Python round at decimal ties and outside the exact integer range."""
    scale = float(10**decimals)
    with np.errstate(over="ignore", invalid="ignore"):
        scaled = values * scale
        nearest = np.rint(scaled)
        result = nearest / scale
        ambiguous = (np.abs(scaled - nearest) == 0.5) | (np.abs(scaled) >= 2**52)
    if ambiguous.any():
        result[ambiguous] = [round(float(x), decimals) for x in values[ambiguous]]
    return result


def quantize_grid(
    grid: np.ndarray | Sequence[Sequence[float | None]] | None,
    decimals: int = PREC_GRID,
    *,
    flatten: bool = False,
) -> list[list[float | None]] | list[float | None] | None:
    """Convert a 2D numeric array into canonical JSON-safe quantized lists.

    `NaN`/`Inf` cells map to `None`, `-0.0` maps to `0.0`.
    """
    if grid is None:
        return None
    if isinstance(grid, np.ndarray):
        if grid.ndim != 2 or grid.size == 0:
            return None
        if grid.dtype.kind in "biuf" and 0 <= decimals <= 12:
            values = grid.astype(float, copy=False)
            valid = np.isfinite(values)
            rounded = round_array(np.where(valid, values, 0.0), decimals)
            rounded[rounded == 0] = 0.0
            if not valid.all():
                rounded = rounded.astype(object)
                rounded[~valid] = None
            return (rounded.ravel() if flatten else rounded).tolist()
        if flatten:
            return [quantize_float(v, decimals) for v in grid.ravel()]
        return [[quantize_float(v, decimals) for v in grid[r]] for r in range(grid.shape[0])]

    rows: list[list[float | None]] = []
    for raw_row in grid:
        rows.append([quantize_float(item, decimals) for item in raw_row])
    if not rows or not rows[0]:
        return None
    if flatten:
        flat: list[float | None] = []
        for row in rows:
            flat.extend(row)
        return flat
    return rows


def normalize_path_str(
    path: Path | str,
    *,
    base: Path | None = None,
    basename_only: bool = False,
) -> str:
    """Return a cross-platform POSIX path string, relative when under `base`/CWD.

    When `path` lies outside `base` (e.g. a pytest `tmp_path`), returns its full
    POSIX path so callers that re-open the reported path (`Path(out).is_file()`)
    continue to work.
    """
    p = Path(path)
    if basename_only:
        return p.name

    base_dir = (base if base is not None else Path.cwd()).resolve()
    try:
        resolved = p.resolve()
        if resolved.is_relative_to(base_dir):
            rel = resolved.relative_to(base_dir).as_posix()
            return "." if rel == "" else rel
    except (OSError, ValueError):
        pass
    return p.as_posix()


def _replacement_prefixes(base: Path | None = None) -> list[tuple[str, str]]:
    """Build deterministic longest-first host path prefix replacements."""
    candidates: list[tuple[Path, str]] = []
    try:
        cwd = base if base is not None else Path.cwd()
        candidates.append((cwd, "<cwd>"))
        candidates.append((cwd.resolve(), "<cwd>"))
    except OSError:
        pass
    try:
        tmp = Path(tempfile.gettempdir())
        candidates.append((tmp, "<temp>"))
        candidates.append((tmp.resolve(), "<temp>"))
    except OSError:
        pass
    try:
        home = Path.home()
        candidates.append((home, "<home>"))
        candidates.append((home.resolve(), "<home>"))
    except (OSError, RuntimeError):
        pass

    seen: set[str] = set()
    pairs: list[tuple[str, str]] = []
    for p, token in candidates:
        # OSError formats a filename using repr(), doubling Windows separators.
        for variant in (str(p), p.as_posix(), str(p).replace("\\", "\\\\")):
            clean = variant.rstrip("\\/")
            if not clean or clean in seen:
                continue
            seen.add(clean)
            pairs.append((clean, token))
    # Longest prefixes first so `<cwd>` and `<temp>` beat `<home>`.
    pairs.sort(key=lambda item: (-len(item[0]), item[0]))
    return pairs


MAX_ERROR_SCAN_CHARS: int = 8192
MAX_ERROR_TEXT_CHARS: int = 800


def sanitize_error_text(
    msg: str,
    *,
    base: Path | None = None,
    max_chars: int | None = MAX_ERROR_TEXT_CHARS,
) -> str:
    """Replace host-specific absolute directory prefixes, temp invoke names, and bound length."""
    raw = str(msg)
    orig_len = len(raw)
    # Bound the input before regex substitution on oversized parser errors.
    text = raw[:MAX_ERROR_SCAN_CHARS] if orig_len > MAX_ERROR_SCAN_CHARS else raw
    # Strip NUL / non-printable control characters except tab and newline.
    text = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]", "", text)
    flags = re.IGNORECASE if os.name == "nt" else 0
    for prefix, token in _replacement_prefixes(base=base):
        pattern = re.compile(re.escape(prefix), flags)
        text = pattern.sub(token, text)
    # Normalize slashes right after sanitized tokens (`<temp>\foo\bar` -> `<temp>/foo/bar`).
    text = re.sub(
        r"(<(?:cwd|temp|home)>)([^\s'\"`<>|,;:\)\]]*)",
        lambda m: m.group(1) + re.sub(r"[\\/]+", "/", m.group(2)),
        text,
    )
    text = _TMP_INVOKE_JS_RE.sub("lceda_invoke_<tmp>.js", text)
    if (
        max_chars is not None
        and max_chars > 0
        and (len(text) > max_chars or orig_len > MAX_ERROR_SCAN_CHARS)
    ):
        kept = text[:max_chars].rstrip()
        return f"{kept}…（已截断，原长 {orig_len} 字符）"
    return text


def error_envelope(
    exc: Exception | str,
    *,
    error_type: str | None = None,
    base: Path | None = None,
) -> dict[str, Any]:
    """Build a canonical sanitized error payload shared across CLI, MCP, and bridge."""
    if isinstance(exc, Exception):
        raw_msg = str(exc)
        etype = error_type or type(exc).__name__
    else:
        raw_msg = str(exc)
        etype = error_type or "Error"
    return {
        "ok": False,
        "error": sanitize_error_text(raw_msg, base=base),
        "error_type": etype,
    }


def truncate_top_n(
    items: Iterable[T],
    limit: int | None,
    *,
    sort_key: Callable[[T], Any] | None = None,
) -> tuple[list[T], int]:
    """Deterministically sort (optional) and slice to Top-N, returning `(kept, omitted)`."""
    seq = list(items)
    if sort_key is not None:
        seq.sort(key=sort_key)
    if limit is None:
        return seq, 0
    lim = max(0, int(limit))
    kept = seq[:lim]
    omitted = max(0, len(seq) - len(kept))
    return kept, omitted


# ---------------------------------------------------------------------------
# Canonical total-order tie-breaker sort keys (support dataclasses or dicts)
# ---------------------------------------------------------------------------
def _field(item: Any, *names: str, default: Any = None) -> Any:
    if isinstance(item, Mapping):
        for name in names:
            if name in item and item[name] is not None:
                return item[name]
        return default
    for name in names:
        if hasattr(item, name):
            val = getattr(item, name)
            if val is not None:
                return val
    return default


def _qnum(val: Any, decimals: int, *, default: float = 0.0) -> float:
    q = quantize_float(val, decimals) if val is not None else None
    return default if q is None else q


def hotspot_sort_key(item: Any) -> tuple[float, float, str, float, float, str]:
    """Total-order sort key for DC IR / current-density hotspots."""
    j_val = _qnum(
        _field(item, "current_density_a_per_mm2", "current_density_a_mm2", "value"),
        PREC_J,
    )
    drop = _qnum(_field(item, "ir_drop_mv", "drop_mv"), PREC_MV)
    layer = str(_field(item, "layer", default=""))
    x_mm = _qnum(_field(item, "x_mm"), PREC_MM)
    y_mm = _qnum(_field(item, "y_mm"), PREC_MM)
    net = str(_field(item, "net", default=""))
    return (-j_val, -drop, layer, x_mm, y_mm, net)


def thermal_hotspot_sort_key(item: Any) -> tuple[float, float, str, float, float, str]:
    """Total-order sort key for thermal hotspots."""
    temp_c = _qnum(_field(item, "temperature_c", "temp_c"), PREC_TEMP_C)
    rise_c = _qnum(_field(item, "temp_rise_c"), PREC_TEMP_C)
    layer = str(_field(item, "layer", default=""))
    x_mm = _qnum(_field(item, "x_mm"), PREC_MM)
    y_mm = _qnum(_field(item, "y_mm"), PREC_MM)
    net = str(_field(item, "net", default=""))
    return (-temp_c, -rise_c, layer, x_mm, y_mm, net)


def via_sort_key(item: Any) -> tuple[float, float, str, str, str, float, float, str]:
    """Total-order sort key for via assessments / overloaded via specs."""
    util = _qnum(_field(item, "utilization", "utilization_ratio"), PREC_RATIO)
    cur = abs(_qnum(_field(item, "abs_current_a", "current_a"), PREC_A))
    net = str(_field(item, "net", default=""))
    start_l = str(_field(item, "start_layer", default=""))
    end_l = str(_field(item, "end_layer", default=""))
    x_mm = _qnum(_field(item, "x_mm"), PREC_MM)
    y_mm = _qnum(_field(item, "y_mm"), PREC_MM)
    via_id = str(_field(item, "via_id", default=""))
    return (-util, -cur, net, start_l, end_l, x_mm, y_mm, via_id)


def make_finding_id(
    category: str, net: str, layer: str, x_mm: float, y_mm: float, extra: str = ""
) -> str:
    """Stable ID shared by the solver, repair planner and cached UI findings."""
    key = (
        f"{category}|{net}|{layer}|{round(float(x_mm), 2):.2f}|{round(float(y_mm), 2):.2f}|{extra}"
    )
    return f"{category}_{hashlib.sha256(key.encode('utf-8')).hexdigest()[:10]}"


def crossing_sort_key(
    item: Any,
) -> tuple[float, str, str, str, str, float, float, float, float]:
    """Total-order sort key for return-path crossings / overlays."""
    sev = _qnum(_field(item, "severity_score", "severity"), 4)
    net = str(_field(item, "net", default=""))
    layer = str(_field(item, "layer", default=""))
    ref_layer = str(_field(item, "ref_layer", default=""))
    raw_kind = _field(item, "kind", default="")
    kind = str(raw_kind.value if isinstance(raw_kind, Enum) else raw_kind)
    start = _field(item, "start_mm")
    end = _field(item, "end_mm")
    sx = _qnum(start[0] if start else _field(item, "x_mm"), PREC_MM)
    sy = _qnum(start[1] if start else _field(item, "y_mm"), PREC_MM)
    ex = _qnum(end[0] if end else sx, PREC_MM)
    ey = _qnum(end[1] if end else sy, PREC_MM)
    return (-sev, net, layer, ref_layer, kind, sx, sy, ex, ey)


def drc_issue_sort_key(item: Any) -> tuple[int, str, str, str, float, float, str]:
    """Total-order sort key for DRC issues."""
    sev = str(_field(item, "severity", default="error")).strip().lower()
    sev_rank = _SEVERITY_RANK.get(sev, 9)
    rule = str(_field(item, "rule", default="")).strip().lower()
    layer = str(_field(item, "layer", default=""))
    x_raw = _field(item, "x_mm")
    y_raw = _field(item, "y_mm")
    x_mm = _qnum(x_raw, PREC_DRC_MM) if x_raw is not None else float("inf")
    y_mm = _qnum(y_raw, PREC_DRC_MM) if y_raw is not None else float("inf")
    msg = str(_field(item, "message", default="")).strip()
    return (sev_rank, sev, rule, layer, x_mm, y_mm, msg)


# ---------------------------------------------------------------------------
# Recursive canonical compaction & serialization
# ---------------------------------------------------------------------------
def _json_sanitize(obj: Any) -> Any:
    """Convert NumPy/Enum/Path/`-0.0`/non-finite values into strict JSON primitives."""
    if obj is None or isinstance(obj, bool):
        return obj
    if isinstance(obj, np.bool_):
        return bool(obj)
    if isinstance(obj, (int, np.integer)):
        return int(obj)
    if isinstance(obj, (float, np.floating)):
        fval = float(obj)
        if not math.isfinite(fval):
            return None
        return 0.0 if fval == 0.0 else fval
    if isinstance(obj, Enum):
        return _json_sanitize(obj.value)
    if isinstance(obj, Path):
        return obj.as_posix()
    if isinstance(obj, str):
        return obj
    if isinstance(obj, np.ndarray):
        return [_json_sanitize(x) for x in obj.tolist()]
    if dataclasses.is_dataclass(obj) and not isinstance(obj, type):
        return {f.name: _json_sanitize(getattr(obj, f.name)) for f in dataclasses.fields(obj)}
    if isinstance(obj, Mapping):
        return {str(k): _json_sanitize(v) for k, v in obj.items()}
    if isinstance(obj, (set, frozenset)):
        items = [_json_sanitize(x) for x in obj]
        items.sort(key=lambda x: json.dumps(x, sort_keys=True, ensure_ascii=False))
        return items
    if isinstance(obj, (list, tuple)):
        return [_json_sanitize(x) for x in obj]
    return obj


def compact_value(
    obj: Any,
    *,
    omit_none: bool = True,
    omit_empty: bool = True,
    omit_defaults: Mapping[str, Any] | None = None,
    keep_keys: Collection[str] = frozenset(),
    strip_volatile: bool = False,
    float_decimals: int = 4,
    path_base: Path | None = None,
) -> Any:
    """Recursively normalize, quantize, sort keys, and prune null/empty/default entries."""
    if obj is None:
        return None
    if isinstance(obj, bool):
        return obj
    if isinstance(obj, np.bool_):
        return bool(obj)
    if isinstance(obj, (int, np.integer)):
        return int(obj)
    if isinstance(obj, (float, np.floating)):
        return quantize_float(float(obj), float_decimals)
    if isinstance(obj, Enum):
        return compact_value(
            obj.value,
            omit_none=omit_none,
            omit_empty=omit_empty,
            omit_defaults=omit_defaults,
            keep_keys=keep_keys,
            strip_volatile=strip_volatile,
            float_decimals=float_decimals,
            path_base=path_base,
        )
    if isinstance(obj, Path):
        return normalize_path_str(obj, base=path_base)
    if isinstance(obj, str):
        return obj
    if isinstance(obj, np.ndarray):
        return [
            compact_value(
                x,
                omit_none=omit_none,
                omit_empty=omit_empty,
                omit_defaults=omit_defaults,
                keep_keys=keep_keys,
                strip_volatile=strip_volatile,
                float_decimals=float_decimals,
                path_base=path_base,
            )
            for x in obj.tolist()
        ]
    if dataclasses.is_dataclass(obj) and not isinstance(obj, type):
        raw_map = {f.name: getattr(obj, f.name) for f in dataclasses.fields(obj)}
        return compact_value(
            raw_map,
            omit_none=omit_none,
            omit_empty=omit_empty,
            omit_defaults=omit_defaults,
            keep_keys=keep_keys,
            strip_volatile=strip_volatile,
            float_decimals=float_decimals,
            path_base=path_base,
        )
    if isinstance(obj, Mapping):
        keep = set(keep_keys)
        out: dict[str, Any] = {}
        for k in sorted(obj.keys(), key=str):
            ks = str(k)
            if strip_volatile and ks in VOLATILE_KEYS and ks not in keep:
                continue
            cv = compact_value(
                obj[k],
                omit_none=omit_none,
                omit_empty=omit_empty,
                omit_defaults=omit_defaults,
                keep_keys=keep,
                strip_volatile=strip_volatile,
                float_decimals=float_decimals,
                path_base=path_base,
            )
            if ks not in keep:
                if omit_none and cv is None:
                    continue
                if omit_empty and (cv == "" or cv == [] or cv == {}):
                    continue
                if omit_defaults is not None and ks in omit_defaults:
                    dval = omit_defaults[ks]
                    if type(cv) is type(dval) and cv == dval:
                        continue
            out[ks] = cv
        return out
    if isinstance(obj, (set, frozenset)):
        items = [
            compact_value(
                x,
                omit_none=omit_none,
                omit_empty=omit_empty,
                omit_defaults=omit_defaults,
                keep_keys=keep_keys,
                strip_volatile=strip_volatile,
                float_decimals=float_decimals,
                path_base=path_base,
            )
            for x in obj
        ]
        items.sort(key=lambda x: dumps_canonical(x))
        return items
    if isinstance(obj, (list, tuple)):
        return [
            compact_value(
                x,
                omit_none=omit_none,
                omit_empty=omit_empty,
                omit_defaults=omit_defaults,
                keep_keys=keep_keys,
                strip_volatile=strip_volatile,
                float_decimals=float_decimals,
                path_base=path_base,
            )
            for x in obj
        ]
    return obj


def dumps_canonical(
    payload: Any,
    *,
    pretty: bool = False,
    sort_keys: bool = True,
    already_sanitized: bool = False,
) -> str:
    """Serialize payload to deterministic, strict JSON (compact single-line by default)."""
    sanitized = payload if already_sanitized else _json_sanitize(payload)
    if pretty:
        return json.dumps(
            sanitized,
            indent=2,
            sort_keys=sort_keys,
            ensure_ascii=False,
            allow_nan=False,
        )
    return json.dumps(
        sanitized,
        separators=(",", ":"),
        sort_keys=sort_keys,
        ensure_ascii=False,
        allow_nan=False,
    )


def dumps_canonical_yaml(payload: Any) -> str:
    """Serialize payload to deterministic UTF-8 YAML with LF line endings."""
    sanitized = _json_sanitize(payload)
    text = yaml.safe_dump(
        sanitized,
        sort_keys=False,
        allow_unicode=True,
        default_flow_style=False,
    )
    return text.replace("\r\n", "\n")


def canonical_digest(payload: Any, *, length: int = 16) -> str:
    """Return a truncated SHA-256 hex digest of the canonical JSON representation."""
    raw = dumps_canonical(payload).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()[: max(1, int(length))]


def stitch_target_sort_key(target):
    via = target.via
    return (
        target.exempt,
        target.served,
        -target.distance_mm,
        via.net,
        target.connected_layers,
        round(via.x_mm, 6),
        round(via.y_mm, 6),
        via.x_mm,
        via.y_mm,
        via.start_layer,
        via.end_layer,
        via.drill_mm,
        via.pad_mm,
    )


def coverage_layer_sort_key(field):
    return (-round(field.uncovered_mm2, 6), field.net, field.layer)
