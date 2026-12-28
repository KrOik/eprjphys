"""Read declarative JSON/YAML power trees, load libraries and inline model assets."""

import json
import re
from dataclasses import asdict
from pathlib import Path
from typing import Any

import yaml

from eprjphys.core.component_models import CapacitorModelSpec, PartLoadModel
from eprjphys.core.intent import PowerIntent, power_intent_from_dict
from eprjphys.core.spice_passive import parse_spice
from eprjphys.core.touchstone import parse_touchstone


class UnsupportedIntentFormatError(ValueError):
    """An uploaded power tree or model uses an unsupported file extension."""

    def __init__(self, filename: str, suffix: str) -> None:
        super().__init__(f"Unsupported power intent input {suffix or '<none>'}")
        self.filename = filename


def hydrate(paths, base=None, trust_imported=False):
    files = []
    for p in map(Path, paths):
        if p.is_dir():
            files.extend(
                sorted(
                    q
                    for q in p.iterdir()
                    if q.suffix.lower()
                    in {".yaml", ".yml", ".json", ".lib", ".cir", ".sp", ".spice", ".mod"}
                    or re.search(r"\.[syz]\d+p$", q.name, re.I)
                )
            )
        else:
            files.append(p)
    return hydrate_texts(
        ((p.name, p.read_text(encoding="utf-8-sig")) for p in files), base, trust_imported
    )


def hydrate_texts(files, base=None, trust_imported=False):
    """Parse supplied documents without resolving client file names on the host."""
    from copy import deepcopy

    data = deepcopy((base or PowerIntent()).to_compact_dict(include_notes=True))
    models = data.setdefault("models", {})
    data["schema_version"] = "0.2"
    for name, text in files:
        if (
            not isinstance(name, str)
            or not name
            or re.search(r"[\\/:\x00]", name)
            or not isinstance(text, str)
        ):
            raise ValueError("Expected a plain file name and UTF-8 text")
        path = Path(name)
        text = text.lstrip("\ufeff")
        suffix = path.suffix.lower()
        data.setdefault("provenance", []).append(path.name)
        if suffix in {".spice", ".lib", ".cir", ".sp", ".mod"}:
            model = parse_spice(text)
            models.setdefault("spice", {})[path.stem] = text
            if model.branches:
                fit = model.fit([1e3, 1e4, 1e5, 1e6, 1e7, 1e8])
                if fit["nominal_f"]:
                    models.setdefault("capacitors", {})[path.stem] = dict(
                        spice=path.stem, **{k: float(v) for k, v in fit.items()}
                    )
            continue
        if match := re.fullmatch(r"\.[syz](\d+)p", suffix):
            net = parse_touchstone(text, int(match[1]))
            models.setdefault("packages", {})[path.stem] = dict(
                text=text, roles=net.roles(), ports=len(net.names)
            )
            continue
        if suffix not in {".json", ".yaml", ".yml"}:
            raise UnsupportedIntentFormatError(path.name, suffix)
        incoming = json.loads(text) if suffix == ".json" else yaml.safe_load(text)
        if not isinstance(incoming, dict):
            raise ValueError("Expected a power tree object")
        raw = incoming.get("power_tree", incoming)
        for key in ("ground_nets", "ambient_temp_c", "stackup_preset"):
            if key in raw:
                data[key] = raw[key]
        data.setdefault("analysis", {}).update(raw.get("analysis", {}))
        for key, entries in raw.get("models", {}).items():
            models.setdefault(key, {}).update(entries)
        for key, cap in raw.get("capacitors", {}).items():
            models.setdefault("capacitors", {})[key] = asdict(CapacitorModelSpec.from_dict(cap))
        for part in raw.get("parts", []):
            raw.setdefault("loads", []).extend(
                asdict(entry) for entry in PartLoadModel(**part).loads
            )
        for k in ("sources", "converters"):
            for entry in raw.get(k, []):
                reg = dict(entry)
                if "net" in reg:
                    reg["output_net"] = reg.pop("net")
                if "voltage" in reg:
                    reg["voltage_v"] = reg.pop("voltage")
                reg.setdefault("kind", "source" if k == "sources" else "switcher")
                raw.setdefault("regulators", []).append(reg)
        if not set(raw) & {
            "loads",
            "regulators",
            "rails",
            "devices",
            "models",
            "capacitors",
            "series_links",
            "analysis",
        }:
            raise ValueError("Unrecognized power tree schema")
        for key in ("loads", "regulators", "rails", "devices", "series_links"):
            _merge_intent_table(data, key, raw.get(key, []), trust_imported=trust_imported)
    return power_intent_from_dict(data)


def _load_pins_signature(row: dict[str, Any]) -> tuple[Any, ...]:
    pgs = row.get("pin_groups") or ()
    sig: list[tuple[tuple[str, ...], tuple[str, ...]]] = []
    for pg in pgs:
        if isinstance(pg, dict):
            pins = tuple(sorted(str(p) for p in (pg.get("pins") or ())))
            gpins = tuple(sorted(str(p) for p in (pg.get("ground_pins") or ())))
        else:
            pins = tuple(sorted(str(p) for p in getattr(pg, "pins", ())))
            gpins = tuple(sorted(str(p) for p in getattr(pg, "ground_pins", ())))
        sig.append((pins, gpins))
    if sig:
        # Input row/group order is not part of the electrical identity.
        return tuple(sorted(sig))
    if row.get("pins"):
        return (tuple(sorted(str(p) for p in row["pins"])),)
    return ()


def _normalize_table_row(key: str, row: dict[str, Any]) -> dict[str, Any]:
    out = dict(row)
    if key == "regulators":
        if "net" in out and not out.get("output_net"):
            out["output_net"] = out.pop("net")
        if "voltage" in out and "voltage_v" not in out:
            out["voltage_v"] = out.pop("voltage")
    elif key == "series_links":
        in_net = out.get("input_net")
        if in_net is None or not str(in_net).strip():
            in_net = out.get("net_a")
        out_net = out.get("output_net")
        if out_net is None or not str(out_net).strip():
            out_net = out.get("net_b")
        if in_net is not None:
            out["input_net"] = str(in_net).strip()
        if out_net is not None:
            out["output_net"] = str(out_net).strip()
        out.pop("net_a", None)
        out.pop("net_b", None)
        if out.get("resistance_ohm") is None:
            if out.get("dcr_ohm") is not None:
                out["resistance_ohm"] = float(out.pop("dcr_ohm"))
            elif out.get("r_mohm") is not None:
                out["resistance_ohm"] = float(out.pop("r_mohm")) * 1.0e-3
        else:
            out.pop("dcr_ohm", None)
            out.pop("r_mohm", None)
        if out.get("esl_h") is None:
            if out.get("esl_nh") is not None:
                out["esl_h"] = float(out.pop("esl_nh")) * 1.0e-9
        else:
            out.pop("esl_nh", None)
    return out


def _base_row_identity(key: str, row: dict[str, Any]) -> tuple[Any, ...]:
    ref = str(row.get("refdes") or "").strip()
    if key == "rails":
        return (str(row.get("net") or "").strip(),)
    if key == "devices":
        return (ref,)
    if key == "regulators":
        return (ref, str(row.get("output_net") or row.get("net") or "").strip())
    if key == "series_links":
        in_net = str(row.get("input_net") or row.get("net_a") or "").strip()
        out_net = str(row.get("output_net") or row.get("net_b") or "").strip()
        pins_sig = (
            tuple(str(p) for p in (row.get("pins") or ())),
            str(row.get("pin_a") or "").strip(),
            str(row.get("pin_b") or "").strip(),
        )
        return (ref, in_net, out_net, pins_sig)
    # key == "loads"
    net = str(row.get("net") or "").strip()
    gnd = str(row.get("ground_net") or "GND").strip()
    return (ref, net, gnd, _load_pins_signature(row))


def _merge_intent_table(
    data: dict[str, Any],
    key: str,
    incoming_rows: list[dict[str, Any]],
    *,
    trust_imported: bool,
) -> None:
    if not incoming_rows and key not in data:
        return
    items: dict[tuple[Any, ...], dict[str, Any]] = {}
    prior_counts: dict[tuple[Any, ...], int] = {}
    for existing in data.get(key, []):
        norm = _normalize_table_row(key, existing)
        base = _base_row_identity(key, norm)
        occ = prior_counts.get(base, 0)
        prior_counts[base] = occ + 1
        items[(*base, occ)] = norm

    doc_counts: dict[tuple[Any, ...], int] = {}
    for raw_row in incoming_rows:
        norm = _normalize_table_row(key, raw_row)
        base = _base_row_identity(key, norm)
        occ = doc_counts.get(base, 0)
        doc_counts[base] = occ + 1
        tag = (*base, occ)
        items[tag] = {**items.get(tag, {}), **norm, "confirmed": trust_imported}

    # If an overlay document provides fewer rows for a base key than prior docs had,
    # prune stale higher-index occurrences from prior docs for that base key.
    for base, count in doc_counts.items():
        old_total = prior_counts.get(base, 0)
        for stale_occ in range(count, old_total):
            items.pop((*base, stale_occ), None)

    data[key] = list(items.values())
