"""Thread-safe, ContextVar-scoped, schema-versioned OTA Knowledge-Pack Registry.

Clean-architecture layer: ``core`` (Python stdlib only; must NOT import
``adapters``, ``solvers``, ``patching``, ``report``, ``server``, ``mcp``, or ``cli``).

Design:
- Built-in catalogs in ``core/`` and ``solvers/`` remain untouched offline defaults.
- Remote or local OTA packs are validated fail-closed (schema version, domain
  shapes, finite numeric ranges, regex compilation) before atomic swap.
- ``OtaCatalogRegistry`` supports atomic ``apply()``, ``rollback()``, ``reset()``,
  and ``ContextVar``-isolated ``scope()`` for deterministic tests and per-request
  overlays.
- ``export_frontend_catalogs()`` produces a pure JSON-serializable overlay bundle
  for the JLC EDA extension over loopback HTTP (zero ``eval`` / ``new Function``).
"""

from __future__ import annotations

import contextlib
import copy
import hashlib
import json
import math
import re
import threading
from collections.abc import Iterator, Mapping, Sequence
from contextvars import ContextVar
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any

OTA_SCHEMA_VERSION: int = 1
MAX_REGEX_CHARS: int = 2048
MAX_ROLLBACK_HISTORY: int = 16

OTA_DOMAINS: tuple[str, ...] = (
    "power_chips",
    "load_priors",
    "topology_parts",
    "passive_models",
    "thermal_packages",
    "interfaces_and_nets",
    "stackup_presets",
    "protection_and_audit",
    "numeric_rules",
    "eda_adapters",
)
_OTA_DOMAIN_SET: frozenset[str] = frozenset(OTA_DOMAINS)


class OtaValidationError(ValueError):
    """Raised when an OTA knowledge pack fails schema, numeric, or regex validation."""


@dataclass(frozen=True, slots=True)
class OtaPackManifest:
    """Metadata header describing an OTA knowledge pack."""

    schema_version: int = OTA_SCHEMA_VERSION
    pack_id: str = "builtin"
    revision: str = "0"
    published_at: str = ""
    min_engine_version: str = ""
    notes: str = ""
    domains_summary: dict[str, int] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "pack_id": self.pack_id,
            "revision": self.revision,
            "published_at": self.published_at,
            "min_engine_version": self.min_engine_version,
            "notes": self.notes,
            "domains_summary": dict(self.domains_summary),
        }


@dataclass(frozen=True, slots=True)
class OtaPackSnapshot:
    """Immutable point-in-time snapshot of an active OTA knowledge pack."""

    manifest: OtaPackManifest
    payload: dict[str, dict[str, Any]]
    compiled: dict[str, dict[str, Any]]
    applied_at: str
    sha256: str
    source: str = "builtin"
    is_active: bool = False

    def to_summary_dict(self) -> dict[str, Any]:
        return {
            "active": self.is_active,
            "source": self.source,
            "applied_at": self.applied_at,
            "sha256": self.sha256,
            "manifest": self.manifest.to_dict(),
        }


# ---------------------------------------------------------------------------
# Validation primitives (fail-closed)
# ---------------------------------------------------------------------------


def _utc_now_iso() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def _canonical_sha256(obj: Any) -> str:
    raw = json.dumps(obj, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


def _require_mapping(val: Any, path: str) -> Mapping[str, Any]:
    if not isinstance(val, Mapping):
        raise OtaValidationError(f"{path}: expected object/mapping, got {type(val).__name__}")
    return val


def _require_sequence(val: Any, path: str) -> Sequence[Any]:
    if not isinstance(val, (list, tuple)):
        raise OtaValidationError(f"{path}: expected list, got {type(val).__name__}")
    return val


def _require_str(val: Any, path: str, *, allow_empty: bool = False) -> str:
    if not isinstance(val, str):
        raise OtaValidationError(f"{path}: expected string, got {type(val).__name__}")
    if not allow_empty and not val.strip():
        raise OtaValidationError(f"{path}: string must not be empty")
    return val


def _require_number(
    val: Any,
    path: str,
    *,
    min_val: float | None = None,
    max_val: float | None = None,
    strictly_positive: bool = False,
) -> float:
    if isinstance(val, bool) or not isinstance(val, (int, float)):
        raise OtaValidationError(f"{path}: expected finite number, got {type(val).__name__}")
    num = float(val)
    if not math.isfinite(num):
        raise OtaValidationError(f"{path}: number must be finite")
    if strictly_positive and num <= 0.0:
        raise OtaValidationError(f"{path}: must be > 0 (got {num})")
    if min_val is not None and num < min_val:
        raise OtaValidationError(f"{path}: must be >= {min_val} (got {num})")
    if max_val is not None and num > max_val:
        raise OtaValidationError(f"{path}: must be <= {max_val} (got {num})")
    return num


def _compile_regex(pattern: Any, path: str, flags: int = re.I) -> tuple[str, re.Pattern[str]]:
    text = _require_str(pattern, path)
    if len(text) > MAX_REGEX_CHARS:
        raise OtaValidationError(f"{path}: regex length exceeds {MAX_REGEX_CHARS} chars")
    try:
        compiled = re.compile(text, flags)
    except re.error as exc:
        raise OtaValidationError(f"{path}: invalid regex {text!r}: {exc}") from exc
    return text, compiled


def _validate_regex_list(
    raw: Any, path: str, flags: int = re.I
) -> tuple[list[str], tuple[re.Pattern[str], ...]]:
    seq = _require_sequence(raw, path)
    strs: list[str] = []
    pats: list[re.Pattern[str]] = []
    for idx, item in enumerate(seq):
        s, p = _compile_regex(item, f"{path}[{idx}]", flags=flags)
        strs.append(s)
        pats.append(p)
    return strs, tuple(pats)


def _validate_str_list(raw: Any, path: str, *, upper: bool = False) -> list[str]:
    seq = _require_sequence(raw, path)
    out: list[str] = []
    for idx, item in enumerate(seq):
        s = _require_str(item, f"{path}[{idx}]").strip()
        out.append(s.upper() if upper else s)
    return out


def _validate_str_dict(raw: Any, path: str, *, upper_keys: bool = False) -> dict[str, str]:
    mapping = _require_mapping(raw, path)
    out: dict[str, str] = {}
    for k, v in mapping.items():
        ks = _require_str(k, f"{path}.key").strip()
        vs = _require_str(v, f"{path}.{ks}").strip()
        out[ks.upper() if upper_keys else ks] = vs
    return out


def _validate_num_dict(
    raw: Any,
    path: str,
    *,
    min_val: float | None = None,
    max_val: float | None = None,
    strictly_positive: bool = False,
) -> dict[str, float]:
    mapping = _require_mapping(raw, path)
    out: dict[str, float] = {}
    for k, v in mapping.items():
        ks = _require_str(k, f"{path}.key").strip()
        out[ks] = _require_number(
            v,
            f"{path}.{ks}",
            min_val=min_val,
            max_val=max_val,
            strictly_positive=strictly_positive,
        )
    return out


# ---------------------------------------------------------------------------
# Per-domain validators & pre-compilers
# ---------------------------------------------------------------------------


def _validate_power_chips(raw: Mapping[str, Any]) -> tuple[dict[str, Any], dict[str, Any], int]:
    out: dict[str, Any] = {}
    comp: dict[str, Any] = {}
    count = 0

    if "chips" in raw:
        chips_raw = _require_mapping(raw["chips"], "power_chips.chips")
        chips: dict[str, dict[str, Any]] = {}
        for name, spec in chips_raw.items():
            key = _require_str(name, "power_chips.chips.key").strip().upper()
            sp = _require_mapping(spec, f"power_chips.chips.{key}")
            vfb = _require_number(
                sp.get("vfb"), f"power_chips.chips.{key}.vfb", min_val=0.05, max_val=50.0
            )
            fsw_raw = sp.get("fsw_hz")
            fsw = (
                None
                if fsw_raw is None
                else _require_number(
                    fsw_raw, f"power_chips.chips.{key}.fsw_hz", min_val=100.0, max_val=1e9
                )
            )
            topo = (
                _require_str(sp.get("topology", "buck"), f"power_chips.chips.{key}.topology")
                .strip()
                .lower()
            )
            if topo not in {"buck", "boost", "buck_boost", "ldo", "isolated", "power_switch"}:
                raise OtaValidationError(
                    f"power_chips.chips.{key}.topology: unsupported topology {topo!r}"
                )
            chips[key] = {"vfb": vfb, "fsw_hz": fsw, "topology": topo}
            count += 1
        out["chips"] = chips

    if "integrated_inductor_modules" in raw:
        mods = _validate_str_list(
            raw["integrated_inductor_modules"],
            "power_chips.integrated_inductor_modules",
            upper=True,
        )
        out["integrated_inductor_modules"] = mods
        count += len(mods)

    if "async_buck_chips" in raw:
        async_chips = _validate_str_list(
            raw["async_buck_chips"], "power_chips.async_buck_chips", upper=True
        )
        out["async_buck_chips"] = async_chips
        count += len(async_chips)

    if "ldo_patterns" in raw:
        strs, pats = _validate_regex_list(
            raw["ldo_patterns"], "power_chips.ldo_patterns", flags=re.I
        )
        out["ldo_patterns"] = strs
        comp["ldo_patterns"] = pats
        count += len(strs)

    if "power_switch_patterns" in raw:
        strs, pats = _validate_regex_list(
            raw["power_switch_patterns"], "power_chips.power_switch_patterns", flags=re.I
        )
        out["power_switch_patterns"] = strs
        comp["power_switch_patterns"] = pats
        count += len(strs)

    if "isolated_voltage_codes" in raw:
        codes = _validate_num_dict(
            raw["isolated_voltage_codes"],
            "power_chips.isolated_voltage_codes",
            min_val=0.1,
            max_val=500.0,
        )
        out["isolated_voltage_codes"] = codes
        count += len(codes)

    if "series_defaults" in raw:
        sd_raw = _require_mapping(raw["series_defaults"], "power_chips.series_defaults")
        sd: dict[str, dict[str, float]] = {}
        for kind, entry in sd_raw.items():
            ks = _require_str(kind, "power_chips.series_defaults.key").strip().lower()
            em = _require_mapping(entry, f"power_chips.series_defaults.{ks}")
            parsed: dict[str, float] = {}
            if "dcr_ohm" in em:
                parsed["dcr_ohm"] = _require_number(
                    em["dcr_ohm"],
                    f"power_chips.series_defaults.{ks}.dcr_ohm",
                    min_val=0.0,
                    max_val=1e6,
                )
            if "esl_h" in em:
                parsed["esl_h"] = _require_number(
                    em["esl_h"], f"power_chips.series_defaults.{ks}.esl_h", min_val=0.0, max_val=1.0
                )
            sd[ks] = parsed
            count += 1
        out["series_defaults"] = sd

    return out, comp, count


def _validate_load_priors(raw: Mapping[str, Any]) -> tuple[dict[str, Any], dict[str, Any], int]:
    out: dict[str, Any] = {}
    comp: dict[str, Any] = {}
    count = 0

    if "category_patterns" in raw:
        cat_raw = _require_mapping(raw["category_patterns"], "load_priors.category_patterns")
        cat_out: dict[str, list[str]] = {}
        cat_comp: dict[str, tuple[re.Pattern[str], ...]] = {}
        for cat, pats_raw in cat_raw.items():
            ck = _require_str(cat, "load_priors.category_patterns.key").strip()
            strs, pats = _validate_regex_list(
                pats_raw, f"load_priors.category_patterns.{ck}", flags=re.I
            )
            cat_out[ck] = strs
            cat_comp[ck] = pats
            count += len(strs)
        out["category_patterns"] = cat_out
        comp["category_patterns"] = cat_comp

    if "current_priors_a" in raw:
        priors = _validate_num_dict(
            raw["current_priors_a"],
            "load_priors.current_priors_a",
            min_val=0.0,
            max_val=1000.0,
        )
        out["current_priors_a"] = priors
        count += len(priors)

    if "step_ratio" in raw:
        out["step_ratio"] = _require_number(
            raw["step_ratio"], "load_priors.step_ratio", min_val=0.0, max_val=10.0
        )
        count += 1

    if "slew_ratio" in raw:
        out["slew_ratio"] = _require_number(
            raw["slew_ratio"], "load_priors.slew_ratio", min_val=0.0, max_val=1000.0
        )
        count += 1

    return out, comp, count


def _validate_topology_parts(raw: Mapping[str, Any]) -> tuple[dict[str, Any], dict[str, Any], int]:
    out: dict[str, Any] = {}
    comp: dict[str, Any] = {}
    count = 0

    if "functions" in raw:
        fn_seq = _require_sequence(raw["functions"], "topology_parts.functions")
        fn_out: list[list[str]] = []
        fn_comp: list[tuple[re.Pattern[str], str]] = []
        for idx, item in enumerate(fn_seq):
            pair = _require_sequence(item, f"topology_parts.functions[{idx}]")
            if len(pair) != 2:
                raise OtaValidationError(
                    f"topology_parts.functions[{idx}]: expected [regex, label]"
                )
            pat_str, pat = _compile_regex(
                pair[0], f"topology_parts.functions[{idx}][0]", flags=re.I
            )
            label = _require_str(pair[1], f"topology_parts.functions[{idx}][1]").strip()
            fn_out.append([pat_str, label])
            fn_comp.append((pat, label))
            count += 1
        out["functions"] = fn_out
        comp["functions"] = tuple(fn_comp)

    if "passives" in raw:
        out["passives"] = _validate_str_dict(
            raw["passives"], "topology_parts.passives", upper_keys=True
        )
        count += len(out["passives"])

    if "roles" in raw:
        out["roles"] = _validate_str_dict(raw["roles"], "topology_parts.roles")
        count += len(out["roles"])

    if "connector_prefixes" in raw:
        out["connector_prefixes"] = _validate_str_list(
            raw["connector_prefixes"], "topology_parts.connector_prefixes", upper=True
        )
        count += len(out["connector_prefixes"])

    if "discrete_prefixes" in raw:
        out["discrete_prefixes"] = _validate_str_list(
            raw["discrete_prefixes"], "topology_parts.discrete_prefixes", upper=True
        )
        count += len(out["discrete_prefixes"])

    if "frontend_block_rules" in raw:
        rules_seq = _require_sequence(
            raw["frontend_block_rules"], "topology_parts.frontend_block_rules"
        )
        rules_out: list[dict[str, Any]] = []
        for idx, item in enumerate(rules_seq):
            rm = _require_mapping(item, f"topology_parts.frontend_block_rules[{idx}]")
            pat_str, _ = _compile_regex(
                rm.get("pattern"), f"topology_parts.frontend_block_rules[{idx}].pattern", flags=re.I
            )
            entry: dict[str, Any] = {"pattern": pat_str}
            for k in ("block_type", "side", "role"):
                if k in rm and rm[k] is not None:
                    entry[k] = _require_str(
                        rm[k], f"topology_parts.frontend_block_rules[{idx}].{k}"
                    ).strip()
            rules_out.append(entry)
            count += 1
        out["frontend_block_rules"] = rules_out

    return out, comp, count


def _validate_passive_models(raw: Mapping[str, Any]) -> tuple[dict[str, Any], dict[str, Any], int]:
    out: dict[str, Any] = {}
    comp: dict[str, Any] = {}
    count = 0

    if "mlcc_catalog" in raw:
        cat_raw = _require_mapping(raw["mlcc_catalog"], "passive_models.mlcc_catalog")
        cat_out: dict[str, dict[str, Any]] = {}
        for key, spec in cat_raw.items():
            ks = _require_str(key, "passive_models.mlcc_catalog.key").strip().upper()
            sp = _require_mapping(spec, f"passive_models.mlcc_catalog.{ks}")
            cat_out[ks] = {
                "mpn": _require_str(sp.get("mpn", ks), f"passive_models.mlcc_catalog.{ks}.mpn")
                .strip()
                .upper(),
                "nominal_f": _require_number(
                    sp.get("nominal_f"),
                    f"passive_models.mlcc_catalog.{ks}.nominal_f",
                    min_val=1e-15,
                    max_val=10.0,
                ),
                "rated_v": _require_number(
                    sp.get("rated_v"),
                    f"passive_models.mlcc_catalog.{ks}.rated_v",
                    min_val=0.5,
                    max_val=10000.0,
                ),
                "dielectric": _require_str(
                    sp.get("dielectric"), f"passive_models.mlcc_catalog.{ks}.dielectric"
                )
                .strip()
                .upper(),
                "tolerance_pct": _require_number(
                    sp.get("tolerance_pct", 10.0),
                    f"passive_models.mlcc_catalog.{ks}.tolerance_pct",
                    min_val=0.0,
                    max_val=99.0,
                ),
                "package": _require_str(
                    sp.get("package"), f"passive_models.mlcc_catalog.{ks}.package"
                ).strip(),
            }
            count += 1
        out["mlcc_catalog"] = cat_out

    if "package_rl" in raw:
        pkg_raw = _require_mapping(raw["package_rl"], "passive_models.package_rl")
        pkg_out: dict[str, dict[str, float]] = {}
        for size, spec in pkg_raw.items():
            sk = _require_str(size, "passive_models.package_rl.key").strip()
            sp = _require_mapping(spec, f"passive_models.package_rl.{sk}")
            pkg_out[sk] = {
                "esl_nh": _require_number(
                    sp.get("esl_nh"),
                    f"passive_models.package_rl.{sk}.esl_nh",
                    min_val=0.0,
                    max_val=1000.0,
                ),
                "esr_ohm": _require_number(
                    sp.get("esr_ohm"),
                    f"passive_models.package_rl.{sk}.esr_ohm",
                    min_val=0.0,
                    max_val=1000.0,
                ),
                "bias_depth": _require_number(
                    sp.get("bias_depth", 0.7),
                    f"passive_models.package_rl.{sk}.bias_depth",
                    min_val=0.0,
                    max_val=1.0,
                ),
            }
            count += 1
        out["package_rl"] = pkg_out

    if "dielectrics" in raw:
        diel_raw = _require_mapping(raw["dielectrics"], "passive_models.dielectrics")
        diel_out: dict[str, dict[str, float]] = {}
        for name, spec in diel_raw.items():
            dk = _require_str(name, "passive_models.dielectrics.key").strip().upper()
            sp = _require_mapping(spec, f"passive_models.dielectrics.{dk}")
            diel_out[dk] = {
                "t_min_c": _require_number(
                    sp.get("t_min_c", -55.0),
                    f"passive_models.dielectrics.{dk}.t_min_c",
                    min_val=-273.0,
                    max_val=200.0,
                ),
                "t_max_c": _require_number(
                    sp.get("t_max_c", 125.0),
                    f"passive_models.dielectrics.{dk}.t_max_c",
                    min_val=-100.0,
                    max_val=500.0,
                ),
                "cold_ratio": _require_number(
                    sp.get("cold_ratio", 0.9),
                    f"passive_models.dielectrics.{dk}.cold_ratio",
                    min_val=0.05,
                    max_val=2.0,
                ),
                "hot_ratio": _require_number(
                    sp.get("hot_ratio", 0.85),
                    f"passive_models.dielectrics.{dk}.hot_ratio",
                    min_val=0.05,
                    max_val=2.0,
                ),
                "aging_pct_decade": _require_number(
                    sp.get("aging_pct_decade", 2.0),
                    f"passive_models.dielectrics.{dk}.aging_pct_decade",
                    min_val=0.0,
                    max_val=50.0,
                ),
                "bias_scale": _require_number(
                    sp.get("bias_scale", 1.0),
                    f"passive_models.dielectrics.{dk}.bias_scale",
                    min_val=0.0,
                    max_val=3.0,
                ),
            }
            count += 1
        out["dielectrics"] = diel_out

    if "vendor_fits" in raw:
        vf_raw = _require_mapping(raw["vendor_fits"], "passive_models.vendor_fits")
        vf_out: dict[str, dict[str, Any]] = {}
        for mpn, spec in vf_raw.items():
            mk = _require_str(mpn, "passive_models.vendor_fits.key").strip().upper()
            sp = _require_mapping(spec, f"passive_models.vendor_fits.{mk}")
            entry = dict(sp)
            if "nominal_f" in entry:
                entry["nominal_f"] = _require_number(
                    entry["nominal_f"],
                    f"passive_models.vendor_fits.{mk}.nominal_f",
                    strictly_positive=True,
                )
            if "rated_v" in entry:
                entry["rated_v"] = _require_number(
                    entry["rated_v"],
                    f"passive_models.vendor_fits.{mk}.rated_v",
                    strictly_positive=True,
                )
            if "esr_ohm" in entry:
                entry["esr_ohm"] = _require_number(
                    entry["esr_ohm"], f"passive_models.vendor_fits.{mk}.esr_ohm", min_val=0.0
                )
            if "esl_h" in entry:
                entry["esl_h"] = _require_number(
                    entry["esl_h"], f"passive_models.vendor_fits.{mk}.esl_h", min_val=0.0
                )
            vf_out[mk] = entry
            count += 1
        out["vendor_fits"] = vf_out

    if "gnd_package_rl" in raw:
        seq = _require_sequence(raw["gnd_package_rl"], "passive_models.gnd_package_rl")
        gnd_out: list[dict[str, Any]] = []
        gnd_comp: list[tuple[re.Pattern[str], float, float, float]] = []
        for idx, item in enumerate(seq):
            gm = _require_mapping(item, f"passive_models.gnd_package_rl[{idx}]")
            pat_str, pat = _compile_regex(
                gm.get("pattern"), f"passive_models.gnd_package_rl[{idx}].pattern", flags=re.I
            )
            esl_nh = _require_number(
                gm.get("esl_nh"),
                f"passive_models.gnd_package_rl[{idx}].esl_nh",
                min_val=0.0,
                max_val=1000.0,
            )
            esr_ohm = _require_number(
                gm.get("esr_ohm"),
                f"passive_models.gnd_package_rl[{idx}].esr_ohm",
                min_val=0.0,
                max_val=1000.0,
            )
            fallback_cap_f = _require_number(
                gm.get("fallback_cap_f"),
                f"passive_models.gnd_package_rl[{idx}].fallback_cap_f",
                strictly_positive=True,
                max_val=1.0,
            )
            gnd_out.append(
                {
                    "pattern": pat_str,
                    "esl_nh": esl_nh,
                    "esr_ohm": esr_ohm,
                    "fallback_cap_f": fallback_cap_f,
                }
            )
            gnd_comp.append((pat, esl_nh, esr_ohm, fallback_cap_f))
            count += 1
        out["gnd_package_rl"] = gnd_out
        comp["gnd_package_rl"] = tuple(gnd_comp)

    return out, comp, count


def _validate_thermal_packages(
    raw: Mapping[str, Any],
) -> tuple[dict[str, Any], dict[str, Any], int]:
    out: dict[str, Any] = {}
    comp: dict[str, Any] = {}
    count = 0

    if "templates" in raw:
        tpls_raw = _require_mapping(raw["templates"], "thermal_packages.templates")
        tpls_out: dict[str, dict[str, Any]] = {}
        for name, spec in tpls_raw.items():
            fam = _require_str(name, "thermal_packages.templates.key").strip()
            sp = _require_mapping(spec, f"thermal_packages.templates.{fam}")
            body = _require_sequence(
                sp.get("body_size_mm"), f"thermal_packages.templates.{fam}.body_size_mm"
            )
            if len(body) != 2:
                raise OtaValidationError(
                    f"thermal_packages.templates.{fam}.body_size_mm: expected [length_mm, width_mm]"
                )
            aliases = _validate_str_list(
                sp.get("aliases", ()), f"thermal_packages.templates.{fam}.aliases"
            )
            tpls_out[fam] = {
                "package_family": fam,
                "aliases": aliases,
                "theta_jb_c_per_w": _require_number(
                    sp.get("theta_jb_c_per_w", sp.get("theta_jb")),
                    f"thermal_packages.templates.{fam}.theta_jb",
                    strictly_positive=True,
                    max_val=2000.0,
                ),
                "theta_jc_top_c_per_w": _require_number(
                    sp.get("theta_jc_top_c_per_w", sp.get("theta_jc_top")),
                    f"thermal_packages.templates.{fam}.theta_jc_top",
                    strictly_positive=True,
                    max_val=2000.0,
                ),
                "theta_ja_ref_c_per_w": _require_number(
                    sp.get("theta_ja_ref_c_per_w", sp.get("theta_ja_ref")),
                    f"thermal_packages.templates.{fam}.theta_ja_ref",
                    strictly_positive=True,
                    max_val=5000.0,
                ),
                "body_size_mm": [
                    _require_number(
                        body[0],
                        f"thermal_packages.templates.{fam}.body_size_mm[0]",
                        strictly_positive=True,
                        max_val=500.0,
                    ),
                    _require_number(
                        body[1],
                        f"thermal_packages.templates.{fam}.body_size_mm[1]",
                        strictly_positive=True,
                        max_val=500.0,
                    ),
                ],
                "has_exposed_pad": bool(sp.get("has_exposed_pad", False)),
                "epad_ratio": _require_number(
                    sp.get("epad_ratio", 0.0),
                    f"thermal_packages.templates.{fam}.epad_ratio",
                    min_val=0.0,
                    max_val=1.0,
                ),
                "default_tj_max_c": _require_number(
                    sp.get("default_tj_max_c", 125.0),
                    f"thermal_packages.templates.{fam}.default_tj_max_c",
                    min_val=40.0,
                    max_val=300.0,
                ),
                "source_note": _require_str(
                    sp.get("source_note", "OTA thermal package template"),
                    f"thermal_packages.templates.{fam}.source_note",
                    allow_empty=True,
                ),
            }
            count += 1
        out["templates"] = tpls_out

    if "material_props" in raw:
        out["material_props"] = _validate_num_dict(
            raw["material_props"],
            "thermal_packages.material_props",
            strictly_positive=True,
            max_val=10000.0,
        )
        count += len(out["material_props"])

    if "epad_pin_names" in raw:
        out["epad_pin_names"] = _validate_str_list(
            raw["epad_pin_names"], "thermal_packages.epad_pin_names", upper=True
        )
        count += len(out["epad_pin_names"])

    return out, comp, count


def _validate_interfaces_and_nets(
    raw: Mapping[str, Any],
) -> tuple[dict[str, Any], dict[str, Any], int]:
    out: dict[str, Any] = {}
    comp: dict[str, Any] = {}
    count = 0

    if "interface_profiles" in raw:
        seq = _require_sequence(raw["interface_profiles"], "interfaces_and_nets.interface_profiles")
        profs_out: list[dict[str, Any]] = []
        profs_comp: list[tuple[str, re.Pattern[str]]] = []
        for idx, item in enumerate(seq):
            pm = _require_mapping(item, f"interfaces_and_nets.interface_profiles[{idx}]")
            name = (
                _require_str(pm.get("name"), f"interfaces_and_nets.interface_profiles[{idx}].name")
                .strip()
                .lower()
            )
            std = _require_str(
                pm.get("standard", name.upper()),
                f"interfaces_and_nets.interface_profiles[{idx}].standard",
            ).strip()
            rate = _require_number(
                pm.get("rate_gbps"),
                f"interfaces_and_nets.interface_profiles[{idx}].rate_gbps",
                strictly_positive=True,
                max_val=1000.0,
            )
            rise = _require_number(
                pm.get("rise_ps"),
                f"interfaces_and_nets.interface_profiles[{idx}].rise_ps",
                strictly_positive=True,
                max_val=1e7,
            )
            zdiff_raw = pm.get("zdiff_ohm")
            zdiff = (
                None
                if zdiff_raw is None
                else _require_number(
                    zdiff_raw,
                    f"interfaces_and_nets.interface_profiles[{idx}].zdiff_ohm",
                    min_val=10.0,
                    max_val=500.0,
                )
            )
            pat_str, pat = _compile_regex(
                pm.get("pattern"), f"interfaces_and_nets.interface_profiles[{idx}].pattern", flags=0
            )
            entry = {
                "name": name,
                "standard": std,
                "rate_gbps": rate,
                "rise_ps": rise,
                "zdiff_ohm": zdiff,
                "pattern": pat_str,
            }
            for opt_key in (
                "target_z0_ohm",
                "tolerance_pct",
                "max_loss_db",
                "min_return_db",
                "max_skew_ps",
                "min_eye_mv",
                "min_eye_ui",
                "swing_mv",
            ):
                if opt_key in pm and pm[opt_key] is not None:
                    entry[opt_key] = _require_number(
                        pm[opt_key],
                        f"interfaces_and_nets.interface_profiles[{idx}].{opt_key}",
                        strictly_positive=True,
                    )
            profs_out.append(entry)
            profs_comp.append((name, pat))
            count += 1
        out["interface_profiles"] = profs_out
        comp["interface_profiles"] = tuple(profs_comp)

    if "rx_search" in raw:
        rxs_raw = _require_mapping(raw["rx_search"], "interfaces_and_nets.rx_search")
        rxs_out: dict[str, list[float]] = {}
        for name, pair in rxs_raw.items():
            nk = _require_str(name, "interfaces_and_nets.rx_search.key").strip().lower()
            seq = _require_sequence(pair, f"interfaces_and_nets.rx_search.{nk}")
            if len(seq) != 2:
                raise OtaValidationError(
                    f"interfaces_and_nets.rx_search.{nk}: expected [ctle_max_db, dfe_taps]"
                )
            rxs_out[nk] = [
                _require_number(
                    seq[0], f"interfaces_and_nets.rx_search.{nk}[0]", min_val=0.0, max_val=40.0
                ),
                int(
                    _require_number(
                        seq[1], f"interfaces_and_nets.rx_search.{nk}[1]", min_val=0.0, max_val=32.0
                    )
                ),
            ]
            count += 1
        out["rx_search"] = rxs_out

    if "named_rail_voltages" in raw:
        nrv_raw = _require_mapping(
            raw["named_rail_voltages"], "interfaces_and_nets.named_rail_voltages"
        )
        nrv_out: dict[str, float] = {}
        nrv_comp: list[tuple[re.Pattern[str], float]] = []
        for pat_key, volts in nrv_raw.items():
            pat_str, pat = _compile_regex(
                pat_key, f"interfaces_and_nets.named_rail_voltages.{pat_key}", flags=re.I
            )
            v = _require_number(
                volts,
                f"interfaces_and_nets.named_rail_voltages.{pat_key}",
                min_val=-500.0,
                max_val=500.0,
            )
            nrv_out[pat_str] = v
            nrv_comp.append((pat, v))
            count += 1
        out["named_rail_voltages"] = nrv_out
        comp["named_rail_voltages"] = tuple(nrv_comp)

    if "net_patterns" in raw:
        np_raw = _require_mapping(raw["net_patterns"], "interfaces_and_nets.net_patterns")
        np_out: dict[str, list[str]] = {}
        np_comp: dict[str, tuple[re.Pattern[str], ...]] = {}
        allowed_buckets = {
            "ground",
            "supply",
            "fast",
            "control",
            "analog_audio",
            "crystal",
            "debug_low_speed",
        }
        for bucket, plist in np_raw.items():
            bk = _require_str(bucket, "interfaces_and_nets.net_patterns.key").strip().lower()
            if bk not in allowed_buckets:
                raise OtaValidationError(f"interfaces_and_nets.net_patterns.{bk}: unknown bucket")
            strs, pats = _validate_regex_list(
                plist, f"interfaces_and_nets.net_patterns.{bk}", flags=re.I
            )
            np_out[bk] = strs
            np_comp[bk] = pats
            count += len(strs)
        out["net_patterns"] = np_out
        comp["net_patterns"] = np_comp

    for list_key in (
        "usb_component_patterns",
        "typec_component_patterns",
        "hundred_ohm_component_patterns",
    ):
        if list_key in raw:
            strs, pats = _validate_regex_list(
                raw[list_key], f"interfaces_and_nets.{list_key}", flags=re.I
            )
            out[list_key] = strs
            comp[list_key] = pats
            count += len(strs)

    if "diff_families" in raw:
        seq = _require_sequence(raw["diff_families"], "interfaces_and_nets.diff_families")
        df_out: list[dict[str, str]] = []
        df_comp: list[tuple[str, re.Pattern[str], str, str]] = []
        for idx, item in enumerate(seq):
            dm = _require_mapping(item, f"interfaces_and_nets.diff_families[{idx}]")
            fam = _require_str(dm.get("family"), f"interfaces_and_nets.diff_families[{idx}].family")
            pat_str, pat = _compile_regex(
                dm.get("pattern"), f"interfaces_and_nets.diff_families[{idx}].pattern", flags=re.I
            )
            pos = _require_str(
                dm.get("pos_token", "P"), f"interfaces_and_nets.diff_families[{idx}].pos_token"
            )
            neg = _require_str(
                dm.get("neg_token", "N"), f"interfaces_and_nets.diff_families[{idx}].neg_token"
            )
            df_out.append({"family": fam, "pattern": pat_str, "pos_token": pos, "neg_token": neg})
            df_comp.append((fam, pat, pos, neg))
            count += 1
        out["diff_families"] = df_out
        comp["diff_families"] = tuple(df_comp)

    if "frontend_channel_profiles" in raw:
        seq = _require_sequence(
            raw["frontend_channel_profiles"], "interfaces_and_nets.frontend_channel_profiles"
        )
        out["frontend_channel_profiles"] = [
            dict(_require_mapping(x, f"interfaces_and_nets.frontend_channel_profiles[{i}]"))
            for i, x in enumerate(seq)
        ]
        count += len(out["frontend_channel_profiles"])

    return out, comp, count


def _validate_stackup_presets(raw: Mapping[str, Any]) -> tuple[dict[str, Any], dict[str, Any], int]:
    out: dict[str, Any] = {}
    comp: dict[str, Any] = {}
    count = 0

    if "prepreg_specs" in raw:
        pp_raw = _require_mapping(raw["prepreg_specs"], "stackup_presets.prepreg_specs")
        pp_out: dict[str, dict[str, Any]] = {}
        for code, spec in pp_raw.items():
            ck = _require_str(code, "stackup_presets.prepreg_specs.key").strip().upper()
            sp = _require_mapping(spec, f"stackup_presets.prepreg_specs.{ck}")
            pp_out[ck] = {
                "code": ck,
                "thickness_mm": _require_number(
                    sp.get("thickness_mm"),
                    f"stackup_presets.prepreg_specs.{ck}.thickness_mm",
                    strictly_positive=True,
                    max_val=20.0,
                ),
                "er": _require_number(
                    sp.get("er"),
                    f"stackup_presets.prepreg_specs.{ck}.er",
                    min_val=1.0,
                    max_val=50.0,
                ),
                "df": _require_number(
                    sp.get("df", 0.016),
                    f"stackup_presets.prepreg_specs.{ck}.df",
                    min_val=0.0,
                    max_val=1.0,
                ),
                "aliases": _validate_str_list(
                    sp.get("aliases", ()), f"stackup_presets.prepreg_specs.{ck}.aliases", upper=True
                ),
                "note": _require_str(
                    sp.get("note", ""), f"stackup_presets.prepreg_specs.{ck}.note", allow_empty=True
                ),
            }
            count += 1
        out["prepreg_specs"] = pp_out

    if "material_constants" in raw:
        out["material_constants"] = _validate_num_dict(
            raw["material_constants"],
            "stackup_presets.material_constants",
            strictly_positive=True,
            max_val=10000.0,
        )
        count += len(out["material_constants"])

    if "presets" in raw:
        seq = _require_sequence(raw["presets"], "stackup_presets.presets")
        presets_out: list[dict[str, Any]] = []
        for idx, item in enumerate(seq):
            pm = _require_mapping(item, f"stackup_presets.presets[{idx}]")
            pid = _require_str(pm.get("id"), f"stackup_presets.presets[{idx}].id").strip()
            layers_raw = _require_sequence(
                pm.get("layers", ()), f"stackup_presets.presets[{idx}].layers"
            )
            layers_out: list[dict[str, Any]] = []
            for li, lyr in enumerate(layers_raw):
                lm = _require_mapping(lyr, f"stackup_presets.presets[{idx}].layers[{li}]")
                kind = (
                    _require_str(
                        lm.get("kind"), f"stackup_presets.presets[{idx}].layers[{li}].kind"
                    )
                    .strip()
                    .lower()
                )
                if kind not in {"copper", "dielectric"}:
                    raise OtaValidationError(
                        f"stackup_presets.presets[{idx}].layers[{li}].kind: invalid {kind!r}"
                    )
                layers_out.append(
                    {
                        "name": _require_str(
                            lm.get("name"), f"stackup_presets.presets[{idx}].layers[{li}].name"
                        ),
                        "index": int(
                            _require_number(
                                lm.get("index", li),
                                f"stackup_presets.presets[{idx}].layers[{li}].index",
                                min_val=0,
                            )
                        ),
                        "kind": kind,
                        "thickness_mm": _require_number(
                            lm.get("thickness_mm"),
                            f"stackup_presets.presets[{idx}].layers[{li}].thickness_mm",
                            strictly_positive=True,
                            max_val=50.0,
                        ),
                        "material": _require_str(
                            lm.get("material", "Copper" if kind == "copper" else "FR4"),
                            f"stackup_presets.presets[{idx}].layers[{li}].material",
                        ),
                        "permittivity": None
                        if lm.get("permittivity") is None
                        else _require_number(
                            lm["permittivity"],
                            f"stackup_presets.presets[{idx}].layers[{li}].permittivity",
                            min_val=1.0,
                            max_val=50.0,
                        ),
                        "loss_tangent": None
                        if lm.get("loss_tangent") is None
                        else _require_number(
                            lm["loss_tangent"],
                            f"stackup_presets.presets[{idx}].layers[{li}].loss_tangent",
                            min_val=0.0,
                            max_val=1.0,
                        ),
                        "thermal_k_xy_w_per_mk": None
                        if lm.get("thermal_k_xy_w_per_mk") is None
                        else _require_number(
                            lm["thermal_k_xy_w_per_mk"],
                            f"stackup_presets.presets[{idx}].layers[{li}].thermal_k_xy_w_per_mk",
                            strictly_positive=True,
                        ),
                        "thermal_k_z_w_per_mk": None
                        if lm.get("thermal_k_z_w_per_mk") is None
                        else _require_number(
                            lm["thermal_k_z_w_per_mk"],
                            f"stackup_presets.presets[{idx}].layers[{li}].thermal_k_z_w_per_mk",
                            strictly_positive=True,
                        ),
                    }
                )
            presets_out.append(
                {
                    "id": pid,
                    "aliases": _validate_str_list(
                        pm.get("aliases", ()), f"stackup_presets.presets[{idx}].aliases"
                    ),
                    "vendor": _require_str(
                        pm.get("vendor", "OTA"), f"stackup_presets.presets[{idx}].vendor"
                    ),
                    "layer_count": int(
                        _require_number(
                            pm.get("layer_count"),
                            f"stackup_presets.presets[{idx}].layer_count",
                            min_val=1,
                            max_val=64,
                        )
                    ),
                    "board_thickness_mm": _require_number(
                        pm.get("board_thickness_mm"),
                        f"stackup_presets.presets[{idx}].board_thickness_mm",
                        strictly_positive=True,
                        max_val=20.0,
                    ),
                    "outer_copper_oz": _require_number(
                        pm.get("outer_copper_oz", 1.0),
                        f"stackup_presets.presets[{idx}].outer_copper_oz",
                        strictly_positive=True,
                        max_val=20.0,
                    ),
                    "inner_copper_oz": _require_number(
                        pm.get("inner_copper_oz", 0.5),
                        f"stackup_presets.presets[{idx}].inner_copper_oz",
                        min_val=0.0,
                        max_val=20.0,
                    ),
                    "prepreg_family": _require_str(
                        pm.get("prepreg_family", "custom"),
                        f"stackup_presets.presets[{idx}].prepreg_family",
                    ),
                    "substrate_type": _require_str(
                        pm.get("substrate_type", "FR-4"),
                        f"stackup_presets.presets[{idx}].substrate_type",
                    ),
                    "layers": layers_out,
                    "source_note": _require_str(
                        pm.get("source_note", "OTA stackup preset"),
                        f"stackup_presets.presets[{idx}].source_note",
                        allow_empty=True,
                    ),
                }
            )
            count += 1
        out["presets"] = presets_out

    return out, comp, count


def _validate_protection_and_audit(
    raw: Mapping[str, Any],
) -> tuple[dict[str, Any], dict[str, Any], int]:
    out: dict[str, Any] = {}
    comp: dict[str, Any] = {}
    count = 0

    for pat_key in ("bat_protect_ic_patterns", "esd_part_patterns", "power_protect_patterns"):
        if pat_key in raw:
            strs, pats = _validate_regex_list(
                raw[pat_key], f"protection_and_audit.{pat_key}", flags=re.I
            )
            out[pat_key] = strs
            comp[pat_key] = pats
            count += len(strs)

    for str_key in ("kelvin_sense_pos", "kelvin_sense_neg"):
        if str_key in raw:
            vals = _validate_str_list(raw[str_key], f"protection_and_audit.{str_key}", upper=True)
            out[str_key] = vals
            count += len(vals)

    if "lint_weights" in raw:
        out["lint_weights"] = _validate_num_dict(
            raw["lint_weights"], "protection_and_audit.lint_weights", min_val=0.0, max_val=100.0
        )
        count += len(out["lint_weights"])

    for list_dict_key in ("esd_catalog", "filter_presets", "port_presets"):
        if list_dict_key in raw:
            seq = _require_sequence(raw[list_dict_key], f"protection_and_audit.{list_dict_key}")
            out[list_dict_key] = [
                dict(_require_mapping(x, f"protection_and_audit.{list_dict_key}[{i}]"))
                for i, x in enumerate(seq)
            ]
            count += len(out[list_dict_key])

    return out, comp, count


def _validate_numeric_rules(raw: Mapping[str, Any]) -> tuple[dict[str, Any], dict[str, Any], int]:
    out: dict[str, Any] = {}
    comp: dict[str, Any] = {}
    count = 0

    if "layout_limits" in raw:
        ll_raw = _require_mapping(raw["layout_limits"], "numeric_rules.layout_limits")
        ll_out: dict[str, Any] = {}
        for code, spec in ll_raw.items():
            ck = _require_str(code, "numeric_rules.layout_limits.key").strip()
            if isinstance(spec, bool):
                ll_out[ck] = {"enabled": spec}
            elif isinstance(spec, (int, float)):
                ll_out[ck] = {
                    "value": _require_number(
                        spec, f"numeric_rules.layout_limits.{ck}", min_val=0.0
                    ),
                    "enabled": True,
                }
            elif isinstance(spec, Mapping):
                entry: dict[str, Any] = {"enabled": bool(spec.get("enabled", True))}
                if spec.get("value") is not None:
                    entry["value"] = _require_number(
                        spec["value"], f"numeric_rules.layout_limits.{ck}.value", min_val=0.0
                    )
                ll_out[ck] = entry
            else:
                raise OtaValidationError(
                    f"numeric_rules.layout_limits.{ck}: expected number, bool, or mapping"
                )
            count += 1
        out["layout_limits"] = ll_out

    for num_map_key in (
        "rule_thresholds",
        "dfm_rules",
        "dfm_weights",
        "padcheck_rules",
        "performance_budget",
        "design_rules",
    ):
        if num_map_key in raw:
            out[num_map_key] = _validate_num_dict(
                raw[num_map_key], f"numeric_rules.{num_map_key}", min_val=0.0
            )
            count += len(out[num_map_key])

    return out, comp, count


def _validate_eda_adapters(raw: Mapping[str, Any]) -> tuple[dict[str, Any], dict[str, Any], int]:
    out: dict[str, Any] = {}
    comp: dict[str, Any] = {}
    count = 0

    for map_key in ("electrical_type_map", "lceda_api_methods", "pcb_record_types"):
        if map_key in raw:
            out[map_key] = _validate_str_dict(raw[map_key], f"eda_adapters.{map_key}")
            count += len(out[map_key])

    return out, comp, count


_DOMAIN_VALIDATORS = {
    "power_chips": _validate_power_chips,
    "load_priors": _validate_load_priors,
    "topology_parts": _validate_topology_parts,
    "passive_models": _validate_passive_models,
    "thermal_packages": _validate_thermal_packages,
    "interfaces_and_nets": _validate_interfaces_and_nets,
    "stackup_presets": _validate_stackup_presets,
    "protection_and_audit": _validate_protection_and_audit,
    "numeric_rules": _validate_numeric_rules,
    "eda_adapters": _validate_eda_adapters,
}


def _validate_and_compile_pack(
    pack: Mapping[str, Any],
) -> tuple[dict[str, Any], dict[str, dict[str, Any]], dict[str, int]]:
    if not isinstance(pack, Mapping):
        raise OtaValidationError(f"OTA pack must be a mapping, got {type(pack).__name__}")

    schema_version = pack.get("schema_version", OTA_SCHEMA_VERSION)
    if isinstance(schema_version, bool) or schema_version != OTA_SCHEMA_VERSION:
        raise OtaValidationError(
            f"Unsupported OTA pack schema_version={schema_version!r} "
            f"(expected {OTA_SCHEMA_VERSION})"
        )

    pack_id = _require_str(pack.get("pack_id", "ota-pack"), "pack_id").strip()
    revision = _require_str(str(pack.get("revision", "1")), "revision").strip()
    published_at = _require_str(
        pack.get("published_at", ""), "published_at", allow_empty=True
    ).strip()
    min_engine_version = _require_str(
        pack.get("min_engine_version", ""), "min_engine_version", allow_empty=True
    ).strip()
    notes = _require_str(pack.get("notes", ""), "notes", allow_empty=True).strip()

    if "domains" in pack:
        domains_raw = _require_mapping(pack["domains"], "domains")
    else:
        meta_keys = {
            "schema_version",
            "pack_id",
            "revision",
            "published_at",
            "min_engine_version",
            "notes",
            "signature",
            "key_id",
        }
        domains_raw = {k: v for k, v in pack.items() if k not in meta_keys}

    unknown = sorted(set(domains_raw.keys()) - _OTA_DOMAIN_SET)
    if unknown:
        raise OtaValidationError(f"Unknown OTA domain(s): {', '.join(unknown)}")

    validated_domains: dict[str, dict[str, Any]] = {}
    compiled_domains: dict[str, dict[str, Any]] = {}
    summary: dict[str, int] = {}

    for domain, raw_val in domains_raw.items():
        if raw_val is None:
            continue
        domain_map = _require_mapping(raw_val, f"domains.{domain}")
        norm, comp, entry_count = _DOMAIN_VALIDATORS[domain](domain_map)
        if norm:
            validated_domains[domain] = norm
            compiled_domains[domain] = comp
            summary[domain] = entry_count

    normalized = {
        "schema_version": OTA_SCHEMA_VERSION,
        "pack_id": pack_id,
        "revision": revision,
        "published_at": published_at,
        "min_engine_version": min_engine_version,
        "notes": notes,
        "domains": validated_domains,
    }
    return normalized, compiled_domains, summary


def validate_ota_pack(pack: Mapping[str, Any]) -> dict[str, Any]:
    """Validate and normalize an OTA knowledge pack dict (fail-closed)."""
    normalized, _, _ = _validate_and_compile_pack(pack)
    return copy.deepcopy(normalized)


def _builtin_snapshot() -> OtaPackSnapshot:
    return OtaPackSnapshot(
        manifest=OtaPackManifest(),
        payload={},
        compiled={},
        applied_at="",
        sha256="",
        source="builtin",
        is_active=False,
    )


def _build_snapshot(pack: Mapping[str, Any], *, source: str, sha256: str = "") -> OtaPackSnapshot:
    normalized, compiled, summary = _validate_and_compile_pack(pack)
    digest = sha256.strip().lower() if sha256 else _canonical_sha256(normalized)
    manifest = OtaPackManifest(
        schema_version=normalized["schema_version"],
        pack_id=normalized["pack_id"],
        revision=normalized["revision"],
        published_at=normalized["published_at"],
        min_engine_version=normalized["min_engine_version"],
        notes=normalized["notes"],
        domains_summary=summary,
    )
    return OtaPackSnapshot(
        manifest=manifest,
        payload=normalized["domains"],
        compiled=compiled,
        applied_at=_utc_now_iso(),
        sha256=digest,
        source=source,
        is_active=True,
    )


# ---------------------------------------------------------------------------
# Registry implementation
# ---------------------------------------------------------------------------


class OtaCatalogRegistry:
    """Thread-safe + ContextVar-scoped OTA knowledge-pack registry."""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._active: OtaPackSnapshot = _builtin_snapshot()
        self._history: list[OtaPackSnapshot] = []
        self._scoped: ContextVar[OtaPackSnapshot | None] = ContextVar(
            f"ota_catalog_scope_{id(self)}",
            default=None,
        )

    def get_active_snapshot(self) -> OtaPackSnapshot:
        scoped = self._scoped.get()
        if scoped is not None:
            return scoped
        return self._active

    def get_domain(self, domain: str) -> dict[str, Any]:
        snap = self.get_active_snapshot()
        if not snap.is_active:
            return {}
        return snap.payload.get(domain, {})

    def get_compiled(self, domain: str) -> dict[str, Any]:
        snap = self.get_active_snapshot()
        if not snap.is_active:
            return {}
        return snap.compiled.get(domain, {})

    def apply(
        self,
        pack: Mapping[str, Any],
        *,
        source: str = "manual",
        sha256: str = "",
    ) -> OtaPackSnapshot:
        snap = _build_snapshot(pack, source=source, sha256=sha256)
        with self._lock:
            self._history.append(self._active)
            if len(self._history) > MAX_ROLLBACK_HISTORY:
                self._history = self._history[-MAX_ROLLBACK_HISTORY:]
            self._active = snap
        return snap

    def rollback(self) -> OtaPackSnapshot | None:
        with self._lock:
            if not self._history:
                return None
            prev = self._history.pop()
            self._active = prev
            return prev

    def reset(self) -> OtaPackSnapshot:
        snap = _builtin_snapshot()
        with self._lock:
            self._history.clear()
            self._active = snap
        return snap

    @contextlib.contextmanager
    def scope(
        self,
        pack: Mapping[str, Any],
        *,
        source: str = "scope",
    ) -> Iterator[OtaPackSnapshot]:
        snap = _build_snapshot(pack, source=source)
        token = self._scoped.set(snap)
        try:
            yield snap
        finally:
            self._scoped.reset(token)

    def status(self) -> dict[str, Any]:
        snap = self.get_active_snapshot()
        with self._lock:
            history_depth = len(self._history)
        return {
            **snap.to_summary_dict(),
            "history_depth": history_depth,
        }

    def export_frontend_catalogs(self) -> dict[str, Any]:
        """Export a pure JSON-serializable frontend overlay payload for jlc-extension."""
        snap = self.get_active_snapshot()
        topo = snap.payload.get("topology_parts", {})
        iface = snap.payload.get("interfaces_and_nets", {})
        prot = snap.payload.get("protection_and_audit", {})
        num = snap.payload.get("numeric_rules", {})

        channel_profiles = list(iface.get("frontend_channel_profiles", []))
        if not channel_profiles and iface.get("interface_profiles"):
            channel_profiles = [
                {
                    "value": p["name"],
                    "label": p["standard"],
                    "rate_gbps": p["rate_gbps"],
                    "rise_ps": p["rise_ps"],
                    "zdiff_ohm": p["zdiff_ohm"],
                }
                for p in iface["interface_profiles"]
            ]

        return {
            "schema_version": snap.manifest.schema_version,
            "active": snap.is_active,
            "pack_id": snap.manifest.pack_id,
            "revision": snap.manifest.revision,
            "published_at": snap.manifest.published_at,
            "applied_at": snap.applied_at,
            "sha256": snap.sha256,
            "domains_summary": dict(snap.manifest.domains_summary),
            "catalogs": {
                "topology_block_rules": copy.deepcopy(topo.get("frontend_block_rules", [])),
                "channel_profiles": copy.deepcopy(channel_profiles),
                "interface_profiles": copy.deepcopy(iface.get("interface_profiles", [])),
                "net_patterns": copy.deepcopy(iface.get("net_patterns", {})),
                "esd_catalog": copy.deepcopy(prot.get("esd_catalog", [])),
                "filter_presets": copy.deepcopy(prot.get("filter_presets", [])),
                "port_presets": copy.deepcopy(prot.get("port_presets", [])),
                "design_rules": copy.deepcopy(num.get("design_rules", {})),
                "layout_limits": copy.deepcopy(num.get("layout_limits", {})),
                "performance_budget": copy.deepcopy(num.get("performance_budget", {})),
            },
        }


# ---------------------------------------------------------------------------
# Process-wide singleton & convenience functions
# ---------------------------------------------------------------------------

_DEFAULT_REGISTRY = OtaCatalogRegistry()


def get_ota_registry() -> OtaCatalogRegistry:
    return _DEFAULT_REGISTRY


def apply_ota_pack(
    pack: Mapping[str, Any],
    *,
    source: str = "manual",
    sha256: str = "",
) -> OtaPackSnapshot:
    return _DEFAULT_REGISTRY.apply(pack, source=source, sha256=sha256)


def rollback_ota_pack() -> OtaPackSnapshot | None:
    return _DEFAULT_REGISTRY.rollback()


def reset_ota_pack() -> OtaPackSnapshot:
    return _DEFAULT_REGISTRY.reset()


@contextlib.contextmanager
def ota_pack_scope(
    pack: Mapping[str, Any],
    *,
    source: str = "scope",
) -> Iterator[OtaPackSnapshot]:
    with _DEFAULT_REGISTRY.scope(pack, source=source) as snap:
        yield snap


def get_active_ota_snapshot() -> OtaPackSnapshot:
    return _DEFAULT_REGISTRY.get_active_snapshot()


def get_ota_domain(domain: str) -> dict[str, Any]:
    return _DEFAULT_REGISTRY.get_domain(domain)


def get_ota_compiled(domain: str) -> dict[str, Any]:
    return _DEFAULT_REGISTRY.get_compiled(domain)


def export_frontend_catalogs() -> dict[str, Any]:
    return _DEFAULT_REGISTRY.export_frontend_catalogs()


__all__ = [
    "OTA_DOMAINS",
    "OTA_SCHEMA_VERSION",
    "OtaCatalogRegistry",
    "OtaPackManifest",
    "OtaPackSnapshot",
    "OtaValidationError",
    "apply_ota_pack",
    "export_frontend_catalogs",
    "get_active_ota_snapshot",
    "get_ota_compiled",
    "get_ota_domain",
    "get_ota_registry",
    "ota_pack_scope",
    "reset_ota_pack",
    "rollback_ota_pack",
    "validate_ota_pack",
]
