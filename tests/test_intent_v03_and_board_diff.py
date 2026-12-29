"""v0.3 real-board power-intent accuracy fixes and multi-revision board diff engine."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from eprjphys.core.intent import (
    _guess_voltage_from_net_name,
    _source_sort_key,
    draft_power_intent_from_board,
    draft_power_intent_from_netlist,
    dump_power_intent,
)
from eprjphys.core.ir import BoardGeometry, Pad
from eprjphys.core.payload import dumps_canonical
from eprjphys.report import (
    BoardDiffReport,
    MetricDelta,
    RailDiffEntry,
    compute_board_diff,
    render_board_diff_markdown,
)

# ---------------------------------------------------------------------------
# 1. Voltage inference
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("net", "expected"),
    [
        ("VBUS", 5.0),
        ("VBUS_IN", 5.0),
        ("VBUS_OUT", 5.0),
        ("VBUS_DS1", 5.0),
        ("USB_VBUS", 5.0),
        ("VBUS_20V", 20.0),
        ("VBUS_5V", 5.0),
        ("VBAT", 3.7),
        ("V_BAT", 3.7),
        ("BATT", 3.7),
        ("VBAT_12V", 12.0),
        ("VCC_IO", 3.3),
        ("VDDIO", 3.3),
        ("VDD_IO", 3.3),
        ("VDDIO_1V8", 1.8),
        ("3V3", 3.3),
        ("+5.0V", 5.0),
        ("12V", 12.0),
        ("1V1", 1.1),
        ("VDD_CPU_L", None),
        ("VDD_CPU_BIG1_S0", None),
    ],
)
def test_guess_voltage_named_rails_and_numeric_precedence(net: str, expected: float | None) -> None:
    assert _guess_voltage_from_net_name(net) == expected


def test_vbus_rail_drafts_at_5v_not_3v3_fallback() -> None:
    intent = draft_power_intent_from_netlist(
        {"GND": ["U1", "USB2"], "VBUS_IN": ["USB2", "U1", "F1"]}
    )
    rail = intent.get_rail("VBUS_IN")
    assert rail is not None
    assert rail.nominal_voltage_v == 5.0


# ---------------------------------------------------------------------------
# 2. Source connector recognition
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "ref", ["J1", "CN2", "CON3", "P4", "USB1", "USB2", "FPC1", "DC1", "PWR1", "BAT1", "BT1", "XT1"]
)
def test_connector_refs_rank_zero(ref: str) -> None:
    assert _source_sort_key(ref)[0] == 0
    assert _source_sort_key(ref.lower())[0] == 0


def test_source_priority_tiers() -> None:
    assert _source_sort_key("L3")[0] == 1
    assert _source_sort_key("FB1")[0] == 1
    assert _source_sort_key("Q2")[0] == 1
    for ref in ("U5", "VR1", "REG2", "IC7"):
        assert _source_sort_key(ref)[0] == 2
    assert _source_sort_key("R1")[0] == 99


def test_usb_and_fpc_connectors_preferred_as_sources_over_ics() -> None:
    intent = draft_power_intent_from_netlist(
        {
            "GND": ["U1", "U2", "USB2", "C5"],
            "VBUS_IN": ["U2", "USB2", "U1", "C5"],
            "VSYS_5V": ["FPC1", "U3", "U4", "R7"],
        }
    )
    vbus = intent.get_rail("VBUS_IN")
    assert vbus is not None
    assert vbus.source_refs[0] == "USB2"
    assert "USB2" not in vbus.load_refs
    assert vbus.decoupling_cap_refs == ["C5"]

    vsys = intent.get_rail("VSYS_5V")
    assert vsys is not None
    assert vsys.source_refs[0] == "FPC1"
    assert "FPC1" not in vsys.load_refs


# ---------------------------------------------------------------------------
# 3. Decoupling / mechanical filtering
# ---------------------------------------------------------------------------


def test_caps_on_any_ground_and_mechanical_pads_excluded_from_loads() -> None:
    intent = draft_power_intent_from_netlist(
        {
            "GND": ["U1"],
            "AGND": ["C17"],
            "PGND": ["C18"],
            "1V1": [
                "L2",
                "U7",
                "R10",
                "C17",
                "C18",
                "C19",
                "C46",
                "PAD",
                "TP1",
                "MH1",
                "FID1",
                "H1",
            ],
        }
    )
    rail = intent.get_rail("1V1")
    assert rail is not None
    assert rail.nominal_voltage_v == 1.1
    assert rail.source_refs == ["L2", "U7"]
    assert rail.load_refs == ["R10"]
    # Grounded caps on AGND/PGND are recognised decoupling.
    assert set(rail.decoupling_cap_refs) == {"C17", "C18"}
    for bad in ("C17", "C18", "C19", "C46", "PAD", "TP1", "MH1", "FID1", "H1"):
        assert bad not in rail.load_refs
        assert bad not in rail.source_refs


def test_active_load_retained_when_passives_filtered() -> None:
    intent = draft_power_intent_from_netlist(
        {"GND": ["C1"], "VCC_3V3": ["J1", "U2", "C1", "C9", "TP3", "R4"]}
    )
    rail = intent.get_rail("VCC_3V3")
    assert rail is not None
    assert rail.source_refs == ["J1", "U2"]
    assert rail.load_refs == ["R4"]
    assert "No active DC load" not in rail.note


def test_fallback_note_when_only_caps_and_pads_remain() -> None:
    intent = draft_power_intent_from_netlist({"GND": ["U1"], "1V1": ["U1", "C17", "C19", "TP1"]})
    rail = intent.get_rail("1V1")
    assert rail is not None
    assert rail.source_refs == ["U1"]
    assert rail.load_refs == ["C17", "C19", "TP1"]
    assert "No active DC load ref found" in rail.note
    # Non-boilerplate note survives compaction so the rail stays diagnosable.
    assert "No active DC load" in rail.to_compact_dict()["note"]


def test_netlist_draft_keeps_devices_empty(tmp_path: Path) -> None:
    intent = draft_power_intent_from_netlist({"GND": ["U1", "C1"], "VBUS_IN": ["USB1", "U1", "C1"]})
    assert intent.devices == []
    out = tmp_path / "power-intent.yaml"
    dump_power_intent(intent, out)
    text = out.read_text(encoding="utf-8")
    assert "devices:" not in text
    assert "nominal_voltage_v: 5.0" in text


def test_board_draft_applies_filters() -> None:
    board = BoardGeometry(name="hub")
    pads = [
        ("USB2", "VBUS_IN"),
        ("U1", "VBUS_IN"),
        ("U3", "VBUS_IN"),
        ("C44", "VBUS_IN"),
        ("C44", "PGND"),
        ("C64", "VBUS_IN"),
        ("TP1", "VBUS_IN"),
        ("U1", "GND"),
    ]
    for idx, (ref, net) in enumerate(pads):
        board.pads.append(
            Pad(
                refdes=ref,
                pin=str(idx),
                net=net,
                layer="Top",
                x_mm=float(idx),
                y_mm=0.0,
                width_mm=0.5,
                height_mm=0.5,
            )
        )
    intent = draft_power_intent_from_board(board)
    rail = intent.get_rail("VBUS_IN")
    assert rail is not None
    assert rail.nominal_voltage_v == 5.0
    assert rail.source_refs[0] == "USB2"
    assert rail.decoupling_cap_refs == ["C44"]
    assert "C64" not in rail.load_refs
    assert "TP1" not in rail.load_refs
    assert rail.load_refs  # at least one active IC load
    assert all(not r.confirmed for r in intent.rails)


# ---------------------------------------------------------------------------
# 4. Board diff engine
# ---------------------------------------------------------------------------


def _rail(
    net: str,
    drop: float,
    *,
    temp: float | None = 40.0,
    ov: int = 0,
    health: str = "ok",
) -> dict[str, Any]:
    return {
        "net": net,
        "max_drop_mv": drop,
        "peak_temp_c": temp,
        "overloaded_vias_count": ov,
        "health_level": health,
    }


def _scan(name: str, *rails: dict[str, Any]) -> dict[str, Any]:
    return {"board_name": name, "scanned_count": len(rails), "rails": list(rails)}


def test_diff_unchanged_within_tolerance() -> None:
    before = _scan("revA", _rail("3V3", 10.0), _rail("1V1", 5.0))
    after = _scan("revB", _rail("3V3", 10.5), _rail("1V1", 5.2, temp=40.5))
    diff = compute_board_diff(before, after)
    assert isinstance(diff, BoardDiffReport)
    assert diff.verdict == "unchanged"
    assert not diff.regressed
    assert diff.unchanged_rails == 2
    assert diff.matched_rails == 2
    assert diff.before_board == "revA" and diff.after_board == "revB"
    assert diff.regression_reasons == []


def test_diff_improved() -> None:
    before = _scan("A", _rail("3V3", 30.0, ov=2, health="error"), _rail("1V1", 5.0))
    after = _scan("B", _rail("3V3", 12.0, ov=0, health="ok"), _rail("1V1", 5.0))
    diff = compute_board_diff(before, after)
    assert diff.verdict == "improved"
    assert not diff.regressed
    assert diff.improved_rails == 1
    assert diff.unchanged_rails == 1
    assert diff.rail_diffs[0].net == "3V3"
    assert diff.rail_diffs[0].status == "improved"
    assert diff.rail_diffs[0].delta_drop_mv == -18.0
    assert any("3V3" in h for h in diff.improvement_highlights)
    drop_metric = next(m for m in diff.summary_deltas if m.name == "worst_max_drop_mv")
    assert isinstance(drop_metric, MetricDelta)
    assert drop_metric.status == "improved"
    assert drop_metric.pct_change == -60.0


@pytest.mark.parametrize(
    ("after_rail", "reason_fragment"),
    [
        (_rail("3V3", 12.5), "IR drop"),
        (_rail("3V3", 10.0, health="warn"), "health ok -> warn"),
        (_rail("3V3", 10.0, ov=1), "overloaded vias 0 -> 1"),
        (_rail("3V3", 10.0, temp=45.0), "peak temp"),
    ],
)
def test_diff_regressed_triggers(after_rail: dict[str, Any], reason_fragment: str) -> None:
    diff = compute_board_diff(_scan("A", _rail("3V3", 10.0)), _scan("B", after_rail))
    assert diff.verdict == "regressed"
    assert diff.regressed
    assert diff.regressed_rails == 1
    assert diff.rail_diffs[0].status == "regressed"
    assert any(reason_fragment in r for r in diff.regression_reasons)


def test_health_critical_rank_worse_than_warn() -> None:
    diff = compute_board_diff(
        _scan("A", _rail("3V3", 10.0, health="warn")),
        _scan("B", _rail("3V3", 10.0, health="critical")),
    )
    assert diff.regressed
    assert "warn -> critical" in diff.rail_diffs[0].note


def test_diff_mixed_regression() -> None:
    before = _scan("A", _rail("3V3", 30.0), _rail("1V1", 5.0))
    after = _scan("B", _rail("3V3", 10.0), _rail("1V1", 9.0))
    diff = compute_board_diff(before, after)
    assert diff.verdict == "mixed_regression"
    assert diff.regressed
    assert diff.improved_rails == 1 and diff.regressed_rails == 1
    # Regressions are sorted first.
    assert diff.rail_diffs[0].net == "1V1"
    assert diff.rail_diffs[0].status == "regressed"


def test_diff_added_removed_rails() -> None:
    before = _scan("A", _rail("3V3", 10.0), _rail("VBUS_IN", 20.0))
    after = _scan("B", _rail("3V3", 10.0), _rail("1V8", 4.0))
    diff = compute_board_diff(before, after)
    assert diff.added_rails == 1
    assert diff.removed_rails == 1
    assert diff.matched_rails == 1
    by_net = {r.net: r for r in diff.rail_diffs}
    assert isinstance(by_net["1V8"], RailDiffEntry)
    assert by_net["1V8"].status == "added"
    assert by_net["1V8"].after_drop_mv == 4.0 and by_net["1V8"].before_drop_mv is None
    assert by_net["VBUS_IN"].status == "removed"
    assert by_net["VBUS_IN"].before_drop_mv == 20.0
    assert diff.verdict == "unchanged"
    assert diff.kendall_tau is None  # only one matched rail


def test_return_path_and_impedance_regressions() -> None:
    same = _scan("A", _rail("3V3", 10.0))
    diff_rp = compute_board_diff(same, same, before_return_crossings=1, after_return_crossings=3)
    assert diff_rp.verdict == "regressed"
    assert any("return-path crossings increased 1 -> 3" in r for r in diff_rp.regression_reasons)

    diff_z = compute_board_diff(
        same, same, before_impedance_violations=0, after_impedance_violations=2
    )
    assert diff_z.regressed
    assert any("impedance violations" in r for r in diff_z.regression_reasons)

    diff_fix = compute_board_diff(
        same,
        same,
        before_return_crossings=4,
        after_return_crossings=0,
        before_parse_warnings=2,
        after_parse_warnings=5,
    )
    assert diff_fix.verdict == "improved"
    assert not diff_fix.regressed  # parse warnings are informational only
    pw = next(m for m in diff_fix.summary_deltas if m.name == "parse_warnings")
    assert pw.delta == 3 and pw.status == "regressed"


def test_single_rail_analyze_dict_normalization() -> None:
    before = {
        "board_name": "revA",
        "target_net": "VBUS_IN",
        "max_ir_drop_mv": 25.0,
        "electro_thermal": {"peak_temp_c": 50.0},
        "via_check": {"overloaded_count": 1},
    }
    after = {
        "board_name": "revB",
        "target_net": "VBUS_IN",
        "max_ir_drop_mv": 15.0,
        "electro_thermal": {"peak_temp_c": 42.0},
        "via_check": {"passed": True},
    }
    diff = compute_board_diff(before, after, before_board_name="A.epro2")
    assert diff.before_board == "A.epro2"
    assert diff.after_board == "revB"
    assert diff.matched_rails == 1
    entry = diff.rail_diffs[0]
    assert entry.net == "VBUS_IN"
    assert entry.delta_drop_mv == -10.0
    assert entry.delta_temp_c == -8.0
    assert entry.before_overloaded_vias == 1 and entry.after_overloaded_vias is None
    assert diff.verdict == "improved"


def test_kendall_tau_values() -> None:
    before = _scan("A", _rail("A", 1.0), _rail("B", 2.0), _rail("C", 3.0), _rail("D", 4.0))
    same_order = _scan("B", _rail("A", 1.5), _rail("B", 2.5), _rail("C", 3.5), _rail("D", 4.5))
    reversed_order = _scan("B", _rail("A", 4.0), _rail("B", 3.0), _rail("C", 2.0), _rail("D", 1.0))
    one_swap = _scan("B", _rail("A", 2.0), _rail("B", 1.0), _rail("C", 3.0), _rail("D", 4.0))
    assert compute_board_diff(before, same_order).kendall_tau == 1.0
    assert compute_board_diff(before, reversed_order).kendall_tau == -1.0
    # 5 concordant, 1 discordant -> (5-1)/6
    assert compute_board_diff(before, one_swap).kendall_tau == pytest.approx(0.6667, abs=1e-4)


def test_compact_dict_is_deterministic_and_top_n() -> None:
    before = _scan("A", *(_rail(f"R{i}", float(i)) for i in range(6)))
    after = _scan("B", *(_rail(f"R{i}", float(i) * 3.0) for i in range(6)))
    diff = compute_board_diff(before, after)
    c1 = diff.to_compact_dict(top_n=3)
    c2 = compute_board_diff(before, after).to_compact_dict(top_n=3)
    assert dumps_canonical(c1) == dumps_canonical(c2)
    assert len(c1["rail_diffs"]) == 3
    assert c1["rail_diffs_omitted"] == 3
    assert c1["rail_diffs"][0]["net"] == "R5"  # largest regression first
    assert c1["verdict"] == "regressed"
    assert c1["regressed"] is True
    assert c1["counts"]["regressed"] == 5
    assert c1["kendall_tau"] == 1.0
    assert all(v is not None for v in c1["rail_diffs"][0].values())


def test_render_markdown() -> None:
    before = _scan("revA|x", _rail("3V3", 30.0), _rail("1V1", 5.0), _rail("OLD", 1.0))
    after = _scan("revB", _rail("3V3", 10.0), _rail("1V1", 9.0, ov=2, health="error"))
    diff = compute_board_diff(before, after, before_return_crossings=0, after_return_crossings=1)
    md = render_board_diff_markdown(diff)
    assert md.startswith("## Board Revision Diff: `revA\\|x` → `revB`")
    assert "**Verdict: MIXED (REGRESSION PRESENT)** — CI gate: FAIL" in md
    assert "### Summary Metrics" in md
    assert "### Per-Rail Deltas" in md
    assert "### Regression Reasons" in md
    assert "### Improvement Highlights" in md
    assert "http://" not in md and "https://" not in md
    rail_rows = [ln for ln in md.splitlines() if ln.startswith("| `")]
    assert rail_rows[0].startswith("| `1V1` | regressed")
    assert "ok → error" in rail_rows[0]
    assert "0 → 2" in rail_rows[0]
    assert "return-path crossings increased 0 -> 1" in md
    assert md.endswith("\n")

    md_short = render_board_diff_markdown(diff, max_rows=1)
    assert "_2 more rail(s) omitted._" in md_short

    clean = compute_board_diff(_scan("A", _rail("X", 1.0)), _scan("B", _rail("X", 1.0)))
    md_clean = render_board_diff_markdown(clean)
    assert "**Verdict: UNCHANGED** — CI gate: PASS" in md_clean
    assert "- None" in md_clean


def test_rejects_non_mapping() -> None:
    with pytest.raises(TypeError):
        compute_board_diff([], {})  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("net", "expected"),
    [
        ("VBUS_120V", None),
        ("VBAT_0V1", None),
        ("VBUS_0.2V", None),
        ("VDDIO_250V", None),
        ("VBUS_IN", 5.0),
        ("VBAT", 3.7),
        ("VBUS_20V", 20.0),
        ("VDDIO_1V8", 1.8),
    ],
)
def test_out_of_range_explicit_voltage_does_not_fall_back_to_named_rail(
    net: str, expected: float | None
) -> None:
    assert _guess_voltage_from_net_name(net) == expected
