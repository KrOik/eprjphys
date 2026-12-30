"""KiCad sidecar project (`.kicad_pro`) and schematic (`.kicad_sch`) enrichment."""

from __future__ import annotations

import json
import math
import re
from dataclasses import replace
from fnmatch import fnmatchcase
from pathlib import Path

from eprjphys.adapters.format_errors import describe_error
from eprjphys.core.device_fields import device_attributes
from eprjphys.core.interface_profiles import parse_net_class
from eprjphys.core.ir import AssemblyVariantSpec, BoardDesignRules, BoardGeometry
from eprjphys.formats.kicad_sexpr import (
    SExpr,
    parse_sexpr,
)
from eprjphys.formats.kicad_sexpr import (
    atoms as _atoms,
)
from eprjphys.formats.kicad_sexpr import (
    child as _child,
)
from eprjphys.formats.kicad_sexpr import (
    child_str as _child_str,
)
from eprjphys.formats.kicad_sexpr import (
    children as _children,
)
from eprjphys.formats.kicad_sexpr import (
    footprint_text as _footprint_text,
)
from eprjphys.formats.kicad_sexpr import (
    head as _head,
)

_SCH_UNIT_TAG_RE = re.compile(r"_(\d+)_\d+$")


def resolve_source_path(path: Path) -> Path:
    """Resolve a KiCad project directory, `.kicad_pro`, or `.kicad_pcb` path to `.kicad_pcb`."""
    if path.is_dir():
        candidates = sorted(path.glob("*.kicad_pcb"))
        if not candidates:
            raise FileNotFoundError(f"No .kicad_pcb board file found inside directory: {path}")
        return max(candidates, key=lambda p: (p.stat().st_size, p.name))
    if path.suffix.lower() == ".kicad_pro":
        sibling = path.with_suffix(".kicad_pcb")
        if not sibling.is_file():
            raise FileNotFoundError(f"No board file {sibling.name} next to project {path.name}")
        return sibling
    return path


_resolve_source_path = resolve_source_path


def _pos_rule_mm(value: object) -> float | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    val = float(value)
    return val if math.isfinite(val) and val > 0.0 else None


def _project_data(board: BoardGeometry, root: list[SExpr], path: Path) -> None:
    project_data: dict = {}
    if path.is_file():
        try:
            loaded = json.loads(path.read_text(encoding="utf-8-sig"))
            if isinstance(loaded, dict):
                project_data = loaded
            else:
                board.parse_warnings.append(
                    f"Invalid KiCad net settings in {path.name}: expected a JSON object."
                )
        except (ValueError, OSError) as exc:
            board.parse_warnings.append(
                f"Invalid KiCad net settings ({path.name}): {describe_error(exc)}"
            )
    raw_settings = project_data.get("net_settings")
    settings = raw_settings if isinstance(raw_settings, dict) else {}
    classes = {
        c["name"]: c
        for c in (settings.get("classes") or [])
        if isinstance(c, dict) and c.get("name")
    }
    assigned = settings.get("netclass_assignments") or {}
    patterns = settings.get("netclass_patterns") or []
    members = {n: set(c.get("nets") or []) for n, c in classes.items()}
    for net in board.nets:
        names = assigned.get(net) or []
        if isinstance(names, str):
            names = [names]
        if not names:
            names = [
                p["netclass"]
                for p in patterns
                if isinstance(p, dict)
                and p.get("netclass")
                and fnmatchcase(net, p.get("pattern", ""))
            ]
        for n in names:
            members.setdefault(n, set()).add(net)
    for n, ns in sorted(members.items(), key=lambda x: (x[0] == "Default", x[0])):
        if n == "Default":
            ns.update(set(board.nets) - set().union(*members.values()))
        board.net_classes.append(parse_net_class(n, ns, classes.get(n)))

    board_cfg = project_data.get("board")
    design_cfg = board_cfg.get("design_settings") if isinstance(board_cfg, dict) else None
    rules_cfg = design_cfg.get("rules") if isinstance(design_cfg, dict) else None
    if not isinstance(rules_cfg, dict):
        rules_cfg = {}
    default_cls = classes.get("Default") if isinstance(classes.get("Default"), dict) else {}
    default_clearance_mm = _pos_rule_mm(default_cls.get("clearance"))
    default_trace_width_mm = _pos_rule_mm(default_cls.get("track_width"))
    default_via_pad_mm = _pos_rule_mm(default_cls.get("via_diameter"))
    default_via_drill_mm = _pos_rule_mm(default_cls.get("via_drill"))
    min_clearance_mm = _pos_rule_mm(rules_cfg.get("min_clearance"))
    if min_clearance_mm is None:
        min_clearance_mm = default_clearance_mm
    min_trace_width_mm = _pos_rule_mm(rules_cfg.get("min_track_width"))
    if min_trace_width_mm is None:
        min_trace_width_mm = default_trace_width_mm
    min_via_pad_mm = _pos_rule_mm(rules_cfg.get("min_via_diameter"))
    if min_via_pad_mm is None:
        min_via_pad_mm = default_via_pad_mm
    min_via_drill_mm = _pos_rule_mm(rules_cfg.get("min_through_hole_diameter"))
    if min_via_drill_mm is None:
        min_via_drill_mm = default_via_drill_mm
    edge_clearance_mm = _pos_rule_mm(rules_cfg.get("min_copper_edge_clearance"))
    hole_clearance_mm = _pos_rule_mm(rules_cfg.get("min_hole_clearance"))
    min_annular_ring_mm = _pos_rule_mm(rules_cfg.get("min_via_annular_width"))
    if any(
        val is not None
        for val in (
            min_via_drill_mm,
            default_via_drill_mm,
            min_via_pad_mm,
            default_via_pad_mm,
            min_clearance_mm,
            hole_clearance_mm,
            min_trace_width_mm,
            default_trace_width_mm,
            edge_clearance_mm,
            min_annular_ring_mm,
        )
    ):
        board.design_rules = BoardDesignRules(
            min_via_drill_mm=min_via_drill_mm,
            default_via_drill_mm=default_via_drill_mm,
            min_via_pad_mm=min_via_pad_mm,
            default_via_pad_mm=default_via_pad_mm,
            min_clearance_mm=min_clearance_mm,
            hole_clearance_mm=hole_clearance_mm,
            min_trace_width_mm=min_trace_width_mm,
            default_trace_width_mm=default_trace_width_mm,
            source="kicad_pro",
            edge_clearance_mm=edge_clearance_mm,
            min_annular_ring_mm=min_annular_ring_mm,
        )
    variants: dict[str, tuple[list[str], list[str], dict[str, dict[str, str]]]] = {}
    for node in [root, *_children(root, "footprint")]:
        ref = _footprint_text(node, "reference")
        for v in [
            *_children(node, "variant"),
            *_children(_child(node, "variants") or [], "variant"),
        ]:
            name = _child_str(v, "name") or next(iter(_atoms(v)), "")
            if not name:
                continue
            dnp, fitted, fields = variants.setdefault(name, ([], [], {}))
            if not ref:
                continue
            if _child(v, "dnp"):
                (dnp if _child_str(v, "dnp") != "no" else fitted).append(ref)
            fields[ref] = {
                _child_str(f, "name"): _child_str(f, "value") or ""
                for f in _children(v, "field")
                if _child_str(f, "name")
            }
    board.variants = [
        AssemblyVariantSpec(name, tuple(a), tuple(b), fields)
        for name, (a, b, fields) in sorted(variants.items())
    ]


def _schematic_fields(board: BoardGeometry, path: Path) -> None:
    """Read only the matched local sheet; never follow embedded paths or infer PCB nets."""
    if not path.is_file():
        return
    try:
        parsed = parse_sexpr(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as exc:
        board.parse_warnings.append(
            f"Cannot read optional KiCad schematic; using PCB properties "
            f"({path.name}: {describe_error(exc)})."
        )
        return
    root = next((n for n in parsed if _head(n) == "kicad_sch"), [])
    libs = {
        s[1]: s
        for s in _children(_child(root, "lib_symbols") or [], "symbol")
        if len(s) > 1 and isinstance(s[1], str)
    }
    parts = {c.refdes: c for c in board.components}
    for symbol in _children(root, "symbol"):
        props = {a[0]: a[1] for p in _children(symbol, "property") if len(a := _atoms(p)) >= 2}
        ref = props.get("Reference")
        comp = parts.get(ref)
        if not comp:
            continue
        # A stale schematic must not overwrite a changed PCB part.
        attrs = device_attributes(props)
        pcb = device_attributes(comp.attributes)
        if any(
            pcb.get(k) and attrs.get(k) and pcb[k] != attrs[k]
            for k in ("model", "supplier_part", "value")
        ):
            continue
        key = _child_str(symbol, "lib_id") or ""
        lib = libs.get(key, [])
        unit = _child_str(symbol, "unit") or "1"
        names: dict[str, str] = {}
        types: dict[str, str] = {}
        for sub in [lib, *_children(lib, "symbol")]:
            tag = next(iter(_atoms(sub)), "")
            match = _SCH_UNIT_TAG_RE.search(tag)
            if match and match[1] not in {"0", unit}:
                continue
            for pin in _children(sub, "pin"):
                number = _child_str(pin, "number")
                if number:
                    names[number] = _child_str(pin, "name") or ""
                    types[number] = next(iter(_atoms(pin)), "unspecified")
        parts[ref] = replace(
            comp,
            value=comp.value or attrs.get("value", ""),
            attributes={**attrs, **pcb, **comp.attributes},
            pin_functions=names | comp.pin_functions,
            pin_types=types | comp.pin_types,
            dnp=comp.dnp or _child_str(symbol, "dnp") == "yes",
        )
    board.components = [parts[comp.refdes] for comp in board.components]


__all__ = [
    "_footprint_text",
    "_pos_rule_mm",
    "_project_data",
    "_resolve_source_path",
    "_schematic_fields",
    "resolve_source_path",
]
