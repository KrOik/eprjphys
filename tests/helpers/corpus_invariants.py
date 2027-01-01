"""Shared invariant assertions executed by both public CI and private-corpus tests."""

from __future__ import annotations

import base64
import csv
import json
import re
from pathlib import Path
from typing import Any

import pytest

from eprjphys.adapters.jlc_schematic import extract_project_pinout
from eprjphys.adapters.pcb_documents import load_document, pcb_documents
from eprjphys.adapters.topology import load_project_topology, topology_sources
from eprjphys.cli.main import main as cli_main
from eprjphys.core.intent import PowerIntent, draft_power_intent_from_board
from eprjphys.core.power_draft import infer_power
from eprjphys.core.readiness import evaluate_board_readiness
from eprjphys.core.telemetry import get_telemetry_tracker, reset_default_tracker
from eprjphys.core.topology import extract_board_topology, query_topology_paths, topology_view
from eprjphys.core.topology_parts import fuse_parts
from eprjphys.core.watermark import extract_watermark, verify_structured_dict
from eprjphys.mcp.context import McpRuntimeContext
from eprjphys.pipeline import load_board_cached, scan_board_impedance
from eprjphys.report.board_view import build_pcb_scene
from eprjphys.server.thermal_study import thermal_catalog
from eprjphys.solvers.gnd_return import auto_identify_gnd_noise_setup

TOPOLOGY_TOOL = "eprjphys_board_topology"
TOPOLOGY_ROUTE = "/api/v1/topology/extract"

SLOW_NET_NAMES = {
    "3.3V_LED",
    "KEY_B",
    "LCD_BL",
    "I2C_SCL",
    "I2C_SDA",
    "I2C0_SDA",
    "I2C1_SCL",
    "LED_PWR",
    "LED_STATUS",
    "HDMI_CEC",
    "HDMI_HPDIN",
}


# ---------------------------------------------------------------------------
# Topology invariants
# ---------------------------------------------------------------------------


def assert_topology_graph_and_ports(t: Any) -> None:
    """Verify canonical topology schema, port integrity, and LED directionality."""
    assert t.schema_version == "eprjphys/topology/v1"
    refs = {n.refdes for n in t.nodes}
    stages = {s.rail_net: s for s in t.power_tree}
    for stage in stages.values():
        assert stage.depth == (
            stages[stage.parent_rail_net].depth + 1 if stage.parent_rail_net else 0
        )
    for e in t.edges:
        assert e.source_ref in refs and e.target_ref in refs and e.source_ref != e.target_ref
        if e.domain != "power":
            assert not any(t.net_directory[n]["net_class"] in {"ground", "power"} for n in e.nets)
        assert e.component_counts["total_passive"] == len(
            {x.refdes for x in e.series_components + e.shunt_components}
        )
    for p in t.data_paths:
        assert len(set(p.node_chain)) == len(p.node_chain) == len(p.hops) + 1
        assert len(set(p.all_refs)) == p.counts["total_components"]
        assert set(p.all_refs) == set(p.core_refs + p.series_refs + p.shunt_refs)
    assert not any(
        re.fullmatch(r"(?:[a-f0-9]{16}){1,2}", v, re.I)
        for n in t.nodes
        for v in (n.value, n.footprint, n.symbol)
    )
    nodes = {n.refdes: n for n in t.nodes}
    assert nodes and t.edges
    for e in t.edges:
        for ref, side in ((e.source_ref, "source"), (e.target_ref, "target")):
            n = nodes[ref]
            ports = n.input_ports + n.output_ports + n.bidir_ports + n.power_ports
            actual = {(p.pin_number, p.net) for p in ports}
            assert all((p[side + "_pin"], p[side + "_net"]) in actual for p in e.pin_pairs)
            if n.category_zh == "电源指示灯":
                assert e.domain == "power" and side == "target"
            if n.category_zh == "指示灯" and e.domain == "data":
                assert side == "target" and e.direction == "forward"


def assert_multi_revision_pinout_isolation(path: Path) -> None:
    """Verify multi-revision PCB selection never inherits another revision's schematic pin names."""
    linked, standalone = pcb_documents(path)
    assert linked.document_uuid and standalone.document_uuid
    pins, board = topology_sources(path, document_uuid=standalone.document_uuid)
    assert pins.source_kind == "pcb_pad_fallback"
    assert board is not None and board.name == standalone.title
    assert not any(p.pin_name for p in pins.iter_pins())
    with pytest.raises(ValueError, match="不匹配"):
        topology_sources(path, document_uuid="unknown")


def assert_mcu_tree_clocks_and_queries(path: Path) -> None:
    """Verify MCU power tree, clocks, multi-hop path queries, and net_filter."""
    t = load_project_topology(path)
    assert_topology_graph_and_ports(t)
    assert not {"3V3", "+5V"} & {n.refdes for n in t.nodes}
    nodes = {n.refdes: n for n in t.nodes}
    assert nodes["U1"].model == "GD32E230C8T6" and nodes["U1"].category_zh == "微控制器"
    assert nodes["U2"].category_zh == "USB 转串口"
    assert nodes["U2"].model == "CH340N" and nodes["U2"].supplier_part == "C2977777"
    assert t.power_tree[0].decoupling_cap_values["C1"][0] == "1uF"
    assert t.power_tree[1].decoupling_cap_values["C3"][0] == "100nF"
    usb = next(e for e in t.edges if "D+/D-" in e.signal_groups)
    assert set(usb.signal_groups) == {"USB", "D+/D-", "差分对"}
    assert all(not e.signal_groups for e in t.edges if e.domain != "data")
    root, rail = t.power_tree
    assert (root.rail_net, root.feeder_ref, root.decoupling_cap_refs) == (
        "+5V",
        "USB1",
        ("C1", "C2"),
    )
    assert "LDO1" in root.load_refs
    assert (rail.parent_rail_net, rail.feeder_ref, rail.rail_net, rail.nominal_voltage_v) == (
        "+5V",
        "LDO1",
        "3V3",
        3.3,
    )
    assert rail.load_refs == ("H2", "H3", "H4", "U1", "U2")
    assert rail.decoupling_cap_refs == ("C3", "C4", "C6", "C7", "C8", "C9", "C10", "C11", "C12")
    assert {c.source_ref: (c.source_value, c.load_cap_refs) for c in t.clock_tree} == {
        "X1": ("8MHz", ("C13", "C15")),
        "X2": ("32.768kHz", ("C14", "C16")),
    }
    assert all("U1" in c.primary_targets for c in t.clock_tree)
    for ref in ("H2", "H3", "H4"):
        assert ("USB1", "U2", "U1", ref) in [p.node_chain for p in t.data_paths]
    paths = query_topology_paths(t, "USB1", "H2")
    assert all(p.node_chain == ("USB1", "U2", "U1", "H2") for p in paths)
    assert paths[0].hops[0]["nets"] == ("USB_D+", "USB_D-")
    assert paths[0].hops[1]["nets"] == ("PA9/USART0_TX", "PA10/USART0_RX")
    assert {p.shunt_refs for p in paths} == {(), ("C5", "R4")}
    assert not query_topology_paths(t, "USB1", "H2", max_hops=2)
    assert query_topology_paths(t, "USB_D+", "H2", limit=1) == paths[:1]
    assert not query_topology_paths(t, "GND", "H2", include_power_in_query=True)
    assert not query_topology_paths(t, "3V3", "H2")
    nrst_path = next(p for p in paths if p.shunt_refs == ("C5", "R4"))
    assert topology_view(t, net_filter="NRST", from_ref="USB1", to_ref="H2").query_paths == (
        nrst_path,
    )


def assert_isolated_power_channels(path: Path) -> None:
    """Verify isolated power stages, optocoupler channels, pass_series=False, and split grounds."""
    t = load_project_topology(path)
    assert_topology_graph_and_ports(t)
    categories = {n.refdes: n.category_zh for n in t.nodes}
    assert categories["U3"] == "隔离电源" and categories["U4"] == "光耦"
    assert categories["U8"] == "理想二极管"
    assert [s.feeder_ref for s in t.power_tree] == ["USB1", "F1", "U8", "U3", "U9", "F2"]
    assert t.power_tree[3].parent_rail_net == "5V_UP" and t.power_tree[3].rail_net == "5V_DOWN"
    power = query_topology_paths(t, "USB1", "USB2", domain="power")[0]
    assert power.node_chain == ("USB1", "U8", "U3", "U9", "USB2")
    assert power.series_refs == ("F1", "F2")
    paths = query_topology_paths(t, "USB1", "USB2")
    assert [p.node_chain for p in paths] == [("USB1", "U1", u, "U2", "USB2") for u in ("U4", "U6")]
    assert {p.node_chain[2] for p in query_topology_paths(t, "USB2", "USB1")} == {"U5", "U7"}
    assert paths[0].series_refs == ("R3",) and paths[0].shunt_refs == ("C4", "R2")
    assert paths[0].counts["total_components"] == 8
    assert not query_topology_paths(t, "USB1", "USB2", pass_series=False)
    assert not query_topology_paths(t, "AGND", "U8", include_power_in_query=True)


def assert_fpga_bucks_clock_hdmi(path: Path) -> None:
    """Verify multi-buck FPGA power tree, clock domain query, and HDMI ESD shunt/series edges."""
    t = load_project_topology(path)
    assert_topology_graph_and_ports(t)
    stages = {s.rail_net: s for s in t.power_tree}
    assert stages["VTT_DRAM"].feeder_ref == "U23"
    nodes = {n.refdes: n for n in t.nodes}
    assert nodes["U7"].category_zh == "FPGA" and nodes["U1"].category_zh == "微控制器"
    assert nodes["U31"].category_zh == "降压转换器" and nodes["U31"].model == "SY8113BADC"
    for rail, ref, ind in [("+1.0V", "U32", "L18"), ("+1.5V", "U31", "L17"), ("+3.3V", "U2", "L2")]:
        s = stages[rail]
        assert s.parent_rail_net == "+5V_IN" and s.feeder_ref == ref
        assert s.inductor_or_bead_refs == (ind,) and s.feeder_kind == "buck_boost"
    kinds = {n.refdes: n.kind for n in t.nodes}
    assert kinds["U20"] == kinds["USB3"] == "connector"
    assert not set(kinds) & {f"U{i}" for i in range(12, 19)}
    clock = query_topology_paths(t, "X3", "U7", domain="clock")[0]
    assert clock.series_refs == ("R17",)
    hdmi = next(e for e in t.edges if e.label == "HDMI" and "USB3" in (e.source_ref, e.target_ref))
    assert {x.refdes for x in hdmi.shunt_components} == {"D9", "D10"}
    assert {"HDMI_DATA2_P", "HDMI_DATA2_N"} <= set(hdmi.nets)
    assert len(hdmi.series_components) == 6


def assert_bounded_soc_extraction(path: Path) -> None:
    """Verify bounded data_paths (<=128) and monotonic decap_proximity_mm growth on a large SoC."""
    pins, board = topology_sources(path)
    assert board is not None
    t = extract_board_topology(pins, board)
    assert len(t.power_tree) > 30 and len(t.nodes) > 100
    assert len(t.data_paths) <= 128
    assert {e.label for e in t.edges if "CAN" in e.signal_groups} == {"CAN0", "CAN1"}
    assert {e.label for e in t.edges if "UART" in e.signal_groups} == {"UART2"}
    dp = [e for e in t.edges if "D+/D-" in e.signal_groups]
    assert dp and all(not re.search("AUX|SSTX|SSRX|SBU", net) for e in dp for net in e.nets)
    assert_topology_graph_and_ports(t)
    placements = {part.refdes: part for part in board.components}
    soc = placements["U139"]
    local = []
    for radius in (0.5, 10, 100):
        graph = (
            t if radius == 10 else extract_board_topology(pins, board, decap_proximity_mm=radius)
        )
        refs = next(n.local_decoupling_refs for n in graph.nodes if n.refdes == "U139")
        for ref in refs:
            cap = placements[ref]
            assert (cap.x_mm - soc.x_mm) ** 2 + (cap.y_mm - soc.y_mm) ** 2 <= radius**2
        local.append(set(refs))
    assert local[0] < local[1] < local[2]


def assert_topology_cli_mcp_watermarks(
    board: Path,
    tmp_path: Path,
    capsys: Any,
    monkeypatch: pytest.MonkeyPatch,
    client_cls: type[Any],
    *,
    watermark_enabled: bool,
) -> None:
    """Shared CLI + MCP + watermark + telemetry privacy check."""
    opts = {"from_ref": "USB1", "to_ref": "H2", "net_filter": "USB_D+"}
    outputs = [tmp_path / f"topology.{ext}" for ext in ("md", "csv", "json")]
    args = ["board", "topology", str(board), "--pretty"]
    for k, v in opts.items():
        args.extend(["--" + k.replace("_", "-").replace("net-filter", "net"), v])
    for path in outputs:
        args.extend(["--out-" + path.suffix[1:], str(path)])
    assert cli_main(args) == 0
    result = json.loads(capsys.readouterr().out)
    sealed = json.loads(outputs[-1].read_text(encoding="utf-8"))
    if watermark_enabled:
        for path in outputs:
            wm = extract_watermark(path)
            assert wm is not None and wm.mac_valid is True
        assert verify_structured_dict(sealed)
    else:
        for path in outputs:
            assert extract_watermark(path) is None
        assert verify_structured_dict(sealed) is None
        assert "integrity_seal" not in sealed
    assert result["content_hash"] == sealed["content_hash"]
    with outputs[1].open(encoding="utf-8", newline="") as f:
        rows = list(csv.DictReader(f))
    assert rows and all(row["total_components"].isdigit() for row in rows)
    tracker = get_telemetry_tracker()
    client = client_cls(telemetry_tracker=tracker)
    compact = client.call_dict(TOPOLOGY_TOOL, {"board_path": str(board), **opts})
    assert compact["ok"] and re.fullmatch("c_[0-9a-f]{10}", compact["board_ref"])
    assert "nodes" not in compact and compact["summary"] == result["summary"]
    full = client.call_dict(
        TOPOLOGY_TOOL, {"board_ref": compact["board_ref"], "response_detail": "full", **opts}
    )
    assert full["nodes"] == result["nodes"] and full["board_ref"] == compact["board_ref"]
    small_client = client_cls(
        runtime=McpRuntimeContext(
            max_inline_chars=512,
            handles=client.runtime.handles,
            telemetry_tracker=tracker,
        )
    )
    small = small_client.call_dict(
        TOPOLOGY_TOOL,
        {"board_ref": compact["board_ref"], "response_detail": "full"},
        resolve_spill=False,
    )
    assert small["truncated"] is True and small["artifact_id"].startswith("a_")
    sanity = client.call_dict("eprjphys_board_validate", {"board_ref": compact["board_ref"]})
    assert sanity["ok"] and sanity["board_ref"] == compact["board_ref"]
    assert compact["device_index"]["U2"] == ["USB 转串口", "CH340N"]
    assert "CH340N" in outputs[0].read_text(encoding="utf-8")
    assert "CH340N" in rows[0]["devices"]
    assert compact["query_paths"][0]["node_chain"] == ["USB1", "U2", "U1", "H2"]
    spool = tracker.spool
    log = json.dumps(spool.read_recent_events())
    assert "cli.command" in log and TOPOLOGY_TOOL in log
    for text in (str(board), board.name, "USB1", "USB_D+", "H2", compact["board_ref"]):
        assert text not in log
    monkeypatch.setenv("DO_NOT_TRACK", "1")
    reset_default_tracker()
    dnt_client = client_cls(
        runtime=McpRuntimeContext(
            handles=client.runtime.handles,
            telemetry_tracker=get_telemetry_tracker(),
        )
    )
    assert dnt_client.call_dict(TOPOLOGY_TOOL, {"board_ref": compact["board_ref"]})["ok"]
    assert log == json.dumps(spool.read_recent_events())


def assert_topology_bridge_workflow(
    board: Path,
    tmp_path: Path,
    running_bridge_fn: Any,
    http_json_fn: Any,
    *,
    watermark_enabled: bool,
    check_live_netlist: bool = True,
) -> None:
    """Shared HTTP bridge inspect, query, cache, watermark, and privacy check."""
    raw = board.read_bytes()
    with running_bridge_fn(tmp_path) as base:
        status, inspect = http_json_fn(
            base + "/api/v1/inspect", method="POST", body=raw, headers={"X-Filename": board.name}
        )
        assert status == 200

        def post(**kwargs: Any) -> tuple[int, dict[str, Any]]:
            return http_json_fn(base + TOPOLOGY_ROUTE, method="POST", body=kwargs)

        token = inspect["board_token"]
        status, topo = post(board_token=token)
        assert status == 200 and not topo["cache_hit"]
        status, res = post(board_token=token, from_ref="USB1", to_ref="H2", query_only=True)
        assert status == 200 and res["cache_hit"] and "nodes" not in res
        if check_live_netlist:
            assert res["query_paths"][0]["node_chain"] == ["USB1", "U2", "U1", "H2"]
        for hops in (0, 9, False):
            assert post(board_token=token, max_hops=hops)[0] == 400
        assert post(board_token=token, domain="bad")[0] == 400
        assert post(board_token="unknown")[0] == 404
        status, offline = post(filename=board.name, content_base64=base64.b64encode(raw).decode())
        assert status == 200 and offline["summary"] == topo["summary"]
        export_report = post(board_token=token, export_format="json")[1]["report"]
        if watermark_enabled:
            assert export_report["integrity_seal"]
            assert verify_structured_dict(export_report)
        else:
            assert "integrity_seal" not in export_report
            assert verify_structured_dict(export_report) is None
        if check_live_netlist:
            pins = extract_project_pinout(board, include_pcb_parity=False)
            live = {"primitive_pins": [p.to_compact_dict() for p in pins.iter_pins()]}
            status, snapshot = post(board_token=token, eda_netlist=live)
            assert status == 200 and snapshot["source_kind"] == "jlc_eda_netlist"
            assert snapshot["cache_hit"] is False and snapshot["clock_tree"]
            u2 = next(n for n in snapshot["nodes"] if n["refdes"] == "U2")
            assert u2["model"] == "CH340N" and u2["category_zh"] == "USB 转串口"
    events = get_telemetry_tracker().spool.read_recent_events()
    calls = [e for e in events if TOPOLOGY_ROUTE in str(e)]
    assert calls and "nodes_bucket" in json.dumps(calls)
    assert all(v not in json.dumps(calls) for v in ("USB1", "H2", board.name, token, "USB_D+"))


# ---------------------------------------------------------------------------
# Autofill & thermal catalog invariants
# ---------------------------------------------------------------------------


def assert_gnd_thermal_autofill_board(board: Any, pinout: Any) -> tuple[bool, bool, bool]:
    """Verify GND return, thermal catalog, and readiness autofill invariants for one board."""
    ident = auto_identify_gnd_noise_setup(board, pinout=pinout)
    ident_dict = ident.to_dict()
    assert ident_dict["primary_gnd_net"]
    assert "aggressor_meta" in ident_dict and "victim_meta" in ident_dict
    assert "split_ground_domains" in ident_dict
    gnd_hit = any(
        m.get("waveform_source") in {"datasheet_catalog", "interface_profile", "power_tree_derived"}
        for m in ident_dict["aggressor_meta"].values()
    ) or any(
        m.get("victim_source") == "datasheet_catalog"
        for m in ident_dict["victim_meta"].values()
    )

    tcat = thermal_catalog(board, pinout=pinout)
    assert tcat["components"]
    thermal_watts = any((c.get("estimated_dissipation_w") or 0.0) > 0.0 for c in tcat["components"])
    assert any(c.get("part_family") for c in tcat["components"])
    for c in tcat["components"]:
        assert "role" in c and "role_label_zh" in c
        assert "thermal_source" in c and "thermal_basis" in c

    rep = evaluate_board_readiness(board, PowerIntent())
    assert "suggested_autofill" in rep
    readiness_hit = bool(rep["suggested_autofill"])
    return gnd_hit, thermal_watts, readiness_hit


def assert_thermal_catalog_lazy_epro2(epro2: Path, *, ordinal: int | None = None) -> None:
    """Verify ``thermal_catalog(raw_board, source_path=epro2)`` lazily extracts schematic MPNs."""
    docs = pcb_documents(epro2)
    if ordinal is not None:
        chosen = next((d for d in docs if getattr(d, "ordinal", None) == ordinal), docs[-1])
    else:
        chosen = docs[0]
    raw_board = load_document(epro2, chosen)
    tcat = thermal_catalog(raw_board, source_path=epro2)
    by_ref = {c["ref"]: c for c in tcat["components"]}
    assert by_ref["U1"]["part_family"] == "RTL8156BG"
    assert by_ref["U2"]["part_family"] == "AMS1117"
    assert by_ref["U2"]["role"] == "ldo"
    assert by_ref["U2"]["theta_ja"] == pytest.approx(110.0)
    assert by_ref["U2"]["thermal_source"] == "pad_flux"
    assert by_ref["U2"]["pad_heat_only"] is True
    assert by_ref["U2"]["status"]["thermal_model_status"] == "theta_ja_only_no_2r"
    assert any((c.get("estimated_dissipation_w") or 0.0) > 0.0 for c in tcat["components"])


def assert_power_autofill_board(board: Any, pinout: Any) -> tuple[int, int, int]:
    """Verify converter inference and thermal intent autofill invariants for one board."""
    fused = fuse_parts(pinout, board)
    draft = infer_power(board, fused)
    cov = (draft.analysis.get("inference") or {}).get("coverage") or {}
    regs = int(cov.get("converters_resolved", 0))
    switches = int(cov.get("power_switches", 0))
    intent = draft_power_intent_from_board(board, pinout=pinout)
    assert not any(d.confirmed for d in intent.devices)
    return regs, switches, len(intent.devices)


# ---------------------------------------------------------------------------
# Ratline invariants
# ---------------------------------------------------------------------------


def assert_routed_unrouted_ratline_pair(
    routed_path: Path,
    unrouted_path: Path | None,
    *,
    expected_pads: int | None = None,
    expected_ratlines: int | None = None,
) -> None:
    """Verify routed vs unrouted ``.epro2`` board pair pad and ratline counts."""
    routed_docs = pcb_documents(routed_path)
    routed_src = next((d for d in routed_docs if (d.components or 0) > 0), routed_docs[0])
    routed_board = load_document(routed_path, routed_src)
    rc = build_pcb_scene(routed_board)["counts"]
    assert rc["pads"] > 0
    assert rc["ratlines_total"] > 0
    assert rc["ratlines_unconnected"] == 0
    if expected_pads is not None:
        assert rc["pads"] == expected_pads
    if expected_ratlines is not None:
        assert rc["ratlines_total"] == expected_ratlines

    if unrouted_path is not None and unrouted_path.exists():
        unrouted_docs = pcb_documents(unrouted_path)
        unrouted_src = next((d for d in unrouted_docs if d.ordinal == 1), unrouted_docs[0])
        unrouted_board = load_document(unrouted_path, unrouted_src)
        uc = build_pcb_scene(unrouted_board)["counts"]
        assert uc["pads"] == rc["pads"]
        assert uc["ratlines_total"] == rc["ratlines_total"]
        assert uc["ratlines_unconnected"] == rc["ratlines_total"]


# ---------------------------------------------------------------------------
# Net classification & impedance scan manifest invariants
# ---------------------------------------------------------------------------


def assert_manifest_impedance_scan(
    manifest_path: Path,
    *,
    c03_note_substring: str | None = None,
) -> None:
    """Verify high-speed differential-pair classification and slow-net exclusion across a manifest."""
    tiers = json.loads(manifest_path.read_text(encoding="utf-8-sig"))["tiers"]
    files = {
        r["id"]: manifest_path.parent / r["file"]
        for rows in tiers.values()
        for r in rows
        if r.get("file")
    }
    for key in ("C03", "C04", "A01", "A02"):
        board = load_board_cached(files[key])
        report = scan_board_impedance(board, top_n=10000)
        assert set(report.scanned_nets).isdisjoint(SLOW_NET_NAMES)
        assert not any(
            re.search(r"LED|^P\d+_L_[GYRO]|(?:^|[_-])(?:SCL|SDA|CEC|HPDIN)(?:$|[_/-])", n)
            for n in report.scanned_nets
        )
        positives = {p.pos_net for p in report.diff_pair_checks}
        if key == "C04":
            assert "AP_0" in positives
        if key == "A02":
            assert {"HDMI_TX0P", "MIPI_DPHY_DSI_TX_CLKP"} <= positives
        if key == "C03":
            assert not report.scanned_nets
            if c03_note_substring:
                assert c03_note_substring in report.note
            else:
                assert report.note
        else:
            assert report.diff_pair_checks
        if key == "A01":
            hdmi = [p for p in report.diff_pair_checks if p.pos_net.startswith("HDMI")]
            assert any(p.pos_net == "HDMI0_TX0P_PORT" for p in hdmi)
            assert all(p.target_z_diff_ohm == 100 for p in hdmi)
