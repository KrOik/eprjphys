from __future__ import annotations

import base64
import shutil
import subprocess
from pathlib import Path

import pytest

from eprjphys.demo import demo_board_bytes
from eprjphys.server.http_bridge import create_bridge_server
from eprjphys.solvers.gnd_return import parse_gnd_scan_config
from test_bridge_v03 import _post_json, _serve


@pytest.mark.parametrize(
    ("configuration", "message"),
    [
        ({"f_max_hz": 1.2e9}, "f_max_hz.*1 GHz"),
        ({"f_max_mhz": 1200}, "f_max_hz.*1 GHz"),
        ({"dx_mm": 8}, "dx_mm.*5 mm"),
        ({"dx_mm": 0.09}, "dx_mm.*0.1 mm"),
        ({"f_min_hz": 0}, "f_min_hz.*1e-12 Hz"),
        ({"f_max_hz": float("nan")}, "f_max_hz.*1 GHz"),
        ({"f_min_hz": 10000, "f_max_hz": 10000}, "greater than f_min_hz"),
    ],
)
def test_ground_return_rejects_out_of_range_workbench_inputs(configuration, message):
    with pytest.raises(ValueError, match=message):
        parse_gnd_scan_config(configuration, strict_bounds=True)


@pytest.mark.parametrize("pitch_mm", [0.1, 0.125, 5])
def test_ground_return_preserves_valid_user_pitch_and_exact_endpoints(pitch_mm):
    config = parse_gnd_scan_config(
        {"f_min_khz": 0.5, "f_max_mhz": 1000, "dx_mm": pitch_mm},
        strict_bounds=True,
    )
    assert config.dx_mm == pitch_mm
    assert config.f_min_hz == 500
    assert config.f_max_hz == 1e9


def test_ground_return_http_rejection_explains_the_scan_limits(tmp_path, monkeypatch):
    monkeypatch.setenv("EPRJPHYS_HOME", str(tmp_path))
    monkeypatch.setenv("EPRJPHYS_WORKSPACES_DIR", str(tmp_path / "workspace"))
    monkeypatch.setenv("EPRJPHYS_TELEMETRY", "0")
    bridge = create_bridge_server(port=0, quiet=True, cache_dir=tmp_path / "cache")
    with _serve(bridge) as (_, url):
        status, inspected = _post_json(
            url + "/api/v1/inspect",
            {
                "filename": "board.epro2",
                "content_base64": base64.b64encode(demo_board_bytes()).decode(),
            },
        )
        assert status == 200, inspected
        for route, progressive in [
            ("gnd-return/scan", False),
            ("gnd-return/scan", True),
            ("study/return/preview", False),
        ]:
            for field, value in [("f_max_hz", 1.2e9), ("dx_mm", 8)]:
                body = {
                    "board_token": inspected["board_token"],
                    "progressive": progressive,
                    field: value,
                }
                status, result = _post_json(f"{url}/api/v1/{route}", body)
                assert status == 400, result
                assert result["error_code"] == "INVALID_GND_SCAN_PARAM"
                assert field in result["technical_detail"]
                assert "1 GHz" in " ".join(result["hints"])
                assert "0.1–5 mm" in " ".join(result["hints"])


def test_default_tvs_candidates_keep_the_preset_electrical_bounds():
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is required for the offline TVS catalog")
    js_path = Path(__file__).resolve().parents[1] / "jlc-extension/iframe/src/js/filter_esd_calc.js"
    # Original datasheets for the specified capacitance maxima and test conditions:
    # https://www.ti.com/lit/ds/symlink/esd2can24-q1.pdf
    # https://www.diodes.com/datasheet/download/D12V0H1U2LP.pdf
    # https://assets.nexperia.com/documents/data-sheet/PESD5V0L1ULS.pdf
    subprocess.run(
        [
            node,
            "-e",
            """
const assert = require('node:assert/strict');
const source = require('node:fs').readFileSync(process.argv[1], 'utf8');
const calc = Function(source + '\\nreturn FilterEsdCalc;')();

for (const [portType, part, vrwm, cap, defaultCap, bidirectional, channels] of [
  ['can_rs485', 'ESD2CAN24-Q1', 24, 5, 15, true, 2],
  ['dc_power_vbus', 'D12V0H1U2LP', 12, 95, 100, false, 1],
  ['battery_pack', 'PESD5V0L1ULS', 5.5, 100, 100, false, 1],
]) {
  const result = calc.recommendPortProtection({ portType });
  assert.equal(result.config.workingVoltageV, portType === 'battery_pack' ? 5 : vrwm);
  assert.equal(result.config.maxCapacitancePf, defaultCap);
  assert.equal(result.config.esdLevelKv, 30);
  assert.equal(result.config.bidirectional, bidirectional);
  assert.equal(result.config.channelCount, channels);
  assert.ok(result.hasMatchingTvs);
  const tvs = result.recommendations.find(rec => rec.role === 'tvs');
  assert.equal(tvs.part, part);
  assert.equal(tvs.vrwm, `${vrwm} V`);
  assert.equal(tvs.cjPf, `≤ ${cap} pF`);
  assert.ok(tvs.datasheetRef && tvs.vcClamp.includes('8/20 µs'));
  assert.equal(tvs.dynamicClampV, null);
  assert.ok(result.recommendations.some(rec => rec.role === 'auxiliary'));

  for (const tighter of [
    { maxCapacitancePf: cap - 0.01 }, { esdLevelKv: 31 },
    { bidirectional: !bidirectional }, { workingVoltageV: vrwm + 0.1 },
  ]) {
    assert.ok(!calc.recommendPortProtection({ portType, ...tighter }).hasMatchingTvs);
  }
}

const usb = maxCapacitancePf => calc.recommendPortProtection({
  portType: 'usb3_typec', maxCapacitancePf,
});
assert.equal(usb(0.42).recommendations[0].cjPf, '≤ 0.42 pF');
assert.ok(!usb(0.25).hasMatchingTvs);
""",
            str(js_path),
        ],
        check=True,
        capture_output=True,
        text=True,
        encoding="utf-8",
    )
