"""Contract tests for host-free routing execution channels."""

from __future__ import annotations

from unittest.mock import Mock

import pytest

from eprjphys.services import workbench_service
from eprjphys.services.route_dispatch import gateway_actions, prepare_execution, snapshot_digest


def _patch():
    return {
        "kind": "route_anchor_span",
        "params": {
            "lock": False,
            "tracks_mm": [
                dict(
                    net="P",
                    layer="Top Layer",
                    width_mm=0.254,
                    arcs_mm=[],
                    lines_mm=[[0, 0, 2.54, 0], [2.54, 0, 5.08, -2.54], [0, 1.27, 2.54, 1.27]],
                ),
                dict(
                    net="N", layer="Bottom Layer", width_mm=0.254, lines_mm=[[0, 2.54, 2.54, 2.54]]
                ),
            ],
            "diff_pair": {"pos_net": "P", "neg_net": "N"},
            "vias_mm": [
                dict(
                    net="P",
                    x_mm=5.08,
                    y_mm=-2.54,
                    drill_mm=0.254,
                    pad_mm=0.508,
                    start_layer="Top Layer",
                    end_layer="Bottom Layer",
                )
            ],
        },
    }


def test_gateway_compiles_mil_preserving_disjoint_lines_and_drill():
    lines, vias = gateway_actions([_patch()])
    assert lines == {
        "action": "route_tracks",
        "tracks": [
            dict(net="P", layer=1, width=10, points=[[0, 0], [100, 0], [200, -100]]),
            dict(net="P", layer=1, width=10, points=[[0, 50], [100, 50]]),
            dict(net="N", layer=2, width=10, points=[[0, 100], [100, 100]]),
        ],
    }
    assert vias == {
        "action": "add_vias",
        "vias": [dict(net="P", x=200, y=-100, diameter=20, holeDiameter=10)],
    }


@pytest.mark.parametrize(
    "change",
    [
        lambda p: p.update(kind="meander_trace"),
        lambda p: p["params"].update(replace_existing_span=True),
        lambda p: p["params"]["tracks_mm"].pop(),
        lambda p: p["params"]["tracks_mm"][0].update(arcs_mm=[[0, 0, 1, 1, 90]]),
        lambda p: p["params"]["tracks_mm"][0].update(layer="InnerLayer1"),
        lambda p: p["params"]["tracks_mm"][0].update(width_mm=float("nan")),
        lambda p: p["params"]["vias_mm"][0].update(end_layer="InnerLayer1"),
        lambda p: p["params"]["vias_mm"][0].update(drill_mm=0.8),
    ],
)
def test_gateway_blocks_complete_batch_on_unsupported_patch(change):
    patches = [_patch(), _patch()]
    change(patches[-1])
    preview = dict(status="planned", rule_check_passed=True, patches=patches)
    assert not prepare_execution(preview, {"writer": "gateway"}, "c_board", "digest")
    assert preview["status"] == "blocked" and "patches" not in preview
    assert preview["execution"]["reason"] == "unsupported_gateway_operation"
    assert "actions" not in preview["execution"]


def test_panel_rejects_partial_mixed_stale_or_misdirected_batches(tmp_path, monkeypatch):
    path = tmp_path / "board.epro2"
    path.write_bytes(b"v1")
    bridge = Mock()
    bridge.lease_manager.resolve_target.return_value = ("panel", None, None)
    monkeypatch.setattr(workbench_service, "_require_bridge", lambda *a, **kw: bridge)
    monkeypatch.setattr(
        workbench_service, "resolve_board_path_from_selectors", lambda *a, **kw: path
    )

    def batch():
        plan = dict(status="planned", rule_check_passed=True, patches=[_patch(), _patch()])
        return prepare_execution(
            plan, {"target_document_uuid": "A"}, "c_board", snapshot_digest(path)
        )

    first, second = batch(), batch()

    def blocked(patches, **overrides):
        monkeypatch.setattr(
            workbench_service, "_resolve_patch_handles", lambda *a: (patches, str(path))
        )
        args = dict(
            patch_refs=["p_ref"] * len(patches), board_ref="c_board", target_document_uuid="A"
        )
        args.update(overrides)
        assert not workbench_service.run_workbench_orchestrate(None, args)["ok"]
        bridge.panel_mailbox.ask.assert_not_called()

    blocked([])
    blocked(first[:1])
    blocked(first[::-1])
    blocked([first[0], first[0]])
    blocked([first[0], second[1]])
    blocked(first, board_ref="c_other")
    blocked(first, target_document_uuid="B")
    blocked(first, writer="gateway")
    path.write_bytes(b"v2")
    blocked(first)
