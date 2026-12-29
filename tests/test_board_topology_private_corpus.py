"""Optional private-corpus topology verification on local JLC V3 exports."""

from __future__ import annotations

import base64
import csv
import json
import os
import re
import shutil
import subprocess
import time
from pathlib import Path

import pytest

from conftest import McpSyncTestClient
from eprjphys.adapters.jlc_schematic import extract_project_pinout
from eprjphys.adapters.pcb_documents import pcb_documents
from eprjphys.adapters.topology import load_project_topology, topology_sources
from eprjphys.cli.main import main
from eprjphys.core.telemetry import get_telemetry_tracker, reset_default_tracker
from eprjphys.core.topology import extract_board_topology, query_topology_paths, topology_view
from eprjphys.core.watermark import extract_watermark, verify_structured_dict
from eprjphys.mcp.context import McpRuntimeContext
from helpers.bridge_harness import http_json, running_bridge
from test_board_topology_unit import check_graph

pytestmark = pytest.mark.private_corpus

ROOT = Path(__file__).resolve().parents[1]
LOCAL = ROOT / ".local/private_boards/public_eval"  # layout: allow-local-path
EVAL = Path(os.environ.get("EPRJPHYS_PUBLIC_EVAL_DIR", LOCAL))
TOOL = "eprjphys_board_topology"
ROUTE = "/api/v1/topology/extract"


@pytest.fixture(autouse=True)
def isolated_home(tmp_path, monkeypatch):
    monkeypatch.setenv("EPRJPHYS_HOME", str(tmp_path))
    for key in (
        "DO_NOT_TRACK",
        "EPRJPHYS_TELEMETRY",
        "EPRJPHYS_TELEMETRY_PROVIDER",
        "EPRJPHYS_TELEMETRY_ENDPOINT",
        "EPRJPHYS_TELEMETRY_KEY",
    ):
        monkeypatch.delenv(key, raising=False)
    reset_default_tracker()
    get_telemetry_tracker().set_privacy(enabled=True)
    yield
    reset_default_tracker()


def export(board: str) -> Path:
    path = next(EVAL.glob(f"*/{board}.epro2"), None)
    if path is None:
        pytest.skip(f"Optional {board} export unavailable")
    return path


def test_explicit_board_never_inherits_another_revisions_pin_names():
    path = export("S02")
    linked, standalone = pcb_documents(path)
    assert linked.document_uuid and standalone.document_uuid
    pins, board = topology_sources(path, document_uuid=standalone.document_uuid)
    assert pins.source_kind == "pcb_pad_fallback"
    assert board.name == standalone.title
    assert not any(p.pin_name for p in pins.iter_pins())
    with pytest.raises(ValueError, match="不匹配"):
        topology_sources(path, document_uuid="unknown")


@pytest.mark.parametrize("case", [f"{tier}{i:02}" for tier in "SBCA" for i in range(1, 6)])
def test_topology_corpus(case):
    t = load_project_topology(export(case))
    check_graph(t)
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
    if case == "S01":
        assert nodes["U1"].category_zh == "微控制器"
        assert nodes["LED1"].category_zh == "电源指示灯"
        assert nodes["LED3"].category_zh == "指示灯"
    if case == "B02":
        assert nodes["U1"].category_zh == "闪存"
    if case == "B04":
        assert nodes["U9"].category_zh == "CAN 收发器"
        assert nodes["LED1"].category_zh == "可寻址 RGB LED"
    if case == "C01":
        assert len([n for n in t.nodes if n.kind == "mcu_soc"]) == 1
        assert all("FLA_CS" not in e.nets for e in t.edges if "UART" in e.signal_groups)
    if case == "C02":
        assert nodes["U10"].category_zh == "闪存"
        assert len(nodes["U10"].power_ports) < 8
    if case == "C04":
        assert not any({"USB", "SPI"}.intersection(e.signal_groups) for e in t.edges)
        assert any("ETH" in e.signal_groups for e in t.edges)
    if case == "A03":
        assert t.net_directory["ALDO3"]["net_class"] == "power"
        assert {e.label for e in t.edges if e.target_ref in {"LEDPWR1", "LEDSTATUS1"}} == {
            "PWR-LED",
            "STATUS-LED",
        }
        assert all(
            "UART" not in e.signal_groups
            for e in t.edges
            if "CARD1" in (e.source_ref, e.target_ref)
        )
        assert not any("USB" in e.signal_groups and "SDQM0" in e.nets for e in t.edges)
    if case == "A04":
        assert nodes["U15"].kind == "mcu_soc"
        assert t.net_directory["PG_1V8"]["net_class"] == "signal"


def test_gd32_tree_clocks_and_header_queries():
    t = load_project_topology(export("S02"))
    check_graph(t)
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
    assert topology_view(t, net_filter="NRST", from_ref="USB1", to_ref="H2").query_paths == (
        paths[1],
    )


def test_usb_isolator_channels():
    t = load_project_topology(export("S05"))
    check_graph(t)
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


def test_stm32_header_branches():
    t = load_project_topology(export("B01"))
    check_graph(t)
    assert {s.rail_net for s in t.power_tree} == {"+5V", "3V3", "VBAT"}
    assert {c.load_cap_refs for c in t.clock_tree} == {("C27", "C28"), ("C33", "C34")}
    for connector in ("H1", "H2", "H3", "H4"):
        assert query_topology_paths(t, "U1", connector, max_hops=1)
    assert query_topology_paths(t, "U1", "H3")[0].series_refs == ("R16",)


def test_fpga_bucks_oscillator_hdmi_and_esd():
    t = load_project_topology(export("C05"))
    check_graph(t)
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


def test_rk3588_bounded_extraction():
    pins, board = topology_sources(export("A01"))
    t = extract_board_topology(pins, board)
    assert len(t.power_tree) > 30 and len(t.nodes) > 100
    assert len(t.data_paths) <= 128
    assert {e.label for e in t.edges if "CAN" in e.signal_groups} == {"CAN0", "CAN1"}
    assert {e.label for e in t.edges if "UART" in e.signal_groups} == {"UART2"}
    dp = [e for e in t.edges if "D+/D-" in e.signal_groups]
    assert dp and all(not re.search("AUX|SSTX|SSRX|SBU", net) for e in dp for net in e.nets)
    check_graph(t)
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


@pytest.mark.integration
def test_cli_mcp_and_watermarks_private_corpus(tmp_path, capsys, monkeypatch):
    board = export("S02")
    opts = {"from_ref": "USB1", "to_ref": "H2", "net_filter": "USB_D+"}
    outputs = [tmp_path / f"topology.{ext}" for ext in ("md", "csv", "json")]
    args = ["board", "topology", str(board), "--pretty"]
    for k, v in opts.items():
        args.extend(["--" + k.replace("_", "-").replace("net-filter", "net"), v])
    for path in outputs:
        args.extend(["--out-" + path.suffix[1:], str(path)])
    assert main(args) == 0
    result = json.loads(capsys.readouterr().out)
    for path in outputs:
        assert extract_watermark(path).mac_valid is True
    sealed = json.loads(outputs[-1].read_text(encoding="utf-8"))
    assert verify_structured_dict(sealed)
    assert result["content_hash"] == sealed["content_hash"]
    with outputs[1].open(encoding="utf-8", newline="") as f:
        rows = list(csv.DictReader(f))
    assert rows and all(row["total_components"].isdigit() for row in rows)
    tracker = get_telemetry_tracker()
    client = McpSyncTestClient(telemetry_tracker=tracker)
    compact = client.call_dict(TOOL, {"board_path": str(board), **opts})
    assert compact["ok"] and re.fullmatch("c_[0-9a-f]{10}", compact["board_ref"])
    assert "nodes" not in compact and compact["summary"] == result["summary"]
    full = client.call_dict(
        TOOL, {"board_ref": compact["board_ref"], "response_detail": "full", **opts}
    )
    assert full["nodes"] == result["nodes"] and full["board_ref"] == compact["board_ref"]
    small_client = McpSyncTestClient(
        runtime=McpRuntimeContext(
            max_inline_chars=512,
            handles=client.runtime.handles,
            telemetry_tracker=tracker,
        )
    )
    small = small_client.call_dict(
        TOOL,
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
    assert "cli.command" in log and TOOL in log
    for text in (str(board), board.name, "USB1", "USB_D+", "H2", compact["board_ref"]):
        assert text not in log
    monkeypatch.setenv("DO_NOT_TRACK", "1")
    reset_default_tracker()
    dnt_client = McpSyncTestClient(
        runtime=McpRuntimeContext(
            handles=client.runtime.handles,
            telemetry_tracker=get_telemetry_tracker(),
        )
    )
    assert dnt_client.call_dict(TOOL, {"board_ref": compact["board_ref"]})["ok"]
    assert log == json.dumps(spool.read_recent_events())


@pytest.mark.integration
def test_bridge_sources_queries_cache_and_privacy_private_corpus(tmp_path):
    board = export("S02")
    raw = board.read_bytes()
    with running_bridge(tmp_path) as base:
        status, inspect = http_json(
            base + "/api/v1/inspect", method="POST", body=raw, headers={"X-Filename": board.name}
        )
        assert status == 200

        def post(**kwargs):
            return http_json(base + ROUTE, method="POST", body=kwargs)

        token = inspect["board_token"]
        status, topo = post(board_token=token)
        assert status == 200 and not topo["cache_hit"]
        status, res = post(board_token=token, from_ref="USB1", to_ref="H2", query_only=True)
        assert status == 200 and res["cache_hit"] and "nodes" not in res
        assert res["query_paths"][0]["node_chain"] == ["USB1", "U2", "U1", "H2"]
        for hops in (0, 9, False):
            assert post(board_token=token, max_hops=hops)[0] == 400
        assert post(board_token=token, domain="bad")[0] == 400
        assert post(board_token="unknown")[0] == 404
        status, offline = post(filename=board.name, content_base64=base64.b64encode(raw).decode())
        assert status == 200 and offline["summary"] == topo["summary"]
        assert post(board_token=token, export_format="json")[1]["report"]["integrity_seal"]
        pins = extract_project_pinout(board, include_pcb_parity=False)
        live = {"primitive_pins": [p.to_compact_dict() for p in pins.iter_pins()]}
        status, snapshot = post(board_token=token, eda_netlist=live)
        assert status == 200 and snapshot["source_kind"] == "jlc_eda_netlist"
        assert snapshot["cache_hit"] is False and snapshot["clock_tree"]
        u2 = next(n for n in snapshot["nodes"] if n["refdes"] == "U2")
        assert u2["model"] == "CH340N" and u2["category_zh"] == "USB 转串口"
    events = get_telemetry_tracker().spool.read_recent_events()
    calls = [e for e in events if ROUTE in str(e)]
    assert calls and "nodes_bucket" in json.dumps(calls)
    assert all(v not in json.dumps(calls) for v in ("USB1", "H2", board.name, token, "USB_D+"))


@pytest.mark.node
@pytest.mark.ui_contract
@pytest.mark.parametrize("board", ["S02", "C05", "A01"])
def test_topology_canvas_layout_private_corpus(board):
    node = shutil.which("node")
    if not node:
        pytest.skip("Node is required for canvas layout checks")
    t = load_project_topology(export(board))
    script = ROOT / "jlc-extension/iframe/src/js/topology_layout.js"
    checks = r"""
const assert = require('node:assert/strict');
const data = JSON.parse(require('fs').readFileSync(0, 'utf8'));
const {nodes,edges} = data, route = data.data_paths[0]?.hops || [];
const onPath = new Set(route.flatMap(e => [e.source_ref,e.target_ref]));
for (const vertical of [false,true]) {
  for (const group of [false,true]) {
    const opts = {vertical,group,route};
    const {boxes,wires,width,height} = topologyLayout(nodes,edges,opts);
    assert.equal(boxes.reduce((n,b) => n+b.members.length,0),nodes.length);
    assert.equal(new Set(boxes.map(b => [b.x,b.y].join(':'))).size,boxes.length);
    assert.ok(boxes.every(b => b.x>=0 && b.y>=0 && b.x+b.w<=width && b.y+b.h<=height));
    for (const b of boxes.filter(b => b.members.length>1)) {
      assert.ok(b.members.every(n => !onPath.has(n.refdes)));
      const expanded = new Set([b.n.category_zh]);
      const open = topologyLayout(nodes,edges,{...opts,expanded});
      assert.ok(open.boxes.length>boxes.length);
    }
    if (!group) assert.equal(wires.flatMap(w => w.edges).length,edges.length);
    for (const w of wires) {
      for (let i=1;i<w.points.length;i++) {
        const [x,y] = w.points[i-1], [u,v] = w.points[i];
        assert.ok(x===u || y===v);
        for (const b of boxes) {
          assert.ok(Math.max(x,u)<=b.x || Math.min(x,u)>=b.x+b.w ||
                    Math.max(y,v)<=b.y || Math.min(y,v)>=b.y+b.h);
        }
      }
      if (w.onRoute) assert.equal(w.points.length,2);
      if (w.junctions?.length) assert.ok(w.net && w.out.wires.every(o => o.net===w.net));
      if (!group && w.bus) {
        const detail = topologyBusLayout(w);
        assert.equal(detail.wires.length,w.edges.flatMap(e => e.pin_pairs).length);
        assert.ok(detail.wires.every(line => line.label && line.points[0][1]===line.points[1][1]));
      }
    }
  }
}
"""
    subprocess.run(
        [node, "-e", script.read_text(encoding="utf-8") + checks],
        input=json.dumps(t.to_canonical_dict()),
        encoding="utf-8",
        check=True,
    )


@pytest.mark.node
@pytest.mark.ui_contract
@pytest.mark.parametrize("board,center", [("S02", "U1"), ("C05", "U7"), ("A01", "U139")])
def test_system_diagram_and_harnesses(board, center):
    node = shutil.which("node")
    if not node:
        pytest.skip("Node is required for canvas layout checks")
    data = load_project_topology(export(board)).to_canonical_dict()
    js = ROOT / "jlc-extension/iframe/src/js"
    checks = r"""
const assert = require('node:assert/strict');
const {nodes,edges} = data, roles = topologyRoles(nodes,edges);
assert.equal(roles.get(center).side,'center');
const catalog = topologyCatalog(data);
assert.equal(catalog.rails.size, data.power_tree.length);
assert.equal(catalog.dataIds.size, edges.filter(e => e.domain==='data').length);
if (center==='U139') {
  assert.ok(catalog.voltages.get('0.85 V').length>=2);
  assert.equal(catalog.signals.get('CAN').length,4);
  assert.equal(catalog.signals.get('UART').length,2);
}
if (center==='U1') {
  assert.equal(roles.get('USB1').side,'left');
  assert.equal(roles.get('H2').side,'right');
  assert.equal(roles.get('LDO1').side,'bottom');
  assert.equal(roles.get('X1').side,'top');
  assert.equal(topologyRoles(nodes,edges,'U2').get('U2').side,'center');
}
for (const group of [true,false]) {
  const {boxes,wires,strokes,width,height} = topologyBlockLayout(nodes,edges,{group,roles});
  const hub = boxes.find(b => b.hub);
  assert.equal(hub.n.refdes,center);
  assert.equal(hub.members.length,1);
  assert.ok(strokes.some(s => s.harness && s.edges.length>2));
  assert.deepEqual(new Set(strokes.flatMap(s => s.edges)),new Set(wires.flatMap(w => w.edges)));
  for (const b of boxes) {
    if (b.side==='bottom') assert.ok(b.y>hub.y);
    if (b.side==='top') assert.ok(b.y<hub.y);
    for (const ports of Object.values(b.ports)) {
      for (const d of ['data','power','clock']) {
        const bank=ports.filter(p => p.wire.domain===d);
        if (bank.length>2) assert.equal(new Set(bank.map(p => p.point.join(','))).size,1);
      }
    }
  }
  for (const s of strokes) {
    const [[x,y],[u,v]]=s.points;
    assert.ok(s.edges.every(e => e.domain===s.domain));
    assert.ok(x===u || y===v);
    assert.ok(s.points.every(([x,y]) => x>=0 && y>=0 && x<=width && y<=height));
    for (const b of boxes) {
      assert.ok(Math.max(x,u)<=b.x || Math.min(x,u)>=b.x+b.w ||
                Math.max(y,v)<=b.y || Math.min(y,v)>=b.y+b.h);
    }
  }
}
"""
    subprocess.run(
        [node, "-"],
        input=(js / "topology_blocks.js").read_text(encoding="utf-8")
        + (js / "topology_filters.js").read_text(encoding="utf-8")
        + f"\nconst data = {json.dumps(data)}, center = {json.dumps(center)};\n"
        + checks,
        encoding="utf-8",
        check=True,
    )
