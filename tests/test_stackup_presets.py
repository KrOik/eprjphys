"""Unit tests for JLCPCB stackup preset catalog, auto-detection, and application."""

from __future__ import annotations

import math

import pytest

from eprjphys.core.ir import BoardGeometry, StackupLayer, TraceSegment
from eprjphys.core.stackup_presets import (
    JLC_SOLDERMASK_BETWEEN_TRACES_MM,
    JLC_SOLDERMASK_ER,
    JLC_SOLDERMASK_OVER_SUBSTRATE_MM,
    JLC_SOLDERMASK_OVER_TRACE_MM,
    PREPREG_SPECS,
    STACKUP_PRESETS,
    apply_stackup_preset,
    detect_stackup_preset,
    get_stackup_preset,
    list_stackup_presets,
    normalize_preset_id,
)
from eprjphys.core.units import MM_TO_METERS


def _board_from_preset(
    preset_id: str,
    *,
    clear_hint: bool = True,
    custom_cu_names: list[str] | None = None,
) -> BoardGeometry:
    preset = get_stackup_preset(preset_id)
    layers: list[StackupLayer] = []
    cu_i = 0
    for layer in preset.layers:
        if layer.kind == "copper":
            name = custom_cu_names[cu_i] if custom_cu_names else layer.name
            layers.append(
                StackupLayer(
                    name=name,
                    index=layer.index,
                    kind="copper",
                    thickness_m=layer.thickness_m,
                    material=layer.material,
                    layer_id=cu_i + 1,
                    thermal_k_xy_w_per_mk=layer.thermal_k_xy_w_per_mk,
                    thermal_k_z_w_per_mk=layer.thermal_k_z_w_per_mk,
                )
            )
            cu_i += 1
        else:
            layers.append(layer)
    return BoardGeometry(
        name=f"test-{preset_id}",
        stackup=layers,
        stackup_preset=None if clear_hint else preset.id,
    )


class TestCatalogCompletenessAndPhysics:
    def test_covers_all_required_layer_counts(self) -> None:
        counts = {p.layer_count for p in STACKUP_PRESETS}
        assert {1, 2, 4, 6, 8, 10, 12, 14, 16, 18, 20}.issubset(counts)

    def test_covers_all_required_board_thicknesses(self) -> None:
        thicknesses = {p.board_thickness_mm for p in STACKUP_PRESETS if p.substrate_type == "FR-4"}
        assert {0.4, 0.6, 0.8, 1.0, 1.2, 1.6, 2.0, 2.5}.issubset(thicknesses)

    def test_covers_outer_and_inner_copper_weights(self) -> None:
        outer_weights = {p.outer_copper_oz for p in STACKUP_PRESETS if p.substrate_type == "FR-4"}
        inner_weights = {
            p.inner_copper_oz
            for p in STACKUP_PRESETS
            if p.substrate_type == "FR-4" and p.layer_count >= 4
        }
        assert {1.0, 2.0, 3.0}.issubset(outer_weights)
        assert {0.5, 1.0, 2.0}.issubset(inner_weights)

    def test_covers_fr4_aluminum_and_fpc_substrates(self) -> None:
        substrates = {p.substrate_type for p in STACKUP_PRESETS}
        assert {"FR-4", "Aluminum", "FPC"}.issubset(substrates)

        alu = get_stackup_preset("JLC011610-ALU")
        assert alu.layer_count == 1
        assert alu.substrate_type == "Aluminum"
        diels = alu.dielectric_layers()
        assert len(diels) == 2
        assert math.isclose(diels[0].thermal_k_z_w_per_mk or 0.0, 1.0, rel_tol=1e-6)
        assert (diels[1].thermal_k_xy_w_per_mk or 0.0) >= 100.0

    def test_unique_ids_and_valid_layer_invariants(self) -> None:
        ids = [p.id for p in STACKUP_PRESETS]
        assert len(ids) == len(set(ids)), "Duplicate preset IDs detected"

        for preset in STACKUP_PRESETS:
            assert preset.vendor == "JLCPCB"
            assert preset.source_url.startswith("https://jlcpcb.com/")
            assert [layer.index for layer in preset.layers] == list(range(len(preset.layers)))
            cu_layers = preset.copper_layers()
            diel_layers = preset.dielectric_layers()
            assert len(cu_layers) == preset.layer_count

            if preset.substrate_type == "FR-4":
                # Solder mask official specs
                assert math.isclose(preset.soldermask_er, JLC_SOLDERMASK_ER)
                assert math.isclose(
                    preset.soldermask_over_substrate_mm, JLC_SOLDERMASK_OVER_SUBSTRATE_MM
                )
                assert math.isclose(preset.soldermask_over_trace_mm, JLC_SOLDERMASK_OVER_TRACE_MM)
                assert math.isclose(
                    preset.soldermask_between_traces_mm, JLC_SOLDERMASK_BETWEEN_TRACES_MM
                )

                # Total thickness within JLCPCB +/-10% tolerance
                rel_err = (
                    abs(preset.total_thickness_mm - preset.board_thickness_mm)
                    / preset.board_thickness_mm
                )
                assert rel_err <= 0.10, (
                    f"{preset.id}: summed thickness {preset.total_thickness_mm}mm differs from "
                    f"nominal {preset.board_thickness_mm}mm by {rel_err:.1%}"
                )

                # Anisotropic thermal conductivity & loss tangent populated on dielectrics
                for d in diel_layers:
                    assert d.permittivity is not None and 3.5 <= d.permittivity <= 5.0
                    assert d.loss_tangent is not None and 0.01 <= d.loss_tangent <= 0.025
                    assert d.thermal_k_xy_w_per_mk is not None
                    assert d.thermal_k_z_w_per_mk is not None
                    assert d.thermal_k_xy_w_per_mk > d.thermal_k_z_w_per_mk

                # Multilayer FR-4 stackups must be strictly alternating and symmetric
                if preset.layer_count >= 4:
                    assert len(diel_layers) == preset.layer_count - 1
                    for i, layer in enumerate(preset.layers):
                        expected_kind = "copper" if i % 2 == 0 else "dielectric"
                        assert layer.kind == expected_kind, f"{preset.id} layer {i} kind mismatch"
                    d_thicks = [d.thickness_m for d in diel_layers]
                    for left, right in zip(d_thicks, reversed(d_thicks), strict=True):
                        assert math.isclose(left, right, rel_tol=1e-6), (
                            f"{preset.id} is not symmetric: {d_thicks}"
                        )

    def test_exact_official_4l_6l_8l_numbers(self) -> None:
        p4_7628 = get_stackup_preset("JLC04161H-7628")
        assert math.isclose(p4_7628.outer_prepreg_thickness_mm or 0.0, 0.2104, rel_tol=1e-4)
        assert math.isclose(p4_7628.outer_prepreg_er or 0.0, 4.4, rel_tol=1e-4)
        assert math.isclose(p4_7628.dielectric_layers()[1].thickness_m * 1e3, 1.065, rel_tol=1e-4)
        assert math.isclose(p4_7628.copper_layers()[0].thickness_m * 1e6, 35.0, rel_tol=1e-4)
        assert math.isclose(p4_7628.copper_layers()[1].thickness_m * 1e6, 15.2, rel_tol=1e-4)

        p4_3313 = get_stackup_preset("JLC04161H-3313")
        assert math.isclose(p4_3313.outer_prepreg_thickness_mm or 0.0, 0.0994, rel_tol=1e-4)
        assert math.isclose(p4_3313.outer_prepreg_er or 0.0, 4.1, rel_tol=1e-4)
        assert math.isclose(p4_3313.dielectric_layers()[1].thickness_m * 1e3, 1.265, rel_tol=1e-4)

        p8_3313 = get_stackup_preset("JLC08161H-3313")
        assert math.isclose(p8_3313.outer_prepreg_thickness_mm or 0.0, 0.0994, rel_tol=1e-4)
        assert math.isclose(p8_3313.dielectric_layers()[3].thickness_m * 1e3, 0.300, rel_tol=1e-4)

        assert PREPREG_SPECS["1080"].er == pytest.approx(3.91)
        assert PREPREG_SPECS["2116"].er == pytest.approx(4.16)
        assert PREPREG_SPECS["3313"].er == pytest.approx(4.10)
        assert PREPREG_SPECS["7628"].er == pytest.approx(4.40)


class TestLookupAliasesAndFiltering:
    @pytest.mark.parametrize(
        ("alias", "canonical"),
        [
            ("JLC04161H-2313", "JLC04161H-3313"),
            ("jlc04161h-2313", "JLC04161H-3313"),
            ("JLC04161H_2313", "JLC04161H-3313"),
            ("JLC04162H-2313", "JLC04162H-3313"),
            ("JLC06161H-2313", "JLC06161H-3313"),
            ("JLC08161H-2313", "JLC08161H-3313"),
            ("JLC10161H-2313", "JLC10161H-3313"),
            ("JLC12161H-2313", "JLC12161H-3313"),
        ],
    )
    def test_2313_alias_resolves_to_3313(self, alias: str, canonical: str) -> None:
        assert normalize_preset_id(alias) == canonical
        assert get_stackup_preset(alias).id == canonical

    def test_unknown_preset_raises_key_error(self) -> None:
        with pytest.raises(KeyError, match="Unknown JLCPCB stackup preset"):
            get_stackup_preset("JLC99999X-FAKE")

    def test_list_stackup_presets_filters(self) -> None:
        four_l_16_2oz = list_stackup_presets(
            layer_count=4, board_thickness_mm=1.6, outer_copper_oz=2.0
        )
        assert len(four_l_16_2oz) >= 4
        assert all(p.layer_count == 4 and p.outer_copper_oz == 2.0 for p in four_l_16_2oz)

        by_2313 = list_stackup_presets(layer_count=4, prepreg_family="2313")
        by_3313 = list_stackup_presets(layer_count=4, prepreg_family="3313")
        assert [p.id for p in by_2313] == [p.id for p in by_3313]
        assert len(by_3313) >= 5

        alu = list_stackup_presets(substrate_type="aluminum")
        assert len(alu) >= 4
        assert all(p.substrate_type == "Aluminum" for p in alu)


class TestAutoDetection:
    def test_explicit_board_hint_returns_full_confidence(self) -> None:
        board = _board_from_preset("JLC04161H-7628", clear_hint=False)
        res = detect_stackup_preset(board)
        assert res.preset_id == "JLC04161H-7628"
        assert res.confidence == 1.0
        assert not res.warnings
        assert "explicit_preset=JLC04161H-7628" in res.matched_features

    def test_explicit_alias_hint_resolves_canonical(self) -> None:
        board = _board_from_preset("JLC04161H-3313", clear_hint=True)
        board.stackup_preset = "JLC04161H-2313"
        res = detect_stackup_preset(board)
        assert res.preset_id == "JLC04161H-3313"
        assert res.confidence == 1.0

    def test_mismatched_hint_warns_and_falls_back(self) -> None:
        board = _board_from_preset("JLC06161H-3313", clear_hint=True)
        board.stackup_preset = "JLC04161H-7628"
        res = detect_stackup_preset(board)
        assert res.preset_id == "JLC06161H-3313"
        assert any("does not match" in w for w in res.warnings)

    @pytest.mark.parametrize(
        "preset_id",
        [
            "JLC011610",
            "JLC011610-ALU",
            "JLC021610",
            "JLC021620",
            "JLC020810",
            "JLC04161H-7628",
            "JLC04161H-3313",
            "JLC04161H-2116",
            "JLC04161H-1080",
            "JLC04162H-7628",
            "JLC04081H-3313",
            "JLC06161H-3313",
            "JLC06161H-7628",
            "JLC08161H-3313",
            "JLC08161H-7628",
            "JLC10161H-3313",
            "JLC12161H-3313",
            "JLC14161H-1080",
            "JLC16161H-1080",
            "JLC18161H-10806",
            "JLC20201H-1080",
            "JLC0201H0-FPC",
        ],
    )
    def test_round_trip_geometric_detection(self, preset_id: str) -> None:
        board = _board_from_preset(preset_id, clear_hint=True)
        res = detect_stackup_preset(board)
        assert res.preset_id == preset_id
        assert res.confidence >= 0.85

    def test_real_jlc_epro2_layer_phys_detection(self) -> None:
        """Simulate real JLC .epro2 LAYER_PHYS with 0.598mil inner Cu and material strings."""
        board = BoardGeometry(
            name="real-jlc-4l",
            stackup=[
                StackupLayer(
                    "TopLayer", 0, "copper", 0.0350 * MM_TO_METERS, "Outer layer thickness 1oz"
                ),
                StackupLayer(
                    "PP1",
                    1,
                    "dielectric",
                    0.2104 * MM_TO_METERS,
                    "7628 RC49% 8.6mil",
                    permittivity=4.5,
                ),
                StackupLayer("Inner1", 2, "copper", 0.01519 * MM_TO_METERS, "Inner 0.5oz"),
                StackupLayer(
                    "Core1",
                    3,
                    "dielectric",
                    1.0650 * MM_TO_METERS,
                    "1.1mm H/HOZ Copper",
                    permittivity=4.5,
                ),
                StackupLayer("Inner2", 4, "copper", 0.01519 * MM_TO_METERS, "Inner 0.5oz"),
                StackupLayer(
                    "PP2",
                    5,
                    "dielectric",
                    0.2104 * MM_TO_METERS,
                    "7628 RC49% 8.6mil",
                    permittivity=4.5,
                ),
                StackupLayer(
                    "BottomLayer", 6, "copper", 0.0350 * MM_TO_METERS, "Outer layer thickness 1oz"
                ),
            ],
        )
        res = detect_stackup_preset(board)
        assert res.preset_id == "JLC04161H-7628"
        assert res.confidence >= 0.90
        assert res.inferred_outer_copper_oz == 1.0
        assert res.inferred_inner_copper_oz == 0.5
        assert "material_prepreg=7628" in res.matched_features

    def test_synthetic_demo_nominal_17_5um_inner_cu_detection(self) -> None:
        """Recognize 17.5um nominal 0.5oz inner copper and 0.20mm/1.00mm demo stackup."""
        board = BoardGeometry(
            name="demo-4l",
            stackup=[
                StackupLayer("TopLayer", 0, "copper", 35.0e-6, "copper"),
                StackupLayer("Dielectric1", 1, "dielectric", 0.20e-3, "FR-4", permittivity=4.5),
                StackupLayer("InnerLayer1", 2, "copper", 17.5e-6, "copper"),
                StackupLayer("Dielectric2", 3, "dielectric", 1.00e-3, "FR-4", permittivity=4.5),
                StackupLayer("InnerLayer2", 4, "copper", 17.5e-6, "copper"),
                StackupLayer("Dielectric3", 5, "dielectric", 0.20e-3, "FR-4", permittivity=4.5),
                StackupLayer("BottomLayer", 6, "copper", 35.0e-6, "copper"),
            ],
        )
        res = detect_stackup_preset(board)
        assert res.preset_id == "JLC04161H-7628"
        assert res.inferred_outer_copper_oz == 1.0
        assert res.inferred_inner_copper_oz == 0.5
        assert res.confidence >= 0.80

    def test_fallback_uniform_02mm_stackup_warns_and_uses_default(self) -> None:
        board = BoardGeometry(
            name="fallback-4l",
            stackup=[
                StackupLayer("TopLayer", 0, "copper", 35.0e-6, "copper"),
                StackupLayer("D1", 1, "dielectric", 0.20e-3, "FR-4", permittivity=4.5),
                StackupLayer("In1", 2, "copper", 17.5e-6, "copper"),
                StackupLayer("D2", 3, "dielectric", 0.20e-3, "FR-4", permittivity=4.5),
                StackupLayer("In2", 4, "copper", 17.5e-6, "copper"),
                StackupLayer("D3", 5, "dielectric", 0.20e-3, "FR-4", permittivity=4.5),
                StackupLayer("BottomLayer", 6, "copper", 35.0e-6, "copper"),
            ],
        )
        res = detect_stackup_preset(board)
        assert res.preset_id == "JLC04161H-7628"
        assert res.confidence <= 0.55
        assert any("fallback" in w.lower() for w in res.warnings)
        payload = res.to_dict()
        assert payload["preset_id"] == "JLC04161H-7628"
        assert payload["inferred_layer_count"] == 4

    def test_empty_and_unsupported_layer_count_edge_cases(self) -> None:
        empty = BoardGeometry(name="empty")
        res_empty = detect_stackup_preset(empty)
        assert res_empty.preset is None
        assert res_empty.confidence == 0.0
        assert res_empty.inferred_layer_count == 0

        odd_3l = BoardGeometry(
            name="odd-3l",
            stackup=[
                StackupLayer("L1", 0, "copper", 35e-6),
                StackupLayer("D1", 1, "dielectric", 0.5e-3, "FR-4", permittivity=4.5),
                StackupLayer("L2", 2, "copper", 17.5e-6),
                StackupLayer("D2", 3, "dielectric", 0.5e-3, "FR-4", permittivity=4.5),
                StackupLayer("L3", 4, "copper", 35e-6),
            ],
        )
        res_3l = detect_stackup_preset(odd_3l)
        assert res_3l.preset is None
        assert res_3l.inferred_layer_count == 3
        assert any("3-layer" in w for w in res_3l.warnings)


class TestApplyStackupPreset:
    def test_preserves_custom_copper_names_and_layer_ids(self) -> None:
        custom_names = ["F.Cu", "GND.Plane", "PWR.Plane", "B.Cu"]
        orig = _board_from_preset("JLC04161H-7628", clear_hint=True, custom_cu_names=custom_names)
        orig.traces.append(TraceSegment("SIG", "F.Cu", (0.0, 0.0), (10.0, 0.0), 0.2))

        applied = apply_stackup_preset(orig, "JLC04161H-2313")
        assert applied is not orig
        assert applied.stackup_preset == "JLC04161H-3313"
        assert orig.stackup_preset is None  # original not mutated

        cu_layers = applied.copper_layers()
        assert [c.name for c in cu_layers] == custom_names
        assert [c.layer_id for c in cu_layers] == [1, 2, 3, 4]
        diels = [layer for layer in applied.ordered_stackup() if layer.kind == "dielectric"]
        assert math.isclose(diels[0].thickness_m * 1e3, 0.0994, rel_tol=1e-4)
        assert math.isclose(diels[0].permittivity or 0.0, 4.10, rel_tol=1e-4)
        assert len(applied.traces) == 1

    def test_layer_count_mismatch_raises_value_error(self) -> None:
        board_4l = _board_from_preset("JLC04161H-7628")
        with pytest.raises(ValueError, match="requires 6 copper layers"):
            apply_stackup_preset(board_4l, "JLC06161H-3313")
