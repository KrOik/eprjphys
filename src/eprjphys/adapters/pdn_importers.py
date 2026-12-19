"""Read declarative JSON/YAML power trees, load libraries and inline model assets."""

import json
import re
from dataclasses import asdict
from pathlib import Path

import yaml

from eprjphys.core.component_models import CapacitorModelSpec, PartLoadModel
from eprjphys.core.intent import PowerIntent, power_intent_from_dict
from eprjphys.core.spice_passive import parse_spice
from eprjphys.core.touchstone import parse_touchstone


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
            raise ValueError(f"Unsupported power intent input {suffix}")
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

            def identity(row):
                return row.get("refdes"), row.get("net", row.get("output_net"))

            items = {identity(x): x for x in data.get(key, [])}
            for row in raw.get(key, []):
                tag = identity(row)
                items[tag] = {**items.get(tag, {}), **row, "confirmed": trust_imported}
            data[key] = list(items.values())
    return power_intent_from_dict(data)
