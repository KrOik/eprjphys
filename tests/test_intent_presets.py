"""Tests for the canonical power-intent preset catalog, HTTP endpoint, and pipeline round-trip."""

from __future__ import annotations

import json
import threading
import urllib.error
import urllib.request
from typing import Any

import pytest

from eprjphys.core.component_models import CapacitorModelSpec
from eprjphys.core.intent_presets import (
    CANONICAL_CATEGORIES,
    PRESET_CATALOG_VERSION,
    get_intent_presets_payload,
    list_intent_presets,
)
from eprjphys.core.thermal_packages import list_package_templates
from eprjphys.pipeline import intent_from_dict, intent_to_dict
from eprjphys.server.http_bridge import create_bridge_server


def test_catalog_structure_and_required_metadata():
    payload = get_intent_presets_payload()
    assert payload["version"] == PRESET_CATALOG_VERSION
    assert tuple(payload["categories"].keys()) == CANONICAL_CATEGORIES
    assert set(payload["counts"].keys()) == set(CANONICAL_CATEGORIES)

    # Must be strictly JSON-serializable without custom encoders.
    encoded = json.dumps(payload, ensure_ascii=False)
    decoded = json.loads(encoded)
    assert decoded["counts"] == payload["counts"]

    for cat in CANONICAL_CATEGORIES:
        items = payload["categories"][cat]
        assert len(items) > 0, f"Category {cat!r} must be non-empty"
        assert payload["counts"][cat] == len(items)
        seen_ids: set[str] = set()
        for entry in items:
            for req_key in ("id", "name", "group", "source", "summary", "params"):
                assert req_key in entry, f"Missing {req_key!r} in {cat} preset {entry}"
            assert isinstance(entry["id"], str) and entry["id"].strip()
            assert entry["id"] not in seen_ids, f"Duplicate preset id {entry['id']!r} in {cat}"
            seen_ids.add(entry["id"])
            assert isinstance(entry["name"], str) and entry["name"].strip()
            assert isinstance(entry["group"], str) and entry["group"].strip()
            assert isinstance(entry["source"], str) and entry["source"].strip()
            assert isinstance(entry["summary"], str) and entry["summary"].strip()
            assert isinstance(entry["params"], dict)


def test_category_filtering_and_aliases():
    rails_only = get_intent_presets_payload(category="rails")
    assert list(rails_only["categories"].keys()) == ["rails"]
    assert rails_only["counts"]["rails"] == len(list_intent_presets("rails"))

    series_alias = get_intent_presets_payload(category="series")
    assert list(series_alias["categories"].keys()) == ["series_links"]

    caps_alias = get_intent_presets_payload(category="caps")
    assert list(caps_alias["categories"].keys()) == ["capacitors"]

    with pytest.raises(ValueError, match="Unknown intent preset category"):
        get_intent_presets_payload(category="does_not_exist")


def test_physical_validity_of_all_six_categories():
    payload = get_intent_presets_payload()

    # 1. Rails
    for item in payload["categories"]["rails"]:
        p = item["params"]
        assert p["net"]
        assert p["nominal_voltage_v"] > 0
        assert p["max_current_a"] > 0
        assert p["max_ir_drop_mv"] > 0
        assert p["return_gnd_net"]

    # 2. Devices: must project every template in thermal_packages + extra verified packages
    device_families = {
        item["params"]["package_family"] for item in payload["categories"]["devices"]
    }
    for tpl in list_package_templates():
        assert tpl.package_family in device_families
    assert "TSSOP-20" in device_families
    assert "QFN-64-EP" in device_families
    for item in payload["categories"]["devices"]:
        p = item["params"]
        assert p["theta_ja_c_per_w"] > 0
        assert p["theta_jb_c_per_w"] > 0
        assert p["theta_jc_c_per_w"] > 0
        assert 85.0 <= p["tj_max_c"] <= 175.0
        assert len(p["footprint_size_mm"]) == 2
        assert p["footprint_size_mm"][0] > 0 and p["footprint_size_mm"][1] > 0

    # 3. Regulators
    for item in payload["categories"]["regulators"]:
        p = item["params"]
        assert p["kind"] in ("source", "ldo", "switcher", "isolated")
        assert p["output_net"]
        assert p["voltage_v"] > 0
        assert 0 < p["efficiency_pct"] <= 100.0
        assert p["quiescent_current_a"] >= 0.0
        assert p["dropout_v"] >= 0.0
        if p["kind"] != "source":
            assert p["input_net"]
        if p["input_range_v"] is not None:
            assert len(p["input_range_v"]) == 2
            assert p["input_range_v"][0] < p["input_range_v"][1]

    # 4. Loads
    for item in payload["categories"]["loads"]:
        p = item["params"]
        assert p["net"]
        assert p["current_a"] > 0
        assert p["ground_net"]
        if p["load_step"] is not None:
            assert p["load_step"]["step_a"] > 0
            assert p["load_step"]["slew_a_per_us"] > 0

    # 5. Series links
    for item in payload["categories"]["series_links"]:
        p = item["params"]
        assert p["input_net"] and p["output_net"] and p["input_net"] != p["output_net"]
        assert p["resistance_ohm"] >= 0.0
        assert p["esl_h"] >= 0.0
        assert p["resistance_ohm"] == pytest.approx(p["r_mohm"] * 1e-3, rel=1e-6, abs=1e-9)
        assert p["esl_h"] == pytest.approx(p["esl_nh"] * 1e-9, rel=1e-6, abs=1e-12)
        assert p["i_rated_a"] > 0.0
        if "diode" in p:
            assert p["diode"]["vf_v"] > 0.0
            assert p["diode"]["rd_ohm"] > 0.0

    # 6. Capacitors & bias curve monotonicity / bounds
    mlcc_dielectrics = {"C0G", "X7R", "X5R", "X6S", "Y5V"}
    for item in payload["categories"]["capacitors"]:
        p = item["params"]
        assert p["nominal_f"] > 0.0
        assert p["nominal_f"] == pytest.approx(p["c_uf"] * 1e-6, rel=1e-6)
        assert p["rated_v"] > 0.0
        assert p["esr_ohm"] >= 0.0
        assert p["esr_ohm"] == pytest.approx(p["esr_mohm"] * 1e-3, rel=1e-6, abs=1e-9)
        assert p["esl_h"] >= 0.0
        assert p["esl_h"] == pytest.approx(p["esl_nh"] * 1e-9, rel=1e-6, abs=1e-12)
        assert p["part"]

        curve = p["bias_curve"]
        assert len(curve) >= 2
        assert curve[0][0] == pytest.approx(0.0)
        assert curve[0][1] == pytest.approx(1.0)
        assert curve[-1][0] == pytest.approx(1.0)
        for idx, (bx, ratio) in enumerate(curve):
            assert 0.0 <= bx <= 1.0
            assert 0.0 < ratio <= 1.0
            if idx > 0:
                prev_x, prev_r = curve[idx - 1]
                assert bx > prev_x, f"bias_curve x not strictly increasing in {item['id']}"
                assert ratio <= prev_r, f"bias_curve ratio increased in {item['id']}"

        spec = CapacitorModelSpec.from_dict(p)
        assert spec.nominal_f == pytest.approx(p["nominal_f"])
        if p["dielectric"].upper() in mlcc_dielectrics:
            derated = spec.derate(p["rated_v"] * 0.5, temperature_c=25.0)
            assert 0.0 < derated["effective_f"] <= p["nominal_f"]


def test_round_trip_all_presets_through_pipeline():
    payload = get_intent_presets_payload()

    raw_intent: dict[str, Any] = {
        "schema_version": "0.3",
        "ambient_temp_c": 25.0,
        "ground_nets": ["GND", "AGND"],
        "rails": [
            {**item["params"], "net": f"{item['params']['net']}_{idx}"}
            for idx, item in enumerate(payload["categories"]["rails"])
        ],
        "devices": [
            {**item["params"], "refdes": f"U{idx + 1}"}
            for idx, item in enumerate(payload["categories"]["devices"])
        ],
        "regulators": [
            {**item["params"], "refdes": f"VR{idx + 1}"}
            for idx, item in enumerate(payload["categories"]["regulators"])
        ],
        "loads": [
            {**item["params"], "refdes": f"IC{idx + 1}"}
            for idx, item in enumerate(payload["categories"]["loads"])
        ],
        "series_links": [
            {**item["params"], "refdes": f"FB{idx + 1}"}
            for idx, item in enumerate(payload["categories"]["series_links"])
        ],
        "models": {
            "capacitors": {
                f"C{idx + 1}": dict(item["params"])
                for idx, item in enumerate(payload["categories"]["capacitors"])
            }
        },
        "c_at_bias": {"C1": 100e-12, "C6": 9.7e-8},
    }

    intent, _ = intent_from_dict(raw_intent)
    assert len(intent.rails) == len(payload["categories"]["rails"])
    assert len(intent.devices) == len(payload["categories"]["devices"])
    assert len(intent.regulators) == len(payload["categories"]["regulators"])
    assert len(intent.loads) == len(payload["categories"]["loads"])
    assert len(intent.series_links) == len(payload["categories"]["series_links"])
    assert len(intent.models["capacitors"]) == len(payload["categories"]["capacitors"])
    assert intent.c_at_bias == {"C1": 100e-12, "C6": 9.7e-8}

    serialized = intent_to_dict(intent, include_notes=True)
    reloaded, _ = intent_from_dict(serialized)
    assert len(reloaded.rails) == len(intent.rails)
    assert len(reloaded.devices) == len(intent.devices)
    assert len(reloaded.regulators) == len(intent.regulators)
    assert len(reloaded.loads) == len(intent.loads)
    assert len(reloaded.series_links) == len(intent.series_links)
    assert len(reloaded.models["capacitors"]) == len(intent.models["capacitors"])
    assert reloaded.c_at_bias == intent.c_at_bias


def test_pipeline_legacy_aliases_backwards_compatible():
    legacy = {
        "rails": [{"net": "3V3", "nominal_v": 3.3, "max_ir_drop_mv": 50.0}],
        "devices": [
            {
                "refdes": "U1",
                "power_w": 0.5,
                "theta_ja_c_per_w": 62.0,
                "t_j_max_c": 125.0,
                "mounting_side": "bottom",
            }
        ],
        "regulators": [
            {
                "refdes": "U2",
                "kind": "buck",
                "input_net": "12V",
                "output_net": "3V3",
                "v_out_v": 3.3,
                "efficiency": 0.92,
                "i_max_a": 3.0,
            }
        ],
        "loads": [
            {
                "refdes": "U3",
                "net": "3V3",
                "i_dc_a": 0.25,
                "tolerance_pct": 3.0,
                "v_nom": 3.3,
            }
        ],
    }
    intent, _ = intent_from_dict(legacy)
    assert intent.rails[0].nominal_voltage_v == pytest.approx(3.3)
    assert intent.devices[0].dissipation_w == pytest.approx(0.5)
    assert intent.devices[0].tj_max_c == pytest.approx(125.0)
    assert intent.devices[0].layer == "bottom"
    assert intent.regulators[0].kind == "switcher"
    assert intent.regulators[0].voltage_v == pytest.approx(3.3)
    assert intent.regulators[0].efficiency_pct == pytest.approx(92.0)
    assert intent.loads[0].current_a == pytest.approx(0.25)
    assert intent.loads[0].dc_tolerance == "3.0%"


@pytest.mark.integration
def test_http_bridge_intent_presets_endpoint():
    server = create_bridge_server(host="127.0.0.1", port=0)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True)
    thread.start()
    try:
        base = f"http://127.0.0.1:{port}"
        with urllib.request.urlopen(f"{base}/api/v1/intent/presets", timeout=5) as resp:
            assert resp.status == 200
            data = json.loads(resp.read().decode("utf-8"))
        assert data["ok"] is True
        assert data["version"] == PRESET_CATALOG_VERSION
        assert set(data["categories"].keys()) == set(CANONICAL_CATEGORIES)
        assert all(v > 0 for v in data["counts"].values())

        caps_url = f"{base}/api/v1/intent/presets?category=caps"
        with urllib.request.urlopen(caps_url, timeout=5) as resp:
            assert resp.status == 200
            caps_data = json.loads(resp.read().decode("utf-8"))
        assert caps_data["ok"] is True
        assert list(caps_data["categories"].keys()) == ["capacitors"]
        assert caps_data["counts"]["capacitors"] == len(caps_data["categories"]["capacitors"])

        with pytest.raises(urllib.error.HTTPError) as exc_info:
            urllib.request.urlopen(f"{base}/api/v1/intent/presets?category=bogus", timeout=5)
        assert exc_info.value.code == 400
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=3)
