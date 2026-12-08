"""JLC EDA Pro (.eprj3 / lceda-pro CLI) discovery and inspection utilities."""

from __future__ import annotations

import re
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

MIN_LCEDA_VERSION: tuple[int, int, int] = (4, 1, 105)
_VERSION_RE = re.compile(r"(\d+)\.(\d+)\.(\d+)")


@dataclass(frozen=True, slots=True)
class LcedaCliStatus:
    available: bool
    executable: str | None
    version_text: str | None
    meets_minimum: bool
    note: str


def parse_version_tuple(version_text: str) -> tuple[int, int, int] | None:
    """Extract major.minor.patch tuple from CLI version output."""
    match = _VERSION_RE.search(version_text)
    if not match:
        return None
    return (int(match.group(1)), int(match.group(2)), int(match.group(3)))


def inspect_lceda_cli(executable: str = "lceda-pro") -> LcedaCliStatus:
    """Check whether `lceda-pro` is installed and satisfies v4.1.105+."""
    resolved = shutil.which(executable)
    if not resolved:
        return LcedaCliStatus(
            available=False,
            executable=None,
            version_text=None,
            meets_minimum=False,
            note="lceda-pro not found on PATH; offline solver & unit benchmarks remain usable.",
        )

    proc = subprocess.run(
        [resolved, "--version"],
        capture_output=True,
        text=True,
        timeout=10,
        check=False,
    )
    raw = (proc.stdout or proc.stderr).strip()
    parsed = parse_version_tuple(raw)
    meets = parsed is not None and parsed >= MIN_LCEDA_VERSION
    min_str = ".".join(str(x) for x in MIN_LCEDA_VERSION)
    note = (
        f"CLI ready (>= {min_str})."
        if meets
        else f"Detected version '{raw or 'unknown'}'; recommended baseline is >= {min_str}."
    )
    return LcedaCliStatus(
        available=True,
        executable=Path(resolved).name,
        version_text=raw or None,
        meets_minimum=meets,
        note=note,
    )
