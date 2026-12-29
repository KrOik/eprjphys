"""Single shared registry for provenance labels and non-certification disclaimers.

Pure-stdlib module so both ``scripts/check_ui_spec.py`` and
``jlc-extension/build_iframe.py`` can load it via ``runpy.run_path`` without
pulling in optional runtime dependencies.
"""

from __future__ import annotations

NON_CERTIFICATION_DISCLAIMER_ZH: str = (
    "注：分析结果为确定性模型预检估算，不代替实测或投板签核。"  # eds-allow: copy
)
NON_CERTIFICATION_DISCLAIMER_EN: str = (
    "Note: Results are deterministic pre-check estimates, "
    "not lab measurements or formal tape-out sign-off."
)

PROVENANCE_LABELS: dict[str, str] = {
    "simulated": "仿真值",
    "estimated": "估算值",
    "extracted": "提取值",
    "current": "当前值",
    "precheck_zh": "投板预检",
    "hardware_precheck_zh": "硬件预检",
    "full_pass_zh": "完整预检通过",
    "pass_precheck_zh": "通过预检",
    "fail_precheck_zh": "预检未通过",
    "ci_precheck_en": "Hardware CI Pre-check",
}


def as_dict() -> dict[str, object]:
    """Return a JSON-serializable view of the copy registry for UI injection."""
    return {
        "disclaimer_zh": NON_CERTIFICATION_DISCLAIMER_ZH,
        "disclaimer_en": NON_CERTIFICATION_DISCLAIMER_EN,
        "labels": dict(PROVENANCE_LABELS),
    }
