"""EDA adapter protocols and JLC EDA Pro (.eprj3 / lceda-pro) bindings."""

from __future__ import annotations

from eprjphys.adapters.base import BoardAdapter, DrcIssue, DrcReport
from eprjphys.adapters.jlc_eprj3 import (
    MIN_LCEDA_VERSION,
    LcedaCliStatus,
    inspect_lceda_cli,
    parse_version_tuple,
)

__all__ = [
    "BoardAdapter",
    "DrcIssue",
    "DrcReport",
    "LcedaCliStatus",
    "MIN_LCEDA_VERSION",
    "inspect_lceda_cli",
    "parse_version_tuple",
]
