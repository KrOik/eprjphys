"""Tests for universal schematic pinout IR, JLCEDA adapter, CLI, MCP, and HTTP bridge endpoints."""

from __future__ import annotations

import base64
import csv
import io
import json
import threading
import time
import urllib.error
import urllib.request
import zipfile
from contextlib import contextmanager
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pytest

from conftest import McpSyncTestClient
from eprjphys.adapters.jlc_schematic import (
    extract_pinout_from_eda_netlist,
    extract_project_pinout,
)
from eprjphys.cli.main import main as cli_main
from eprjphys.core.pinout import (
    PinRecord,
    build_project_pin_netlist,
    classify_universal_net,
    detect_diff_pairs,
    natural_sort_key,
    slice_pinout,
)
from eprjphys.demo import demo_board_bytes
from eprjphys.server.http_bridge import create_bridge_server

if TYPE_CHECKING:
    from collections.abc import Iterator


# ---------------------------------------------------------------------------
# Synthetic fixtures
# ---------------------------------------------------------------------------


def _jlc_line(head: dict[str, Any], body: dict[str, Any]) -> str:
    return f"{json.dumps(head, separators=(',', ':'))}||{json.dumps(body, separators=(',', ':'))}|"


def _build_synthetic_epro2_bytes() -> bytes:
    """Build a synthetic `.epro2` ZIP containing SYMBOL + two SCH_PAGE `.epru` sheets.

    Covers:
    - SYMBOL with PART, PIN, and ATTR (`Pin Number`, `Pin Name`, `Pin Type`)
    - Power / GND NET_FLAG symbols
    - Component placement with wires, net labels, NC marker, and cross-page named net
    - Unnamed wire island (auto-net)
    """
    sym_mcu_lines = [
        _jlc_line({"type": "DOCHEAD", "id": "sym_mcu"}, {"docType": "SYMBOL", "uuid": "sym_mcu"}),
        _jlc_line({"type": "META", "id": "m1"}, {"title": "STM32G4"}),
        _jlc_line({"type": "PART", "id": "MCU_PART.1"}, {"title": "STM32G4"}),
        _jlc_line(
            {"type": "PIN", "id": "p1"},
            {"partId": "MCU_PART.1", "x": 0, "y": 0, "length": 10, "rotation": 0, "electric": 4},
        ),
        _jlc_line(
            {"type": "ATTR", "id": "a1"},
            {"partId": "MCU_PART.1", "parentId": "p1", "key": "Pin Number", "value": "1"},
        ),
        _jlc_line(
            {"type": "ATTR", "id": "a2"},
            {"partId": "MCU_PART.1", "parentId": "p1", "key": "Pin Name", "value": "VDD"},
        ),
        _jlc_line(
            {"type": "ATTR", "id": "a3"},
            {"partId": "MCU_PART.1", "parentId": "p1", "key": "Pin Type", "value": "Power"},
        ),
        _jlc_line(
            {"type": "PIN", "id": "p2"},
            {"partId": "MCU_PART.1", "x": 0, "y": 10, "length": 10, "rotation": 0, "electric": 4},
        ),
        _jlc_line(
            {"type": "ATTR", "id": "a4"},
            {"partId": "MCU_PART.1", "parentId": "p2", "key": "Pin Number", "value": "2"},
        ),
        _jlc_line(
            {"type": "ATTR", "id": "a5"},
            {"partId": "MCU_PART.1", "parentId": "p2", "key": "Pin Name", "value": "VSS"},
        ),
        _jlc_line(
            {"type": "PIN", "id": "p3"},
            {"partId": "MCU_PART.1", "x": 20, "y": 0, "length": 10, "rotation": 0, "electric": 3},
        ),
        _jlc_line(
            {"type": "ATTR", "id": "a6"},
            {"partId": "MCU_PART.1", "parentId": "p3", "key": "Pin Number", "value": "10"},
        ),
        _jlc_line(
            {"type": "ATTR", "id": "a7"},
            {"partId": "MCU_PART.1", "parentId": "p3", "key": "Pin Name", "value": "USB_DP"},
        ),
        _jlc_line(
            {"type": "PIN", "id": "p4"},
            {"partId": "MCU_PART.1", "x": 20, "y": 10, "length": 10, "rotation": 0, "electric": 3},
        ),
        _jlc_line(
            {"type": "ATTR", "id": "a8"},
            {"partId": "MCU_PART.1", "parentId": "p4", "key": "Pin Number", "value": "11"},
        ),
        _jlc_line(
            {"type": "ATTR", "id": "a9"},
            {"partId": "MCU_PART.1", "parentId": "p4", "key": "Pin Name", "value": "USB_DM"},
        ),
        _jlc_line(
            {"type": "PIN", "id": "p5"},
            {"partId": "MCU_PART.1", "x": 20, "y": 20, "length": 10, "rotation": 0, "electric": 3},
        ),
        _jlc_line(
            {"type": "ATTR", "id": "a10"},
            {"partId": "MCU_PART.1", "parentId": "p5", "key": "Pin Number", "value": "12"},
        ),
        _jlc_line(
            {"type": "ATTR", "id": "a11"},
            {"partId": "MCU_PART.1", "parentId": "p5", "key": "Pin Name", "value": "I2C1_SDA"},
        ),
        _jlc_line(
            {"type": "PIN", "id": "p6"},
            {"partId": "MCU_PART.1", "x": 20, "y": 30, "length": 10, "rotation": 0, "electric": 8},
        ),
        _jlc_line(
            {"type": "ATTR", "id": "a12"},
            {"partId": "MCU_PART.1", "parentId": "p6", "key": "Pin Number", "value": "13"},
        ),
        _jlc_line(
            {"type": "ATTR", "id": "a13"},
            {"partId": "MCU_PART.1", "parentId": "p6", "key": "Pin Name", "value": "NC_PIN"},
        ),
    ]

    sym_res_lines = [
        _jlc_line({"type": "DOCHEAD", "id": "sym_res"}, {"docType": "SYMBOL", "uuid": "sym_res"}),
        _jlc_line({"type": "META", "id": "mr1"}, {"title": "R_0603"}),
        _jlc_line({"type": "PART", "id": "RES_PART.1"}, {"title": "R_0603"}),
        _jlc_line(
            {"type": "PIN", "id": "rp1"},
            {"partId": "RES_PART.1", "x": 0, "y": 0, "length": 5, "rotation": 0, "electric": 5},
        ),
        _jlc_line(
            {"type": "ATTR", "id": "ra1"},
            {"partId": "RES_PART.1", "parentId": "rp1", "key": "Pin Number", "value": "1"},
        ),
        _jlc_line(
            {"type": "PIN", "id": "rp2"},
            {"partId": "RES_PART.1", "x": 10, "y": 0, "length": 5, "rotation": 0, "electric": 5},
        ),
        _jlc_line(
            {"type": "ATTR", "id": "ra2"},
            {"partId": "RES_PART.1", "parentId": "rp2", "key": "Pin Number", "value": "2"},
        ),
    ]

    sym_flag_lines = [
        _jlc_line(
            {"type": "DOCHEAD", "id": "sym_flag"},
            {"docType": "SYMBOL", "uuid": "sym_flag", "symbolType": "NET_FLAG"},
        ),
        _jlc_line({"type": "META", "id": "mf1"}, {"title": "NET_FLAG", "docType": 17}),
        _jlc_line({"type": "PART", "id": "FLAG_PART.1"}, {"title": "NET_FLAG"}),
        _jlc_line(
            {"type": "PIN", "id": "fp1"},
            {"partId": "FLAG_PART.1", "x": 0, "y": 0, "length": 5, "rotation": 0, "electric": 4},
        ),
    ]

    # Sheet 1: MCU U1 + power flags + USB diff pair wires + I2C1_SDA cross-page wire + NC marker
    page1_lines = [
        _jlc_line({"type": "DOCHEAD", "id": "pg1"}, {"docType": "SCH_PAGE", "uuid": "pg1"}),
        _jlc_line({"type": "META", "id": "pm1"}, {"title": "01_MCU"}),
        _jlc_line(
            {"type": "COMPONENT", "id": "c_u1"},
            {"partId": "MCU_PART.1", "x": 100, "y": 100, "rotation": 0, "isMirror": False},
        ),
        _jlc_line(
            {"type": "ATTR", "id": "ca1"}, {"parentId": "c_u1", "key": "Designator", "value": "U1"}
        ),
        _jlc_line(
            {"type": "ATTR", "id": "ca2"},
            {"parentId": "c_u1", "key": "Footprint", "value": "LQFP-48"},
        ),
        _jlc_line(
            {"type": "ATTR", "id": "ca3"},
            {"parentId": "c_u1", "key": "Value", "value": "STM32G431"},
        ),
        # Power flag +3V3 at (100, 100) connected to U1.1
        _jlc_line(
            {"type": "COMPONENT", "id": "c_f3v3"},
            {"partId": "FLAG_PART.1", "x": 100, "y": 100, "rotation": 0},
        ),
        _jlc_line(
            {"type": "ATTR", "id": "cf1"}, {"parentId": "c_f3v3", "key": "Net", "value": "+3V3"}
        ),
        # GND flag at (100, 110) connected to U1.2
        _jlc_line(
            {"type": "COMPONENT", "id": "c_fgnd"},
            {"partId": "FLAG_PART.1", "x": 100, "y": 110, "rotation": 0},
        ),
        _jlc_line(
            {"type": "ATTR", "id": "cf2"}, {"parentId": "c_fgnd", "key": "Net", "value": "GND"}
        ),
        # Wires from U1.10 (120, 100) -> USB_DP and U1.11 (120, 110) -> USB_DM
        _jlc_line({"type": "WIRE", "id": "w_dp"}, {"dots": [120, 100, 150, 100], "net": "USB_DP"}),
        _jlc_line({"type": "WIRE", "id": "w_dm"}, {"dots": [120, 110, 150, 110], "net": "USB_DM"}),
        # Cross-page bus net I2C1_SDA from U1.12 (120, 120)
        _jlc_line(
            {"type": "LINE", "id": "l_sda"},
            {"lineGroup": "w_sda", "startX": 120, "startY": 120, "endX": 150, "endY": 120},
        ),
        _jlc_line(
            {"type": "ATTR", "id": "la_sda"},
            {"parentId": "w_sda", "key": "NET", "value": "I2C1_SDA"},
        ),
        # No-connect marker on U1.13 (120, 130)
        _jlc_line({"type": "NO_CONNECT", "id": "nc1"}, {"x": 120, "y": 130}),
    ]

    # Sheet 2: Pull-up R2 between +3V3 & cross-page I2C1_SDA, plus R10/R11 unnamed island
    page2_lines = [
        _jlc_line({"type": "DOCHEAD", "id": "pg2"}, {"docType": "SCH_PAGE", "uuid": "pg2"}),
        _jlc_line({"type": "META", "id": "pm2"}, {"title": "02_PERIPH"}),
        _jlc_line(
            {"type": "COMPONENT", "id": "c_r2"},
            {"partId": "RES_PART.1", "x": 200, "y": 100, "rotation": 0},
        ),
        _jlc_line(
            {"type": "ATTR", "id": "cr1"}, {"parentId": "c_r2", "key": "Designator", "value": "R2"}
        ),
        _jlc_line(
            {"type": "ATTR", "id": "cr2"},
            {"parentId": "c_r2", "key": "Footprint", "value": "R_0603"},
        ),
        _jlc_line(
            {"type": "ATTR", "id": "cr3"}, {"parentId": "c_r2", "key": "Value", "value": "4.7k"}
        ),
        _jlc_line(
            {"type": "COMPONENT", "id": "c_f3v3_2"},
            {"partId": "FLAG_PART.1", "x": 200, "y": 100, "rotation": 0},
        ),
        _jlc_line(
            {"type": "ATTR", "id": "cf3"}, {"parentId": "c_f3v3_2", "key": "Net", "value": "+3V3"}
        ),
        _jlc_line(
            {"type": "WIRE", "id": "w_sda2"}, {"dots": [210, 100, 230, 100], "net": "I2C1_SDA"}
        ),
        # Two resistors R10 and R11 linked by an unnamed wire -> deterministic auto_net
        _jlc_line(
            {"type": "COMPONENT", "id": "c_r10"},
            {"partId": "RES_PART.1", "x": 300, "y": 100, "rotation": 0},
        ),
        _jlc_line(
            {"type": "ATTR", "id": "cr10"},
            {"parentId": "c_r10", "key": "Designator", "value": "R10"},
        ),
        _jlc_line(
            {"type": "COMPONENT", "id": "c_r11"},
            {"partId": "RES_PART.1", "x": 330, "y": 100, "rotation": 0},
        ),
        _jlc_line(
            {"type": "ATTR", "id": "cr11"},
            {"parentId": "c_r11", "key": "Designator", "value": "R11"},
        ),
        _jlc_line({"type": "WIRE", "id": "w_auto"}, {"dots": [310, 100, 330, 100]}),
    ]

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("symbol/mcu.esym2", "\n".join(sym_mcu_lines) + "\n")
        zf.writestr("symbol/res.esym2", "\n".join(sym_res_lines) + "\n")
        zf.writestr("symbol/flag.esym2", "\n".join(sym_flag_lines) + "\n")
        zf.writestr("sheet/01_mcu.esch2", "\n".join(page1_lines) + "\n")
        zf.writestr("sheet/02_periph.esch2", "\n".join(page2_lines) + "\n")
    return buf.getvalue()


def _sample_eda_netlist() -> dict[str, Any]:
    return {
        "components": {
            "u10": {
                "props": {
                    "Designator": "U10",
                    "Footprint": "QFN-32",
                    "Value": "ESP32-S3",
                    "Page": "Main",
                },
                "pinInfoMap": {
                    "p10": {
                        "number": "10",
                        "name": "USB_DP",
                        "net": "USB_DP",
                        "electricalType": "BI",
                    },
                    "p2": {
                        "number": "2",
                        "name": "VDD3P3",
                        "net": "VDD_3V3",
                        "electricalType": "PWR",
                    },
                    "p1": {"number": "1", "name": "GND", "net": "GND", "electricalType": "PWR"},
                    "p11": {
                        "number": "11",
                        "name": "USB_DM",
                        "net": "USB_DM",
                        "electricalType": "BI",
                    },
                    "p12": {
                        "number": "12",
                        "name": "SPI_CLK",
                        "net": "SPI_SCLK",
                        "electricalType": "OUT",
                    },
                    "p13": {
                        "number": "13",
                        "name": "LED_CTRL",
                        "net": "STATUS_LED",
                        "electricalType": "OUT",
                    },
                    "p14": {
                        "number": "14",
                        "name": "AUTO_NODE",
                        "net": "$1N42",
                        "electricalType": "PASSIVE",
                    },
                    "p15": {"number": "15", "name": "SPARE", "net": "", "electricalType": "NC"},
                },
            },
            "u2": {
                "props": {
                    "Designator": "U2",
                    "Footprint": "SOT-23-5",
                    "Value": "LDO",
                    "Page": "Power",
                },
                "pinInfoMap": {
                    "p1": {
                        "number": "1",
                        "name": "VOUT",
                        "net": "VDD_3V3",
                        "electricalType": "PWR",
                    },
                    "p2": {"number": "2", "name": "GND", "net": "GND", "electricalType": "PWR"},
                },
            },
            "j1": {
                "props": {
                    "Designator": "J1",
                    "Footprint": "USB-C-16P",
                    "Value": "USB-C",
                    "Page": "Main",
                },
                "pinInfoMap": {
                    "A6": {
                        "number": "A6",
                        "name": "DP1",
                        "net": "USB_DP",
                        "electricalType": "PASSIVE",
                    },
                    "A7": {
                        "number": "A7",
                        "name": "DN1",
                        "net": "USB_DM",
                        "electricalType": "PASSIVE",
                    },
                },
            },
            "flag_gnd": {
                "props": {"Designator": "GND1"},
                "pinInfoMap": {"p1": {"number": "1", "name": "GND", "net": "GND"}},
            },
        }
    }


@contextmanager
def _running_bridge(tmp_path: Path) -> Iterator[str]:
    server = create_bridge_server(
        host="127.0.0.1",
        port=0,
        quiet=True,
        cache_dir=tmp_path / "_bridge_cache",
    )
    host, port = server.server_address[:2]

    def _run() -> None:
        try:
            server.serve_forever(poll_interval=0.05)
        finally:
            server.server_close()

    thread = threading.Thread(target=_run, daemon=True)
    thread.start()
    try:
        yield f"http://{host}:{port}"
    finally:
        server.shutdown()
        thread.join(timeout=5.0)


def _http_json(
    url: str,
    *,
    method: str = "GET",
    body: dict[str, Any] | bytes | None = None,
    headers: dict[str, str] | None = None,
) -> tuple[int, dict[str, Any]]:
    req_headers: dict[str, str] = {}
    payload: bytes | None = None
    if isinstance(body, dict):
        req_headers["Content-Type"] = "application/json"
        payload = json.dumps(body).encode("utf-8")
    elif isinstance(body, bytes):
        req_headers["Content-Type"] = "application/octet-stream"
        payload = body
    if headers:
        req_headers.update(headers)
    req = urllib.request.Request(url, data=payload, method=method, headers=req_headers)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(req, timeout=30.0) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as err:
        return err.code, json.loads(err.read().decode("utf-8"))


# ---------------------------------------------------------------------------
# 1. core/pinout.py unit tests
# ---------------------------------------------------------------------------


def test_universal_net_classification_and_diff_pairs() -> None:
    assert classify_universal_net("GND") == "ground"
    assert classify_universal_net("AGND_1") == "ground"
    assert classify_universal_net("VSS") == "ground"
    assert classify_universal_net("+3V3") == "power"
    assert classify_universal_net("VDD_CORE") == "power"
    assert classify_universal_net("5V0") == "power"
    assert classify_universal_net("ETH_TX_P", is_diff_pair=True) == "diff_pair"
    assert classify_universal_net("I2C1_SDA") == "bus_signal"
    assert classify_universal_net("SPI_SCLK") == "bus_signal"
    assert classify_universal_net("STATUS_LED") == "signal"
    assert classify_universal_net("$1N99") == "auto_net"
    assert classify_universal_net("NET_AUTO_R1_2") == "auto_net"
    assert classify_universal_net("") == "auto_net"

    mates = detect_diff_pairs(["USB_DP", "USB_DM", "LVDS_CLK_P", "LVDS_CLK_N", "GND", "$1N1"])
    assert mates["USB_DP"] == "USB_DM"
    assert mates["USB_DM"] == "USB_DP"
    assert mates["LVDS_CLK_P"] == "LVDS_CLK_N"
    assert "GND" not in mates


def test_natural_sorting_deterministic_hash_kv_cache_and_csv() -> None:
    assert sorted(["U10", "U2", "U1"], key=natural_sort_key) == ["U1", "U2", "U10"]
    assert sorted(["A10", "A2", "B1", "A1"], key=natural_sort_key) == ["A1", "A2", "A10", "B1"]
    assert sorted(["10", "2", "1"], key=natural_sort_key) == ["1", "2", "10"]

    pins_a = [
        PinRecord(
            designator="U10", pin_number="10", pin_name="USB_DP", net="USB_DP", page_title="Main"
        ),
        PinRecord(designator="U2", pin_number="2", pin_name="GND", net="GND", page_title="Power"),
        PinRecord(designator="U10", pin_number="2", pin_name="VDD", net="+3V3", page_title="Main"),
        PinRecord(
            designator="U10", pin_number="11", pin_name="USB_DM", net="USB_DM", page_title="Main"
        ),
        PinRecord(
            designator="U1",
            pin_number="1",
            pin_name="NC",
            net="",
            no_connect=True,
            page_title="Power",
        ),
        PinRecord(designator="U2", pin_number="1", pin_name="VOUT", net="+3V3", page_title="Power"),
    ]
    nl_a = build_project_pin_netlist(pins_a, project_name="demo", source_kind="unit_test")
    nl_b = build_project_pin_netlist(
        list(reversed(pins_a)), project_name="demo", source_kind="unit_test"
    )

    # Deterministic SHA-256 content_hash independent of input order
    assert len(nl_a.content_hash) == 16
    assert nl_a.content_hash == nl_b.content_hash
    assert [c.designator for c in nl_a.components] == ["U1", "U2", "U10"]
    u10_pins = [p.pin_number for p in nl_a.components[2].pins]
    assert u10_pins == ["2", "10", "11"]

    # Unconnected / NC classification
    u1_pin = nl_a.components[0].pins[0]
    assert u1_pin.net_class == "unconnected"
    assert any(u.designator == "U1" and u.reason == "nc_mark" for u in nl_a.unconnected_pins)

    # KV-cache prefix invariance: project_digest is byte-identical across repeated & sliced calls
    s_full = slice_pinout(nl_a)
    s_u10 = slice_pinout(nl_a, designators=["U10"], limit=2)
    s_csv = slice_pinout(nl_a, net_class="diff_pair", fmt="csv")
    d_full = json.dumps(s_full["project_digest"], sort_keys=True, separators=(",", ":"))
    d_u10 = json.dumps(s_u10["project_digest"], sort_keys=True, separators=(",", ":"))
    d_csv = json.dumps(s_csv["project_digest"], sort_keys=True, separators=(",", ":"))
    assert d_full == d_u10 == d_csv

    # CSV export check
    csv_text = nl_a.to_csv()
    rows = list(csv.reader(io.StringIO(csv_text)))
    assert rows[0] == [
        "designator",
        "pin",
        "net",
        "pin_name",
        "electrical_type",
        "net_class",
        "footprint",
        "value",
        "page",
    ]
    assert len(rows) == 1 + len(pins_a)
    assert "USB_DP" in s_csv["csv"] and "USB_DM" in s_csv["csv"]


# ---------------------------------------------------------------------------
# 2. adapters/jlc_schematic.py tests
# ---------------------------------------------------------------------------


def test_adapter_parses_eda_netlist_json() -> None:
    nl = extract_pinout_from_eda_netlist(_sample_eda_netlist(), project_name="esp32_board")
    assert nl.source_kind == "jlc_eda_netlist"
    assert [c.designator for c in nl.components] == ["J1", "U2", "U10"]

    net_classes = {ng.net: ng.net_class for ng in nl.nets}
    assert net_classes["GND"] == "ground"
    assert net_classes["VDD_3V3"] == "power"
    assert net_classes["USB_DP"] == "diff_pair"
    assert net_classes["USB_DM"] == "diff_pair"
    assert net_classes["SPI_SCLK"] == "bus_signal"
    assert net_classes["STATUS_LED"] == "signal"
    assert net_classes["$1N42"] == "auto_net"

    # Also accepts JSON string directly
    nl_str = extract_pinout_from_eda_netlist(
        json.dumps(_sample_eda_netlist()), project_name="esp32_board"
    )
    assert nl_str.content_hash == nl.content_hash


def test_adapter_parses_synthetic_epro2_archive_and_cross_page_nets(tmp_path: Path) -> None:
    archive_bytes = _build_synthetic_epro2_bytes()
    archive_path = tmp_path / "synth_project.epro2"
    archive_path.write_bytes(archive_bytes)

    nl_from_path = extract_project_pinout(archive_path)
    nl_from_bytes = extract_project_pinout(archive_bytes, filename="synth_project.epro2")

    assert nl_from_path.content_hash == nl_from_bytes.content_hash
    assert nl_from_path.source_kind == "jlc_epro2_schematic"
    assert list(nl_from_path.pages) == ["01_MCU", "02_PERIPH"]
    assert [c.designator for c in nl_from_path.components] == ["R2", "R10", "R11", "U1"]

    # Cross-page net I2C1_SDA connects U1.12 (page 01_MCU) and R2.2 (page 02_PERIPH)
    net_by_name = {ng.net: ng for ng in nl_from_path.nets}
    assert "I2C1_SDA" in net_by_name
    i2c_endpoints = {ep.token() for ep in net_by_name["I2C1_SDA"].pins}
    assert i2c_endpoints == {"U1.12", "R2.2"}
    assert net_by_name["I2C1_SDA"].net_class == "bus_signal"

    # Cross-page +3V3 power flag connects U1.1 and R2.1
    assert {ep.token() for ep in net_by_name["+3V3"].pins} == {"U1.1", "R2.1"}
    assert net_by_name["+3V3"].net_class == "power"

    # Differential pair USB_DP / USB_DM
    assert net_by_name["USB_DP"].net_class == "diff_pair"
    assert net_by_name["USB_DP"].diff_mate == "USB_DM"

    # Auto-named island between R10.2 and R11.1
    auto_nets = [ng for ng in nl_from_path.nets if ng.net_class == "auto_net"]
    assert len(auto_nets) == 1
    assert {ep.token() for ep in auto_nets[0].pins} == {"R10.2", "R11.1"}

    # No-connect pin on U1.13
    assert any(
        u.designator == "U1" and u.pin_number == "13" and u.reason == "nc_mark"
        for u in nl_from_path.unconnected_pins
    )


# ---------------------------------------------------------------------------
# 3. CLI `eprjphys board pinout` and MCP `eprjphys_board_pinout` tests
# ---------------------------------------------------------------------------


def test_cli_board_pinout_json_csv_and_export(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    archive_path = tmp_path / "cli_board.epro2"
    archive_path.write_bytes(_build_synthetic_epro2_bytes())
    csv_out = tmp_path / "exported_pinout.csv"

    rc = cli_main(["board", "pinout", str(archive_path), "--designators", "U1"])
    assert rc == 0
    out_json = json.loads(capsys.readouterr().out)
    assert out_json["project_digest"]["source_kind"] == "jlc_epro2_schematic"
    assert all(p["designator"] == "U1" for p in out_json["pins"])

    rc_csv = cli_main(["board", "pinout", str(archive_path), "--format", "csv", "-o", str(csv_out)])
    assert rc_csv == 0
    out_export = json.loads(capsys.readouterr().out)
    assert out_export["exported_path"] == str(csv_out)
    assert csv_out.is_file()
    assert "I2C1_SDA" in csv_out.read_text(encoding="utf-8")


@pytest.mark.integration
def test_mcp_eprjphys_board_pinout(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("EPRJPHYS_MCP_OUTPUT_ROOT", str(tmp_path))
    archive_path = tmp_path / "mcp_board.epro2"
    archive_path.write_bytes(_build_synthetic_epro2_bytes())
    out_json = tmp_path / "mcp_pinout.json"

    client = McpSyncTestClient()
    res = client.call_dict(
        "eprjphys_board_pinout",
        {
            "board_path": str(archive_path),
            "net_class": "bus_signal",
            "out_path": str(out_json),
        },
    )
    assert res["ok"] is True
    assert res["project_digest"]["source_kind"] == "jlc_epro2_schematic"
    assert any(n["net"] == "I2C1_SDA" for n in res["nets"])
    assert out_json.is_file()
    written = json.loads(out_json.read_text(encoding="utf-8"))
    assert written["project_digest"]["content_hash"] == res["project_digest"]["content_hash"]


# ---------------------------------------------------------------------------
# 4. HTTP bridge endpoints: /api/v1/pinout/extract, /api/v1/board/scene,
#    /api/v1/ci/run (async_job=True) + /api/v1/ci/progress, git_revision
# ---------------------------------------------------------------------------


@pytest.mark.integration
def test_http_bridge_scene_pinout_and_async_ci(tmp_path: Path) -> None:
    demo_bytes = demo_board_bytes()
    synth_bytes = _build_synthetic_epro2_bytes()

    with _running_bridge(tmp_path) as base_url:
        # 1. Inspect demo board -> verify board_token and optional git_revision enrichment
        st, inspect_res = _http_json(
            f"{base_url}/api/v1/inspect",
            method="POST",
            body=demo_bytes,
            headers={"X-Filename": "demo_board.epro2"},
        )
        assert st == 200
        assert inspect_res["ok"] is True
        board_token = inspect_res["board_token"]
        if "git_revision" in inspect_res:
            assert isinstance(inspect_res["git_revision"]["short_commit"], str)

        # 2. GET /api/v1/board/scene?board_token=...
        st_scene, scene_res = _http_json(f"{base_url}/api/v1/board/scene?board_token={board_token}")
        assert st_scene == 200
        assert scene_res["ok"] is True
        assert scene_res["board_token"] == board_token
        scene = scene_res["scene"]
        assert isinstance(scene["bbox_mm"], list) and len(scene["bbox_mm"]) == 4
        assert "layers" in scene and "traces" in scene and "pads" in scene and "vias" in scene

        st_missing, err_missing = _http_json(
            f"{base_url}/api/v1/board/scene?board_token=does_not_exist"
        )
        assert st_missing == 404
        assert err_missing["ok"] is False

        # 3. POST /api/v1/pinout/extract (a) eda_netlist + include_csv_full
        st_eda, eda_res = _http_json(
            f"{base_url}/api/v1/pinout/extract",
            method="POST",
            body={
                "eda_netlist": _sample_eda_netlist(),
                "project_name": "eda_test",
                "designators": ["U10"],
                "include_csv_full": True,
            },
        )
        assert st_eda == 200
        assert eda_res["ok"] is True
        assert eda_res["project_digest"]["project_name"] == "eda_test"
        assert all(p["designator"] == "U10" for p in eda_res["pins"])
        assert "csv_full" in eda_res and "USB_DP" in eda_res["csv_full"]

        # 3. POST /api/v1/pinout/extract (b) board_token (uses cached raw_bytes)
        st_tok, tok_res = _http_json(
            f"{base_url}/api/v1/pinout/extract",
            method="POST",
            body={"board_token": board_token, "format": "csv"},
        )
        assert st_tok == 200
        assert tok_res["ok"] is True
        assert "csv" in tok_res and "designator,pin,net" in tok_res["csv"]

        # 3. POST /api/v1/pinout/extract (c) content_base64 & raw binary upload
        st_b64, b64_res = _http_json(
            f"{base_url}/api/v1/pinout/extract",
            method="POST",
            body={
                "content_base64": base64.b64encode(synth_bytes).decode("ascii"),
                "filename": "synth.epro2",
                "net_class": "bus_signal",
            },
        )
        assert st_b64 == 200
        assert b64_res["ok"] is True
        assert any(n["net"] == "I2C1_SDA" for n in b64_res["nets"])

        st_raw, raw_res = _http_json(
            f"{base_url}/api/v1/pinout/extract",
            method="POST",
            body=synth_bytes,
            headers={"X-Filename": "synth.epro2"},
        )
        assert st_raw == 200
        assert (
            raw_res["project_digest"]["content_hash"] == b64_res["project_digest"]["content_hash"]
        )

        # 4. POST /api/v1/vcs/status include_git=True vs omitted
        repo_dir = tmp_path / "vcs_git_check"
        repo_dir.mkdir()
        st_no_git, res_no_git = _http_json(
            f"{base_url}/api/v1/vcs/status",
            method="POST",
            body={"repo_root": str(repo_dir)},
        )
        assert st_no_git == 200
        assert "git_revision" not in res_no_git

        st_with_git, res_with_git = _http_json(
            f"{base_url}/api/v1/vcs/status",
            method="POST",
            body={"repo_root": str(repo_dir), "include_git": True},
        )
        assert st_with_git == 200
        assert "git_revision" in res_with_git

        # 5. POST /api/v1/ci/run (async_job=True) + GET /api/v1/ci/progress
        ci_board = tmp_path / "ci_demo.epro2"
        ci_board.write_bytes(demo_bytes)
        st_ci, ci_start = _http_json(
            f"{base_url}/api/v1/ci/run",
            method="POST",
            body={
                "board_path": str(ci_board),
                "target": "pr-fast",
                "async_job": True,
            },
        )
        assert st_ci == 200
        assert ci_start["ok"] is True
        job_id = ci_start["job_id"]
        assert job_id.startswith("ci_")
        assert ci_start["status"] == "running"

        # Poll until done
        final_prog: dict[str, Any] | None = None
        deadline = time.monotonic() + 30.0
        while time.monotonic() < deadline:
            st_p, prog = _http_json(f"{base_url}/api/v1/ci/progress?job_id={job_id}")
            assert st_p == 200
            assert prog["ok"] is True
            assert prog["job_id"] == job_id
            if prog["status"] in {"done", "error"}:
                final_prog = prog
                break
            time.sleep(0.05)

        assert final_prog is not None, "Async CI job did not finish before timeout"
        assert final_prog["status"] == "done"
        assert final_prog["error"] is None
        assert isinstance(final_prog["report"], dict)
        assert isinstance(final_prog["provenance"], dict)
        assert final_prog["progress"]["percent"] == 100

        # Unknown job_id -> 404
        st_404, err_404 = _http_json(f"{base_url}/api/v1/ci/progress?job_id=ci_nonexistent")
        assert st_404 == 404
        assert err_404["ok"] is False


def test_exported_page_attributes_before_rotated_component_and_pin_nc() -> None:
    with zipfile.ZipFile(io.BytesIO(_build_synthetic_epro2_bytes())) as zf:
        symbol = zf.read("symbol/mcu.esym2")
    records = [
        ("DOCHEAD", "page", {"docType": "SCH_PAGE", "uuid": "page"}),
        ("ATTR", "des", {"parentId": "chip-1", "key": "Designator", "value": "U3"}),
        ("ATTR", "nc", {"parentId": "chip-1-p4", "key": "NO_CONNECT", "value": "yes"}),
        ("ATTR", "clear", {"parentId": "chip-1.p5", "key": "NO_CONNECT", "value": "no"}),
        ("ATTR", "net", {"parentId": "wire", "key": "NET", "value": "DP"}),
        ("COMPONENT", "chip-1", {"partId": "MCU_PART.1", "x": 100, "y": 100, "rotation": 90}),
        ("WIRE", "wire", {"dots": [100, 80, 100, 50]}),
    ]
    archive = io.BytesIO()
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr("symbol/mcu.esym2", symbol)
        zf.writestr("sheet/page.esch2", "\n".join(
            _jlc_line({"type": kind, "id": rid}, body) for kind, rid, body in records
        ))
    nl = extract_project_pinout(archive.getvalue(), filename="early.epro2")
    dp = next(n for n in nl.nets if n.net == "DP")
    assert {ep.token() for ep in dp.pins} == {"U3.10"}
    nc = {p.pin_number for p in nl.unconnected_pins if p.reason == "nc_mark"}
    assert "11" in nc and "12" not in nc
