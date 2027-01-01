"""Power-intent parsing, serialization and rail input resolution."""

from __future__ import annotations

import dataclasses
import math
from collections.abc import Mapping, Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any

import yaml

from eprjphys.adapters.topology import complete_rail_roles, draft_project_intent
from eprjphys.core.evidence import parameter_sources, rail_origins
from eprjphys.core.intent import (
    DEFAULT_MAX_IR_DROP_MV,
    UNIT_CURRENT_A,
    DevicePowerIntent,
    PowerIntent,
    PowerRailIntent,
    ThermalEnvironmentIntent,
    draft_power_intent_from_board,
    load_power_intent,
    pick_default_rail,
)
from eprjphys.core.ir import BoardGeometry
from eprjphys.core.net_classification import require_assigned_net
from eprjphys.core.payload import (
    PREC_A,
    PREC_MM,
    PREC_MV,
    PREC_TEMP_C,
    PREC_V,
    PREC_W,
    dumps_canonical_yaml,
    quantize_float,
)
from eprjphys.orchestration.board_cache import _INTENT_DRAFT_CACHE, load_board_cached
from eprjphys.orchestration.common import _clean_float_map, _q0


def _rail_field_names() -> set[str]:
    return {f.name for f in dataclasses.fields(PowerRailIntent)}


def _device_field_names() -> set[str]:
    return {f.name for f in dataclasses.fields(DevicePowerIntent)}


def safe_load_power_intent(path: Path) -> tuple[PowerIntent, dict[str, dict[str, Any]]]:
    """Load `power-intent.yaml`, preserving Phase 3 per-load fields even pre-merge."""
    from eprjphys.vcs.archive import materialized_board_path

    with materialized_board_path(path) as source:
        return _load_intent_source(source)


_safe_load_power_intent = safe_load_power_intent


def _load_intent_source(path: Path) -> tuple[PowerIntent, dict[str, dict[str, Any]]]:
    try:
        loaded = load_power_intent(path)
        return loaded, _read_yaml_extra_rail_fields(path)
    except TypeError as exc:
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        if not isinstance(raw, Mapping):
            raise ValueError(f"Expected YAML mapping in {path}") from exc
        return intent_from_dict(raw)


def _draft_intent(board: BoardGeometry, path: Path | None = None) -> PowerIntent:
    """Draft through the shared cache. Look the drafting step up late so it stays replaceable."""
    return _INTENT_DRAFT_CACHE.get_or_draft(board, path, draft_project_intent)


def load_or_draft_intent(
    board: BoardGeometry | None = None,
    *,
    board_path: Path | str | None = None,
    intent_path: Path | str | None = None,
) -> tuple[PowerIntent, str]:
    """Load `power-intent.yaml` if present, otherwise draft from board."""
    if board is None and board_path is not None:
        board = load_board_cached(board_path)
    path = Path(board_path) if board_path is not None else None
    if intent_path is not None:
        ip = Path(intent_path)
        if ip.is_file():
            loaded, _ = _safe_load_power_intent(ip)
            if board and any(not r.source_refs or not r.load_refs for r in loaded.rails):
                loaded = complete_rail_roles(loaded, _draft_intent(board, path))
            return loaded, "file"
    if board is None:
        return PowerIntent(), "empty"
    return _draft_intent(board, path), "draft"


def intent_to_dict(
    intent: PowerIntent,
    *,
    include_notes: bool = False,
    extra_rail_fields: Mapping[str, Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """Serialize `PowerIntent` to a rich UI/API dictionary preserving per-load fields."""
    rails_list: list[dict[str, Any]] = []
    for r in sorted(intent.rails, key=lambda item: item.net):
        item: dict[str, Any] = {
            "net": r.net,
            "nominal_voltage_v": (
                quantize_float(r.nominal_voltage_v, PREC_V)
                if r.nominal_voltage_v is not None
                else None
            ),
            "max_current_a": (
                quantize_float(r.max_current_a, PREC_A) if r.max_current_a is not None else None
            ),
            "max_ir_drop_mv": _q0(r.max_ir_drop_mv, PREC_MV),
            "budget_explicit": r.has_drop_budget,
            "role_source": r.role_source,
            "voltage_inferred": r.voltage_inferred,
            "supply_limit_a": r.supply_limit_a,
            "load_limits_a": dict(r.load_limits_a),
            "suggested_current_a": (
                quantize_float(r.suggested_current_a, PREC_A)
                if r.suggested_current_a is not None
                else None
            ),
            "optional_load_refs": list(r.optional_load_refs),
            "source_refs": list(dict.fromkeys(r.source_refs)),
            "load_refs": list(dict.fromkeys(r.load_refs)),
            "sink_refs": list(dict.fromkeys(r.load_refs)),
            "decoupling_cap_refs": list(dict.fromkeys(r.decoupling_cap_refs)),
            "confirmed": bool(r.confirmed),
        }
        if r.field_provenance:
            item["field_provenance"] = dict(r.field_provenance)
        sugg_i = getattr(r, "suggested_current_a", None)
        if sugg_i is not None:
            sugg_q = quantize_float(sugg_i, PREC_A)
            if sugg_q is not None:
                item["suggested_current_a"] = sugg_q
        rail_fp = getattr(r, "field_provenance", None)
        if isinstance(rail_fp, Mapping) and rail_fp:
            item["field_provenance"] = dict(rail_fp)
        if include_notes and r.note:
            item["note"] = r.note

        # Forward per-load currents/weights from PowerRailIntent if @solver added them,
        # or from extra_rail_fields sidecar.
        sc = _clean_float_map(getattr(r, "sink_currents", None))
        sw = _clean_float_map(getattr(r, "sink_weights", None))
        ret_gnd = getattr(r, "return_gnd_net", None)
        if extra_rail_fields and r.net in extra_rail_fields:
            ext = extra_rail_fields[r.net]
            if not sc:
                sc = _clean_float_map(ext.get("sink_currents"))
            if not sw:
                sw = _clean_float_map(ext.get("sink_weights") or ext.get("load_weights"))
            if not ret_gnd and ext.get("return_gnd_net"):
                ret_gnd = str(ext["return_gnd_net"])
        item["sink_currents"] = {k: _q0(v, PREC_A) for k, v in sorted(sc.items())}
        item["sink_weights"] = {k: _q0(v, 4) for k, v in sorted(sw.items())}
        if ret_gnd:
            item["return_gnd_net"] = str(ret_gnd)
        rails_list.append(item)

    devices_list: list[dict[str, Any]] = []
    for d in sorted(intent.devices, key=lambda item: item.refdes):
        d_item: dict[str, Any] = {
            "refdes": d.refdes,
            "dissipation_w": (
                quantize_float(d.dissipation_w, PREC_W) if d.dissipation_w is not None else None
            ),
            "theta_ja_c_per_w": (
                quantize_float(d.theta_ja_c_per_w, PREC_TEMP_C)
                if d.theta_ja_c_per_w is not None
                else None
            ),
            "confirmed": bool(d.confirmed),
            "note": d.note if include_notes else "",
        }
        if d.estimated_dissipation_w is not None:
            d_item["estimated_dissipation_w"] = quantize_float(d.estimated_dissipation_w, PREC_W)
        if d.power_source:
            d_item["power_source"] = d.power_source
        if d.power_confidence:
            d_item["power_confidence"] = d.power_confidence
        if d.power_basis:
            d_item["power_basis"] = d.power_basis
        if d.thermal_source:
            d_item["thermal_source"] = d.thermal_source
        if d.thermal_basis:
            d_item["thermal_basis"] = d.thermal_basis
        if d.field_provenance:
            d_item["field_provenance"] = dict(d.field_provenance)
        if d.package_family and d.package_family.strip():
            d_item["package_family"] = d.package_family.strip()
        if d.theta_jb_c_per_w is not None:
            d_item["theta_jb_c_per_w"] = quantize_float(d.theta_jb_c_per_w, PREC_TEMP_C)
        if d.theta_jc_c_per_w is not None:
            d_item["theta_jc_c_per_w"] = quantize_float(d.theta_jc_c_per_w, PREC_TEMP_C)
        if getattr(d, "theta_jc_bottom_c_per_w", None) is not None:
            d_item["theta_jc_bottom_c_per_w"] = quantize_float(
                d.theta_jc_bottom_c_per_w, PREC_TEMP_C
            )
        if getattr(d, "psi_jt_c_per_w", None) is not None:
            d_item["psi_jt_c_per_w"] = quantize_float(d.psi_jt_c_per_w, PREC_TEMP_C)
        if getattr(d, "psi_jb_c_per_w", None) is not None:
            d_item["psi_jb_c_per_w"] = quantize_float(d.psi_jb_c_per_w, PREC_TEMP_C)
        if getattr(d, "interconnect_mode", None) in ("auto", "legacy_2r"):
            d_item["interconnect_mode"] = d.interconnect_mode
        if isinstance(getattr(d, "interconnect", None), Mapping) and d.interconnect:
            clean_ic = {k: v for k, v in d.interconnect.items() if v is not None}
            if clean_ic:
                d_item["interconnect"] = clean_ic
        if d.heatsink_rth_c_per_w is not None:
            d_item["heatsink_rth_c_per_w"] = quantize_float(d.heatsink_rth_c_per_w, PREC_TEMP_C)
        if getattr(d, "heatsink_fin_density_per_cm", None) is not None:
            d_item["heatsink_fin_density_per_cm"] = round(
                float(d.heatsink_fin_density_per_cm), 4
            )
        if getattr(d, "heatsink_conductivity_w_per_mk", None) is not None:
            d_item["heatsink_conductivity_w_per_mk"] = round(
                float(d.heatsink_conductivity_w_per_mk), 4
            )
        if getattr(d, "heatsink_fin_height_mm", None) is not None:
            d_item["heatsink_fin_height_mm"] = quantize_float(d.heatsink_fin_height_mm, PREC_MM)
        if d.tj_max_c is not None:
            d_item["tj_max_c"] = quantize_float(d.tj_max_c, PREC_TEMP_C)
        if d.layer and d.layer.strip():
            d_item["layer"] = d.layer.strip()
        if d.footprint_size_mm is not None and len(d.footprint_size_mm) == 2:
            d_item["footprint_size_mm"] = [
                quantize_float(d.footprint_size_mm[0], PREC_MM),
                quantize_float(d.footprint_size_mm[1], PREC_MM),
            ]
        est_w = getattr(d, "estimated_dissipation_w", None)
        if est_w is not None:
            est_q = quantize_float(est_w, PREC_W)
            if est_q is not None:
                d_item["estimated_dissipation_w"] = est_q
        for skey in (
            "power_source",
            "power_confidence",
            "power_basis",
            "thermal_source",
            "thermal_basis",
        ):
            sval = getattr(d, skey, None)
            if isinstance(sval, str) and sval.strip():
                d_item[skey] = sval.strip()
        dev_fp = getattr(d, "field_provenance", None)
        if isinstance(dev_fp, Mapping) and dev_fp:
            d_item["field_provenance"] = dict(dev_fp)
        devices_list.append(d_item)

    out: dict[str, Any] = {
        "schema_version": intent.schema_version,
        "ambient_temp_c": _q0(intent.ambient_temp_c, PREC_TEMP_C),
        "ground_nets": sorted(dict.fromkeys(intent.ground_nets)),
        "rails": rails_list,
        "devices": devices_list,
    }
    if intent.stackup_preset and intent.stackup_preset.strip():
        out["stackup_preset"] = intent.stackup_preset.strip()
    out.update({k: v for k, v in intent.to_compact_dict().items() if k not in out})
    return out


def intent_from_dict(
    data: Mapping[str, Any],
    *,
    base_intent: PowerIntent | None = None,
) -> tuple[PowerIntent, dict[str, dict[str, Any]]]:
    """Parse a JSON/YAML mapping into `(PowerIntent, extra_rail_fields)` cleanly."""
    rail_fields = _rail_field_names()
    dev_fields = _device_field_names()
    extra_rail_fields: dict[str, dict[str, Any]] = {}

    schema_version = str(
        data.get("schema_version", base_intent.schema_version if base_intent else "0.1")
    )
    ambient_raw = data.get("ambient_temp_c", base_intent.ambient_temp_c if base_intent else 25.0)
    ambient_temp_c = float(ambient_raw) if ambient_raw is not None else 25.0
    ground_nets = [
        str(g).strip()
        for g in (
            data.get("ground_nets")
            if data.get("ground_nets") is not None
            else (base_intent.ground_nets if base_intent else [])
        )
        if str(g).strip()
    ]

    rails_in = data.get("rails")
    rails_out: list[PowerRailIntent] = []
    if isinstance(rails_in, Sequence) and not isinstance(rails_in, (str, bytes)):
        for raw_r in rails_in:
            if not isinstance(raw_r, Mapping):
                continue
            net_name = str(raw_r.get("net") or "").strip()
            if not net_name:
                continue
            src_refs = [str(x).strip() for x in (raw_r.get("source_refs") or []) if str(x).strip()]
            raw_loads = (
                raw_r.get("load_refs")
                if raw_r.get("load_refs") is not None
                else raw_r.get("sink_refs")
            )
            load_refs = [str(x).strip() for x in (raw_loads or []) if str(x).strip()]
            cap_refs = [
                str(x).strip() for x in (raw_r.get("decoupling_cap_refs") or []) if str(x).strip()
            ]
            v_raw = raw_r.get("nominal_voltage_v")
            if v_raw is None:
                v_raw = raw_r.get("nominal_v")
            i_raw = raw_r.get("max_current_a")
            drop_raw = raw_r.get("max_ir_drop_mv", DEFAULT_MAX_IR_DROP_MV)
            kwargs: dict[str, Any] = {
                "net": net_name,
                "nominal_voltage_v": float(v_raw) if v_raw is not None else None,
                "max_current_a": float(i_raw) if i_raw is not None else None,
                "supply_limit_a": raw_r.get("supply_limit_a"),
                "load_limits_a": raw_r.get("load_limits_a") or {},
                "source_refs": list(dict.fromkeys(src_refs)),
                "load_refs": list(dict.fromkeys(load_refs)),
                "max_ir_drop_mv": (
                    float(drop_raw) if drop_raw is not None else DEFAULT_MAX_IR_DROP_MV
                ),
                "confirmed": raw_r.get("confirmed") is True,
                "role_source": str(raw_r.get("role_source") or "intent"),
                "voltage_inferred": raw_r.get("voltage_inferred") is True,
                "budget_explicit": raw_r.get(
                    "budget_explicit", raw_r.get("max_ir_drop_mv") is not None
                )
                is True,
                "optional_load_refs": [str(r) for r in raw_r.get("optional_load_refs") or []],
                "decoupling_cap_refs": list(dict.fromkeys(cap_refs)),
            }
            sugg_raw = raw_r.get("suggested_current_a")
            if sugg_raw is not None and "suggested_current_a" in rail_fields:
                kwargs["suggested_current_a"] = float(sugg_raw)
            raw_rfp = raw_r.get("field_provenance")
            if isinstance(raw_rfp, Mapping) and raw_rfp and "field_provenance" in rail_fields:
                kwargs["field_provenance"] = dict(raw_rfp)
            if raw_r.get("note"):
                kwargs["note"] = str(raw_r["note"])

            sc = _clean_float_map(raw_r.get("sink_currents"))
            sw = _clean_float_map(raw_r.get("sink_weights") or raw_r.get("load_weights"))
            ret_gnd = raw_r.get("return_gnd_net")
            ret_gnd_clean = (
                str(ret_gnd).strip() if isinstance(ret_gnd, str) and ret_gnd.strip() else None
            )
            if sc or sw or ret_gnd_clean:
                extra_rail_fields[net_name] = {
                    "sink_currents": sc,
                    "sink_weights": sw,
                    **({"return_gnd_net": ret_gnd_clean} if ret_gnd_clean else {}),
                }
            if "sink_currents" in rail_fields:
                kwargs["sink_currents"] = sc
            if "sink_weights" in rail_fields:
                kwargs["sink_weights"] = sw
            if "return_gnd_net" in rail_fields and ret_gnd_clean is not None:
                kwargs["return_gnd_net"] = ret_gnd_clean
            rails_out.append(PowerRailIntent(**kwargs))
    elif base_intent is not None:
        rails_out = list(base_intent.rails)

    devices_in = data.get("devices")
    devices_out: list[DevicePowerIntent] = []
    if isinstance(devices_in, Sequence) and not isinstance(devices_in, (str, bytes)):
        for raw_d in devices_in:
            if not isinstance(raw_d, Mapping):
                continue
            ref = str(raw_d.get("refdes") or "").strip()
            if not ref:
                continue
            p_raw = raw_d.get("dissipation_w")
            if p_raw is None:
                p_raw = raw_d.get("power_w")
            rth_raw = raw_d.get("theta_ja_c_per_w")
            dkw: dict[str, Any] = {
                "refdes": ref,
                "dissipation_w": float(p_raw) if p_raw is not None else None,
                "theta_ja_c_per_w": float(rth_raw) if rth_raw is not None else None,
                "confirmed": raw_d.get("confirmed") is True,
            }
            if raw_d.get("note"):
                dkw["note"] = str(raw_d["note"])
            raw_pkg = raw_d.get("package_family")
            if isinstance(raw_pkg, str) and raw_pkg.strip():
                dkw["package_family"] = raw_pkg.strip()
            for fkey in (
                "estimated_dissipation_w",
                "theta_jb_c_per_w",
                "theta_jc_c_per_w",
                "theta_jc_bottom_c_per_w",
                "psi_jt_c_per_w",
                "psi_jb_c_per_w",
                "heatsink_rth_c_per_w",
                "heatsink_fin_density_per_cm",
                "heatsink_conductivity_w_per_mk",
                "heatsink_fin_height_mm",
                "tj_max_c",
            ):
                fval = raw_d.get(fkey)
                if fval is None and fkey == "tj_max_c":
                    fval = raw_d.get("t_j_max_c")
                if fval is not None:
                    dkw[fkey] = float(fval)
            for skey in (
                "power_source",
                "power_confidence",
                "power_basis",
                "thermal_source",
                "thermal_basis",
            ):
                sval = raw_d.get(skey)
                if isinstance(sval, str) and sval.strip():
                    dkw[skey] = sval.strip()
            raw_tms = raw_d.get("thermal_model_source")
            if isinstance(raw_tms, str) and raw_tms.strip():
                dkw.setdefault("thermal_basis", raw_tms.strip())
                dkw.setdefault("thermal_source", "user")
            raw_dfp = raw_d.get("field_provenance")
            if isinstance(raw_dfp, Mapping) and raw_dfp:
                dkw["field_provenance"] = dict(raw_dfp)
            raw_ic_mode = raw_d.get("interconnect_mode")
            if isinstance(raw_ic_mode, str) and raw_ic_mode.strip() in ("auto", "legacy_2r"):
                dkw["interconnect_mode"] = raw_ic_mode.strip()
            raw_ic = raw_d.get("interconnect")
            if isinstance(raw_ic, Mapping) and raw_ic:
                clean_ic = {k: v for k, v in raw_ic.items() if v is not None}
                if clean_ic:
                    dkw["interconnect"] = clean_ic
            raw_layer = raw_d.get("layer")
            if not (isinstance(raw_layer, str) and raw_layer.strip()):
                raw_layer = raw_d.get("mounting_side")
            if isinstance(raw_layer, str) and raw_layer.strip():
                dkw["layer"] = raw_layer.strip()
            raw_fp = raw_d.get("footprint_size_mm")
            if isinstance(raw_fp, (list, tuple)) and len(raw_fp) == 2:
                dkw["footprint_size_mm"] = (float(raw_fp[0]), float(raw_fp[1]))
            # Filter to accepted fields for forward/backward compatibility.
            dkw = {k: v for k, v in dkw.items() if k in dev_fields}
            devices_out.append(DevicePowerIntent(**dkw))
    elif base_intent is not None:
        devices_out = list(base_intent.devices)

    raw_preset = data.get(
        "stackup_preset",
        base_intent.stackup_preset if base_intent else None,
    )
    stackup_preset = (
        str(raw_preset).strip() if isinstance(raw_preset, str) and raw_preset.strip() else None
    )
    if "thermal_env" in data:
        thermal_env = ThermalEnvironmentIntent.from_dict(data.get("thermal_env"))
    elif base_intent is not None:
        thermal_env = base_intent.thermal_env
    else:
        thermal_env = None
    intent = PowerIntent(
        schema_version=schema_version,
        ambient_temp_c=ambient_temp_c,
        ground_nets=list(dict.fromkeys(ground_nets)),
        rails=rails_out,
        devices=devices_out,
        stackup_preset=stackup_preset,
        thermal_env=thermal_env,
    )
    from eprjphys.core.component_models import LoadGroupIntent
    from eprjphys.core.intent import RegulatorIntent, power_intent_from_dict

    ext_keys = (
        "loads",
        "regulators",
        "series_links",
        "analysis",
        "models",
        "provenance",
        "bucks",
        "boosts",
        "dismissed_items",
        "c_at_bias",
    )
    ext_payload: dict[str, Any] = {k: data[k] for k in ext_keys if k in data}
    if isinstance(ext_payload.get("regulators"), Sequence) and not isinstance(
        ext_payload["regulators"], (str, bytes)
    ):
        reg_fields = {f.name for f in dataclasses.fields(RegulatorIntent)}
        cleaned_regs: list[Any] = []
        for raw_reg in ext_payload["regulators"]:
            if not isinstance(raw_reg, Mapping):
                cleaned_regs.append(raw_reg)
                continue
            rdict = dict(raw_reg)
            if rdict.get("voltage_v") is None and rdict.get("v_out_v") is not None:
                rdict["voltage_v"] = rdict["v_out_v"]
            if rdict.get("efficiency_pct") is None and rdict.get("efficiency") is not None:
                eff = float(rdict["efficiency"])
                rdict["efficiency_pct"] = eff * 100.0 if 0.0 < eff <= 1.0 else eff
            cleaned_regs.append({k: v for k, v in rdict.items() if k in reg_fields})
        ext_payload["regulators"] = cleaned_regs
    load_prov_from_items: dict[str, dict[str, Any]] = {}
    if isinstance(ext_payload.get("loads"), Sequence) and not isinstance(
        ext_payload["loads"], (str, bytes)
    ):
        load_fields = {f.name for f in dataclasses.fields(LoadGroupIntent)}
        cleaned_loads: list[Any] = []
        for raw_load in ext_payload["loads"]:
            if not isinstance(raw_load, Mapping):
                cleaned_loads.append(raw_load)
                continue
            ldict = dict(raw_load)
            if ldict.get("current_a") is None and ldict.get("i_dc_a") is not None:
                ldict["current_a"] = float(ldict["i_dc_a"])
            if (
                ldict.get("dc_tolerance") is None
                and ldict.get("total_tolerance") is None
                and ldict.get("tolerance_pct") is not None
            ):
                ldict["dc_tolerance"] = f"{ldict['tolerance_pct']}%"
            raw_lfp = ldict.get("field_provenance")
            l_ref = str(ldict.get("refdes") or "").strip()
            l_net = str(ldict.get("net") or "").strip()
            if isinstance(raw_lfp, Mapping) and raw_lfp and l_ref and l_net:
                load_prov_from_items[f"{l_ref}.{l_net}"] = dict(raw_lfp)
            cleaned_loads.append({k: v for k, v in ldict.items() if k in load_fields})
        ext_payload["loads"] = cleaned_loads

    extra = power_intent_from_dict(ext_payload)
    for key in ext_keys:
        setattr(
            intent, key, getattr(extra if key in data or base_intent is None else base_intent, key)
        )
    if load_prov_from_items:
        analysis_copy = dict(intent.analysis) if isinstance(intent.analysis, Mapping) else {}
        inf_copy = (
            dict(analysis_copy["inference"])
            if isinstance(analysis_copy.get("inference"), Mapping)
            else {}
        )
        lp_copy = (
            dict(inf_copy["load_provenance"])
            if isinstance(inf_copy.get("load_provenance"), Mapping)
            else {}
        )
        lp_copy.update(load_prov_from_items)
        inf_copy["load_provenance"] = lp_copy
        analysis_copy["inference"] = inf_copy
        intent.analysis = analysis_copy
    return intent, extra_rail_fields


def _read_yaml_extra_rail_fields(
    intent_path: Path | None,
) -> dict[str, dict[str, dict[str, float]]]:
    """Read `sink_currents`/`sink_weights` directly from YAML when not yet on `PowerRailIntent`."""
    if intent_path is None or not intent_path.is_file():
        return {}
    try:
        from eprjphys.vcs.archive import read_board_bytes

        raw = yaml.safe_load(read_board_bytes(intent_path).decode("utf-8")) or {}
    except (OSError, yaml.YAMLError):
        return {}
    extras: dict[str, dict[str, dict[str, float]]] = {}
    for item in raw.get("rails", []) or []:
        if not isinstance(item, Mapping):
            continue
        net = str(item.get("net") or "").strip()
        if not net:
            continue
        sc = _clean_float_map(item.get("sink_currents"))
        sw = _clean_float_map(item.get("sink_weights") or item.get("load_weights"))
        if sc or sw:
            extras[net] = {"sink_currents": sc, "sink_weights": sw}
    return extras


def save_intent(
    intent_data: PowerIntent | Mapping[str, Any],
    intent_path: Path | str,
    *,
    board: BoardGeometry | None = None,
    include_notes: bool = False,
) -> PowerIntent:
    """Save `PowerIntent` (or dict payload) cleanly to `power-intent.yaml`."""
    out_path = Path(intent_path)
    if isinstance(intent_data, PowerIntent):
        intent = intent_data
        extra_fields: dict[str, dict[str, Any]] = {}
    else:
        base_intent = draft_power_intent_from_board(board) if board is not None else None
        intent, extra_fields = intent_from_dict(intent_data, base_intent=base_intent)

    payload = intent.to_compact_dict(include_notes=include_notes)
    # Preserve per-load sink_currents / sink_weights / return_gnd_net in YAML even if
    # PowerRailIntent does not yet serialize them natively.
    if extra_fields and isinstance(payload.get("rails"), list):
        for r_dict in payload["rails"]:
            net = r_dict.get("net")
            if net in extra_fields:
                sc = extra_fields[net].get("sink_currents") or {}
                sw = extra_fields[net].get("sink_weights") or {}
                ret_gnd = extra_fields[net].get("return_gnd_net")
                if sc and "sink_currents" not in r_dict:
                    r_dict["sink_currents"] = {k: _q0(v, PREC_A) for k, v in sorted(sc.items())}
                if sw and "sink_weights" not in r_dict:
                    r_dict["sink_weights"] = {k: _q0(v, 4) for k, v in sorted(sw.items())}
                if ret_gnd and "return_gnd_net" not in r_dict:
                    r_dict["return_gnd_net"] = str(ret_gnd)

    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(dumps_canonical_yaml(payload), encoding="utf-8", newline="\n")
    return intent


def resolve_rail_inputs_with_provenance(board, **kwargs):
    """Return the original five rail inputs and a separate source map for the same solve."""
    path = kwargs.get("intent_path")
    intent = kwargs.get("intent")
    if intent is None:
        intent = _safe_load_power_intent(path)[0] if path else _draft_intent(board)
    args = {k: kwargs[k] for k in ("net", "source_refs", "sink_refs", "voltage_v", "current_a")
            if k in kwargs}
    values = resolve_rail_inputs(board, intent=intent, **args)
    origins = rail_origins(intent, *values[:3], kwargs, from_file=path is not None)
    return values, parameter_sources(origins)


def resolve_rail_inputs(
    board: BoardGeometry,
    *,
    net: str | None = None,
    intent: PowerIntent | None = None,
    intent_path: Path | None = None,
    source_refs: list[str] | None = None,
    sink_refs: list[str] | None = None,
    voltage_v: float | None = None,
    current_a: float | None = None,
) -> tuple[str, list[str], list[str], float, float]:
    """Resolve `(target_net, source_refs, sink_refs, voltage_v, current_a)` deterministically."""
    if voltage_v is not None:
        if isinstance(voltage_v, bool):
            raise ValueError(
                "Parameter 'voltage_v' must be a finite positive number (> 0 V), "
                f"got {voltage_v!r}."
            )
        parsed_v = float(voltage_v)
        if not math.isfinite(parsed_v) or parsed_v <= 0.0:
            raise ValueError(
                "Parameter 'voltage_v' must be a finite positive number (> 0 V), "
                f"got {voltage_v!r}."
            )
    if net is not None:
        require_assigned_net(net)
    if intent is None:
        if intent_path is not None:
            intent, _ = _safe_load_power_intent(intent_path)
        else:
            intent = _draft_intent(board)

    if net is None:
        target_net, auto_src, auto_snk, auto_v, auto_i = pick_default_rail(board, intent)
        require_assigned_net(target_net)
    else:
        target_net = net
        matching = next((r for r in intent.rails if r.net == net), None)
        pad_refs = list(dict.fromkeys(p.refdes for p in board.pads_on_net(net) if p.refdes))
        auto_src = (
            [r for r in matching.source_refs if r in pad_refs] if matching is not None else []
        ) or (pad_refs[:1] if pad_refs else [])
        auto_snk = (
            [r for r in matching.load_refs if r in pad_refs and r not in auto_src]
            if matching is not None
            else []
        ) or [r for r in pad_refs if r not in auto_src]
        if not auto_snk and len(auto_src) >= 2:
            primary_src = auto_src[:1]
            auto_snk = list(
                dict.fromkeys([*auto_src[1:], *(r for r in pad_refs if r not in primary_src)])
            )
            auto_src = primary_src
        auto_v = (
            float(matching.nominal_voltage_v)
            if (matching and matching.nominal_voltage_v is not None)
            else 3.3
        )
        auto_i = (
            float(matching.max_current_a)
            if (matching and matching.max_current_a is not None)
            else UNIT_CURRENT_A
        )

    final_src = source_refs if source_refs else auto_src
    final_snk = sink_refs if sink_refs else auto_snk
    if not final_src or not final_snk:
        raise ValueError(
            f"Net '{target_net}' requires non-empty source_refs and sink_refs "
            f"(resolved sources={final_src}, sinks={final_snk})."
        )
    resolved_v = float(voltage_v if voltage_v is not None else auto_v)
    if not math.isfinite(resolved_v) or resolved_v <= 0.0:
        raise ValueError(
            f"Resolved rail voltage must be a finite positive number (> 0 V), got {resolved_v!r}."
        )
    return (
        target_net,
        list(final_src),
        list(final_snk),
        resolved_v,
        float(current_a if current_a is not None else auto_i),
    )


def _extract_intent_extras(
    intent: PowerIntent | None,
    target_net: str,
    *,
    intent_path: Path | None = None,
    extra_rail_fields: Mapping[str, Mapping[str, Any]] | None = None,
) -> tuple[dict[str, float], dict[str, float], dict[str, float], float]:
    """Extract `(sink_currents, sink_weights, device_powers_w, max_ir_drop_mv)` from intent."""
    sink_currents: dict[str, float] = {}
    sink_weights: dict[str, float] = {}
    device_powers_w: dict[str, float] = {}
    max_ir_drop_mv: float = DEFAULT_MAX_IR_DROP_MV

    if intent is not None:
        matching = next((r for r in intent.rails if r.net == target_net), None)
        if matching is not None:
            max_ir_drop_mv = float(matching.max_ir_drop_mv or DEFAULT_MAX_IR_DROP_MV)
            sink_currents.update(_clean_float_map(getattr(matching, "sink_currents", None)))
            sink_weights.update(_clean_float_map(getattr(matching, "sink_weights", None)))
        device_powers_w.update(intent.device_powers_dict())

    if intent_path is not None:
        file_extras = _read_yaml_extra_rail_fields(intent_path)
        if target_net in file_extras:
            if not sink_currents:
                sink_currents.update(file_extras[target_net].get("sink_currents") or {})
            if not sink_weights:
                sink_weights.update(file_extras[target_net].get("sink_weights") or {})

    if extra_rail_fields and target_net in extra_rail_fields:
        ext = extra_rail_fields[target_net]
        if not sink_currents:
            sink_currents.update(_clean_float_map(ext.get("sink_currents")))
        if not sink_weights:
            sink_weights.update(
                _clean_float_map(ext.get("sink_weights") or ext.get("load_weights"))
            )

    return sink_currents, sink_weights, device_powers_w, max_ir_drop_mv


def inspect_rail_roles(
    board: BoardGeometry,
    *,
    net: str | None = None,
    intent: PowerIntent | None = None,
    intent_path: Path | None = None,
    extra_rail_fields: Mapping[str, Mapping[str, Any]] | None = None,
) -> dict[str, Any]:
    """Return auto-detected or intent-configured component roles for a rail."""
    if intent is None:
        intent, _ = load_or_draft_intent(board, intent_path=intent_path)

    target_net = net
    if not target_net:
        try:
            target_net, *_ = pick_default_rail(board, intent)
        except ValueError:
            target_net = intent.rails[0].net if intent.rails else ""

    if not target_net:
        return {
            "net": "",
            "source_refs": [],
            "sink_refs": [],
            "decoupling_cap_refs": [],
            "all_refs": [],
            "nominal_voltage_v": 3.3,
            "max_current_a": None,
            "max_ir_drop_mv": DEFAULT_MAX_IR_DROP_MV,
            "sink_currents": {},
            "sink_weights": {},
            "components": [],
        }

    net_pads = board.pads_on_net(target_net)
    pad_counts: dict[str, int] = {}
    for pad in net_pads:
        if pad.refdes:
            pad_counts[pad.refdes] = pad_counts.get(pad.refdes, 0) + 1
    all_refs = sorted(pad_counts.keys())

    matching = next((r for r in intent.rails if r.net == target_net), None)
    cap_refs = (
        sorted(r for r in matching.decoupling_cap_refs if r in pad_counts)
        if matching is not None
        else []
    )
    cap_set = set(cap_refs)

    try:
        _, src_refs, snk_refs, nom_v, max_i = resolve_rail_inputs(
            board,
            net=target_net,
            intent=intent,
        )
    except ValueError:
        src_refs = (
            [r for r in matching.source_refs if r in pad_counts] if matching is not None else []
        )
        snk_refs = (
            [r for r in matching.load_refs if r in pad_counts and r not in src_refs]
            if matching is not None
            else []
        )
        nom_v = (
            float(matching.nominal_voltage_v)
            if (matching and matching.nominal_voltage_v is not None)
            else 3.3
        )
        max_i = (
            float(matching.max_current_a)
            if (matching and matching.max_current_a is not None)
            else 1.0
        )

    src_set = set(src_refs)
    snk_set = set(snk_refs)
    sc, sw, dev_powers, max_drop_mv = _extract_intent_extras(
        intent,
        target_net,
        intent_path=intent_path,
        extra_rail_fields=extra_rail_fields,
    )

    inf = intent.analysis.get("inference", {}) if isinstance(intent.analysis, Mapping) else {}
    raw_defaults = inf.get("role_defaults", {}) if isinstance(inf, Mapping) else {}
    net_defaults = raw_defaults.get(target_net) if isinstance(raw_defaults, Mapping) else None
    if not isinstance(net_defaults, Mapping):
        from eprjphys.core.power_draft import populate_rail_role_defaults

        temp_intent = replace(intent, analysis=dict(intent.analysis or {}))
        if matching is None:
            temp_intent = replace(
                temp_intent,
                rails=[
                    *temp_intent.rails,
                    PowerRailIntent(
                        net=target_net,
                        nominal_voltage_v=nom_v,
                        source_refs=list(src_refs),
                        load_refs=list(snk_refs),
                        decoupling_cap_refs=list(cap_refs),
                    ),
                ],
            )
        computed = populate_rail_role_defaults(temp_intent, board, None)
        net_defaults = computed.get(target_net, {})

    est_load_curr = dict(net_defaults.get("load_currents_a") or {})
    est_load_lim = dict(net_defaults.get("load_limits_a") or {})
    est_load_sources = dict(net_defaults.get("load_sources") or {})
    est_load_bases = dict(net_defaults.get("load_bases") or {})
    from eprjphys.core.power_draft import compute_relative_load_weights

    est_weights = compute_relative_load_weights(
        list(snk_refs),
        {**est_load_curr, **sc},
        sw,
    )
    src_roles_meta = dict(net_defaults.get("source_roles") or {})

    components: list[dict[str, Any]] = []
    for ref in all_refs:
        if ref in src_set:
            role = "source"
        elif ref in snk_set:
            role = "sink"
        elif ref in cap_set:
            role = "decoupling"
        else:
            role = "ignore"
        s_meta = src_roles_meta.get(ref) if isinstance(src_roles_meta.get(ref), Mapping) else {}
        components.append(
            {
                "refdes": ref,
                "role": role,
                "pad_count": pad_counts[ref],
                "current_a": quantize_float(sc[ref], PREC_A) if ref in sc else None,
                "estimated_current_a": (
                    quantize_float(est_load_curr[ref], PREC_A)
                    if ref in est_load_curr and est_load_curr[ref] is not None
                    else None
                ),
                "limit_a": (
                    quantize_float(matching.load_limits_a[ref], PREC_A)
                    if matching and ref in matching.load_limits_a
                    else None
                ),
                "estimated_limit_a": (
                    quantize_float(est_load_lim[ref], PREC_A)
                    if ref in est_load_lim and est_load_lim[ref] is not None
                    else None
                ),
                "weight": quantize_float(sw[ref], 4) if ref in sw else None,
                "estimated_weight": (
                    quantize_float(est_weights[ref], 4)
                    if ref in est_weights and est_weights[ref] is not None
                    else 1.0
                ),
                "current_source": est_load_sources.get(ref),
                "current_basis": est_load_bases.get(ref),
                "source_label_zh": s_meta.get("label_zh"),
                "source_rating_a": (
                    quantize_float(s_meta["rating_a"], PREC_A)
                    if s_meta.get("rating_a") is not None
                    else None
                ),
                "source_provenance": (
                    {
                        "source": s_meta.get("source") or "heuristic_default",
                        "basis": s_meta.get("basis") or "",
                    }
                    if s_meta
                    else None
                ),
                "dissipation_w": (
                    quantize_float(dev_powers[ref], PREC_W) if ref in dev_powers else None
                ),
            }
        )

    est_supply_a = net_defaults.get("supply_limit_a")
    return {
        "net": target_net,
        "source_refs": sorted(dict.fromkeys(src_refs)),
        "sink_refs": sorted(dict.fromkeys(snk_refs)),
        "decoupling_cap_refs": cap_refs,
        "all_refs": all_refs,
        "nominal_voltage_v": _q0(nom_v, PREC_V),
        "max_current_a": (
            _q0(max_i, PREC_A) if matching and matching.max_current_a is not None else None
        ),
        "role_source": matching.role_source if matching else "heuristic",
        "supply_limit_a": matching.supply_limit_a if matching else None,
        "estimated_supply_limit_a": (
            _q0(est_supply_a, PREC_A) if est_supply_a is not None else None
        ),
        "supply_source": net_defaults.get("supply_source") or "heuristic_default",
        "supply_basis": net_defaults.get("supply_basis") or "",
        "load_limits_a": dict(matching.load_limits_a) if matching else {},
        "estimated_load_limits_a": {
            k: _q0(v, PREC_A) for k, v in sorted(est_load_lim.items()) if v is not None
        },
        "estimated_load_currents_a": {
            k: _q0(v, PREC_A) for k, v in sorted(est_load_curr.items()) if v is not None
        },
        "estimated_sink_weights": {
            k: _q0(v, 4) for k, v in sorted(est_weights.items()) if v is not None
        },
        "optional_load_refs": list(matching.optional_load_refs) if matching else [],
        "confirmed": bool(matching and matching.confirmed),
        "max_ir_drop_mv": _q0(max_drop_mv, PREC_MV),
        "sink_currents": {k: _q0(v, PREC_A) for k, v in sorted(sc.items())},
        "sink_weights": {k: _q0(v, 4) for k, v in sorted(sw.items())},
        "components": components,
    }


def _resolve_file_intent(
    board_or_path: BoardGeometry | Path | str,
    intent: PowerIntent | None,
    intent_path: Path | str | None,
) -> PowerIntent | None:
    if intent is not None:
        return intent
    if intent_path is not None:
        return load_power_intent(Path(intent_path))
    if isinstance(board_or_path, (str, Path)):
        path = Path(board_or_path)
        folder = path if path.is_dir() else path.parent
        sibling = folder / "power-intent.yaml"
        if sibling.is_file():
            return load_power_intent(sibling)
    return None
