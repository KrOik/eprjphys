"""Regression tests for precompiled regexes and OTA-keyed memoization in interface_profiles."""

from __future__ import annotations

import re

import pytest

from eprjphys.core import interface_profiles as ip
from eprjphys.core.interface_profiles import (
    _COMPILED_DATA,
    _DATA,
    _NORMALIZE_RE,
    _match_interface_profile_cached,
    _ota_profile_tables,
    match_interface_profile,
    match_interface_profile_for_component,
)
from eprjphys.core.ota_registry import (
    apply_ota_pack,
    get_active_ota_snapshot,
    ota_pack_scope,
    reset_ota_pack,
)


def test_builtin_patterns_are_precompiled_at_module_scope() -> None:
    assert isinstance(_NORMALIZE_RE, re.Pattern)
    assert len(_COMPILED_DATA) == len(_DATA) == 30
    for (raw_name, *_, raw_pattern), (comp_name, upper_name, compiled_pat) in zip(
        _DATA, _COMPILED_DATA, strict=True
    ):
        assert comp_name == raw_name
        assert upper_name == raw_name.upper()
        assert isinstance(compiled_pat, re.Pattern)
        assert compiled_pat.pattern == raw_pattern


def test_bounded_cache_limits() -> None:
    assert _match_interface_profile_cached.cache_info().maxsize == 8192
    assert _ota_profile_tables.cache_info().maxsize == 16


def test_no_raw_regex_calls_and_memoization_avoids_rescanning(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Fails if precompilation or memoization is reverted."""
    _match_interface_profile_cached.cache_clear()

    def _forbid_re(*args, **kwargs):  # pragma: no cover - should never be called
        raise AssertionError("Unexpected raw regex call during match_interface_profile")

    monkeypatch.setattr(ip.re, "compile", _forbid_re)
    monkeypatch.setattr(ip.re, "sub", _forbid_re)
    monkeypatch.setattr(ip.re, "search", _forbid_re)

    # First call (cache miss): must succeed using precompiled patterns only.
    first = match_interface_profile(net="UNMATCHED_MEMO_PROBE_NET_01")
    assert first is None
    first_usb = match_interface_profile(net="USB3_TX0_P_PROBE")
    assert first_usb is not None and first_usb.name == "usb32gen1"

    info_after_first = _match_interface_profile_cached.cache_info()
    assert info_after_first.misses == 2
    assert info_after_first.hits == 0

    # Replace split_compound_net_segments and _COMPILED_DATA to prove repeated calls
    # return from the memoization cache without rescanning patterns.
    def _forbid_split(*args, **kwargs):  # pragma: no cover - should never be called
        raise AssertionError("Repeated lookup should hit lru_cache without splitting/scanning")

    monkeypatch.setattr(ip, "split_compound_net_segments", _forbid_split)
    monkeypatch.setattr(ip, "_COMPILED_DATA", ())

    for _ in range(10):
        assert match_interface_profile(net="UNMATCHED_MEMO_PROBE_NET_01") is None
        assert match_interface_profile(net="USB3_TX0_P_PROBE") is first_usb

    info_after_repeat = _match_interface_profile_cached.cache_info()
    assert info_after_repeat.misses == 2
    assert info_after_repeat.hits == 20


def test_ota_invalidation_added_modified_reverted_and_same_default_revision() -> None:
    """Verify OTA changes invalidate cache across scopes and identical revision='1' packs."""
    probe_net = "CUSTOM_FABLINK0_P"
    assert match_interface_profile(net=probe_net) is None
    base_pcie3 = match_interface_profile(net="PCIE3_TX0_P")
    assert base_pcie3 is not None and base_pcie3.ctle_max_db == 9

    pack_v1_a = {
        "schema_version": 1,
        "domains": {
            "interfaces_and_nets": {
                "interface_profiles": [
                    {
                        "name": "custom_link",
                        "standard": "Custom Link Rev A",
                        "rate_gbps": 25.0,
                        "rise_ps": 15.0,
                        "zdiff_ohm": 90.0,
                        "pattern": "CUSTOMFABLINK",
                    }
                ],
                "rx_search": {
                    "custom_link": [10.0, 4],
                    "pcie3": [15.0, 6],
                },
            }
        },
    }
    # Distinct content, same default revision ("1").
    pack_v1_b = {
        "schema_version": 1,
        "domains": {
            "interfaces_and_nets": {
                "interface_profiles": [
                    {
                        "name": "custom_link",
                        "standard": "Custom Link Rev B",
                        "rate_gbps": 50.0,
                        "rise_ps": 9.0,
                        "zdiff_ohm": 85.0,
                        "pattern": "CUSTOMFABLINK",
                    }
                ],
                "rx_search": {
                    "custom_link": [16.0, 7],
                    "pcie3": [11.0, 5],
                },
            }
        },
    }

    with ota_pack_scope(pack_v1_a) as snap_a:
        assert snap_a.manifest.revision == "1"
        prof_a = match_interface_profile(net=probe_net)
        assert prof_a is not None
        assert prof_a.name == "custom_link"
        assert prof_a.rate_gbps == 25.0
        assert prof_a.ctle_max_db == 10.0
        assert prof_a.dfe_taps == 4
        # Repeated call hits cache and returns identical frozen instance.
        assert match_interface_profile(net=probe_net) is prof_a

        pcie3_a = match_interface_profile(net="PCIE3_TX0_P")
        assert pcie3_a is not None
        assert pcie3_a.ctle_max_db == 15.0
        assert pcie3_a.dfe_taps == 6

        # Nested scope with a distinct pack sharing default revision "1".
        with ota_pack_scope(pack_v1_b) as snap_b:
            assert snap_b.manifest.revision == "1"
            assert snap_b.sha256 != snap_a.sha256
            prof_b = match_interface_profile(net=probe_net)
            assert prof_b is not None
            assert prof_b.name == "custom_link"
            assert prof_b.rate_gbps == 50.0
            assert prof_b.target_zdiff_ohm == 85.0
            assert prof_b.ctle_max_db == 16.0
            assert prof_b.dfe_taps == 7

            pcie3_b = match_interface_profile(net="PCIE3_TX0_P")
            assert pcie3_b is not None
            assert pcie3_b.ctle_max_db == 11.0
            assert pcie3_b.dfe_taps == 5

        # Reverted back to pack_v1_a.
        assert match_interface_profile(net=probe_net) == prof_a
        assert match_interface_profile(net="PCIE3_TX0_P") == pcie3_a

    # Reverted back to built-in snapshot.
    assert match_interface_profile(net=probe_net) is None
    assert match_interface_profile(net="PCIE3_TX0_P") == base_pcie3


def test_apply_and_reset_ota_pack_invalidation_and_component_matcher() -> None:
    """Verify apply_ota_pack/reset_ota_pack invalidate both net and component matchers."""
    base_comp = match_interface_profile_for_component("RTL8211F")
    assert base_comp is not None and base_comp.name == "1000baset"
    assert base_comp.equalization == "off"

    pack = {
        "schema_version": 1,
        "domains": {
            "interfaces_and_nets": {
                "rx_search": {"1000baset": [8.0, 2]},
            }
        },
    }
    try:
        snap = apply_ota_pack(pack)
        assert get_active_ota_snapshot().sha256 == snap.sha256
        overridden_comp = match_interface_profile_for_component("RTL8211F")
        assert overridden_comp is not None
        assert overridden_comp.name == "1000baset"
        assert overridden_comp.equalization == "auto"
        assert overridden_comp.ctle_max_db == 8.0
        assert overridden_comp.dfe_taps == 2

        overridden_dev = match_interface_profile(device="RTL8211F")
        assert overridden_dev == overridden_comp
    finally:
        reset_ota_pack()

    reverted_comp = match_interface_profile_for_component("RTL8211F")
    assert reverted_comp == base_comp
    assert match_interface_profile(device="RTL8211F") == base_comp
