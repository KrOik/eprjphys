import json

from eprjphys.adapters import load_kicad_board
from eprjphys.core.intent import PowerIntent
from eprjphys.core.interface_profiles import match_interface_profile, parse_net_class
from eprjphys.core.readiness import evaluate_board_readiness
from eprjphys.report.board_diff import compute_board_diff


def test_kicad_variant_sidecar_and_waivers(tmp_path):
    path = tmp_path / "board.kicad_pcb"
    path.write_text("""(kicad_pcb
       (layers (0 "F.Cu" signal) (31 "B.Cu" signal))
       (net 1 "USB_DP") (net 2 "USB_DM") (net 3 "CLK")
       (footprint "C_0402" (layer "F.Cu") (property "Reference" "C1")
        (property "Value" "4.7uF X7R") (property "MPN" "demo") (attr smd dnp)
        (variant (name "full") (dnp no) (field (name "Value") (value "10uF X5R")))))""")
    path.with_suffix(".kicad_pro").write_text(
        json.dumps(
            dict(
                net_settings=dict(
                    classes=[dict(name="USB2_90Z_Diff")],
                    netclass_assignments={"USB_DP": ["USB2_90Z_Diff"]},
                    netclass_patterns=[dict(pattern="USB_D?", netclass="USB2_90Z_Diff")],
                )
            )
        )
    )
    base = load_kicad_board(path)
    assert base.components[0].dnp and base.components[0].attributes["MPN"] == "demo"
    b = load_kicad_board(path, variant="full")
    assert b.net_classes[0].target_zdiff_ohm == 90
    assert b.net_classes[0].nets == ("USB_DM", "USB_DP")
    assert not b.components[0].dnp and b.components[0].value == "10uF X5R"
    intent = PowerIntent(
        dismissed_items={
            "impedance.target_ohm:CLK": "low frequency",
            "power.rated_voltage_v:C1": "invalid waiver",
        }
    )
    result = evaluate_board_readiness(b, intent)
    assert any(i["subject"] == "C1" for i in result["items"])
    assert [i["subject"] for i in result["dismissed"]] == ["CLK"]
    assert result == evaluate_board_readiness(b, intent)


def test_profiles_and_ci_polarity():
    assert parse_net_class("SE50", []).target_z0_ohm == 50
    assert parse_net_class("Diff_100", []).target_zdiff_ohm == 100
    assert match_interface_profile("PCIE_GEN4_RX").nyquist_hz == 8e9
    report = compute_board_diff({"min_lane_eye_height_mv": 210}, {"min_lane_eye_height_mv": 180})
    assert report.summary_deltas[-1].status == "regressed"
