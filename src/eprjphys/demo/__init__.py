"""Built-in demo board for first-run onboarding and competition demos.

The board (``eprjphys_demo.epro2``) and its ``power-intent.yaml`` sidecar are generated
by ``scripts/make_demo_board.py``. They are shipped as package data so that the
compiled Windows engine can serve them without any file on the user's disk.
"""

from __future__ import annotations

from importlib import resources
from pathlib import Path

DEMO_BOARD_FILENAME = "EprjPhys示例板.epro2"
"""Display / export name shown to users (and used when copying the demo for EDA import)."""

DEMO_PROJECT_NAME = "EprjPhys 示例板"
DEMO_PROJECT_KEY_SEED = "eprjphys-builtin-demo"
DEMO_PCB_UUID = "pcb_eprjphys_demo"
_BOARD_RESOURCE = "eprjphys_demo.epro2"
_INTENT_RESOURCE = "power-intent.yaml"


def demo_board_bytes() -> bytes:
    """Raw bytes of the built-in demo ``.epro2`` board."""
    return resources.files(__package__).joinpath(_BOARD_RESOURCE).read_bytes()


def demo_intent_text() -> str:
    """YAML text of the demo board's power-intent sidecar."""
    return resources.files(__package__).joinpath(_INTENT_RESOURCE).read_text(encoding="utf-8")


def demo_board_path() -> Path:
    """Filesystem path of the packaged demo board (works for source and standalone builds)."""
    with resources.as_file(resources.files(__package__).joinpath(_BOARD_RESOURCE)) as path:
        return Path(path)


__all__ = [
    "DEMO_BOARD_FILENAME",
    "DEMO_PROJECT_KEY_SEED",
    "DEMO_PROJECT_NAME",
    "demo_board_bytes",
    "demo_board_path",
    "demo_intent_text",
]
