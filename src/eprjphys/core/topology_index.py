"""Bounded topology projections for CLI and MCP. The canonical graph stays available for export."""

from __future__ import annotations

import json

from .query_index import compact_titles, finish_page, table_page
from .topology import DEFAULT_DECAP_PROXIMITY_MM, BoardTopology, topology_view

TOPOLOGY_VIEWS = ("devices", "rails", "clocks", "edges", "paths")
_PATH_LIMIT = 200


def select_topology(graph: BoardTopology, *, view=None, limit=20, **filters):
    if view is not None and view not in TOPOLOGY_VIEWS:
        raise ValueError(f"Unknown topology view. Choose one of {TOPOLOGY_VIEWS}.")
    # A path directory pages the same walk, independent of the page length.
    return topology_view(graph, limit=_PATH_LIMIT if view == "paths" else limit, **filters)


def _rows(graph, view, queried, **paging):
    if view == "devices":
        items = graph.nodes
        columns = "refdes category model layer x_mm y_mm"
        # Preserve the six default positional columns used by existing consumers.
        include_local = graph.decap_proximity_mm != DEFAULT_DECAP_PROXIMITY_MM or (
            "local_decouplers" in (paging.get("projection") or ())
        )
        if include_local:
            columns += " local_decouplers"

        def row(n):
            cells = [n.refdes, n.category_zh, n.model or n.value, n.layer, n.x_mm, n.y_mm]
            if include_local:
                cells.append(len(n.local_decoupling_refs) if n.x_mm is not None else None)
            return cells
    elif view == "rails":
        items = graph.power_tree
        columns = "rail_net nominal_voltage_v parent_rail_net feeder_ref loads decouplers"

        def row(s):
            return [
                s.rail_net,
                s.nominal_voltage_v,
                s.parent_rail_net,
                s.feeder_ref,
                len(s.load_refs),
                len(s.decoupling_cap_refs),
            ]
    elif view == "clocks":
        items = graph.clock_tree
        columns = "source_ref source_value nets primary_targets downstream_branches"

        def row(c):
            return [
                c.source_ref,
                c.source_value,
                len(c.nets),
                len(c.primary_targets),
                len(c.downstream_fanout),
            ]
    elif view == "edges":
        items = graph.edges
        columns = "source_ref target_ref domain direction label nets pin_pairs"

        def row(e):
            return [
                e.source_ref,
                e.target_ref,
                e.domain,
                e.direction,
                e.label,
                len(e.nets),
                len(e.pin_pairs),
            ]
    else:
        items = graph.query_paths if queried else graph.data_paths
        columns = "domain chain hops series shunt"

        def row(p):
            return [
                p.domain,
                " → ".join(p.node_chain),
                len(p.edge_ids),
                len(p.series_refs),
                len(p.shunt_refs),
            ]

    result = table_page(view, columns, len(items), lambda i: row(items[i]), **paging)
    if view == "paths" and queried and len(items) == _PATH_LIMIT:
        result["page"]["path_cap_reached"] = True
    return result


def _overview(graph: BoardTopology, queried: bool, n: int):
    # Keep requested paths and their devices ahead of incidental power or clock trees.
    paths = graph.query_paths if queried else graph.data_paths
    nodes = {node.refdes: node for node in graph.nodes}
    refs = list(dict.fromkeys(r for p in paths[:n] for r in p.node_chain if r in nodes))
    if not queried:
        refs.extend(r for r in nodes if r not in refs)
    result = dict(
        device_index={
            r: [nodes[r].category_zh, nodes[r].model or nodes[r].value] for r in refs[: n * 4]
        }
    )
    result["query_paths" if queried else "data_paths"] = [
        dict(domain=p.domain, node_chain=list(p.node_chain), counts=dict(p.counts))
        for p in paths[:n]
    ]
    if queried:
        result["query_path_count"] = len(paths)
        return result
    result["power_tree"] = [
        dict(
            rail_net=s.rail_net,
            feeder_ref=s.feeder_ref,
            nominal_voltage_v=s.nominal_voltage_v,
            load_count=len(s.load_refs),
            decoupling_count=len(s.decoupling_cap_refs),
        )
        for s in graph.power_tree[:n]
    ]
    result["clock_tree"] = [
        dict(
            source_ref=c.source_ref,
            source_value=c.source_value,
            target_count=len(c.primary_targets),
            fanout_count=len(c.downstream_fanout),
        )
        for c in graph.clock_tree[:n]
    ]
    return result


def topology_response(
    graph: BoardTopology, *, queried=False, view=None, offset=0, limit=20, full=False, columns=None
):
    if columns is not None and not view:
        raise ValueError("Choose a topology view when selecting columns.")
    if offset and not view:
        raise ValueError("Choose a topology view when passing offset.")
    if full and not view:
        return graph.to_canonical_dict()
    header = dict(
        project_name=graph.project_name,
        source_kind=graph.source_kind,
        decap_proximity_mm=graph.decap_proximity_mm,
        summary=graph.summary.copy(),
        warning_count=len(graph.parse_warnings),
    )
    if view:
        rows = _rows(
            graph, view, queried, offset=offset, limit=limit, full=full, projection=columns
        )
        return finish_page({**header, **rows}, full=full)
    compact_titles(header)
    for n in (3, 2, 1):
        result = {
            **header,
            **_overview(graph, queried, min(n, limit)),
            "views": list(TOPOLOGY_VIEWS),
        }
        if (
            len(json.dumps(result, ensure_ascii=False, separators=(",", ":")).encode())
            <= 4096 - 128
        ):
            return result
    return {**header, "views": list(TOPOLOGY_VIEWS), "details_omitted": True}
