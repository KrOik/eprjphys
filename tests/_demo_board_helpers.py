"""Semantic query helpers over the bundled demo ``BoardGeometry``.

These helpers resolve active PCB entities by electrical/physical role (USB
differential pairs, decoupling capacitors, headers, crystals, pad counts,
non-zero copper windows, etc.) so regression suites stay isolated from routine
demo-board fixture updates while still failing loudly if a required feature
class disappears from the demo board.
"""

from __future__ import annotations

import functools
import re
from pathlib import Path
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from eprjphys.core.ir import BoardGeometry, Component, Pad, Via

_REPO_ROOT = Path(__file__).resolve().parents[1]
_DEMO_PATH = _REPO_ROOT / "src" / "eprjphys" / "demo" / "eprjphys_demo.epro2"


def demo_board_path() -> Path:
    """Return the path to the bundled demo ``.epro2`` archive."""
    if not _DEMO_PATH.is_file():
        raise FileNotFoundError(f"Bundled demo board archive not found at {_DEMO_PATH}")
    return _DEMO_PATH


@functools.lru_cache(maxsize=2)
def load_demo_board() -> BoardGeometry:
    """Parse and cache the bundled demo ``BoardGeometry``."""
    from eprjphys.adapters import load_board

    return load_board(demo_board_path())


def board_pad_count(board: BoardGeometry | None = None) -> int:
    """Return total pad count of the active board."""
    b = load_demo_board() if board is None else board
    count = len(b.pads)
    if count <= 0:
        raise ValueError(f"Demo board {b.name!r} has no pads.")
    return count


def board_component_count(board: BoardGeometry | None = None) -> int:
    """Return total component count of the active board."""
    b = load_demo_board() if board is None else board
    count = len(b.components)
    if count <= 0:
        raise ValueError(f"Demo board {b.name!r} has no components.")
    return count


def board_via_count(board: BoardGeometry | None = None) -> int:
    """Return total via count of the active board."""
    b = load_demo_board() if board is None else board
    count = len(b.vias)
    if count <= 0:
        raise ValueError(f"Demo board {b.name!r} has no vias.")
    return count


def find_usb_diff_pair(board: BoardGeometry | None = None) -> tuple[str, str]:
    """Resolve the active USB differential pair ``(dp_net, dm_net)`` from the board.

    Prefers routed USB D+/D- nets (e.g. ``('USB_DP', 'USB_DM')``) and fails
    loudly if no routed USB differential pair exists on the board.
    """
    b = load_demo_board() if board is None else board
    routed_nets = {t.net for t in b.traces if t.net}
    pad_nets = {p.net for p in b.pads if p.net}
    candidate_nets = sorted(routed_nets & pad_nets)

    dp_patterns = (
        re.compile(r"^USB.*(D\+|DP|_P\b)", re.IGNORECASE),
        re.compile(r"^(D\+|DP|USB_P)", re.IGNORECASE),
    )
    dm_patterns = (
        re.compile(r"^USB.*(D-|DM|_N\b)", re.IGNORECASE),
        re.compile(r"^(D-|DM|USB_N)", re.IGNORECASE),
    )

    dp_net = next(
        (n for pat in dp_patterns for n in candidate_nets if pat.search(n)),
        None,
    )
    dm_net = next(
        (n for pat in dm_patterns for n in candidate_nets if pat.search(n)),
        None,
    )
    if not dp_net or not dm_net:
        raise ValueError(
            f"Demo board {b.name!r} does not contain a routed USB differential pair; "
            f"routed nets: {candidate_nets}"
        )
    return (dp_net, dm_net)


def find_ground_net(board: BoardGeometry | None = None) -> str:
    """Resolve the primary ground net name (e.g. ``'GND'``)."""
    b = load_demo_board() if board is None else board
    nets = {p.net for p in b.pads if p.net}
    for candidate in ("GND", "DGND", "AGND", "VSS"):
        if candidate in nets:
            return candidate
    for n in sorted(nets):
        if "GND" in n.upper():
            return n
    raise ValueError(f"Demo board {b.name!r} has no ground net; nets={sorted(nets)}")


def find_power_rails(board: BoardGeometry | None = None) -> list[str]:
    """Return non-ground power rail net names present on the board."""
    b = load_demo_board() if board is None else board
    gnd = find_ground_net(b)
    nets = sorted({p.net for p in b.pads if p.net and p.net != gnd})
    rail_re = re.compile(r"^(\+?5V|\+?3V3|\+?3\.3V|VCC|VDD|VBUS|VIN|1V8|2V5)", re.IGNORECASE)
    rails = [n for n in nets if rail_re.search(n)]
    if not rails:
        raise ValueError(f"Demo board {b.name!r} has no recognized power rails; nets={nets}")
    return rails


def find_decoupling_capacitors(
    board: BoardGeometry | None = None,
    *,
    rail_net: str | None = None,
    gnd_net: str | None = None,
) -> list[Component]:
    """Return 2-pin decoupling capacitors bridging a power rail and ground."""
    b = load_demo_board() if board is None else board
    gnd = find_ground_net(b) if gnd_net is None else gnd_net
    allowed_rails = {rail_net} if rail_net is not None else set(find_power_rails(b))

    pads_by_ref: dict[str, list[Pad]] = {}
    for pad in b.pads:
        if pad.refdes:
            pads_by_ref.setdefault(pad.refdes, []).append(pad)

    caps: list[Component] = []
    for comp in sorted(b.components, key=lambda c: c.refdes):
        if not comp.refdes.upper().startswith("C"):
            continue
        comp_pads = pads_by_ref.get(comp.refdes, [])
        if len(comp_pads) != 2:
            continue
        pad_nets = {p.net for p in comp_pads if p.net}
        if gnd in pad_nets and (pad_nets & allowed_rails):
            caps.append(comp)

    if not caps:
        raise ValueError(
            f"Demo board {b.name!r} has no decoupling capacitors for rail={rail_net!r}, gnd={gnd!r}"
        )
    return caps


def find_header_connectors(
    board: BoardGeometry | None = None,
    *,
    min_pins: int = 2,
    net: str | None = None,
) -> list[Component]:
    """Return header / connector components (e.g. ``J1``, ``J2``, ``H1``) with at least ``min_pins`` pads."""
    b = load_demo_board() if board is None else board
    pad_counts: dict[str, int] = {}
    comp_nets: dict[str, set[str]] = {}
    for pad in b.pads:
        if pad.refdes:
            pad_counts[pad.refdes] = pad_counts.get(pad.refdes, 0) + 1
            if pad.net:
                comp_nets.setdefault(pad.refdes, set()).add(pad.net)

    headers: list[Component] = []
    for comp in sorted(b.components, key=lambda c: c.refdes):
        ref_u = comp.refdes.upper()
        fp_u = (comp.footprint or "").upper()
        val_u = (comp.value or "").upper()
        is_hdr = (
            ref_u.startswith(("J", "H", "P", "CN"))
            or "HDR" in fp_u
            or "HDR" in val_u
            or "HEADER" in val_u
            or "SWD" in val_u
        )
        if not (is_hdr and not ref_u.startswith("MH") and pad_counts.get(comp.refdes, 0) >= min_pins):
            continue
        if net is not None and net not in comp_nets.get(comp.refdes, set()):
            continue
        headers.append(comp)

    if not headers:
        raise ValueError(
            f"Demo board {b.name!r} has no header connectors with >= {min_pins} pins (net={net!r})."
        )
    return headers


def find_crystal_components(board: BoardGeometry | None = None) -> tuple[str, ...]:
    """Return sorted crystal/oscillator component refdes (e.g. ``('Y1',)``)."""
    b = load_demo_board() if board is None else board
    xtals = sorted(
        c.refdes
        for c in b.components
        if c.refdes.upper().startswith(("Y", "X"))
        or "XTAL" in (c.footprint or "").upper()
        or "MHZ" in (c.value or "").upper()
    )
    if not xtals:
        raise ValueError(f"Demo board {b.name!r} has no crystal/oscillator components.")
    return tuple(xtals)


def find_mcu_component(board: BoardGeometry | None = None) -> Component:
    """Return the primary MCU / highest-pin-count IC component on the board."""
    b = load_demo_board() if board is None else board
    pad_counts: dict[str, int] = {}
    for pad in b.pads:
        if pad.refdes:
            pad_counts[pad.refdes] = pad_counts.get(pad.refdes, 0) + 1
    ics = [c for c in b.components if c.refdes.upper().startswith("U")]
    if not ics:
        raise ValueError(f"Demo board {b.name!r} has no U* IC components.")
    return max(ics, key=lambda c: (pad_counts.get(c.refdes, 0), c.refdes))


def find_resistors(
    board: BoardGeometry | None = None,
    *,
    net: str | None = None,
    distinct_nets: bool = False,
) -> list[Component]:
    """Return 2-pin resistor components, optionally filtered by net or requiring 2 distinct nets."""
    b = load_demo_board() if board is None else board
    pads_by_ref: dict[str, list[Pad]] = {}
    for pad in b.pads:
        if pad.refdes:
            pads_by_ref.setdefault(pad.refdes, []).append(pad)

    res: list[Component] = []
    for comp in sorted(b.components, key=lambda c: c.refdes):
        if not comp.refdes.upper().startswith("R"):
            continue
        comp_pads = pads_by_ref.get(comp.refdes, [])
        if len(comp_pads) != 2:
            continue
        pad_nets = {p.net for p in comp_pads if p.net}
        if net is not None and net not in pad_nets:
            continue
        if distinct_nets and len(pad_nets) < 2:
            continue
        res.append(comp)

    if not res:
        raise ValueError(
            f"Demo board {b.name!r} has no matching resistors (net={net!r}, distinct_nets={distinct_nets})."
        )
    return res


def find_copper_window(
    board: BoardGeometry | None = None,
    *,
    fraction: float = 0.6,
) -> dict[str, float]:
    """Return a bounding box ``{x_min, y_min, x_max, y_max}`` with guaranteed non-zero copper coverage."""
    b = load_demo_board() if board is None else board
    xs = [p.x_mm for p in b.pads] + [t.start_mm[0] for t in b.traces] + [t.end_mm[0] for t in b.traces]
    ys = [p.y_mm for p in b.pads] + [t.start_mm[1] for t in b.traces] + [t.end_mm[1] for t in b.traces]
    if not xs or not ys:
        raise ValueError(f"Demo board {b.name!r} has no copper coordinates.")
    x_lo, x_hi = min(xs), max(xs)
    y_lo, y_hi = min(ys), max(ys)
    dx = (x_hi - x_lo) * (1.0 - fraction) * 0.5
    dy = (y_hi - y_lo) * (1.0 - fraction) * 0.5
    return {
        "x_min": round(x_lo + dx, 3),
        "y_min": round(y_lo + dy, 3),
        "x_max": round(x_hi - dx, 3),
        "y_max": round(y_hi - dy, 3),
    }


def find_unfilled_tht_via(board: BoardGeometry | None = None) -> Via:
    """Return a through-hole via with non-zero drill diameter for 3D via FEM tests."""
    b = load_demo_board() if board is None else board
    for via in b.vias:
        if via.drill_mm > 0 and via.diameter_mm > via.drill_mm:
            return via
    raise ValueError(f"Demo board {b.name!r} has no through-hole vias with positive drill/annular ring.")


def component_pads(refdes: str, board: BoardGeometry | None = None) -> list[Pad]:
    """Return all pads belonging to ``refdes``, sorted by pin name."""
    b = load_demo_board() if board is None else board
    pads = sorted(
        (p for p in b.pads if p.refdes == refdes),
        key=lambda p: (len(str(p.pin)), str(p.pin)),
    )
    if not pads:
        raise ValueError(f"Demo board {b.name!r} has no pads for component {refdes!r}.")
    return pads
