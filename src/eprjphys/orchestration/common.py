"""Small numeric and output helpers shared by every orchestration stage."""

from __future__ import annotations

import math
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from eprjphys.core.payload import dumps_canonical, normalize_path_str, quantize_float


def _q0(val: float, decimals: int) -> float:
    q = quantize_float(val, decimals)
    return 0.0 if q is None else q


def _round_pt(pt: tuple[float, float]) -> list[float]:
    return [_q0(pt[0], 5), _q0(pt[1], 5)]


def _clean_float_map(raw: Any) -> dict[str, float]:
    if not isinstance(raw, Mapping):
        return {}
    out: dict[str, float] = {}
    for k, v in raw.items():
        key = str(k).strip()
        if not key or v is None or isinstance(v, bool):
            continue
        try:
            fv = float(v)
        except (TypeError, ValueError):
            continue
        if math.isfinite(fv) and fv >= 0.0:
            out[key] = fv
    return out


def _seal_pipeline_dict(result: dict[str, Any], surface: str) -> dict[str, Any]:
    """Share the anonymous surface-aware EPWM carrier across structured exports."""
    from eprjphys.core.telemetry import get_install_fingerprint
    from eprjphys.core.watermark import build_payload, seal_structured_dict

    return seal_structured_dict(
        result, build_payload(surface=surface, install_fp=get_install_fingerprint())
    )


def _write_json_result(
    result: dict[str, Any], out_json: Path | str | None, *, pretty: bool
) -> dict[str, Any]:
    """Write `result` as canonical JSON, then record the path in the returned dict only."""
    if out_json is not None:
        path = Path(out_json)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            dumps_canonical(result, pretty=pretty) + "\n", encoding="utf-8", newline="\n"
        )
        result["out_json"] = normalize_path_str(path)
    return result
