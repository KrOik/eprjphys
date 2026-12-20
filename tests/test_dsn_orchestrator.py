"""Unit tests for Specctra DSN/SES orchestration and span-scoped multi-protocol length matching."""

from __future__ import annotations

import math
import subprocess
from pathlib import Path

import pytest

from eprjphys.core.ir import (
    BoardDesignRules,
    BoardGeometry,
    BoardOutline,
    NetInfo,
    StackupLayer,
    TraceSegment,
)
from eprjphys.patching.dsn_orchestrator import (
    VIRTUAL_ANCHOR_PREFIX,
    compile_controlled_dsn,
    discover_freerouting_bin,
    format_sexpr,
    parse_ses_to_patches,
    parse_sexpr,
    run_freerouting_cli,
)
from eprjphys.patching.meander_planner import MeanderConfig, plan_meander
from eprjphys.patching.models import PatchKind
from eprjphys.patching.virtual_apply import apply_patches_to_geometry

_SAMPLE_DSN = """\
(pcb "demo_board.dsn"
  (parser
    (string_quote ")
    (space_in_quoted_tokens on)
    (host_cad "EasyEDA Pro")
  )
  (resolution um 10)
  (unit um)
  (structure
    (layer TopLayer (type signal))
    (layer BottomLayer (type signal))
    (boundary (path pcb 0 0 0 500000 0 500000 300000 0 300000 0 0))
  )
  (placement
    (component "QFN48" (place U1 100000 100000 front 0))
    (component "HDR4" (place J1 300000 100000 front 0))
    (component "HDR4" (place J2 300000 200000 front 0))
  )
  (library
    (image "QFN48" (pin "SMD1" 1 0 0))
    (padstack "SMD1" (shape (circle TopLayer 4000)) (attach off))
  )
  (network
    (net USB_DP (pins J1-1 D1-6 D1-1 U1-10))
    (net USB_DM (pins J1-2 D1-4 D1-3 U1-11))
    (net GND (pins J1-3 U1-12))
    (net SWDIO (pins U1-5 J1-4 J2-4))
    (net UART_TX (pins U1-6 J1-5))
    (class default USB_DP USB_DM GND SWDIO UART_TX
      (rule (width 2000) (clearance 1500))
    )
  )
  (wiring)
)
"""


def _make_board(traces: list[TraceSegment], nets: list[str]) -> BoardGeometry:
    stackup = [
        StackupLayer("TopLayer", 0, "copper", 0.035e-3),
        StackupLayer("Prepreg1", 1, "dielectric", 0.12e-3, "FR4", permittivity=4.2),
        StackupLayer("Inner1", 2, "copper", 0.035e-3),
        StackupLayer("Core", 3, "dielectric", 1.2e-3, "FR4", permittivity=4.4),
        StackupLayer("Inner2", 4, "copper", 0.035e-3),
        StackupLayer("Prepreg2", 5, "dielectric", 0.12e-3, "FR4", permittivity=4.2),
        StackupLayer("BottomLayer", 6, "copper", 0.035e-3),
    ]
    return BoardGeometry(
        name="span_meander_board",
        stackup=stackup,
        nets={n: NetInfo(n, is_high_speed=True) for n in nets},
        traces=traces,
        outline=BoardOutline(((0.0, 0.0), (60.0, 0.0), (60.0, 40.0), (0.0, 40.0))),
        design_rules=BoardDesignRules(
            min_clearance_mm=0.15,
            hole_clearance_mm=0.2,
            min_trace_width_mm=0.12,
        ),
    )


def _net_len(
    board: BoardGeometry, net: str, bbox: tuple[float, float, float, float] | None = None
) -> float:
    total = 0.0
    for tr in board.traces:
        if tr.net != net:
            continue
        if bbox is not None:
            mx = 0.5 * (tr.start_mm[0] + tr.end_mm[0])
            my = 0.5 * (tr.start_mm[1] + tr.end_mm[1])
            if not (
                bbox[0] - 1e-3 <= mx <= bbox[2] + 1e-3 and bbox[1] - 1e-3 <= my <= bbox[3] + 1e-3
            ):
                continue
        total += math.hypot(tr.end_mm[0] - tr.start_mm[0], tr.end_mm[1] - tr.start_mm[1])
    return total


# ---------------------------------------------------------------------------
# Specctra S-Expression & DSN Compiler Tests
# ---------------------------------------------------------------------------
def test_sexpr_roundtrip_with_quoted_strings_and_errors() -> None:
    expr = parse_sexpr('(pcb "My Board" (resolution um 10) (net "NET A" (pins U1-1 "J1-2")))')
    formatted = format_sexpr(expr[0])
    reparsed = parse_sexpr(formatted)
    assert reparsed == expr

    with pytest.raises(ValueError, match="Unclosed"):
        parse_sexpr("(pcb (resolution um 10)")
    with pytest.raises(ValueError, match="Unexpected closing"):
        parse_sexpr("(pcb))")
    with pytest.raises(ValueError, match="Unterminated quoted"):
        parse_sexpr('(pcb "unterminated)')


def test_compile_controlled_dsn_locks_copper_excludes_esd_and_gnd_and_splits_anchors() -> None:
    res = compile_controlled_dsn(
        _SAMPLE_DSN,
        locked_tracks=[
            {
                "net": "USB_DP",
                "layer": "TopLayer",
                "width_mm": 0.2,
                "lines_mm": [[10.0, 10.0, 20.0, 10.0], [20.0, 10.0, 25.0, 12.0]],
            }
        ],
        locked_vias=[{"net": "USB_DP", "x_mm": 20.0, "y_mm": 10.0, "drill_mm": 0.3, "pad_mm": 0.6}],
        exclude_nets=("USB_DP", "USB_DM"),
        virtual_anchors=[
            {
                "node_id": "junc_swd",
                "x_mm": 20.0,
                "y_mm": 15.0,
                "layer": "TopLayer",
                "kind": "junction",
            }
        ],
        split_spans=[
            {
                "parent_net": "SWDIO",
                "span_id": "swd_trunk",
                "role": "trunk",
                "pins": ["U1-5", "junc_swd"],
                "width_mm": 0.18,
                "clearance_mm": 0.2,
            },
            {
                "parent_net": "SWDIO",
                "span_id": "swd_branch_a",
                "role": "branch",
                "pins": ["junc_swd", "J1-4"],
                "width_mm": 0.15,
                "clearance_mm": 0.15,
            },
            {
                "parent_net": "SWDIO",
                "span_id": "swd_branch_b",
                "role": "branch",
                "pins": ["junc_swd", "J2-4"],
                "width_mm": 0.15,
                "clearance_mm": 0.15,
            },
        ],
        exclude_gnd=True,
    )

    assert res.locked_track_count == 2
    assert res.locked_via_count == 1
    assert set(res.excluded_nets) == {"GND", "USB_DM", "USB_DP"}
    assert res.virtual_pad_ids == (f"{VIRTUAL_ANCHOR_PREFIX}junc_swd",)
    assert set(res.split_net_map.keys()) == {"SWDIO__trunk", "SWDIO__branch_1", "SWDIO__branch_2"}
    assert res.split_net_map["SWDIO__trunk"]["parent_net"] == "SWDIO"
    assert res.resolution_unit == "um"
    assert res.resolution_multiplier == 10.0

    # Reparse compiled DSN to verify structural correctness!
    parsed = parse_sexpr(res.dsn_text)
    pcb = parsed[0]
    assert pcb[0] == "pcb"

    # 1. Verify (network ...) stripped USB_DP, USB_DM, GND, and parent SWDIO,
    #    kept UART_TX, and added sub-nets + classes.
    network = next(n for n in pcb[1:] if isinstance(n, list) and n[0] == "network")
    net_names = [n[1] for n in network[1:] if isinstance(n, list) and n[0] == "net"]
    assert "USB_DP" not in net_names
    assert "USB_DM" not in net_names
    assert "GND" not in net_names
    assert "SWDIO" not in net_names
    assert "UART_TX" in net_names
    assert "SWDIO__trunk" in net_names
    assert "SWDIO__branch_1" in net_names
    assert "SWDIO__branch_2" in net_names

    # Verify per-span netclass rules were emitted in DSN units (0.18 mm = 1800, 0.2 mm = 2000).
    classes = [n for n in network[1:] if isinstance(n, list) and n[0] == "class"]
    trunk_cls = next(c for c in classes if c[1] == "__eprj_cls_SWDIO__trunk")
    assert "SWDIO__trunk" in trunk_cls
    assert ["rule", ["width", "1800"], ["clearance", "2000"]] in trunk_cls

    # Verify virtual anchor pin ref normalized to __eprj_anchor_junc_swd-1.
    trunk_net = next(
        n for n in network[1:] if isinstance(n, list) and n[0] == "net" and n[1] == "SWDIO__trunk"
    )
    assert ["pins", "U1-5", "__eprj_anchor_junc_swd-1"] in trunk_net

    # 2. Verify (placement ...) and (library ...) contain the zero-drill virtual anchor pad.
    placement = next(n for n in pcb[1:] if isinstance(n, list) and n[0] == "placement")
    assert any(
        isinstance(comp, list)
        and comp[0] == "component"
        and any(
            isinstance(p, list) and p[0] == "place" and p[1] == "__eprj_anchor_junc_swd"
            for p in comp[2:]
        )
        for comp in placement[1:]
    )

    # 3. Verify (wiring ...) contains locked tracks & via with (protect fixed).
    wiring = next(n for n in pcb[1:] if isinstance(n, list) and n[0] == "wiring")
    wires = [w for w in wiring[1:] if isinstance(w, list) and w[0] == "wire"]
    vias = [v for v in wiring[1:] if isinstance(v, list) and v[0] == "via"]
    assert len(wires) == 2
    assert len(vias) == 1
    assert all(["protect", "fixed"] in w and ["type", "protect"] in w for w in wires)
    assert ["protect", "fixed"] in vias[0] and ["type", "protect"] in vias[0]

    # 4. Compact dict check (zero gateway_ops).
    compact = res.to_compact_dict()
    assert "gateway_ops" not in compact
    assert compact["locked_track_count"] == 2


def test_compile_controlled_dsn_respects_exclude_gnd_false() -> None:
    res = compile_controlled_dsn(_SAMPLE_DSN, exclude_nets=("USB_DP",), exclude_gnd=False)
    assert "GND" not in res.excluded_nets
    parsed = parse_sexpr(res.dsn_text)
    network = next(n for n in parsed[0][1:] if isinstance(n, list) and n[0] == "network")
    net_names = [n[1] for n in network[1:] if isinstance(n, list) and n[0] == "net"]
    assert "GND" in net_names
    assert "USB_DP" not in net_names


# ---------------------------------------------------------------------------
# Specctra SES Importer -> Canonical ROUTE_ANCHOR_SPAN AdditivePatch Tests
# ---------------------------------------------------------------------------
def test_parse_ses_to_patches_merges_split_nets_strips_virtual_pads_and_converts_mm() -> None:
    sample_ses = """\
(session "demo_board.ses"
  (base_design "demo_board.dsn")
  (placement
    (resolution um 10)
    (component "__eprj_anchor_img_TopLayer_150"
      (place __eprj_anchor_junc_swd 200000 150000 front 0)
    )
    (component "QFN48"
      (place U1 100000 100000 front 0)
    )
  )
  (routes
    (resolution um 10)
    (library_out
      (padstack "Via0"
        (shape (circle TopLayer 6000 0 0))
        (shape (circle BottomLayer 6000 0 0))
        (attach off)
      )
    )
    (network_out
      (net SWDIO__trunk
        (wire (path TopLayer 1800 100000 100000 150000 150000 200000 150000))
      )
      (net SWDIO__branch_1
        (wire (path TopLayer 1500 200000 150000 300000 100000))
      )
      (net SWDIO__branch_2
        (wire (path BottomLayer 1500 200000 150000 300000 200000))
        (via Via0 200000 150000)
      )
      (net UART_TX
        (wire (path TopLayer 2000 100000 110000 300000 110000))
      )
    )
  )
)
"""
    split_map = {
        "SWDIO__trunk": {"parent_net": "SWDIO", "span_id": "swd_trunk", "role": "trunk"},
        "SWDIO__branch_1": {"parent_net": "SWDIO", "span_id": "swd_branch_a", "role": "branch"},
        "SWDIO__branch_2": {"parent_net": "SWDIO", "span_id": "swd_branch_b", "role": "branch"},
    }
    imported = parse_ses_to_patches(
        sample_ses,
        split_net_map=split_map,
        virtual_pad_ids=("__eprj_anchor_junc_swd",),
        lock=False,
    )

    assert imported.merged_nets == ("SWDIO", "UART_TX")
    assert imported.stripped_virtual_pads == ("__eprj_anchor_junc_swd",)
    assert imported.track_segment_count == 5  # 2 from trunk + 1 branch_1 + 1 branch_2 + 1 UART_TX
    assert imported.via_count == 1
    assert len(imported.patches) == 2

    swd_patch = next(p for p in imported.patches if p.net == "SWDIO")
    assert swd_patch.kind == PatchKind.ROUTE_ANCHOR_SPAN
    assert swd_patch.params["lock"] is False
    assert swd_patch.params["replace_existing_span"] is False
    assert len(swd_patch.params["vias_mm"]) == 1
    via = swd_patch.params["vias_mm"][0]
    assert via["net"] == "SWDIO"
    assert via["x_mm"] == pytest.approx(20.0, abs=1e-4)
    assert via["y_mm"] == pytest.approx(15.0, abs=1e-4)
    assert via["pad_mm"] == pytest.approx(0.6, abs=1e-4)

    # Verify mm conversion of trunk polyline (10,10 -> 15,15 -> 20,15)
    top_18 = next(
        t
        for t in swd_patch.params["tracks_mm"]
        if t["layer"] == "TopLayer" and t["width_mm"] == pytest.approx(0.18, abs=1e-4)
    )
    assert top_18["lines_mm"] == [[10.0, 10.0, 15.0, 15.0], [15.0, 15.0, 20.0, 15.0]]

    # Lossless compact serialization and zero gateway_ops
    compact = imported.to_compact_dict()
    assert "gateway_ops" not in compact
    assert all(p["kind"] == "route_anchor_span" for p in compact["patches"])


def test_parse_ses_mil_units_conversion() -> None:
    mil_ses = """\
(session "mil_board.ses"
  (routes
    (resolution mil 100)
    (network_out
      (net SPI_SCK
        (wire (path TopLayer 1000 10000 20000 110000 20000))
      )
    )
  )
)
"""
    imported = parse_ses_to_patches(mil_ses, lock=True)
    assert len(imported.patches) == 1
    p = imported.patches[0]
    assert p.params["lock"] is True
    tr = p.params["tracks_mm"][0]
    # 1000/100=10 mil=0.254 mm; 10000/100=100 mil=2.54 mm; 110000/100=1100 mil=27.94 mm
    assert tr["width_mm"] == pytest.approx(0.254, abs=1e-4)
    assert tr["lines_mm"][0] == [
        pytest.approx(2.54, abs=1e-4),
        pytest.approx(5.08, abs=1e-4),
        pytest.approx(27.94, abs=1e-4),
        pytest.approx(5.08, abs=1e-4),
    ]


# ---------------------------------------------------------------------------
# FreeRouting CLI Discovery & Execution Tests
# ---------------------------------------------------------------------------
def test_discover_and_run_freerouting_cli(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    fake_bin = tmp_path / "freerouting.exe"
    fake_bin.write_text("stub", encoding="utf-8")
    assert discover_freerouting_bin(fake_bin) == [str(fake_bin)]

    # Missing binary returns clean failure result without raising.
    monkeypatch.delenv("FREEROUTING_BIN", raising=False)
    monkeypatch.delenv("FREEROUTING_JAR", raising=False)
    monkeypatch.setattr("eprjphys.patching.dsn_orchestrator.shutil.which", lambda _: None)
    missing = run_freerouting_cli(
        tmp_path / "in.dsn", tmp_path / "out.ses", freerouting_bin=tmp_path / "nope.exe"
    )
    assert missing.ok is False
    assert missing.returncode == -1
    assert missing.error is not None

    # Mocked successful execution creating ses_path.
    dsn_file = tmp_path / "board.dsn"
    ses_file = tmp_path / "board.ses"
    dsn_file.write_text("(pcb test)", encoding="utf-8")

    def _fake_run(cmd: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        ses_file.write_text(
            "(session test (routes (resolution um 10) (network_out)))", encoding="utf-8"
        )
        return subprocess.CompletedProcess(cmd, 0, stdout="routed ok", stderr="")

    monkeypatch.setattr("eprjphys.patching.dsn_orchestrator.subprocess.run", _fake_run)
    ok_res = run_freerouting_cli(dsn_file, ses_file, freerouting_bin=[str(fake_bin)], max_passes=12)
    assert ok_res.ok is True
    assert ok_res.returncode == 0
    assert "-mp" in ok_res.command and "12" in ok_res.command

    # Mocked timeout handling.
    def _fake_timeout(cmd: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        raise subprocess.TimeoutExpired(cmd=cmd, timeout=5)

    monkeypatch.setattr("eprjphys.patching.dsn_orchestrator.subprocess.run", _fake_timeout)
    to_res = run_freerouting_cli(dsn_file, ses_file, freerouting_bin=[str(fake_bin)], timeout_s=5)
    assert to_res.ok is False
    assert "timed out" in (to_res.error or "").lower()


# ---------------------------------------------------------------------------
# Span-Scoped & Multi-Protocol Length Matching Tests (`meander_planner.py`)
# ---------------------------------------------------------------------------
def test_path_cumulative_measures_full_path_but_tunes_only_allowed_trunk_span() -> None:
    """ESD entry branch (`tune_allowed=False`) has 1.8 mm skew, trunk (`tune_allowed=True`) equal:
    `path_cumulative` must measure full 1.8 mm end-to-end skew and place the bump ONLY in the trunk!
    """
    traces = [
        # Span 1: Connector -> ESD entry branch (x=4..14, tune_allowed=False): 1.8mm skew!
        TraceSegment("USB_DP", "TopLayer", (4.0, 10.0), (12.2, 10.0), 0.2),
        TraceSegment("USB_DM", "TopLayer", (4.0, 10.4), (14.0, 10.4), 0.2),
        # Span 2: ESD -> MCU main trunk (x=16..36, tune_allowed=True): both 20.0mm
        TraceSegment("USB_DP", "TopLayer", (16.0, 10.0), (36.0, 10.0), 0.2),
        TraceSegment("USB_DM", "TopLayer", (16.0, 10.4), (36.0, 10.4), 0.2),
    ]
    board = _make_board(traces, ["USB_DP", "USB_DM"])
    ledgers = (
        {
            "span_id": "esd_entry",
            "role": "branch",
            "nets": ["USB_DP", "USB_DM"],
            "bbox_mm": [3.5, 9.5, 14.5, 11.0],
            "tune_allowed": False,
        },
        {
            "span_id": "main_trunk",
            "role": "trunk",
            "nets": ["USB_DP", "USB_DM"],
            "bbox_mm": [15.5, 9.5, 36.5, 11.0],
            "tune_allowed": True,
        },
    )

    plan = plan_meander(
        board,
        MeanderConfig(
            nets=("USB_DP", "USB_DM"),
            match_scope="path_cumulative",
            span_ledgers=ledgers,
            target_skew_ps=0.0,
        ),
    )
    assert plan.status == "planned"
    assert abs(plan.achieved_delta_mm - 1.8) < 0.03
    assert len(plan.edits) == 1
    # Edited segment MUST be the main_trunk segment (index 2, x=16..36), NEVER index 0 (esd_entry)!
    assert plan.edits[0].segment_index == 2
    assert 15.5 <= plan.edits[0].meander_center_mm[0] <= 36.5

    patched, summary = apply_patches_to_geometry(board, plan.patches)
    assert summary.skipped_patches == ()
    assert abs(_net_len(patched, "USB_DP") - _net_len(patched, "USB_DM")) < 0.04


def test_per_span_independent_trunk_and_sibling_branch_ddr_matching() -> None:
    """`per_span` independently equalizes PCIe/USB3 diff trunk and DDR sibling branch spans."""
    traces = [
        # Trunk span (x=4..26, y=8..10): PCIe TX0 diff pair with 1.6 mm mismatch
        TraceSegment("PCIE_TX0_P", "TopLayer", (4.0, 8.0), (24.4, 8.0), 0.18),
        TraceSegment("PCIE_TX0_N", "TopLayer", (4.0, 8.4), (26.0, 8.4), 0.18),
        # Locked fanout span (tune_allowed=False) that must NEVER be touched
        TraceSegment("PCIE_TX0_P", "TopLayer", (2.0, 8.0), (4.0, 8.0), 0.18),
        TraceSegment("PCIE_TX0_N", "TopLayer", (2.0, 8.4), (4.0, 8.4), 0.18),
        # Sibling DDR branch spans sharing group_id="ddr_byte0" (well separated in Y):
        # DDR_DQ0 branch: 18.0 mm; DDR_DQ1 branch: 19.5 mm; DDR_DQS branch: 20.0 mm
        TraceSegment("DDR_DQ0", "TopLayer", (10.0, 18.0), (28.0, 18.0), 0.15),
        TraceSegment("DDR_DQ1", "TopLayer", (10.0, 24.0), (29.5, 24.0), 0.15),
        TraceSegment("DDR_DQS", "TopLayer", (10.0, 30.0), (30.0, 30.0), 0.15),
    ]
    board = _make_board(traces, ["PCIE_TX0_P", "PCIE_TX0_N", "DDR_DQ0", "DDR_DQ1", "DDR_DQS"])
    ledgers = (
        {
            "span_id": "pcie_fanout",
            "role": "fanout",
            "nets": ["PCIE_TX0_P", "PCIE_TX0_N"],
            "bbox_mm": [1.5, 7.5, 4.1, 9.0],
            "tune_allowed": False,
        },
        {
            "span_id": "pcie_trunk",
            "role": "trunk",
            "nets": ["PCIE_TX0_P", "PCIE_TX0_N"],
            "bbox_mm": [4.0, 7.5, 26.5, 9.0],
            "tune_allowed": True,
        },
        {
            "span_id": "ddr_br_dq0",
            "role": "branch",
            "group_id": "ddr_byte0",
            "nets": ["DDR_DQ0"],
            "bbox_mm": [9.5, 17.5, 31.0, 18.5],
            "tune_allowed": True,
        },
        {
            "span_id": "ddr_br_dq1",
            "role": "branch",
            "group_id": "ddr_byte0",
            "nets": ["DDR_DQ1"],
            "bbox_mm": [9.5, 23.5, 31.0, 24.5],
            "tune_allowed": True,
        },
        {
            "span_id": "ddr_br_dqs",
            "role": "branch",
            "group_id": "ddr_byte0",
            "nets": ["DDR_DQS"],
            "bbox_mm": [9.5, 29.5, 31.0, 30.5],
            "tune_allowed": True,
        },
    )

    plan = plan_meander(
        board,
        MeanderConfig(
            match_scope="per_span",
            span_ledgers=ledgers,
            target_skew_ps=0.0,
        ),
    )
    assert plan.status == "planned"
    assert plan.match_scope == "per_span"
    assert len(plan.span_results) == 2  # pcie_trunk + ddr_byte0 sibling group
    assert all(sr["status"] == "planned" for sr in plan.span_results)

    patched, summary = apply_patches_to_geometry(board, plan.patches)
    assert summary.skipped_patches == ()

    # PCIe trunk equalized to 26.0 mm (plus untouched 2.0 mm fanout = 28.0 mm total)
    assert abs(_net_len(patched, "PCIE_TX0_P") - _net_len(patched, "PCIE_TX0_N")) < 0.04
    # DDR sibling branches all equalized to 20.0 mm
    assert abs(_net_len(patched, "DDR_DQ0") - 20.0) < 0.04
    assert abs(_net_len(patched, "DDR_DQ1") - 20.0) < 0.04
    assert abs(_net_len(patched, "DDR_DQS") - 20.0) < 0.04


def test_bus_group_path_cumulative_qspi_matching() -> None:
    """Multi-net QSPI bus group equalizes all 4 nets end-to-end inside `allowed_span_bboxes_mm`."""
    traces = [
        TraceSegment("QSPI_CLK", "TopLayer", (5.0, 8.0), (30.0, 8.0), 0.15),  # 25.0 mm (longest)
        TraceSegment("QSPI_D0", "TopLayer", (5.0, 14.0), (28.5, 14.0), 0.15),  # 23.5 mm (+1.5 mm)
        TraceSegment("QSPI_D1", "TopLayer", (5.0, 20.0), (28.0, 20.0), 0.15),  # 23.0 mm (+2.0 mm)
        TraceSegment("QSPI_D2", "TopLayer", (5.0, 26.0), (29.0, 26.0), 0.15),  # 24.0 mm (+1.0 mm)
    ]
    board = _make_board(traces, ["QSPI_CLK", "QSPI_D0", "QSPI_D1", "QSPI_D2"])
    plan = plan_meander(
        board,
        MeanderConfig(
            nets=("QSPI_CLK", "QSPI_D0", "QSPI_D1", "QSPI_D2"),
            mode="bus_group",
            match_scope="path_cumulative",
            allowed_span_bboxes_mm=((4.5, 7.0, 31.0, 27.0),),
            target_skew_ps=0.0,
        ),
    )
    assert plan.status == "planned"
    assert len(plan.edits) == 3
    assert plan.after_delta_mm < 0.04

    patched, summary = apply_patches_to_geometry(board, plan.patches)
    assert summary.skipped_patches == ()
    for net in ("QSPI_CLK", "QSPI_D0", "QSPI_D1", "QSPI_D2"):
        assert abs(_net_len(patched, net) - 25.0) < 0.04
