"""Read-only 20-board offline parser coverage audit script.

Evaluates deterministic offline parsing coverage across the 20 graded boards
in ``.local/private_boards/public_eval/`` (S01-S05, B01-B05, C01-C05, A01-A05)
across 5 dimensions:
  1. MLCC capacitor parsing (capacitance, rated voltage, dielectric, package)
  2. Non-passive component role & function classification + passive/mechanical
     misclassification into ``transceiver_ic``
  3. High-speed net interface profile match rate + analog mic / crystal false positives
  4. Power converter type recognition (non-unknown) + power rail voltage inference
  5. Pure IC 2R thermal package template hit rate

Exits cleanly with exit code 0 and a helpful message if the local private
corpus directory does not exist (safe for CI environments).
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_ROOT = REPO_ROOT / "src"
if str(SRC_ROOT) not in sys.path:
    sys.path.insert(0, str(SRC_ROOT))

DEFAULT_CORPUS_DIR = REPO_ROOT / ".local" / "private_boards" / "public_eval"
TIER_DIRS = ("01_simple", "02_basic", "03_complex", "04_advanced")

_CAP_REF_RE = re.compile(r"^C(?:X)?(?:\d+|\?)", re.I)
_PASSIVE_OR_MECH_REF_RE = re.compile(
    r"^(?:R|RN|RA|RP|C|CX|L|FB|BL|NTC|RT|F|FU|FH|PTC|D|TVS|ESD|ZD|CM|CMC|TP|H|M|FID|PAD)(?:\d+|\?|$)",
    re.I,
)
_PASSIVE_OR_MECH_DESC_RE = re.compile(
    r"铜柱|STANDOFF|MOUNT|FIDUCIAL|IND-SMD|L0603|L0402|BLM18|CAP-TH|LED-SMD|"
    r"R0402|R0603|C0402|C0603|SW-SMD|KEY-SMD|MIC-SMD|TF-SMD|安装孔|螺柱",
    re.I,
)
_ANALOG_MIC_CRYSTAL_FP_RE = re.compile(
    r"(?:^|[_/.-])(?:MIC\d*[PN+-]?|SPK\d*[PN+-]?|LINEIN|HP_[LR]|"
    r"XTAL(?:_?[PNIO\d]*)?|OSC_?(?:IN|OUT))(?:$|[_/.-])",
    re.I,
)
_IC_NODE_KINDS = frozenset({"mcu_soc", "transceiver_ic", "power_converter", "power_switch"})


def _pct(num: int, den: int) -> float:
    return round((100.0 * num / den), 2) if den > 0 else 0.0


def _discover_boards(corpus_dir: Path, selected_ids: set[str] | None) -> list[tuple[str, Path]]:
    """Discover the 20 graded .epro2 boards from manifest.json or tier directories."""
    manifest_path = corpus_dir / "manifest.json"
    boards: list[tuple[str, Path]] = []

    if manifest_path.is_file():
        data = json.loads(manifest_path.read_text(encoding="utf-8"))
        tiers = data.get("tiers", {})
        for tier in TIER_DIRS:
            for entry in tiers.get(tier, []):
                board_id = str(entry.get("id", "")).strip()
                rel_file = str(entry.get("file", "")).strip()
                if not board_id or not rel_file:
                    continue
                if selected_ids and board_id.upper() not in selected_ids:
                    continue
                path = corpus_dir / rel_file
                if path.is_file():
                    boards.append((board_id, path))
    else:
        for tier in TIER_DIRS:
            tier_path = corpus_dir / tier
            if not tier_path.is_dir():
                continue
            for path in sorted(tier_path.glob("*.epro2")):
                board_id = path.stem
                if selected_ids and board_id.upper() not in selected_ids:
                    continue
                boards.append((board_id, path))

    return boards


def _is_likely_passive_or_mech_node(node: Any) -> bool:
    """Heuristic check for passives/mechanicals misclassified as transceiver_ic."""
    ref = str(getattr(node, "refdes", "")).strip()
    desc = " ".join(
        str(getattr(node, attr, "") or "")
        for attr in ("description", "footprint", "package", "value", "part_name", "symbol")
    )
    return bool(_PASSIVE_OR_MECH_DESC_RE.search(desc) or _PASSIVE_OR_MECH_REF_RE.match(ref))


def _audit_single_board(
    board_id: str,
    board_path: Path,
    *,
    include_draft_intent: bool = False,
) -> dict[str, Any]:
    from eprjphys.adapters.topology import topology_sources
    from eprjphys.core.intent import draft_power_intent_from_board
    from eprjphys.core.interface_profiles import match_interface_profile
    from eprjphys.core.net_classification import (
        classify_high_speed_net_name,
        guess_voltage_from_net_name,
        is_ground_like_net,
        is_power_or_supply_net,
    )
    from eprjphys.core.passive_fields import capacitor_fields
    from eprjphys.core.power_components import identify_converter, nets, physical_parts
    from eprjphys.core.thermal_packages import match_package_template
    from eprjphys.core.topology import extract_board_topology
    from eprjphys.core.topology_parts import fuse_parts

    pinout, board = topology_sources(board_path)
    if board is None:
        raise RuntimeError(f"Board geometry could not be loaded for {board_id}: {board_path}")

    topology = extract_board_topology(pinout, board)
    intent = (
        draft_power_intent_from_board(board, pinout=pinout) if include_draft_intent else None
    )

    # Precompute pad counts & center-pad hints per component from board geometry
    pads_by_ref: dict[str, list[Any]] = {}
    for pad in board.pads:
        if pad.refdes:
            pads_by_ref.setdefault(pad.refdes, []).append(pad)

    comp_by_ref = {c.refdes: c for c in board.components}

    # --- Dimension 1: MLCC capacitor parsing ---
    cap_total = 0
    cap_nominal = 0
    cap_voltage = 0
    cap_dielectric = 0
    cap_package = 0
    cap_misses: list[dict[str, str]] = []

    for comp in board.components:
        if not _CAP_REF_RE.match(comp.refdes.strip()):
            continue
        cap_total += 1
        cf = capacitor_fields(comp)
        if cf.nominal is not None:
            cap_nominal += 1
        else:
            cap_misses.append(
                {
                    "board": board_id,
                    "refdes": comp.refdes,
                    "value": comp.value,
                    "footprint": comp.footprint or comp.footprint_name,
                }
            )
        if cf.rated is not None:
            cap_voltage += 1
        if cf.dielectric and cf.dielectric != "unknown":
            cap_dielectric += 1
        if cf.package and cf.package != "unknown":
            cap_package += 1

    # --- Dimension 2: Non-passive component role & function classification ---
    node_total = len(topology.nodes)
    node_effective = 0
    node_role_fallback = 0
    misclassified_transceiver: list[dict[str, str]] = []
    role_fallback_samples: list[dict[str, str]] = []

    for node in topology.nodes:
        if node.category_source != "role":
            node_effective += 1
        else:
            node_role_fallback += 1
            role_fallback_samples.append(
                {
                    "board": board_id,
                    "refdes": node.refdes,
                    "kind": node.kind,
                    "value": node.value,
                    "model": node.model,
                    "footprint": node.footprint,
                }
            )
        if node.kind == "transceiver_ic" and _is_likely_passive_or_mech_node(node):
            misclassified_transceiver.append(
                {
                    "board": board_id,
                    "refdes": node.refdes,
                    "value": node.value,
                    "footprint": node.footprint,
                    "description": node.description[:60],
                }
            )

    # --- Dimension 3: High-speed net interface profile match + false positives ---
    all_nets = set(board.nets.keys())
    hs_total = 0
    hs_matched = 0
    hs_unmatched: list[dict[str, str]] = []
    hs_false_positives: list[dict[str, str]] = []

    for net in sorted(all_nets):
        if not classify_high_speed_net_name(net, board_net_names=all_nets):
            continue
        hs_total += 1
        if _ANALOG_MIC_CRYSTAL_FP_RE.search(net):
            hs_false_positives.append({"board": board_id, "net": net})
        if match_interface_profile(net=net) is not None:
            hs_matched += 1
        else:
            hs_unmatched.append({"board": board_id, "net": net})

    # --- Dimension 4: Power converter type recognition + power rail voltage inference ---
    fused = fuse_parts(pinout, board)
    parts = physical_parts(board, fused)
    attached: dict[str, list[Any]] = {}
    for part in parts.values():
        for n in nets(part):
            attached.setdefault(n, []).append(part)
    grounds = {n for n in all_nets if is_ground_like_net(n)}

    conv_total = 0
    conv_recognized = 0
    conv_unknown_list: list[dict[str, str]] = []

    for part in parts.values():
        if part.kind not in {"power_converter", "power_switch"}:
            continue
        conv_total += 1
        stage = identify_converter(part, attached, grounds)
        if stage is not None and getattr(stage, "kind", "unknown") != "unknown":
            conv_recognized += 1
        else:
            conv_unknown_list.append(
                {
                    "board": board_id,
                    "refdes": part.ref,
                    "kind": part.kind,
                    "value": part.value,
                    "model": part.model,
                    "footprint": part.footprint,
                }
            )

    power_nets = [
        n for n in sorted(all_nets) if is_power_or_supply_net(n) and not is_ground_like_net(n)
    ]
    power_net_total = len(power_nets)
    power_net_inferred = sum(1 for n in power_nets if guess_voltage_from_net_name(n) is not None)
    power_net_misses = [
        {"board": board_id, "net": n}
        for n in power_nets
        if guess_voltage_from_net_name(n) is None
    ]

    reg_total = len(intent.regulators) if intent is not None else 0
    reg_non_unknown = (
        sum(1 for r in intent.regulators if getattr(r, "kind", "unknown") != "unknown")
        if intent is not None
        else 0
    )

    # --- Dimension 5: Pure IC 2R thermal package template hit rate ---
    ic_total = 0
    ic_matched = 0
    ic_misses: list[dict[str, str]] = []

    for node in topology.nodes:
        if node.kind not in _IC_NODE_KINDS:
            continue
        comp = comp_by_ref.get(node.refdes)
        footprint = (
            node.footprint
            or node.package
            or (comp.footprint if comp else "")
            or (comp.footprint_name if comp else "")
        )
        pads = pads_by_ref.get(node.refdes, [])
        pad_count = len(pads) if pads else None
        # Detect large center thermal pad heuristic if pad areas exist
        has_large_center_pad = False
        if len(pads) >= 5:
            areas = [
                (getattr(p, "width_mm", 0.0) or 0.0) * (getattr(p, "height_mm", 0.0) or 0.0)
                for p in pads
            ]
            max_area = max(areas, default=0.0)
            median_area = sorted(areas)[len(areas) // 2] if areas else 0.0
            if max_area > 0.0 and median_area > 0.0 and max_area >= 3.0 * median_area:
                has_large_center_pad = True

        ic_total += 1
        tpl = match_package_template(
            footprint,
            pad_count=pad_count,
            has_large_center_pad=has_large_center_pad,
        )
        if tpl is not None:
            ic_matched += 1
        else:
            ic_misses.append(
                {
                    "board": board_id,
                    "refdes": node.refdes,
                    "kind": node.kind,
                    "value": node.value,
                    "model": node.model,
                    "footprint": footprint,
                    "pad_count": str(pad_count or 0),
                }
            )

    return {
        "board_id": board_id,
        "components_total": len(board.components),
        "mlcc": {
            "total": cap_total,
            "capacitance": cap_nominal,
            "voltage": cap_voltage,
            "dielectric": cap_dielectric,
            "package": cap_package,
            "misses": cap_misses,
        },
        "classification": {
            "total": node_total,
            "effective": node_effective,
            "role_fallback": node_role_fallback,
            "misclassified_transceiver_ic": len(misclassified_transceiver),
            "misclassified_samples": misclassified_transceiver,
            "role_fallback_samples": role_fallback_samples,
        },
        "high_speed": {
            "total": hs_total,
            "matched": hs_matched,
            "false_positives": len(hs_false_positives),
            "false_positive_samples": hs_false_positives,
            "unmatched_samples": hs_unmatched,
        },
        "power": {
            "converters_total": conv_total,
            "converters_recognized": conv_recognized,
            "converter_unknown_samples": conv_unknown_list,
            "draft_regulators_total": reg_total,
            "draft_regulators_non_unknown": reg_non_unknown,
            "power_nets_total": power_net_total,
            "power_nets_voltage_inferred": power_net_inferred,
            "power_net_misses": power_net_misses,
        },
        "thermal_ic": {
            "total": ic_total,
            "matched": ic_matched,
            "misses": ic_misses,
        },
    }


def _aggregate_reports(per_board: list[dict[str, Any]], top_n: int) -> dict[str, Any]:
    total_components = sum(b["components_total"] for b in per_board)

    # 1. MLCC
    cap_total = sum(b["mlcc"]["total"] for b in per_board)
    cap_nom = sum(b["mlcc"]["capacitance"] for b in per_board)
    cap_volt = sum(b["mlcc"]["voltage"] for b in per_board)
    cap_diel = sum(b["mlcc"]["dielectric"] for b in per_board)
    cap_pkg = sum(b["mlcc"]["package"] for b in per_board)
    cap_misses = [m for b in per_board for m in b["mlcc"]["misses"]]

    # 2. Classification
    cls_total = sum(b["classification"]["total"] for b in per_board)
    cls_eff = sum(b["classification"]["effective"] for b in per_board)
    cls_fb = sum(b["classification"]["role_fallback"] for b in per_board)
    cls_mis = sum(b["classification"]["misclassified_transceiver_ic"] for b in per_board)
    cls_mis_samples = [m for b in per_board for m in b["classification"]["misclassified_samples"]]
    cls_fb_samples = [m for b in per_board for m in b["classification"]["role_fallback_samples"]]

    # 3. High-speed
    hs_total = sum(b["high_speed"]["total"] for b in per_board)
    hs_matched = sum(b["high_speed"]["matched"] for b in per_board)
    hs_fp = sum(b["high_speed"]["false_positives"] for b in per_board)
    hs_fp_samples = [m for b in per_board for m in b["high_speed"]["false_positive_samples"]]
    hs_unmatched = [m for b in per_board for m in b["high_speed"]["unmatched_samples"]]

    # 4. Power
    conv_total = sum(b["power"]["converters_total"] for b in per_board)
    conv_rec = sum(b["power"]["converters_recognized"] for b in per_board)
    conv_unknown = [m for b in per_board for m in b["power"]["converter_unknown_samples"]]
    reg_total = sum(b["power"]["draft_regulators_total"] for b in per_board)
    reg_non_unk = sum(b["power"]["draft_regulators_non_unknown"] for b in per_board)
    pnet_total = sum(b["power"]["power_nets_total"] for b in per_board)
    pnet_inf = sum(b["power"]["power_nets_voltage_inferred"] for b in per_board)
    pnet_misses = [m for b in per_board for m in b["power"]["power_net_misses"]]

    # 5. Thermal IC
    ic_total = sum(b["thermal_ic"]["total"] for b in per_board)
    ic_matched = sum(b["thermal_ic"]["matched"] for b in per_board)
    ic_misses = [m for b in per_board for m in b["thermal_ic"]["misses"]]

    # Top-miss frequency summaries
    ic_fp_counter = Counter(m["footprint"] or "<empty>" for m in ic_misses)
    hs_net_counter = Counter(m["net"] for m in hs_unmatched)
    cls_fb_counter = Counter(
        f"{m['kind']}:{m['model'] or m['value'] or m['footprint'] or m['refdes']}"
        for m in cls_fb_samples
    )
    conv_unk_counter = Counter(
        f"{m['model'] or m['value'] or m['refdes']} ({m['footprint']})" for m in conv_unknown
    )

    return {
        "boards_evaluated": len(per_board),
        "components_total": total_components,
        "summary": {
            "mlcc": {
                "total": cap_total,
                "capacitance_pct": _pct(cap_nom, cap_total),
                "voltage_pct": _pct(cap_volt, cap_total),
                "dielectric_pct": _pct(cap_diel, cap_total),
                "package_pct": _pct(cap_pkg, cap_total),
                "capacitance_hits": cap_nom,
                "voltage_hits": cap_volt,
                "dielectric_hits": cap_diel,
                "package_hits": cap_pkg,
            },
            "classification": {
                "total": cls_total,
                "effective_hits": cls_eff,
                "effective_pct": _pct(cls_eff, cls_total),
                "role_fallback": cls_fb,
                "misclassified_transceiver_ic": cls_mis,
            },
            "high_speed": {
                "total": hs_total,
                "matched": hs_matched,
                "match_pct": _pct(hs_matched, hs_total),
                "analog_mic_crystal_fp": hs_fp,
            },
            "power": {
                "converters_total": conv_total,
                "converters_recognized": conv_rec,
                "converter_recognition_pct": _pct(conv_rec, conv_total),
                "draft_regulators_total": reg_total,
                "draft_regulators_non_unknown": reg_non_unk,
                "power_nets_total": pnet_total,
                "power_nets_voltage_inferred": pnet_inf,
                "power_net_voltage_pct": _pct(pnet_inf, pnet_total),
            },
            "thermal_ic": {
                "total": ic_total,
                "matched": ic_matched,
                "hit_pct": _pct(ic_matched, ic_total),
            },
        },
        "top_misses": {
            "thermal_ic_footprints": [
                {"footprint": fp, "count": cnt} for fp, cnt in ic_fp_counter.most_common(top_n)
            ],
            "thermal_ic_samples": ic_misses[:top_n],
            "high_speed_unmatched": [
                {"net": net, "count": cnt} for net, cnt in hs_net_counter.most_common(top_n)
            ],
            "high_speed_false_positives": hs_fp_samples[:top_n],
            "classification_misclassified_transceiver_ic": cls_mis_samples[:top_n],
            "classification_role_fallback": [
                {"item": item, "count": cnt} for item, cnt in cls_fb_counter.most_common(top_n)
            ],
            "power_unknown_converters": [
                {"converter": item, "count": cnt}
                for item, cnt in conv_unk_counter.most_common(top_n)
            ],
            "power_net_voltage_misses": pnet_misses[:top_n],
            "mlcc_capacitance_misses": cap_misses[:top_n],
        },
        "per_board": [
            {
                "board_id": b["board_id"],
                "components": b["components_total"],
                "mlcc_cap_pct": _pct(b["mlcc"]["capacitance"], b["mlcc"]["total"]),
                "cls_eff_pct": _pct(b["classification"]["effective"], b["classification"]["total"]),
                "cls_mis_ic": b["classification"]["misclassified_transceiver_ic"],
                "hs_match_pct": _pct(b["high_speed"]["matched"], b["high_speed"]["total"]),
                "hs_fp": b["high_speed"]["false_positives"],
                "pwr_conv_pct": _pct(
                    b["power"]["converters_recognized"], b["power"]["converters_total"]
                ),
                "pwr_net_pct": _pct(
                    b["power"]["power_nets_voltage_inferred"], b["power"]["power_nets_total"]
                ),
                "thermal_ic_pct": _pct(b["thermal_ic"]["matched"], b["thermal_ic"]["total"]),
                "thermal_ic_hits": f"{b['thermal_ic']['matched']}/{b['thermal_ic']['total']}",
            }
            for b in per_board
        ],
    }


def _fmt_delta(curr: float, base: float | None, *, invert: bool = False) -> str:
    if base is None:
        return ""
    diff = curr - base
    sign = "+" if diff >= 0 else ""
    unit = "" if invert else " pp"
    return f" ({sign}{diff:.2f}{unit})"


def _print_text_report(
    report: dict[str, Any],
    baseline: dict[str, Any] | None,
    *,
    show_per_board: bool,
    show_top_misses: bool,
) -> None:
    s = report["summary"]
    b = baseline["summary"] if baseline and "summary" in baseline else {}

    print(
        f"=== Offline Corpus Coverage Report "
        f"({report['boards_evaluated']} boards, {report['components_total']} components) ==="
    )
    print()

    # 1. MLCC
    m = s["mlcc"]
    bm = b.get("mlcc", {})
    print(f"[1] MLCC Capacitors (n={m['total']}):")
    print(
        f"    Capacitance : {m['capacitance_pct']:6.2f}% ({m['capacitance_hits']}/{m['total']})"
        f"{_fmt_delta(m['capacitance_pct'], bm.get('capacitance_pct'))}"
    )
    print(
        f"    Voltage     : {m['voltage_pct']:6.2f}% ({m['voltage_hits']}/{m['total']})"
        f"{_fmt_delta(m['voltage_pct'], bm.get('voltage_pct'))}"
    )
    print(
        f"    Dielectric  : {m['dielectric_pct']:6.2f}% ({m['dielectric_hits']}/{m['total']})"
        f"{_fmt_delta(m['dielectric_pct'], bm.get('dielectric_pct'))}"
    )
    print(
        f"    Package     : {m['package_pct']:6.2f}% ({m['package_hits']}/{m['total']})"
        f"{_fmt_delta(m['package_pct'], bm.get('package_pct'))}"
    )

    # 2. Classification
    c = s["classification"]
    bc = b.get("classification", {})
    print(f"[2] Non-Passive Component Classification (n={c['total']}):")
    print(
        f"    Effective   : {c['effective_pct']:6.2f}% ({c['effective_hits']}/{c['total']})"
        f"{_fmt_delta(c['effective_pct'], bc.get('effective_pct'))}  [target >= 85%]"
    )
    mis_delta = _fmt_delta(
        c["misclassified_transceiver_ic"],
        bc.get("misclassified_transceiver_ic"),
        invert=True,
    )
    print(f"    Mis-IC count: {c['misclassified_transceiver_ic']}{mis_delta}  [target == 0]")

    # 3. High-speed
    h = s["high_speed"]
    bh = b.get("high_speed", {})
    print(f"[3] High-Speed Net Interface Profile (n={h['total']}):")
    print(
        f"    Profile hit : {h['match_pct']:6.2f}% ({h['matched']}/{h['total']})"
        f"{_fmt_delta(h['match_pct'], bh.get('match_pct'))}  [target >= 85%]"
    )
    print(
        f"    Mic/Xtal FP : {h['analog_mic_crystal_fp']}"
        f"{_fmt_delta(h['analog_mic_crystal_fp'], bh.get('analog_mic_crystal_fp'), invert=True)}"
        "  [target == 0]"
    )

    # 4. Power
    p = s["power"]
    bp = b.get("power", {})
    print(f"[4] Power Converters & Rail Voltage (converters={p['converters_total']}):")
    print(
        f"    Conv recog  : {p['converter_recognition_pct']:6.2f}% "
        f"({p['converters_recognized']}/{p['converters_total']})"
        f"{_fmt_delta(p['converter_recognition_pct'], bp.get('converter_recognition_pct'))}"
        "  [target >= 85%]"
    )
    print(
        f"    Rail voltage: {p['power_net_voltage_pct']:6.2f}% "
        f"({p['power_nets_voltage_inferred']}/{p['power_nets_total']})"
        f"{_fmt_delta(p['power_net_voltage_pct'], bp.get('power_net_voltage_pct'))}"
    )

    # 5. Thermal IC
    t = s["thermal_ic"]
    bt = b.get("thermal_ic", {})
    print(f"[5] Pure IC 2R Thermal Package Template (n={t['total']}):")
    print(
        f"    Template hit: {t['hit_pct']:6.2f}% ({t['matched']}/{t['total']})"
        f"{_fmt_delta(t['hit_pct'], bt.get('hit_pct'))}  [target >= 90%]"
    )

    if show_per_board:
        print()
        print("--- Per-Board Breakdown ---")
        header = (
            f"{'Board':<6} {'Comps':>5} {'MLCC%':>6} {'Cls%':>6} {'MisIC':>5} "
            f"{'HS%':>6} {'HS_FP':>5} {'Conv%':>6} {'PNet%':>6} {'ThIC%':>6} {'ThIC':>7}"
        )
        print(header)
        print("-" * len(header))
        for row in report["per_board"]:
            print(
                f"{row['board_id']:<6} {row['components']:>5} "
                f"{row['mlcc_cap_pct']:>6.1f} {row['cls_eff_pct']:>6.1f} {row['cls_mis_ic']:>5} "
                f"{row['hs_match_pct']:>6.1f} {row['hs_fp']:>5} "
                f"{row['pwr_conv_pct']:>6.1f} {row['pwr_net_pct']:>6.1f} "
                f"{row['thermal_ic_pct']:>6.1f} {row['thermal_ic_hits']:>7}"
            )

    if show_top_misses:
        tm = report["top_misses"]
        print()
        print("--- Top Misses: Pure IC 2R Thermal Package Footprints ---")
        if not tm["thermal_ic_footprints"]:
            print("    (none)")
        for item in tm["thermal_ic_footprints"]:
            print(f"    {item['count']:>3}x  {item['footprint']}")

        print()
        print("--- Top Misses: Unknown Power Converters ---")
        if not tm["power_unknown_converters"]:
            print("    (none)")
        for item in tm["power_unknown_converters"]:
            print(f"    {item['count']:>3}x  {item['converter']}")

        print()
        print("--- Top Misses: Unmatched High-Speed Nets ---")
        if not tm["high_speed_unmatched"]:
            print("    (none)")
        for item in tm["high_speed_unmatched"]:
            print(f"    {item['count']:>3}x  {item['net']}")


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Read-only 20-board offline parser coverage audit."
    )
    parser.add_argument(
        "--corpus-dir",
        type=Path,
        default=DEFAULT_CORPUS_DIR,
        help="Path to public_eval directory (default: .local/private_boards/public_eval).",
    )
    parser.add_argument(
        "--boards",
        type=str,
        default="",
        help="Optional comma-separated board IDs to evaluate (e.g. S01,B02,A01).",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        dest="as_json",
        help="Output machine-readable JSON report to stdout.",
    )
    parser.add_argument(
        "--save-json",
        type=Path,
        default=None,
        help="Optional path to save the JSON report for later --baseline comparison.",
    )
    parser.add_argument(
        "--baseline",
        type=Path,
        default=None,
        help="Optional path to a previous JSON report for delta comparison.",
    )
    parser.add_argument(
        "--per-board",
        action="store_true",
        help="Include per-board breakdown table in text output.",
    )
    parser.add_argument(
        "--top-misses",
        type=int,
        default=15,
        help="Number of top misses to show per dimension (default: 15).",
    )
    parser.add_argument(
        "--include-draft-intent",
        action="store_true",
        help="Also run full draft_power_intent_from_board (slower on large 10+ layer boards).",
    )
    args = parser.parse_args(argv)

    corpus_dir: Path = args.corpus_dir
    if not corpus_dir.is_dir():
        msg = (
            f"[audit_corpus_coverage] Corpus directory not found: {corpus_dir}\n"
            "This read-only audit requires local private evaluation boards in "
            ".local/private_boards/public_eval/ and is skipped cleanly when absent."
        )
        if args.as_json:
            print(json.dumps({"skipped": True, "reason": msg}, indent=2))
        else:
            print(msg)
        return 0

    selected_ids = (
        {s.strip().upper() for s in args.boards.split(",") if s.strip()} if args.boards else None
    )
    boards = _discover_boards(corpus_dir, selected_ids)
    if not boards:
        msg = f"[audit_corpus_coverage] No .epro2 boards found under {corpus_dir}."
        if args.as_json:
            print(json.dumps({"skipped": True, "reason": msg}, indent=2))
        else:
            print(msg)
        return 0

    per_board_results: list[dict[str, Any]] = []
    for board_id, board_path in boards:
        per_board_results.append(
            _audit_single_board(
                board_id,
                board_path,
                include_draft_intent=args.include_draft_intent,
            )
        )

    report = _aggregate_reports(per_board_results, top_n=max(1, args.top_misses))

    if args.save_json:
        args.save_json.parent.mkdir(parents=True, exist_ok=True)
        args.save_json.write_text(
            json.dumps(report, indent=2, ensure_ascii=False),
            encoding="utf-8",
        )

    baseline = None
    if args.baseline and args.baseline.is_file():
        baseline = json.loads(args.baseline.read_text(encoding="utf-8"))

    if args.as_json:
        print(json.dumps(report, indent=2, ensure_ascii=False))
    else:
        _print_text_report(
            report,
            baseline,
            show_per_board=args.per_board,
            show_top_misses=args.top_misses > 0,
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
