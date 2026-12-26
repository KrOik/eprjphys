"""Resolve named circuit roles to exact component/pad IDs, without interpolation."""

from __future__ import annotations

from .pad_probes import MAX_PAIRS, PadIndex, fields, items

_TEMPLATES = {
    "ldo": [
        {"kind": "bypass", "part": "cin", "pins": ["vin", "gnd"]},
        {"kind": "bypass", "part": "cout", "pins": ["vout", "gnd"]},
    ],
    "gate-drive": [
        {"kind": "link", "pins": ["drive", "gate"]},
        {"kind": "link", "pins": ["return", "source"]},
    ],
    "gate-resistor": [
        {"kind": "series", "part": "resistor", "pins": ["drive", "gate"]},
        {"kind": "link", "pins": ["return", "source"]},
    ],
    "inline-pair": [
        {
            "kind": "differential",
            "pins": ["from_p", "to_p", "from_n", "to_n"],
            "through": ["tap_p", "tap_n"],
            "reference": "reference",
        }
    ],
}
_FIELDS = ("part", "pins", "contacts", "through", "reference")


def _symbols(template):
    if not isinstance(template, dict) or not {"kind", "pins"} <= template.keys():
        raise ValueError("Expected a connection template with kind and pins.")
    if template.keys() - {"kind", *_FIELDS}:
        raise ValueError("Use only role keys in templates. Set joint width at the top level.")
    for name in _FIELDS:
        if name in template:
            value = template[name]
            for role in (
                items(value, name, 32) if name in ("pins", "contacts", "through") else [value]
            ):
                if not isinstance(role, str) or not role or role != role.strip():
                    raise ValueError("Expected a non-empty role name.")
                yield role


def _resolve(template, group):
    result = {"kind": template["kind"]}
    for key in _FIELDS:
        if key in template:
            role = template[key]
            result[key] = [group[r] for r in role] if isinstance(role, list) else group[role]
    return result


def expand_channels(index: PadIndex, recipe: dict):
    """Yield concrete recipes in group order. Every binding is checked again by the solver."""
    fields(recipe, "channels", {"kind", "template", "groups"}, ("width_mm", "clearance_mm"))
    groups = items(recipe["groups"], "groups", MAX_PAIRS)
    name = recipe["template"]
    if isinstance(name, str):
        if name not in _TEMPLATES:
            raise ValueError(
                f"Choose a channel template from {sorted(_TEMPLATES)} or supply a list."
            )
        templates = _TEMPLATES[name]
    else:
        templates = items(name, "template", MAX_PAIRS)
    if not 1 <= len(groups) * len(templates) <= MAX_PAIRS:
        raise ValueError(f"Expected 1 to {MAX_PAIRS} expanded connections.")
    if "clearance_mm" in recipe and "width_mm" not in recipe:
        raise ValueError("clearance_mm requires width_mm.")
    roles = {role for template in templates for role in _symbols(template)}
    seen = set()
    for i, group in enumerate(groups):
        fields(group, f"groups[{i}]", roles)
        if any(not isinstance(v, str) or not v.strip() for v in group.values()):
            raise ValueError(f"groups[{i}]: bind each role to an exact ID.")
        key = tuple(sorted(group.items()))
        if key in seen:
            raise ValueError(f"groups[{i}]: repeated channel.")
        seen.add(key)
        if name == "ldo":
            try:
                vin, vout, gnd = (index.pad(group[k]) for k in ("vin", "vout", "gnd"))
            except ValueError as exc:
                raise ValueError(f"groups[{i}]: {exc}") from exc
            if (
                len({vin.refdes, vout.refdes, gnd.refdes}) != 1
                or len({vin.net, vout.net, gnd.net}) != 3
                or group["cin"] == group["cout"]
            ):
                raise ValueError(
                    f"groups[{i}]: LDO needs one device, three distinct nets and two capacitors."
                )
        if name in ("gate-drive", "gate-resistor"):
            try:
                drive, ret, gate, source = (
                    index.pad(group[k]) for k in ("drive", "return", "gate", "source")
                )
            except ValueError as exc:
                raise ValueError(f"groups[{i}]: {exc}") from exc
            if (
                drive.refdes != ret.refdes
                or gate.refdes != source.refdes
                or drive.refdes == gate.refdes
                or ret.net in (drive.net, gate.net)
            ):
                raise ValueError(f"groups[{i}]: match the driver and switch with separate return.")
        for j, template in enumerate(templates):
            yield i, j, _resolve(template, group)
