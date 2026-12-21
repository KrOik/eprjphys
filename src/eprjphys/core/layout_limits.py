"""Engineering review triggers, not fabrication rules or universal sign-off limits.

One table is shared by the geometry measurements and the report catalog.
Equality at the threshold is accepted. Lower bounds are especially important:
more connected vias, wider copper and more clearance are not violations.
"""

from __future__ import annotations

import math
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any

from .ota_registry import get_ota_domain


@dataclass(frozen=True, slots=True)
class LayoutLimit:
    value: float
    unit: str = "mm"
    minimum: bool = False
    enabled: bool = True

    def tripped(self, measured: float) -> bool:
        if not self.enabled:
            return False
        delta = self.value - measured if self.minimum else measured - self.value
        return delta > 1e-7

    @property
    def label(self) -> str:
        return f"建议{'至少' if self.minimum else '不超过'} {self.value:g} {self.unit}"


@dataclass(frozen=True, slots=True)
class LayoutLimitOverride:
    value: float | None = None
    enabled: bool = True


DEFAULT_LAYOUT_LIMITS: dict[str, LayoutLimit] = {
    "LAY_PROTECTION_STUB": LayoutLimit(1.0),
    "LAY_PROTECTION_ORDER": LayoutLimit(0.5),
    "LAY_PROTECTION_RETURN": LayoutLimit(2.0),
    "LAY_DECOUPLING_MISSING": LayoutLimit(1, "颗", True),
    "LAY_DECOUPLING_OPEN": LayoutLimit(1, "条", True),
    "LAY_DECOUPLING_LENGTH": LayoutLimit(10.0),
    "LAY_DECOUPLING_AREA": LayoutLimit(6.0, "mm²"),
    "LAY_FEEDBACK_LENGTH": LayoutLimit(3.0),
    "LAY_FEEDBACK_CLEARANCE": LayoutLimit(0.5, minimum=True),
    "LAY_SHUNT_SHARED": LayoutLimit(0.2),
    "LAY_THERMAL_VIAS": LayoutLimit(1, "个", True),
    "LAY_POUR_NECK": LayoutLimit(0.3, minimum=True),
    "LAY_PAD_SPOKES": LayoutLimit(0.6, minimum=True),
    "LAY_SENSITIVE_CLEARANCE": LayoutLimit(0.5, minimum=True),
    "LAY_CRYSTAL_VIA": LayoutLimit(0, "个"),
    "LAY_CRYSTAL_NEXT_LAYER_VOID": LayoutLimit(0.0, "mm²"),
    "LAY_CRYSTAL_THIN_POUR": LayoutLimit(0.3, minimum=True),
    "BATTERY_B_MINUS_DIRECT_GND_SHORT": LayoutLimit(0, "处"),
    "EXTERNAL_PORT_MISSING_ESD_PROTECTION": LayoutLimit(0, "条"),
    "EXTERNAL_HEADER_UNPROTECTED_POWER": LayoutLimit(0, "路"),
    # Huawei PCB Design & Process Guidelines (default ON — universal DFM/assembly defects)
    "LAY_ACUTE_ANGLE": LayoutLimit(90.0, "deg", minimum=True, enabled=True),
    "LAY_VIA_IN_PAD": LayoutLimit(0.20, "mm", minimum=True, enabled=True),
    "LAY_COPPER_EDGE_CLEARANCE": LayoutLimit(0.50, "mm", minimum=True, enabled=True),
    "LAY_TOMBSTONE_ASYMMETRY": LayoutLimit(2.5, "倍", minimum=False, enabled=True),
    "LAY_MOUNTING_HOLE_KEEPOUT": LayoutLimit(1.50, "mm", minimum=True, enabled=True),
    # Huawei PCB Design & Process Guidelines (default OFF — strict/high-speed/multi-layer)
    "LAY_COMPONENT_EDGE_CLEARANCE": LayoutLimit(3.00, "mm", minimum=True, enabled=False),
    "LAY_3W_CROSSTALK_SPACING": LayoutLimit(2.0, "倍线宽", minimum=True, enabled=False),
    "LAY_20H_PLANE_PULLBACK": LayoutLimit(20.0, "H", minimum=True, enabled=False),
    "LAY_HS_PLANE_SPLIT_CROSSING": LayoutLimit(0.50, "mm", minimum=False, enabled=False),
    "LAY_RETURN_VIA_DISTANCE": LayoutLimit(2.54, "mm", minimum=False, enabled=False),
    "LAY_HS_STUB_LENGTH": LayoutLimit(2.00, "mm", minimum=False, enabled=False),
    "LAY_DIFF_INTRA_SKEW": LayoutLimit(0.13, "mm", minimum=False, enabled=False),
}

_LAYOUT_LIMIT_META: dict[str, tuple[str, str]] = {
    "LAY_PROTECTION_STUB": ("接口保护支线长度", "接口防护"),
    "LAY_PROTECTION_ORDER": ("接口保护顺序多出长度", "接口防护"),
    "LAY_PROTECTION_RETURN": ("接口保护接地绕远距离", "接口防护"),
    "LAY_DECOUPLING_MISSING": ("电源脚去耦电容数量", "电源去耦"),
    "LAY_DECOUPLING_OPEN": ("退耦电容闭合供电回路", "电源去耦"),
    "LAY_DECOUPLING_LENGTH": ("退耦电容供电回路长度", "电源去耦"),
    "LAY_DECOUPLING_AREA": ("退耦电容供电回路面积", "电源去耦"),
    "LAY_FEEDBACK_LENGTH": ("稳压反馈电阻引线长度", "敏感电路"),
    "LAY_FEEDBACK_CLEARANCE": ("稳压反馈线距开关区净距", "敏感电路"),
    "LAY_SHUNT_SHARED": ("电流采样线共用铜路长度", "敏感电路"),
    "LAY_THERMAL_VIAS": ("芯片底部焊盘散热过孔数", "散热设计"),
    "LAY_POUR_NECK": ("覆铜细颈最窄连接宽度", "散热设计"),
    "LAY_PAD_SPOKES": ("功率焊盘连接线总宽", "散热设计"),
    "LAY_SENSITIVE_CLEARANCE": ("快速信号距敏感器件净距", "敏感电路"),
    "LAY_CRYSTAL_VIA": ("晶振内部过孔数量", "敏感电路"),
    "LAY_CRYSTAL_NEXT_LAYER_VOID": ("晶振下一层未挖空覆铜面积", "敏感电路"),
    "LAY_CRYSTAL_THIN_POUR": ("晶振内部细铺铜最窄宽度", "敏感电路"),
    "BATTERY_B_MINUS_DIRECT_GND_SHORT": ("电池负极直连系统地处数", "接口防护"),
    "EXTERNAL_PORT_MISSING_ESD_PROTECTION": ("外部端口未防护信号线数", "接口防护"),
    "EXTERNAL_HEADER_UNPROTECTED_POWER": ("外部排针未保护电源轨数", "接口防护"),
    "LAY_ACUTE_ANGLE": ("锐角走线（酸蚀陷阱）", "走线工艺"),
    "LAY_VIA_IN_PAD": ("未塞孔盘中孔/吸锡净距", "焊盘工艺"),
    "LAY_COPPER_EDGE_CLEARANCE": ("铜皮/走线距板边净距", "走线工艺"),
    "LAY_TOMBSTONE_ASYMMETRY": ("小封装阻容热不对称（立碑风险）", "焊盘工艺"),
    "LAY_MOUNTING_HOLE_KEEPOUT": ("安装孔周边器件禁布距", "装配工艺"),
    "LAY_COMPONENT_EDGE_CLEARANCE": ("贴片器件距板边工艺距", "装配工艺"),
    "LAY_3W_CROSSTALK_SPACING": ("高速/时钟线 3W 串扰间距", "信号完整性"),
    "LAY_20H_PLANE_PULLBACK": ("电源层相对地层 20H 内缩", "信号完整性"),
    "LAY_HS_PLANE_SPLIT_CROSSING": ("高速信号跨参考平面分割", "信号完整性"),
    "LAY_RETURN_VIA_DISTANCE": ("高速换层伴随回流地过孔距", "信号完整性"),
    "LAY_HS_STUB_LENGTH": ("高速信号分支残桩（Stub）长", "信号完整性"),
    "LAY_DIFF_INTRA_SKEW": ("差分对内等长偏差", "信号完整性"),
}

_ACTIVE_LAYOUT_LIMITS: ContextVar[Mapping[str, LayoutLimit] | None] = ContextVar(
    "_ACTIVE_LAYOUT_LIMITS", default=None
)


class _ActiveLayoutLimits(dict[str, LayoutLimit]):
    """Dict proxy that serves active ContextVar or OTA overrides while staying a real dict."""

    def _active(self) -> Mapping[str, LayoutLimit] | None:
        active = _ACTIVE_LAYOUT_LIMITS.get()
        if active is not None:
            return active
        ota_ll = get_ota_domain("numeric_rules").get("layout_limits")
        if ota_ll:
            return resolve_layout_limits()
        return None

    def _current(self) -> Mapping[str, LayoutLimit]:
        active = self._active()
        return active if active is not None else super()

    def __getitem__(self, key: str) -> LayoutLimit:
        cur = self._active()
        if cur is not None and key in cur:
            return cur[key]
        return super().__getitem__(key)

    def get(self, key: str, default: Any = None) -> Any:
        cur = self._active()
        if cur is not None and key in cur:
            return cur[key]
        return super().get(key, default)

    def __contains__(self, key: object) -> bool:
        cur = self._active()
        if cur is not None:
            return key in cur or super().__contains__(key)
        return super().__contains__(key)

    def __iter__(self) -> Iterator[str]:
        cur = self._active()
        return iter(cur) if cur is not None else super().__iter__()

    def __len__(self) -> int:
        cur = self._active()
        return len(cur) if cur is not None else super().__len__()

    def keys(self):  # type: ignore[override]
        cur = self._active()
        return cur.keys() if cur is not None else super().keys()

    def values(self):  # type: ignore[override]
        cur = self._active()
        return cur.values() if cur is not None else super().values()

    def items(self):  # type: ignore[override]
        cur = self._active()
        return cur.items() if cur is not None else super().items()

    def copy(self) -> dict[str, LayoutLimit]:
        cur = self._active()
        return dict(cur) if cur is not None else super().copy()


LAYOUT_LIMITS: dict[str, LayoutLimit] = _ActiveLayoutLimits(DEFAULT_LAYOUT_LIMITS)


def _validate_limit_value(code: str, raw: Any) -> float:
    val = float(raw)
    if not math.isfinite(val) or val < 0.0:
        raise ValueError(f"Invalid layout limit value for {code}: {raw!r}")
    return val


def _apply_override_map(resolved: dict[str, LayoutLimit], overrides: Mapping[str, Any]) -> None:
    for code, spec in overrides.items():
        base = resolved.get(code) or DEFAULT_LAYOUT_LIMITS.get(code)
        if base is None or spec is None:
            continue
        if isinstance(spec, LayoutLimit):
            resolved[code] = spec
        elif isinstance(spec, LayoutLimitOverride):
            val = base.value if spec.value is None else _validate_limit_value(code, spec.value)
            resolved[code] = LayoutLimit(
                value=val,
                unit=base.unit,
                minimum=base.minimum,
                enabled=bool(spec.enabled),
            )
        elif isinstance(spec, Mapping):
            raw_en = spec.get("enabled")
            raw_val = spec.get("value")
            if raw_en is None:
                enabled = True if raw_val is not None else base.enabled
            else:
                enabled = bool(raw_en)
            val = base.value if raw_val is None else _validate_limit_value(code, raw_val)
            resolved[code] = LayoutLimit(
                value=val,
                unit=base.unit,
                minimum=base.minimum,
                enabled=enabled,
            )
        elif isinstance(spec, bool):
            resolved[code] = LayoutLimit(
                value=base.value,
                unit=base.unit,
                minimum=base.minimum,
                enabled=spec,
            )
        elif isinstance(spec, (int, float)):
            val = _validate_limit_value(code, spec)
            resolved[code] = LayoutLimit(
                value=val,
                unit=base.unit,
                minimum=base.minimum,
                enabled=True,
            )


def resolve_layout_limits(
    overrides: Mapping[str, Any] | None = None,
) -> dict[str, LayoutLimit]:
    """Return all layout limits with OTA and optional value/enabled overrides applied."""
    resolved: dict[str, LayoutLimit] = dict(DEFAULT_LAYOUT_LIMITS)
    ota_ll = get_ota_domain("numeric_rules").get("layout_limits")
    if ota_ll:
        _apply_override_map(resolved, ota_ll)
    if overrides:
        _apply_override_map(resolved, overrides)
    return resolved


@contextmanager
def use_layout_limits(limits: Mapping[str, LayoutLimit] | None) -> Iterator[dict[str, LayoutLimit]]:
    """Temporarily bind resolved layout limits for the current execution context."""
    if limits is None:
        yield dict(DEFAULT_LAYOUT_LIMITS)
        return
    effective = dict(DEFAULT_LAYOUT_LIMITS)
    effective.update(limits)
    token = _ACTIVE_LAYOUT_LIMITS.set(effective)
    try:
        yield effective
    finally:
        _ACTIVE_LAYOUT_LIMITS.reset(token)


def serialize_layout_limits_catalog(
    overrides: Mapping[str, Any] | None = None,
) -> list[dict[str, Any]]:
    """Return UI-ready metadata for all layout review triggers."""
    effective = resolve_layout_limits(overrides)
    rows: list[dict[str, Any]] = []
    for code, base in DEFAULT_LAYOUT_LIMITS.items():
        cur = effective[code]
        title_zh, category_zh = _LAYOUT_LIMIT_META[code]
        rows.append(
            {
                "id": code,
                "default_value": base.value,
                "default_enabled": base.enabled,
                "value": cur.value,
                "enabled": cur.enabled,
                "unit": base.unit,
                "minimum": base.minimum,
                "title_zh": title_zh,
                "category_zh": category_zh,
            }
        )
    return rows
