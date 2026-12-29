"""Unit contracts for the plugin, standalone PI report and bridge findings."""

from types import SimpleNamespace

import pytest

from eprjphys.report.summary import describe_via
from eprjphys.server.http_bridge import _build_findings_list


@pytest.mark.parametrize(
    ("ambient", "peak", "expected"),
    [(10, 56, (46, 45, "K")), (50, 86, (86, 85, "°C")), (15, 41, (26, 25, "K"))],
)
def test_thermal_finding_compares_the_triggering_quantity(ambient, peak, expected):
    result = SimpleNamespace(
        thermal_result=SimpleNamespace(peak_temp_c=peak, hotspots=[], layer_names=[]),
        thermal_runaway_risk=False,
        peak_temp_rise_c=peak - ambient,
    )
    row = _build_findings_list(
        target_net="VCC",
        voltage_v=3.3,
        ambient_temp_c=ambient,
        hotspots=[],
        vias=[],
        splits=[],
        coupled_res=result,
    )[0]
    assert (row["measured"], row["limit"], row["unit"]) == expected
    assert " K" in row["limit_text"] and "°C" in row["limit_text"]


def test_via_text_uses_common_scale():
    row = describe_via(
        via_id="V1",
        net="VCC",
        x_mm=0,
        y_mm=0,
        start_layer="TopLayer",
        end_layer="BottomLayer",
        current_a=0.002,
        rated_current_a=0.4,
        utilization=0.005,
        status="OK",
        estimated_temp_rise_c=0,
        recommended_additional_vias=0,
        drill_mm=0.2,
    )
    assert "2 mA" in row["measured_text"] and "400 mA" in row["measured_text"]
