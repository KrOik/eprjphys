import pytest

from eprjphys.core.component_catalog import match_component_spec
from eprjphys.core.ir import Component
from eprjphys.core.thermal_packages import resolve_component_thermal_spec
from eprjphys.core.thermal_ratings import rating_for


def test_me6211_absolute_ratings_and_template_design_limit():
    c = Component(
        "U1",
        "1",
        "Top",
        0,
        0,
        attributes={"Manufacturer Part": "ME6211C33M5G-N"},
        footprint_name="SOT-23-5_L3.0-W1.7-P0.95-LS2.8-BR",
    )
    rating = rating_for(c)
    assert rating["pd_max_w"] == 0.6
    assert rating["iout_max_a"] == 0.5
    assert rating["iout_abs_max_a"] == 0.6
    assert rating["tj_abs_max_c"] == 150
    assert rating["tj_operating_max_c"] is None
    assert rating["rating_url"].endswith("#page=6")
    spec = match_component_spec(component=c)
    assert "tj_max_c" not in spec.thermal
    resolved = resolve_component_thermal_spec(c.footprint_name, spec_match=spec, component=c)
    assert resolved.theta_ja_c_per_w == 210
    assert resolved.theta_ja_provenance["source"] == "datasheet_catalog"
    # V1 + V6: theta_JA-only & abs_max-only part must NOT fabricate 2R or operating Tj_max
    assert resolved.thermal_model_status == "theta_ja_only_no_2r"
    assert resolved.pad_heat_only is True
    assert resolved.theta_jb_c_per_w is None
    assert resolved.theta_jc_top_c_per_w is None
    assert resolved.tj_max_c is None
    assert resolved.abs_max_c == 150.0
    assert resolved.temp_limit_status == "abs_max_only"


def test_stm32_suffix_6_temperature_grade():
    c = Component("U1", "1", "Top", 0, 0, value="stm32f103c8t6", footprint_name="LQFP48")
    rating = rating_for(c)
    assert rating["tj_operating_max_c"] == 105
    assert rating["tj_abs_max_c"] == 150
    assert rating["pd_max_w"] is None
    resolved = resolve_component_thermal_spec(c.footprint_name, component=c)
    assert resolved.theta_ja_c_per_w == 55
    assert resolved.tj_max_c == 105
    assert resolved.tj_max_provenance["source"] == "datasheet_catalog"


@pytest.mark.parametrize(
    "value, footprint",
    [
        ("ME6211C33", "SOT23-5"),
        ("ME6211C33M5G-N", "SOT-89-3"),
        ("ME6211C33M5G-N", "SOT-23-50"),
        ("ME6211C33M5G-N", ""),
        ("STM32F103C8T7", "LQFP48"),
        ("STM32F103C8T6", "LQFP64"),
    ],
)
def test_no_implicit_rating_from_family_or_footprint(value, footprint):
    c = Component("U1", "1", "Top", 0, 0, value=value, footprint_name=footprint)
    assert set(rating_for(c).values()) == {None}
