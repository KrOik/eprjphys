"""Tests for end-to-end `patch_ref` selection, snapshot checks, and `pcb_index` propagation."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from eprjphys import pipeline
from eprjphys.mcp.context import McpRuntimeContext
from eprjphys.mcp.middleware import McpToolError
from eprjphys.mcp.routers import remedy as remedy_router
from eprjphys.mcp.schemas.remedy import RemedyApplyProposalRequest
from eprjphys.orchestration import commands as orch_commands
from eprjphys.orchestration.patch_apply import apply_patches_transactionally
from eprjphys.patching.models import AdditivePatch, PatchKind
from eprjphys.services.intent_service import mint_runtime_board_ref, mint_runtime_patch_refs
from eprjphys.services.remedy_service import run_remedy_propose
from test_pipeline import _MockBoardAdapter, _write_minimal_epcb2


def _write_distinct_epcb2(
    path: Path,
    *,
    title: str = "tx_test_board",
    net_name: str = "+3V3",
    trace_width_mil: int = 20,
) -> Path:
    """Write a minimal valid `.epcb2` with customizable title, net, and trace width."""
    _write_minimal_epcb2(path)
    text = path.read_text(encoding="utf-8")
    text = text.replace('"tx_test_board"', f'"{title}"')
    if net_name != "+3V3":
        text = text.replace('"+3V3"', f'"{net_name}"').replace('\\"+3V3\\"', f'\\"{net_name}\\"')
    if trace_width_mil != 20:
        text = text.replace('"width":20', f'"width":{trace_width_mil}')
    path.write_text(text, encoding="utf-8")
    return path


def test_remedy_propose_apply_with_patch_ref_applies_only_selected_patch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Approving a single `patch_ref` applies strictly that 1 patch and never regenerates."""
    epcb2 = _write_minimal_epcb2(tmp_path / "single.epcb2")
    runtime = McpRuntimeContext()

    board_ref = mint_runtime_board_ref(runtime, epcb2, pcb_index=1, board_name=epcb2.stem)
    approved_patch = {
        "patch_id": "approved-via-1",
        "kind": PatchKind.ADD_STITCHING_VIA.value,
        "net": "+3V3",
        "layer": "TopLayer->BottomLayer",
        "params": {
            "x_mm": 5.0,
            "y_mm": 2.5,
            "drill_mm": 0.3,
            "pad_mm": 0.6,
            "start_layer": "TopLayer",
            "end_layer": "BottomLayer",
        },
        "rationale": "Operator-approved single via",
    }
    patch_refs = mint_runtime_patch_refs(
        runtime,
        board_ref,
        [approved_patch],
        board_path=epcb2,
        analysis_net="+3V3",
    )
    assert len(patch_refs) == 1
    p_ref = patch_refs[0]

    def _fail_if_regenerated(*_args: Any, **_kwargs: Any) -> Any:
        raise AssertionError("generate_patches_for_bundle must not run when patch_ref is applied")

    monkeypatch.setattr(orch_commands, "generate_patches_for_bundle", _fail_if_regenerated)

    adapter = _MockBoardAdapter(fail_drc=False)
    real_run_patch = pipeline.run_patch

    def _run_patch_with_mock_adapter(path: Path, **kwargs: Any) -> dict[str, Any]:
        return real_run_patch(path, adapter=adapter, **kwargs)

    monkeypatch.setattr(pipeline, "run_patch", _run_patch_with_mock_adapter)

    res = run_remedy_propose(
        patch_ref=p_ref,
        pcb_index=1,
        dry_run=False,
        source_refs=["J1"],
        sink_refs=["U1"],
        current_a=2.0,
        runtime=runtime,
    )

    assert res["ok"] is True
    assert res["applied"] is True
    assert res["apply_status"] == "applied"
    assert res["applied_count"] == 1
    assert res["proposed_count"] == 1
    assert res["selected_patch_ref"] == p_ref
    assert res["patch_source"] == "patch_ref"
    assert adapter.applied_patches == ["approved-via-1"]


def test_remedy_propose_rejects_stale_board_snapshot_after_preview(tmp_path: Path) -> None:
    """Modifying the board file on disk after preview invalidates `patch_ref` apply."""
    epcb2 = _write_distinct_epcb2(tmp_path / "drift.epcb2", trace_width_mil=20)
    runtime = McpRuntimeContext()

    preview = run_remedy_propose(
        board_path=epcb2,
        net="+3V3",
        source_refs=["J1"],
        sink_refs=["U1"],
        current_a=2.0,
        dry_run=True,
        runtime=runtime,
    )
    assert preview["ok"] is True
    board_ref = preview["board_ref"]
    # Mint a deterministic via patch bound to the preview's board_ref (with snapshot fingerprint).
    p_ref = mint_runtime_patch_refs(
        runtime,
        board_ref,
        [
            {
                "patch_id": "approved-via-drift",
                "kind": PatchKind.ADD_STITCHING_VIA.value,
                "net": "+3V3",
                "layer": "TopLayer->BottomLayer",
                "params": {"x_mm": 5.0, "y_mm": 2.5, "drill_mm": 0.3, "pad_mm": 0.6},
            }
        ],
        board_path=epcb2,
        analysis_net="+3V3",
    )[0]

    # Mutate geometry on disk after preview.
    _write_distinct_epcb2(epcb2, trace_width_mil=35)

    with pytest.raises(McpToolError) as exc_info:
        run_remedy_propose(
            patch_ref=p_ref,
            dry_run=False,
            source_refs=["J1"],
            sink_refs=["U1"],
            current_a=2.0,
            runtime=runtime,
        )
    assert exc_info.value.error_code == "HANDLE_CONFLICT"
    assert (exc_info.value.details or {}).get("reason") == "stale_board_snapshot"


def test_remedy_propose_rejects_tampered_patch_payload_fingerprint(tmp_path: Path) -> None:
    """Tampering with a handle's stored patch payload fails closed on fingerprint check."""
    epcb2 = _write_minimal_epcb2(tmp_path / "tamper.epcb2")
    runtime = McpRuntimeContext()
    board_ref = mint_runtime_board_ref(runtime, epcb2, board_name=epcb2.stem)
    p_ref = mint_runtime_patch_refs(
        runtime,
        board_ref,
        [
            {
                "patch_id": "approved-via-1",
                "kind": PatchKind.ADD_STITCHING_VIA.value,
                "net": "+3V3",
                "layer": "TopLayer->BottomLayer",
                "params": {"x_mm": 5.0, "y_mm": 2.5, "drill_mm": 0.3, "pad_mm": 0.6},
            }
        ],
        board_path=epcb2,
        analysis_net="+3V3",
    )[0]

    # Simulate tampering with the stored payload while leaving the recorded fingerprint unchanged.
    runtime.handles._by_handle[p_ref].payload["patch"]["patch_id"] = "tampered-via-99"

    with pytest.raises(McpToolError) as exc_info:
        run_remedy_propose(patch_ref=p_ref, dry_run=False, runtime=runtime)
    assert exc_info.value.error_code == "HANDLE_CONFLICT"
    assert (exc_info.value.details or {}).get("reason") == "patch_fingerprint_mismatch"


def test_remedy_propose_rejects_explicit_parameter_conflicts_with_patch_ref(tmp_path: Path) -> None:
    """Conflicting board_path, board_ref, net, or pcb_index must be rejected before writing."""
    board_a = _write_minimal_epcb2(tmp_path / "board_a.epcb2")
    board_b = _write_minimal_epcb2(tmp_path / "board_b.epcb2")
    runtime = McpRuntimeContext()
    ref_a = mint_runtime_board_ref(runtime, board_a, pcb_index=1, board_name="board_a")
    ref_b = mint_runtime_board_ref(runtime, board_b, pcb_index=1, board_name="board_b")
    p_ref = mint_runtime_patch_refs(
        runtime,
        ref_a,
        [
            {
                "patch_id": "approved-via-1",
                "kind": PatchKind.ADD_STITCHING_VIA.value,
                "net": "+3V3",
                "layer": "TopLayer->BottomLayer",
                "params": {"x_mm": 5.0, "y_mm": 2.5, "drill_mm": 0.3, "pad_mm": 0.6},
            }
        ],
        board_path=board_a,
        analysis_net="+3V3",
    )[0]

    # Conflicting board_path
    with pytest.raises(McpToolError) as exc_path:
        run_remedy_propose(patch_ref=p_ref, board_path=board_b, dry_run=False, runtime=runtime)
    assert exc_path.value.error_code == "HANDLE_CONFLICT"
    assert (exc_path.value.details or {}).get("reason") == "cross_board_reference"

    # Conflicting board_ref
    with pytest.raises(McpToolError) as exc_ref:
        run_remedy_propose(patch_ref=p_ref, board_ref=ref_b, dry_run=False, runtime=runtime)
    assert exc_ref.value.error_code == "HANDLE_CONFLICT"
    assert (exc_ref.value.details or {}).get("reason") == "board_ref_conflict"

    # Conflicting net
    with pytest.raises(McpToolError) as exc_net:
        run_remedy_propose(patch_ref=p_ref, net="+5V", dry_run=False, runtime=runtime)
    assert exc_net.value.error_code == "HANDLE_CONFLICT"
    assert (exc_net.value.details or {}).get("reason") == "cross_net_reference"

    # Conflicting pcb_index
    with pytest.raises(McpToolError) as exc_pcb:
        run_remedy_propose(patch_ref=p_ref, pcb_index=2, dry_run=False, runtime=runtime)
    assert exc_pcb.value.error_code == "HANDLE_CONFLICT"
    assert (exc_pcb.value.details or {}).get("reason") == "pcb_index_conflict"


def test_remedy_propose_rejects_disabled_patch_kind_in_patch_ref(tmp_path: Path) -> None:
    """Disabled patch kinds (e.g. widen_trace) in a patch handle are rejected fail-closed."""
    epcb2 = _write_minimal_epcb2(tmp_path / "disabled_kind.epcb2")
    runtime = McpRuntimeContext()
    board_ref = mint_runtime_board_ref(runtime, epcb2, board_name=epcb2.stem)
    p_ref = mint_runtime_patch_refs(
        runtime,
        board_ref,
        [
            {
                "patch_id": "widen-1",
                "kind": PatchKind.WIDEN_TRACE.value,
                "net": "+3V3",
                "layer": "TopLayer",
                "params": {"target_width_mm": 0.5},
            }
        ],
        board_path=epcb2,
        analysis_net="+3V3",
    )[0]

    with pytest.raises(McpToolError) as exc_info:
        run_remedy_propose(patch_ref=p_ref, dry_run=False, runtime=runtime)
    assert exc_info.value.error_code == "INVALID_ARGUMENT"
    assert (exc_info.value.details or {}).get("reason") == "disabled_patch_kind"


def test_multi_pcb_preview_loads_target_board_and_apply_blocks_fail_closed(tmp_path: Path) -> None:
    """In a dual-PCB project, `pcb_index=2` previews board #2 and blocks native writes cleanly."""
    dual_dir = tmp_path / "dual_project"
    dual_dir.mkdir()
    board1 = _write_distinct_epcb2(
        dual_dir / "01_main.epcb2", title="board_one", net_name="+3V3", trace_width_mil=20
    )
    board2 = _write_distinct_epcb2(
        dual_dir / "02_sub.epcb2", title="board_two", net_name="+5V_SUB", trace_width_mil=20
    )
    board1_bytes_before = board1.read_bytes()
    board2_bytes_before = board2.read_bytes()

    runtime = McpRuntimeContext()

    # 1. Read-only preview with pcb_index=2 must load board #2 (+5V_SUB).
    preview = run_remedy_propose(
        board_path=dual_dir,
        pcb_index=2,
        net="+5V_SUB",
        source_refs=["J1"],
        sink_refs=["U1"],
        current_a=2.0,
        dry_run=True,
        runtime=runtime,
    )
    assert preview["ok"] is True
    assert preview["target_net"] == "+5V_SUB"
    assert preview["board_name"] == "board_two"
    b_rec = runtime.handles.resolve(preview["board_ref"], expected_prefix="c")
    assert b_rec.payload["pcb_index"] == 2

    # 2. Direct transactional apply on multi-PCB project with pcb_index=2 must block fail-closed.
    sample_patch = AdditivePatch(
        patch_id="sub-via-1",
        kind=PatchKind.ADD_STITCHING_VIA,
        net="+5V_SUB",
        layer="TopLayer->BottomLayer",
        params={"x_mm": 5.0, "y_mm": 2.5, "drill_mm": 0.3, "pad_mm": 0.6},
    )
    tx = apply_patches_transactionally(
        dual_dir,
        [sample_patch],
        apply=True,
        pcb_index=2,
    )
    assert tx["applied"] is False
    assert tx["apply_status"] == "blocked_multi_pcb_write"
    assert tx["applied_count"] == 0
    assert "standalone .epcb2" in str(tx.get("apply_note", ""))

    # 3. Service-layer apply with pcb_index=2 and a selected patch_ref must also block fail-closed.
    sub_patch_ref = mint_runtime_patch_refs(
        runtime,
        preview["board_ref"],
        [sample_patch.to_compact_dict()],
        board_path=dual_dir,
        analysis_net="+5V_SUB",
    )[0]
    apply_res = run_remedy_propose(
        patch_ref=sub_patch_ref,
        pcb_index=2,
        source_refs=["J1"],
        sink_refs=["U1"],
        current_a=2.0,
        dry_run=False,
        runtime=runtime,
    )
    assert apply_res["ok"] is False
    assert apply_res["applied"] is False
    assert apply_res["apply_status"] == "blocked_multi_pcb_write"
    assert board1.read_bytes() == board1_bytes_before
    assert board2.read_bytes() == board2_bytes_before


def test_mcp_apply_proposal_accepts_and_forwards_patch_ref(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """MCP `eprjphys_patch_apply_proposal` accepts `patch_ref` alone and applies only that patch."""
    epcb2 = _write_minimal_epcb2(tmp_path / "mcp_single.epcb2")
    runtime = McpRuntimeContext()
    board_ref = mint_runtime_board_ref(runtime, epcb2, board_name=epcb2.stem)
    p_ref = mint_runtime_patch_refs(
        runtime,
        board_ref,
        [
            {
                "patch_id": "mcp-approved-via-1",
                "kind": PatchKind.ADD_STITCHING_VIA.value,
                "net": "+3V3",
                "layer": "TopLayer->BottomLayer",
                "params": {"x_mm": 5.0, "y_mm": 2.5, "drill_mm": 0.3, "pad_mm": 0.6},
            }
        ],
        board_path=epcb2,
        analysis_net="+3V3",
    )[0]

    req = RemedyApplyProposalRequest(
        patch_ref=p_ref,
        dry_run=False,
        source_refs=["J1"],
        sink_refs=["U1"],
        current_a=2.0,
    )
    assert not req.missing_source

    adapter = _MockBoardAdapter(fail_drc=False)
    real_run_patch = pipeline.run_patch

    def _run_patch_with_adapter(path: Path, **kwargs: Any) -> dict[str, Any]:
        return real_run_patch(path, adapter=adapter, **kwargs)

    monkeypatch.setattr(pipeline, "run_patch", _run_patch_with_adapter)

    res = remedy_router.handle_apply_proposal(req, runtime, None)  # type: ignore[arg-type]
    assert res["ok"] is True
    assert res["applied"] is True
    assert res["apply_status"] == "applied"
    assert res["applied_count"] == 1
    assert res["selected_patch_ref"] == p_ref
    assert adapter.applied_patches == ["mcp-approved-via-1"]
