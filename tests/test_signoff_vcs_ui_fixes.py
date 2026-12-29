"""Dedicated Python VCS backend regression tests (split from UI tests migrated to Vitest)."""

from __future__ import annotations

from pathlib import Path

import pytest

from eprjphys.vcs.metric_catalog import catalog_as_dict
from eprjphys.vcs.store import HardwareRepo, VcsError


def test_vcs_metric_catalog_marks_physics_metrics_condition_sensitive() -> None:
    """Physics QoR metrics remain condition-sensitive while structural counts stay comparable."""
    catalog = catalog_as_dict()
    metrics = catalog["metrics"]
    assert metrics["worst_ir_drop_mv"]["condition_sensitive"] is True
    assert metrics["worst_temp_rise_c"]["condition_sensitive"] is True
    assert metrics["format_audit_errors"]["condition_sensitive"] is False
    assert metrics["padcheck_errors"]["condition_sensitive"] is False
    assert metrics["format_audit_errors"]["label_zh"] == "工程格式错误"
    assert metrics["padcheck_errors"]["label_zh"] == "焊盘阻焊错误"


def test_vcs_tag_rejects_spaces_with_plain_chinese_guidance(tmp_path: Path) -> None:
    """HardwareRepo.create_tag rejects spaces with plain-Chinese commit guidance."""
    repo = HardwareRepo(tmp_path / "git_ux_repo")
    repo.init()
    with pytest.raises(VcsError) as exc_info:
        repo.create_tag("human edit")
    assert exc_info.value.error_code == "VCS_INVALID_REF"
    assert "发布版本号不能包含空格" in str(exc_info.value)
    assert "提交版本 (Commit)" in str(exc_info.value)
