"""Resolve the same read-only thermal inputs for the panel, CLI and MCP."""

from __future__ import annotations

import math
import os
import tempfile
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from eprjphys.core.intent import PowerIntent


def _enabled_sources(
    catalog: Mapping[str, Any], intent: PowerIntent | None,
) -> list[dict[str, Any]]:
    """Reuse the catalog decision, including explicit zeroes and stale draft rejection."""
    saved = {d.refdes: d for d in intent.devices} if intent else {}
    sources = []
    for part in catalog["components"]:
        if not part.get("auto_enable_heat"):
            continue
        watts = part.get("estimated_dissipation_w")
        if watts is None or watts <= 0:
            continue
        ref = part["ref"]
        item = {"refdes": ref, "dissipation_w": watts}
        if "power_confirmed" in part:
            item["power_confirmed"] = part["power_confirmed"]
        for key in ("power_source", "power_basis", "power_confidence"):
            if part.get(key):
                item[key] = part[key]
        d = saved.get(ref)
        if d is not None:
            # A generated package template in a DC draft is not a measured
            # junction-to-board path. Only restore a deliberate model override.
            if d.thermal_source == "pad_flux":
                item["pad_heat_only"] = True
            elif d.thermal_source in {"user", "user_manual"} or (
                not d.thermal_source and item.get("power_source") in {"user", "user_manual"}
            ):
                for key in (
                    "theta_jb_c_per_w", "theta_jc_c_per_w", "theta_jc_bottom_c_per_w",
                    "psi_jt_c_per_w", "psi_jb_c_per_w", "interconnect_mode", "interconnect",
                    "package_family", "layer", "heatsink_rth_c_per_w", "tj_max_c",
                ):
                    value = getattr(d, key, None)
                    if value is not None:
                        item[key] = dict(value) if isinstance(value, Mapping) else value
                if d.footprint_size_mm:
                    item["footprint_size_mm"] = list(d.footprint_size_mm)
                if d.thermal_basis:
                    item["thermal_model_source"] = d.thermal_basis
        sources.append(item)
    return sources


def thermal_options(
    data: Mapping[str, Any],
    intent: PowerIntent | None,
    catalog: Callable[[], Mapping[str, Any]],
) -> dict[str, Any]:
    """An explicit device list replaces all defaults, including when it is empty."""
    trial = dict(data)
    solve_mode = trial.get("mode", "steady")
    if solve_mode not in ("steady", "transient"):
        raise ValueError("mode 仅支持 steady 或 transient。")
    if solve_mode == "transient":
        from eprjphys.orchestration.thermal_schemas import ThermalTransientOptions

        raw_tr = trial.get("transient")
        if raw_tr is not None and not isinstance(raw_tr, Mapping):
            raise ValueError("transient 配置必须为对象。")
        tr_model = ThermalTransientOptions.model_validate(dict(raw_tr) if raw_tr else {})
        trial["mode"] = "transient"
        trial["transient"] = tr_model.model_dump(mode="json", exclude_none=True)
    elif "transient" in trial and trial["transient"] is None:
        trial.pop("transient", None)
    if trial.get("solids_3d") is not None:
        from eprjphys.orchestration.thermal_schemas import ThermalSolid3DInput

        raw_solids = trial["solids_3d"]
        if not isinstance(raw_solids, list):
            raise ValueError("solids_3d 必须为列表。")
        trial["solids_3d"] = [
            ThermalSolid3DInput.model_validate(item).model_dump(mode="json", exclude_none=True)
            for item in raw_solids
        ]
    if trial.get("air_gaps") is not None:
        from eprjphys.orchestration.thermal_schemas import AirGapInput

        raw_gaps = trial["air_gaps"]
        if not isinstance(raw_gaps, list):
            raise ValueError("air_gaps 必须为列表。")
        trial["air_gaps"] = [
            AirGapInput.model_validate(item).model_dump(mode="json", exclude_none=True)
            for item in raw_gaps
        ]
    if trial.get("solid_3d_material_overrides") is not None:
        from eprjphys.orchestration.thermal_schemas import SolidMaterialOverrideInput

        raw_ov = trial["solid_3d_material_overrides"]
        if not isinstance(raw_ov, Mapping):
            raise ValueError("solid_3d_material_overrides 必须为对象。")
        trial["solid_3d_material_overrides"] = {
            str(k): SolidMaterialOverrideInput.model_validate(v).model_dump(
                mode="json", exclude_none=True
            )
            for k, v in raw_ov.items()
        }
    if trial.get("solid_3d_tim") is not None:
        from eprjphys.orchestration.thermal_schemas import ThermalInterfaceInput

        trial["solid_3d_tim"] = ThermalInterfaceInput.model_validate(
            trial["solid_3d_tim"]
        ).model_dump(mode="json", exclude_none=True)
    if trial.get("max_solid_voxels") is not None:
        mv = trial["max_solid_voxels"]
        if isinstance(mv, bool) or not isinstance(mv, int) or mv < 1 or mv > 200000:
            raise ValueError("max_solid_voxels 必须为 1..200000 的整数。")
    for path_key in ("step_path", "obj_path"):
        if path_key in trial and trial[path_key] is not None:
            pv = str(trial[path_key]).strip()
            trial[path_key] = pv or None
    if "airflow" not in trial and trial.get("airflow_m_per_s") is not None:
        trial["airflow"] = trial.pop("airflow_m_per_s")
    for path_key in ("step_path", "obj_path"):
        if path_key in trial:
            raw_p = trial[path_key]
            if raw_p is None:
                trial.pop(path_key, None)
            elif isinstance(raw_p, (str, Path)):
                cleaned = str(raw_p).strip()
                if cleaned:
                    trial[path_key] = cleaned
                else:
                    trial.pop(path_key, None)
            elif not isinstance(raw_p, bytes):
                raise ValueError(f"{path_key} 必须为文件路径字符串。")
    if "discover_kicad_models" in trial and not isinstance(trial["discover_kicad_models"], bool):
        raise ValueError("discover_kicad_models 必须为布尔值。")
    if "kicad_3dmodel_dirs" in trial:
        raw_dirs = trial["kicad_3dmodel_dirs"]
        if raw_dirs is None:
            trial.pop("kicad_3dmodel_dirs", None)
        elif isinstance(raw_dirs, (list, tuple)):
            cleaned_dirs: list[str] = []
            for item in raw_dirs:
                if not isinstance(item, (str, Path)):
                    raise ValueError("kicad_3dmodel_dirs 中的每一项必须为目录路径字符串。")
                s = str(item).strip()
                if s:
                    cleaned_dirs.append(s)
            if cleaned_dirs:
                trial["kicad_3dmodel_dirs"] = cleaned_dirs
            else:
                trial.pop("kicad_3dmodel_dirs", None)
        else:
            raise ValueError("kicad_3dmodel_dirs 必须为目录路径列表。")
    if "solid_3d_tim" in trial:
        raw_tim = trial["solid_3d_tim"]
        if raw_tim is None:
            trial.pop("solid_3d_tim", None)
        elif isinstance(raw_tim, Mapping):
            from eprjphys.orchestration.thermal_schemas import Solid3DTimInput

            tim_model = Solid3DTimInput.model_validate(dict(raw_tim))
            trial["solid_3d_tim"] = tim_model.model_dump(mode="json")
    if "solid_3d_material_overrides" in trial:
        raw_ov = trial["solid_3d_material_overrides"]
        if raw_ov is None:
            trial.pop("solid_3d_material_overrides", None)
        elif isinstance(raw_ov, Mapping):
            from eprjphys.orchestration.thermal_schemas import SolidMaterialOverrideInput

            norm_ov: dict[str, Any] = {}
            for k, v in raw_ov.items():
                key_s = str(k).strip()
                if not key_s:
                    raise ValueError("solid_3d_material_overrides 的键不能为空。")
                if isinstance(v, str):
                    norm_ov[key_s] = v.strip()
                elif isinstance(v, Mapping):
                    norm_ov[key_s] = SolidMaterialOverrideInput.model_validate(dict(v)).model_dump(
                        mode="json", exclude_none=True
                    )
                else:
                    norm_ov[key_s] = v
            trial["solid_3d_material_overrides"] = norm_ov
        else:
            raise ValueError("solid_3d_material_overrides 必须为映射对象。")
    if "joule" in trial and not isinstance(trial["joule"], bool):
        raise ValueError("joule 必须为布尔值")
    if trial.get("joule"):
        raw_rails = trial.get("joule_rails")
        if raw_rails is not None:
            if not isinstance(raw_rails, list) or not raw_rails:
                raise ValueError("计入焦耳热需要至少指定一个供电网络。")
            seen_nets: set[str] = set()
            normalized_rails: list[dict[str, Any]] = []
            for item in raw_rails:
                if not isinstance(item, Mapping):
                    raise ValueError("joule_rails 中的每一项必须为对象。")
                r_net = item.get("net")
                r_current = item.get("current_a")
                if (
                    not isinstance(r_net, str) or not r_net.strip()
                    or isinstance(r_current, bool) or not isinstance(r_current, (float, int))
                    or not math.isfinite(r_current) or r_current <= 0
                ):
                    raise ValueError("计入焦耳热需要为每个网络指定大于零的实际负载电流。")
                r_net_clean = r_net.strip()
                if r_net_clean in seen_nets:
                    raise ValueError(f"焦耳热网络重复: {r_net_clean}")
                seen_nets.add(r_net_clean)
                if "include_loop_gnd" in item and not isinstance(item["include_loop_gnd"], bool):
                    raise ValueError("include_loop_gnd 必须为布尔值")
                normalized_item = dict(item)
                normalized_item["net"] = r_net_clean
                normalized_rails.append(normalized_item)
            trial["joule_rails"] = normalized_rails
            if isinstance(trial.get("net"), str) and trial["net"].strip():
                trial["net"] = trial["net"].strip()
        else:
            current = trial.get("current_a")
            net = trial.get("net")
            if (
                not isinstance(net, str) or not net.strip()
                or isinstance(current, bool) or not isinstance(current, (float, int))
                or not math.isfinite(current) or current <= 0
            ):
                raise ValueError("计入焦耳热需要指定网络和大于零的实际负载电流。")
            trial["net"] = net.strip()
    if "devices" not in trial:
        trial["devices"] = _enabled_sources(catalog(), intent)
    if intent is None:
        return trial
    trial.setdefault("ambient_temp_c", intent.ambient_temp_c)
    env = intent.thermal_env
    if env is None:
        return trial
    mode = trial.setdefault("convection", env.convection)
    keys = [
        "radiation", "emissivity", "radiation_sink_temp_c",
        "edge_cooling", "connector_cooling", "small_board_convection",
    ]
    # A change of cooling mode invalidates coefficients for the original mode.
    if mode == env.convection and mode in {"forced", "constant"}:
        keys.extend(("h_conv_top_w_per_m2k", "h_conv_bottom_w_per_m2k"))
        if mode == "forced":
            if env.airflow_m_per_s is not None:
                trial.setdefault("airflow", env.airflow_m_per_s)
            keys.extend(("airflow_side", "airflow_char_length_mm"))
    for key in keys:
        value = getattr(env, key)
        if value is not None:
            trial.setdefault(key, value)
    if trial.get("connector_cooling") is True and env.connector_conductance_w_per_k:
        trial.setdefault("connector_conductance_w_per_k", dict(env.connector_conductance_w_per_k))
    if env.edge_clamps:
        trial.setdefault("edge_clamps", list(env.edge_clamps))
    if env.chassis_contacts:
        trial.setdefault("chassis_contacts", list(env.chassis_contacts))
    return trial


def validate_thermal_3d_paths(
    data: Mapping[str, Any],
    *,
    allowed_roots: Sequence[Path | str] | None = None,
    base_dir: Path | str | None = None,
) -> dict[str, Any]:
    """Validate 3D STEP/OBJ/KiCad model paths against allowed workspace boundaries.

    Returns a shallow copy of ``data`` with validated, resolved path strings.
    Raises :class:`ValueError` if any path escapes the allowed workspace roots.
    """
    roots: list[Path] = []
    if allowed_roots:
        for r in allowed_roots:
            if r:
                roots.append(Path(r).expanduser().resolve())
    if env_root := os.environ.get("EPRJPHYS_MCP_OUTPUT_ROOT"):
        roots.append(Path(env_root).expanduser().resolve())
    if not roots:
        roots.append(Path.cwd().resolve())
        roots.append(Path(tempfile.gettempdir()).resolve())
    dedup_roots = tuple(dict.fromkeys(roots))
    anchor_dir = Path(base_dir).expanduser().resolve() if base_dir else dedup_roots[0]

    def _check_one(raw: str, label: str, *, expect_dir: bool = False) -> str:
        text = raw.strip()
        if not text:
            raise ValueError(f"{label} cannot be empty.")
        cand = Path(text).expanduser()
        if not cand.is_absolute():
            cand = anchor_dir / cand
        resolved = cand.resolve()
        if not any(resolved == root or resolved.is_relative_to(root) for root in dedup_roots):
            raise ValueError(
                f"{label} {raw!r} is outside allowed workspace boundaries."
            )
        if expect_dir:
            if resolved.exists() and not resolved.is_dir():
                raise ValueError(f"{label} must be a directory: {raw!r}")
        else:
            if not resolved.is_file():
                raise ValueError(f"{label} does not exist or is not a file: {raw!r}")
        return str(resolved)

    out = dict(data)
    for key in ("step_path", "obj_path"):
        val = out.get(key)
        if isinstance(val, (str, Path)) and str(val).strip():
            out[key] = _check_one(str(val), key, expect_dir=False)
    dirs = out.get("kicad_3dmodel_dirs")
    if isinstance(dirs, (list, tuple)):
        validated_dirs: list[str] = []
        for idx, d in enumerate(dirs):
            if isinstance(d, (str, Path)) and str(d).strip():
                validated_dirs.append(
                    _check_one(str(d), f"kicad_3dmodel_dirs[{idx}]", expect_dir=True)
                )
        out["kicad_3dmodel_dirs"] = validated_dirs
    return out


def joule_inputs(board, data, terminals, rail, extras=None) -> dict[str, Any]:
    """Validate the actual current at the pads before any copper heat is calculated."""
    from eprjphys.solvers.dc_ir_core import resolve_board_terminals

    net, sources, sinks, voltage, current = terminals
    if current != data.get("current_a") or set(sources).intersection(sinks):
        raise ValueError("焦耳热需要明确的工作电流和互不重叠的源端、负载端。")
    pads = tuple(board.pads_on_net(net))
    refs = {p.refdes for p in pads}
    if (set(sources) | set(sinks)) - refs:
        raise ValueError("部分源端或负载端不在所选网络上，请重新选择。")
    # Override both maps together. An old absolute map must never override an
    # explicit weight or the total actually entered in the thermal panel.
    amps = data.get("sink_currents")
    weights = data.get("sink_weights", data.get("load_weights"))
    inherit = amps is None and weights is None
    if inherit:
        extras = extras or {}
        amps = extras.get("sink_currents") or (rail.sink_currents if rail else None)
        weights = extras.get("sink_weights") or (rail.sink_weights if rail else None)
    targets = set(sinks)
    valid = targets | {f"{p.refdes}.{p.pin}" for p in pads if p.refdes in targets}
    for values in (amps, weights):
        if values is None:
            continue
        if not isinstance(values, Mapping) or set(values) - valid:
            raise ValueError("焦耳热分流表与本次负载不一致，请核对位号和引脚。")
        if any(
            isinstance(n, bool) or not isinstance(n, (int, float)) or not math.isfinite(n) or n < 0
            for n in values.values()
        ):
            raise ValueError("焦耳热分流值必须是非负有限数。")
    if inherit and amps:
        # Preserve ratios only for a complete distribution. A partial saved
        # distribution cannot be interpreted at a different total current.
        total = math.fsum(amps.values())
        if total <= 0 or {k.partition(".")[0] for k in amps} != targets:
            raise ValueError("保存的负载电流分配不完整，请明确指定本次分流或清空分流表。")
        amps = {k: current * (i / total) for k, i in amps.items()}
    dc = dict(
        net=net, source_refs=sources, sink_refs=sinks, v_source=voltage,
        total_current_a=current, sink_currents=amps or None, sink_weights=weights or None,
    )
    _, _, delivered = resolve_board_terminals(board, **dc)
    if not math.isclose(math.fsum(delivered.values()), current, rel_tol=1e-8, abs_tol=1e-12):
        raise ValueError("负载分流之和与实际工作电流不一致，请核对焦耳热输入。")
    if not isinstance(data.get("include_loop_gnd", False), bool):
        raise ValueError("include_loop_gnd 必须为布尔值")
    if data.get("include_loop_gnd"):
        ground = data.get("gnd_net") or getattr(rail, "return_gnd_net", None)
        if ground is not None and (not isinstance(ground, str) or not ground.strip()):
            raise ValueError("请指定有效的回流网络。")
        dc.update(include_loop_gnd=True, gnd_net=ground.strip() if ground else None)
    return dc


def joule_rails_inputs(
    board,
    rail_entries: list[tuple[Mapping[str, Any], tuple[str, list[str], list[str], float, float], Any, Any]],
) -> list[dict[str, Any]]:
    """Validate and resolve a non-empty list of distinct rails for multi-rail Joule heating."""
    if not rail_entries:
        raise ValueError("计入焦耳热需要至少指定一个供电网络。")
    seen: set[str] = set()
    resolved: list[dict[str, Any]] = []
    for data, terminals, rail, extras in rail_entries:
        dc = joule_inputs(board, data, terminals, rail, extras)
        net_name = str(dc["net"])
        if net_name in seen:
            raise ValueError(f"焦耳热网络重复: {net_name}")
        seen.add(net_name)
        resolved.append(dc)
    return resolved
