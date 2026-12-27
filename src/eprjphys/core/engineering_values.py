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

_SCALE: dict[str, float] = {
    "": 1.0,
    "p": 1e-12,
    "n": 1e-9,
    "u": 1e-6,
    "U": 1e-6,
    "μ": 1e-6,  # Greek small letter mu
    "µ": 1e-6,  # micro sign
    "m": 1e-3,
    "R": 1.0,
    "r": 1.0,
    "k": 1e3,
    "K": 1e3,
    "M": 1e6,
    "G": 1e9,
    "g": 1e9,
}

# Digit + prefix letter + digit ("4k7", "4n7F", "4k7Ω"), matched first.
_SHORTHAND_RE = re.compile(
    r"^(\d+)([pnuUμµkKMRrgGm])(\d+)\s*(?:F|f|H|h|Ω|Ω|ohms?|OHMS?|Ohms?)?$"
)
_PLAIN_RE = re.compile(
    r"^(\d+(?:\.\d+)?|\.\d+)\s*"
    r"(p|n|u|U|μ|µ|k|K|M|m|R|r|G|g)?\s*"
    r"(F|f|H|h|R|r|Ω|Ω|ohms?|OHMS?|Ohms?)?$"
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
    text = str(raw).strip()
    if not text:
        return None
    short = _SHORTHAND_RE.match(text)
    if short:
        value = float(f"{short.group(1)}.{short.group(3)}") * _SCALE[short.group(2)]
    else:
        match = _PLAIN_RE.match(text)
        if not match:
            return None
        value = float(match.group(1)) * _SCALE[match.group(2) or ""]
    return value if math.isfinite(value) else None


__all__ = ["parse_engineering_value"]
