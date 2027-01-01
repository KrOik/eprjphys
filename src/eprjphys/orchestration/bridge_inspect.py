"""Board upload inspection, rail summary assembly, and rail input resolution."""

from __future__ import annotations

import contextlib
import hashlib
import json
import tarfile
import tempfile
import xml.etree.ElementTree as ET
import zipfile
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from eprjphys.adapters import load_board
from eprjphys.adapters.jlc_eprj3 import load_jlc_board
from eprjphys.adapters.jlc_schematic import extract_project_pinout
from eprjphys.adapters.topology import complete_rail_roles
from eprjphys.core.intent import (
    UNIT_CURRENT_A,
    PowerIntent,
    draft_power_intent_from_board,
    pick_default_rail,
)
from eprjphys.core.ir import BoardGeometry
from eprjphys.core.net_classification import is_unassigned_net_name
from eprjphys.core.net_layers import NetLayerProfile, compute_board_net_layer_profiles
from eprjphys.core.payload import PREC_A, PREC_V
from eprjphys.core.performance_mode import (
    PERFORMANCE_MODE_RATIO,
    assess_large_project,
    compute_performance_budget,
)
from eprjphys.core.vault_crypto import vault_key_fingerprint
from eprjphys.demo import DEMO_PCB_UUID, demo_intent_text
from eprjphys.pipeline import compute_geometry_hash
from eprjphys.report.summary import layer_display_name

from .bridge_cache import (
    BoardCache,
    CachedBoardEntry,
    _ImpedanceCache,
    _LayoutAuditCache,
    _ReturnPathCache,
)
from .bridge_common import (
    _BOARD_BOX,
    MAX_CURRENT_A,
    MAX_VOLTAGE_V,
    BridgeValidationError,
    _board_bbox_list,
    _parse_finite_float,
    _q0,
    _sanitize_upload_filename,
    extract_upload_suffix,
)
from .bridge_workspace import (
    _canonical_upload_digest,
    _fast_detect_git_revision,
    _load_intent_into_entry,
    _sync_managed_workspace,
    _workspace_seed,
)


def _unanalysable_reason(has_copper: bool, unique_ref_count: int) -> str | None:
    if not has_copper:
        return "该网络暂无有效走线或覆铜"
    if unique_ref_count < 2:
        return "元件不足，无法形成回路（至少需要 2 个不同器件焊盘）"
    return None


def _build_rails_payload(
    board: BoardGeometry,
    intent: PowerIntent,
    *,
    profiles: Mapping[str, NetLayerProfile] | None = None,
) -> tuple[list[dict[str, Any]], str | None]:
    """Build rail choices with `analyzable`, default flags, and best default rail net."""
    copper_nets = {p.net for p in board.polygons if p.net} | {t.net for t in board.traces if t.net}
    pads_by_net: dict[str, list[Any]] = {}
    for pad in board.pads:
        if pad.net:
            pads_by_net.setdefault(pad.net, []).append(pad)
    rails_out: list[dict[str, Any]] = []
    seen_nets: set[str] = set()
    inference = (
        intent.analysis.get("inference", {})
        if isinstance(getattr(intent, "analysis", None), Mapping)
        and isinstance(intent.analysis.get("inference"), Mapping)
        else {}
    )
    inf_v_prov = (
        inference.get("voltage_provenance")
        if isinstance(inference.get("voltage_provenance"), Mapping)
        else {}
    )
    inf_c_prov = (
        inference.get("current_provenance")
        if isinstance(inference.get("current_provenance"), Mapping)
        else {}
    )
    inf_role_defaults = (
        inference.get("role_defaults")
        if isinstance(inference.get("role_defaults"), Mapping)
        else {}
    )
    declared_amps: dict[str, float] = {}
    incomplete: set[str] = set()
    for load in intent.loads:
        if intent.is_operating_load(load):
            declared_amps[load.net] = declared_amps.get(load.net, 0.0) + load.current_a
        else:
            incomplete.add(load.net)
    # A local sum does not account for downstream conversion or series flow.
    incomplete.update(r.input_net for r in intent.regulators if r.input_net)
    incomplete.update(link.input_net for link in intent.series_links)

    for rail in sorted(intent.rails, key=lambda item: item.net):
        seen_nets.add(rail.net)
        net_pads = pads_by_net.get(rail.net, ())
        pad_refs = sorted(dict.fromkeys(p.refdes for p in net_pads if p.refdes))
        has_copper = rail.net in copper_nets
        analyzable = has_copper and (len(pad_refs) >= 2)
        src_refs = [r for r in rail.source_refs if r in pad_refs] or (
            pad_refs[:1] if pad_refs else []
        )
        load_refs = [r for r in rail.load_refs if r in pad_refs and r not in src_refs]
        if not load_refs:
            load_refs = [r for r in pad_refs if r not in src_refs]
        if not load_refs and len(src_refs) >= 2:
            load_refs = src_refs[1:]
            src_refs = src_refs[:1]
        v_is_default = rail.nominal_voltage_v is None
        i_is_default = rail.max_current_a is None
        sugg_i = getattr(rail, "suggested_current_a", None)
        raw_fp = getattr(rail, "field_provenance", None)
        rail_fp = dict(raw_fp) if isinstance(raw_fp, Mapping) else {}
        voltage_prov = rail_fp.get("nominal_voltage_v") or inf_v_prov.get(rail.net)
        current_prov = (
            rail_fp.get("suggested_current_a")
            or rail_fp.get("supply_limit_a")
            or inf_c_prov.get(rail.net)
        )
        rail_entry: dict[str, Any] = {
            "net": rail.net,
            "source_refs": sorted(dict.fromkeys(src_refs)),
            "load_refs": sorted(dict.fromkeys(load_refs)),
            "nominal_voltage_v": (
                _q0(rail.nominal_voltage_v, PREC_V) if not v_is_default else 3.3
            ),
            "max_current_a": (_q0(rail.max_current_a, PREC_A) if not i_is_default else None),
            "stress_current_a": rail.stress_current_a,
            "operating_current_a": (
                declared_amps.get(rail.net) if rail.net not in incomplete else None
            ),
            "suggested_current_a": (_q0(sugg_i, PREC_A) if sugg_i is not None else None),
            "current_state": "unknown"
            if i_is_default
            else ("confirmed" if rail.confirmed else "trial"),
            "role_source": rail.role_source,
            "supply_limit_a": rail.supply_limit_a,
            "load_limits_a": rail.load_limits_a,
            "decoupling_cap_refs": list(rail.decoupling_cap_refs),
            "optional_load_refs": list(rail.optional_load_refs),
            "voltage_inferred": rail.voltage_inferred,
            "confirmed": rail.confirmed,
            "voltage_is_default": v_is_default,
            "current_is_default": i_is_default,
            "field_provenance": rail_fp,
            "pad_count": len(net_pads),
            "analyzable": analyzable,
            "unanalysable_reason": _unanalysable_reason(has_copper, len(pad_refs)),
        }
        if voltage_prov is not None:
            rail_entry["voltage_provenance"] = voltage_prov
        if current_prov is not None:
            rail_entry["current_provenance"] = current_prov
        if rail.net in inf_role_defaults:
            rail_entry["role_defaults"] = inf_role_defaults[rail.net]
        rails_out.append(rail_entry)

    # Ensure analyzable copper nets are still selectable even if not named like power rails.
    if not any(item["analyzable"] for item in rails_out):
        for net_name in sorted(copper_nets):
            if net_name in seen_nets:
                continue
            net_pads = pads_by_net.get(net_name, ())
            pad_refs = sorted(dict.fromkeys(p.refdes for p in net_pads if p.refdes))
            if len(pad_refs) >= 2:
                rails_out.append(
                    {
                        "net": net_name,
                        "source_refs": [pad_refs[0]],
                        "load_refs": pad_refs[1:],
                        "nominal_voltage_v": 3.3,
                        "max_current_a": None,
                        "current_state": "unknown",
                        "role_source": "heuristic",
                        "confirmed": False,
                        "voltage_is_default": True,
                        "current_is_default": True,
                        "pad_count": len(net_pads),
                        "analyzable": True,
                        "unanalysable_reason": None,
                    }
                )

    if profiles is None:
        profiles = compute_board_net_layer_profiles(board)
    for item in rails_out:
        profile = profiles.get(item["net"], NetLayerProfile())
        primary = profile.primary_layer
        item["primary_layer"] = primary
        item["primary_layer_display"] = layer_display_name(primary) if primary else None
        item["layer_count"] = profile.layer_count
        item["layer_stats"] = [
            {
                "layer": row.layer,
                "layer_display": layer_display_name(row.layer),
                "pour_area_mm2": _q0(row.pour_area_mm2, 6),
                "trace_count": row.trace_count,
                "trace_length_mm": _q0(row.trace_length_mm, 6),
                "trace_area_mm2": _q0(row.trace_area_mm2, 6),
                "pad_count": row.pad_count,
                "pad_area_mm2": _q0(row.pad_area_mm2, 6),
            }
            for row in profile.layer_stats
        ]

    default_rail: str | None = None
    try:
        picked_net, *_ = pick_default_rail(board, intent)
        default_rail = picked_net
    except ValueError:
        first_ok = next((r["net"] for r in rails_out if r["analyzable"]), None)
        default_rail = first_ok or (rails_out[0]["net"] if rails_out else None)

    return rails_out, default_rail


def _inspect_board_bytes(
    cache: BoardCache,
    raw_bytes: bytes,
    raw_filename: Any,
    *,
    force_refresh: bool = False,
    return_path_cache: _ReturnPathCache | None = None,
    impedance_cache: _ImpedanceCache | None = None,
    layout_audit_cache: _LayoutAuditCache | None = None,
    project_uuid: str | None = None,
    document_uuid: str | None = None,
    project_name: str | None = None,
    intent_text: str | None = None,
    defer_baseline: bool = True,
    verify_document: bool = False,
    restore_transaction_id: str | None = None,
    accepted_copper: str | None = None,
    editor_text: str | None = None,
) -> dict[str, Any]:
    if not raw_bytes:
        raise BridgeValidationError("Uploaded board payload is empty.", error_code="INVALID_FILE")
    safe_name = _sanitize_upload_filename(raw_filename)
    _, safe_suffix = extract_upload_suffix(safe_name)
    if document_uuid == DEMO_PCB_UUID:
        intent_text = demo_intent_text()
    seed = _workspace_seed(safe_name, project_uuid, document_uuid, project_name)
    token_hash = hashlib.sha256(seed.encode("utf-8") + b"\0")
    token_hash.update(vault_key_fingerprint().encode())
    if safe_suffix in {".epro2", ".eprj3"}:
        # The seed includes the selected document. Retire tokens for archives
        # whose previous draft could have been built from all board variants.
        token_hash.update(b"selected-pcb-pinout-v1\0")
    token_hash.update(_canonical_upload_digest(raw_bytes))
    board_token = token_hash.hexdigest()

    # Check the LRU after acquiring the per-token lock. Only the builder may
    # extract the selected PCB pinout. Every upload still verifies its document
    # and updates authenticated workspace bytes, including repacked archives.
    with cache.inspect_lock(board_token):
        if verify_document:
            from eprjphys.adapters.pcb_documents import pcb_documents

            with tempfile.TemporaryDirectory(prefix="eprjphys_verify_") as folder:
                source = Path(folder) / safe_name
                source.write_bytes(raw_bytes)
                docs = pcb_documents(source)
            if len(docs) != 1 or not document_uuid or docs[0].document_uuid != document_uuid:
                raise BridgeValidationError("Expected a single PCB matching document_uuid.",
                                            error_code="TARGET_DOCUMENT_MISMATCH")

        entry = None if force_refresh else cache.get(board_token)
        cache_hit = entry is not None
        if entry is None:
            with tempfile.TemporaryDirectory(prefix="eprjphys_bridge_") as tmpdir:
                tmp_path = Path(tmpdir) / safe_name
                tmp_path.write_bytes(raw_bytes)
                is_kicad = safe_suffix == ".kicad_pcb"
                is_ipc2581 = safe_suffix in {".xml", ".cvg"}
                is_odbpp = safe_suffix in {".tgz", ".tar.gz"}
                is_neutral_or_kicad = is_kicad or is_ipc2581 or is_odbpp or safe_suffix == ".zip"
                try:
                    if (
                        document_uuid
                        and not verify_document
                        and safe_suffix in {".epro2", ".eprj3"}
                    ):
                        from eprjphys.adapters.pcb_documents import load_document, pcb_documents

                        docs = pcb_documents(tmp_path)
                        matches = [d for d in docs if d.document_uuid == document_uuid]
                        if len(docs) > 1 and len(matches) != 1:
                            raise BridgeValidationError(
                                "Unable to select a unique PCB matching document_uuid.",
                                error_code="TARGET_DOCUMENT_MISMATCH",
                            )
                        board = (
                            load_document(tmp_path, matches[0])
                            if len(docs) > 1
                            else load_jlc_board(tmp_path)
                        )
                    else:
                        board = load_board(tmp_path)
                except (
                    zipfile.BadZipFile,
                    tarfile.TarError,
                    ET.ParseError,
                    KeyError,
                    UnicodeDecodeError,
                    json.JSONDecodeError,
                    FileNotFoundError,
                ) as exc:
                    if is_kicad:
                        eda_label = "KiCad"
                    elif is_ipc2581:
                        eda_label = "IPC-2581"
                    elif is_odbpp:
                        eda_label = "ODB++"
                    else:
                        eda_label = "board"
                    raise BridgeValidationError(
                        f"Failed to parse uploaded {eda_label} file '{safe_name}': {exc}",
                        error_code="INVALID_FILE",
                    ) from exc
                except ValueError as exc:
                    if is_neutral_or_kicad:
                        if is_kicad:
                            eda_label = "KiCad"
                        elif is_ipc2581:
                            eda_label = "IPC-2581"
                        elif is_odbpp:
                            eda_label = "ODB++"
                        else:
                            eda_label = "board"
                        raise BridgeValidationError(
                            f"Failed to parse uploaded {eda_label} file '{safe_name}': {exc}",
                            error_code="INVALID_FILE",
                        ) from exc
                    raise

                # Only the loaded PCB knows the selected META.board. Parsing its
                # sheets here avoids the shared layout worker queue, cold imports
                # and an extra archive transfer on every large upload.
                pins = None
                if safe_suffix in {".epro2", ".eprj3"}:
                    with contextlib.suppress(ValueError, KeyError, OSError, zipfile.BadZipFile):
                        pins = extract_project_pinout(
                            tmp_path,
                            board=board,
                            project_name=project_name,
                            include_pcb_parity=False,
                            enrich_board=True,
                        )
                intent = draft_power_intent_from_board(board, pinout=pins)
                geometry_hash = compute_geometry_hash(board)
                sealed_raw = _BOARD_BOX.seal(raw_bytes, aad=board_token.encode())

            carried = cache.get_saved_intent(seed)
            if carried is not None:
                saved_intent, saved_extra, saved_path = carried
                effective_intent = complete_rail_roles(saved_intent, intent)
            else:
                effective_intent = intent
                saved_extra = {}
                saved_path = None
            entry = CachedBoardEntry(
                board_token=board_token,
                filename=safe_name,
                board=board,
                intent=effective_intent,
                draft_intent=intent,
                geometry_hash=geometry_hash,
                _sealed_raw=sealed_raw,
                _pins=pins,
                source_sha256=hashlib.sha256(raw_bytes).hexdigest(),
                project_uuid=project_uuid,
                document_uuid=document_uuid,
                project_name=project_name,
                workspace_seed=seed,
                extra_rail_fields=saved_extra,
                intent_path=saved_path,
                intent_source=(
                    "intent_file" if saved_path else "manual" if carried else "auto_draft"
                ),
            )
            cache.put(entry)
            if force_refresh:
                if return_path_cache is not None:
                    return_path_cache.clear(geometry_hash)
                if impedance_cache is not None:
                    impedance_cache.clear(geometry_hash)
                if layout_audit_cache is not None:
                    layout_audit_cache.clear(geometry_hash)
        else:
            carried = cache.get_saved_intent(seed)
            if not entry.geometry_hash:
                entry.geometry_hash = compute_geometry_hash(entry.board)
            # A cache hit can have different ZIP bytes. Keep the exact latest export for VCS.
            source_sha = hashlib.sha256(raw_bytes).hexdigest()
            if entry._sealed_raw is None or entry.source_sha256 != source_sha:
                entry._sealed_raw = _BOARD_BOX.seal(raw_bytes, aad=board_token.encode())
                entry.source_sha256 = source_sha
            entry.filename = safe_name
            if project_uuid:
                entry.project_uuid = project_uuid
            if project_name:
                entry.project_name = project_name
            if not entry.workspace_seed:
                entry.workspace_seed = seed

        board = entry.board
        bbox_list = _board_bbox_list(board)
        large_assessment = assess_large_project(board, bbox_mm=bbox_list, dx_mm=0.5)
        workspace_info = _sync_managed_workspace(
            raw_bytes,
            safe_name,
            parsed_board=board,
            project_uuid=project_uuid or entry.project_uuid,
            document_uuid=document_uuid,
            project_name=project_name or entry.project_name,
            intent_text=intent_text,
            defer_baseline_commit=defer_baseline or bool(large_assessment.is_large),
            restore_transaction_id=restore_transaction_id,
            accepted_copper=accepted_copper,
            editor_text=editor_text,
        )
        entry.pending_board_path = workspace_info.get("pending_workspace", {}).get("board_path")
        entry.managed_source_sha256 = workspace_info.get("source_sha256")
        entry.workspace_error = workspace_info.get("workspace_error")
        entry.workspace_error_detail = workspace_info.get("workspace_error_detail")
        if entry.workspace_error:
            entry.managed_workspace_root = None
            entry.managed_board_path = None
        else:
            entry.managed_workspace_root = workspace_info["repo_root"]
            entry.managed_board_path = workspace_info["board_path"]
            if carried is None and entry.intent_path is None and workspace_info.get("intent_path"):
                entry.intent_path = workspace_info["intent_path"]
                _load_intent_into_entry(entry, Path(entry.intent_path))
        if carried is None and intent_text is not None and entry.intent_path is None:
            # Workspace unavailable (read-only home, …): still apply the shipped intent in memory.
            with tempfile.TemporaryDirectory(prefix="eprjphys_intent_") as tmpdir:
                tmp_intent = Path(tmpdir) / "power-intent.yaml"
                tmp_intent.write_text(intent_text, encoding="utf-8")
                _load_intent_into_entry(entry, tmp_intent)
            entry.intent_path = None

    rails_payload, default_rail = _build_rails_payload(
        board, entry.intent, profiles=entry.net_layer_profiles
    )
    layers = [layer.name for layer in board.copper_layers()]
    large_project = large_assessment.to_dict()
    host_budget = compute_performance_budget(PERFORMANCE_MODE_RATIO, enabled=True)
    host_perf_profile = host_budget.to_public_dict()
    payload: dict[str, Any] = {
        "ok": True,
        "board_token": entry.board_token,
        "geometry_hash": entry.geometry_hash,
        "cache_hit": cache_hit,
        "filename": entry.filename,
        "parse_warnings": list(board.parse_warnings),
        "board_summary": {
            "board_name": board.name,
            "net_names": sorted(key for key in board.nets if key),
            "component_refs": sorted({c.refdes for c in board.components if c.refdes}),
            "layers": layers,
            "layer_displays": [layer_display_name(name) for name in layers],
            "bbox_mm": bbox_list,
            "counts": {
                "copper_layers": len(layers),
                "nets": len(board.nets),
                "traces": len(board.traces),
                "vias": len(board.vias),
                "polygons": len(board.polygons),
                "pads": len(board.pads),
                "keepouts": len(board.keepouts),
            },
            "large_project": large_project,
            "host_perf_profile": host_perf_profile,
        },
        "rails": rails_payload,
        "default_rail": default_rail,
    }
    unassigned_by_net: dict[str, bool] = {}
    unassigned_traces = 0
    for tr in board.traces:
        flag = unassigned_by_net.get(tr.net)
        if flag is None:
            flag = is_unassigned_net_name(tr.net)
            unassigned_by_net[tr.net] = flag
        if flag:
            unassigned_traces += 1
    if unassigned_traces:
        payload["board_summary"]["counts"]["unassigned_traces"] = unassigned_traces
    if entry.workspace_error:
        payload["workspace_error"] = entry.workspace_error
        payload["workspace_error_detail"] = entry.workspace_error_detail
        if workspace_info.get("history_workspace"):
            payload["history_workspace"] = workspace_info["history_workspace"]
        if entry.pending_board_path:
            payload["pending_workspace"] = workspace_info["pending_workspace"]
    else:
        payload["workspace"] = workspace_info
        if workspace_info.get("editor_source_saved"):
            payload["editor_source_saved"] = True
    if large_assessment.is_large and not cache_hit:
        with contextlib.suppress(Exception):
            entry.get_discretization(
                0.5,
                max(500_000, host_budget.max_grid_cells),
                preset=entry.intent.stackup_preset,
            )
    git_rev = (
        _fast_detect_git_revision(entry.managed_board_path) if entry.managed_board_path else None
    )
    if git_rev is None and entry.managed_workspace_root:
        git_rev = _fast_detect_git_revision(entry.managed_workspace_root)
    if git_rev is not None:
        payload["git_revision"] = git_rev
    entry.last_inspect_payload = dict(payload)
    return payload


def _resolve_cached_rail_inputs(
    entry: CachedBoardEntry,
    req: dict[str, Any],
) -> tuple[str, list[str], list[str], float, float]:
    board = entry.board
    intent = entry.intent
    net_raw = req.get("net")
    if net_raw is not None and not isinstance(net_raw, str):
        raise BridgeValidationError("Parameter 'net' must be a string.")
    if net_raw is not None and is_unassigned_net_name(net_raw):
        raise BridgeValidationError("Parameter 'net' must be an assigned PCB net name.")
    net_str = net_raw.strip() if net_raw is not None else None

    if net_str is None:
        target_net, auto_src, auto_snk, auto_v, auto_i = pick_default_rail(
            board, intent if intent.rails else entry.draft_intent
        )
    else:
        target_net = net_str
        matching = intent.get_rail(net_str)
        if matching is None and entry.draft_intent:
            matching = entry.draft_intent.get_rail(net_str)
        pad_refs = sorted(dict.fromkeys(p.refdes for p in board.pads_on_net(net_str) if p.refdes))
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

    valid_net_refs = sorted(
        dict.fromkeys(p.refdes for p in board.pads_on_net(target_net) if p.refdes)
    )
    valid_ref_set = set(valid_net_refs)

    req_src = req.get("source_refs")
    req_snk = req.get("sink_refs")
    if req_src is not None and not isinstance(req_src, list):
        raise BridgeValidationError("Parameter 'source_refs' must be a list of designators.")
    if req_snk is not None and not isinstance(req_snk, list):
        raise BridgeValidationError("Parameter 'sink_refs' must be a list of designators.")

    srcs = [str(s).strip() for s in req_src if str(s).strip()] if isinstance(req_src, list) else []
    snks = [str(s).strip() for s in req_snk if str(s).strip()] if isinstance(req_snk, list) else []

    if srcs:
        missing_src = [r for r in srcs if r not in valid_ref_set]
        if missing_src:
            cand_preview = ", ".join(valid_net_refs[:10]) or "无可用器件焊盘"
            raise BridgeValidationError(
                f"source_refs {missing_src} not found on net '{target_net}'. "
                f"Available refs: {valid_net_refs[:10]}",
                error_code="INVALID_PARAM",
                user_title="指定的供电端器件不在该网络上",
                user_message=(
                    f"器件 {', '.join(missing_src)} 在网络 {target_net} 上没有焊盘。"
                    f"该网络上的可用器件包括：{cand_preview}。"
                ),
                hints=[f"请从网络 {target_net} 的实际器件中选择供电端，或留空交由系统自动识别"],
            )
    if snks:
        missing_snk = [r for r in snks if r not in valid_ref_set]
        if missing_snk:
            cand_preview = ", ".join(valid_net_refs[:10]) or "无可用器件焊盘"
            raise BridgeValidationError(
                f"sink_refs {missing_snk} not found on net '{target_net}'. "
                f"Available refs: {valid_net_refs[:10]}",
                error_code="INVALID_PARAM",
                user_title="指定的负载端器件不在该网络上",
                user_message=(
                    f"器件 {', '.join(missing_snk)} 在网络 {target_net} 上没有焊盘。"
                    f"该网络上的可用器件包括：{cand_preview}。"
                ),
                hints=[f"请从网络 {target_net} 的实际器件中选择负载端，或留空交由系统自动识别"],
            )

    final_src = sorted(dict.fromkeys(srcs or auto_src))
    final_snk = sorted(dict.fromkeys(snks or auto_snk))
    overlap_refs = sorted(set(final_src) & set(final_snk))
    if overlap_refs:
        raise BridgeValidationError(
            f"source_refs and sink_refs overlap on net '{target_net}': {overlap_refs}",
            error_code="INVALID_PARAM",
            user_title="供电端与负载端器件重复",
            user_message=f"器件 {', '.join(overlap_refs)} 不能同时作为供电端和负载端。",
            hints=["请将供电端和负载端分别指定为不同的器件编号"],
        )

    if not final_src or not final_snk:
        raise BridgeValidationError(
            f"Net '{target_net}' requires non-empty source_refs and sink_refs "
            f"(resolved sources={final_src}, sinks={final_snk}).",
            error_code="NO_ANALYZABLE_RAIL",
        )

    v_raw = req.get("voltage_v")
    i_raw = req.get("current_a")
    voltage_v = (
        _parse_finite_float(
            v_raw, "voltage_v", min_val=0.0, max_val=MAX_VOLTAGE_V, exclusive_min=True
        )
        if v_raw is not None
        else float(auto_v)
    )
    current_a = (
        _parse_finite_float(
            i_raw, "current_a", min_val=0.0, max_val=MAX_CURRENT_A, exclusive_min=True
        )
        if i_raw is not None
        else float(auto_i)
    )
    return target_net, final_src, final_snk, voltage_v, current_a


inspect_board_bytes = _inspect_board_bytes
