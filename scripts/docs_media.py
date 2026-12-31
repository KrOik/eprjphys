#!/usr/bin/env python3
"""Unified CLI entrypoint for the EprjPhys Tutorial Automation Pipeline."""

from __future__ import annotations

import sys
from pathlib import Path

_SCRIPTS_DIR = Path(__file__).resolve().parent
if str(_SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(_SCRIPTS_DIR))

from docs_pipeline.cli import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
