"""Unit tests for the core OTA Knowledge-Pack Registry and all wired core modules."""

from __future__ import annotations

import pytest

from eprjphys.core.component_models import CapacitorModelSpec
from eprjphys.core.interface_profiles import match_interface_profile
from eprjphys.core.ir import Component
from eprjphys.core.layout_limits import DEFAULT_LAYOUT_LIMITS, LAYOUT_LIMITS, resolve_layout_limits
from eprjphys.core.net_classification import (
    classify_high_speed_net_name,
    guess_voltage_from_net_name,
    is_ground_like_net,
    is_non_high_speed_net,
    is_power_or_supply_net,
)
from eprjphys.core.ota_registry import (
    OTA_DOMAINS,
    OTA_SCHEMA_VERSION,
    OtaValidationError,
    apply_ota_pack,
    export_frontend_catalogs,
    get_active_ota_snapshot,
    get_ota_domain,
    ota_pack_scope,
    reset_ota_pack,
    rollback_ota_pack,
    validate_ota_pack,
)
from eprjphys.core.passive_fields import bias_factor, capacitor_fields
from eprjphys.core.pinout import PinRecord
from eprjphys.core.power_components import (
    converter_defaults,
    identify_converter,
    is_power_switch_part,
    output_voltage,
    parse_isolated_module_voltages,
    series_model,
)
from eprjphys.core.power_draft import _load, _load_prior
from eprjphys.core.stackup_presets import (
    _extract_prepreg_hint,
    get_stackup_preset,
    list_stackup_presets,
)
from eprjphys.core.thermal_packages import (
    get_package_template,
    list_package_templates,
    match_package_template,
)
from eprjphys.core.topology_parts import Part, _role, device_category


@pytest.fixture(autouse=True)
def _clean_ota_registry():
    reset_ota_pack()
    yield
    reset_ota_pack()


# ---------------------------------------------------------------------------
# 1. Registry lifecycle & fail-closed validation
# ---------------------------------------------------------------------------


def test_registry_lifecycle_apply_rollback_reset_and_scope():
    assert not get_active_ota_snapshot().is_active
    assert get_ota_domain("power_chips") == {}
    assert len(OTA_DOMAINS) == 10

    pack_v1 = {
        "schema_version": OTA_SCHEMA_VERSION,
        "pack_id": "prod-pack",
        "revision": "2026.01",
        "published_at": "2026-01-15T00:00:00Z",
        "domains": {
            "power_chips": {
                "chips": {"NOVA1000": {"vfb": 0.65, "fsw_hz": 1.5e6, "topology": "buck"}}
            }
        },
    }
    snap1 = apply_ota_pack(pack_v1, source="remote")
    assert snap1.is_active
    assert snap1.manifest.revision == "2026.01"
    assert snap1.manifest.domains_summary == {"power_chips": 1}
    assert len(snap1.sha256) == 64

    pack_v2 = {
        "schema_version": OTA_SCHEMA_VERSION,
        "pack_id": "prod-pack",
        "revision": "2026.02",
        "domains": {
            "power_chips": {
                "chips": {"NOVA2000": {"vfb": 0.8, "fsw_hz": 2.0e6, "topology": "boost"}}
            }
        },
    }
    snap2 = apply_ota_pack(pack_v2, source="remote")
    assert snap2.manifest.revision == "2026.02"
    assert "NOVA2000" in get_ota_domain("power_chips")["chips"]

    # Scoped override isolates current context without mutating global active pack
    scoped_pack = {
        "schema_version": OTA_SCHEMA_VERSION,
        "pack_id": "scoped-test",
        "revision": "scoped-1",
        "domains": {"numeric_rules": {"layout_limits": {"LAY_FEEDBACK_LENGTH": 1.5}}},
    }
    with ota_pack_scope(scoped_pack) as s:
        assert s.manifest.revision == "scoped-1"
        assert get_ota_domain("power_chips") == {}
        assert LAYOUT_LIMITS["LAY_FEEDBACK_LENGTH"].value == 1.5
    assert get_active_ota_snapshot().manifest.revision == "2026.02"
    assert (
        LAYOUT_LIMITS["LAY_FEEDBACK_LENGTH"].value
        == DEFAULT_LAYOUT_LIMITS["LAY_FEEDBACK_LENGTH"].value
    )

    # Rollback v2 -> v1 -> builtin
    rolled = rollback_ota_pack()
    assert rolled is not None and rolled.manifest.revision == "2026.01"
    rolled2 = rollback_ota_pack()
    assert rolled2 is not None and not rolled2.is_active
    assert rollback_ota_pack() is None


def test_validation_fails_closed():
    with pytest.raises(OtaValidationError, match="schema_version"):
        validate_ota_pack({"schema_version": 99, "domains": {}})

    with pytest.raises(OtaValidationError, match="Unknown OTA domain"):
        validate_ota_pack({"schema_version": 1, "domains": {"bogus_domain": {}}})

    with pytest.raises(OtaValidationError, match="invalid regex"):
        validate_ota_pack(
            {"schema_version": 1, "domains": {"power_chips": {"ldo_patterns": ["[unclosed"]}}}
        )

    with pytest.raises(OtaValidationError, match="finite"):
        validate_ota_pack(
            {
                "schema_version": 1,
                "domains": {
                    "power_chips": {"chips": {"BADCHIP": {"vfb": float("nan"), "topology": "buck"}}}
                },
            }
        )


def test_export_frontend_catalogs():
    pack = {
        "schema_version": 1,
        "pack_id": "fe-pack",
        "revision": "2026.05",
        "domains": {
            "topology_parts": {
                "frontend_block_rules": [
                    {
                        "pattern": "AI 加速",
                        "block_type": "chip",
                        "side": "center",
                        "role": "mcu_soc",
                    }
                ]
            },
            "interfaces_and_nets": {
                "interface_profiles": [
                    {
                        "name": "pcie6",
                        "standard": "PCIe 6.0",
                        "rate_gbps": 64.0,
                        "rise_ps": 8.0,
                        "zdiff_ohm": 85.0,
                        "pattern": "PCIE(?:GEN)?6",
                    }
                ]
            },
            "protection_and_audit": {
                "esd_catalog": [{"part": "OTA_TVS_99", "vrwm": 5.0, "cj_pf": 0.2}]
            },
            "numeric_rules": {
                "design_rules": {"ir_drop_warn_pct": 2.5},
                "layout_limits": {"LAY_PROTECTION_STUB": 0.8},
            },
        },
    }
    with ota_pack_scope(pack):
        fe = export_frontend_catalogs()
        assert fe["active"] is True
        assert fe["revision"] == "2026.05"
        assert fe["catalogs"]["topology_block_rules"][0]["block_type"] == "chip"
        assert fe["catalogs"]["channel_profiles"][0]["value"] == "pcie6"
        assert fe["catalogs"]["esd_catalog"][0]["part"] == "OTA_TVS_99"
        assert fe["catalogs"]["design_rules"]["ir_drop_warn_pct"] == 2.5
        assert fe["catalogs"]["layout_limits"]["LAY_PROTECTION_STUB"]["value"] == 0.8


# ---------------------------------------------------------------------------
# 2. power_components.py (`power_chips`)
# ---------------------------------------------------------------------------


def _make_part(
    ref: str, kind: str, model: str, pins: list[tuple[str, str, str]], device=None
) -> Part:
    pin_recs = tuple(
        PinRecord(designator=ref, pin_number=num, pin_name=name, net=net) for num, name, net in pins
    )
    return Part(
        ref=ref,
        kind=kind,
        pins=pin_recs,
        symbol=model,
        value=model,
        footprint="",
        placement=None,
        model=model,
        device=device or {},
    )


def test_power_components_ota_unseen_chip_and_rules():
    u_mod = _make_part(
        "U10",
        "power_converter",
        "ZETA9000",
        [("1", "VIN", "+12V"), ("2", "VOUT", "+3V3"), ("3", "FB", "FB_NET"), ("4", "GND", "GND")],
    )
    r_hi = _make_part("R1", "resistor", "31.25kΩ", [("1", "1", "+3V3"), ("2", "2", "FB_NET")])
    r_lo = _make_part("R2", "resistor", "10kΩ", [("1", "1", "FB_NET"), ("2", "2", "GND")])
    attached = {
        "FB_NET": [u_mod, r_hi, r_lo],
        "+12V": [u_mod],
        "+3V3": [u_mod, r_hi],
        "GND": [u_mod, r_lo],
    }

    # Before OTA: ZETA9000 is unknown, falls back to LDO or default 500kHz
    _, default_fsw = converter_defaults(u_mod)
    assert default_fsw == 500e3
    assert parse_isolated_module_voltages("B3618S-2W") is None

    sw_part = _make_part(
        "U20",
        "transceiver_ic",
        "HYPER_SW_880",
        [("1", "VIN", "+5V"), ("2", "VOUT", "V_LOAD"), ("3", "GND", "GND")],
    )
    assert not is_power_switch_part(sw_part)

    bead = _make_part("FB1", "inductor_bead", "BEAD", [("1", "1", "+5V"), ("2", "2", "+5V_F")])
    assert series_model(bead) == ("bead", 0.05, 2e-9)

    pack = {
        "schema_version": 1,
        "domains": {
            "power_chips": {
                "chips": {"ZETA9000": {"vfb": 0.8, "fsw_hz": 2.4e6, "topology": "buck"}},
                "integrated_inductor_modules": ["ZETA9000"],
                "power_switch_patterns": [r"HYPER_SW_\d+"],
                "isolated_voltage_codes": {"36": 36.0, "18": 18.0},
                "series_defaults": {"bead": {"dcr_ohm": 0.12, "esl_h": 3.5e-9}},
            }
        },
    }
    with ota_pack_scope(pack):
        stage = identify_converter(u_mod, attached, {"GND"})
        assert stage is not None and stage.kind == "buck"
        vout, conf, _ = output_voltage(u_mod, stage, attached)
        assert conf == "high" and pytest.approx(vout, rel=1e-3) == 3.3
        _, fsw = converter_defaults(u_mod)
        assert fsw == 2.4e6
        assert is_power_switch_part(sw_part)
        assert parse_isolated_module_voltages("B3618S-2W") == (36.0, 18.0)
        assert series_model(bead) == ("bead", 0.12, 3.5e-9)

    # Reverted cleanly
    assert not is_power_switch_part(sw_part)
    assert parse_isolated_module_voltages("B3618S-2W") is None


# ---------------------------------------------------------------------------
# 3. power_draft.py (`load_priors`)
# ---------------------------------------------------------------------------


def test_power_draft_ota_load_priors():
    npu = _make_part(
        "U5", "transceiver_ic", "HAILO8L_NPU", [("1", "VDD", "+0V8"), ("2", "GND", "GND")]
    )
    base_i, _ = _load_prior(npu, "+0V8")
    assert base_i == 0.01  # generic peripheral fallback

    pack = {
        "schema_version": 1,
        "domains": {
            "load_priors": {
                "category_patterns": {"ai_npu": [r"HAILO8\w*|KNERON"]},
                "current_priors_a": {"ai_npu": 1.8},
                "step_ratio": 0.75,
                "slew_ratio": 20.0,
            }
        },
    }
    with ota_pack_scope(pack):
        ota_i, reason = _load_prior(npu, "+0V8")
        assert ota_i == 1.8
        assert "ai_npu" in reason
        row, _, _ = _load(npu, "+0V8", "GND", 1)
        assert row["current_a"] == 1.8
        assert row["load_step"]["step_a"] == pytest.approx(1.35)
        assert row["load_step"]["slew_a_per_us"] == pytest.approx(27.0)

    assert _load_prior(npu, "+0V8")[0] == 0.01


# ---------------------------------------------------------------------------
# 4. topology_parts.py (`topology_parts`)
# ---------------------------------------------------------------------------


def test_topology_parts_ota_functions_and_prefixes():
    pins = (PinRecord("U99", "1", "VCC", "+3V3"), PinRecord("U99", "2", "GND", "GND"))
    part = Part(
        "U99", "transceiver_ic", pins, "AXELERA_NPU", "AXELERA_NPU", "BGA", None, "AXELERA_NPU", {}
    )
    assert device_category(part)[0] == "接口芯片"
    assert _role("OPT1", pins, "OPTICAL_MODULE") == "passive_hub"

    pack = {
        "schema_version": 1,
        "domains": {
            "topology_parts": {
                "functions": [[r"AXELERA_NPU", "AI 加速芯片"]],
                "connector_prefixes": ["OPT"],
            }
        },
    }
    with ota_pack_scope(pack):
        assert device_category(part) == ("AI 加速芯片", "model")
        assert _role("OPT1", pins, "OPTICAL_MODULE") == "connector"

    assert device_category(part)[0] == "接口芯片"


# ---------------------------------------------------------------------------
# 5. passive_fields.py & component_models.py (`passive_models`)
# ---------------------------------------------------------------------------


def test_passive_models_ota_catalog_package_and_dielectric():
    comp = Component(
        refdes="C99",
        component_id="c99",
        layer="TopLayer",
        x_mm=0.0,
        y_mm=0.0,
        footprint="",
        value="",
        attributes={"LCSC": "C999888"},
    )
    assert capacitor_fields(comp).nominal is None
    with pytest.raises(ValueError, match="Unknown capacitor dielectric"):
        CapacitorModelSpec(nominal_f=1e-6, rated_v=16, dielectric="X8R").derate(5.0, 25.0)

    pack = {
        "schema_version": 1,
        "domains": {
            "passive_models": {
                "mlcc_catalog": {
                    "C999888": {
                        "mpn": "OTA_MLCC_22U",
                        "nominal_f": 22e-6,
                        "rated_v": 25.0,
                        "dielectric": "X8R",
                        "tolerance_pct": 10.0,
                        "package": "0805",
                    }
                },
                "package_rl": {"0805": {"esl_nh": 0.62, "esr_ohm": 0.009, "bias_depth": 0.50}},
                "dielectrics": {
                    "X8R": {
                        "t_min_c": -55.0,
                        "t_max_c": 150.0,
                        "cold_ratio": 0.88,
                        "hot_ratio": 0.85,
                        "aging_pct_decade": 1.5,
                        "bias_scale": 0.85,
                    }
                },
            }
        },
    }
    with ota_pack_scope(pack):
        cf = capacitor_fields(comp)
        assert cf.nominal == pytest.approx(22e-6)
        assert cf.dielectric == "X8R"
        assert cf.evidence == "lcsc"
        mdl = cf.model(bias_v=5.0)
        assert mdl is not None and mdl["esl_h"] == pytest.approx(0.62e-9)
        assert bias_factor("X8R", "0805", 1.0) == pytest.approx(1.0 - 0.50 * 0.85)

        derated = CapacitorModelSpec(nominal_f=1e-6, rated_v=16, dielectric="X8R").derate(
            5.0, 140.0
        )
        assert derated["outside_rating"] is False
        assert derated["effective_f"] > 0


# ---------------------------------------------------------------------------
# 6. thermal_packages.py (`thermal_packages`)
# ---------------------------------------------------------------------------


def test_thermal_packages_ota_new_and_override():
    # TOLL-8 ships in the catalog. Use a synthetic family to exercise additions.
    custom_fp = "Vendor_TESTPOWER-8_9.9x11.7mm"
    base_toll = get_package_template("TOLL-8")
    with pytest.raises(KeyError):
        get_package_template("TESTPOWER-8")
    assert match_package_template(custom_fp) is None
    base_sot223 = get_package_template("SOT-223")

    pack = {
        "schema_version": 1,
        "domains": {
            "thermal_packages": {
                "templates": {
                    "TESTPOWER-8": {
                        "aliases": ["TESTLEADLESS-8", "PG-TESTLEADLESS-8"],
                        "theta_jb_c_per_w": 1.8,
                        "theta_jc_top_c_per_w": 18.0,
                        "theta_ja_ref_c_per_w": 35.0,
                        "body_size_mm": [9.9, 11.7],
                        "has_exposed_pad": True,
                        "epad_ratio": 0.65,
                        "default_tj_max_c": 175.0,
                    },
                    "SOT-223": {
                        "aliases": ["SOT223"],
                        "theta_jb_c_per_w": 12.5,
                        "theta_jc_top_c_per_w": 40.0,
                        "theta_ja_ref_c_per_w": 55.0,
                        "body_size_mm": [6.5, 3.5],
                        "has_exposed_pad": True,
                        "epad_ratio": 0.30,
                        "default_tj_max_c": 150.0,
                    },
                }
            }
        },
    }
    with ota_pack_scope(pack):
        added = get_package_template("PG-TESTLEADLESS-8")
        assert added.package_family == "TESTPOWER-8"
        assert added.theta_jb_c_per_w == 1.8
        assert match_package_template(custom_fp) == added
        assert match_package_template("Infineon_TOLL-8_9.9x11.7mm") == base_toll
        assert get_package_template("SOT-223").theta_jb_c_per_w == 12.5
        assert any(
            t.package_family == "TESTPOWER-8" for t in list_package_templates(has_exposed_pad=True)
        )

    assert match_package_template(custom_fp) is None
    assert get_package_template("SOT-223").theta_jb_c_per_w == base_sot223.theta_jb_c_per_w


# ---------------------------------------------------------------------------
# 7. interface_profiles.py & net_classification.py (`interfaces_and_nets`)
# ---------------------------------------------------------------------------


def test_interfaces_and_nets_ota():
    assert match_interface_profile(net="CXL3_TX0_P") is None
    assert guess_voltage_from_net_name("VSYS_POE") is None
    assert not is_ground_like_net("EARTH_SHIELD")
    assert not is_power_or_supply_net("POE_RAIL_A")
    assert not classify_high_speed_net_name("UCIE_LANE0")

    pack = {
        "schema_version": 1,
        "domains": {
            "interfaces_and_nets": {
                "interface_profiles": [
                    {
                        "name": "cxl3",
                        "standard": "CXL 3.0",
                        "rate_gbps": 64.0,
                        "rise_ps": 8.0,
                        "zdiff_ohm": 85.0,
                        "pattern": "CXL3",
                    }
                ],
                "rx_search": {"cxl3": [14.0, 8]},
                "named_rail_voltages": {r"VSYS_POE": 48.0},
                "net_patterns": {
                    "ground": [r"^EARTH_SHIELD$"],
                    "supply": [r"^POE_RAIL_"],
                    "fast": [r"UCIE_LANE"],
                    "debug_low_speed": [r"^TRACE_SWV$"],
                },
            }
        },
    }
    with ota_pack_scope(pack):
        prof = match_interface_profile(net="CXL3_TX0_P")
        assert (
            prof is not None
            and prof.name == "cxl3"
            and prof.equalization == "auto"
            and prof.dfe_taps == 8
        )
        assert guess_voltage_from_net_name("VSYS_POE") == 48.0
        assert is_ground_like_net("EARTH_SHIELD")
        assert is_power_or_supply_net("POE_RAIL_A")
        assert classify_high_speed_net_name("UCIE_LANE0")
        assert is_non_high_speed_net("TRACE_SWV")

    assert match_interface_profile(net="CXL3_TX0_P") is None
    assert guess_voltage_from_net_name("VSYS_POE") is None


# ---------------------------------------------------------------------------
# 8. stackup_presets.py (`stackup_presets`)
# ---------------------------------------------------------------------------


def test_stackup_presets_ota():
    with pytest.raises(KeyError):
        get_stackup_preset("RO4350B-4L-1.6")

    pack = {
        "schema_version": 1,
        "domains": {
            "stackup_presets": {
                "prepreg_specs": {
                    "RO4450F": {
                        "thickness_mm": 0.1016,
                        "er": 3.52,
                        "df": 0.004,
                        "aliases": ["4450F"],
                    }
                },
                "presets": [
                    {
                        "id": "RO4350B-4L-1.6",
                        "aliases": ["ROGERS-4L"],
                        "vendor": "Rogers",
                        "layer_count": 4,
                        "board_thickness_mm": 1.6,
                        "outer_copper_oz": 1.0,
                        "inner_copper_oz": 1.0,
                        "prepreg_family": "RO4450F",
                        "substrate_type": "Rogers",
                        "layers": [
                            {"name": "L1", "index": 0, "kind": "copper", "thickness_mm": 0.035},
                            {
                                "name": "D1",
                                "index": 1,
                                "kind": "dielectric",
                                "thickness_mm": 0.254,
                                "material": "RO4350B",
                                "permittivity": 3.48,
                                "loss_tangent": 0.0037,
                            },
                            {"name": "L2", "index": 2, "kind": "copper", "thickness_mm": 0.035},
                        ],
                    }
                ],
            }
        },
    }
    with ota_pack_scope(pack):
        preset = get_stackup_preset("rogers-4l")
        assert preset.id == "RO4350B-4L-1.6"
        assert preset.outer_prepreg_er == pytest.approx(3.48)
        assert any(p.id == "RO4350B-4L-1.6" for p in list_stackup_presets(substrate_type="Rogers"))
        assert _extract_prepreg_hint(list(preset.dielectric_layers())) is None
        from eprjphys.core.ir import StackupLayer

        assert (
            _extract_prepreg_hint([StackupLayer("D1", 1, "dielectric", 1e-4, "Rogers 4450F")])
            == "RO4450F"
        )

    with pytest.raises(KeyError):
        get_stackup_preset("RO4350B-4L-1.6")


# ---------------------------------------------------------------------------
# 9. layout_limits.py (`numeric_rules.layout_limits`)
# ---------------------------------------------------------------------------


def test_layout_limits_ota_and_explicit_override_precedence():
    base_stub = DEFAULT_LAYOUT_LIMITS["LAY_PROTECTION_STUB"].value
    assert LAYOUT_LIMITS["LAY_PROTECTION_STUB"].value == base_stub

    pack = {
        "schema_version": 1,
        "domains": {
            "numeric_rules": {
                "layout_limits": {
                    "LAY_PROTECTION_STUB": 0.6,
                    "LAY_THERMAL_VIAS": {"value": 4, "enabled": True},
                }
            }
        },
    }
    with ota_pack_scope(pack):
        assert LAYOUT_LIMITS["LAY_PROTECTION_STUB"].value == 0.6
        assert LAYOUT_LIMITS["LAY_THERMAL_VIAS"].value == 4.0
        # Explicit caller override still wins over OTA default
        resolved = resolve_layout_limits({"LAY_PROTECTION_STUB": 0.4})
        assert resolved["LAY_PROTECTION_STUB"].value == 0.4
        assert resolved["LAY_THERMAL_VIAS"].value == 4.0

    assert LAYOUT_LIMITS["LAY_PROTECTION_STUB"].value == base_stub
