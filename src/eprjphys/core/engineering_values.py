"""Engineering-notation value parser for passive part values.

Ported from the design-intent value parser of ``easyeda/easyeda-eprj3-skill``
(MIT). Accepted forms::

    "10k" -> 1e4      "330R" -> 330      "100nF" -> 1e-7    "4.7uF" -> 4.7e-6
    "1MΩ" -> 1e6      "4k7"  -> 4700     "2R2"   -> 2.2     "4n7"   -> 4.7e-9

Prefix case rules: ``m`` is milli, ``M`` is mega, ``u``/``U``/``µ``/``μ`` are
micro, ``k``/``K`` kilo, ``G``/``g`` giga, ``R``/``r`` a decimal marker for
ohms. Unlike the reference script, a bare ``m`` on a resistance (``"100mΩ"``)
is also milli rather than being silently ignored.
"""

from __future__ import annotations

import math
import re

from eprjphys.core.passive_fields import _normalized, _parse_rkm, _scale

# Digit + prefix letter + digit ("4k7", "4n7F", "4k7Ω"), matched first.
_SHORTHAND_RE = re.compile(
    r"^(\d+)([pnuUkKMRrgGm])(\d+)\s*(?:F|f|H|h|Ω|ohms?|OHMS?|Ohms?)?$"
)
_PLAIN_RE = re.compile(
    r"^(\d+(?:\.\d+)?|\.\d+)\s*"
    r"([mM][eE][gG]|p|n|u|U|k|K|M|m|R|r|G|g)?\s*"
    r"(F|f|H|h|R|r|Ω|ohms?|OHMS?|Ohms?)?$"
)


def parse_engineering_value(raw: object) -> float | None:
    """Parse ``raw`` into an SI float, or ``None`` when it is not a plain value."""
    if raw is None or isinstance(raw, bool):
        return None
    if isinstance(raw, (int, float)):
        try:
            value = float(raw)
        except OverflowError:
            return None
        return value if math.isfinite(value) else None
    text = _normalized(raw)
    if not text:
        return None
    short = _SHORTHAND_RE.match(text)
    if short:
        return _parse_rkm(short.group(1), short.group(2), short.group(3))
    match = _PLAIN_RE.match(text)
    if not match:
        return None
    value = float(match.group(1)) * _scale(match.group(2) or "")
    return value if math.isfinite(value) else None


__all__ = ["parse_engineering_value"]
