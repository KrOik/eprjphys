"""Tests for Stage 2 OTA solver/report hooks, OtaCatalogStore, OtaRemoteSyncClient, and HTTP API."""

from __future__ import annotations

import base64
import hashlib
import http.server
import json
import socket
import threading
import urllib.error
import urllib.request
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from eprjphys.core.ir import BoardGeometry, Component, Pad, StackupLayer
from eprjphys.core.ota_registry import (
    OtaCatalogRegistry,
    ota_pack_scope,
    reset_ota_pack,
)
from eprjphys.core.schematic_ir import SchematicLayoutSnapshot, SheetSymbolBox
from eprjphys.report.rule_catalog import RuleThresholds, rule_catalog_as_dict
from eprjphys.server.http_bridge import create_bridge_server
from eprjphys.server.ota_catalogs import (
    MAX_OTA_REDIRECTS,
    OtaCatalogStore,
    OtaCatalogStoreError,
    OtaRemoteSyncClient,
    OtaRemoteSyncConfig,
    _default_http_fetch_conditional,
    _validate_remote_url,
    _ValidatedRedirectHandler,
    sign_ota_pack,
    verify_ota_pack_signature,
)
from eprjphys.server.release_trust import ed25519_generate_keypair
from eprjphys.solvers.copper_dfm import resolve_dfm_rules
from eprjphys.solvers.electrical_audit import run_schematic_layout_lint
from eprjphys.solvers.gnd_return import parse_capacitance_farads
from eprjphys.solvers.impedance import (
    _matches_hundred_ohm_component,
    _matches_typec_component,
    _matches_usb_component,
    detect_differential_pairs,
    infer_target_diff_impedance_ohm,
)
from eprjphys.solvers.joint_impedance import series_model
from eprjphys.solvers.layout_pitfalls import (
    _matches_bat_protect_ic,
    _matches_esd_part,
    _matches_power_protect,
)
from eprjphys.solvers.layout_switching import _effective_sense_pins
from eprjphys.solvers.padcheck_2d import DEFAULT_PADCHECK_RULES, _resolve_thresholds
from eprjphys.solvers.thermal_25d import (
    _detect_epad_pad,
    default_thermal_material_props,
)


@pytest.fixture(autouse=True)
def _clean_global_ota_registry():
    reset_ota_pack()
    yield
    reset_ota_pack()


def _minimal_board() -> BoardGeometry:
    return BoardGeometry(
        name="ota-test-board",
        outline=[(0.0, 0.0), (40.0, 0.0), (40.0, 30.0), (0.0, 30.0)],
        stackup=[
            StackupLayer(name="Top Layer", index=0, kind="copper", thickness_m=35e-6),
            StackupLayer(
                name="Core", index=1, kind="dielectric", thickness_m=1.53e-3, permittivity=4.4
            ),
            StackupLayer(name="Bottom Layer", index=2, kind="copper", thickness_m=35e-6),
        ],
    )


# ---------------------------------------------------------------------------
# 1. Solver & Report OTA Hooks
# ---------------------------------------------------------------------------


def test_impedance_ota_diff_families_and_component_patterns():
    # Before OTA: custom HI/LO family and novel chipsets are not recognized
    assert detect_differential_pairs(["SER_HI_0", "SER_LO_0"]) == []
    assert not _matches_usb_component("NOVABRIDGE_X99")
    assert not _matches_typec_component("SUPER_PORT_C_9000")
    assert not _matches_hundred_ohm_component("QUANTUM_PHY_10G")

    pack = {
        "schema_version": 1,
        "pack_id": "test-imp",
        "revision": "1.0",
        "domains": {
            "interfaces_and_nets": {
                "diff_families": [
                    {
                        "family": "hi_lo",
                        "pattern": r"^(?P<pre>.+?_)(?P<pol>HI|LO)(?P<suf>_\d+)?$",
                        "pos_token": "HI",
                        "neg_token": "LO",
                    }
                ],
                "usb_component_patterns": [r"NOVABRIDGE"],
                "typec_component_patterns": [r"SUPER_PORT_C"],
                "hundred_ohm_component_patterns": [r"QUANTUM_PHY"],
            }
        },
    }

    with ota_pack_scope(pack):
        pairs = detect_differential_pairs(["SER_HI_0", "SER_LO_0"])
        assert len(pairs) == 1
        assert pairs[0][1:] == ("SER_HI_0", "SER_LO_0")
        assert _matches_usb_component("NOVABRIDGE_X99")
        assert _matches_typec_component("SUPER_PORT_C_9000")
        assert _matches_hundred_ohm_component("QUANTUM_PHY_10G")

        board = _minimal_board()
        board.components.append(
            Component(
                component_id="u9",
                refdes="U9",
                value="NOVABRIDGE_X99",
                footprint="QFN24",
                x_mm=10,
                y_mm=10,
                layer="Top Layer",
            )
        )
        board.pads.extend(
            [
                Pad(
                    refdes="U9",
                    pin="1",
                    net="SIG_A",
                    layer="Top Layer",
                    x_mm=10,
                    y_mm=10,
                    width_mm=0.5,
                    height_mm=0.5,
                ),
                Pad(
                    refdes="U9",
                    pin="2",
                    net="SIG_B",
                    layer="Top Layer",
                    x_mm=11,
                    y_mm=10,
                    width_mm=0.5,
                    height_mm=0.5,
                ),
            ]
        )
        assert infer_target_diff_impedance_ohm("PAIR1", "SIG_A", "SIG_B", board=board) == 90.0

    # Cleanly reverted after scope exit
    assert detect_differential_pairs(["SER_HI_0", "SER_LO_0"]) == []
    assert not _matches_usb_component("NOVABRIDGE_X99")


def test_layout_pitfalls_ota_protection_patterns():
    assert not _matches_bat_protect_ic("NOVACELLGUARD_9900")
    assert not _matches_esd_part("NOVAZAP88")
    assert not _matches_power_protect("NOVALIMIT_SW7")

    pack = {
        "schema_version": 1,
        "pack_id": "test-prot",
        "revision": "1.0",
        "domains": {
            "protection_and_audit": {
                "bat_protect_ic_patterns": [r"NOVACELLGUARD_\d+"],
                "esd_part_patterns": [r"NOVAZAP\d+"],
                "power_protect_patterns": [r"NOVALIMIT_SW"],
            }
        },
    }
    with ota_pack_scope(pack):
        assert _matches_bat_protect_ic("NOVACELLGUARD_9900")
        assert _matches_esd_part("NOVAZAP88")
        assert _matches_power_protect("NOVALIMIT_SW7")

    assert not _matches_bat_protect_ic("NOVACELLGUARD_9900")


def test_joint_impedance_ota_vendor_fits():
    comp = Component(
        component_id="c1",
        refdes="C1",
        value="2.2uF",
        footprint="C0402",
        x_mm=5,
        y_mm=5,
        layer="Top Layer",
    )
    mpn = "OTA_MLCC_0402_2U2"
    with pytest.raises(ValueError, match="Missing MLCC model"):
        series_model(mpn, {}, comp, 3.3, 25.0)

    pack = {
        "schema_version": 1,
        "pack_id": "test-mlcc",
        "revision": "1.0",
        "domains": {
            "passive_models": {
                "vendor_fits": {
                    mpn: {
                        "manufacturer": "Murata",
                        "package": "0402",
                        "nominal_f": 2.2e-6,
                        "rated_v": 16.0,
                        "dielectric": "X5R",
                        "esr_ohm": 0.012,
                        "esl_h": 0.45e-9,
                        "bias_curve": [[0, 1.0], [0.5, 0.7], [1.0, 0.35]],
                    }
                }
            }
        },
    }
    with ota_pack_scope(pack):
        res = series_model(mpn, {}, comp, 3.3, 25.0)
        assert res["esr_ohm"] == pytest.approx(0.012)
        assert res["esl_h"] == pytest.approx(0.45e-9)

    with pytest.raises(ValueError, match="Missing MLCC model"):
        series_model(mpn, {}, comp, 3.3, 25.0)


def test_gnd_return_ota_package_rl():
    c_base, esl_base, esr_base = parse_capacitance_farads("", "CUSTOM_LGA_CAP")
    assert esl_base == pytest.approx(0.8e-9)

    pack = {
        "schema_version": 1,
        "pack_id": "test-gnd-pkg",
        "revision": "1.0",
        "domains": {
            "passive_models": {
                "gnd_package_rl": [
                    {
                        "pattern": r"CUSTOM_LGA_CAP",
                        "esl_nh": 0.22,
                        "esr_ohm": 0.008,
                        "fallback_cap_f": 4.7e-6,
                    }
                ]
            }
        },
    }
    with ota_pack_scope(pack):
        c_ota, esl_ota, esr_ota = parse_capacitance_farads("", "CUSTOM_LGA_CAP")
        assert c_ota == pytest.approx(4.7e-6)
        assert esl_ota == pytest.approx(0.22e-9)
        assert esr_ota == pytest.approx(0.008)


def test_thermal_25d_ota_material_props_and_epad_names():
    base_props = default_thermal_material_props()
    assert base_props.k_fr4_z_w_per_mk == pytest.approx(0.3)

    # Create pads where the largest pad is offset from centroid and named "SLUG_GND"
    pads = [
        SimpleNamespace(pin="1", x_mm=0.0, y_mm=0.0, width_mm=0.4, height_mm=0.4),
        SimpleNamespace(pin="2", x_mm=2.0, y_mm=0.0, width_mm=0.4, height_mm=0.4),
        SimpleNamespace(pin="3", x_mm=0.0, y_mm=2.0, width_mm=0.4, height_mm=0.4),
        SimpleNamespace(pin="SLUG_GND", x_mm=5.0, y_mm=5.0, width_mm=0.7, height_mm=0.7),
    ]
    assert _detect_epad_pad(pads) is None

    pack = {
        "schema_version": 1,
        "pack_id": "test-thermal",
        "revision": "1.0",
        "domains": {
            "thermal_packages": {
                "material_props": {
                    "k_fr4_z_w_per_mk": 0.48,
                    "h_conv_top": 14.0,
                },
                "epad_pin_names": ["SLUG_GND"],
            }
        },
    }
    with ota_pack_scope(pack):
        props = default_thermal_material_props()
        assert props.k_fr4_z_w_per_mk == pytest.approx(0.48)
        assert props.h_conv_top_w_per_m2k == pytest.approx(14.0)
        detected = _detect_epad_pad(pads)
        assert detected is not None and detected.pin == "SLUG_GND"


def test_layout_switching_ota_kelvin_sense_pins():
    pos0, neg0 = _effective_sense_pins()
    assert "KSENSE_P" not in pos0
    assert "KSENSE_N" not in neg0

    pack = {
        "schema_version": 1,
        "pack_id": "test-kelvin",
        "revision": "1.0",
        "domains": {
            "protection_and_audit": {
                "kelvin_sense_pos": ["ksense_p"],
                "kelvin_sense_neg": ["ksense_n"],
            }
        },
    }
    with ota_pack_scope(pack):
        pos1, neg1 = _effective_sense_pins()
        assert "KSENSE_P" in pos1
        assert "KSENSE_N" in neg1


def test_electrical_audit_ota_lint_weights():
    # Off-grid symbol origin (10.3) triggers L008 (default weight=2 -> score=98)
    snap = SchematicLayoutSnapshot(
        pages=("Sheet1",),
        symbols=(
            SheetSymbolBox(
                refdes="R1",
                page_name="Sheet1",
                origin_x=10.3,
                origin_y=10.0,
                bbox_sheet=(0.0, 0.0, 20.0, 20.0),
            ),
        ),
    )
    res_base = run_schematic_layout_lint(snap)
    assert any(f.code == "L008" for f in res_base.findings)

    pack = {
        "schema_version": 1,
        "pack_id": "test-lint",
        "revision": "1.0",
        "domains": {
            "protection_and_audit": {
                "lint_weights": {"L008": 21.0},
            }
        },
    }
    with ota_pack_scope(pack):
        res_ota = run_schematic_layout_lint(snap)
        assert res_ota.score == res_base.score - 20


def test_copper_dfm_and_padcheck_ota_numeric_rules():
    board = _minimal_board()
    base_dfm = resolve_dfm_rules(board)
    assert base_dfm.min_drill_mm == pytest.approx(0.30)

    base_pad = _resolve_thresholds(board, None)
    assert base_pad["short_error_mm"] == pytest.approx(DEFAULT_PADCHECK_RULES["short_error_mm"])

    pack = {
        "schema_version": 1,
        "pack_id": "test-dfm-pad",
        "revision": "1.0",
        "domains": {
            "numeric_rules": {
                "dfm_rules": {"min_drill_mm": 0.22, "clearance_mm": 0.12},
                "dfm_weights": {"D001": 30.0},
                "padcheck_rules": {"short_error_mm": 0.11},
            }
        },
    }
    with ota_pack_scope(pack):
        ota_dfm = resolve_dfm_rules(board)
        assert ota_dfm.min_drill_mm == pytest.approx(0.22)
        assert ota_dfm.clearance_mm == pytest.approx(0.12)
        # Explicit rules still win over OTA
        explicit_dfm = resolve_dfm_rules(board, rules={"min_drill_mm": 0.28})
        assert explicit_dfm.min_drill_mm == pytest.approx(0.28)

        ota_pad = _resolve_thresholds(board, None)
        assert ota_pad["short_error_mm"] == pytest.approx(0.11)
        explicit_pad = _resolve_thresholds(board, {"short_error_mm": 0.18})
        assert explicit_pad["short_error_mm"] == pytest.approx(0.18)


def test_rule_catalog_ota_thresholds_and_explicit_precedence():
    base = RuleThresholds.from_overrides(None)
    assert base.drop_error_pct == pytest.approx(5.0)

    pack = {
        "schema_version": 1,
        "pack_id": "test-rules",
        "revision": "1.0",
        "domains": {
            "numeric_rules": {
                "rule_thresholds": {
                    "drop_warn_pct": 2.0,
                    "drop_error_pct": 4.0,
                }
            }
        },
    }
    with ota_pack_scope(pack):
        ota_t = RuleThresholds.from_overrides(None)
        assert ota_t.drop_warn_pct == pytest.approx(2.0)
        assert ota_t.drop_error_pct == pytest.approx(4.0)

        # Explicit per-request override takes precedence over OTA
        req_t = RuleThresholds.from_overrides({"drop_error_pct": 6.5})
        assert req_t.drop_warn_pct == pytest.approx(2.0)
        assert req_t.drop_error_pct == pytest.approx(6.5)

        cat = rule_catalog_as_dict()
        ir_row = next(r for r in cat["rules"] if r["code"] == "PHY_IR_DROP")
        assert ir_row["error_limit"] == pytest.approx(4.0)


# ---------------------------------------------------------------------------
# 2. OtaCatalogStore Persistence, SHA-256, Ed25519 Signature & Rollback
# ---------------------------------------------------------------------------


def test_ota_catalog_store_persistence_signature_tamper_and_rollback(tmp_path: Path):
    seed, pub = ed25519_generate_keypair()
    pub_b64 = base64.b64encode(pub).decode("ascii")

    reg = OtaCatalogRegistry()
    store = OtaCatalogStore(
        tmp_path / "ota",
        registry=reg,
        require_signature=True,
        public_key_raw_b64=pub_b64,
    )

    pack_v1 = {
        "schema_version": 1,
        "pack_id": "prod-catalog",
        "revision": "2026.05.1",
        "domains": {"numeric_rules": {"padcheck_rules": {"short_error_mm": 0.12}}},
    }
    pack_v2 = {
        "schema_version": 1,
        "pack_id": "prod-catalog",
        "revision": "2026.05.2",
        "domains": {"numeric_rules": {"padcheck_rules": {"short_error_mm": 0.09}}},
    }

    # Unsigned rejected when require_signature=True
    with pytest.raises(OtaCatalogStoreError) as exc_info:
        store.apply_pack(pack_v1)
    assert exc_info.value.code == "OTA_SIGNATURE_INVALID"

    # Valid Ed25519 signature accepted
    sig_v1 = sign_ota_pack(pack_v1, seed)
    assert verify_ota_pack_signature(pack_v1, sig_v1, public_key_raw_b64=pub_b64)
    snap1 = store.apply_pack(pack_v1, signature=sig_v1, key_id="test-key")
    assert snap1.manifest.revision == "2026.05.1"
    assert reg.get_domain("numeric_rules")["padcheck_rules"]["short_error_mm"] == pytest.approx(
        0.12
    )

    # Apply v2
    sig_v2 = sign_ota_pack(pack_v2, seed)
    snap2 = store.apply_pack(pack_v2, signature=sig_v2, key_id="test-key")
    assert snap2.manifest.revision == "2026.05.2"

    # Restart simulation: fresh store + fresh registry auto-loads v2
    reg2 = OtaCatalogRegistry()
    store2 = OtaCatalogStore(
        tmp_path / "ota",
        registry=reg2,
        require_signature=True,
        public_key_raw_b64=pub_b64,
        auto_load=True,
    )
    assert reg2.get_active_snapshot().manifest.revision == "2026.05.2"

    # Rollback to v1, then rollback to builtin
    rb1 = store2.rollback()
    assert rb1 is not None and rb1.manifest.revision == "2026.05.1"
    rb2 = store2.rollback()
    assert rb2 is not None and not rb2.is_active and rb2.manifest.revision == "0"

    # Tamper test: modify v1 pack file on disk -> fail-closed on reload
    store2.apply_pack(pack_v1, signature=sig_v1)
    pack_file = tmp_path / "ota" / "catalogs" / "packs" / f"{snap1.sha256}.json"
    pack_file.write_text('{"tampered": true}', encoding="utf-8")

    reg3 = OtaCatalogRegistry()
    store3 = OtaCatalogStore(
        tmp_path / "ota",
        registry=reg3,
        require_signature=True,
        public_key_raw_b64=pub_b64,
        auto_load=True,
    )
    assert not reg3.get_active_snapshot().is_active
    assert store3.status()["last_load_error"] is not None


# ---------------------------------------------------------------------------
# 3. OtaRemoteSyncClient (Reserved Pull Interface)
# ---------------------------------------------------------------------------


def test_remote_sync_client_fail_closed_and_verified_pull(tmp_path: Path):
    seed, pub = ed25519_generate_keypair()
    pub_b64 = base64.b64encode(pub).decode("ascii")
    reg = OtaCatalogRegistry()
    store = OtaCatalogStore(
        tmp_path / "ota-sync",
        registry=reg,
        require_signature=True,
        public_key_raw_b64=pub_b64,
    )

    # 1. Unconfigured returns clean structured status without connecting
    unconf = OtaRemoteSyncClient(OtaRemoteSyncConfig(), store=store)
    res = unconf.sync()
    assert res["ok"] is False
    assert res["status"] == "unconfigured"
    assert res["error_code"] == "OTA_SYNC_UNCONFIGURED"

    # 2. HTTP rejected fail-closed
    with pytest.raises(OtaCatalogStoreError) as exc_http:
        unconf.sync(url_override="http://example.com/ota/manifest.json")
    assert exc_http.value.code == "OTA_SYNC_HTTPS_REQUIRED"

    # 3. Signed manifest + pack_url pull
    pack = {
        "schema_version": 1,
        "pack_id": "remote-pack",
        "revision": "2026.06.1",
        "domains": {"protection_and_audit": {"esd_part_patterns": [r"REMOTE_TVS_99"]}},
    }
    pack_bytes = json.dumps(pack, sort_keys=True).encode("utf-8")
    pack_sha = hashlib.sha256(pack_bytes).hexdigest()
    sig = sign_ota_pack(pack, seed)
    manifest_bytes = json.dumps(
        {
            "pack_url": "https://cdn.example.com/ota/pack.json",
            "sha256": pack_sha,
            "signature": sig,
        }
    ).encode("utf-8")

    responses = {
        "https://cdn.example.com/ota/manifest.json": manifest_bytes,
        "https://cdn.example.com/ota/pack.json": pack_bytes,
    }

    client = OtaRemoteSyncClient(
        OtaRemoteSyncConfig(
            manifest_url="https://cdn.example.com/ota/manifest.json",
            require_https=True,
            require_signature=True,
            public_key_raw_b64=pub_b64,
        ),
        store=store,
        fetcher=lambda url, _t, _m: responses[url],
    )

    # Dry run does not mutate registry
    dry = client.sync(dry_run=True)
    assert dry["ok"] is True
    assert dry["status"] == "dry_run_verified"
    assert not reg.get_active_snapshot().is_active

    # Full sync applies and persists
    applied = client.sync()
    assert applied["ok"] is True
    assert applied["status"] == "applied"
    assert applied["revision"] == "2026.06.1"
    assert reg.get_active_snapshot().manifest.revision == "2026.06.1"

    # Bad signature fails closed
    bad_manifest = json.dumps(
        {
            "pack_url": "https://cdn.example.com/ota/pack.json",
            "sha256": pack_sha,
            "signature": base64.b64encode(b"\x00" * 64).decode("ascii"),
        }
    ).encode("utf-8")
    bad_client = OtaRemoteSyncClient(
        OtaRemoteSyncConfig(
            manifest_url="https://cdn.example.com/ota/manifest.json",
            public_key_raw_b64=pub_b64,
        ),
        store=store,
        fetcher=lambda url, _t, _m: bad_manifest if "manifest" in url else pack_bytes,
    )
    with pytest.raises(OtaCatalogStoreError) as exc_sig:
        bad_client.sync()
    assert exc_sig.value.code == "OTA_SIGNATURE_INVALID"


# ---------------------------------------------------------------------------
# 4. HTTP Bridge Integration Endpoints
# ---------------------------------------------------------------------------


def _http_json(
    base_url: str, path: str, *, method: str = "GET", body: dict[str, Any] | None = None
) -> tuple[int, dict[str, Any]]:
    data = json.dumps(body).encode("utf-8") if body is not None else None
    headers = {"Content-Type": "application/json"} if data is not None else {}
    req = urllib.request.Request(f"{base_url}{path}", data=data, method=method, headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=5.0) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        return exc.code, json.loads(exc.read().decode("utf-8"))


@pytest.mark.integration
def test_http_bridge_ota_catalog_endpoints(tmp_path: Path):
    seed, pub = ed25519_generate_keypair()
    pub_b64 = base64.b64encode(pub).decode("ascii")
    catalog_store = OtaCatalogStore(
        tmp_path / "ota",
        public_key_raw_b64=pub_b64,
    )
    assert catalog_store.require_signature is True
    server = create_bridge_server(
        host="127.0.0.1",
        port=0,
        ota_root=tmp_path / "ota",
        ota_catalog_store=catalog_store,
        quiet=True,
    )
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base_url = f"http://127.0.0.1:{server.port}"
    try:
        # Health & status advertise ota_catalog_enabled & revision "0"
        st, health = _http_json(base_url, "/health")
        assert st == 200
        assert health["ota_catalog_enabled"] is True
        assert health["ota_catalog_revision"] == "0"

        st, dstatus = _http_json(base_url, "/status")
        assert st == 200
        assert dstatus["ota_catalog_enabled"] is True
        assert dstatus["ota_catalog_revision"] == "0"

        # GET /api/v1/ota/catalogs
        st, cats = _http_json(base_url, "/api/v1/ota/catalogs")
        assert st == 200
        assert cats["ok"] is True
        assert cats["revision"] == "0"
        assert "catalogs" in cats and "design_rules" in cats["catalogs"]

        # GET /api/v1/ota/status
        st, ota_st = _http_json(base_url, "/api/v1/ota/status")
        assert st == 200
        assert ota_st["store_enabled"] is True
        assert ota_st["require_signature"] is True
        assert ota_st["remote_sync"]["configured"] is False

        # POST /api/v1/ota/apply rejects unsigned packs by default (require_signature=True)
        pack = {
            "schema_version": 1,
            "pack_id": "bridge-pack",
            "revision": "2026.07.1",
            "domains": {
                "numeric_rules": {"design_rules": {"drop_error_pct": 3.5}},
                "protection_and_audit": {
                    "esd_catalog": [{"mpn": "OTA_TVS_5V", "v_rwm": 5.0}],
                },
            },
        }
        st_unsigned, unsigned_res = _http_json(
            base_url, "/api/v1/ota/apply", method="POST", body={"pack": pack}
        )
        assert st_unsigned == 403
        assert unsigned_res["error_code"] == "OTA_SIGNATURE_INVALID"

        # Untrusted HTTP request body cannot downgrade require_signature=False
        st_downgrade, downgrade_res = _http_json(
            base_url,
            "/api/v1/ota/apply",
            method="POST",
            body={"pack": pack, "require_signature": False},
        )
        assert st_downgrade == 403
        assert downgrade_res["error_code"] == "OTA_SIGNATURE_REQUIRED"

        # Signed pack succeeds
        sig = sign_ota_pack(pack, seed)
        st, applied = _http_json(
            base_url,
            "/api/v1/ota/apply",
            method="POST",
            body={"pack": pack, "signature": sig},
        )
        assert st == 200
        assert applied["ok"] is True
        assert applied["persisted"] is True
        assert applied["revision"] == "2026.07.1"

        # Health and /api/v1/ota/catalogs now reflect revision 2026.07.1
        st, health2 = _http_json(base_url, "/health")
        assert health2["ota_catalog_revision"] == "2026.07.1"

        st, cats2 = _http_json(base_url, "/api/v1/ota/catalogs")
        assert cats2["revision"] == "2026.07.1"
        assert cats2["catalogs"]["design_rules"]["drop_error_pct"] == pytest.approx(3.5)
        assert cats2["catalogs"]["esd_catalog"][0]["mpn"] == "OTA_TVS_5V"

        # Invalid signature -> 403
        st, bad_sig = _http_json(
            base_url,
            "/api/v1/ota/apply",
            method="POST",
            body={"pack": pack, "signature": "not-valid-b64", "require_signature": True},
        )
        assert st == 403
        assert bad_sig["error_code"] == "OTA_SIGNATURE_INVALID"

        # POST /api/v1/ota/sync (unconfigured) -> clean structured response
        st, sync_res = _http_json(base_url, "/api/v1/ota/sync", method="POST", body={})
        assert st == 200
        assert sync_res["ok"] is False
        assert sync_res["status"] == "unconfigured"

        # POST /api/v1/ota/sync with http:// -> 403
        st, sync_http = _http_json(
            base_url,
            "/api/v1/ota/sync",
            method="POST",
            body={"url": "http://evil.example/ota.json"},
        )
        assert st == 403
        assert sync_http["error_code"] == "OTA_SYNC_HTTPS_REQUIRED"

        # POST /api/v1/ota/rollback -> back to revision "0"
        st, rb = _http_json(base_url, "/api/v1/ota/rollback", method="POST", body={})
        assert st == 200
        assert rb["ok"] is True
        assert rb["rolled_back"] is True
        assert rb["revision"] == "0"
    finally:
        server.shutdown()
        server.server_close()


# ---------------------------------------------------------------------------
# 5. OTA Remote Sync SSRF, Redirect, pack_url & Error-Sanitization Guardrails
# ---------------------------------------------------------------------------


@pytest.mark.integration
def test_ota_sync_rejects_non_public_hosts_ips_and_userinfo_before_connecting(tmp_path: Path):
    """POST /api/v1/ota/sync must block loopback/private/link-local/metadata/userinfo URLs."""
    # Start a real local TCP probe socket to verify zero connections are attempted.
    probe_sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    probe_sock.bind(("127.0.0.1", 0))
    probe_sock.listen(5)
    probe_sock.settimeout(0.05)
    probe_port = probe_sock.getsockname()[1]
    probe_hits: list[tuple[str, int]] = []
    stop_probe = threading.Event()

    def _accept_loop() -> None:
        while not stop_probe.is_set():
            try:
                conn, addr = probe_sock.accept()
                probe_hits.append(addr)
                conn.close()
            except TimeoutError:
                continue
            except OSError:
                break

    probe_thread = threading.Thread(target=_accept_loop, daemon=True)
    probe_thread.start()

    seed, pub = ed25519_generate_keypair()
    del seed
    pub_b64 = base64.b64encode(pub).decode("ascii")
    catalog_store = OtaCatalogStore(tmp_path / "ota", public_key_raw_b64=pub_b64)
    server = create_bridge_server(
        host="127.0.0.1",
        port=0,
        ota_root=tmp_path / "ota",
        ota_catalog_store=catalog_store,
        quiet=True,
    )
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base_url = f"http://127.0.0.1:{server.port}"
    try:
        blocked_urls = [
            f"https://127.0.0.1:{probe_port}/probe",
            f"https://[::1]:{probe_port}/probe",
            f"https://[::ffff:127.0.0.1]:{probe_port}/probe",
            f"https://localhost:{probe_port}/probe",
            "https://sub.localhost/manifest.json",
            "https://10.0.0.1/manifest.json",
            "https://172.16.0.5/manifest.json",
            "https://192.168.1.10/manifest.json",
            "https://169.254.169.254/latest/meta-data/",
            "https://0.0.0.0/manifest.json",
            "https://224.0.0.1/manifest.json",
            "https://metadata.google.internal/computeMetadata/v1/",
            "https://metadata.goog./computeMetadata/v1/",
            "https://instance-data/latest/meta-data/",
            "https://user:pass@example.com/manifest.json",
            "https://token@example.com/manifest.json",
        ]
        for target in blocked_urls:
            st, res = _http_json(
                base_url,
                "/api/v1/ota/sync",
                method="POST",
                body={"url": target},
            )
            assert st == 400, (target, st, res)
            assert res["ok"] is False
            assert res["error_code"] == "OTA_SYNC_INVALID_URL", (target, res)

        assert probe_hits == []
    finally:
        stop_probe.set()
        probe_sock.close()
        probe_thread.join(timeout=2.0)
        server.shutdown()
        server.server_close()


def test_validate_remote_url_checks_all_dns_records_and_ipv4_mapped_v6(
    monkeypatch: pytest.MonkeyPatch,
):
    """Multi-record DNS rebinding must fail if ANY A/AAAA record is non-public."""

    def _mixed_ipv4_getaddrinfo(host: str, port: int, **_kwargs: Any):
        assert host == "rebind.example.test"
        return [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port)),
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("127.0.0.1", port)),
        ]

    monkeypatch.setattr(socket, "getaddrinfo", _mixed_ipv4_getaddrinfo)
    with pytest.raises(OtaCatalogStoreError) as exc_v4:
        _validate_remote_url(
            "https://rebind.example.test/manifest.json",
            require_https=True,
            allow_http_tests=False,
        )
    assert exc_v4.value.code == "OTA_SYNC_INVALID_URL"

    def _mixed_v4mapped_getaddrinfo(host: str, port: int, **_kwargs: Any):
        assert host == "rebind6.example.test"
        return [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port)),
            (socket.AF_INET6, socket.SOCK_STREAM, 6, "", ("::ffff:10.0.0.5", port, 0, 0)),
        ]

    monkeypatch.setattr(socket, "getaddrinfo", _mixed_v4mapped_getaddrinfo)
    with pytest.raises(OtaCatalogStoreError) as exc_v6:
        _validate_remote_url(
            "https://rebind6.example.test/manifest.json",
            require_https=True,
            allow_http_tests=False,
        )
    assert exc_v6.value.code == "OTA_SYNC_INVALID_URL"

    def _public_only_getaddrinfo(host: str, port: int, **_kwargs: Any):
        assert host == "public.example.test"
        return [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.216.34", port)),
            (socket.AF_INET6, socket.SOCK_STREAM, 6, "", ("2606:2800:220:1::", port, 0, 0)),
        ]

    monkeypatch.setattr(socket, "getaddrinfo", _public_only_getaddrinfo)
    validated = _validate_remote_url(
        "https://public.example.test/manifest.json",
        require_https=True,
        allow_http_tests=False,
    )
    assert validated == "https://public.example.test/manifest.json"


@pytest.mark.integration
def test_redirect_handler_blocks_https_downgrade_loopback_and_excess_hops():
    """3xx redirects must not downgrade HTTPS->HTTP, target loopback/metadata, or exceed hop cap."""
    handler = _ValidatedRedirectHandler(require_https=True, allow_http_tests=False)
    https_req = urllib.request.Request("https://cdn.example.com/ota/manifest.json")

    # 1. HTTPS -> HTTP downgrade blocked even if target host is public
    with pytest.raises(OtaCatalogStoreError) as exc_down:
        handler.redirect_request(
            https_req, None, 302, "Found", {}, "http://cdn.example.com/ota/manifest.json"
        )
    assert exc_down.value.code == "OTA_SYNC_HTTPS_REQUIRED"

    # 2. HTTPS -> HTTP downgrade blocked even when allow_http_tests=True
    handler_test = _ValidatedRedirectHandler(require_https=True, allow_http_tests=True)
    with pytest.raises(OtaCatalogStoreError) as exc_down_test:
        handler_test.redirect_request(
            https_req, None, 302, "Found", {}, "http://127.0.0.1:8080/internal-canary"
        )
    assert exc_down_test.value.code == "OTA_SYNC_HTTPS_REQUIRED"

    # 3. HTTPS -> loopback HTTPS redirect blocked
    handler_loop = _ValidatedRedirectHandler(require_https=True, allow_http_tests=False)
    with pytest.raises(OtaCatalogStoreError) as exc_loop:
        handler_loop.redirect_request(
            https_req, None, 302, "Found", {}, "https://127.0.0.1:8443/internal"
        )
    assert exc_loop.value.code == "OTA_SYNC_INVALID_URL"

    # 4. HTTPS -> link-local metadata redirect blocked
    handler_meta = _ValidatedRedirectHandler(require_https=True, allow_http_tests=False)
    with pytest.raises(OtaCatalogStoreError) as exc_meta:
        handler_meta.redirect_request(
            https_req, None, 302, "Found", {}, "https://169.254.169.254/latest/meta-data/"
        )
    assert exc_meta.value.code == "OTA_SYNC_INVALID_URL"

    # 5. Live HTTP test server redirect to blocked metadata host fails before connecting
    canary_hits: list[str] = []

    class _RedirectHandler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            if self.path == "/redirect-meta":
                self.send_response(302)
                self.send_header("Location", "http://metadata.google.internal/computeMetadata/v1/")
                self.end_headers()
                return
            if self.path.startswith("/loop/"):
                step = int(self.path.rsplit("/", 1)[1])
                self.send_response(302)
                self.send_header("Location", f"/loop/{step + 1}")
                self.end_headers()
                return
            canary_hits.append(self.path)
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"{}")

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            del format, args

    httpd = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _RedirectHandler)
    port = httpd.server_address[1]
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    try:
        with pytest.raises(OtaCatalogStoreError) as exc_live_meta:
            _default_http_fetch_conditional(
                f"http://127.0.0.1:{port}/redirect-meta",
                timeout_s=2.0,
                max_bytes=4096,
                require_https=False,
                allow_http_tests=True,
            )
        assert exc_live_meta.value.code == "OTA_SYNC_INVALID_URL"

        # Redirect loop capped at MAX_OTA_REDIRECTS
        with pytest.raises(OtaCatalogStoreError) as exc_cap:
            _default_http_fetch_conditional(
                f"http://127.0.0.1:{port}/loop/0",
                timeout_s=2.0,
                max_bytes=4096,
                require_https=False,
                allow_http_tests=True,
            )
        assert exc_cap.value.code == "OTA_SYNC_INVALID_URL"
        assert str(MAX_OTA_REDIRECTS) in str(exc_cap.value)
        assert canary_hits == []
    finally:
        httpd.shutdown()
        httpd.server_close()


def test_remote_sync_blocks_unsigned_and_cross_origin_pack_url_before_fetch(tmp_path: Path):
    """pack_url must not be fetched if manifest lacks signature or points cross-origin."""
    seed, pub = ed25519_generate_keypair()
    pub_b64 = base64.b64encode(pub).decode("ascii")
    reg = OtaCatalogRegistry()
    store = OtaCatalogStore(
        tmp_path / "ota-pack-guard",
        registry=reg,
        require_signature=True,
        public_key_raw_b64=pub_b64,
    )

    pack = {
        "schema_version": 1,
        "pack_id": "guard-pack",
        "revision": "2026.09.1",
        "domains": {"numeric_rules": {"padcheck_rules": {"short_error_mm": 0.14}}},
    }
    valid_sig = sign_ota_pack(pack, seed)

    # 1. Unsigned manifest with pack_url -> rejected BEFORE fetching pack_url
    fetched_unsigned: list[str] = []
    unsigned_manifest = json.dumps(
        {
            "pack_url": "https://cdn.example.com/ota/unsigned-pack-canary.json",
            "sha256": "0" * 64,
        }
    ).encode("utf-8")

    def _unsigned_fetcher(url: str, _t: float, _m: int) -> bytes:
        fetched_unsigned.append(url)
        if url.endswith("manifest.json"):
            return unsigned_manifest
        raise AssertionError(f"pack_url must not be fetched for unsigned manifest: {url}")

    client_unsigned = OtaRemoteSyncClient(
        OtaRemoteSyncConfig(
            manifest_url="https://cdn.example.com/ota/manifest.json",
            require_https=True,
            require_signature=True,
            public_key_raw_b64=pub_b64,
        ),
        store=store,
        fetcher=_unsigned_fetcher,
    )
    with pytest.raises(OtaCatalogStoreError) as exc_unsigned:
        client_unsigned.sync()
    assert exc_unsigned.value.code == "OTA_SIGNATURE_INVALID"
    assert fetched_unsigned == ["https://cdn.example.com/ota/manifest.json"]

    # 2. Cross-origin pack_url -> rejected BEFORE fetching pack_url
    fetched_cross: list[str] = []
    cross_origin_manifest = json.dumps(
        {
            "pack_url": "https://other.example.com/ota/pack.json",
            "signature": valid_sig,
        }
    ).encode("utf-8")

    def _cross_fetcher(url: str, _t: float, _m: int) -> bytes:
        fetched_cross.append(url)
        if url.endswith("manifest.json"):
            return cross_origin_manifest
        raise AssertionError(f"cross-origin pack_url must not be fetched: {url}")

    client_cross = OtaRemoteSyncClient(
        OtaRemoteSyncConfig(
            manifest_url="https://cdn.example.com/ota/manifest.json",
            require_https=True,
            require_signature=True,
            public_key_raw_b64=pub_b64,
        ),
        store=store,
        fetcher=_cross_fetcher,
    )
    with pytest.raises(OtaCatalogStoreError) as exc_cross:
        client_cross.sync()
    assert exc_cross.value.code == "OTA_SYNC_INVALID_URL"
    assert fetched_cross == ["https://cdn.example.com/ota/manifest.json"]


@pytest.mark.integration
def test_http_bridge_ota_sync_sanitizes_internal_errors(tmp_path: Path):
    """POST /api/v1/ota/sync must not echo raw network errors or unknown non-OTA JSON keys."""
    _seed, pub = ed25519_generate_keypair()
    pub_b64 = base64.b64encode(pub).decode("ascii")
    store = OtaCatalogStore(tmp_path / "ota-err", public_key_raw_b64=pub_b64)

    def _failing_fetcher(url: str, _t: float, _m: int) -> bytes:
        if "neterr" in url:
            raise OtaCatalogStoreError(
                "OTA_SYNC_NETWORK_ERROR",
                "Remote OTA fetch failed: [Errno 111] Connection refused to 10.0.0.42:8080",
            )
        return json.dumps({"secret_internal_token": "xyz", "db_dsn": "postgres://..."}).encode(
            "utf-8"
        )

    sync_client = OtaRemoteSyncClient(
        OtaRemoteSyncConfig(
            manifest_url="https://cdn.example.com/ota/manifest.json",
            require_https=True,
            require_signature=True,
            public_key_raw_b64=pub_b64,
        ),
        store=store,
        fetcher=_failing_fetcher,
    )
    server = create_bridge_server(
        host="127.0.0.1",
        port=0,
        ota_root=tmp_path / "ota-err",
        ota_catalog_store=store,
        ota_sync_client=sync_client,
        quiet=True,
    )
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base_url = f"http://127.0.0.1:{server.port}"
    try:
        st_net, res_net = _http_json(
            base_url,
            "/api/v1/ota/sync",
            method="POST",
            body={"url": "https://cdn.example.com/neterr"},
        )
        assert st_net == 400
        assert res_net["error_code"] == "OTA_SYNC_NETWORK_ERROR"
        assert "10.0.0.42" not in res_net["error"]
        assert "Connection refused" not in res_net["error"]

        st_val, res_val = _http_json(
            base_url,
            "/api/v1/ota/sync",
            method="POST",
            body={"url": "https://cdn.example.com/non-ota-json"},
        )
        assert st_val == 400
        assert res_val["error_code"] == "OTA_VALIDATION_FAILED"
        assert "secret_internal_token" not in res_val["error"]
        assert "db_dsn" not in res_val["error"]
    finally:
        server.shutdown()
        server.server_close()

