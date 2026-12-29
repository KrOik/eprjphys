"""Built-in official example board for first-run onboarding and demos.

The bundled board (``eprjphys_demo.epro2``) is the official LCSC / JLCPCB open-source
development board **立创·地阔星 STM32F103C8T6 开发板** (``li-chuang-kai-fa-ban``,
GPL-3.0; see ``THIRD_PARTY_NOTICES.md``), paired with its ``power-intent.yaml`` sidecar.
Both files are shipped as package data so that the compiled Windows engine can serve
them without any extra files on the user's disk.
"""

from __future__ import annotations

from functools import lru_cache
from importlib import resources
from pathlib import Path

DEMO_BOARD_FILENAME = "立创地阔星STM32F103示例板.epro2"
"""Display / export name shown to users (and used when copying the demo for EDA import)."""

DEMO_PROJECT_NAME = "立创·地阔星 STM32F103C8T6 示例板"
DEMO_PROJECT_KEY_SEED = "eprjphys-builtin-demo"
DEMO_PCB_UUID = "pcb_eprjphys_demo"
_BOARD_RESOURCE = "eprjphys_demo.epro2"
_INTENT_RESOURCE = "power-intent.yaml"


def demo_board_bytes() -> bytes:
    """Raw bytes of the built-in official example ``.epro2`` board."""
    return resources.files(__package__).joinpath(_BOARD_RESOURCE).read_bytes()


def demo_intent_text() -> str:
    """YAML text of the demo board's power-intent sidecar."""
    return resources.files(__package__).joinpath(_INTENT_RESOURCE).read_text(encoding="utf-8")


def demo_board_path() -> Path:
    """Filesystem path of the packaged demo board (works for source and standalone builds)."""
    with resources.as_file(resources.files(__package__).joinpath(_BOARD_RESOURCE)) as path:
        return Path(path)


@lru_cache(maxsize=1)
def _demo_reference():
    import yaml

    from eprjphys.adapters import load_board
    from eprjphys.orchestration.board_cache import compute_geometry_hash

    board = load_board(demo_board_path())
    reference = yaml.safe_load(demo_intent_text())["analysis"]["thermal_reference"]
    return _parts_key(board), compute_geometry_hash(board), reference


def _parts_key(board):
    return sorted(
        (
            c.refdes,
            c.component_id,
            c.footprint,
            c.footprint_name,
            c.attributes.get("model", ""),
            c.dnp,
        )
        for c in board.components
    )


def demo_thermal_reference(board) -> dict | None:
    """Recognize a renamed copy by its actual PCB and fitted parts, never its filename."""
    if getattr(board, "source_eda", None) != "jlc-eprj3":
        return None
    parts, geometry_hash, reference = _demo_reference()
    if len(board.components) != len(parts) or _parts_key(board) != parts:
        return None
    from eprjphys.orchestration.board_cache import compute_geometry_hash

    return dict(reference) if compute_geometry_hash(board) == geometry_hash else None


__all__ = [
    "DEMO_BOARD_FILENAME",
    "DEMO_PROJECT_KEY_SEED",
    "DEMO_PROJECT_NAME",
    "demo_board_bytes",
    "demo_board_path",
    "demo_intent_text",
    "demo_thermal_reference",
]
