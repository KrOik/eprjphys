"""Tests for user-friendly error guidance, class-error fallback, and overflow truncation."""

from __future__ import annotations

import time

from eprjphys.core.payload import MAX_ERROR_TEXT_CHARS, sanitize_error_text
from eprjphys.report.summary import translate_bridge_error


def test_sanitize_error_text_truncates_massive_class_dump_fast() -> None:
    huge_class_dump = ".".join(f"VeryLongGeneratedClassName{i}" for i in range(6000))
    assert len(huge_class_dump) > 150_000

    t0 = time.perf_counter()
    sanitized = sanitize_error_text(huge_class_dump)
    elapsed_s = time.perf_counter() - t0

    assert elapsed_s < 0.5, f"sanitize_error_text took too long ({elapsed_s:.3f}s)"
    assert len(sanitized) <= MAX_ERROR_TEXT_CHARS + 40
    assert "已截断" in sanitized
    assert str(len(huge_class_dump)) in sanitized


def test_translate_bridge_error_no_open_project_and_truncation() -> None:
    env_proj = translate_bridge_error(RuntimeError("No active project open in host"))
    assert env_proj["error_code"] == "NO_OPEN_PROJECT"
    assert "工程" in env_proj["user_title"]
    assert "打开" in env_proj["user_message"]
    assert len(env_proj["hints"]) >= 2

    huge_exc = TypeError("InvalidClass::" + ("DeeplyNestedNamespace.ClassName." * 4000))
    env_huge = translate_bridge_error(huge_exc)
    assert env_huge["ok"] is False
    # Primary user message must stay readable Chinese and never dump the raw class chain
    assert "DeeplyNestedNamespace" not in env_huge["user_message"]
    assert len(env_huge["user_message"]) <= 320
    # Technical detail is kept as a truncated fallback
    assert "已截断" in env_huge["technical_detail"]
    assert len(env_huge["technical_detail"]) <= MAX_ERROR_TEXT_CHARS + 40
