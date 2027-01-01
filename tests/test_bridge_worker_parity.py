"""Cross-mode parity tests between in-process and isolated worker bridge analysis.

Verifies identical behavior between `_compute_full_analysis_payload` and
`_analyze_cached_board_via_worker` across all five drift areas:
1. Findings synthesis (IR, via, return-path, rail-drop, patch linking, deduplication).
2. Hotspot spatial merging and rich hotspot/via descriptions.
3. `rp_merge_tag` return-path cache keys and `merge_radius_mm` plugin forwarding.
4. All eight impedance rule overrides forwarded to `_scan_board_impedance_cached`.
5. `include_layout_summary_text=True` summary finalization with injectable assessment hook.
Plus round-trip fidelity of shared `HeatSourceSpec` and `ThermalMaterialProps` serializers.
"""

from __future__ import annotations

from typing import Any

import pytest

from eprjphys.adapters import load_board
from eprjphys.core.intent import draft_power_intent_from_board
from eprjphys.demo import demo_board_path
from eprjphys.pipeline import compute_geometry_hash
from eprjphys.server.bridge import analysis as bridge_analysis
from eprjphys.server.bridge import worker_analysis
from eprjphys.server.bridge.analysis import _compute_full_analysis_payload
from eprjphys.server.bridge.cache import (
    BoardCache,
    CachedBoardEntry,
    _ImpedanceCache,
    _LayoutAuditCache,
    _ReturnPathCache,
)
from eprjphys.server.bridge.findings import _audit_geometry_key
from eprjphys.server.bridge.postprocess import (
    _build_rp_cache_key,
    _extract_impedance_overrides,
    _serialize_heat_sources,
    _serialize_thermal_materials,
)
from eprjphys.server.bridge.worker_analysis import _analyze_cached_board_via_worker
from eprjphys.solvers.plugin_contract import (
    ReturnPathPlugin,
    _coerce_heat_sources,
    _coerce_materials,
    board_geometry_to_dict,
    serialize_solver_result,
)
from eprjphys.solvers.return_path import BoardReturnPathReport
from eprjphys.solvers.thermal_25d import (
    HeatSourceSpec,
    InterconnectConfig,
    PadContactGroups,
    ThermalMaterialProps,
)
from eprjphys.solvers.worker_frame import PreparedBoard
from eprjphys.solvers.worker_runner import TerminableSolverRunner


def _make_demo_entry(token: str = "parity_tok") -> tuple[BoardCache, CachedBoardEntry]:
    board = load_board(demo_board_path())
    intent = draft_power_intent_from_board(board)
    bcache = BoardCache()
    entry = CachedBoardEntry(token, "demo.epro2", board, intent)
    entry.geometry_hash = compute_geometry_hash(board)
    bcache.put(entry)
    return bcache, entry


def test_cross_mode_parity_findings_hotspots_vias_and_layout_summary() -> None:
    """In-process and isolated worker modes produce matching hotspots, vias, findings,
    patch links, deduplicated fixes, and layout summary text for identical inputs.
    """
    bcache_in, entry_in = _make_demo_entry("inproc_tok")
    bcache_wk, entry_wk = _make_demo_entry("worker_tok")

    common_args: dict[str, Any] = {
        "target_net": "3V3",
        "srcs": ["LDO1"],
        "snks": ["U1"],
        "voltage_v": 3.3,
        "current_a": 0.5,
        "dx_mm": 0.5,
        "coupled": False,
        "skip_return_path": False,
        "ambient_temp_c": 25.0,
        "force_refresh": True,
        "return_path_cache": _ReturnPathCache(),
        "impedance_cache": _ImpedanceCache(),
        "layout_audit_cache": _LayoutAuditCache(),
    }
    inproc_full, _ = _compute_full_analysis_payload(entry_in, **common_args)

    runner = TerminableSolverRunner(
        max_workers=1,
        default_timeout_ms=60_000,
        max_timeout_ms=60_000,
        max_output_bytes=32_000_000,
    )
    try:
        prepared = PreparedBoard(board_geometry_to_dict(entry_wk.board))
        worker_res = _analyze_cached_board_via_worker(
            bcache_wk,
            {
                "board_token": "worker_tok",
                "net": "3V3",
                "source_refs": ["LDO1"],
                "sink_refs": ["U1"],
                "voltage_v": 3.3,
                "current_a": 0.5,
                "dx_mm": 0.5,
                "coupled": False,
                "top_n": 100,
                "force_refresh": True,
            },
            solver_runner=runner,
            return_path_cache=_ReturnPathCache(),
            impedance_cache=_ImpedanceCache(),
            layout_audit_cache=_LayoutAuditCache(),
            prepared_board=prepared,
        )
    finally:
        runner.shutdown()

    assert inproc_full["ok"] is True
    assert worker_res["ok"] is True
    assert worker_res["summary"]["worker_isolated"] is True
    assert inproc_full["summary"]["worker_isolated"] is False

    # 1. Merged, richly described hotspots match identically.
    assert worker_res["hotspots"] == inproc_full["hotspots"]
    assert worker_res["hotspots"], "Expected non-empty hotspots on demo board"
    for hs in worker_res["hotspots"]:
        assert {"severity_level", "title", "explanation", "fix_suggestion"} <= hs.keys()
        assert "reason" not in hs

    # 2. Richly described vias match identically.
    assert worker_res["overloaded_vias"] == inproc_full["overloaded_vias"]
    for v in worker_res["overloaded_vias"]:
        assert {"status", "severity_level", "title", "explanation", "fix_suggestion"} <= v.keys()

    # 3. Unified findings list (IR, via, return-path, rail-drop, patch links, dedupe, layout) matches.
    assert worker_res["findings"] == inproc_full["findings"]
    assert worker_res["patches"] == inproc_full["patches"]

    # 4. Summary health, layout summary text, and top actions match identically.
    for key in (
        "health_level",
        "overall_summary",
        "top_actions",
        "layout_findings_count",
        "overloaded_vias_count",
        "warning_vias_count",
        "total_vias_count",
        "split_crossings_count",
        "proposed_patches_count",
    ):
        assert worker_res["summary"][key] == inproc_full["summary"][key], f"Mismatch on summary.{key}"

    if worker_res["summary"]["layout_findings_count"] > 0:
        expected_snippet = (
            f"全板另有 {worker_res['summary']['layout_findings_count']} 处布线需要复核。"
        )
        assert expected_snippet in worker_res["summary"]["overall_summary"]
        assert expected_snippet in inproc_full["summary"]["overall_summary"]


def test_rp_merge_tag_cache_key_and_merge_radius_forwarding(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify worker mode includes `rp_merge_tag` in return-path cache keys and forwards
    `merge_radius_mm` through `ReturnPathPlugin.execute` into `scan_board_return_paths`.
    """
    bcache, entry = _make_demo_entry("rp_merge_tok")
    rp_cache = _ReturnPathCache()
    audit_key = _audit_geometry_key(entry.geometry_hash, entry.intent)

    # Pre-populate default-radius (3.0 mm) cache entry; custom radius 5.5 mm must NOT hit it.
    default_key = _build_rp_cache_key(audit_key, perf_active=False, rp_merge_radius_mm=3.0)
    custom_key = _build_rp_cache_key(audit_key, perf_active=False, rp_merge_radius_mm=5.5)
    assert default_key == audit_key
    assert custom_key == f"{audit_key}:m5.50"
    rp_cache.put(
        default_key,
        BoardReturnPathReport(board_name=entry.board.name, scanned_nets=[], crossings=[]),
    )

    seen_rp_payloads: list[dict[str, Any]] = []

    class _StubRunner:
        max_workers = 1
        active_workers = 0

        def run(self, plugin_id: str, action: str, payload: Any, **kwargs: Any) -> Any:
            if (plugin_id, action) == ("dc_ir_25d", "solve_from_board"):
                return {
                    "dx_mm": 0.5,
                    "max_ir_drop_v": 0.01,
                    "reference_voltage_v": 3.3,
                    "peak_current_density_a_per_mm2": 1.0,
                    "island_count": 1,
                    "solver_used": "stub",
                    "hotspots": [],
                    "via_currents": [],
                    "skipped_sinks": [],
                    "sink_voltages_v": {"U1": 3.29},
                }
            if (plugin_id, action) == ("return_path", "scan_board"):
                seen_rp_payloads.append(dict(payload))
                return serialize_solver_result(
                    BoardReturnPathReport(
                        board_name=entry.board.name,
                        scanned_nets=["USB_DP"],
                        crossings=[],
                    )
                )
            raise AssertionError(f"Unexpected worker call: {(plugin_id, action)}")

    prepared = PreparedBoard(board_geometry_to_dict(entry.board))
    res = _analyze_cached_board_via_worker(
        bcache,
        {
            "board_token": "rp_merge_tok",
            "net": "3V3",
            "source_refs": ["LDO1"],
            "sink_refs": ["U1"],
            "voltage_v": 3.3,
            "current_a": 0.1,
            "dx_mm": 0.5,
            "rule_overrides": {"return_path_merge_radius_mm": 5.5},
        },
        solver_runner=_StubRunner(),  # type: ignore[arg-type]
        return_path_cache=rp_cache,
        prepared_board=prepared,
        precomputed_safe_current={},
    )
    assert res["ok"] is True
    assert len(seen_rp_payloads) == 1
    assert seen_rp_payloads[0]["merge_radius_mm"] == pytest.approx(5.5)
    assert rp_cache.get(custom_key) is not None

    # Verify ReturnPathPlugin.execute forwards merge_radius_mm into scan_board_return_paths.
    forwarded: list[dict[str, Any]] = []

    def _fake_scan(board: Any, **kwargs: Any) -> BoardReturnPathReport:
        forwarded.append(kwargs)
        return BoardReturnPathReport(board_name=board.name, scanned_nets=[], crossings=[])

    monkeypatch.setattr("eprjphys.solvers.plugin_contract.scan_board_return_paths", _fake_scan)
    plugin = ReturnPathPlugin()
    plugin.execute("scan_board", {"board": entry.board, "merge_radius_mm": 7.25})
    assert len(forwarded) == 1
    assert forwarded[0]["merge_radius_mm"] == pytest.approx(7.25)


def test_all_eight_impedance_overrides_forwarded_in_both_modes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify all 8 impedance rule_overrides keys are forwarded identically in both modes."""
    eight_overrides = {
        "default_er": 4.2,
        "se_target_ohm": 55.0,
        "dp_target_ohm": 95.0,
        "dp_override_protocol": "usb2",
        "tolerance_pct": 8.0,
        "max_skew_ps": 12.5,
        "include_soldermask": False,
        "detect_cpwg": True,
    }
    assert _extract_impedance_overrides({**eight_overrides, "unrelated_key": 123}) == eight_overrides

    bcache_in, entry_in = _make_demo_entry("imp_in_tok")
    bcache_wk, entry_wk = _make_demo_entry("imp_wk_tok")

    inproc_imp_kwargs: list[dict[str, Any]] = []
    worker_imp_kwargs: list[dict[str, Any]] = []

    orig_inproc_scan = bridge_analysis._scan_board_impedance_cached
    orig_worker_scan = worker_analysis._scan_board_impedance_cached

    def _spy_inproc(*args: Any, **kwargs: Any) -> Any:
        inproc_imp_kwargs.append(
            {k: v for k, v in kwargs.items() if k in eight_overrides}
        )
        return orig_inproc_scan(*args, **kwargs)

    def _spy_worker(*args: Any, **kwargs: Any) -> Any:
        worker_imp_kwargs.append(
            {k: v for k, v in kwargs.items() if k in eight_overrides}
        )
        return orig_worker_scan(*args, **kwargs)

    monkeypatch.setattr(bridge_analysis, "_scan_board_impedance_cached", _spy_inproc)
    monkeypatch.setattr(worker_analysis, "_scan_board_impedance_cached", _spy_worker)

    _compute_full_analysis_payload(
        entry_in,
        target_net="3V3",
        srcs=["LDO1"],
        snks=["U1"],
        voltage_v=3.3,
        current_a=0.1,
        dx_mm=0.5,
        coupled=False,
        skip_return_path=False,
        ambient_temp_c=25.0,
        force_refresh=True,
        return_path_cache=_ReturnPathCache(),
        impedance_cache=_ImpedanceCache(),
        layout_audit_cache=_LayoutAuditCache(),
        rule_overrides=eight_overrides,
    )

    class _StubRunner:
        max_workers = 1
        active_workers = 0

        def run(self, plugin_id: str, action: str, payload: Any, **kwargs: Any) -> Any:
            if (plugin_id, action) == ("dc_ir_25d", "solve_from_board"):
                return {
                    "dx_mm": 0.5,
                    "max_ir_drop_v": 0.01,
                    "reference_voltage_v": 3.3,
                    "peak_current_density_a_per_mm2": 1.0,
                    "island_count": 1,
                    "solver_used": "stub",
                    "hotspots": [],
                    "via_currents": [],
                    "skipped_sinks": [],
                }
            if (plugin_id, action) == ("return_path", "scan_board"):
                return serialize_solver_result(
                    BoardReturnPathReport(board_name=entry_wk.board.name, scanned_nets=[], crossings=[])
                )
            raise AssertionError(f"Unexpected worker call: {(plugin_id, action)}")

    prepared = PreparedBoard(board_geometry_to_dict(entry_wk.board))
    _analyze_cached_board_via_worker(
        bcache_wk,
        {
            "board_token": "imp_wk_tok",
            "net": "3V3",
            "source_refs": ["LDO1"],
            "sink_refs": ["U1"],
            "voltage_v": 3.3,
            "current_a": 0.1,
            "dx_mm": 0.5,
            "rule_overrides": eight_overrides,
        },
        solver_runner=_StubRunner(),  # type: ignore[arg-type]
        return_path_cache=_ReturnPathCache(),
        impedance_cache=_ImpedanceCache(),
        layout_audit_cache=_LayoutAuditCache(),
        prepared_board=prepared,
        precomputed_safe_current={},
    )

    assert inproc_imp_kwargs == [eight_overrides]
    assert worker_imp_kwargs == [eight_overrides]


def test_shared_thermal_serializers_round_trip() -> None:
    """Verify `_serialize_heat_sources` and `_serialize_thermal_materials` round-trip
    losslessly through `plugin_contract._coerce_heat_sources` and `_coerce_materials`.
    """
    hs = HeatSourceSpec(
        name="U1",
        layer="TopLayer",
        region=(10.0, 20.0, 15.0, 25.0),
        power_w=1.75,
        theta_jb_c_per_w=12.0,
        theta_jc_c_per_w=4.5,
        heatsink_rth_c_per_w=8.0,
        tj_max_c=125.0,
        body_area_mm2=25.0,
        epad_region=(11.0, 21.0, 14.0, 24.0),
        theta_ja_c_per_w=38.0,
        jesd51_footprint_coupling=True,
        contact_wkb_hex="0103000000",
        theta_jc_bottom_c_per_w=2.5,
        psi_jt_c_per_w=1.2,
        psi_jb_c_per_w=9.5,
        pad_groups=PadContactGroups(
            package_kind="qfn",
            epad_area_mm2=9.0,
            lead_count=16,
            lead_area_mm2=4.0,
            lead_pad_wkbs=("aabb", "ccdd"),
        ),
        interconnect=InterconnectConfig(
            solder_k_w_per_mk=60.0,
            stencil_coverage=0.8,
            leadframe_alloy="alloy42",
        ),
    )
    serialized_hs = _serialize_heat_sources([hs])
    (restored_hs,) = _coerce_heat_sources(serialized_hs)
    assert restored_hs.name == hs.name
    assert restored_hs.layer == hs.layer
    assert restored_hs.region == hs.region
    assert restored_hs.power_w == pytest.approx(hs.power_w)
    assert restored_hs.epad_region == hs.epad_region
    assert restored_hs.theta_ja_c_per_w == pytest.approx(hs.theta_ja_c_per_w)
    assert restored_hs.psi_jt_c_per_w == pytest.approx(hs.psi_jt_c_per_w)
    assert restored_hs.pad_groups == hs.pad_groups
    assert restored_hs.interconnect == hs.interconnect

    mats = ThermalMaterialProps(
        k_cu_w_per_mk=385.0,
        k_fr4_xy_w_per_mk=0.8,
        k_fr4_z_w_per_mk=0.3,
        h_conv_top_w_per_m2k=14.0,
        h_conv_bottom_w_per_m2k=10.0,
        emissivity=0.9,
        include_radiation=True,
        use_temp_dependent_convection=False,
        convection_char_length_m=0.05,
        convection_orientation="horizontal",
        airflow_m_per_s=2.0,
        airflow_side="top",
        forced_h_conv_top_override_w_per_m2k=25.0,
        forced_h_conv_bottom_override_w_per_m2k=12.0,
        coating_top_m2k_per_w=0.0001,
        coating_bottom_m2k_per_w=0.0002,
        small_board_convection=True,
        _coated_signature=((0, "solder_mask", 2.5e-5, 0.9, 0.25),),
    )
    serialized_mats = _serialize_thermal_materials(mats)
    restored_mats = _coerce_materials(serialized_mats)
    assert restored_mats is not None
    assert restored_mats.k_cu_w_per_mk == pytest.approx(mats.k_cu_w_per_mk)
    assert restored_mats.airflow_m_per_s == pytest.approx(mats.airflow_m_per_s)
    assert restored_mats.airflow_side == mats.airflow_side
    assert restored_mats.coating_top_m2k_per_w == pytest.approx(mats.coating_top_m2k_per_w)
    assert restored_mats.small_board_convection is True
    assert restored_mats._coated_signature == mats._coated_signature
