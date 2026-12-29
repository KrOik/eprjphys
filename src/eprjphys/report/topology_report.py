"""Readable board topology reports with the shared EPWM v1 carriers."""

from __future__ import annotations

import csv
import io
from typing import Any

from eprjphys.core.telemetry import get_install_fingerprint
from eprjphys.core.topology import BoardTopology
from eprjphys.core.topology_parts import ordered
from eprjphys.core.watermark import build_payload, seal_structured_dict, weave_text_watermark
from eprjphys.report.provenance_copy import NON_CERTIFICATION_DISCLAIMER_ZH


def _payload(surface):
    return build_payload(
        surface=surface, carrier="unicode_zw", install_fp=get_install_fingerprint()
    )


def _md(value):
    return str(value).replace("|", r"\|").replace("\n", " ").replace("\r", " ")


def _refs(refs):
    return ", ".join(refs) or "—"


def render_topology_markdown(
    topo: BoardTopology, *, watermark: bool = True, surface: str = "cli"
) -> str:
    title = "# 板级拓扑 · " + _md(topo.project_name)
    if watermark:
        title = weave_text_watermark(title, _payload(surface))
    lines = [
        title,
        "",
        "| 核心器件 | 连接 | 电源轨 | 时钟源 | 数据通路 |",
        "|---:|---:|---:|---:|---:|",
        f"| {len(topo.nodes)} | {len(topo.edges)} | {len(topo.power_tree)} | "
        f"{len(topo.clock_tree)} | {len(topo.data_paths)} |",
        "",
        "## 电源树",
        "",
        "| 层级 | 上游 | 供电 | 电源轨 | 电压 (V) | 电感 / 磁珠 | 保护 | 去耦 | 负载 |",
        "|---:|---|---|---|---:|---|---|---|---|",
    ]
    for s in topo.power_tree:
        cells = [
            s.depth,
            s.parent_rail_net or "—",
            s.feeder_ref or "—",
            s.rail_net,
            s.nominal_voltage_v if s.nominal_voltage_v is not None else "—",
            _refs(s.inductor_or_bead_refs),
            _refs(s.protection_refs),
            _refs(s.decoupling_cap_refs),
            _refs(s.load_refs),
        ]
        lines.append("| " + " | ".join(map(_md, cells)) + " |")
    lines.extend(
        [
            "",
            "## 器件分类",
            "",
            f"附近去耦按器件中心间距 ≤ {topo.decap_proximity_mm:g} mm 筛选。"
            "电源树列出整条电源轨的去耦。",
            "",
            "| 类目 | 位号 | 型号 | 厂商 | 立创编号 | 封装 | 附近去耦 | 同页候选（缺坐标） |",
            "|---|---|---|---|---|---|---|---|",
        ]
    )
    for node in sorted(topo.nodes, key=lambda n: n.category_zh):
        cells = [
            node.category_zh,
            node.refdes,
            node.model or node.value,
            node.manufacturer,
            node.supplier_part,
            node.package or node.footprint,
            _refs(node.local_decoupling_refs),
            _refs(node.same_page_decoupling_refs),
        ]
        lines.append("| " + " | ".join(_md(cell or "—") for cell in cells) + " |")
    lines.extend(["", "## 时钟与晶振", ""])
    for c in topo.clock_tree:
        lines.append(
            _md(
                f"- {c.source_ref} {c.source_value} → {_refs(c.primary_targets)}"
                f" · 负载电容 {_refs(c.load_cap_refs)} · 阻尼 {_refs(c.damping_resistor_refs)}"
                f" · 网络 {_refs(c.nets)}"
            )
        )
        for hop in c.downstream_fanout:
            lines.append(
                _md(f"  - {hop['source_ref']} → {hop['target_ref']} · {_refs(hop['nets'])}")
            )
    for caption, paths in [("寻路结果", topo.query_paths), ("数据通路", topo.data_paths)]:
        if not paths:
            continue
        lines.extend(["", "## " + caption, ""])
        for p in paths:
            lines.extend(
                [
                    _md("### " + " → ".join(p.node_chain) + f" · 共 {len(p.all_refs)} 颗"),
                    "",
                    _md(
                        f"核心 {len(p.core_refs)} · 串联 {len(p.series_refs)}"
                        f" · 并联 {len(p.shunt_refs)}"
                    ),
                    "",
                ]
            )
            for h in p.hops:
                lines.append(
                    _md(
                        f"- {h['source_ref']} → {h['target_ref']} · {h['label']} · "
                        f"{_refs(h['nets'])} · 串联 {_refs(h['series_refs'])}"
                        f" · 并联 {_refs(h['shunt_refs'])}"
                    )
                )
            lines.append("")
    if topo.parse_warnings:
        lines.extend(["", "## 解析提示", "", *("- " + _md(w) for w in topo.parse_warnings)])
    lines.extend(["", f"> {NON_CERTIFICATION_DISCLAIMER_ZH}"])
    return "\n".join(lines) + "\n"


def render_topology_csv(
    topo: BoardTopology, *, watermark: bool = True, surface: str = "cli"
) -> str:
    output = io.StringIO(newline="")
    writer = csv.writer(output, lineterminator="\n")
    note = weave_text_watermark("说明", _payload(surface)) if watermark else "说明"
    writer.writerow(
        [
            "path_id",
            "domain",
            "chain",
            "core_count",
            "series_count",
            "shunt_count",
            "total_components",
            "nets",
            "series_refs",
            "shunt_refs",
            "devices",
            note,
        ]
    )
    names = {n.refdes: " ".join((n.refdes, n.category_zh, n.model)).strip() for n in topo.nodes}
    seen = set()
    for p in (*topo.query_paths, *topo.data_paths):
        if p.path_id in seen:
            continue
        seen.add(p.path_id)
        nets = ordered(n for h in p.hops for n in h["nets"])
        writer.writerow(
            [
                p.path_id,
                p.domain,
                " → ".join(p.node_chain),
                len(p.core_refs),
                len(p.series_refs),
                len(p.shunt_refs),
                len(p.all_refs),
                " ".join(nets),
                " ".join(p.series_refs),
                " ".join(p.shunt_refs),
                " → ".join(names[ref] for ref in p.node_chain),
                "通路",
            ]
        )
    for e in topo.edges:
        writer.writerow(
            [
                e.edge_id,
                e.domain,
                e.source_ref + " → " + e.target_ref,
                2,
                len(e.series_components),
                len(e.shunt_components),
                2 + e.component_counts["total_passive"],
                " ".join(e.nets),
                " ".join(x.refdes for x in e.series_components),
                " ".join(x.refdes for x in e.shunt_components),
                names[e.source_ref] + " → " + names[e.target_ref],
                e.label,
            ]
        )
    return output.getvalue()


def render_topology_sealed_json(
    topo: BoardTopology, *, watermark: bool = True, surface: str = "cli"
) -> dict[str, Any]:
    value = topo.to_canonical_dict()
    return seal_structured_dict(value, _payload(surface)) if watermark else value
