"""Controlled Specctra DSN/SES FreeRouting orchestrator.

Provides a deterministic S-expression parser/writer and controlled Specctra `.dsn`
compiler + `.ses` importer so FreeRouting can route remaining low-speed or
anchor-segmented nets without disturbing locked high-speed/differential copper
or bridging across flow-through ESD pins.

All imported routes are emitted strictly as canonical EprjPhys `AdditivePatch`
objects (`PatchKind.ROUTE_ANCHOR_SPAN`, incremental `replace_existing_span=False`).
"""

from __future__ import annotations

import contextlib
import math
import os
import shutil
import subprocess
from collections import defaultdict
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from eprjphys.core.net_classification import is_ground_like_net
from eprjphys.core.units import MIL_TO_MM
from eprjphys.patching.models import AdditivePatch, PatchKind

VIRTUAL_ANCHOR_PREFIX = "__eprj_anchor_"
_UNIT_MM: dict[str, float] = {
    "mm": 1.0,
    "um": 1.0e-3,
    "mil": MIL_TO_MM,
    "inch": 1000.0 * MIL_TO_MM,
    "in": 1000.0 * MIL_TO_MM,
    "cm": 10.0,
}


# ---------------------------------------------------------------------------
# Result Models
# ---------------------------------------------------------------------------
@dataclass(frozen=True, slots=True)
class DsnCompileResult:
    """Result of compiling a controlled Specctra `.dsn` file."""

    dsn_text: str
    excluded_nets: tuple[str, ...] = ()
    locked_track_count: int = 0
    locked_via_count: int = 0
    virtual_pad_ids: tuple[str, ...] = ()
    split_net_map: dict[str, dict[str, str]] = field(default_factory=dict)
    resolution_unit: str = "um"
    resolution_multiplier: float = 10.0
    warnings: tuple[str, ...] = ()

    def to_compact_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "excluded_nets": list(self.excluded_nets),
            "locked_track_count": self.locked_track_count,
            "locked_via_count": self.locked_via_count,
            "virtual_pad_ids": list(self.virtual_pad_ids),
            "split_net_map": {k: dict(v) for k, v in self.split_net_map.items()},
            "resolution": {"unit": self.resolution_unit, "multiplier": self.resolution_multiplier},
        }
        if self.warnings:
            out["warnings"] = list(self.warnings)
        return out


@dataclass(frozen=True, slots=True)
class SesImportResult:
    """Result of importing a FreeRouting `.ses` file into canonical `AdditivePatch` objects."""

    patches: tuple[AdditivePatch, ...] = ()
    merged_nets: tuple[str, ...] = ()
    stripped_virtual_pads: tuple[str, ...] = ()
    track_segment_count: int = 0
    via_count: int = 0
    resolution_unit: str = "um"
    resolution_multiplier: float = 10.0
    warnings: tuple[str, ...] = ()

    def to_compact_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "patches": [p.to_compact_dict() for p in self.patches],
            "merged_nets": list(self.merged_nets),
            "stripped_virtual_pads": list(self.stripped_virtual_pads),
            "track_segment_count": self.track_segment_count,
            "via_count": self.via_count,
            "resolution": {"unit": self.resolution_unit, "multiplier": self.resolution_multiplier},
        }
        if self.warnings:
            out["warnings"] = list(self.warnings)
        return out


@dataclass(frozen=True, slots=True)
class FreeRoutingRunResult:
    """Result of invoking FreeRouting CLI on a `.dsn` -> `.ses` job."""

    ok: bool
    returncode: int
    dsn_path: str
    ses_path: str
    command: tuple[str, ...] = ()
    stdout: str = ""
    stderr: str = ""
    error: str | None = None

    def to_compact_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {
            "ok": self.ok,
            "returncode": self.returncode,
            "dsn_path": self.dsn_path,
            "ses_path": self.ses_path,
            "command": list(self.command),
        }
        if self.error:
            out["error"] = self.error
        return out


# ---------------------------------------------------------------------------
# Specctra S-Expression Tokenizer, Parser, and Writer
# ---------------------------------------------------------------------------
def _tokenize_sexpr(text: str) -> list[str]:
    tokens: list[str] = []
    n = len(text)
    i = 0
    while i < n:
        ch = text[i]
        if ch.isspace():
            i += 1
            continue
        if ch in ("(", ")"):
            tokens.append(ch)
            i += 1
            continue
        if ch == '"':
            # Specctra DSN header declares `(string_quote ")` with a single literal quote atom.
            if (
                tokens
                and tokens[-1].lower() == "string_quote"
                and (i + 1 >= n or text[i + 1].isspace() or text[i + 1] == ")")
            ):
                tokens.append('"')
                i += 1
                continue
            j = i + 1
            buf: list[str] = []
            while j < n:
                cj = text[j]
                if cj == "\\" and j + 1 < n:
                    buf.append(text[j + 1])
                    j += 2
                    continue
                if cj == '"':
                    j += 1
                    break
                buf.append(cj)
                j += 1
            else:
                raise ValueError("Unterminated quoted string in Specctra S-expression.")
            tokens.append("".join(buf))
            i = j
            continue
        if ch == "#":
            # Skip line comments if present outside strings.
            nl = text.find("\n", i)
            i = n if nl < 0 else nl + 1
            continue
        j = i
        while j < n and not text[j].isspace() and text[j] not in ("(", ")", '"'):
            j += 1
        tokens.append(text[i:j])
        i = j
    return tokens


def parse_sexpr(text: str) -> list[Any]:
    """Parse Specctra S-expression text into nested Python lists of strings."""
    tokens = _tokenize_sexpr(text)
    stack: list[list[Any]] = [[]]
    for tok in tokens:
        if tok == "(":
            node: list[Any] = []
            stack[-1].append(node)
            stack.append(node)
        elif tok == ")":
            if len(stack) == 1:
                raise ValueError("Unexpected closing ')' in Specctra S-expression.")
            stack.pop()
        else:
            stack[-1].append(tok)
    if len(stack) != 1:
        raise ValueError("Unclosed '(' in Specctra S-expression.")
    return stack[0]


def _quote_atom(atom: Any) -> str:
    s = str(atom)
    if not s:
        return '""'
    needs_quote = any(c.isspace() or c in '()"#' for c in s)
    if needs_quote:
        escaped = s.replace("\\", "\\\\").replace('"', '\\"')
        return f'"{escaped}"'
    return s


def format_sexpr(expr: Any, *, indent: int = 0) -> str:
    """Format a nested S-expression into deterministic, readable Specctra text."""
    if not isinstance(expr, list):
        return _quote_atom(expr)
    if not expr:
        return "()"
    if (
        len(expr) == 2
        and isinstance(expr[0], str)
        and expr[0].lower() == "string_quote"
        and expr[1] == '"'
    ):
        return '(string_quote ")'
    has_child_list = any(isinstance(item, list) for item in expr)
    if not has_child_list:
        return "(" + " ".join(_quote_atom(item) for item in expr) + ")"

    pad = " " * indent
    child_pad = " " * (indent + 2)
    head_atoms: list[str] = []
    idx = 0
    while idx < len(expr) and not isinstance(expr[idx], list):
        head_atoms.append(_quote_atom(expr[idx]))
        idx += 1
    header = "(" + " ".join(head_atoms)
    lines = [header]
    for item in expr[idx:]:
        if isinstance(item, list):
            lines.append(child_pad + format_sexpr(item, indent=indent + 2))
        else:
            lines.append(child_pad + _quote_atom(item))
    lines.append(pad + ")")
    return "\n".join(lines)


# ---------------------------------------------------------------------------
# Internal S-Expression & Unit Helpers
# ---------------------------------------------------------------------------
def _is_scope(node: Any, name: str) -> bool:
    return (
        isinstance(node, list)
        and bool(node)
        and isinstance(node[0], str)
        and node[0].lower() == name.lower()
    )


def _find_child(parent: list[Any], name: str) -> list[Any] | None:
    for item in parent[1:]:
        if _is_scope(item, name):
            return item
    return None


def _ensure_child(parent: list[Any], name: str) -> list[Any]:
    existing = _find_child(parent, name)
    if existing is not None:
        return existing
    created: list[Any] = [name]
    parent.append(created)
    return created


def _extract_resolution(scope: list[Any]) -> tuple[str, float]:
    """Read `(resolution <unit> <multiplier>)` or `(unit <unit>)` from a DSN/SES scope."""
    res = _find_child(scope, "resolution")
    if res is not None and len(res) >= 3:
        unit = str(res[1]).lower()
        try:
            mult = float(res[2])
        except (TypeError, ValueError):
            mult = 10.0
        if unit in _UNIT_MM and mult > 0.0:
            return unit, mult
    unit_node = _find_child(scope, "unit")
    if unit_node is not None and len(unit_node) >= 2:
        unit = str(unit_node[1]).lower()
        if unit in _UNIT_MM:
            return unit, 1.0
    return "um", 10.0


def _dsn_to_mm(value: float, unit: str, multiplier: float) -> float:
    return float(value) * (_UNIT_MM.get(unit.lower(), 1.0e-3) / max(multiplier, 1.0e-12))


def _mm_to_dsn(value_mm: float, unit: str, multiplier: float) -> str:
    mm_per_unit = _UNIT_MM.get(unit.lower(), 1.0e-3)
    raw = (float(value_mm) / mm_per_unit) * multiplier
    return str(int(round(raw)))


def _get_field(obj: Any, key: str, default: Any = None) -> Any:
    if isinstance(obj, Mapping):
        return obj.get(key, default)
    return getattr(obj, key, default)


def _normalize_anchor_pad_id(raw_id: str) -> str:
    cleaned = str(raw_id).strip()
    if not cleaned:
        raise ValueError("Virtual anchor node_id must be non-empty.")
    if cleaned.startswith(VIRTUAL_ANCHOR_PREFIX):
        return cleaned
    return f"{VIRTUAL_ANCHOR_PREFIX}{cleaned}"


def _normalize_pin_ref(pin_ref: str, known_anchor_ids: set[str]) -> str:
    raw = str(pin_ref).strip()
    if "-" in raw:
        comp, pin = raw.rsplit("-", 1)
        if comp in known_anchor_ids or f"{VIRTUAL_ANCHOR_PREFIX}{comp}" in known_anchor_ids:
            norm = (
                comp if comp.startswith(VIRTUAL_ANCHOR_PREFIX) else f"{VIRTUAL_ANCHOR_PREFIX}{comp}"
            )
            return f"{norm}-{pin}"
        return raw
    if raw in known_anchor_ids:
        return f"{raw}-1"
    prefixed = f"{VIRTUAL_ANCHOR_PREFIX}{raw}"
    if prefixed in known_anchor_ids:
        return f"{prefixed}-1"
    return raw


def _first_signal_layer(pcb_scope: list[Any]) -> str:
    structure = _find_child(pcb_scope, "structure")
    if structure is not None:
        for item in structure[1:]:
            if _is_scope(item, "layer") and len(item) >= 2:
                return str(item[1])
    return "TopLayer"


def _all_signal_layers(pcb_scope: list[Any]) -> list[str]:
    structure = _find_child(pcb_scope, "structure")
    layers: list[str] = []
    if structure is not None:
        for item in structure[1:]:
            if _is_scope(item, "layer") and len(item) >= 2:
                layers.append(str(item[1]))
    return layers or ["TopLayer", "BottomLayer"]


def _placement_side_for_layer(layer: str) -> str:
    ly = layer.lower()
    if "bot" in ly or ly in ("b.cu", "bottom", "bottomlayer", "2"):
        return "back"
    return "front"


def _ensure_padstack(library: list[Any], padstack_name: str, shapes: list[list[Any]]) -> None:
    for item in library[1:]:
        if _is_scope(item, "padstack") and len(item) >= 2 and str(item[1]) == padstack_name:
            return
    ps_node: list[Any] = ["padstack", padstack_name, *shapes, ["attach", "off"]]
    library.append(ps_node)


def _ensure_anchor_image(library: list[Any], image_name: str, padstack_name: str) -> None:
    for item in library[1:]:
        if _is_scope(item, "image") and len(item) >= 2 and str(item[1]) == image_name:
            return
    library.append(["image", image_name, ["pin", padstack_name, "1", "0", "0"]])


def _extract_track_polylines(track: Any) -> list[tuple[str, str, float, list[tuple[float, float]]]]:
    """Normalize a locked track dict/object into ``[(net, layer, width_mm, pts_mm), ...]``."""
    net = str(_get_field(track, "net", "") or "").strip()
    layer = str(_get_field(track, "layer", "TopLayer") or "TopLayer").strip()
    width_mm = float(_get_field(track, "width_mm", 0.2) or 0.2)
    out: list[tuple[str, str, float, list[tuple[float, float]]]] = []

    lines_mm = _get_field(track, "lines_mm")
    if lines_mm:
        for seg in lines_mm:
            if isinstance(seg, (list, tuple)) and len(seg) >= 4:
                seg_w = float(seg[4]) if len(seg) >= 5 else width_mm
                out.append(
                    (
                        net,
                        layer,
                        seg_w,
                        [(float(seg[0]), float(seg[1])), (float(seg[2]), float(seg[3]))],
                    )
                )
        return out

    points_mm = _get_field(track, "points_mm")
    if points_mm and len(points_mm) >= 2:
        pts = [(float(p[0]), float(p[1])) for p in points_mm]
        out.append((net, layer, width_mm, pts))
        return out

    start_mm = _get_field(track, "start_mm")
    end_mm = _get_field(track, "end_mm")
    if start_mm is not None and end_mm is not None:
        out.append(
            (
                net,
                layer,
                width_mm,
                [(float(start_mm[0]), float(start_mm[1])), (float(end_mm[0]), float(end_mm[1]))],
            )
        )
    return out


# ---------------------------------------------------------------------------
# Controlled Specctra DSN Compiler
# ---------------------------------------------------------------------------
def compile_controlled_dsn(
    dsn_text: str,
    *,
    locked_tracks: Sequence[dict[str, Any]] = (),
    locked_vias: Sequence[dict[str, Any]] = (),
    exclude_nets: Sequence[str] = (),
    virtual_anchors: Sequence[dict[str, Any]] = (),
    split_spans: Sequence[dict[str, Any]] = (),
    exclude_gnd: bool = True,
) -> DsnCompileResult:
    """Compile a controlled Specctra `.dsn` with locked copper, exclusions, and virtual anchors.

    1. Injects `locked_tracks` and `locked_vias` into `(wiring ... (protect fixed))` as obstacles.
    2. Strips `exclude_nets` (and ground nets when `exclude_gnd=True`) from `(network ...)` so
       FreeRouting never sees open airwires for completed or flow-through-ESD nets.
    3. Materializes intermediate `virtual_anchors` as zero-drill SMD pads (`__eprj_anchor_<id>`)
       in `(library ...)` + `(placement ...)`, and splits parent nets declared in `split_spans`
       into per-span sub-nets (`<Net>__trunk`, `<Net>__branch_k`) with dedicated netclasses.
    """
    parsed = parse_sexpr(dsn_text)
    pcb_scope = next((node for node in parsed if _is_scope(node, "pcb")), None)
    if pcb_scope is None:
        raise ValueError("Invalid Specctra DSN: missing top-level (pcb ...) scope.")

    unit, mult = _extract_resolution(pcb_scope)
    default_layer = _first_signal_layer(pcb_scope)
    all_layers = _all_signal_layers(pcb_scope)

    placement = _ensure_child(pcb_scope, "placement")
    library = _ensure_child(pcb_scope, "library")
    network = _ensure_child(pcb_scope, "network")
    wiring = _ensure_child(pcb_scope, "wiring")

    warnings: list[str] = []

    # 1. Materialize virtual anchors as zero-drill SMD pads in (library ...) and (placement ...)
    virtual_pad_ids: list[str] = []
    known_anchor_ids: set[str] = set()
    for anchor in virtual_anchors:
        raw_id = _get_field(anchor, "node_id") or _get_field(anchor, "id")
        if not raw_id:
            warnings.append("Skipped virtual_anchor entry without node_id.")
            continue
        pad_id = _normalize_anchor_pad_id(str(raw_id))
        x_mm = float(_get_field(anchor, "x_mm", 0.0))
        y_mm = float(_get_field(anchor, "y_mm", 0.0))
        layer = str(_get_field(anchor, "layer", default_layer) or default_layer)
        pad_size_mm = max(0.05, float(_get_field(anchor, "pad_size_mm", 0.15) or 0.15))

        size_dsn = _mm_to_dsn(pad_size_mm, unit, mult)
        padstack_name = f"__eprj_pad_{layer}_{int(round(pad_size_mm * 1000))}"
        image_name = f"__eprj_anchor_img_{layer}_{int(round(pad_size_mm * 1000))}"
        _ensure_padstack(library, padstack_name, [["shape", ["circle", layer, size_dsn]]])
        _ensure_anchor_image(library, image_name, padstack_name)

        side = _placement_side_for_layer(layer)
        placement.append(
            [
                "component",
                image_name,
                [
                    "place",
                    pad_id,
                    _mm_to_dsn(x_mm, unit, mult),
                    _mm_to_dsn(y_mm, unit, mult),
                    side,
                    "0",
                    ["lock_type", "position"],
                ],
            ]
        )
        virtual_pad_ids.append(pad_id)
        known_anchor_ids.add(pad_id)

    # 2. Compute nets to exclude from (network ...)
    excluded_set: set[str] = {str(n).strip() for n in exclude_nets if str(n).strip()}
    split_parent_nets: set[str] = set()
    for sp in split_spans:
        pnet = str(_get_field(sp, "parent_net") or _get_field(sp, "net") or "").strip()
        if pnet:
            split_parent_nets.add(pnet)

    actually_excluded: list[str] = []
    if exclude_gnd:
        for item in network[1:]:
            if _is_scope(item, "net") and len(item) >= 2:
                n_name = str(item[1])
                if is_ground_like_net(n_name):
                    excluded_set.add(n_name)

    nets_to_strip = excluded_set | split_parent_nets

    # Strip excluded and split parent nets from (network (net ...)) and (network (class ...))
    new_network_children: list[Any] = [network[0]]
    for item in network[1:]:
        if _is_scope(item, "net") and len(item) >= 2:
            n_name = str(item[1])
            if n_name in nets_to_strip:
                if n_name in excluded_set and n_name not in actually_excluded:
                    actually_excluded.append(n_name)
                continue
            new_network_children.append(item)
        elif _is_scope(item, "class") and len(item) >= 2:
            cls_name = item[1]
            filtered_cls: list[Any] = ["class", cls_name]
            for child in item[2:]:
                if isinstance(child, list) or str(child) not in nets_to_strip:
                    filtered_cls.append(child)
            new_network_children.append(filtered_cls)
        else:
            new_network_children.append(item)
    network[:] = new_network_children

    # 3. Emit split span sub-nets and per-span width/clearance netclasses in (network ...)
    split_net_map: dict[str, dict[str, str]] = {}
    branch_counters: dict[str, int] = defaultdict(int)
    for sp in split_spans:
        parent_net = str(_get_field(sp, "parent_net") or _get_field(sp, "net") or "").strip()
        if not parent_net:
            warnings.append("Skipped split_span entry without parent_net.")
            continue
        role = str(_get_field(sp, "role", "trunk") or "trunk").strip()
        span_id = str(_get_field(sp, "span_id", "") or "").strip()
        explicit_sub = str(_get_field(sp, "sub_net", "") or "").strip()
        if explicit_sub:
            sub_net = explicit_sub
        elif role == "trunk":
            sub_net = f"{parent_net}__trunk"
            if sub_net in split_net_map:
                branch_counters[f"{parent_net}__trunk"] += 1
                sub_net = f"{parent_net}__trunk_{branch_counters[f'{parent_net}__trunk']}"
        else:
            branch_counters[f"{parent_net}__{role}"] += 1
            sub_net = f"{parent_net}__{role}_{branch_counters[f'{parent_net}__{role}']}"

        raw_pins = _get_field(sp, "pins") or ()
        norm_pins = [
            _normalize_pin_ref(str(p), known_anchor_ids) for p in raw_pins if str(p).strip()
        ]
        if len(norm_pins) < 2:
            warnings.append(f"split_span {sub_net!r} has fewer than 2 pins ({norm_pins!r}).")

        network.append(["net", sub_net, ["pins", *norm_pins]])

        width_mm = _get_field(sp, "width_mm")
        clearance_mm = _get_field(sp, "clearance_mm")
        if width_mm is not None or clearance_mm is not None:
            rule_node: list[Any] = ["rule"]
            if width_mm is not None:
                rule_node.append(["width", _mm_to_dsn(float(width_mm), unit, mult)])
            if clearance_mm is not None:
                rule_node.append(["clearance", _mm_to_dsn(float(clearance_mm), unit, mult)])
            network.append(["class", f"__eprj_cls_{sub_net}", sub_net, rule_node])

        split_net_map[sub_net] = {
            "parent_net": parent_net,
            "span_id": span_id or sub_net,
            "role": role,
        }

    # 4. Inject locked tracks into (wiring ... (protect fixed)) as hard obstacles
    locked_track_count = 0
    for tr in locked_tracks:
        for net, layer, width_mm, pts in _extract_track_polylines(tr):
            if len(pts) < 2:
                continue
            path_node: list[Any] = ["path", layer, _mm_to_dsn(width_mm, unit, mult)]
            for x_mm, y_mm in pts:
                path_node.append(_mm_to_dsn(x_mm, unit, mult))
                path_node.append(_mm_to_dsn(y_mm, unit, mult))
            wire_node: list[Any] = ["wire", path_node]
            if net:
                wire_node.append(["net", net])
            wire_node.append(["type", "protect"])
            wire_node.append(["protect", "fixed"])
            wiring.append(wire_node)
            locked_track_count += 1

    # 5. Inject locked vias into (wiring ... (protect fixed)) as hard obstacles
    locked_via_count = 0
    for via in locked_vias:
        net = str(_get_field(via, "net", "") or "").strip()
        x_mm = float(_get_field(via, "x_mm", 0.0))
        y_mm = float(_get_field(via, "y_mm", 0.0))
        pad_mm = float(_get_field(via, "pad_mm", 0.6) or 0.6)
        drill_mm = float(_get_field(via, "drill_mm", 0.3) or 0.3)
        padstack_name = str(
            _get_field(via, "padstack")
            or f"__eprj_via_{int(round(pad_mm * 1000))}_{int(round(drill_mm * 1000))}"
        )
        pad_dsn = _mm_to_dsn(pad_mm, unit, mult)
        via_shapes = [["shape", ["circle", ly, pad_dsn]] for ly in all_layers]
        _ensure_padstack(library, padstack_name, via_shapes)

        via_node: list[Any] = [
            "via",
            padstack_name,
            _mm_to_dsn(x_mm, unit, mult),
            _mm_to_dsn(y_mm, unit, mult),
        ]
        if net:
            via_node.append(["net", net])
        via_node.append(["type", "protect"])
        via_node.append(["protect", "fixed"])
        wiring.append(via_node)
        locked_via_count += 1

    compiled_text = "\n".join(format_sexpr(node) for node in parsed) + "\n"
    return DsnCompileResult(
        dsn_text=compiled_text,
        excluded_nets=tuple(sorted(set(actually_excluded) | excluded_set)),
        locked_track_count=locked_track_count,
        locked_via_count=locked_via_count,
        virtual_pad_ids=tuple(virtual_pad_ids),
        split_net_map=split_net_map,
        resolution_unit=unit,
        resolution_multiplier=mult,
        warnings=tuple(warnings),
    )


# ---------------------------------------------------------------------------
# Specctra SES Importer -> Canonical ROUTE_ANCHOR_SPAN AdditivePatches
# ---------------------------------------------------------------------------
def _parse_ses_padstacks(
    library_out: list[Any] | None,
    unit: str,
    mult: float,
) -> dict[str, tuple[float, float, str, str]]:
    """Map padstack name -> ``(pad_mm, drill_mm, start_layer, end_layer)``."""
    out: dict[str, tuple[float, float, str, str]] = {}
    if library_out is None:
        return out
    for item in library_out[1:]:
        if not _is_scope(item, "padstack") or len(item) < 2:
            continue
        name = str(item[1])
        layers: list[str] = []
        diams_mm: list[float] = []
        for sub in item[2:]:
            if _is_scope(sub, "shape") and len(sub) >= 2 and isinstance(sub[1], list):
                geom = sub[1]
                if _is_scope(geom, "circle") and len(geom) >= 4:
                    layers.append(str(geom[1]))
                    with contextlib.suppress(TypeError, ValueError):
                        diams_mm.append(_dsn_to_mm(float(geom[2]), unit, mult))
                elif _is_scope(geom, "rect") and len(geom) >= 6:
                    layers.append(str(geom[1]))
                    try:
                        dx = abs(float(geom[4]) - float(geom[2]))
                        dy = abs(float(geom[5]) - float(geom[3]))
                        diams_mm.append(_dsn_to_mm(max(dx, dy), unit, mult))
                    except (TypeError, ValueError):
                        pass
        pad_mm = max(diams_mm) if diams_mm else 0.6
        drill_mm = round(max(0.15, min(0.5 * pad_mm, pad_mm - 0.2)), 4)
        start_ly = layers[0] if layers else "TopLayer"
        end_ly = layers[-1] if layers else "BottomLayer"
        out[name] = (round(pad_mm, 4), drill_mm, start_ly, end_ly)
    return out


def parse_ses_to_patches(
    ses_text: str,
    *,
    split_net_map: Mapping[str, str | Mapping[str, str]] | None = None,
    virtual_pad_ids: Sequence[str] = (),
    lock: bool = False,
) -> SesImportResult:
    """Parse a FreeRouting `.ses` file into incremental `ROUTE_ANCHOR_SPAN` `AdditivePatch` objects.

    - Merges split sub-nets (from `split_net_map`) back into their original net names.
    - Strips temporary `__eprj_anchor_*` virtual pad placements/references.
    - Converts all coordinates from SES resolution units to mm.
    - Emits canonical `AdditivePatch(kind=PatchKind.ROUTE_ANCHOR_SPAN)` with
      `replace_existing_span=False` (strictly incremental; never wipes existing copper).
    """
    parsed = parse_sexpr(ses_text)
    session_scope = next((node for node in parsed if _is_scope(node, "session")), None)
    if session_scope is None:
        raise ValueError("Invalid Specctra SES: missing top-level (session ...) scope.")

    routes_scope = _find_child(session_scope, "routes")
    if routes_scope is None:
        return SesImportResult(warnings=("No (routes ...) scope found in SES file.",))

    unit, mult = _extract_resolution(routes_scope)
    if _find_child(routes_scope, "resolution") is None:
        unit, mult = _extract_resolution(session_scope)

    # Identify any temporary virtual pads present in SES (placement ...)
    target_virtual_ids = {str(v).strip() for v in virtual_pad_ids if str(v).strip()}
    stripped_virtual_pads: list[str] = []
    placement_scope = _find_child(session_scope, "placement")
    if placement_scope is not None:
        for comp in placement_scope[1:]:
            if not _is_scope(comp, "component"):
                continue
            for pl in comp[2:]:
                if _is_scope(pl, "place") and len(pl) >= 2:
                    pid = str(pl[1])
                    if (
                        pid in target_virtual_ids or pid.startswith(VIRTUAL_ANCHOR_PREFIX)
                    ) and pid not in stripped_virtual_pads:
                        stripped_virtual_pads.append(pid)

    padstacks = _parse_ses_padstacks(_find_child(routes_scope, "library_out"), unit, mult)
    network_out = _find_child(routes_scope, "network_out")
    if network_out is None:
        return SesImportResult(
            stripped_virtual_pads=tuple(stripped_virtual_pads),
            resolution_unit=unit,
            resolution_multiplier=mult,
            warnings=("No (network_out ...) scope found in SES file.",),
        )

    # Accumulate tracks and vias grouped by merged original net name.
    tracks_by_net_layer_w: dict[str, dict[tuple[str, float], list[list[float]]]] = defaultdict(
        lambda: defaultdict(list)
    )
    vias_by_net: dict[str, list[dict[str, Any]]] = defaultdict(list)
    span_meta_by_net: dict[str, tuple[str, str]] = {}
    warnings: list[str] = []
    total_segs = 0
    total_vias = 0

    for item in network_out[1:]:
        if not _is_scope(item, "net") or len(item) < 2:
            continue
        raw_net = str(item[1])
        parent_net = raw_net
        span_id = f"ses-{raw_net}"
        role = "trunk"

        if split_net_map and raw_net in split_net_map:
            mapping_val = split_net_map[raw_net]
            if isinstance(mapping_val, Mapping):
                parent_net = str(mapping_val.get("parent_net") or raw_net)
                span_id = str(mapping_val.get("span_id") or f"ses-{parent_net}")
                role = str(mapping_val.get("role") or "trunk")
            else:
                parent_net = str(mapping_val)
                span_id = f"ses-{parent_net}"

        span_meta_by_net.setdefault(parent_net, (span_id, role))

        for child in item[2:]:
            if _is_scope(child, "wire"):
                path_node = _find_child(child, "path")
                if path_node is None or len(path_node) < 7:
                    continue
                layer = str(path_node[1])
                try:
                    width_mm = round(_dsn_to_mm(float(path_node[2]), unit, mult), 4)
                    coords = [float(v) for v in path_node[3:]]
                except (TypeError, ValueError):
                    warnings.append(f"Skipped malformed wire path on net {raw_net!r}.")
                    continue
                if len(coords) < 4 or len(coords) % 2 != 0:
                    continue
                pts = [
                    (
                        round(_dsn_to_mm(coords[i], unit, mult), 4),
                        round(_dsn_to_mm(coords[i + 1], unit, mult), 4),
                    )
                    for i in range(0, len(coords), 2)
                ]
                for (sx, sy), (ex, ey) in zip(pts, pts[1:], strict=False):
                    if math.hypot(ex - sx, ey - sy) <= 1.0e-6:
                        continue
                    tracks_by_net_layer_w[parent_net][(layer, width_mm)].append([sx, sy, ex, ey])
                    total_segs += 1
            elif _is_scope(child, "via") and len(child) >= 4:
                ps_name = str(child[1])
                try:
                    vx = round(_dsn_to_mm(float(child[2]), unit, mult), 4)
                    vy = round(_dsn_to_mm(float(child[3]), unit, mult), 4)
                except (TypeError, ValueError):
                    warnings.append(f"Skipped malformed via on net {raw_net!r}.")
                    continue
                pad_mm, drill_mm, start_ly, end_ly = padstacks.get(
                    ps_name, (0.6, 0.3, "TopLayer", "BottomLayer")
                )
                vias_by_net[parent_net].append(
                    {
                        "net": parent_net,
                        "x_mm": vx,
                        "y_mm": vy,
                        "drill_mm": drill_mm,
                        "pad_mm": pad_mm,
                        "start_layer": start_ly,
                        "end_layer": end_ly,
                    }
                )
                total_vias += 1

    patches: list[AdditivePatch] = []
    merged_nets = sorted(set(tracks_by_net_layer_w) | set(vias_by_net))
    for idx, net in enumerate(merged_nets, start=1):
        net_tracks: list[dict[str, Any]] = []
        primary_layer = "TopLayer"
        best_count = -1
        for (layer, width_mm), segs in sorted(tracks_by_net_layer_w.get(net, {}).items()):
            if not segs:
                continue
            net_tracks.append(
                {
                    "net": net,
                    "layer": layer,
                    "width_mm": width_mm,
                    "lines_mm": segs,
                    "arcs_mm": [],
                }
            )
            if len(segs) > best_count:
                best_count = len(segs)
                primary_layer = layer
        net_vias = vias_by_net.get(net, [])
        if not net_tracks and not net_vias:
            continue

        span_id, role = span_meta_by_net.get(net, (f"ses-{net}", "trunk"))
        patches.append(
            AdditivePatch(
                patch_id=f"ses-route-{net}-{idx}",
                kind=PatchKind.ROUTE_ANCHOR_SPAN,
                net=net,
                layer=primary_layer,
                params={
                    "span_id": span_id,
                    "role": role,
                    "lock": bool(lock),
                    "replace_existing_span": False,
                    "tracks_mm": net_tracks,
                    "vias_mm": net_vias,
                },
                rationale=(
                    f"Imported incremental FreeRouting SES route for {net} "
                    f"({sum(len(t['lines_mm']) for t in net_tracks)} segments, "
                    f"{len(net_vias)} vias)."
                ),
            )
        )

    return SesImportResult(
        patches=tuple(patches),
        merged_nets=tuple(merged_nets),
        stripped_virtual_pads=tuple(stripped_virtual_pads),
        track_segment_count=total_segs,
        via_count=total_vias,
        resolution_unit=unit,
        resolution_multiplier=mult,
        warnings=tuple(warnings),
    )


# ---------------------------------------------------------------------------
# FreeRouting CLI Discovery & Execution
# ---------------------------------------------------------------------------
def _cmd_for_path(path: Path) -> list[str] | None:
    if not path.is_file():
        return None
    if path.suffix.lower() == ".jar":
        java = shutil.which("java")
        if not java:
            return None
        return [java, "-jar", str(path)]
    return [str(path)]


def discover_freerouting_bin(explicit_path: str | Path | None = None) -> list[str] | None:
    """Discover a local FreeRouting CLI executable or `.jar` launcher."""
    if explicit_path is not None:
        return _cmd_for_path(Path(explicit_path))

    for env_key in ("FREEROUTING_BIN", "FREEROUTING_JAR"):
        env_val = os.environ.get(env_key, "").strip()
        if env_val:
            cmd = _cmd_for_path(Path(env_val))
            if cmd:
                return cmd

    for exe_name in ("freerouting", "freerouting-cli", "FreeRouting"):
        found = shutil.which(exe_name)
        if found:
            return [found]

    # Common local JAR/binary locations
    home = Path.home()
    candidates = [
        *sorted(home.glob("freerouting*.jar")),
        *(
            sorted((home / "Downloads").glob("freerouting*.jar"))
            if (home / "Downloads").is_dir()
            else ()
        ),
        Path("C:/Program Files/FreeRouting/freerouting.exe"),
        Path("/usr/local/bin/freerouting"),
    ]
    for cand in candidates:
        cmd = _cmd_for_path(cand)
        if cmd:
            return cmd
    return None


def run_freerouting_cli(
    dsn_path: str | Path,
    ses_path: str | Path,
    *,
    freerouting_bin: Sequence[str] | str | Path | None = None,
    max_passes: int = 20,
    timeout_s: int = 120,
) -> FreeRoutingRunResult:
    """Execute FreeRouting CLI headlessly on `dsn_path` -> `ses_path`."""
    dsn_str = str(dsn_path)
    ses_str = str(ses_path)

    if isinstance(freerouting_bin, (list, tuple)):
        cmd_prefix = [str(c) for c in freerouting_bin if str(c)]
    elif isinstance(freerouting_bin, (str, Path)):
        cmd_prefix = discover_freerouting_bin(freerouting_bin) or []
    else:
        cmd_prefix = discover_freerouting_bin() or []

    if not cmd_prefix:
        return FreeRoutingRunResult(
            ok=False,
            returncode=-1,
            dsn_path=dsn_str,
            ses_path=ses_str,
            error=(
                "FreeRouting binary not found. Set FREEROUTING_BIN/FREEROUTING_JAR "
                "or pass explicit_path."
            ),
        )

    cmd = [*cmd_prefix, "-de", dsn_str, "-do", ses_str, "-mp", str(max(1, int(max_passes)))]
    try:
        proc = subprocess.run(
            cmd,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            capture_output=True,
            text=True,
            timeout=max(1, int(timeout_s)),
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        return FreeRoutingRunResult(
            ok=False,
            returncode=-1,
            dsn_path=dsn_str,
            ses_path=ses_str,
            command=tuple(cmd),
            stdout=str(exc.stdout or ""),
            stderr=str(exc.stderr or ""),
            error=f"FreeRouting timed out after {timeout_s}s.",
        )
    except OSError as exc:
        return FreeRoutingRunResult(
            ok=False,
            returncode=-1,
            dsn_path=dsn_str,
            ses_path=ses_str,
            command=tuple(cmd),
            error=f"Failed to launch FreeRouting: {exc}",
        )

    ses_exists = Path(ses_path).is_file()
    ok = proc.returncode == 0 and ses_exists
    err = None
    if not ok:
        if proc.returncode != 0:
            err = f"FreeRouting exited with code {proc.returncode}."
        elif not ses_exists:
            err = f"FreeRouting exited 0 but did not produce {ses_str}."

    return FreeRoutingRunResult(
        ok=ok,
        returncode=int(proc.returncode),
        dsn_path=dsn_str,
        ses_path=ses_str,
        command=tuple(cmd),
        stdout=proc.stdout or "",
        stderr=proc.stderr or "",
        error=err,
    )
